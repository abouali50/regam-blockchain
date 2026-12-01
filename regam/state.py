"""World state: accounts, deposits, mining epochs, and an incrementally updated
Merkle commitment.

The state root is recomputed only for the accounts a block touched (bucketed
Merkle tree, 65,536 buckets), so its cost follows block size, not total state
size. A journal lets a node execute a proposed block speculatively and roll it
back if consensus does not commit it.

Money rules (white paper, chapter 6):
  - every block creates a reward, halved every 2 years, taken from the mining reserve;
  - half of it goes to the block proposer (a committee member), half to the pool
    shared at the end of each epoch between the light miners who hold a ticket;
  - the fee is fixed; half of it is burned until year 10, the rest goes to the proposer.
"""
from __future__ import annotations

from . import polw
from .codec import Writer
from .config import block_reward, epoch_of, fee_burn, is_epoch_start
from .crypto import ZERO_HASH, h, leaf_hash, node_hash
from .transaction import STAKE, TICKET, TRANSFER, UNSTAKE, Transaction, TxError

TREE_DEPTH = 16
BUCKETS = 1 << TREE_DEPTH
EMPTY_BUCKET = h(b"regam/bucket")


class Account:
    __slots__ = ("balance", "nonce", "stake", "jailed", "pubkey", "unbonding", "vesting",
                 "ticket_epoch")

    def __init__(self, balance: int = 0, nonce: int = 0, stake: int = 0, jailed: bool = False,
                 pubkey: bytes = b"", unbonding: tuple = (), vesting: tuple = (),
                 ticket_epoch: int = -1) -> None:
        self.balance = balance
        self.nonce = nonce
        self.stake = stake                # locked deposit
        self.jailed = jailed
        self.pubkey = pubkey              # recorded when the account makes a deposit
        self.unbonding = unbonding        # tuple of (amount, release_height)
        self.vesting = vesting            # () or (amount, cliff_height, end_height)
        self.ticket_epoch = ticket_epoch  # last epoch in which this identity mined a ticket

    def copy(self) -> "Account":
        return Account(self.balance, self.nonce, self.stake, self.jailed, self.pubkey,
                       self.unbonding, self.vesting, self.ticket_epoch)

    def is_empty(self) -> bool:
        # A used account (nonce > 0) is never pruned: dropping its nonce would
        # let its old transactions be replayed.
        return not (self.balance or self.nonce or self.stake or self.jailed
                    or self.unbonding or self.vesting)

    def total(self) -> int:
        return self.balance + self.stake + sum(a for a, _ in self.unbonding)

    def locked(self, height: int) -> int:
        """Part of the balance still frozen by a vesting schedule: everything
        until the cliff, then released linearly until the end."""
        if not self.vesting:
            return 0
        amount, cliff, end = self.vesting
        if height < cliff:
            return amount
        if height >= end:
            return 0
        return amount * (end - height) // (end - cliff)

    def spendable(self, height: int) -> int:
        return self.balance - self.locked(height)

    def encode(self) -> bytes:
        w = Writer()
        w.u128(self.balance).u64(self.nonce).u128(self.stake).u8(1 if self.jailed else 0)
        w.var(self.pubkey).u32(len(self.unbonding))
        for amount, release in self.unbonding:
            w.u128(amount).u64(release)
        if self.vesting:
            w.u8(1).u128(self.vesting[0]).u64(self.vesting[1]).u64(self.vesting[2])
        else:
            w.u8(0)
        w.u64(self.ticket_epoch + 1)
        return w.done()


_EMPTY = Account()  # shared read-only placeholder for unknown addresses


def bucket_of(addr: bytes) -> int:
    return int.from_bytes(addr[:2], "big")


def _bucket_hash(entries: dict[bytes, bytes] | None) -> bytes:
    if not entries:
        return EMPTY_BUCKET
    return h(b"regam/bucket", b"".join(a + entries[a] for a in sorted(entries)))


def draw_committee(candidates: dict[bytes, int], seed: bytes, params) -> tuple:
    """Lottery for the committee seats: weighted by deposit, one seat per identity.

    Each identity gets one entry per `min_deposit` locked (capped). Every entry
    is hashed with the seed; the identities owning the smallest hashes win. This
    is exact weighted sampling without replacement, with integers only, so every
    node computes the same committee.
    """
    scored = []
    for addr, deposit in candidates.items():
        entries = min(deposit // params.min_deposit, params.max_lottery_entries)
        if entries <= 0:
            continue
        best = min(h(b"regam/lottery", seed, addr, j.to_bytes(4, "big")) for j in range(entries))
        scored.append((best, addr))
    scored.sort()
    return tuple(sorted(addr for _, addr in scored[:params.committee_max]))


class StateTree:
    """Complete binary tree over the bucket hashes, stored as a flat array."""

    def __init__(self) -> None:
        self.nodes: list[bytes] = [b""] * (2 * BUCKETS)
        cur, lo, hi = EMPTY_BUCKET, BUCKETS, 2 * BUCKETS
        while lo >= 1:
            self.nodes[lo:hi] = [cur] * (hi - lo)
            cur = node_hash(cur, cur)
            lo, hi = lo // 2, lo

    @property
    def root(self) -> bytes:
        return self.nodes[1]

    def update_many(self, changes: dict[int, bytes]) -> None:
        nodes = self.nodes
        dirty = set()
        for idx, value in changes.items():
            nodes[BUCKETS + idx] = value
            dirty.add((BUCKETS + idx) >> 1)
        while dirty:
            parents = set()
            for p in dirty:
                nodes[p] = node_hash(nodes[2 * p], nodes[2 * p + 1])
                if p > 1:
                    parents.add(p >> 1)
            dirty = parents

    def siblings(self, idx: int) -> list[bytes]:
        out, i = [], BUCKETS + idx
        while i > 1:
            out.append(self.nodes[i ^ 1])
            i >>= 1
        return out


class State:
    def __init__(self, params) -> None:
        self.params = params
        self.accounts: dict[bytes, Account] = {}
        self.queue: dict[int, tuple] = {}     # release height -> addresses unbonding
        # --- scalars (all committed in the state root)
        self.total_supply = 0                 # coins in existence (accounts + ticket pool)
        self.burned = 0
        self.minted = 0                       # created by block rewards so far
        self.ticket_pool = 0                  # miners' share of the current epoch
        self.epoch_seed = ZERO_HASH           # puzzle seed of the current epoch
        self.committee: tuple = ()            # addresses holding a seat this epoch
        self.tickets: tuple = ()              # identities with a valid ticket this epoch
        self.candidates: tuple = ()           # those of them standing for the committee
        # --- machinery
        self._tree = StateTree()
        self._buckets: dict[int, dict[bytes, bytes]] = {}
        self._dirty: set[bytes] = set()
        self._journal: dict[bytes, Account | None] | None = None
        self._jqueue: dict[int, tuple | None] | None = None
        self._jscalars: tuple | None = None

    # ------------------------------------------------------------------- access
    def get(self, addr: bytes) -> Account:
        """Read-only view (includes uncommitted changes of an open snapshot)."""
        return self.accounts.get(addr, _EMPTY)

    def committed(self, addr: bytes) -> Account:
        """Read-only view of the last committed state, ignoring an open snapshot."""
        if self._journal is not None and addr in self._journal:
            return self._journal[addr] or _EMPTY
        return self.accounts.get(addr, _EMPTY)

    def mut(self, addr: bytes) -> Account:
        acc = self.accounts.get(addr)
        if self._journal is not None and addr not in self._journal:
            self._journal[addr] = acc.copy() if acc is not None else None
        if acc is None:
            acc = self.accounts[addr] = Account()
        self._dirty.add(addr)
        return acc

    def _scalars(self) -> tuple:
        return (self.total_supply, self.burned, self.minted, self.ticket_pool,
                self.epoch_seed, self.committee, self.tickets, self.candidates)

    def committed_scalars(self) -> dict:
        """The scalars of the last committed state, ignoring an open snapshot."""
        s = self._jscalars if self._jscalars is not None else self._scalars()
        return {"total_supply": s[0], "burned": s[1], "minted": s[2], "ticket_pool": s[3],
                "epoch_seed": s[4], "committee": s[5], "tickets": s[6], "candidates": s[7]}

    # ------------------------------------------------------- snapshot / rollback
    def snapshot(self) -> None:
        if self._journal is not None:
            raise RuntimeError("snapshot already open")
        self._journal, self._jqueue = {}, {}
        self._jscalars = self._scalars()

    def commit(self) -> None:
        self._journal = self._jqueue = self._jscalars = None

    def revert(self) -> None:
        if self._journal is None:
            return
        for addr, original in self._journal.items():
            if original is None:
                self.accounts.pop(addr, None)
            else:
                self.accounts[addr] = original
            self._dirty.add(addr)
        for height, original in self._jqueue.items():
            if original is None:
                self.queue.pop(height, None)
            else:
                self.queue[height] = original
        (self.total_supply, self.burned, self.minted, self.ticket_pool,
         self.epoch_seed, self.committee, self.tickets, self.candidates) = self._jscalars
        self.commit()

    def _queue_touch(self, height: int) -> None:
        if self._jqueue is not None and height not in self._jqueue:
            self._jqueue[height] = self.queue.get(height)

    # --------------------------------------------------------------- commitment
    def _flush(self) -> None:
        if not self._dirty:
            return
        changed: dict[int, bytes] = {}
        for addr in self._dirty:
            acc = self.accounts.get(addr)
            idx = bucket_of(addr)
            bucket = self._buckets.get(idx)
            if acc is None or acc.is_empty():
                self.accounts.pop(addr, None)   # no dust accounts bloating the state
                if bucket is not None:
                    bucket.pop(addr, None)
            else:
                if bucket is None:
                    bucket = self._buckets[idx] = {}
                bucket[addr] = leaf_hash(acc.encode())
            changed[idx] = b""
        for idx in changed:
            bucket = self._buckets.get(idx)
            if bucket is not None and not bucket:
                del self._buckets[idx]
            changed[idx] = _bucket_hash(bucket)
        self._tree.update_many(changed)
        self._dirty.clear()

    def _meta(self) -> bytes:
        w = Writer()
        w.u128(self.total_supply).u128(self.burned).u128(self.minted).u128(self.ticket_pool)
        w.raw(self.epoch_seed)
        w.raw(h(b"regam/committee", b"".join(self.committee)))
        w.raw(h(b"regam/tickets", b"".join(self.tickets)))
        w.raw(h(b"regam/candidates", b"".join(self.candidates)))
        return w.done()

    def root(self) -> bytes:
        self._flush()
        return h(b"regam/state", self._tree.root, self._meta())

    def prove(self, addr: bytes) -> dict:
        """Merkle proof of an account (or of its absence) for light clients."""
        self._flush()
        idx = bucket_of(addr)
        acc = self.accounts.get(addr)
        return {
            "account": acc.encode() if acc is not None else None,
            "bucket": sorted(self._buckets.get(idx, {}).items()),
            "siblings": self._tree.siblings(idx),
            "meta": self._meta(),
        }

    # ------------------------------------------------------------------ committee
    def eligible(self, acc: Account) -> bool:
        return acc.stake >= self.params.min_deposit and not acc.jailed and bool(acc.pubkey)

    def validator_set(self) -> dict[bytes, int]:
        """Committee members able to vote now. Each seat weighs one vote."""
        get = self.get
        return {a: 1 for a in self.committee if self.eligible(get(a))}

    def _close_epoch(self, seed: bytes) -> None:
        """Pay the miners of the epoch that just ended, then draw the committee
        of the next epoch among those of them who stood as candidates."""
        p = self.params
        miners = self.tickets
        if miners and self.ticket_pool >= len(miners):
            share = self.ticket_pool // len(miners)
            for addr in miners:
                self.mut(addr).balance += share
            self.ticket_pool -= share * len(miners)   # the remainder stays for the next epoch
        get = self.get
        candidates = {a: get(a).stake for a in self.candidates if self.eligible(get(a))}
        if len(candidates) >= p.committee_min:
            self.committee = draw_committee(candidates, seed, p)
        # otherwise too few candidates qualified: the previous committee keeps its seats

    # ------------------------------------------------------------ block lifecycle
    def begin_block(self, height: int, parent_hash: bytes) -> None:
        addrs = self.queue.get(height)
        if addrs:                                   # deposits whose unbonding period ended
            self._queue_touch(height)
            del self.queue[height]
            for addr in addrs:
                acc = self.mut(addr)
                acc.balance += sum(a for a, r in acc.unbonding if r <= height)
                acc.unbonding = tuple((a, r) for a, r in acc.unbonding if r > height)
        if is_epoch_start(self.params, height):
            if height > 1:
                self._close_epoch(parent_hash)
            self.epoch_seed = parent_hash           # unknown before the previous block is final
            self.tickets = ()
            self.candidates = ()

    def end_block(self, proposer: bytes, fees: int, height: int) -> None:
        p = self.params
        reward = block_reward(p, height, self.minted)
        to_miners = reward * p.miner_share_bps // 10_000
        to_proposer = reward - to_miners + fees
        if to_proposer:
            self.mut(proposer).balance += to_proposer
        self.ticket_pool += to_miners
        self.total_supply += reward
        self.minted += reward

    def burn(self, amount: int) -> None:
        self.total_supply -= amount
        self.burned += amount

    def queue_add(self, height: int, addr: bytes) -> None:
        self._queue_touch(height)
        self.queue[height] = self.queue.get(height, ()) + (addr,)

    def slash(self, addr: bytes) -> int:
        """Confiscate (burn) the deposit, locked or unbonding, and bar the identity."""
        bps = self.params.slash_bps
        acc = self.mut(addr)
        penalty = acc.stake * bps // 10_000
        acc.stake -= penalty
        unbonding = []
        for amount, release in acc.unbonding:
            cut = amount * bps // 10_000
            penalty += cut
            unbonding.append((amount - cut, release))
        acc.unbonding = tuple(unbonding)
        acc.jailed = True
        self.burn(penalty)
        return penalty

    def check_supply(self) -> bool:
        held = sum(a.total() for a in self.accounts.values())
        return held + self.ticket_pool == self.total_supply


def verify_account_proof(root: bytes, addr: bytes, proof: dict) -> bool:
    """Check `proof` (from State.prove) against a state root from a block header."""
    entries = dict(proof["bucket"])
    account = proof["account"]
    if account is None:
        if addr in entries:
            return False
    elif entries.get(addr) != leaf_hash(account):
        return False
    cur, idx = _bucket_hash(entries), BUCKETS + bucket_of(addr)
    if len(proof["siblings"]) != TREE_DEPTH:
        return False
    for sibling in proof["siblings"]:
        cur = node_hash(sibling, cur) if idx & 1 else node_hash(cur, sibling)
        idx >>= 1
    return h(b"regam/state", cur, proof["meta"]) == root


def apply_tx(state: State, tx: Transaction, base_fee: int, height: int) -> int:
    """Apply one transaction. All checks happen before any mutation, so a failing
    transaction leaves the state untouched. Returns the part of the fee owed to
    the block proposer (the rest is burned)."""
    p = state.params
    if tx.chain_id != p.chain_id:
        raise TxError("wrong chain id")
    sender = tx.sender
    acc = state.get(sender)
    if tx.nonce != acc.nonce:
        raise TxError(f"bad nonce: expected {acc.nonce}, got {tx.nonce}")
    if tx.fee < base_fee:
        raise TxError("fee below the block fee")
    fee = base_fee                       # the fixed fee is charged, never the sender's maximum
    spendable = acc.spendable(height)
    kind = tx.kind
    if kind == TRANSFER or kind == STAKE:
        if spendable < fee + tx.amount:
            raise TxError("insufficient balance")
    elif kind == UNSTAKE:
        if acc.stake < tx.amount:
            raise TxError("insufficient deposit")
        if spendable < fee:
            raise TxError("insufficient balance for fee")
        if len(acc.unbonding) >= p.max_unbonding_entries:
            raise TxError("too many pending withdrawals")
    elif kind == TICKET:
        epoch = epoch_of(p, height)
        if tx.ticket_epoch != epoch:
            raise TxError("ticket for another epoch")
        if acc.jailed or acc.stake < p.min_deposit:
            raise TxError("mining requires the minimum deposit")
        if acc.ticket_epoch == epoch:
            raise TxError("this identity already has a ticket for the epoch")
        if spendable < fee:
            raise TxError("insufficient balance for fee")
        if not polw.verify(p, state.epoch_seed, tx.sender_pub, tx.puzzle_nonce):
            raise TxError("the ticket does not solve the puzzle")
    else:
        raise TxError("unknown transaction kind")

    a = state.mut(sender)
    a.nonce += 1
    if kind == TRANSFER:
        a.balance -= fee + tx.amount
        state.mut(tx.to).balance += tx.amount
    elif kind == STAKE:
        a.balance -= fee + tx.amount
        a.stake += tx.amount
        a.pubkey = tx.sender_pub
    elif kind == UNSTAKE:
        a.balance -= fee
        a.stake -= tx.amount
        release = height + p.unbonding_blocks
        a.unbonding += ((tx.amount, release),)
        state.queue_add(release, sender)
    else:
        a.balance -= fee
        a.ticket_epoch = epoch
        state.tickets += (sender,)
        if tx.ticket_candidate:
            state.candidates += (sender,)
    burned = fee_burn(p, height, fee)
    state.burn(burned)
    return fee - burned
