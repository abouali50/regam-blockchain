"""Consensus driver: runs the voting rules of node.py over a real network.

One height at a time, in rounds. Each round: PROPOSE -> PREVOTE -> PRECOMMIT.
Timeouts move a round forward when the proposer is silent or votes are split;
they grow with the round number so slow networks eventually synchronise.
A block commits as soon as precommits from more than 2/3 of the stake are seen,
in whatever round they were cast.
"""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass

from .block import NIL, PRECOMMIT, PREVOTE, Commit, Proposal, Vote
from .chain import BlockError
from .consensus import quorum, select_proposer
from .p2p import MSG_PROPOSAL, MSG_VOTE

S_PROPOSE, S_PREVOTE, S_PRECOMMIT = 0, 1, 2
MAX_ROUND_AHEAD = 64
# Bodies held under one block id at a height. An honest proposer re-proposes the very
# same bytes, so a second body under the same id comes from a Byzantine proposer:
# one is enough to hold (the one executed is always kept apart, see _find_block).
MAX_BODIES_PER_ID = 2


@dataclass
class Timing:
    block_interval: float = 1.0   # pause between a commit and the next proposal
    propose: float = 2.0          # wait for a proposal before prevoting nil
    prevote: float = 1.0          # wait for a prevote quorum on one value
    precommit: float = 1.0        # wait for a precommit quorum on one value
    gossip: float = 1.0           # status / re-gossip period


def _now_ms() -> int:
    return int(time.time() * 1000)


class ConsensusDriver:
    def __init__(self, node, broadcast, timing: Timing, on_commit=None) -> None:
        self.node = node
        self.broadcast = broadcast     # callable(mtype, payload)
        self.t = timing
        self.on_commit = on_commit
        self.loop: asyncio.AbstractEventLoop | None = None
        self.height = 0
        self._raw: dict[int, bytes] = {}
        self._failed: set[bytes] = set()
        self.round = 0
        self.step = S_PROPOSE
        self.last_commit = 0.0
        self.proposals: dict[int, Proposal] = {}
        self.prevotes: dict[int, dict[bytes, Vote]] = {}
        self.precommits: dict[int, dict[bytes, Vote]] = {}
        self._timers: list = []
        self._scheduled: set = set()
        self._running = False

    # ----------------------------------------------------------------- lifecycle
    def start(self) -> None:
        self.loop = asyncio.get_running_loop()
        self.last_commit = self.loop.time()
        self._running = True
        self.new_height()

    def stop(self) -> None:
        self._running = False
        self._cancel_timers()

    def _cancel_timers(self) -> None:
        for timer in self._timers:
            timer.cancel()
        self._timers.clear()
        self._scheduled.clear()

    def _later(self, delay: float, fn, *args) -> None:
        self._timers.append(self.loop.call_later(delay, fn, *args))

    def _once(self, key, delay: float, fn) -> None:
        if key not in self._scheduled:
            self._scheduled.add(key)
            self._later(delay, fn, self.height, self.round)

    def new_height(self) -> None:
        """(Re)start consensus on top of the current chain tip."""
        if not self._running:
            return
        self._cancel_timers()
        self.height = self.node.chain.height + 1
        self.proposals, self.prevotes, self.precommits = {}, {}, {}
        # Per height: the bytes of each body held (encoded once, when it arrives) and
        # the bodies that already failed to commit (never tried twice). This bounds the
        # work of committing to one validation per distinct body, and the bodies to
        # MAX_BODIES_PER_ID per block id (third review, 8 December 2026).
        self._raw: dict[int, bytes] = {}
        self._failed: set[bytes] = set()
        self._start_round(0)

    def _start_round(self, round_: int) -> None:
        chain = self.node.chain
        self.round, self.step = round_, S_PROPOSE
        if not chain.validators:
            return
        delay = 0.0
        if round_ == 0:
            delay = max(0.0, self.last_commit + self.t.block_interval - self.loop.time())
        proposer = select_proposer(chain.validators, chain.tip_hash, self.height, round_)
        if proposer == self.node.address:
            self._later(delay, self._propose, self.height, round_)
        self._later(delay + self.t.propose * (1 + round_ / 2), self._timeout_propose,
                    self.height, round_)
        if round_ in self.proposals:
            self._do_prevote()
        if self.round == round_:
            self._check_votes(round_)

    def _is_current(self, height: int, round_: int) -> bool:
        return self._running and self.height == height and self.round == round_

    # --------------------------------------------------------------------- steps
    def _propose(self, height: int, round_: int) -> None:
        if not self._is_current(height, round_) or self.step != S_PROPOSE:
            return
        if round_ in self.proposals:
            return
        proposal = self.node.propose(round_, _now_ms())
        if proposal is None:
            return   # already proposed for this round before a restart: the round times out
        self.proposals[round_] = proposal
        self.broadcast(MSG_PROPOSAL, proposal.encode())
        self._do_prevote()

    def _do_prevote(self) -> None:
        if self.step != S_PROPOSE:
            return
        proposal = self.proposals.get(self.round)
        if proposal is not None:
            vote = self.node.on_proposal(proposal, _now_ms())
        else:
            vote = self.node.sign_nil(self.round, PREVOTE)
        self.step = S_PREVOTE
        height, round_ = self.height, self.round
        if vote is not None:
            self._emit(vote)
        if self._is_current(height, round_):
            self._check_votes(round_)

    def _precommit_nil(self) -> None:
        vote = self.node.sign_nil(self.round, PRECOMMIT)
        self.step = S_PRECOMMIT
        if vote is not None:
            self._emit(vote)

    def _timeout_propose(self, height: int, round_: int) -> None:
        if self._is_current(height, round_) and self.step == S_PROPOSE:
            self._do_prevote()

    def _timeout_prevote(self, height: int, round_: int) -> None:
        if self._is_current(height, round_) and self.step == S_PREVOTE:
            self._precommit_nil()
            if self._is_current(height, round_):
                self._check_votes(round_)

    def _timeout_precommit(self, height: int, round_: int) -> None:
        if self._is_current(height, round_):
            self._start_round(round_ + 1)

    # ------------------------------------------------------------------ messages
    def on_proposal(self, proposal: Proposal) -> bool:
        """Returns True when the proposal is new and legitimate (worth relaying)."""
        if not self._running or proposal.height != self.height:
            return False
        if proposal.round in self.proposals or proposal.round > self.round + MAX_ROUND_AHEAD:
            return False
        if not self.node.check_proposal(proposal):
            return False
        raw = proposal.block.encode()
        same_id = {self._bytes(p.block) for p in self.proposals.values()
                   if p.block.hash == proposal.block.hash}
        if raw not in same_id and len(same_id) >= MAX_BODIES_PER_ID:
            return False                      # a third body under one id: dropped, not relayed
        self.proposals[proposal.round] = proposal
        self._raw[id(proposal.block)] = raw
        if proposal.round == self.round:
            self._do_prevote()
        if self._running and proposal.height == self.height:
            self._check_votes(proposal.round)   # its block may already have a quorum
        return True

    def on_vote(self, vote: Vote) -> bool:
        """Returns True when the vote is new and valid (worth relaying)."""
        if not self._running:
            return False
        if vote.height == self.height - 1:
            # A vote for the block just finalized, arriving late: the next block will
            # carry it, so its author is not counted as absent.
            return self.node.chain.add_tip_vote(vote)
        if vote.height != self.height:
            return False
        if vote.kind not in (PREVOTE, PRECOMMIT) or vote.round > self.round + MAX_ROUND_AHEAD:
            return False
        table = self.prevotes if vote.kind == PREVOTE else self.precommits
        if vote.validator in table.get(vote.round, ()):
            self.node.observe_vote(vote)   # may be a second, conflicting vote: keep the proof
            return False
        if not self.node.observe_vote(vote):
            return False
        self._add_vote(vote)
        return True

    def _emit(self, vote: Vote) -> None:
        self.broadcast(MSG_VOTE, vote.encode())
        self.node.observe_vote(vote)
        self._add_vote(vote)

    def _add_vote(self, vote: Vote) -> None:
        table = self.prevotes if vote.kind == PREVOTE else self.precommits
        votes = table.setdefault(vote.round, {})
        if vote.validator not in votes:
            votes[vote.validator] = vote
            self._check_votes(vote.round)

    def regossip(self) -> None:
        """Re-send what we hold for the current height (heals lost messages and
        brings a node that just reconnected up to date)."""
        proposal = self.proposals.get(self.round)
        if proposal is not None:
            self.broadcast(MSG_PROPOSAL, proposal.encode())
        for table in (self.prevotes, self.precommits):
            for votes in table.values():
                for vote in votes.values():
                    self.broadcast(MSG_VOTE, vote.encode())

    # --------------------------------------------------------------------- rules
    def _bytes(self, block) -> bytes:
        """The bytes of a block held at this height, encoded once."""
        raw = self._raw.get(id(block))
        if raw is None:
            raw = self._raw[id(block)] = block.encode()
        return raw

    def _find_block(self, block_hash: bytes):
        """The distinct bodies held under this block id that have not failed yet, the
        one already executed first. No block is encoded here: proposals were encoded
        once when they arrived."""
        chain = self.node.chain
        candidates = [(self._bytes(p.block), p.block) for p in self.proposals.values()
                      if p.block.hash == block_hash]
        valid = self.node.valid_block
        if valid is not None and valid.hash == block_hash:
            candidates.insert(0, (self._bytes(valid), valid))
        found, seen = [], set()
        for raw, block in candidates:
            if raw in seen or raw in self._failed:
                continue                      # same bytes again, or already refused
            seen.add(raw)
            if raw == chain._pending_raw:
                found.insert(0, block)        # executed already: commits at no cost
            else:
                found.append(block)
        return found

    @staticmethod
    def _stakes(votes: dict, validators: dict) -> dict[bytes, int]:
        out: dict[bytes, int] = {}
        for v in votes.values():
            out[v.block_hash] = out.get(v.block_hash, 0) + validators.get(v.validator, 0)
        return out

    def _check_votes(self, round_: int) -> None:
        if not self._running:
            return
        validators = self.node.chain.validators
        total = sum(validators.values())
        need = quorum(total)
        height = self.height

        # 1. A precommit quorum in any round finalises the block.
        precommits = self.precommits.get(round_, {})
        pc_stakes = self._stakes(precommits, validators)
        for block_hash, stake in pc_stakes.items():
            if block_hash != NIL and stake >= need:
                blocks = self._find_block(block_hash)
                if blocks and self._commit(blocks, round_, [v for v in precommits.values()
                                                            if v.block_hash == block_hash]):
                    return
                # no valid body held yet: the rounds go on, and syncing fetches the block

        # 2. More than 1/3 of the stake is already in a later round: join it.
        if round_ > self.round:
            voters = set(self.prevotes.get(round_, ())) | set(precommits)
            if sum(validators.get(a, 0) for a in voters) * 3 > total:
                self._start_round(round_)
            return
        if round_ < self.round:
            return

        # 3. Prevote quorum: lock and precommit.
        if self.step == S_PREVOTE:
            prevotes = self.prevotes.get(round_, {})
            pv_stakes = self._stakes(prevotes, validators)
            winner = next((bh for bh, s in pv_stakes.items() if s >= need), None)
            proposal = self.proposals.get(round_)
            if winner == NIL:
                self._precommit_nil()
            elif winner is not None and proposal is not None and proposal.block.hash == winner:
                vote = self.node.on_polka(proposal.block, round_,
                                          [v for v in prevotes.values() if v.block_hash == winner])
                self.step = S_PRECOMMIT
                if vote is not None:
                    self._emit(vote)
            elif sum(pv_stakes.values()) >= need:
                self._once(("prevote", round_), self.t.prevote, self._timeout_prevote)
            if not self._is_current(height, round_):
                return

        # 4. Precommits from 2/3 without agreement: give the round a last delay.
        if sum(self._stakes(self.precommits.get(round_, {}), validators).values()) >= need:
            self._once(("precommit", round_), self.t.precommit, self._timeout_precommit)

    def _commit(self, blocks, round_: int, votes) -> bool:
        """Commit the first body that validates. False if none does."""
        commit = Commit(self.height, round_, blocks[0].hash, tuple(votes))
        for block in blocks:
            try:
                self.node.on_commit(block, commit)
                break
            except BlockError:
                self._failed.add(self._bytes(block))
        else:
            return False   # cannot happen with an honest 2/3; never crash the node on it
        self.last_commit = self.loop.time()
        if self.on_commit is not None:
            self.on_commit(block, commit)
        self.new_height()
        return True
