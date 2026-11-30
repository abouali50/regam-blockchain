"""The blockchain: genesis, block construction, validation and commit."""
from __future__ import annotations

import json
import os
from dataclasses import asdict
from concurrent.futures import ThreadPoolExecutor

from .block import Block, Commit, Evidence, Header
from .config import Params
from .consensus import ConsensusError, is_equivocation, verify_commit
from .crypto import (ZERO_ADDR, EMPTY_ROOT, address_from_pub, format_address, h,
                     parse_address, verify)
from .state import State, apply_tx
from .storage import MemoryStore
from .transaction import Transaction, TxError


class BlockError(Exception):
    pass


# Signature checks are independent of each other and the crypto library releases
# the interpreter lock, so they are spread over every CPU core.
_VERIFY_POOL = ThreadPoolExecutor(max_workers=os.cpu_count() or 1)
_VERIFY_CHUNK = 256


def _verify_chunk(txs) -> list:
    return [tx.hash for tx in txs if tx.verify_signature()]


class Genesis:
    def __init__(self, params: Params, timestamp_ms: int, balances: dict[bytes, int],
                 validators: list[tuple[bytes, int]]) -> None:
        self.params = params
        self.timestamp_ms = timestamp_ms
        self.balances = dict(balances)
        self.validators = list(validators)   # (public key, stake)

    def to_json(self) -> str:
        return json.dumps({
            "params": asdict(self.params),
            "timestamp_ms": self.timestamp_ms,
            "balances": {format_address(a): str(v) for a, v in sorted(self.balances.items())},
            "validators": [{"pubkey": pub.hex(), "stake": str(s)} for pub, s in self.validators],
        }, indent=2)

    @classmethod
    def from_json(cls, text: str) -> "Genesis":
        d = json.loads(text)
        return cls(Params(**d["params"]), d["timestamp_ms"],
                   {parse_address(a): int(v) for a, v in d["balances"].items()},
                   [(bytes.fromhex(v["pubkey"]), int(v["stake"])) for v in d["validators"]])

    def build_state(self) -> State:
        st = State(self.params)
        for addr, amount in self.balances.items():
            st.mut(addr).balance += amount
            st.total_supply += amount
        for pub, amount in self.validators:
            acc = st.mut(address_from_pub(pub))
            acc.stake += amount
            acc.pubkey = pub
            st.total_supply += amount
        if st.total_supply > self.params.max_supply:
            raise ValueError("genesis exceeds the maximum supply")
        return st

    def header(self, state: State) -> Header:
        return Header(
            chain_id=self.params.chain_id, height=0,
            parent_hash=h(b"regam/params", self.params.encode()),
            tx_root=EMPTY_ROOT, evidence_root=EMPTY_ROOT, state_root=state.root(),
            timestamp_ms=self.timestamp_ms, proposer=ZERO_ADDR,
            base_fee=self.params.min_base_fee, tx_count=0,
        )


def next_base_fee(params: Params, parent: Header) -> int:
    """Fee rises when blocks are more than half full and falls otherwise (max 12.5%/block)."""
    target = max(1, params.max_block_txs // 2)
    delta = parent.base_fee * (parent.tx_count - target) // target // 8
    if parent.tx_count > target and delta == 0:
        delta = 1
    return max(params.min_base_fee, parent.base_fee + delta)


class Blockchain:
    def __init__(self, genesis: Genesis, store=None) -> None:
        self.params = genesis.params
        self.state = genesis.build_state()
        self.tip: Header = genesis.header(self.state)
        self.genesis_hash = self.tip.hash
        self.store = store if store is not None else MemoryStore()
        self.sig_cache: set[bytes] = set()
        self._pending: bytes | None = None   # block executed speculatively, not yet final
        self._refresh_validators()
        for height in range(1, self.store.height() + 1):   # replay and re-verify
            raw_block, raw_commit = self.store.get(height)
            self.commit_block(Block.decode(raw_block), Commit.decode(raw_commit), persist=False)

    # --------------------------------------------------------------------- views
    @property
    def height(self) -> int:
        return self.tip.height

    @property
    def tip_hash(self) -> bytes:
        return self.tip.hash

    def next_base_fee(self) -> int:
        return next_base_fee(self.params, self.tip)

    def _refresh_validators(self) -> None:
        self.validators = self.state.validator_set()
        self.pubkeys = {a: self.state.get(a).pubkey for a in self.validators}

    def verify_tx_sig(self, tx: Transaction) -> bool:
        """Signature check with a cache: a tx verified on entering the mempool
        is not verified a second time when it shows up in a block."""
        if tx.hash in self.sig_cache:
            return True
        if not tx.verify_signature():
            return False
        if len(self.sig_cache) > 500_000:
            self.sig_cache.clear()
        self.sig_cache.add(tx.hash)
        return True

    def warm_sig_cache(self, txs) -> None:
        """Verify many signatures at once on all cores; valid ones enter the cache."""
        todo = [tx for tx in txs if tx.hash not in self.sig_cache]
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
            self._pending = None

    def _check_evidence(self, ev: Evidence, height: int) -> None:
        a, b = ev.vote_a, ev.vote_b
        if not is_equivocation(ev):
            raise BlockError("evidence is not a double-sign")
        if a.chain_id != self.params.chain_id:
            raise BlockError("evidence from another chain")
        if not height - self.params.unbonding_blocks <= a.height < height:
            raise BlockError("evidence too old or from the future")
        acc = self.state.get(a.validator)
        if not acc.pubkey or acc.jailed or acc.stake + sum(x for x, _ in acc.unbonding) == 0:
            raise BlockError("evidence targets no slashable validator")
        if not (verify(acc.pubkey, a.sign_hash, a.signature)
                and verify(acc.pubkey, b.sign_hash, b.signature)):
            raise BlockError("evidence signature invalid")

    def _check_static(self, block: Block) -> None:
        hdr, p = block.header, self.params
        if hdr.chain_id != p.chain_id:
            raise BlockError("wrong chain id")
        if hdr.height != self.height + 1 or hdr.parent_hash != self.tip_hash:
            raise BlockError("block does not extend the current tip")
        if hdr.timestamp_ms <= self.tip.timestamp_ms:
            raise BlockError("timestamp not after parent")
        if hdr.tx_count != len(block.txs) or len(block.txs) > p.max_block_txs:
            raise BlockError("bad transaction count")
        if hdr.base_fee != self.next_base_fee():
            raise BlockError("wrong base fee")
        if hdr.proposer not in self.validators:
            raise BlockError("proposer is not a validator")
        if hdr.tx_root != Block.tx_root(block.txs):
            raise BlockError("transaction root mismatch")
        if hdr.evidence_root != Block.evidence_root(block.evidence):
            raise BlockError("evidence root mismatch")
        self.warm_sig_cache(block.txs)
        for tx in block.txs:
            try:
                tx.check_static(p)
            except TxError as e:
                raise BlockError(f"invalid transaction: {e}") from e
            if not self.verify_tx_sig(tx):
                raise BlockError("invalid transaction signature")

    def _execute(self, block: Block) -> bytes:
        st, hdr = self.state, block.header
        st.begin_block(hdr.height)
        for ev in block.evidence:
            self._check_evidence(ev, hdr.height)
            st.slash(ev.vote_a.validator)
        tips = 0
        for tx in block.txs:
            tips += apply_tx(st, tx, hdr.base_fee, hdr.height)
        st.end_block(hdr.proposer, tips)
        return st.root()

    def build_block(self, candidates, evidence, proposer: bytes, timestamp_ms: int) -> Block:
        """Assemble the next block. Candidates must already be signature-checked
        (the mempool does it); any that no longer apply are simply left out."""
        self.drop_pending()
        st, p = self.state, self.params
        height, base_fee = self.height + 1, self.next_base_fee()
        st.snapshot()
        st.begin_block(height)
        included_ev = []
        for ev in evidence:
            try:
                self._check_evidence(ev, height)
            except BlockError:
                continue
            st.slash(ev.vote_a.validator)
            included_ev.append(ev)
        txs, tips = [], 0
        for tx in candidates:
            if len(txs) >= p.max_block_txs:
                break
            try:
                tips += apply_tx(st, tx, base_fee, height)
            except TxError:
                continue
            txs.append(tx)
        st.end_block(proposer, tips)
        header = Header(
            chain_id=p.chain_id, height=height, parent_hash=self.tip_hash,
            tx_root=Block.tx_root(txs), evidence_root=Block.evidence_root(included_ev),
            state_root=st.root(), timestamp_ms=timestamp_ms, proposer=proposer,
            base_fee=base_fee, tx_count=len(txs),
        )
        block = Block(header, tuple(txs), tuple(included_ev))
        self._pending = block.hash
        return block

    def execute_pending(self, block: Block) -> None:
        """Validate a block by executing it. The result is kept (uncommitted) so
        that committing the same block later costs nothing more."""
        if self._pending == block.hash:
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
        self._pending = block.hash

    def commit_block(self, block: Block, commit: Commit, persist: bool = True) -> None:
        height = self.height + 1
        if block.header.height != height:
            raise BlockError("block does not extend the current tip")
        try:
            verify_commit(commit, block.hash, height, self.params.chain_id,
                          self.validators, self.pubkeys)
        except ConsensusError as e:
            raise BlockError(str(e)) from e
        self.execute_pending(block)
        self.state.commit()
        self._pending = None
        self.tip = block.header
        self._refresh_validators()
        if persist:
            self.store.append(height, block.encode(), commit.encode())
