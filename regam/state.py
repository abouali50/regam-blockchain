"""World state: accounts, staking, and an incrementally updated Merkle commitment.

The state root is recomputed only for the accounts a block touched (bucketed
Merkle tree, 65,536 buckets), so its cost follows block size, not total state
size. A journal lets a node execute a proposed block speculatively and roll it
back if consensus does not commit it.
"""
from __future__ import annotations

from .codec import Writer
from .crypto import h, leaf_hash, node_hash
from .transaction import STAKE, TRANSFER, UNSTAKE, Transaction, TxError

TREE_DEPTH = 16
BUCKETS = 1 << TREE_DEPTH
EMPTY_BUCKET = h(b"regam/bucket")


class Account:
    __slots__ = ("balance", "nonce", "stake", "jailed", "pubkey", "unbonding")

    def __init__(self, balance: int = 0, nonce: int = 0, stake: int = 0,
                 jailed: bool = False, pubkey: bytes = b"",
                 unbonding: tuple = ()) -> None:
        self.balance = balance
        self.nonce = nonce
        self.stake = stake
        self.jailed = jailed
        self.pubkey = pubkey          # recorded when the account stakes
        self.unbonding = unbonding    # tuple of (amount, release_height)

    def copy(self) -> "Account":
        return Account(self.balance, self.nonce, self.stake, self.jailed,
                       self.pubkey, self.unbonding)

    def is_empty(self) -> bool:
        # A used account (nonce > 0) is never pruned: dropping its nonce would
        # let its old transactions be replayed.
        return not (self.balance or self.nonce or self.stake or self.jailed or self.unbonding)

    def total(self) -> int:
        return self.balance + self.stake + sum(a for a, _ in self.unbonding)

    def encode(self) -> bytes:
        w = Writer()
        w.u128(self.balance).u64(self.nonce).u128(self.stake).u8(1 if self.jailed else 0)
        w.var(self.pubkey).u32(len(self.unbonding))
        for amount, release in self.unbonding:
            w.u128(amount).u64(release)
        return w.done()


_EMPTY = Account()  # shared read-only placeholder for unknown addresses


def bucket_of(addr: bytes) -> int:
    return int.from_bytes(addr[:2], "big")


def _bucket_hash(entries: dict[bytes, bytes] | None) -> bytes:
    if not entries:
        return EMPTY_BUCKET
    return h(b"regam/bucket", b"".join(a + entries[a] for a in sorted(entries)))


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
        self.total_supply = 0
        self.burned = 0
        self.queue: dict[int, tuple] = {}        # release height -> addresses unbonding
        self.validators: dict[bytes, int] = {}   # derived: address -> active stake
        self._tree = StateTree()
        self._buckets: dict[int, dict[bytes, bytes]] = {}
        self._dirty: set[bytes] = set()
        self._journal: dict[bytes, Account | None] | None = None
        self._jqueue: dict[int, tuple | None] | None = None
        self._jscalars: tuple[int, int] | None = None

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

    # ------------------------------------------------------- snapshot / rollback
    def snapshot(self) -> None:
        if self._journal is not None:
            raise RuntimeError("snapshot already open")
        self._journal, self._jqueue = {}, {}
        self._jscalars = (self.total_supply, self.burned)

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
        self.total_supply, self.burned = self._jscalars
        self.commit()

    def _queue_touch(self, height: int) -> None:
        if self._jqueue is not None and height not in self._jqueue:
            self._jqueue[height] = self.queue.get(height)

    # --------------------------------------------------------------- commitment
    def _flush(self) -> None:
        if not self._dirty:
            return
        min_stake = self.params.min_validator_stake
        changed: dict[int, bytes] = {}
        for addr in self._dirty:
            acc = self.accounts.get(addr)
            idx = bucket_of(addr)
            bucket = self._buckets.get(idx)
            if acc is None or acc.is_empty():
                self.accounts.pop(addr, None)   # no dust accounts bloating the state
                if bucket is not None:
                    bucket.pop(addr, None)
                self.validators.pop(addr, None)
            else:
                if bucket is None:
                    bucket = self._buckets[idx] = {}
                bucket[addr] = leaf_hash(acc.encode())
                if acc.stake >= min_stake and not acc.jailed and acc.pubkey:
                    self.validators[addr] = acc.stake
                else:
                    self.validators.pop(addr, None)
            changed[idx] = b""
        for idx in changed:
            bucket = self._buckets.get(idx)
            if bucket is not None and not bucket:
                del self._buckets[idx]
            changed[idx] = _bucket_hash(bucket)
        self._tree.update_many(changed)
        self._dirty.clear()

    def root(self) -> bytes:
        self._flush()
        return state_root(self._tree.root, self.total_supply, self.burned)

    def validator_set(self) -> dict[bytes, int]:
        self._flush()
        return dict(self.validators)

    def prove(self, addr: bytes) -> dict:
        """Merkle proof of an account (or of its absence) for light clients."""
        self._flush()
        idx = bucket_of(addr)
        acc = self.accounts.get(addr)
        return {
            "account": acc.encode() if acc is not None else None,
            "bucket": sorted(self._buckets.get(idx, {}).items()),
            "siblings": self._tree.siblings(idx),
            "total_supply": self.total_supply,
            "burned": self.burned,
        }

    # ------------------------------------------------------------ block lifecycle
    def begin_block(self, height: int) -> None:
        """Release stake whose unbonding period has ended."""
        addrs = self.queue.get(height)
        if not addrs:
            return
        self._queue_touch(height)
        del self.queue[height]
        for addr in addrs:
            acc = self.mut(addr)
            acc.balance += sum(a for a, r in acc.unbonding if r <= height)
            acc.unbonding = tuple((a, r) for a, r in acc.unbonding if r > height)

    def end_block(self, proposer: bytes, tips: int) -> None:
        if tips:
            self.mut(proposer).balance += tips
        reward = min(self.params.block_reward, self.params.max_supply - self.total_supply)
        if reward > 0:
            self.mut(proposer).balance += reward
            self.total_supply += reward

    def burn(self, amount: int) -> None:
        self.total_supply -= amount
        self.burned += amount

    def queue_add(self, height: int, addr: bytes) -> None:
        self._queue_touch(height)
        self.queue[height] = self.queue.get(height, ()) + (addr,)

    def slash(self, addr: bytes) -> int:
        """Burn a fraction of active and unbonding stake, and jail the validator."""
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
        return sum(a.total() for a in self.accounts.values()) == self.total_supply


def state_root(tree_root: bytes, total_supply: int, burned: int) -> bytes:
    return h(b"regam/state", tree_root, total_supply.to_bytes(16, "big"),
             burned.to_bytes(16, "big"))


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
    return state_root(cur, proof["total_supply"], proof["burned"]) == root


def apply_tx(state: State, tx: Transaction, base_fee: int, height: int) -> int:
    """Apply one transaction. All checks happen before any mutation, so a failing
    transaction leaves the state untouched. Returns the tip owed to the proposer.

    Fee model (EIP-1559 style): `base_fee` is burned, the tip goes to the proposer.
    """
    p = state.params
    if tx.chain_id != p.chain_id:
        raise TxError("wrong chain id")
    sender = tx.sender
    acc = state.get(sender)
    if tx.nonce != acc.nonce:
        raise TxError(f"bad nonce: expected {acc.nonce}, got {tx.nonce}")
    if tx.max_fee < base_fee:
        raise TxError("max_fee below the block base fee")
    tip = min(tx.tip, tx.max_fee - base_fee)
    fee = base_fee + tip
    if tx.kind == UNSTAKE:
        if acc.stake < tx.amount:
            raise TxError("insufficient stake")
        if acc.balance < fee:
            raise TxError("insufficient balance for fee")
        if len(acc.unbonding) >= p.max_unbonding_entries:
            raise TxError("too many pending unbondings")
    elif tx.kind in (TRANSFER, STAKE):
        if acc.balance < fee + tx.amount:
            raise TxError("insufficient balance")
    else:
        raise TxError("unknown transaction kind")

    a = state.mut(sender)
    a.nonce += 1
    if tx.kind == TRANSFER:
        a.balance -= fee + tx.amount
        state.mut(tx.to).balance += tx.amount
    elif tx.kind == STAKE:
        a.balance -= fee + tx.amount
        a.stake += tx.amount
        a.pubkey = tx.sender_pub
    else:
        a.balance -= fee
        a.stake -= tx.amount
        release = height + p.unbonding_blocks
        a.unbonding += ((tx.amount, release),)
        state.queue_add(release, sender)
    state.burn(base_fee)
    return tip
