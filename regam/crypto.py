"""Hashing, signatures, addresses and Merkle trees.

- BLAKE2b-256 with a per-purpose domain tag: a hash made for one purpose can never
  be replayed as a hash for another (leaf vs node, tx vs vote, ...).
- Ed25519 signatures: fast to verify, deterministic (no nonce-reuse key leaks as
  with ECDSA), and non-malleable in this implementation.
- Private keys never appear on-chain or in any encoded object.
"""
from __future__ import annotations

import hashlib

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)

HASH_LEN = 32
ADDR_LEN = 20
ZERO_HASH = bytes(HASH_LEN)
ZERO_ADDR = bytes(ADDR_LEN)


def h(tag: bytes, *parts: bytes) -> bytes:
    """Domain-separated BLAKE2b-256. `tag` is at most 16 bytes."""
    hasher = hashlib.blake2b(digest_size=HASH_LEN, person=tag)
    for p in parts:
        hasher.update(p)
    return hasher.digest()


# ----------------------------------------------------------------- keys / addresses

def address_from_pub(pub: bytes) -> bytes:
    return h(b"regam/addr", pub)[:ADDR_LEN]


def format_address(addr: bytes) -> str:
    """Human form with a 4-byte checksum, so a typo is rejected instead of burning funds."""
    return "RG" + addr.hex() + h(b"regam/cksum", addr)[:4].hex()


def parse_address(text: str) -> bytes:
    if len(text) != 2 + 2 * (ADDR_LEN + 4) or not text.startswith("RG"):
        raise ValueError("malformed address")
    raw = bytes.fromhex(text[2:])
    addr, cksum = raw[:ADDR_LEN], raw[ADDR_LEN:]
    if h(b"regam/cksum", addr)[:4] != cksum:
        raise ValueError("bad address checksum")
    return addr


class KeyPair:
    __slots__ = ("_sk", "public", "address")

    def __init__(self, sk: Ed25519PrivateKey) -> None:
        self._sk = sk
        self.public = sk.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw
        )
        self.address = address_from_pub(self.public)

    @classmethod
    def generate(cls) -> "KeyPair":
        return cls(Ed25519PrivateKey.generate())

    @classmethod
    def from_seed(cls, seed: bytes) -> "KeyPair":
        return cls(Ed25519PrivateKey.from_private_bytes(seed))

    def seed(self) -> bytes:
        return self._sk.private_bytes(
            serialization.Encoding.Raw,
            serialization.PrivateFormat.Raw,
            serialization.NoEncryption(),
        )

    def sign(self, msg: bytes) -> bytes:
        return self._sk.sign(msg)


def verify(pub: bytes, msg: bytes, sig: bytes) -> bool:
    try:
        Ed25519PublicKey.from_public_bytes(pub).verify(sig, msg)
        return True
    except (InvalidSignature, ValueError):
        return False


# ----------------------------------------------------------------------- Merkle tree

EMPTY_ROOT = h(b"regam/empty")


def leaf_hash(data: bytes) -> bytes:
    return h(b"regam/leaf", data)


def node_hash(left: bytes, right: bytes) -> bytes:
    return h(b"regam/node", left, right)


def _levels(leaves: list[bytes]) -> list[list[bytes]]:
    level = [leaf_hash(x) for x in leaves]
    levels = [level]
    while len(level) > 1:
        nxt = [node_hash(level[i], level[i + 1]) for i in range(0, len(level) - 1, 2)]
        if len(level) % 2:
            # An odd node is promoted, never duplicated: duplicating it is the
            # Bitcoin flaw (CVE-2012-2459) where two tx lists share one root.
            nxt.append(level[-1])
        level = nxt
        levels.append(level)
    return levels


def merkle_root(leaves: list[bytes]) -> bytes:
    if not leaves:
        return EMPTY_ROOT
    return _levels(leaves)[-1][0]


def merkle_proof(leaves: list[bytes], index: int) -> list[tuple[bytes, bool]]:
    """Inclusion proof: list of (sibling_hash, sibling_is_on_the_left)."""
    proof = []
    for level in _levels(leaves)[:-1]:
        sib = index ^ 1
        if sib < len(level):
            proof.append((level[sib], sib < index))
        index //= 2
    return proof


def merkle_proofs(leaves: list[bytes]) -> list[list[tuple[bytes, bool]]]:
    """The inclusion proof of every leaf, building the tree only once."""
    levels = _levels(leaves)[:-1] if leaves else []
    out = []
    for index in range(len(leaves)):
        proof = []
        for level in levels:
            sib = index ^ 1
            if sib < len(level):
                proof.append((level[sib], sib < index))
            index //= 2
        out.append(proof)
    return out


def verify_merkle_proof(leaf: bytes, proof: list[tuple[bytes, bool]], root: bytes) -> bool:
    cur = leaf_hash(leaf)
    for sibling, is_left in proof:
        cur = node_hash(sibling, cur) if is_left else node_hash(cur, sibling)
    return cur == root
