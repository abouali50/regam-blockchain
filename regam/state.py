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

Shards: a state holds the accounts of ONE shard. Coins sent to an account of
another shard leave this state as a numbered receipt (`exported`), and coins
arriving from another shard enter it when their receipt is credited (`imported`).
Receipts between two shards are numbered, so each is credited once, in order.
"""
from __future__ import annotations

from . import beacon, polw
from .codec import Writer
from .config import block_reward, epoch_of, fee_burn, is_epoch_start
from .crypto import ADDR_LEN, HASH_LEN, ZERO_HASH, h, leaf_hash, node_hash
from .shard import Receipt, shard_of
from .upgrades import (CALL_TOKENS, CONTRACT_NFTS, CONTRACTS, CREATE_FEE, DEPOSIT_SHARES, MANDATE_LOCK, POLW2, TOKENS,
                       fee_at)
from . import nfts, tokens
from .rsvm import contracts as rsvm
from .transaction import (COLLECTION_CLOSE, COLLECTION_CREATE, CONTRACT_CALL, CONTRACT_CALL_NFT,
                          CONTRACT_CALL_TOKEN,
                          CONTRACT_DEPLOY,
                          CONTRACT_KINDS, NFT_BURN, NFT_KINDS, NFT_MINT, NFT_TRANSFER, STAKE,
                          TICKET, TOKEN_BURN, TOKEN_CLOSE, TOKEN_CREATE, TOKEN_KINDS, TOKEN_MINT,
                          TOKEN_TRANSFER, TRANSFER, UNSTAKE, Transaction, TxError)

TREE_DEPTH = 16
BUCKETS = 1 << TREE_DEPTH
EMPTY_BUCKET = h(b"regam/bucket")


class Account:
    __slots__ = ("balance", "nonce", "stake", "jailed", "pubkey", "unbonding", "vesting",
                 "ticket_epoch", "barred_until", "strikes")

    def __init__(self, balance: int = 0, nonce: int = 0, stake: int = 0, jailed: bool = False,
                 pubkey: bytes = b"", unbonding: tuple = (), vesting: tuple = (),
                 ticket_epoch: int = -1, barred_until: int = 0, strikes: int = 0) -> None:
        self.balance = balance
        self.nonce = nonce
        self.stake = stake                # locked deposit
        self.jailed = jailed
        self.pubkey = pubkey              # recorded when the account makes a deposit
        self.unbonding = unbonding        # tuple of (amount, release_height)
        self.vesting = vesting            # () or (amount, cliff_height, end_height)
        self.ticket_epoch = ticket_epoch  # last epoch in which this identity mined a ticket
        self.barred_until = barred_until  # first epoch it may sit again after it stopped voting
        self.strikes = strikes            # times it was put aside for not voting

    def copy(self) -> "Account":
        return Account(self.balance, self.nonce, self.stake, self.jailed, self.pubkey,
                       self.unbonding, self.vesting, self.ticket_epoch, self.barred_until,
                       self.strikes)

    def is_empty(self) -> bool:
        # A used account (nonce > 0) is never pruned: dropping its nonce would
        # let its old transactions be replayed.
        return not (self.balance or self.nonce or self.stake or self.jailed
                    or self.unbonding or self.vesting or self.strikes)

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
        w.u64(self.ticket_epoch + 1).u64(self.barred_until).u32(self.strikes)
        return w.done()


_EMPTY = Account()  # shared read-only placeholder for unknown addresses


def bucket_of(addr: bytes) -> int:
    return int.from_bytes(addr[:2], "big")


def _bucket_hash(entries: dict[bytes, bytes] | None) -> bytes:
    if not entries:
        return EMPTY_BUCKET
    return h(b"regam/bucket", b"".join(a + entries[a] for a in sorted(entries)))


def mandate_backing(committee: tuple, committee_votes: tuple, addr: bytes, params) -> int:
    """Part of a deposit that backs the votes of a sitting committee member: it
    stays locked until the member leaves the committee (0 for anyone else)."""
    try:
        i = committee.index(addr)
    except ValueError:
        return 0
    return committee_votes[i] * params.min_deposit


def votes_of(deposit: int, params) -> int:
    """Votes a locked deposit gives in the committee: one per `min_deposit`, capped."""
    return min(deposit // params.min_deposit, params.max_lottery_entries)


def draw_committee(candidates: dict[bytes, int], seed: bytes, params) -> tuple[tuple, tuple]:
    """Committee of an epoch: its members (sorted) and the votes of each.

    A vote costs `min_deposit` locked, so what weighs is the deposit, not the
    number of identities. While there are at most `committee_max` candidates
    they all sit with all their votes: nothing is left to chance. Beyond that,
    `committee_max` votes are drawn among all the votes of the candidates: each
    vote is hashed with the seed and the smallest hashes win, so an identity
    holds as many votes as it has winning ones. Integers only, so every node
    computes the same committee.
    """
    votes = {a: votes_of(deposit, params) for a, deposit in candidates.items()}
    votes = {a: n for a, n in votes.items() if n > 0}
    if len(votes) > params.committee_max:
        scored = sorted((h(b"regam/lottery", seed, a, j.to_bytes(4, "big")), a)
                        for a, n in votes.items() for j in range(n))
        votes = {}
        for _, a in scored[:params.committee_max]:
            votes[a] = votes.get(a, 0) + 1
    members = tuple(sorted(votes))
    return members, tuple(votes[a] for a in members)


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
    def __init__(self, params, shard_id: int = 0) -> None:
        if not 0 <= shard_id < params.shard_count:
            raise ValueError("no such shard")
        self.params = params
        self.shard_id = shard_id
        self.accounts: dict[bytes, Account] = {}
        self.queue: dict[int, tuple] = {}     # release height -> addresses unbonding
        # Records other than accounts (native tokens and their balances, tokens.py):
        # key (32 bytes, derived by hash) -> bytes. Same Merkle tree as the accounts.
        self.records: dict[bytes, bytes] = {}
        # --- scalars (all committed in the state root)
        self.total_supply = 0                 # coins on this shard (accounts + ticket pool)
        self.burned = 0
        self.minted = 0                       # created by block rewards so far
        self.ticket_pool = 0                  # miners' share of the current epoch
        self.epoch_seed = ZERO_HASH           # puzzle seed of the current epoch
        self.committee: tuple = ()            # addresses sitting in the committee this epoch
        self.committee_votes: tuple = ()      # votes of each of them, in the same order
        self.committee_missed: tuple = ()     # blocks in a row each of them did not sign
        self.excluded_votes = 0               # votes put aside this epoch for not voting
        self.epoch = 0                        # epoch of the block being executed
        self.tickets: tuple = ()              # identities with a valid ticket this epoch
        self.candidates: tuple = ()           # those of them standing for the committee
        self.exported = 0                     # coins sent to other shards so far
        self.imported = 0                     # coins received from other shards so far
        self.outbox: tuple = (0,) * params.shard_count   # receipts sent to each shard
        self.inbox: tuple = (0,) * params.shard_count    # receipts credited from each shard
        self.receipts: list = []              # receipts emitted by the block being executed
        # --- machinery
        self._tree = StateTree()
        self._buckets: dict[int, dict[bytes, bytes]] = {}
        self._dirty: set[bytes] = set()
        self._dirty_records: set[bytes] = set()
        self._jrecords: dict[bytes, bytes | None] | None = None
        self._journal: dict[bytes, Account | None] | None = None
        self._jqueue: dict[int, tuple | None] | None = None
        self._jscalars: tuple | None = None
        # First height of each rule added after the network started (upgrades.py).
        # Not part of the state root: it is fixed by the code and the genesis.
        self.activations: dict[str, int] = {}
        # The fee burned to create a token or a collection, over time (upgrades.py).
        self.create_fees: tuple[tuple[int, int], ...] = ((0, CREATE_FEE),)
        # --- the block being executed, for smart contracts (rsvm/); not in the root
        self.block_timestamp_ms = 0           # what a contract reads as TIMESTAMP
        self.block_gas_used = 0               # gas of the contract transactions so far
        self.receipts_rsvm: list = []         # what each contract transaction did

    def rule(self, name: str, height: int) -> bool:
        """Does the rule `name` (see upgrades.py) apply to the block at `height`?"""
        return height >= self.activations.get(name, 0)

    def nft_calls(self, height: int) -> bool:
        """May a contract of the block at `height` handle unique pieces (rule
        CONTRACT_NFTS)? Only where contracts, pieces and the calls that join tokens
        exist too: the rule adds to the three others and has no meaning without them."""
        return all(self.rule(name, height) for name in (CONTRACT_NFTS, CALL_TOKENS, CONTRACTS, TOKENS))

    def create_fee(self, height: int) -> int:
        """The fee burned to create a token or a collection in the block at `height`."""
        return fee_at(self.create_fees, height)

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

    def record(self, key: bytes) -> bytes | None:
        return self.records.get(key)

    def committed_record(self, key: bytes) -> bytes | None:
        """The record in the last committed state, ignoring an open snapshot."""
        if self._jrecords is not None and key in self._jrecords:
            return self._jrecords[key]
        return self.records.get(key)

    def set_record(self, key: bytes, value: bytes | None) -> None:
        """Write a record, or remove it (None). Rolled back with the open snapshot."""
        if self._jrecords is not None and key not in self._jrecords:
            self._jrecords[key] = self.records.get(key)
        if value is None:
            self.records.pop(key, None)
        else:
            self.records[key] = value
        self._dirty_records.add(key)

    def _scalars(self) -> tuple:
        return (self.total_supply, self.burned, self.minted, self.ticket_pool,
                self.epoch_seed, self.committee, self.tickets, self.candidates,
                self.exported, self.imported, self.outbox, self.inbox, self.committee_votes,
                self.committee_missed, self.excluded_votes, self.epoch)

    def committed_scalars(self) -> dict:
        """The scalars of the last committed state, ignoring an open snapshot."""
        s = self._jscalars if self._jscalars is not None else self._scalars()
        return {"total_supply": s[0], "burned": s[1], "minted": s[2], "ticket_pool": s[3],
                "epoch_seed": s[4], "committee": s[5], "tickets": s[6], "candidates": s[7],
                "exported": s[8], "imported": s[9], "outbox": s[10], "inbox": s[11],
                "committee_votes": s[12], "committee_missed": s[13],
                "excluded_votes": s[14], "epoch": s[15]}

    # ------------------------------------------------------- snapshot / rollback
    def snapshot(self) -> None:
        if self._journal is not None:
            raise RuntimeError("snapshot already open")
        self._journal, self._jqueue, self._jrecords = {}, {}, {}
        self._jscalars = self._scalars()

    def commit(self) -> None:
        self._journal = self._jqueue = self._jscalars = self._jrecords = None

    def revert(self) -> None:
        if self._journal is None:
            return
        for addr, original in self._journal.items():
            if original is None:
                self.accounts.pop(addr, None)
            else:
                self.accounts[addr] = original
            self._dirty.add(addr)
        for key, original in self._jrecords.items():
            if original is None:
                self.records.pop(key, None)
            else:
                self.records[key] = original
            self._dirty_records.add(key)
        for height, original in self._jqueue.items():
            if original is None:
                self.queue.pop(height, None)
            else:
                self.queue[height] = original
        (self.total_supply, self.burned, self.minted, self.ticket_pool,
         self.epoch_seed, self.committee, self.tickets, self.candidates,
         self.exported, self.imported, self.outbox, self.inbox,
         self.committee_votes, self.committee_missed, self.excluded_votes,
         self.epoch) = self._jscalars
        self.receipts = []
        self.receipts_rsvm = []
        self.block_gas_used = 0
        self.commit()

    def _queue_touch(self, height: int) -> None:
        if self._jqueue is not None and height not in self._jqueue:
            self._jqueue[height] = self.queue.get(height)

    # --------------------------------------------------------------- commitment
    def _flush(self) -> None:
        if not self._dirty and not self._dirty_records:
            return
        changed: dict[int, bytes] = {}
        for key in self._dirty_records:
            value = self.records.get(key)
            idx = bucket_of(key)
            bucket = self._buckets.get(idx)
            if value is None:
                if bucket is not None:
                    bucket.pop(key, None)
            else:
                if bucket is None:
                    bucket = self._buckets[idx] = {}
                bucket[key] = leaf_hash(b"regam/record" + value)
            changed[idx] = b""
        self._dirty_records.clear()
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
        w.raw(h(b"regam/committee", b"".join(
            a + n.to_bytes(4, "big") + m.to_bytes(4, "big")
            for a, n, m in zip(self.committee, self.committee_votes, self.committee_missed))))
        w.u32(self.excluded_votes)
        w.raw(h(b"regam/tickets", b"".join(self.tickets)))
        w.raw(h(b"regam/candidates", b"".join(self.candidates)))
        w.u32(self.shard_id).u128(self.exported).u128(self.imported)
        for count in self.outbox + self.inbox:
            w.u64(count)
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
        return (acc.stake >= self.params.min_deposit and not acc.jailed and bool(acc.pubkey)
                and acc.barred_until <= self.epoch)

    def note_votes(self, height: int, signers) -> None:
        """Count who signed the previous block: its votes travel in this one.

        A member that misses `max_missed_votes` blocks in a row is put aside. It
        pays no fine: it leaves the committee at once, so its silent votes stop
        weighing on the quorum, and it may not sit again for `exclusion_epochs`
        (doubled each time it happens again). Never more than a third of the
        votes in one epoch: past that the chain would have stopped anyway, and a
        fault in this count must not be able to empty the committee."""
        p = self.params
        if height < 2 or not p.max_missed_votes or is_epoch_start(p, height - 1):
            return   # the first block of an epoch is voted by the committee of the epoch before
        epoch = epoch_of(p, height)
        total = sum(self.committee_votes)
        missed = list(self.committee_missed)
        for i, addr in enumerate(self.committee):
            if addr in signers:
                missed[i] = 0
                continue
            if not self.eligible(self.get(addr)):
                continue
            missed[i] += 1
            if missed[i] < p.max_missed_votes:
                continue
            missed[i] = 0
            votes = self.committee_votes[i]
            if (self.excluded_votes + votes) * 3 < total:
                acc = self.mut(addr)
                acc.barred_until = epoch + min(p.exclusion_epochs << acc.strikes,
                                               p.exclusion_epochs_max)
                acc.strikes += 1
                self.excluded_votes += votes
        self.committee_missed = tuple(missed)

    def validator_set(self) -> dict[bytes, int]:
        """Committee members able to vote now, with the votes each one holds."""
        get = self.get
        return {a: n for a, n in zip(self.committee, self.committee_votes)
                if self.eligible(get(a))}

    def _roll_beacon(self, closed_epoch: int) -> bytes:
        """Fold the values revealed in the epoch that just closed into the beacon."""
        previous, mix = beacon.read_beacon(self.record(beacon.BEACON_KEY))
        value = beacon.roll(previous, closed_epoch, mix)
        self.set_record(beacon.BEACON_KEY, value + beacon.ZERO)
        return value

    def _close_epoch(self, seed: bytes, epoch_start: int = 0) -> None:
        """Pay the miners of the epoch that just ended, then draw the committee
        of the next epoch among those of them who stood as candidates."""
        p = self.params
        miners = self.tickets
        get = self.get
        if self.rule(DEPOSIT_SHARES, epoch_start):
            # One share per whole `min_deposit` still locked now, with no cap: an
            # address of 5 000 earns what five addresses of 1 000 earn (upgrades.py).
            shares = [get(addr).stake // p.min_deposit for addr in miners]
            total = sum(shares)
            if total and self.ticket_pool >= total:
                unit = self.ticket_pool // total
                for addr, n in zip(miners, shares):
                    if n:
                        self.mut(addr).balance += unit * n
                self.ticket_pool -= unit * total      # the remainder stays for the next epoch
        elif miners and self.ticket_pool >= len(miners):
            share = self.ticket_pool // len(miners)
            for addr in miners:
                self.mut(addr).balance += share
            self.ticket_pool -= share * len(miners)   # the remainder stays for the next epoch
        candidates = {a: get(a).stake for a in self.candidates if self.eligible(get(a))}
        if len(candidates) >= p.committee_min:
            self.committee, self.committee_votes = draw_committee(candidates, seed, p)
        elif self.rule(MANDATE_LOCK, epoch_start):
            # Too few candidates: the previous committee stays, but no member keeps
            # more votes than its deposit covers now (review of 8 December, point 2).
            capped = tuple(min(n, votes_of(get(a).stake, p))
                           for a, n in zip(self.committee, self.committee_votes))
            if sum(capped) > 0:
                self.committee_votes = capped
        # otherwise too few candidates qualified: the previous committee stays
        self.committee_missed = (0,) * len(self.committee)
        self.excluded_votes = 0

    # ------------------------------------------------------------ block lifecycle
    def begin_block(self, height: int, parent_hash: bytes, timestamp_ms: int = 0) -> None:
        self.receipts = []
        self.receipts_rsvm = []
        self.block_gas_used = 0
        self.block_timestamp_ms = timestamp_ms
        self.epoch = epoch_of(self.params, height)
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
                seed = parent_hash
                if self.rule(POLW2, height):
                    # The draw uses the random beacon, never a block hash (beacon.py).
                    seed = self._roll_beacon(epoch_of(self.params, height) - 1)
                self._close_epoch(seed, height)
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

    # -------------------------------------------------------------------- shards
    def send_out(self, sender: bytes, recipient: bytes, amount: int) -> None:
        """The amount leaves this shard: record the receipt its destination will credit."""
        dest = shard_of(recipient, self.params.shard_count)
        seq = self.outbox[dest]
        self.receipts.append(Receipt(self.shard_id, dest, seq, sender, recipient, amount))
        self.outbox = self.outbox[:dest] + (seq + 1,) + self.outbox[dest + 1:]
        self.total_supply -= amount
        self.exported += amount

    def credit_receipt(self, r: Receipt) -> None:
        """Credit a receipt coming from another shard. The caller has checked the
        proof that its source block contains it; the numbering is checked here, so
        a receipt is credited exactly once and none is skipped."""
        count = self.params.shard_count
        if r.dest != self.shard_id or r.source == self.shard_id or not 0 <= r.source < count:
            raise TxError("receipt for another shard")
        if shard_of(r.recipient, count) != self.shard_id:
            raise TxError("the recipient of the receipt lives on another shard")
        if r.seq != self.inbox[r.source]:
            raise TxError(f"receipt out of order: expected number {self.inbox[r.source]} "
                          f"from shard {r.source}, got {r.seq}")
        if r.amount <= 0:
            raise TxError("empty receipt")
        self.mut(r.recipient).balance += r.amount
        self.inbox = self.inbox[:r.source] + (r.seq + 1,) + self.inbox[r.source + 1:]
        self.total_supply += r.amount
        self.imported += r.amount


MAX_PROOF_ENTRIES = 1 << 20     # far more accounts than one bucket holds in practice


def verify_account_proof(root: bytes, addr: bytes, proof: dict) -> bool:
    """Check `proof` (from State.prove) against a state root from a block header.

    The bucket hash commits to the plain concatenation of its (address, leaf)
    pairs, so the pairs are checked to be in their only canonical form first:
    32-byte addresses of this bucket, strictly increasing, each with a 32-byte
    leaf. Without it, the same bytes cut differently (an address glued to its
    leaf, say) hash the same and prove a present account absent (security
    review, December 2026)."""
    try:
        if len(proof["bucket"]) > MAX_PROOF_ENTRIES or len(proof["siblings"]) != TREE_DEPTH:
            return False
        pairs = list(proof["bucket"])
        siblings = list(proof["siblings"])
        meta = proof["meta"]
        account = proof["account"]
    except (KeyError, TypeError):
        return False
    if len(addr) != ADDR_LEN or len(pairs) > MAX_PROOF_ENTRIES or len(siblings) != TREE_DEPTH:
        return False
    if not isinstance(meta, bytes) or not (account is None or isinstance(account, bytes)):
        return False
    want, prev = bucket_of(addr), None
    for pair in pairs:
        if not isinstance(pair, (tuple, list)) or len(pair) != 2:
            return False
        a, leaf = pair
        if not (isinstance(a, bytes) and isinstance(leaf, bytes)
                and len(a) == ADDR_LEN and len(leaf) == HASH_LEN):
            return False
        if bucket_of(a) != want or (prev is not None and a <= prev):
            return False
        prev = a
    if any(not isinstance(s, bytes) or len(s) != HASH_LEN for s in siblings):
        return False
    entries = dict(pairs)
    if account is None:
        if addr in entries:
            return False
    elif entries.get(addr) != leaf_hash(account):
        return False
    cur, idx = _bucket_hash(entries), BUCKETS + bucket_of(addr)
    for sibling in siblings:
        cur = node_hash(sibling, cur) if idx & 1 else node_hash(cur, sibling)
        idx >>= 1
    return h(b"regam/state", cur, meta) == root


def ticket_parts(params, tx: Transaction) -> tuple[bytes, int, bytes]:
    """A version 2 ticket's puzzle proof, beacon mode and beacon value."""
    proof = tx.ticket_proof
    n = polw.proof_len(params)
    if len(proof) != n + beacon.PART_LEN:
        raise TxError("malformed ticket")
    return proof[:n], proof[n], proof[n + 1:]


def check_ticket2(state: State, tx: Transaction, sender: bytes, epoch: int,
                  onion_raw: bytes | None = None, seed: bytes | None = None) -> None:
    """The puzzle and the beacon part of a version 2 ticket (rule POLW2)."""
    proof, mode, value = ticket_parts(state.params, tx)
    if not polw.verify2(state.params, state.epoch_seed if seed is None else seed, sender, proof):
        raise TxError("the ticket does not solve the puzzle")
    if onion_raw is None:
        onion_raw = state.record(beacon.onion_key(sender))
    try:
        beacon.check(beacon.read_onion(onion_raw), epoch, mode, value)
    except beacon.BeaconError as e:
        raise TxError(str(e)) from e


def record_beacon_part(state: State, tx: Transaction, sender: bytes, epoch: int) -> None:
    """A miner's chain moves on; a revealed value is folded into the epoch's mix."""
    _, mode, value = ticket_parts(state.params, tx)
    key = beacon.onion_key(sender)
    if mode == beacon.ANCHOR:
        state.set_record(key, beacon.write_onion(epoch, epoch, value))
        return
    anchor_epoch = beacon.read_onion(state.record(key))[0]
    state.set_record(key, beacon.write_onion(anchor_epoch, epoch, value))
    current, mix = beacon.read_beacon(state.record(beacon.BEACON_KEY))
    mix = beacon.xor(mix, beacon.contribution(sender, epoch, value))
    state.set_record(beacon.BEACON_KEY, current + mix)


def apply_tx(state: State, tx: Transaction, base_fee: int, height: int) -> int:
    """Apply one transaction. All checks happen before any mutation, so a failing
    transaction leaves the state untouched. Returns the part of the fee owed to
    the block proposer (the rest is burned)."""
    p = state.params
    if tx.chain_id != p.chain_id:
        raise TxError("wrong chain id")
    sender = tx.sender
    shards = p.shard_count
    if shards > 1 and shard_of(sender, shards) != state.shard_id:
        # An account is debited on its own shard only: this is also what stops
        # a transaction from being replayed on another shard.
        raise TxError("the sender's account lives on another shard")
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
        if state.rule(MANDATE_LOCK, height) and acc.stake - tx.amount < mandate_backing(
                state.committee, state.committee_votes, sender, p):
            raise TxError("this deposit backs the votes of a committee member: "
                          "it can be withdrawn once the member leaves the committee")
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
        if state.rule(POLW2, height):
            check_ticket2(state, tx, sender, epoch)
        elif not polw.verify(p, state.epoch_seed, tx.sender_pub, tx.puzzle_nonce):
            raise TxError("the ticket does not solve the puzzle")
    elif kind in TOKEN_KINDS and state.rule(TOKENS, height):
        if shards > 1:
            raise TxError("tokens are not available on a network with several shards")
        if kind == TOKEN_CREATE:
            if spendable < fee + state.create_fee(height):
                raise TxError("insufficient balance for the creation fee")
            try:
                decimals, is_open, symbol, name = tokens.parse_create(tx.payload)
            except tokens.TokenError as e:
                raise TxError(str(e)) from e
            tid = tokens.token_id(sender, tx.nonce)
            if state.record(tokens.token_key(tid)) is not None:
                raise TxError("this token already exists")
        else:
            if spendable < fee:
                raise TxError("insufficient balance for fee")
            tid = tx.payload
            token = tokens.get_token(state, tid)
            if token is None:
                raise TxError("unknown token")
            if kind in (TOKEN_MINT, TOKEN_CLOSE):
                if token.creator != sender:
                    raise TxError("only the creator of a token may issue it or close its issue")
                if not token.open:
                    raise TxError("the issue of this token is closed")
                if token.supply + tx.amount > tokens.MAX_SUPPLY:
                    raise TxError("the token would exceed the largest supply")
            elif tokens.balance_of(state, tid, sender) < tx.amount:
                raise TxError("insufficient token balance")
    elif kind in NFT_KINDS and state.rule(TOKENS, height):
        if shards > 1:
            raise TxError("collections are not available on a network with several shards")
        try:
            if kind == COLLECTION_CREATE:
                if spendable < fee + state.create_fee(height):
                    raise TxError("insufficient balance for the creation fee")
                symbol, name = nfts.parse_collection(tx.payload)
                cid = nfts.collection_id(sender, tx.nonce)
                if state.record(nfts.collection_key(cid)) is not None:
                    raise TxError("this collection already exists")
            else:
                if spendable < fee:
                    raise TxError("insufficient balance for fee")
                if kind == NFT_MINT:
                    cid, digest, label = nfts.parse_piece(tx.payload)
                elif kind == COLLECTION_CLOSE:
                    cid = tx.payload
                else:
                    cid, number = nfts.split_piece_id(tx.payload)
                collection = nfts.get_collection(state, cid)
                if collection is None:
                    raise TxError("unknown collection")
                if kind in (NFT_MINT, COLLECTION_CLOSE):
                    if collection.creator != sender:
                        raise TxError("only the creator of a collection may add a piece or close it")
                    if not collection.open:
                        raise TxError("this collection is closed")
                    if kind == NFT_MINT and collection.minted >= nfts.MAX_PIECES:
                        raise TxError("this collection is full")
                else:
                    piece = nfts.get_piece(state, cid, number)
                    if piece is None:
                        raise TxError("unknown piece")
                    if piece.owner != sender:
                        raise TxError("only the owner of a piece may give it or destroy it")
        except nfts.NftError as e:
            raise TxError(str(e)) from e
    elif kind in CONTRACT_KINDS and state.rule(CONTRACTS, height) and (
            kind != CONTRACT_CALL_TOKEN
            or (state.rule(CALL_TOKENS, height) and state.rule(TOKENS, height))) and (
            kind != CONTRACT_CALL_NFT or state.nft_calls(height)):
        # Smart contracts (rsvm/contracts.py). Everything that can be refused is
        # refused here, before anything moves; once the code runs, the transaction
        # is included whatever the code does, and pays the gas it used.
        # A call that joins tokens exists only under the rule CALL_TOKENS: before it,
        # it falls through to "unknown transaction kind" below, as it always did.
        # The same for a call that joins a piece and the rule CONTRACT_NFTS.
        if shards > 1:
            raise TxError("contracts are not available on a network with several shards")
        gas_limit = rsvm.gas_limit_of(tx.fee, base_fee)
        if kind == CONTRACT_DEPLOY:
            try:
                init, runtime, args = rsvm.parse_deploy(tx.payload)
            except rsvm.ContractError as e:
                raise TxError(str(e)) from e
            needed = rsvm.intrinsic_gas(tx.payload, True, len(runtime))
        else:
            if not state.record(rsvm.code_key(tx.to)):
                raise TxError("no contract at this address")
            needed = rsvm.intrinsic_gas(tx.payload, False,
                                        joins_tokens=kind == CONTRACT_CALL_TOKEN,
                                        joins_piece=kind == CONTRACT_CALL_NFT)
        if gas_limit < needed:
            raise TxError("the fee does not cover the gas of the transaction")
        if state.block_gas_used + gas_limit > rsvm.BLOCK_GAS_LIMIT:
            raise TxError("the block has no gas left for this transaction")
        if spendable < base_fee + gas_limit * rsvm.GAS_PRICE + tx.amount:
            raise TxError("insufficient balance for the gas and the amount")
        if kind == CONTRACT_CALL_TOKEN:
            # The tokens joined to the call are held before anything runs, like the
            # amount: a call that could not bring them is refused, not included.
            if tokens.get_token(state, tx.call_token) is None:
                raise TxError("unknown token")
            if tokens.balance_of(state, tx.call_token, sender) < tx.call_token_amount:
                raise TxError("insufficient token balance")
        if kind == CONTRACT_CALL_NFT:
            # The same for the piece joined to the call: its sender owns it now.
            try:
                joined = nfts.get_piece(state, tx.call_piece, tx.call_piece_number)
            except nfts.NftError as e:
                raise TxError(str(e)) from e
            if joined is None:
                raise TxError("unknown piece")
            if joined.owner != sender:
                raise TxError("only the owner of a piece may join it to a call")
    else:
        raise TxError("unknown transaction kind")

    a = state.mut(sender)
    a.nonce += 1
    if kind == TRANSFER:
        a.balance -= fee + tx.amount
        if shards > 1 and shard_of(tx.to, shards) != state.shard_id:
            state.send_out(sender, tx.to, tx.amount)
        else:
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
    elif kind == TOKEN_CREATE:
        # The creation fee is burned in full; the whole supply goes to the creator.
        created = state.create_fee(height)
        a.balance -= fee + created
        state.burn(created)
        tokens.put_token(state, tid, tokens.Token(
            sender, tx.amount, decimals, symbol, name, height, is_open))
        tokens.set_balance(state, tid, sender, tx.amount)
    elif kind == TOKEN_TRANSFER:
        a.balance -= fee
        tokens.set_balance(state, tid, sender, tokens.balance_of(state, tid, sender) - tx.amount)
        tokens.set_balance(state, tid, tx.to, tokens.balance_of(state, tid, tx.to) + tx.amount)
    elif kind == TOKEN_MINT:
        a.balance -= fee
        token.supply += tx.amount
        tokens.put_token(state, tid, token)
        tokens.set_balance(state, tid, tx.to, tokens.balance_of(state, tid, tx.to) + tx.amount)
    elif kind == TOKEN_BURN:
        a.balance -= fee
        token.supply -= tx.amount
        tokens.put_token(state, tid, token)
        tokens.set_balance(state, tid, sender, tokens.balance_of(state, tid, sender) - tx.amount)
    elif kind == TOKEN_CLOSE:
        a.balance -= fee
        token.open = False
        tokens.put_token(state, tid, token)
    elif kind == COLLECTION_CREATE:
        # Same burned fee as a token; the collection starts open and empty.
        created = state.create_fee(height)
        a.balance -= fee + created
        state.burn(created)
        nfts.put_collection(state, cid, nfts.Collection(sender, symbol, name, height))
    elif kind == NFT_MINT:
        a.balance -= fee
        collection.minted += 1            # the number of the new piece, never given again
        collection.live += 1
        nfts.put_collection(state, cid, collection)
        nfts.put_piece(state, cid, collection.minted, nfts.Piece(tx.to, digest, label))
    elif kind == NFT_TRANSFER:
        a.balance -= fee
        piece.owner = tx.to
        nfts.put_piece(state, cid, number, piece)
    elif kind == NFT_BURN:
        a.balance -= fee
        collection.live -= 1
        nfts.put_collection(state, cid, collection)
        nfts.put_piece(state, cid, number, None)
    elif kind == COLLECTION_CLOSE:
        a.balance -= fee
        collection.open = False
        nfts.put_collection(state, cid, collection)
    elif kind in CONTRACT_KINDS:
        # The machine moves the amount itself and writes the state only if the code
        # ends well; the sender then pays the block fee plus the gas actually used.
        if kind == CONTRACT_DEPLOY:
            receipt = rsvm.run_deploy(state, tx, height, gas_limit, init, runtime, args)
        else:
            receipt = rsvm.run_call(state, tx, height, gas_limit)
        fee = base_fee + receipt.gas_used * rsvm.GAS_PRICE
        a.balance -= fee
        state.block_gas_used += receipt.gas_used
        state.receipts_rsvm.append(receipt)
    else:
        a.balance -= fee
        a.ticket_epoch = epoch
        state.tickets += (sender,)
        if tx.ticket_candidate:
            state.candidates += (sender,)
        if state.rule(POLW2, height):
            record_beacon_part(state, tx, sender, epoch)
    burned = fee_burn(p, height, fee)
    state.burn(burned)
    return fee - burned
