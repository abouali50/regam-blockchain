"""Blocks, votes, commit certificates and proposals."""
from __future__ import annotations

import dataclasses
from dataclasses import dataclass
from functools import cached_property

from .codec import CodecError, Reader, Writer
from .crypto import ADDR_LEN, HASH_LEN, SIG_LEN, ZERO_HASH, h, merkle_root
from .shard import Inbound
from .transaction import TICKET, Transaction

NIL = ZERO_HASH          # a vote for "no block this round"
PREVOTE, PRECOMMIT = 1, 2
PROPOSAL = 0             # not a vote: the step a proposer's own double-sign guard files under


@dataclass(frozen=True)
class Header:
    chain_id: int
    shard_id: int             # which shard of the network this block belongs to
    height: int
    parent_hash: bytes
    tx_root: bytes
    ticket_root: bytes        # Merkle root of the mining tickets carried by the block
    evidence_root: bytes
    receipt_root: bytes       # receipts this block sends to other shards
    inbound_root: bytes       # receipts from other shards this block credits
    votes_root: bytes         # the votes that finalized the parent block, carried by this one
    state_root: bytes
    timestamp_ms: int
    proposer: bytes
    base_fee: int
    tx_count: int
    # Merkle root of the block's contract receipts (rsvm.receipts_root), written from
    # the height of the rule CONTRACT_RECEIPTS (upgrades.py). None before that height:
    # the header is then encoded exactly as before the rule existed, so the hash of
    # every older block is unchanged.
    rsvm_root: bytes | None = None

    def encode(self) -> bytes:
        w = Writer()
        w.u32(self.chain_id).u32(self.shard_id).u64(self.height)
        w.raw(self.parent_hash).raw(self.tx_root).raw(self.ticket_root).raw(self.evidence_root)
        w.raw(self.receipt_root).raw(self.inbound_root).raw(self.votes_root).raw(self.state_root)
        w.u64(self.timestamp_ms)
        w.raw(self.proposer).u64(self.base_fee).u32(self.tx_count)
        if self.rsvm_root is not None:
            w.raw(self.rsvm_root)
        return w.done()

    @classmethod
    def decode(cls, data: bytes) -> "Header":
        r = Reader(data)
        hdr = cls(r.u32(), r.u32(), r.u64(), r.raw(HASH_LEN), r.raw(HASH_LEN), r.raw(HASH_LEN),
                  r.raw(HASH_LEN), r.raw(HASH_LEN), r.raw(HASH_LEN), r.raw(HASH_LEN),
                  r.raw(HASH_LEN), r.u64(), r.raw(ADDR_LEN), r.u64(), r.u32())
        if r.left():
            hdr = dataclasses.replace(hdr, rsvm_root=r.raw(HASH_LEN))
        r.end()
        return hdr

    @cached_property
    def hash(self) -> bytes:
        return h(b"regam/header", self.encode())


def vote_hash(chain_id: int, shard_id: int, height: int, round_: int, kind: int,
              block_hash: bytes) -> bytes:
    # The shard is signed too: a vote "for no block" would otherwise be valid on
    # every shard where the same validator sits.
    w = Writer().u32(chain_id).u32(shard_id).u64(height).u32(round_).u8(kind).raw(block_hash)
    return h(b"regam/vote", w.done())


@dataclass(frozen=True)
class Vote:
    chain_id: int
    shard_id: int
    height: int
    round: int
    kind: int
    block_hash: bytes
    validator: bytes
    signature: bytes

    @cached_property
    def sign_hash(self) -> bytes:
        return vote_hash(self.chain_id, self.shard_id, self.height, self.round, self.kind,
                         self.block_hash)

    def encode(self) -> bytes:
        w = Writer().u32(self.chain_id).u32(self.shard_id).u64(self.height).u32(self.round)
        return w.u8(self.kind).raw(self.block_hash).raw(self.validator).raw(self.signature).done()

    @classmethod
    def read(cls, r: Reader) -> "Vote":
        return cls(r.u32(), r.u32(), r.u64(), r.u32(), r.u8(), r.raw(HASH_LEN),
                   r.raw(ADDR_LEN), r.raw(SIG_LEN))


@dataclass(frozen=True)
class Evidence:
    """Two different votes signed by one validator for the same shard/height/round/step."""
    vote_a: Vote
    vote_b: Vote

    def encode(self) -> bytes:
        return self.vote_a.encode() + self.vote_b.encode()

    @classmethod
    def decode(cls, data: bytes) -> "Evidence":
        r = Reader(data)
        ev = cls(Vote.read(r), Vote.read(r))
        r.end()
        return ev


@dataclass(frozen=True)
class Block:
    header: Header
    txs: tuple
    evidence: tuple = ()
    inbound: tuple = ()       # receipts from other shards, credited before the transactions
    votes: tuple = ()         # precommits that finalized the parent: who voted, who did not

    @property
    def hash(self) -> bytes:
        return self.header.hash

    @staticmethod
    def tx_root(txs) -> bytes:
        return merkle_root([tx.hash + tx.signature for tx in txs])

    @staticmethod
    def ticket_root(txs) -> bytes:
        return merkle_root([tx.hash for tx in txs if tx.kind == TICKET])

    @staticmethod
    def evidence_root(evidence) -> bytes:
        return merkle_root([ev.encode() for ev in evidence])

    @staticmethod
    def inbound_root(inbound) -> bytes:
        return merkle_root([i.encode() for i in inbound])

    @staticmethod
    def votes_root(votes) -> bytes:
        return merkle_root([v.encode() for v in votes])

    def encode(self) -> bytes:
        w = Writer().var(self.header.encode()).u32(len(self.txs))
        for tx in self.txs:
            w.var(tx.encode())
        w.u32(len(self.evidence))
        for ev in self.evidence:
            w.var(ev.encode())
        w.u32(len(self.inbound))
        for inb in self.inbound:
            w.var(inb.encode())
        w.u32(len(self.votes))
        for v in self.votes:
            w.raw(v.encode())
        return w.done()

    @classmethod
    def decode(cls, data: bytes) -> "Block":
        r = Reader(data)
        header = Header.decode(r.var())
        txs = tuple(Transaction.decode(r.var()) for _ in range(r.u32()))
        evidence = tuple(Evidence.decode(r.var()) for _ in range(r.u32()))
        inbound = tuple(Inbound.decode(r.var()) for _ in range(r.u32()))
        votes = tuple(Vote.read(r) for _ in range(r.u32()))
        r.end()
        return cls(header, txs, evidence, inbound, votes)


@dataclass(frozen=True)
class Commit:
    """Finality certificate: precommits from more than 2/3 of the stake."""
    height: int
    round: int
    block_hash: bytes
    votes: tuple

    def encode(self) -> bytes:
        w = Writer().u64(self.height).u32(self.round).raw(self.block_hash).u32(len(self.votes))
        for v in self.votes:
            w.raw(v.encode())
        return w.done()

    @classmethod
    def decode(cls, data: bytes) -> "Commit":
        r = Reader(data)
        height, round_, block_hash = r.u64(), r.u32(), r.raw(HASH_LEN)
        votes = tuple(Vote.read(r) for _ in range(r.u32()))
        r.end()
        return cls(height, round_, block_hash, votes)


def proposal_hash(chain_id: int, height: int, round_: int, block_hash: bytes,
                  pol_round: int) -> bytes:
    w = Writer().u32(chain_id).u64(height).u32(round_).raw(block_hash).u32(pol_round + 1)
    return h(b"regam/proposal", w.done())


@dataclass(frozen=True)
class Proposal:
    height: int
    round: int
    block: Block
    pol_round: int      # round of the prevote quorum justifying a re-proposal, or -1
    pol: tuple          # those prevotes
    proposer: bytes
    signature: bytes

    def encode(self) -> bytes:
        w = Writer().u64(self.height).u32(self.round).var(self.block.encode())
        w.u32(self.pol_round + 1).u32(len(self.pol))
        for v in self.pol:
            w.raw(v.encode())
        return w.raw(self.proposer).raw(self.signature).done()

    @classmethod
    def decode(cls, data: bytes) -> "Proposal":
        r = Reader(data)
        height, round_, block = r.u64(), r.u32(), Block.decode(r.var())
        pol_round = r.u32() - 1
        n = r.u32()
        if n > 10_000:
            raise CodecError("too many votes in proposal")
        pol = tuple(Vote.read(r) for _ in range(n))
        proposal = cls(height, round_, block, pol_round, pol, r.raw(ADDR_LEN), r.raw(SIG_LEN))
        r.end()
        return proposal
