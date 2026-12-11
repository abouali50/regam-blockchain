"""Checkpoints: a node restarts from a recent copy of its state, not from block 1.

Without them a node re-executes the whole chain every time it starts, and the wait
grows with the chain (about a minute more for each day of blocks). A checkpoint is
the full state as it stands right after a block, written by the node itself into its
own store. At the next start the node loads the latest one and replays only the
blocks that came after it.

A checkpoint is never trusted on its own word. Before it is used:
  - its checksum must hold (a file damaged on disk is refused);
  - it must be for this network (genesis hash) and for the block the store holds at
    that height (block hash);
  - the state it rebuilds must hash to the state root written in that block, the one
    the validators signed: accounts, token records, committee, tickets and counters
    are all under that root;
  - the certificate of that block must verify with the committee it records;
  - the coins must add up, and every deposit being withdrawn must be in the queue
    that releases it (the queue is the one part the root does not cover).
If any check fails the checkpoint is ignored and the node replays everything, as it
always did. The blocks after the checkpoint are re-executed and re-verified in full.

What a start from a checkpoint no longer does is re-verify the blocks BEFORE it. They
are still on disk, still served to other nodes, and `deploy/verifier-rejeu.sh` (or
REGAM_REPLAY_ALL=1) replays them all whenever wanted.

Author: Aziz Mernissi
"""
from __future__ import annotations

from .codec import CodecError, Reader, Writer
from .crypto import ADDR_LEN, HASH_LEN, h
from .state import Account, State

MAGIC = b"regam/checkpoint/1"
EVERY = 1800            # blocks between two checkpoints of a running node (about an hour)
KEEP = 2                # checkpoints kept in the store: the latest and the one before


class CheckpointError(ValueError):
    pass


def _addresses(w: Writer, items) -> None:
    w.u32(len(items))
    for a in items:
        w.var(a)


def _read_addresses(r: Reader) -> tuple:
    return tuple(r.var(4096) for _ in range(r.u32()))


def decode_account(data: bytes) -> Account:
    """The inverse of Account.encode."""
    r = Reader(data)
    balance, nonce, stake, jailed = r.u128(), r.u64(), r.u128(), r.u8()
    pubkey = r.var(1 << 16)
    unbonding = tuple((r.u128(), r.u64()) for _ in range(r.u32()))
    vesting = (r.u128(), r.u64(), r.u64()) if r.u8() else ()
    ticket_epoch, barred_until, strikes = r.u64() - 1, r.u64(), r.u32()
    acc = Account(balance, nonce, stake, bool(jailed), pubkey, unbonding, vesting,
                  ticket_epoch, barred_until, strikes)
    if acc.encode() != data:
        raise CheckpointError("an account does not read back as it was written")
    return acc


def encode(chain) -> bytes:
    """The committed state of `chain` at its tip, with what a restart needs besides:
    the committee that voted on the tip (the next block carries its votes)."""
    st = chain.state
    if st._journal is not None:
        raise CheckpointError("a block is being executed: no checkpoint now")
    st.root()                                   # flush: empty accounts are gone
    w = Writer()
    w.raw(MAGIC).raw(chain.genesis_hash).u64(chain.height).raw(chain.tip_hash)
    w.u32(st.shard_id)
    w.u128(st.total_supply).u128(st.burned).u128(st.minted).u128(st.ticket_pool)
    w.raw(st.epoch_seed)
    w.u32(len(st.committee))
    for a, votes, missed in zip(st.committee, st.committee_votes, st.committee_missed):
        w.var(a).u32(votes).u32(missed)
    w.u32(st.excluded_votes).u64(st.epoch)
    _addresses(w, st.tickets)
    _addresses(w, st.candidates)
    w.u128(st.exported).u128(st.imported)
    w.u32(len(st.outbox))
    for count in st.outbox + st.inbox:
        w.u64(count)
    w.u32(len(st.accounts))
    for addr in sorted(st.accounts):
        w.raw(addr).var(st.accounts[addr].encode())
    w.u32(len(st.records))
    for key in sorted(st.records):
        w.raw(key).var(st.records[key])
    w.u32(len(st.queue))
    for height in sorted(st.queue):
        w.u64(height)
        _addresses(w, st.queue[height])
    w.u32(len(chain.tip_validators))
    for a in sorted(chain.tip_validators):
        w.var(a).u32(chain.tip_validators[a]).var(chain.tip_pubkeys[a])
    body = w.done()
    return body + h(b"regam/checkpoint", body)


def restore(data: bytes, params, genesis_hash: bytes, shard_id: int = 0):
    """Read a checkpoint written by `encode`.

    Returns (height, block hash, state, validators of the tip, their public keys).
    Checks the checksum, the network and the internal consistency; the caller checks
    the state root and the certificate against the block of its own store."""
    if len(data) < len(MAGIC) + HASH_LEN or h(b"regam/checkpoint", data[:-HASH_LEN]) != data[-HASH_LEN:]:
        raise CheckpointError("the checksum of the checkpoint does not hold")
    try:
        r = Reader(data[:-HASH_LEN])
        if r.raw(len(MAGIC)) != MAGIC:
            raise CheckpointError("not a checkpoint of this version")
        if r.raw(HASH_LEN) != genesis_hash:
            raise CheckpointError("the checkpoint is from another network")
        height, block_hash = r.u64(), r.raw(HASH_LEN)
        if r.u32() != shard_id:
            raise CheckpointError("the checkpoint is from another shard")
        st = State(params, shard_id)
        st.total_supply, st.burned, st.minted, st.ticket_pool = (
            r.u128(), r.u128(), r.u128(), r.u128())
        st.epoch_seed = r.raw(HASH_LEN)
        members = [(r.var(4096), r.u32(), r.u32()) for _ in range(r.u32())]
        st.committee = tuple(m[0] for m in members)
        st.committee_votes = tuple(m[1] for m in members)
        st.committee_missed = tuple(m[2] for m in members)
        st.excluded_votes, st.epoch = r.u32(), r.u64()
        st.tickets, st.candidates = _read_addresses(r), _read_addresses(r)
        st.exported, st.imported = r.u128(), r.u128()
        shards = r.u32()
        if shards != params.shard_count:
            raise CheckpointError("the checkpoint has another number of shards")
        st.outbox = tuple(r.u64() for _ in range(shards))
        st.inbox = tuple(r.u64() for _ in range(shards))
        for _ in range(r.u32()):
            addr = r.raw(ADDR_LEN)
            st.accounts[addr] = decode_account(r.var())
        for _ in range(r.u32()):
            key = r.raw(HASH_LEN)
            st.records[key] = r.var()
        for _ in range(r.u32()):
            release = r.u64()
            st.queue[release] = _read_addresses(r)
        validators, pubkeys = {}, {}
        for _ in range(r.u32()):
            a = r.var(4096)
            validators[a], pubkeys[a] = r.u32(), r.var(1 << 16)
        r.end()
    except CodecError as e:
        raise CheckpointError(f"the checkpoint is cut short: {e}") from e
    st._dirty = set(st.accounts)
    st._dirty_records = set(st.records)
    if not st.check_supply():
        raise CheckpointError("the coins of the checkpoint do not add up")
    # The release queue is not under the state root: a deposit being withdrawn that
    # the queue forgot would stay frozen on this node only. Every one must be there.
    for addr, acc in st.accounts.items():
        for _, release in acc.unbonding:
            if release <= height or addr not in st.queue.get(release, ()):
                raise CheckpointError("a withdrawal in progress is missing from the release queue")
    if any(release <= height for release in st.queue):
        raise CheckpointError("the release queue holds a height already passed")
    return height, block_hash, st, validators, pubkeys
