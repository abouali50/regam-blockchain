"""Consensus driver: runs the voting rules of node.py over a real network.

One height at a time, in rounds. Each round: PROPOSE -> PREVOTE -> PRECOMMIT.
Timeouts move a round forward when the proposer is silent or votes are split;
they grow with the round number so slow networks eventually synchronise.
A block commits as soon as precommits from more than 2/3 of the stake are seen,
in whatever round they were cast.
"""
from __future__ import annotations

import asyncio
import hashlib
import time
from contextlib import contextmanager
from dataclasses import dataclass, replace

from .block import NIL, PRECOMMIT, PREVOTE, Commit, Proposal, Vote
from .chain import BlockError, CertificateError, PendingProofError
from .consensus import quorum, select_proposer
from .p2p import MSG_PROPOSAL, MSG_VOTE

S_PROPOSE, S_PREVOTE, S_PRECOMMIT = 0, 1, 2
MAX_ROUND_AHEAD = 64
# Bodies held under one block id at a height. An honest proposer re-proposes the very
# same bytes, so a second body under the same id comes from a Byzantine proposer:
# one is enough to hold (the one executed is always kept apart, see _find_block).
MAX_BODIES_PER_ID = 2
# Bytes of block bodies held at one height, all ids together: about twelve blocks of
# the largest size. Every body held is counted. The budget grows only by the size of
# the two bodies consensus cannot do without, as they are *now* (computed each time,
# never remembered): the one this node executed and its locked/valid block. So at
# most MAX_HELD_BYTES plus two blocks are held, checked at every admission and after
# every local execution. To make room: rounds older than the current one go first,
# oldest first; then, for the current round only, future rounds, farthest first.
# A body that cannot fit is refused (not stored, not relayed). A body dropped and
# finalized later comes back by syncing (seventh review, 8 December 2026).
MAX_HELD_BYTES = 64 << 20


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
        self._bodies: dict[bytes, dict[bytes, object]] = {}
        self._body_round: dict[bytes, int] = {}   # bytes -> latest round that brought it
        self._held = 0                            # bytes of every body held in _bodies
        self._failed: set[bytes] = set()          # 32-byte digests of bodies refused
        self._valid_raw: tuple = (None, None)     # (valid block object, its bytes)
        self.round = 0
        self.step = S_PROPOSE
        self.last_commit = 0.0
        self.proposals: dict[int, Proposal] = {}
        self.prevotes: dict[int, dict[bytes, Vote]] = {}
        self.precommits: dict[int, dict[bytes, Vote]] = {}
        self._timers: list = []
        self._scheduled: set = set()
        self._running = False
        # (block, its prevotes) of a lock of this round the validator could not record: see retry
        self._polka: tuple | None = None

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
        # Per height, the bodies held, indexed by block id then by their bytes: one
        # object per distinct body, at most MAX_BODIES_PER_ID per id, encoded once when
        # it arrives. A copy of a known body received in another round shares that
        # object. Bodies that failed to execute are never tried again at this height.
        # Finding the bodies of an id is one lookup; nothing grows with the rounds but
        # the small per-round records (reviews of 8 December 2026, condition 3).
        self._bodies: dict[bytes, dict[bytes, object]] = {}
        self._body_round: dict[bytes, int] = {}   # bytes -> latest round that brought it
        self._held = 0                            # bytes of every body held in _bodies
        self._failed: set[bytes] = set()          # 32-byte digests of bodies refused
        self._valid_raw: tuple = (None, None)     # (valid block object, its bytes)
        self._start_round(0)

    def _start_round(self, round_: int) -> None:
        chain = self.node.chain
        self.round, self.step = round_, S_PROPOSE
        self._polka = None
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
        with self.block_execution():
            proposal = self.node.propose(round_, _now_ms())
        if proposal is None:
            return   # already proposed for this round before a restart: the round times out
        block = self._hold(proposal.block, round_)
        if block is None:
            return
        self.proposals[round_] = replace(proposal, block=block)
        self.broadcast(MSG_PROPOSAL, proposal.encode())
        self._do_prevote()

    def _do_prevote(self) -> None:
        if self.step != S_PROPOSE:
            return
        proposal = self.proposals.get(self.round)
        if proposal is not None:
            with self.block_execution():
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
        block = self._hold(proposal.block, proposal.round)
        if block is None:
            return False                      # a third body under one id: dropped, not relayed
        if block is not proposal.block:       # a copy of a body held: keep one object
            proposal = replace(proposal, block=block)
        self.proposals[proposal.round] = proposal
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

    def retry(self) -> None:
        """Ask the validator again for the votes of the round in progress that it decided
        and could not give: its disk refused to record them, and nothing leaves that is not
        written first. The step is already counted as done, so nothing else would ask again,
        and a round that needs this vote would wait for it forever. Called at every period;
        nothing happens when nothing is owed. Only what was decided is asked again, in the
        round where it was decided: never a new vote."""
        if not self._running or self.step == S_PROPOSE:
            return
        me = self.node.address
        if me not in self.prevotes.get(self.round, ()):
            vote = self.node.owed(self.round, PREVOTE)
            if vote is not None:
                self._emit(vote)        # may bring the quorum, the lock, even the final block
        if self.step != S_PRECOMMIT or me in self.precommits.get(self.round, ()):
            return
        vote = self.node.owed(self.round, PRECOMMIT)
        if vote is None and self._polka is not None:
            # the lock itself could not be written: ask for it again, the same way
            with self.block_execution():
                vote = self.node.on_polka(self._polka[0], self.round, self._polka[1])
        if vote is not None:
            self._polka = None
            self._emit(vote)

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
    def _hold(self, block, round_: int | None = None):
        """Keep `block` among the bodies of its id, within the byte budget. Returns
        the object to use (the one already held if the bytes are known), or None if
        the id has its quota or the budget has no room for it."""
        round_ = self.round if round_ is None else round_
        self._enforce()
        bodies = self._bodies.get(block.hash, {})
        raw = block.encode()
        known = bodies.get(raw)
        if known is not None:
            self._body_round[raw] = max(self._body_round[raw], round_)
            return known
        needed = self._needed()
        if len(bodies) >= MAX_BODIES_PER_ID:
            if raw not in needed:
                return None
            # The incoming body is one of at most two needed bodies. With two
            # different bodies already cached, at least one is replaceable.
            victim = min((entry for entry in bodies if entry not in needed),
                         key=self._body_round.__getitem__)
            self._drop(victim)
        if raw not in needed and not self._make_room(len(raw), round_):
            return None
        self._bodies.setdefault(block.hash, {})[raw] = block
        self._body_round[raw] = round_
        self._held += len(raw)
        return block

    def _needed(self) -> set:
        """The bodies consensus cannot do without, as they are now."""
        return {r for r in (self.node.chain._pending_raw, self._valid_bytes()) if r is not None}

    def _allowance(self) -> int:
        return MAX_HELD_BYTES + sum(len(r) for r in self._needed() if r in self._body_round)

    @contextmanager
    def block_execution(self):
        """Building, executing or rolling back a block can change the reserved bodies."""
        try:
            yield
        finally:
            self._enforce()

    def _enforce(self) -> None:
        """Release bodies that no longer qualify for either reserved slot."""
        if self._valid_raw[0] is not self.node.valid_block:
            self._valid_raw = (None, None)
        if self._held <= MAX_HELD_BYTES:
            return
        if self._make_room(0, self.round):
            return
        # Only nonessential bodies tagged with the current round can remain
        # over budget here. Preserve the active proposal until all others go.
        needed = self._needed()
        active = self.proposals.get(self.round)
        current = active.block if active is not None else None
        ordinary = [(raw, block) for bodies in self._bodies.values()
                    for raw, block in bodies.items() if raw not in needed]
        for raw, _ in sorted(ordinary, key=lambda item: item[1] is current):
            self._drop(raw)
            if self._held <= self._allowance():
                break

    def _make_room(self, size: int, round_: int) -> bool:
        """Drop bodies until `size` more bytes fit: rounds older than both `round_`
        and the current round first, oldest first; then, when room is made for the
        current round, future rounds, farthest first. Needed bodies always stay.
        False if it cannot fit."""
        def fits():
            return self._held + size <= self._allowance()
        if fits():
            return True
        needed = self._needed()
        limit = min(round_, self.round)
        for raw, r in sorted(self._body_round.items(), key=lambda x: x[1]):
            if fits() or r >= limit:
                break
            if raw not in needed:
                self._drop(raw)
        if not fits() and round_ == self.round:
            for raw, r in sorted(self._body_round.items(), key=lambda x: -x[1]):
                if fits() or r <= self.round:
                    break
                if raw not in needed:
                    self._drop(raw)
        return fits()

    def _drop(self, raw: bytes) -> None:
        """Forget a held body and the proposals that carried it."""
        for block_hash, bodies in list(self._bodies.items()):
            block = bodies.pop(raw, None)
            if block is None:
                continue
            if not bodies:
                del self._bodies[block_hash]
            for rnd in [k for k, p in self.proposals.items() if p.block is block]:
                del self.proposals[rnd]
            break
        del self._body_round[raw]
        self._held -= len(raw)

    def _valid_bytes(self):
        valid = self.node.valid_block
        if valid is None:
            self._valid_raw = (None, None)
            return None
        if self._valid_raw[0] is not valid:
            self._valid_raw = (valid, valid.encode())
        return self._valid_raw[1]

    def _find_block(self, block_hash: bytes):
        """The bodies held under this block id that have not failed, the one already
        executed first, and this node's locked/valid block always among them even when
        the id has its quota: one dictionary lookup, no scan of the rounds."""
        bodies = dict(self._bodies.get(block_hash, {}))
        valid = self.node.valid_block
        if valid is not None and valid.hash == block_hash:
            bodies.setdefault(self._valid_bytes(), valid)
        pending = self.node.chain._pending_raw
        ready = [(raw != pending, raw != self._valid_raw[1], b) for raw, b in bodies.items()
                 if _digest(raw) not in self._failed]
        return [b for *_, b in sorted(ready, key=lambda x: x[:2])]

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
                polka = [v for v in prevotes.values() if v.block_hash == winner]
                with self.block_execution():
                    vote = self.node.on_polka(proposal.block, round_, polka)
                self.step = S_PRECOMMIT
                if vote is not None:
                    self._emit(vote)
                elif self.node.storage_error is not None:
                    self._polka = (proposal.block, polka)   # its disk refused: asked again by retry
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
                with self.block_execution():
                    self.node.on_commit(block, commit)
                break
            except (CertificateError, PendingProofError):
                # the votes, or a proof this node does not have yet (a receipt from
                # another shard): not the body. It is tried again later.
                return False
            except BlockError:
                self._failed.add(_digest(block.encode()))   # the body itself is invalid
        else:
            return False   # cannot happen with an honest 2/3; never crash the node on it
        self.last_commit = self.loop.time()
        if self.on_commit is not None:
            self.on_commit(block, commit)
        self.new_height()
        return True


def _digest(raw: bytes) -> bytes:
    """A fixed-size fingerprint of a block body (32 bytes, whatever its size)."""
    return hashlib.blake2b(raw, digest_size=32).digest()
