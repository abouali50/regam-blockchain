"""The blockchain: genesis, block construction, validation and commit."""
from __future__ import annotations

import json
import os
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict

from .block import PRECOMMIT, Block, Commit, Evidence, Header, Vote
from .codec import CodecError
from .config import CHAIN_FORMAT, MAX_SHARDS, Params, epoch_of, is_epoch_start
from .consensus import ConsensusError, is_equivocation, quorum, verify_commit
from .crypto import (ALGORITHMS, EMPTY_ROOT, PUB_LEN, ZERO_ADDR, address_from_pub, format_address, h,
                     parse_address, verify)
from .shard import CrossShard, Inbound, prove_all, receipt_root, shard_of
from .state import State, apply_tx, votes_of
from .storage import MemoryStore
from .upgrades import (CALL_TOKENS, CONTRACT_RECEIPTS, CONTRACTS, MANDATE_LOCK, POLW2,
                       POLW2_BLOCK_TICKETS, TOKENS, activation_heights, create_fees, recoveries)
from . import beacon, checkpoint, nfts, polw, pools, tokens
from .rsvm import contracts as rsvm
from .transaction import (CONTRACT_DEPLOY, NFT_MINT, NFT_TRANSFER, TICKET, TOKEN_CREATE, TOKEN_MINT,
                          TOKEN_TRANSFER, Transaction, TxError)


RECEIPTS_KEPT = 20_000      # contract receipts kept in memory for the API


class BlockError(Exception):
    pass


class PendingProofError(BlockError):
    """A proof this node does not have yet (the source block of a cross-shard receipt
    is not known to be final here). The block may become valid once it arrives."""


class CertificateError(BlockError):
    """The finality certificate does not prove this block (votes, height), whatever
    its body: another body under the same id would fail the same way."""


class GenesisFormatError(ValueError):
    """The genesis file was written by a version whose chain rules differ.
    `newer` tells whether that version is more recent than this code."""

    def __init__(self, found) -> None:
        super().__init__("this genesis was written by another version of REGAM, "
                         "whose chain rules differ")
        self.newer = isinstance(found, int) and found > CHAIN_FORMAT


# Signature checks are independent of each other and the crypto library releases
# the interpreter lock, so they are spread over every CPU core.
_VERIFY_POOL = ThreadPoolExecutor(max_workers=os.cpu_count() or 1)
_VERIFY_CHUNK = 256


def sig_key(tx) -> bytes:
    """What the signature cache remembers: the transaction AND its signature.
    The tx id leaves the signature out (no malleability), so it cannot be the key:
    a proposer could put in a block a copy of a known transaction with a forged
    signature, accepted thanks to the cache, then rejected by every node that
    replays the chain from disk (security review, December 2026)."""
    return h(b"regam/sigok", tx.hash, tx.signature)


def _verify_chunk(txs) -> list:
    return [sig_key(tx) for tx in txs if tx.verify_signature()]


class Genesis:
    """The first state of the chain: who holds what before any block.

    `balances` are liquid coins unless the address has a `vesting` entry
    (cliff height, end height): then the whole genesis balance is frozen until
    the cliff and released linearly until the end. `validators` are the first
    committee, with their locked deposits. Everything else (60 % of the supply
    by default) can only be created later by block rewards.

    One genesis describes the whole network. With several shards, each shard
    starts with the accounts and the validators whose address lives on it.
    """

    def __init__(self, params: Params, timestamp_ms: int, balances: dict[bytes, int],
                 validators: list[tuple[bytes, int]], vesting: dict | None = None,
                 labels: dict | None = None) -> None:
        self.params = params
        self.timestamp_ms = timestamp_ms
        self.balances = dict(balances)
        self.validators = list(validators)   # (public key, deposit)
        self.vesting = dict(vesting or {})   # address -> (cliff height, end height)
        self.labels = dict(labels or {})     # address -> human-readable purpose

    def to_json(self) -> str:
        allocations = []
        for addr, amount in sorted(self.balances.items()):
            entry = {"address": format_address(addr), "amount": str(amount)}
            if addr in self.labels:
                entry["label"] = self.labels[addr]
            if addr in self.vesting:
                entry["vesting"] = {"cliff": self.vesting[addr][0], "end": self.vesting[addr][1]}
            allocations.append(entry)
        return json.dumps({
            "format": CHAIN_FORMAT,
            "params": asdict(self.params),
            "timestamp_ms": self.timestamp_ms,
            "allocations": allocations,
            "validators": [{"pubkey": pub.hex(), "deposit": str(d)} for pub, d in self.validators],
        }, indent=2)

    @classmethod
    def from_json(cls, text: str) -> "Genesis":
        d = json.loads(text)
        if d.get("format") != CHAIN_FORMAT:
            raise GenesisFormatError(d.get("format"))
        balances, vesting, labels = {}, {}, {}
        for entry in d["allocations"]:
            addr = parse_address(entry["address"])
            if addr in balances:
                raise ValueError("an address appears twice in the genesis allocations")
            balances[addr] = int(entry["amount"])
            if "label" in entry:
                labels[addr] = str(entry["label"])
            if "vesting" in entry:
                vesting[addr] = (int(entry["vesting"]["cliff"]), int(entry["vesting"]["end"]))
        validators = [(bytes.fromhex(v["pubkey"]), int(v["deposit"])) for v in d["validators"]]
        return cls(Params(**d["params"]), d["timestamp_ms"], balances, validators, vesting, labels)

    def build_state(self, shard_id: int = 0) -> State:
        """First state of one shard. The whole distribution is checked, then the
        accounts and validators living on `shard_id` are placed in its state."""
        p = self.params
        if not 1 <= p.shard_count <= MAX_SHARDS:
            raise ValueError(f"a network has between 1 and {MAX_SHARDS} shards")
        if p.max_block_inbound < 1:
            raise ValueError("a block must be able to credit at least one receipt")
        st = State(p, shard_id)
        total = 0
        for addr, amount in self.balances.items():
            if amount <= 0:
                raise ValueError("genesis amounts must be positive")
            if addr in self.vesting:
                cliff, end = self.vesting[addr]
                if not 0 <= cliff < end:
                    raise ValueError("vesting needs 0 <= cliff < end")
            total += amount
            if shard_of(addr, p.shard_count) != shard_id:
                continue
            acc = st.mut(addr)
            acc.balance += amount
            st.total_supply += amount
            if addr in self.vesting:
                acc.vesting = (amount, *self.vesting[addr])
        committee, seen = {}, set()
        for pub, deposit in self.validators:
            if len(pub) != PUB_LEN or pub[0] not in ALGORITHMS or deposit < p.min_deposit:
                raise ValueError("a genesis validator needs a valid key and the minimum deposit")
            addr = address_from_pub(pub)
            if addr in seen:
                raise ValueError("a validator appears twice in the genesis")
            seen.add(addr)
            total += deposit
            if shard_of(addr, p.shard_count) != shard_id:
                continue
            acc = st.mut(addr)
            acc.stake += deposit
            acc.pubkey = pub
            st.total_supply += deposit
            committee[addr] = votes_of(deposit, p)
        if total > p.max_supply - p.mining_reserve:
            raise ValueError("genesis allocates more than the supply outside the mining reserve")
        st.committee = tuple(sorted(committee))
        st.committee_votes = tuple(committee[a] for a in st.committee)
        st.committee_missed = (0,) * len(st.committee)
        return st

    def header(self, state: State) -> Header:
        return Header(
            chain_id=self.params.chain_id, shard_id=state.shard_id, height=0,
            parent_hash=h(b"regam/params", self.params.encode()),
            tx_root=EMPTY_ROOT, ticket_root=EMPTY_ROOT, evidence_root=EMPTY_ROOT,
            receipt_root=EMPTY_ROOT, inbound_root=EMPTY_ROOT, votes_root=EMPTY_ROOT,
            state_root=state.root(), timestamp_ms=self.timestamp_ms, proposer=ZERO_ADDR,
            base_fee=self.params.base_fee, tx_count=0,
        )


def next_base_fee(params: Params, parent: Header) -> int:
    """The fee is fixed at `base_fee`. Only when blocks are more than half full
    does a congestion surcharge build up (12.5 % per block at most), and it is
    capped at `max_fee_multiplier` times the fixed fee."""
    target = max(1, params.max_block_txs // 2)
    delta = parent.base_fee * (parent.tx_count - target) // target // 8
    if parent.tx_count > target and delta == 0:
        delta = 1
    fee = max(params.base_fee, parent.base_fee + delta)
    return min(fee, params.base_fee * params.max_fee_multiplier)


class Blockchain:
    """The chain of one shard. `cross` is its view of the other shards (which of
    their blocks are final); a network with a single shard needs none."""

    def __init__(self, genesis: Genesis, store=None, shard_id: int = 0,
                 cross: CrossShard | None = None, checkpoint_path: str | None = None) -> None:
        self.params = genesis.params
        self.shard_id = shard_id
        self.cross = cross
        self.state = genesis.build_state(shard_id)
        self.tip: Header = genesis.header(self.state)
        self.genesis_hash = self.tip.hash
        self.state.activations = activation_heights(self.genesis_hash)
        self.state.create_fees = create_fees(self.genesis_hash)
        # Restarts of a stopped chain decided by the operators (upgrades.RECOVERIES).
        self.recoveries = recoveries(self.genesis_hash)
        self.recovered_at: int | None = None
        self.store = store if store is not None else MemoryStore()
        self.sig_cache: set[bytes] = set()
        self.outgoing: dict[int, tuple] = {}  # height -> receipts that block sent to other shards
        # tx hash -> (height, receipt) of the latest contract transactions (rsvm/), for the
        # API and the explorer; a convenience, not part of the chain.
        self.receipts_rsvm: dict[bytes, tuple] = {}
        # height -> Merkle root of the contract receipts of that block, computed by every
        # node at commit (rsvm.receipts_root). Not in the header in v0: two nodes may
        # compare it through the API (second review, December 2026).
        self.rsvm_roots: dict[int, bytes] = {}
        # height -> (execution time in ms, gas of its contract transactions, how the
        # block came: "construit" by this node, "valide" from a proposal, "rejeu" from
        # disk at start): what this node measured; a local figure, not consensus.
        self.block_metrics: dict[int, tuple[float, int, str]] = {}
        self._replaying = False
        self._inbound_ok: set[bytes] = set()  # receipts whose proof was already checked
        self._pending: bytes | None = None   # block executed speculatively, not yet final
        self._pending_raw: bytes | None = None   # ... and its exact bytes: what is stored
        # The votes that finalized the tip, and the committee that cast them: the next
        # block carries these votes, so that the chain records who voted and who did not.
        self.tip_validators: dict[bytes, int] = {}
        self.tip_pubkeys: dict[bytes, bytes] = {}
        self.tip_votes: dict[bytes, Vote] = {}
        self.tip_round = 0
        self._refresh_validators()
        # Fast restart (checkpoint.py): a picture of the state at a final block, so
        # that only the blocks after it are replayed. Never trusted on its own: it
        # is checked against the blocks on disk, or ignored.
        # Only on a single shard (the simulator of several shards replays everything).
        self.checkpoint_path = checkpoint_path if self.params.shard_count == 1 else None
        self.resumed_at = 0                 # height the picture stood at, 0 if none was used
        self.resume_note = ""               # why a picture was not used, for the log
        first = 1
        if self.checkpoint_path:
            if os.environ.get("REGAM_REPLAY_ALL") == "1":
                self.resume_note = "REGAM_REPLAY_ALL=1 : point de reprise ignoré à la demande"
            else:
                first = self._resume() + 1
        self._replaying = True
        try:
            for height in range(first, self.store.height() + 1):   # replay and re-verify
                raw_block, raw_commit = self.store.get(height)
                self.commit_block(Block.decode(raw_block), Commit.decode(raw_commit), persist=False)
        finally:
            self._replaying = False
        self._backfill_pools()
        self._backfill_pool_owners()

    # ------------------------------------------------------------- fast restart
    def _resume(self) -> int:
        """Load the latest picture (or the one before it) if it describes exactly a
        final block of this chain; returns its height, or 0 when there is no usable
        picture (the chain then starts from the genesis, as it always did)."""
        notes = []
        for path in (self.checkpoint_path, checkpoint.previous_path(self.checkpoint_path)):
            try:
                pic = checkpoint.read(path)
            except checkpoint.CheckpointError as e:
                notes.append(str(e))
                continue
            if pic is None:
                continue
            height = self._adopt(pic, notes)
            if height:
                if notes:
                    self.resume_note = "point de reprise le plus récent ignoré (" + " ; ".join(notes) + ")"
                return height
        if notes:
            self.resume_note = "point de reprise ignoré (" + " ; ".join(notes) + ") : relecture complète"
        return 0

    def _adopt(self, pic: dict, notes: list) -> int:
        """Check one parsed picture against the blocks on disk and, if everything
        holds, make it the state of this chain. Returns its height, or 0."""
        try:
            height = pic["height"]
            if pic["genesis_hash"] != self.genesis_hash or pic["shard_id"] != self.shard_id:
                raise checkpoint.CheckpointError("il vient d'un autre réseau")
            if not 1 <= height <= self.store.height():
                raise checkpoint.CheckpointError(
                    f"il est au bloc {height}, le disque s'arrête au bloc {self.store.height()}")
            if self.store.indexed() < height:
                # The history index lags: only a replay from the hole fills it.
                raise checkpoint.CheckpointError("l'index des adresses est en retard sur lui")
            raw_block, raw_commit = self.store.get(height)
            block, commit = Block.decode(raw_block), Commit.decode(raw_commit)
            if block.hash != pic["tip_hash"]:
                raise checkpoint.CheckpointError(f"le bloc {height} sur le disque n'est pas celui qu'il décrit")
            st = State(self.params, self.shard_id)
            st.activations, st.create_fees = self.state.activations, self.state.create_fees
            st.accounts, st.queue, st.records = pic["accounts"], pic["queue"], pic["records"]
            for name in ("total_supply", "burned", "minted", "ticket_pool", "epoch_seed",
                         "committee", "committee_votes", "committee_missed", "excluded_votes",
                         "epoch", "tickets", "candidates", "exported", "imported", "outbox", "inbox"):
                setattr(st, name, pic[name])
            st._dirty, st._dirty_records = set(st.accounts), set(st.records)
            if st.root() != block.header.state_root:
                raise checkpoint.CheckpointError(
                    f"sa racine d'état n'est pas celle de l'en-tête du bloc {height}")
            if not st.check_supply():
                raise checkpoint.CheckpointError("sa masse monétaire ne tombe pas juste")
            checkpoint.check_queue(st.accounts, st.queue, height)
            votes = verify_commit(commit, block.hash, height, self.params.chain_id, self.shard_id,
                                  pic["tip_validators"], pic["tip_pubkeys"])
        except (checkpoint.CheckpointError, ConsensusError, CodecError, KeyError, ValueError) as e:
            notes.append(str(e))
            return 0
        self.state = st
        self.tip = block.header
        self.tip_validators, self.tip_pubkeys = pic["tip_validators"], pic["tip_pubkeys"]
        self.tip_votes, self.tip_round = votes, commit.round
        self.outgoing = dict(pic["outgoing"])
        self._refresh_validators()
        self.resumed_at = height
        return height

    def save_checkpoint(self) -> bool:
        """Write the picture of the current (committed) state; False if the chain has
        no checkpoint path, is in the middle of a block, or the write failed."""
        if not self.checkpoint_path or self._pending is not None or self.height == 0:
            return False
        if self.store.indexed() < self.height:
            return False
        try:
            checkpoint.write(self, self.checkpoint_path)
        except (OSError, checkpoint.CheckpointError):
            return False
        return True

    # --------------------------------------------------------------------- views
    @property
    def height(self) -> int:
        return self.tip.height

    @property
    def tip_hash(self) -> bytes:
        return self.tip.hash

    def next_base_fee(self) -> int:
        return next_base_fee(self.params, self.tip)

    def mining_info(self) -> tuple[int, bytes]:
        """Epoch and puzzle seed that a ticket included in the next block must use."""
        nxt = self.height + 1
        if is_epoch_start(self.params, nxt):
            seed = self.tip_hash              # a new epoch opens with the next block
        else:
            seed = self.state.committed_scalars()["epoch_seed"]
        return epoch_of(self.params, nxt), seed

    def ticket_cap(self, height: int) -> int:
        """Tickets the block at `height` may carry (upgrades.POLW2_BLOCK_TICKETS)."""
        if self.state.rule(POLW2, height):
            return POLW2_BLOCK_TICKETS
        return self.params.max_block_tickets

    def puzzle_version(self) -> int:
        """The form of a ticket accepted in the next block: 1, or 2 under POLW2."""
        return 2 if self.state.rule(POLW2, self.height + 1) else 1

    def puzzle_info(self) -> dict:
        """What a miner needs to solve the puzzle of the next block's epoch."""
        p = self.params
        if self.puzzle_version() == 2:
            return {"version": 2, "algorithm": "equihash", "c": polw.eq_c(p), "k": polw.EQ_K}
        return {"version": 1, "algorithm": "scrypt", "log_n": p.puzzle_log_n, "r": p.puzzle_r,
                "bits": p.puzzle_bits}

    def onion_of(self, address: bytes) -> tuple[int, int, bytes] | None:
        """A miner's hash onion in the committed state (beacon.py), or None."""
        return beacon.read_onion(self.state.committed_record(beacon.onion_key(address)))

    def _refresh_validators(self) -> None:
        self._apply_recovery()
        self.validators = self.state.validator_set()
        self.pubkeys = {a: self.state.get(a).pubkey for a in self.validators}

    def _apply_recovery(self) -> None:
        """At the tip just before a listed stuck height, put the listed members aside
        (upgrades.RECOVERIES): their votes leave the quorum, their deposit stays. Done
        on the committed state, before that block is voted, the same way on every node
        and on every replay; applying it twice changes nothing."""
        plan = self.recoveries.get(self.height + 1)
        if not plan:
            return
        self.drop_pending()       # a proposal executed for the stuck height is obsolete
        if self.state._journal is not None:
            return
        st = self.state
        until = max(st.epoch, epoch_of(self.params, self.height + 1))
        remaining = {a for a in st.validator_set() if a not in {m for m, _ in plan}}
        if not remaining:
            return            # never empty the committee: the version is wrong, nothing is done
        for addr, epochs in plan:
            if addr in st.accounts and st.get(addr).barred_until < until + epochs:
                st.mut(addr).barred_until = until + epochs
        self.recovered_at = self.height + 1

    # -------------------------------------------------------------------- shards
    def outgoing_receipts(self, height: int) -> list:
        """The receipts the final block `height` sent to other shards, each with
        the proof a destination shard needs to credit it."""
        return prove_all(self.outgoing.get(height, ()), height)

    def check_inbound(self, inb: Inbound) -> None:
        """Is this receipt addressed to this shard, and really part of a block
        that is FINAL on its source shard? (Its turn is checked at execution.)"""
        r = inb.receipt
        if r.dest != self.shard_id or r.source == self.shard_id \
                or not 0 <= r.source < self.params.shard_count:
            raise BlockError("receipt for another shard")
        key = h(b"regam/inbound", inb.encode())
        if key in self._inbound_ok:
            return
        root = None
        if self.cross is not None:
            root = self.cross.receipt_root(r.source, inb.source_height)
        if root is None:
            raise PendingProofError("the source block of a receipt is not known to be final")
        if not inb.verify(root):
            raise BlockError("a receipt is not in its source block")
        if len(self._inbound_ok) > 200_000:
            self._inbound_ok.clear()
        self._inbound_ok.add(key)

    def verify_tx_sig(self, tx: Transaction) -> bool:
        """Signature check with a cache: a tx verified on entering the mempool
        is not verified a second time when it shows up in a block."""
        key = sig_key(tx)
        if key in self.sig_cache:
            return True
        if not tx.verify_signature():
            return False
        if len(self.sig_cache) > 500_000:
            self.sig_cache.clear()
        self.sig_cache.add(key)
        return True

    def warm_sig_cache(self, txs) -> None:
        """Verify many signatures at once on all cores; valid ones enter the cache."""
        todo = [tx for tx in txs if sig_key(tx) not in self.sig_cache]
        if len(todo) < 2 * _VERIFY_CHUNK:
            return   # too few to be worth dispatching; verify_tx_sig handles them
        chunks = [todo[i:i + _VERIFY_CHUNK] for i in range(0, len(todo), _VERIFY_CHUNK)]
        if len(self.sig_cache) + len(todo) > 500_000:
            self.sig_cache.clear()
        for valid in _VERIFY_POOL.map(_verify_chunk, chunks):
            self.sig_cache.update(valid)

    # ----------------------------------------------------------------- execution
    def drop_pending(self) -> None:
        if self._pending is not None:
            self.state.revert()
            self._pending = self._pending_raw = None

    def _check_evidence(self, ev: Evidence, height: int) -> None:
        a, b = ev.vote_a, ev.vote_b
        if not is_equivocation(ev):
            raise BlockError("evidence is not a double-sign")
        if a.chain_id != self.params.chain_id or a.shard_id != self.shard_id:
            raise BlockError("evidence from another chain")
        oldest = height - self.params.unbonding_blocks
        if self.state.rule(MANDATE_LOCK, height):
            # A deposit withdrawn at the height of the double vote is released at
            # oldest + unbonding_blocks, at the start of this very block, before its
            # evidence is read: from then on it is too late (review, point 5b).
            oldest += 1
        if not oldest <= a.height < height:
            raise BlockError("evidence too old or from the future")
        acc = self.state.get(a.validator)
        if not acc.pubkey or acc.jailed or acc.stake + sum(x for x, _ in acc.unbonding) == 0:
            raise BlockError("evidence targets no slashable validator")
        if not (verify(acc.pubkey, a.sign_hash, a.signature)
                and verify(acc.pubkey, b.sign_hash, b.signature)):
            raise BlockError("evidence signature invalid")

    def _tip_vote_ok(self, v: Vote, round_: int) -> bool:
        return ((v.chain_id, v.shard_id, v.height, v.round, v.kind, v.block_hash) ==
                (self.params.chain_id, self.shard_id, self.height, round_, PRECOMMIT,
                 self.tip_hash)
                and v.validator in self.tip_validators
                and verify(self.tip_pubkeys[v.validator], v.sign_hash, v.signature))

    def add_tip_vote(self, vote: Vote) -> bool:
        """A vote for the tip that arrived after it was final: keep it for the next
        block, so that a slow but honest validator is not counted as absent."""
        if vote.validator in self.tip_votes or not self._tip_vote_ok(vote, self.tip_round):
            return False
        self.tip_votes[vote.validator] = vote
        return True

    def _check_votes(self, block: Block) -> None:
        """A block carries the votes that finalized its parent: nothing else, no
        vote twice, all of one round, and enough of them to be a finality
        certificate. The round is the one of the votes themselves: two nodes may
        hold certificates of different rounds for the same block."""
        hdr = block.header
        if hdr.votes_root != Block.votes_root(block.votes):
            raise BlockError("votes root mismatch")
        if hdr.height == 1:
            if block.votes:
                raise BlockError("the first block has no parent votes to carry")
            return
        seen: set[bytes] = set()
        round_ = block.votes[0].round if block.votes else 0
        for v in block.votes:
            known = self.tip_votes.get(v.validator)
            if v.validator in seen or v.round != round_ or \
                    not (v == known or self._tip_vote_ok(v, round_)):
                raise BlockError("invalid vote among the votes of the parent block")
            seen.add(v.validator)
        if sum(self.tip_validators[a] for a in seen) < quorum(sum(self.tip_validators.values())):
            raise BlockError("the block does not carry the votes that finalized its parent")

    def _assets_received(self, block: Block) -> list[tuple[bytes, int, bytes]]:
        """(address, 0, token id) and (address, 1, piece id) for what each address
        receives in a block that has just been applied. Every transaction of a final
        block ran, so the pieces added to a collection in it are its last numbers.
        A token may also come from a contract (a purchase from a pool, a sale paid in
        tokens), or go to one with a call: no field of the transaction says so, the
        node noted it while running the block (Receipt.token_receivers). The same for
        a piece a contract gives, or receives with a call (Receipt.piece_receivers)."""
        out, mints = [], {}
        for receipt in self.state.receipts_rsvm:
            out += [(addr, 0, tid) for addr, tid in receipt.token_receivers]
            out += [(addr, 1, pid) for addr, pid in receipt.piece_receivers]
        for tx in block.txs:
            if tx.kind == TOKEN_CREATE:
                out.append((tx.sender, 0, tokens.token_id(tx.sender, tx.nonce)))
            elif tx.kind in (TOKEN_TRANSFER, TOKEN_MINT):
                out.append((tx.to, 0, tx.payload))
            elif tx.kind == NFT_TRANSFER:
                out.append((tx.to, 1, tx.payload))
            elif tx.kind == NFT_MINT:
                mints.setdefault(tx.payload[:32], []).append(tx.to)
        for cid, owners in mints.items():
            collection = nfts.get_collection(self.state, cid, committed=True)
            if collection is None:
                continue
            first = collection.minted - len(owners) + 1
            out += [(to, 1, nfts.piece_id(cid, first + k)) for k, to in enumerate(owners)]
        return out

    def _pools_deployed(self, block: Block) -> list[tuple[int, bytes, bytes]]:
        """(position of the transaction, address, creator) of each pool with a lock
        deployed by `block`: a deployment whose contract stands in the state with the
        code of a version of the pool this node recognises (pools.py). A contract is
        never removed and its code never changes, so the answer is the same just after
        the block and at any later time. The creator of a pool is who deployed it, and
        the contract never changes it: the sender of the transaction."""
        out = []
        for i, tx in enumerate(block.txs):
            if tx.kind == CONTRACT_DEPLOY:
                addr = rsvm.contract_address(tx.sender, tx.nonce)
                found = pools.version_of(self.state, addr)
                if found is not None and found[1] is not None:
                    out.append((i, addr, tx.sender))
        return out

    def _backfill_pools(self) -> None:
        """Complete the index of pools on a store whose blocks were indexed before
        pools were listed (or by a node that did not list them): read again the blocks
        the mark has not reached, from the height contracts exist at. Done once: the
        mark then follows block by block. Never an obstacle to starting."""
        done, upto = self.store.pools_indexed(), self.store.indexed()
        if done >= upto:
            return
        try:
            first = max(done + 1, self.state.activations.get(CONTRACTS, 0), 1)
            for height in range(first, upto + 1):
                found = self._pools_deployed(Block.decode(self.store.get(height)[0]))
                if found:
                    self.store.add_pools(height, found)
            self.store.mark_pools_indexed(upto)
        except Exception:
            pass   # the list of pools is only a convenience; the next start tries again

    def _backfill_pool_owners(self) -> None:
        """Give its creator to each pool a store listed before creators were kept:
        the sender of the transaction that deployed it, read again in its block.
        Nothing to do on a store that always kept them. Never an obstacle to starting."""
        try:
            missing = self.store.pools_without_owner()
        except Exception:
            return   # "my pools" is only a convenience; the next start tries again
        blocks: dict[int, Block] = {}
        rows = []
        for height, idx, addr in missing:
            try:
                if height not in blocks:
                    blocks[height] = Block.decode(self.store.get(height)[0])
                tx = blocks[height].txs[idx]
                # Never guessed: only the transaction that deployed this very contract.
                if tx.kind == CONTRACT_DEPLOY and rsvm.contract_address(tx.sender, tx.nonce) == addr:
                    rows.append((height, idx, addr, tx.sender))
            except Exception:
                continue   # a line the blocks do not confirm stays without a creator
        try:
            if rows:
                self.store.set_pool_owners(rows)
        except Exception:
            pass

    def _check_static(self, block: Block) -> None:
        hdr, p = block.header, self.params
        if hdr.chain_id != p.chain_id or hdr.shard_id != self.shard_id:
            raise BlockError("wrong chain id")
        if hdr.height != self.height + 1 or hdr.parent_hash != self.tip_hash:
            raise BlockError("block does not extend the current tip")
        if hdr.timestamp_ms < self.tip.timestamp_ms + p.block_time_ms:
            # Rewards are paid per block: blocks may not come faster than the block time.
            raise BlockError("block comes too early after its parent")
        if hdr.tx_count != len(block.txs) or len(block.txs) > p.max_block_txs:
            raise BlockError("bad transaction count")
        if sum(1 for tx in block.txs if tx.kind == TICKET) > self.ticket_cap(hdr.height):
            raise BlockError("too many mining tickets in the block")
        if hdr.base_fee != self.next_base_fee():
            raise BlockError("wrong base fee")
        if hdr.proposer not in self.validators:
            raise BlockError("proposer is not in the committee")
        if hdr.tx_root != Block.tx_root(block.txs):
            raise BlockError("transaction root mismatch")
        if hdr.ticket_root != Block.ticket_root(block.txs):
            raise BlockError("ticket root mismatch")
        if hdr.evidence_root != Block.evidence_root(block.evidence):
            raise BlockError("evidence root mismatch")
        if len(block.inbound) > p.max_block_inbound:
            raise BlockError("too many receipts in the block")
        if hdr.inbound_root != Block.inbound_root(block.inbound):
            raise BlockError("inbound receipt root mismatch")
        if (hdr.rsvm_root is not None) != self.state.rule(CONTRACT_RECEIPTS, hdr.height):
            raise BlockError("contract receipts root present before its rule, or missing after it")
        self._check_votes(block)
        for inb in block.inbound:
            self.check_inbound(inb)
        self.warm_sig_cache(block.txs)
        with_tokens = self.state.rule(TOKENS, hdr.height)
        with_contracts = self.state.rule(CONTRACTS, hdr.height)
        with_polw2 = self.state.rule(POLW2, hdr.height)
        with_call_tokens = self.state.rule(CALL_TOKENS, hdr.height)
        with_contract_nfts = self.state.nft_calls(hdr.height)
        for tx in block.txs:
            try:
                tx.check_static(p, with_tokens, with_contracts, with_polw2, with_call_tokens,
                                with_contract_nfts)
            except TxError as e:
                raise BlockError(f"invalid transaction: {e}") from e
            if not self.verify_tx_sig(tx):
                raise BlockError("invalid transaction signature")

    def _execute(self, block: Block) -> bytes:
        started = time.perf_counter()
        st, hdr = self.state, block.header
        st.note_votes(hdr.height, {v.validator for v in block.votes})
        st.begin_block(hdr.height, hdr.parent_hash, hdr.timestamp_ms)
        for ev in block.evidence:
            self._check_evidence(ev, hdr.height)
            st.slash(ev.vote_a.validator)
        for inb in block.inbound:                 # coins arriving from other shards
            st.credit_receipt(inb.receipt)
        fees = 0
        for tx in block.txs:
            fees += apply_tx(st, tx, hdr.base_fee, hdr.height)
        st.end_block(hdr.proposer, fees, hdr.height)
        if hdr.receipt_root != receipt_root(st.receipts):
            raise BlockError("receipt root mismatch")
        if hdr.rsvm_root != self._rsvm_root_for(hdr.height):
            raise BlockError("contract receipts root mismatch")
        root = st.root()
        self._record_metrics(hdr.height, started, "rejeu" if self._replaying else "valide")
        return root

    def _rsvm_root_for(self, height: int) -> bytes | None:
        """What the header of the block at `height` must carry as rsvm_root, once the
        block's transactions have run: the root of its contract receipts from the
        height of CONTRACT_RECEIPTS (RSVM v0.1), nothing before it."""
        if not self.state.rule(CONTRACT_RECEIPTS, height):
            return None
        return rsvm.receipts_root(self.state.receipts_rsvm)

    def _record_metrics(self, height: int, started: float, source: str) -> None:
        """Keep what this node measured for a block it executed, from either path
        (proposer or validator), bounded the same way (second review, December 2026)."""
        self.block_metrics[height] = ((time.perf_counter() - started) * 1000.0,
                                      self.state.block_gas_used, source)
        while len(self.block_metrics) > RECEIPTS_KEPT:
            del self.block_metrics[next(iter(self.block_metrics))]

    def build_block(self, candidates, evidence, proposer: bytes, timestamp_ms: int,
                    inbound=()) -> Block:
        """Assemble the next block. Candidates must already be signature-checked
        (the mempool does it); any that no longer apply are simply left out.
        `inbound` are receipts from other shards, in the order of their numbers.
        The block carries every vote this node holds for the tip."""
        self.drop_pending()
        started = time.perf_counter()
        st, p = self.state, self.params
        height, base_fee = self.height + 1, self.next_base_fee()
        timestamp_ms = max(timestamp_ms, self.tip.timestamp_ms + p.block_time_ms)
        votes = tuple(self.tip_votes[a] for a in sorted(self.tip_votes))
        st.snapshot()
        st.note_votes(height, set(self.tip_votes))
        st.begin_block(height, self.tip_hash, timestamp_ms)
        included_ev = []
        for ev in evidence:
            try:
                self._check_evidence(ev, height)
            except BlockError:
                continue
            st.slash(ev.vote_a.validator)
            included_ev.append(ev)
        included_in = []
        for inb in inbound:
            if len(included_in) >= p.max_block_inbound:
                break
            try:
                self.check_inbound(inb)
                st.credit_receipt(inb.receipt)
            except (BlockError, TxError):
                continue
            included_in.append(inb)
        txs, fees, tickets = [], 0, 0
        cap = self.ticket_cap(height)
        for tx in candidates:
            if len(txs) >= p.max_block_txs:
                break
            if tx.kind == TICKET and tickets >= cap:
                continue
            try:
                fees += apply_tx(st, tx, base_fee, height)
            except TxError:
                continue
            txs.append(tx)
            tickets += tx.kind == TICKET
        st.end_block(proposer, fees, height)
        header = Header(
            chain_id=p.chain_id, shard_id=self.shard_id, height=height,
            parent_hash=self.tip_hash,
            tx_root=Block.tx_root(txs), ticket_root=Block.ticket_root(txs),
            evidence_root=Block.evidence_root(included_ev),
            receipt_root=receipt_root(st.receipts),
            inbound_root=Block.inbound_root(included_in),
            votes_root=Block.votes_root(votes), state_root=st.root(),
            timestamp_ms=timestamp_ms, proposer=proposer, base_fee=base_fee, tx_count=len(txs),
            rsvm_root=self._rsvm_root_for(height),
        )
        block = Block(header, tuple(txs), tuple(included_ev), tuple(included_in), votes)
        self._pending, self._pending_raw = block.hash, block.encode()
        # The proposer does not run _execute on its own block: it measures here.
        self._record_metrics(height, started, "construit")
        return block

    def execute_pending(self, block: Block) -> None:
        """Validate a block by executing it. The result is kept (uncommitted) so
        that committing the same block later costs nothing more."""
        if self._pending == block.hash:
            # The block id is the header hash: a body that is not the one executed
            # may come with the same id (a forged proposal reusing a good header).
            # It is reused only if it is byte for byte the block that was checked
            # (security review of December 2026, point 17).
            if block.encode() == self._pending_raw:
                return
        self.drop_pending()
        self._check_static(block)
        self.state.snapshot()
        try:
            if self._execute(block) != block.header.state_root:
                raise BlockError("state root mismatch")
        except (TxError, BlockError) as e:
            self.state.revert()
            raise BlockError(str(e)) from e
        self._pending, self._pending_raw = block.hash, block.encode()

    def commit_block(self, block: Block, commit: Commit, persist: bool = True) -> None:
        height = self.height + 1
        if block.header.height != height:
            raise CertificateError("block does not extend the current tip")
        voters, pubkeys = self.validators, self.pubkeys      # the committee that voted on it
        try:
            votes = verify_commit(commit, block.hash, height, self.params.chain_id,
                                  self.shard_id, voters, pubkeys)
        except ConsensusError as e:
            raise CertificateError(str(e)) from e
        self.execute_pending(block)
        if persist:
            # On disk first, the exact bytes that were executed: if the write fails
            # (disk full...), the block is rolled back and the node stays at its
            # previous height, consistent with its store (review, points 13, 17).
            try:
                self.store.append(height, self._pending_raw, commit.encode())
            except Exception:
                self.drop_pending()
                raise
        self.state.commit()
        self._pending = self._pending_raw = None
        if self.state.receipts:
            self.outgoing[height] = tuple(self.state.receipts)
        for receipt in self.state.receipts_rsvm:
            self.receipts_rsvm[receipt.tx_hash] = (height, receipt)
        while len(self.receipts_rsvm) > RECEIPTS_KEPT:
            del self.receipts_rsvm[next(iter(self.receipts_rsvm))]
        # The root of this block's contract receipts, computed by every node (a block
        # without contract transactions has the empty root).
        self.rsvm_roots[height] = rsvm.receipts_root(self.state.receipts_rsvm)
        while len(self.rsvm_roots) > RECEIPTS_KEPT:
            del self.rsvm_roots[next(iter(self.rsvm_roots))]
        self.tip = block.header
        self.tip_validators, self.tip_pubkeys = voters, pubkeys
        self.tip_votes, self.tip_round = votes, commit.round
        self._refresh_validators()
        try:
            self.store.index(height, [(a, i) for i, tx in enumerate(block.txs)
                                      for a in {tx.sender, tx.to} if a != ZERO_ADDR],
                             self._assets_received(block), self._pools_deployed(block))
        except Exception:
            pass   # the history index is only a convenience; the next start rebuilds it
        if self.checkpoint_path and height % checkpoint.CHECKPOINT_EVERY == 0:
            self.save_checkpoint()
