"""Transactions (account model).

Replay protection is two-fold: `chain_id` (other networks) and a strictly
sequential per-account `nonce` (same network). The transaction id is the hash of
the signed fields only, so nobody can change a tx id by tweaking the signature
(the malleability problem Bitcoin had before SegWit).
"""
from __future__ import annotations

from .codec import CodecError, Reader, Writer
from .crypto import ADDR_LEN, ZERO_ADDR, KeyPair, address_from_pub, h, verify

TRANSFER, STAKE, UNSTAKE = 1, 2, 3
KINDS = (TRANSFER, STAKE, UNSTAKE)
MAX_AMOUNT = 1 << 127


class TxError(Exception):
    pass


class Transaction:
    __slots__ = ("chain_id", "kind", "sender_pub", "nonce", "to", "amount",
                 "max_fee", "tip", "data", "signature", "_hash", "_sender")

    def __init__(self, chain_id: int, kind: int, sender_pub: bytes, nonce: int,
                 to: bytes, amount: int, max_fee: int, tip: int = 0,
                 data: bytes = b"", signature: bytes = b"") -> None:
        self.chain_id = chain_id
        self.kind = kind
        self.sender_pub = sender_pub
        self.nonce = nonce
        self.to = to
        self.amount = amount
        self.max_fee = max_fee   # most the sender accepts to pay in total
        self.tip = tip           # part of the fee offered to the block proposer
        self.data = data         # opaque payload, reserved for the future Hidden Layer
        self.signature = signature
        self._hash: bytes | None = None
        self._sender: bytes | None = None

    # ------------------------------------------------------------------ identity
    def signing_bytes(self) -> bytes:
        w = Writer()
        w.u32(self.chain_id).u8(self.kind).raw(self.sender_pub).u64(self.nonce)
        w.raw(self.to).u128(self.amount).u64(self.max_fee).u64(self.tip).var(self.data)
        return w.done()

    @property
    def hash(self) -> bytes:
        if self._hash is None:
            self._hash = h(b"regam/tx", self.signing_bytes())
        return self._hash

    @property
    def sender(self) -> bytes:
        if self._sender is None:
            self._sender = address_from_pub(self.sender_pub)
        return self._sender

    # ----------------------------------------------------------------- signature
    def sign(self, kp: KeyPair) -> "Transaction":
        if kp.public != self.sender_pub:
            raise TxError("signing key does not match sender")
        self.signature = kp.sign(self.hash)
        return self

    def verify_signature(self) -> bool:
        return len(self.signature) == 64 and verify(self.sender_pub, self.hash, self.signature)

    # ---------------------------------------------------------------- validation
    def check_static(self, params) -> None:
        """Checks that need no chain state. Raises TxError."""
        if self.kind not in KINDS:
            raise TxError("unknown transaction kind")
        if len(self.sender_pub) != 32 or len(self.to) != ADDR_LEN:
            raise TxError("malformed key or address")
        if len(self.signature) != 64:
            raise TxError("malformed signature")
        if not 0 < self.amount < MAX_AMOUNT:
            raise TxError("amount out of range")
        if not 0 <= self.nonce < 1 << 64:
            raise TxError("nonce out of range")
        if not 0 <= self.tip <= self.max_fee < 1 << 64:
            raise TxError("fee fields out of range")
        if len(self.data) > params.max_tx_data:
            raise TxError("data too large")
        if self.kind == TRANSFER:
            if self.to == ZERO_ADDR:
                raise TxError("transfer to the zero address")
        elif self.to != ZERO_ADDR:
            raise TxError("staking transactions take no recipient")

    # ------------------------------------------------------------------ encoding
    def encode(self) -> bytes:
        return self.signing_bytes() + self.signature

    @classmethod
    def decode(cls, data: bytes) -> "Transaction":
        r = Reader(data)
        try:
            tx = cls(r.u32(), r.u8(), r.raw(32), r.u64(), r.raw(ADDR_LEN),
                     r.u128(), r.u64(), r.u64(), r.var(1 << 16), r.raw(64))
            r.end()
        except CodecError as e:
            raise TxError(f"malformed transaction: {e}") from e
        return tx


def transfer(kp: KeyPair, to: bytes, amount: int, nonce: int, max_fee: int,
             chain_id: int, tip: int = 0, data: bytes = b"") -> Transaction:
    return Transaction(chain_id, TRANSFER, kp.public, nonce, to, amount, max_fee, tip, data).sign(kp)


def stake(kp: KeyPair, amount: int, nonce: int, max_fee: int, chain_id: int,
          tip: int = 0) -> Transaction:
    return Transaction(chain_id, STAKE, kp.public, nonce, ZERO_ADDR, amount, max_fee, tip).sign(kp)


def unstake(kp: KeyPair, amount: int, nonce: int, max_fee: int, chain_id: int,
            tip: int = 0) -> Transaction:
    return Transaction(chain_id, UNSTAKE, kp.public, nonce, ZERO_ADDR, amount, max_fee, tip).sign(kp)
