"""Shards: several chains that share one currency.

Each account lives on exactly one shard, decided by its address. A transfer to
an account of another shard is done in two steps:

  1. on the sender's shard, the amount leaves the account and the block records
     a RECEIPT (who, to whom, how much), committed by `receipt_root` in its header;
  2. on the recipient's shard, a later block presents that receipt with the proof
     that the source block contains it, and credits the recipient.

Receipts between two shards are numbered and must be credited in order, so the
same receipt can never be credited twice and none can be skipped. A destination
shard only trusts a receipt whose source block is known to be final: that
knowledge comes from a `CrossShard` view (in a full network, a coordination
chain that follows every shard; in this version, the local simulator).
"""
from __future__ import annotations

from dataclasses import dataclass

from .codec import Reader, Writer
from .crypto import ADDR_LEN, HASH_LEN, merkle_proofs, merkle_root, verify_merkle_proof


def shard_of(address: bytes, shard_count: int) -> int:
    """Home shard of an account. Addresses are hashes, so accounts spread evenly."""
    if shard_count <= 1:
        return 0
    return int.from_bytes(address[-4:], "big") % shard_count


@dataclass(frozen=True)
class Receipt:
    source: int        # shard the coins left
    dest: int          # shard that will credit them
    seq: int           # position in the ordered flow from `source` to `dest`
    sender: bytes
    recipient: bytes
    amount: int

    def encode(self) -> bytes:
        w = Writer().u32(self.source).u32(self.dest).u64(self.seq)
        return w.raw(self.sender).raw(self.recipient).u64(self.amount).done()

    @classmethod
    def read(cls, r: Reader) -> "Receipt":
        return cls(r.u32(), r.u32(), r.u64(), r.raw(ADDR_LEN), r.raw(ADDR_LEN), r.u64())


def receipt_root(receipts) -> bytes:
    return merkle_root([r.encode() for r in receipts])


def prove_all(receipts, source_height: int) -> list:
    """Every receipt of one block, each with the proof that the block contains it."""
    proofs = merkle_proofs([r.encode() for r in receipts])
    return [Inbound(r, source_height, tuple(p)) for r, p in zip(receipts, proofs)]


@dataclass(frozen=True)
class Inbound:
    """A receipt presented to its destination shard, with the proof that the
    block at `source_height` on the source shard contains it."""
    receipt: Receipt
    source_height: int
    proof: tuple       # ((sibling hash, sibling is on the left), ...)

    def verify(self, root: bytes) -> bool:
        return verify_merkle_proof(self.receipt.encode(), list(self.proof), root)

    def encode(self) -> bytes:
        w = Writer().raw(self.receipt.encode()).u64(self.source_height).u32(len(self.proof))
        for sibling, is_left in self.proof:
            w.raw(sibling).u8(1 if is_left else 0)
        return w.done()

    @classmethod
    def decode(cls, data: bytes) -> "Inbound":
        r = Reader(data)
        receipt, height, n = Receipt.read(r), r.u64(), r.u32()
        if n > 64:
            raise ValueError("receipt proof too long")
        proof = tuple((r.raw(HASH_LEN), r.u8() == 1) for _ in range(n))
        r.end()
        return cls(receipt, height, proof)


class CrossShard:
    """What a shard needs to know about the others: the receipt root of a block
    that is FINAL on another shard, or None when that is not established."""

    def receipt_root(self, shard: int, height: int) -> bytes | None:
        raise NotImplementedError
