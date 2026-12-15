"""Post-quantum proof of a node's identity, on top of the Noise handshake.

The handshake (noise.py) already keeps the traffic secret from a future quantum
computer: its session keys mix X25519 and ML-KEM-768. What it did not do is prove WHO
answers: a node proved its identity with its X25519 key alone, and a quantum computer
that finds that private key from the public one could pose as the node during a live
connection. This module adds the second proof, with the signature algorithm the chain
already uses for transactions and votes (ML-DSA-65, NIST FIPS 204).

The scheme is hybrid, as the key exchange is: a node keeps its X25519 node key, which
stays its name on the network ("nodekey@host:port"), and adds an ML-DSA-65 key. To pose
as a node one must now break BOTH.

  - In the handshake message that carries its X25519 key, a node adds a payload:
        version (1 byte, 0x01) | ML-DSA public key (1 + 1952 bytes) | signature (3309 bytes)
    The signature covers the hash of everything exchanged so far in THIS handshake (both
    one-time keys, the ML-KEM ciphertext, the network it belongs to), the signer's role
    and its X25519 key. A proof recorded in one connection is useless in another, and a
    man in the middle who changes one byte makes the two sides sign different hashes.
  - A node remembers which ML-DSA key each node key came with (its fingerprint, 32
    bytes): `pq_pins.json`, or the pins written in the configuration. From then on, a
    peer that shows another ML-DSA key under that node key is refused, in every mode.
  - A node that runs an older version sends no payload and ignores the one it receives:
    old and new nodes connect to each other as before. What a node does with a peer that
    sends no proof is its mode:
        learn     accepted (the default while a network is being updated);
        pinned    refused if that node key has already shown a proof: an attacker cannot
                  strip the proof of a node that is known;
        required  refused, whoever it is.

Nothing here changes what protects the ledger: every transaction, vote and block is
verified by its own ML-DSA signature on arrival, whatever the link it came by.

Author: Aziz Mernissi.
"""
from __future__ import annotations

import json
import os

from .crypto import PUB_LEN, SIG_LEN, KeyPair, h, verify

PROOF_VERSION = 1
PROOF_LEN = 1 + PUB_LEN + SIG_LEN
FINGERPRINT_LEN = 32
LEARN, PINNED, REQUIRED = "learn", "pinned", "required"
MODES = (LEARN, PINNED, REQUIRED)
MAX_LEARNED = 4_096               # pins kept in pq_pins.json
_TAG_PROOF = b"regam/p2p/pq1"     # what a proof signs
_TAG_ID = b"regam/p2p/pqid"       # the fingerprint of a node's ML-DSA key


class ProofError(ValueError):
    """A peer sent a proof that is not one: wrong size, wrong version, bad signature."""


def load_or_create_key(path: str) -> KeyPair:
    """The node's ML-DSA key for the network, next to node_key.json. It signs handshakes
    only: it holds no coins and casts no vote."""
    if os.path.exists(path):
        with open(path) as f:
            return KeyPair.from_seed(bytes.fromhex(json.load(f)["private_key"]))
    key = KeyPair.generate()
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)   # owner-only file
    with os.fdopen(fd, "w") as f:
        json.dump({"public_key": key.public.hex(), "fingerprint": fingerprint(key.public).hex(),
                   "private_key": key.seed().hex()}, f, indent=2)
    return key


def fingerprint(public: bytes) -> bytes:
    """The 32 bytes a node is remembered by."""
    return h(_TAG_ID, public)


def _signed(initiator: bool, transcript: bytes, node_key: bytes) -> bytes:
    """What a proof signs: the signer's role, the hash of the handshake so far, and the
    X25519 node key the proof vouches for."""
    return h(_TAG_PROOF, b"\x01" if initiator else b"\x00", transcript, node_key)


def make_proof(key: KeyPair, initiator: bool, transcript: bytes, node_key: bytes) -> bytes:
    """`initiator`: the role of the node that signs. `node_key`: its X25519 public key."""
    return bytes([PROOF_VERSION]) + key.public + key.sign(_signed(initiator, transcript, node_key))


def check_proof(payload: bytes, initiator: bool, transcript: bytes, node_key: bytes) -> bytes | None:
    """The ML-DSA public key `payload` proves, for the peer whose role is `initiator`
    and whose X25519 key is `node_key`. None when the peer sent no payload at all (an
    older node). A payload that is not a valid proof raises ProofError: it is never
    taken for "no proof"."""
    if not payload:
        return None
    if len(payload) != PROOF_LEN or payload[0] != PROOF_VERSION:
        raise ProofError("malformed post-quantum proof")
    public, signature = payload[1:1 + PUB_LEN], payload[1 + PUB_LEN:]
    if not verify(public, _signed(initiator, transcript, node_key), signature):
        raise ProofError("invalid post-quantum proof")
    return public


class Pins:
    """Which ML-DSA key (its fingerprint) each node key came with.

    `fixed`: written by the operator in the configuration; never changed by the node.
    The others are learned at the first connection where a node key shows a proof, and
    kept in `path`. A fixed pin wins over a learned one."""

    def __init__(self, path: str | None = None, fixed: dict[bytes, bytes] | None = None) -> None:
        self.path = path
        self.fixed = dict(fixed or {})
        self.learned: dict[bytes, bytes] = {}
        for node_key, pin in self.fixed.items():
            if len(node_key) != 32 or len(pin) != FINGERPRINT_LEN:
                raise ValueError("a post-quantum pin is a node key and a fingerprint of 32 bytes each")
        if path and os.path.exists(path):
            try:
                with open(path) as f:
                    data = json.load(f)
                for node_key, pin in data.items():
                    node_key, pin = bytes.fromhex(node_key), bytes.fromhex(pin)
                    if len(node_key) == 32 and len(pin) == FINGERPRINT_LEN:
                        self.learned[node_key] = pin
            except (OSError, ValueError, TypeError, AttributeError) as e:
                # A damaged file must not silently forget who is who: the operator decides.
                raise ValueError(f"{path} is unreadable ({e}): repair it or remove it; without it "
                                 "the node learns the post-quantum keys of its peers again") from e

    def get(self, node_key: bytes) -> bytes | None:
        pin = self.fixed.get(node_key)
        return pin if pin is not None else self.learned.get(node_key)

    def learn(self, node_key: bytes, pin: bytes) -> bool:
        """Remember `pin` for a node key that has none. False if it had one, or if the
        file is full (the node key is then simply not remembered)."""
        if self.get(node_key) is not None or len(self.learned) >= MAX_LEARNED:
            return False
        self.learned[node_key] = pin
        self._save()
        return True

    def _save(self) -> None:
        if not self.path:
            return
        tmp = self.path + ".tmp"
        try:
            with open(tmp, "w") as f:
                json.dump({k.hex(): v.hex() for k, v in sorted(self.learned.items())}, f, indent=1)
            os.replace(tmp, self.path)
        except OSError:
            pass              # kept in memory; written at the next pin


def parse_pins(raw: dict) -> dict[bytes, bytes]:
    """The pins of a configuration file: {"node key hex": "fingerprint hex"}."""
    pins = {}
    for node_key, pin in dict(raw or {}).items():
        try:
            node_key, pin = bytes.fromhex(str(node_key)), bytes.fromhex(str(pin))
        except ValueError as e:
            raise ValueError("pq_pins: node keys and fingerprints are written in hexadecimal") from e
        if len(node_key) != 32 or len(pin) != FINGERPRINT_LEN:
            raise ValueError("pq_pins: a node key and a fingerprint are 32 bytes each (64 hex characters)")
        pins[node_key] = pin
    return pins
