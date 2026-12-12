"""Fast restart: a picture of the state at a final block, so a node that starts
again replays only the blocks that came after it, not the whole chain.

Without it, every start replays the chain from the genesis (storage.py keeps the
blocks with their certificates for that): correct, but at two seconds per block
the mainnet of December 2026 already took long minutes to come back, during which
the validator was absent from the committee. The picture ("point de reprise")
removes the wait without removing the guarantee:

  - it is written only at a committed height, from the committed state, never
    while a proposal is being executed;
  - it carries the genesis hash, the height and the hash of the block it stands
    at, and a BLAKE2b-256 of its own content;
  - when a node loads it, it checks all of that against the blocks on disk, then
    rebuilds the Merkle tree from the accounts and records it holds and compares
    the resulting state root with the one in the block's header: a picture that
    does not reproduce the header's root, byte for byte, is ignored and the node
    replays everything as before. Nothing in it is ever trusted on its own.

What the picture holds: the State (accounts, unbonding queue, records of tokens,
pieces and contracts, the sixteen scalars) and what the chain needs about its tip
(the committee that voted the tip and its round; the votes themselves are read
again from the certificate on disk). Caches and conveniences (recent contract
receipts, measures, signature cache) start empty: they are rebuilt from the blocks
that follow, or simply absent for older blocks.

It is written atomically (temporary file, fsync, rename), so a power cut while
writing leaves the previous picture intact; and the picture before the latest is
kept next to it (`.precedent`), tried when the latest is refused.

The release queue of the deposits being withdrawn is the one part of the state the
root does not cover: it is checked account by account against the unbonding entries,
and the coins must add up (check_supply), before a picture is accepted.

REGAM_REPLAY_ALL=1 in the environment makes a node ignore its pictures and replay
the whole chain once, as before.

Author: Aziz Mernissi
"""
from __future__ import annotations

import os

from .codec import CodecError, Reader, Writer
from .crypto import ADDR_LEN, HASH_LEN, h
from .state import Account

MAGIC = b"REGAM-CKP"
FORMAT = 1
CHECKPOINT_EVERY = 300      # blocks between two pictures (ten minutes at 2 s per block)
MAX_PICTURE = 1 << 31       # a picture larger than 2 GiB is not something this code wrote


class CheckpointError(Exception):
    pass


# ------------------------------------------------------------------ encoding
def _addr_list(w: Writer, items) -> None:
    w.u32(len(items))
    for a in items:
        w.raw(a)


def _read_addr_list(r: Reader) -> tuple:
    return tuple(r.raw(ADDR_LEN) for _ in range(r.u32()))


def _write_account(w: Writer, acc: Account) -> None:
    w.u128(acc.balance).u64(acc.nonce).u128(acc.stake).u8(1 if acc.jailed else 0)
    w.var(acc.pubkey).u32(len(acc.unbonding))
    for amount, release in acc.unbonding:
        w.u128(amount).u64(release)
    if acc.vesting:
        w.u8(1).u128(acc.vesting[0]).u64(acc.vesting[1]).u64(acc.vesting[2])
    else:
        w.u8(0)
    # ticket_epoch is -1 before the first ticket: stored shifted by one, like encode()
    w.u64(acc.ticket_epoch + 1).u64(acc.barred_until).u32(acc.strikes)


def _read_account(r: Reader) -> Account:
    balance, nonce, stake, jailed = r.u128(), r.u64(), r.u128(), r.u8() == 1
    pubkey = r.var(1 << 16)
    unbonding = tuple((r.u128(), r.u64()) for _ in range(r.u32()))
    vesting = (r.u128(), r.u64(), r.u64()) if r.u8() == 1 else ()
    ticket_epoch, barred_until, strikes = r.u64() - 1, r.u64(), r.u32()
    return Account(balance, nonce, stake, jailed, pubkey, unbonding, vesting,
                   ticket_epoch, barred_until, strikes)


def encode(chain) -> bytes:
    """The picture of `chain` at its tip. The chain must be at rest: no block being
    executed (no open snapshot)."""
    st = chain.state
    if st._journal is not None or chain._pending is not None:
        raise CheckpointError("a picture is taken at rest, not while a block is executed")
    w = Writer().raw(MAGIC).u32(FORMAT).raw(chain.genesis_hash)
    w.u64(chain.tip.height).raw(chain.tip.hash).u32(st.shard_id)
    # --- accounts
    accounts = sorted(st.accounts.items())
    w.u32(len(accounts))
    for addr, acc in accounts:
        w.raw(addr)
        _write_account(w, acc)
    # --- unbonding queue: release height -> addresses
    queue = sorted(st.queue.items())
    w.u32(len(queue))
    for height, addrs in queue:
        w.u64(height)
        _addr_list(w, addrs)
    # --- records (tokens, pieces, contract code and storage)
    records = sorted(st.records.items())
    w.u32(len(records))
    for key, value in records:
        w.raw(key).var(value)
    # --- scalars, in the order of State._scalars()
    w.u128(st.total_supply).u128(st.burned).u128(st.minted).u128(st.ticket_pool)
    w.raw(st.epoch_seed)
    _addr_list(w, st.committee)
    w.u32(len(st.committee_votes))
    for n in st.committee_votes:
        w.u32(n)
    w.u32(len(st.committee_missed))
    for n in st.committee_missed:
        w.u32(n)
    w.u32(st.excluded_votes).u64(st.epoch)
    _addr_list(w, st.tickets)
    _addr_list(w, st.candidates)
    w.u128(st.exported).u128(st.imported)
    w.u32(len(st.outbox))
    for n in st.outbox:
        w.u64(n)
    w.u32(len(st.inbox))
    for n in st.inbox:
        w.u64(n)
    # --- the chain around its tip: who voted it (their keys), at which round
    voters = sorted(chain.tip_validators.items())
    w.u32(len(voters))
    for addr, power in voters:
        w.raw(addr).u64(power).var(chain.tip_pubkeys[addr])
    w.u32(chain.tip_round)
    # --- receipts sent to other shards, per height (empty on a single shard)
    outgoing = sorted((hgt, rs) for hgt, rs in chain.outgoing.items() if rs)
    w.u32(len(outgoing))
    for hgt, receipts in outgoing:
        w.u64(hgt).u32(len(receipts))
        for rc in receipts:
            w.raw(rc.encode())
    body = w.done()
    return body + h(b"regam/checkpoint", body)


def parse(data: bytes) -> dict:
    """Decode a picture into plain values; raises CheckpointError if it is not one.
    Nothing here is trusted yet: load() compares it with the chain on disk."""
    from .shard import Receipt
    if len(data) < len(MAGIC) + HASH_LEN or data[:len(MAGIC)] != MAGIC:
        raise CheckpointError("not a checkpoint file")
    body, digest = data[:-HASH_LEN], data[-HASH_LEN:]
    if h(b"regam/checkpoint", body) != digest:
        raise CheckpointError("checkpoint content does not match its digest")
    try:
        r = Reader(body)
        r.raw(len(MAGIC))
        fmt = r.u32()
        if fmt != FORMAT:
            raise CheckpointError(f"checkpoint format {fmt}, this version writes {FORMAT}")
        out: dict = {"genesis_hash": r.raw(HASH_LEN), "height": r.u64(),
                     "tip_hash": r.raw(HASH_LEN), "shard_id": r.u32()}
        out["accounts"] = {r.raw(ADDR_LEN): _read_account(r) for _ in range(r.u32())}
        out["queue"] = {r.u64(): _read_addr_list(r) for _ in range(r.u32())}
        out["records"] = {r.raw(HASH_LEN): r.var() for _ in range(r.u32())}
        out["total_supply"], out["burned"] = r.u128(), r.u128()
        out["minted"], out["ticket_pool"] = r.u128(), r.u128()
        out["epoch_seed"] = r.raw(HASH_LEN)
        out["committee"] = _read_addr_list(r)
        out["committee_votes"] = tuple(r.u32() for _ in range(r.u32()))
        out["committee_missed"] = tuple(r.u32() for _ in range(r.u32()))
        out["excluded_votes"], out["epoch"] = r.u32(), r.u64()
        out["tickets"] = _read_addr_list(r)
        out["candidates"] = _read_addr_list(r)
        out["exported"], out["imported"] = r.u128(), r.u128()
        out["outbox"] = tuple(r.u64() for _ in range(r.u32()))
        out["inbox"] = tuple(r.u64() for _ in range(r.u32()))
        voters, pubkeys = {}, {}
        for _ in range(r.u32()):
            addr = r.raw(ADDR_LEN)
            voters[addr] = r.u64()
            pubkeys[addr] = r.var(1 << 16)
        out["tip_validators"], out["tip_pubkeys"] = voters, pubkeys
        out["tip_round"] = r.u32()
        outgoing = {}
        for _ in range(r.u32()):
            hgt = r.u64()
            outgoing[hgt] = tuple(Receipt.read(r) for _ in range(r.u32()))
        out["outgoing"] = outgoing
        r.end()
    except (CodecError, ValueError, OverflowError) as e:
        raise CheckpointError(f"checkpoint unreadable: {e}") from e
    return out


def check_queue(accounts: dict, queue: dict, height: int) -> None:
    """The release queue is not under the state root: a withdrawal the queue forgot
    would stay frozen on this node only, one it invented would release coins early.
    Every unbonding entry must be in the queue at its release height, every queued
    address must have such an entry, and no release height may be in the past."""
    expected: dict[int, set] = {}
    for addr, acc in accounts.items():
        for _, release in acc.unbonding:
            if release <= height:
                raise CheckpointError("a withdrawal in progress should already be released")
            expected.setdefault(release, set()).add(addr)
    got = {release: set(addrs) for release, addrs in queue.items()}
    if got != expected:
        raise CheckpointError("the release queue does not match the withdrawals in progress")


# --------------------------------------------------------------------- files
def previous_path(path: str) -> str:
    return path + ".precedent"


def write(chain, path: str) -> None:
    """Write the picture of `chain` at `path`, atomically, keeping the picture that
    was there as `path`.precedent."""
    data = encode(chain)
    tmp = path + ".tmp"
    with open(tmp, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    if os.path.exists(path):
        os.replace(path, previous_path(path))
    os.replace(tmp, path)


def read(path: str) -> dict | None:
    """The parsed picture at `path`, or None if there is none."""
    try:
        with open(path, "rb") as f:
            data = f.read(MAX_PICTURE + 1)
    except FileNotFoundError:
        return None
    if len(data) > MAX_PICTURE:
        raise CheckpointError("checkpoint file too large")
    return parse(data)
