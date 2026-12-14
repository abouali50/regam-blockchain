"""A node: chain + mempool + the validator's consensus behaviour.

The voting rules are the Tendermint ones:
  - prevote a valid proposal, unless locked on a different block;
  - on a prevote quorum ("polka") for a block, lock on it and precommit it;
  - a lock is only released by a newer polka for another block;
  - never sign two different votes for the same height/round/step.

What a validator has signed and what it is locked on is written to disk before
the vote leaves the node, so a crash and restart cannot make it contradict itself.
If the disk refuses the write, nothing leaves: the validator gives no vote and no
proposal until a write succeeds, however many times it is asked.

A restart must not block the network either, even when every validator restarts
in the middle of the same round:
  - asked to vote again in a step where it already voted, a validator repeats its
    first vote (the very same bytes) instead of staying silent, so the round can
    still gather the votes that end it;
  - a proposer that already proposed a block for a round does not propose a
    different one for that round;
  - the block a validator is locked on is kept on disk with the votes that
    justify the lock, so the validator can propose it again after a restart.
"""
from __future__ import annotations

import json
import os

from .block import (NIL, PRECOMMIT, PREVOTE, PROPOSAL, Block, Commit, Evidence, Proposal, Vote,
                    proposal_hash)
from .chain import BlockError, Blockchain, Genesis
from .codec import Reader, Writer
from .consensus import make_vote, quorum, select_proposer, tally
from .crypto import KeyPair, verify
from .mempool import Mempool, MempoolError
from .shard import Inbound
from .transaction import Transaction, TxError, ticket


class Node:
    def __init__(self, genesis: Genesis, keypair: KeyPair | None = None, store=None,
                 name: str = "", sign_state_path: str | None = None, shard_id: int = 0,
                 cross=None, checkpoint_path: str | None = None) -> None:
        self.name = name
        self.chain = Blockchain(genesis, store, shard_id, cross, checkpoint_path)
        self.mempool = Mempool(self.chain)
        self.inbound: dict[int, dict[int, Inbound]] = {}   # source shard -> number -> receipt
        self.kp = keypair
        self.address = keypair.address if keypair else None
        self.signed: dict[tuple, bytes] = {}       # double-sign guard
        self.seen: dict[tuple, Vote] = {}          # votes observed, to detect equivocation
        self.evidence: dict[bytes, Evidence] = {}  # validator -> proof of double-signing
        self.sign_state_path = sign_state_path
        self._unsaved = False                      # something in memory is not on disk yet
        self.storage_error: str | None = None      # why the last write failed; None once one succeeds
        self._reset_height()
        self._load_sign_state()

    def _reset_height(self) -> None:
        self.locked_hash: bytes | None = None
        self.locked_round = -1
        self.valid_block: Block | None = None
        self.valid_round = -1
        self.valid_polka: tuple = ()

    @property
    def is_validator(self) -> bool:
        return self.address is not None and self.address in self.chain.validators

    # ------------------------------------------------------------- transactions
    def submit_tx(self, tx: Transaction) -> None:
        self.mempool.add(tx)

    def submit_many(self, txs) -> int:
        """Admit a batch; signatures are verified in parallel. Returns how many were accepted."""
        self.chain.warm_sig_cache(txs)
        accepted = 0
        for tx in txs:
            try:
                self.mempool.add(tx)
                accepted += 1
            except MempoolError:
                pass
        return accepted

    # ------------------------------------------------- receipts from other shards
    def submit_inbound(self, inb: Inbound) -> bool:
        """Take a receipt addressed to this shard, once its proof is checked.
        Returns False when it was already credited. Raises BlockError if invalid."""
        c = self.chain
        c.check_inbound(inb)
        r = inb.receipt
        if r.seq < c.state.committed_scalars()["inbox"][r.source]:
            return False
        self.inbound.setdefault(r.source, {})[r.seq] = inb
        return True

    def _select_inbound(self) -> list:
        """Receipts for the next block: for each source shard, the following
        numbers without a gap. Every source gets a share of the block first."""
        c = self.chain
        limit, nxt = c.params.max_block_inbound, c.state.committed_scalars()["inbox"]
        ready = {}
        for source, pool in self.inbound.items():
            run, seq = [], nxt[source]
            while seq in pool and len(run) < limit:
                run.append(pool[seq])
                seq += 1
            if run:
                ready[source] = run
        if not ready:
            return []
        share = max(1, limit // len(ready))
        out = []
        for source in sorted(ready):
            out += ready[source][:share]
        for source in sorted(ready):              # room left: fill it in the same order
            room = limit - len(out)
            if room <= 0:
                break
            out += ready[source][share:share + room]
        return out[:limit]

    # -------------------------------------------------------------- light mining
    def mining_job(self) -> tuple | None:
        """(epoch, puzzle seed, puzzle version, hash onion) when this node's identity
        still has to mine its ticket for the epoch, else None."""
        if self.kp is None:
            return None
        c = self.chain
        epoch, seed = c.mining_info()
        acc = c.state.committed(self.address)
        if acc.jailed or acc.stake < c.params.min_deposit or acc.ticket_epoch == epoch:
            return None
        if self.address in self.mempool.tickets:
            return None
        return epoch, seed, c.puzzle_version(), c.onion_of(self.address)

    def make_ticket(self, epoch: int, puzzle_nonce: bytes) -> Transaction:
        p = self.chain.params
        # A node votes when drawn, so its ticket stands for the committee.
        return ticket(self.kp, epoch, puzzle_nonce, self.mempool.pending_nonce(self.address),
                      p.base_fee * p.max_fee_multiplier, p.chain_id, candidate=True)

    # ----------------------------------------------------- durable signing state
    def _load_sign_state(self) -> None:
        path = self.sign_state_path
        if not path or not os.path.exists(path):
            return
        with open(path) as f:
            data = json.load(f)
        height = self.chain.height
        self.signed = {(h, r, k): bytes.fromhex(v) for h, r, k, v in data["signed"] if h > height}
        if data["height"] == height + 1 and data["locked_hash"]:
            self.locked_hash = bytes.fromhex(data["locked_hash"])
            self.locked_round = data["locked_round"]
            self._load_locked_block()

    def _load_locked_block(self) -> None:
        """Recover the block this validator is locked on, with the prevotes that
        justify the lock. Without them it stays locked (safe) but cannot propose
        that block again."""
        try:
            with open(self.sign_state_path + ".block", "rb") as f:
                r = Reader(f.read())
            height, round_, block = r.u64(), r.u32(), Block.decode(r.var())
            count = r.u32()
            if count > 10_000:
                return
            polka = tuple(Vote.read(r) for _ in range(count))
            r.end()
        except (OSError, ValueError, TxError):
            return
        if height != self.chain.height + 1 or round_ != self.locked_round \
                or block.hash != self.locked_hash:
            return
        if not self._has_quorum(polka, round_, PREVOTE, block.hash):
            return
        self.valid_block, self.valid_round, self.valid_polka = block, round_, polka

    def _write(self, path: str, data: bytes) -> bool:
        """Put a file on disk whole: the old content or the new one, never half of it.
        False when the disk refuses (full, read-only, gone...): the reason is kept in
        `storage_error`, and the validator signs nothing until a write succeeds."""
        tmp = path + ".tmp"
        try:
            with open(tmp, "wb") as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, path)
        except OSError as e:
            self._unsaved, self.storage_error = True, str(e) or type(e).__name__
            return False
        self._unsaved, self.storage_error = False, None
        return True

    def _save_locked_block(self) -> bool:
        path = self.sign_state_path
        if not path:
            return True
        w = Writer().u64(self.chain.height + 1).u32(self.valid_round)
        w.var(self.valid_block.encode()).u32(len(self.valid_polka))
        for vote in self.valid_polka:
            w.raw(vote.encode())
        return self._write(path + ".block", w.done())

    def _save_sign_state(self) -> bool:
        path = self.sign_state_path
        if not path:
            return True
        data = {
            "height": self.chain.height + 1,
            "locked_hash": self.locked_hash.hex() if self.locked_hash else None,
            "locked_round": self.locked_round,
            "signed": [[h, r, k, v.hex()] for (h, r, k), v in self.signed.items()],
        }
        return self._write(path, json.dumps(data).encode())

    # ----------------------------------------------------------------- consensus
    def _sign(self, height: int, round_: int, kind: int, block_hash: bytes,
              save: bool = False) -> Vote | None:
        """Sign a vote. A validator never signs two different votes for the same
        height, round and step: asked again, it repeats the first one. Nothing is
        signed that is not on disk first: None while the disk refuses the write."""
        if not self.is_validator:
            return None
        key = (height, round_, kind)
        first = self.signed.get(key)
        if first is None:
            self.signed[key] = block_hash
            save = True
        else:
            block_hash = first    # signing anything else here would be a double vote
        if (save or self._unsaved) and not self._save_sign_state():
            return None       # asked again, the write is tried again before any vote leaves
        # ML-DSA signing is randomized: keep the vote once signed, so the very same
        # bytes are sent again (the content could not differ anyway: same block hash).
        cache = self.__dict__.setdefault("_vote_cache", {})
        if cache and next(iter(cache))[0] != height:
            cache.clear()                                   # only the current height
        vote = cache.get(key)
        if vote is None or vote.block_hash != block_hash:
            c = self.chain
            vote = make_vote(self.kp, c.params.chain_id, c.shard_id, height, round_, kind,
                             block_hash)
            cache[key] = vote
        return vote

    def sign_nil(self, round_: int, kind: int) -> Vote | None:
        return self._sign(self.chain.height + 1, round_, kind, NIL)

    def owed(self, round_: int, kind: int) -> Vote | None:
        """The vote this validator already decided for this step of the block in progress.
        It may still owe it: when its disk refused the write, the vote was decided and did
        not leave. Asked here, the write is tried again first. None when it decided nothing
        for this step, and while the disk still refuses. Never a new decision."""
        key = (self.chain.height + 1, round_, kind)
        first = self.signed.get(key)
        return None if first is None else self._sign(*key, first)

    def _has_quorum(self, votes, round_: int, kind: int, block_hash: bytes) -> bool:
        c = self.chain
        stake = tally(votes, c.params.chain_id, c.shard_id, c.height + 1, round_, kind,
                      block_hash, c.validators, c.pubkeys)
        return stake >= quorum(sum(c.validators.values()))

    def propose(self, round_: int, now_ms: int) -> Proposal | None:
        """The proposal of this validator for the round, or None when it already
        proposed another block for this round (before a restart) and may not
        propose a second one. None too while the disk refuses to record it."""
        c = self.chain
        height = c.height + 1
        key = (height, round_, PROPOSAL)
        first = self.signed.get(key)
        if self.valid_block is not None:
            # A block already gathered a prevote quorum this height: re-propose it.
            block, pol_round, pol = self.valid_block, self.valid_round, self.valid_polka
            if first is not None and first != block.hash:
                return None
        elif first is not None:
            return None
        else:
            c.drop_pending()
            candidates = self.mempool.select(c.next_base_fee(), c.params.max_block_txs,
                                             c.ticket_cap(c.height + 1))
            block = c.build_block(candidates, list(self.evidence.values()), self.address, now_ms,
                                  self._select_inbound())
            pol_round, pol = -1, ()
        if first is None:
            self.signed[key] = block.hash
        if (first is None or self._unsaved) and not self._save_sign_state():
            return None
        sig = self.kp.sign(proposal_hash(c.params.chain_id, height, round_, block.hash, pol_round))
        return Proposal(height, round_, block, pol_round, tuple(pol), self.address, sig)

    def check_proposal(self, p: Proposal) -> bool:
        """Is this proposal signed by the legitimate proposer of its round?"""
        c = self.chain
        height = c.height + 1
        if p.height != height or not c.validators:
            return False
        expected = select_proposer(c.validators, c.tip_hash, height, p.round)
        digest = proposal_hash(c.params.chain_id, height, p.round, p.block.hash, p.pol_round)
        return p.proposer == expected and verify(c.pubkeys[expected], digest, p.signature)

    def on_proposal(self, p: Proposal, now_ms: int | None = None) -> Vote | None:
        c = self.chain
        if not self.is_validator or not self.check_proposal(p):
            return None
        ok = True
        if now_ms is not None and \
                p.block.header.timestamp_ms > now_ms + c.params.max_clock_drift_ms:
            ok = False
        if ok and self.locked_hash is not None and self.locked_hash != p.block.hash:
            ok = (self.locked_round < p.pol_round < p.round
                  and self._has_quorum(p.pol, p.pol_round, PREVOTE, p.block.hash))
        if ok:
            try:
                c.execute_pending(p.block)
            except BlockError:
                ok = False
        return self._sign(c.height + 1, p.round, PREVOTE, p.block.hash if ok else NIL)

    def on_polka(self, block: Block, round_: int, prevotes) -> Vote | None:
        if not self.is_validator or not self._has_quorum(prevotes, round_, PREVOTE, block.hash):
            return None
        try:
            self.chain.execute_pending(block)
        except BlockError:
            return None
        self.locked_hash, self.locked_round = block.hash, round_
        self.valid_block, self.valid_round, self.valid_polka = block, round_, tuple(prevotes)
        if not self._save_locked_block():         # on disk before the lock itself is recorded
            return None
        return self._sign(self.chain.height + 1, round_, PRECOMMIT, block.hash, save=True)

    def on_commit(self, block: Block, commit: Commit) -> None:
        self.chain.commit_block(block, commit)
        height = self.chain.height
        self._reset_height()
        self.mempool.prune(tx.sender for tx in block.txs)
        if block.inbound:                           # drop the receipts that are now credited
            credited = self.chain.state.inbox
            for source in {i.receipt.source for i in block.inbound}:
                pool = self.inbound.get(source, {})
                for seq in [s for s in pool if s < credited[source]]:
                    del pool[seq]
        self.signed = {k: v for k, v in self.signed.items() if k[0] > height}
        self.seen = {k: v for k, v in self.seen.items() if k[1] > height}
        self.evidence = {a: e for a, e in self.evidence.items()
                         if not self.chain.state.get(a).jailed}

    def observe_vote(self, vote: Vote) -> bool:
        """Record a vote seen on the network; keep proof if a validator signed twice.
        Returns True when the vote is from a current validator and correctly signed."""
        c = self.chain
        pub = c.pubkeys.get(vote.validator)
        if pub is None or vote.chain_id != c.params.chain_id or vote.shard_id != c.shard_id:
            return False
        if not verify(pub, vote.sign_hash, vote.signature):
            return False
        key = (vote.validator, vote.height, vote.round, vote.kind)
        prev = self.seen.get(key)
        if prev is None:
            self.seen[key] = vote
        elif prev.block_hash != vote.block_hash:
            self.evidence[vote.validator] = Evidence(prev, vote)
        return True

    def sync_from(self, peer: "Node") -> int:
        """Catch up from a peer, re-verifying every block and finality certificate."""
        done = 0
        for height in range(self.chain.height + 1, peer.chain.height + 1):
            raw_block, raw_commit = peer.chain.store.get(height)
            self.on_commit(Block.decode(raw_block), Commit.decode(raw_commit))
            done += 1
        return done
