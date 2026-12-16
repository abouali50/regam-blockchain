"""Encrypted, mutually authenticated channel, hybrid post-quantum:
Noise_XXhfs_25519+MLKEM768_ChaChaPoly_BLAKE2b.

This is the Noise Protocol Framework (the design behind WireGuard and Lightning),
implemented from its specification with standard primitives only:
X25519 key exchange, ML-KEM-768 key encapsulation (NIST FIPS 203), ChaCha20-Poly1305
authenticated encryption, BLAKE2b hashing. Nothing cryptographic is invented here.

Handshake (three messages), where e = one-time key, e1 = one-time ML-KEM key,
s = long-term node key; "hfs" is the Noise extension for hybrid forward secrecy:
    -> e, e1
    <- e, ee, ekem1, s, es
    -> s, se
Properties: each side proves it owns its node key; node keys travel encrypted;
session keys come from one-time keys, so stealing a node key later does not
decrypt recorded traffic (forward secrecy); any modified byte is rejected.
Post-quantum: the session keys mix an X25519 secret AND an ML-KEM-768 secret. Traffic
recorded today stays secret even for a future quantum computer ("harvest now,
decrypt later"), and if ML-KEM were ever broken, X25519 still protects it.
The classic pattern (hybrid=False) is kept only to cross-check this code against an
independent implementation.

A handshake message may carry a payload, encrypted and bound to everything exchanged
before it. `payload_hash` is the hash of that "everything" for the last message read,
and `write` hands it to a function that builds the payload: this is where a node adds
its post-quantum proof of identity (pqauth.py).
"""
from __future__ import annotations

import hashlib
import hmac

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.mlkem import MLKEM768PrivateKey, MLKEM768PublicKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305

PROTOCOL_NAME = b"Noise_XXhfs_25519+MLKEM768_ChaChaPoly_BLAKE2b"
CLASSIC_NAME = b"Noise_XX_25519_ChaChaPoly_BLAKE2b"
KEM_PUB_LEN = 1184
KEM_CT_LEN = 1088
HASH_LEN = 64
DH_LEN = 32
TAG_LEN = 16
MAX_MESSAGE = 65535
_PATTERN = (("e", "e1"), ("e", "ee", "ekem1", "s", "es"), ("s", "se"))
_CLASSIC = (("e",), ("e", "ee", "s", "es"), ("s", "se"))
_RAW = (serialization.Encoding.Raw, serialization.PublicFormat.Raw)


class NoiseError(ValueError):
    pass


def generate_key() -> X25519PrivateKey:
    return X25519PrivateKey.generate()


def key_from_bytes(raw: bytes) -> X25519PrivateKey:
    return X25519PrivateKey.from_private_bytes(raw)


def key_to_bytes(key: X25519PrivateKey) -> bytes:
    return key.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw,
                             serialization.NoEncryption())


def public_bytes(key: X25519PrivateKey) -> bytes:
    return key.public_key().public_bytes(*_RAW)


def _hash(data: bytes) -> bytes:
    return hashlib.blake2b(data).digest()


def _hkdf(chaining_key: bytes, material: bytes) -> tuple[bytes, bytes]:
    temp = hmac.new(chaining_key, material, hashlib.blake2b).digest()
    out1 = hmac.new(temp, b"\x01", hashlib.blake2b).digest()
    out2 = hmac.new(temp, out1 + b"\x02", hashlib.blake2b).digest()
    return out1, out2


def _dh(private: X25519PrivateKey, public: bytes) -> bytes:
    try:
        return private.exchange(X25519PublicKey.from_public_bytes(public))
    except ValueError as e:   # malformed or low-order point
        raise NoiseError("invalid public key") from e


class CipherState:
    """One direction of traffic. The nonce is a counter: a replayed, dropped or
    reordered record fails authentication."""

    def __init__(self, key: bytes | None = None) -> None:
        self._aead = ChaCha20Poly1305(key) if key is not None else None
        self._n = 0

    @property
    def has_key(self) -> bool:
        return self._aead is not None

    def _nonce(self) -> bytes:
        if self._n >= (1 << 64) - 1:
            raise NoiseError("nonce exhausted")
        nonce = b"\x00\x00\x00\x00" + self._n.to_bytes(8, "little")
        self._n += 1
        return nonce

    def encrypt(self, ad: bytes, plaintext: bytes) -> bytes:
        if self._aead is None:
            return plaintext
        return self._aead.encrypt(self._nonce(), plaintext, ad)

    def decrypt(self, ad: bytes, ciphertext: bytes) -> bytes:
        if self._aead is None:
            return ciphertext
        try:
            return self._aead.decrypt(self._nonce(), ciphertext, ad)
        except InvalidTag as e:
            raise NoiseError("authentication failed") from e


class NoiseXX:
    def __init__(self, initiator: bool, static: X25519PrivateKey, prologue: bytes = b"",
                 ephemeral: X25519PrivateKey | None = None, hybrid: bool = True) -> None:
        self.initiator = initiator
        self._pattern = _PATTERN if hybrid else _CLASSIC
        self._s = static
        self._e = ephemeral          # only ever supplied by tests
        self._e1: MLKEM768PrivateKey | None = None
        self._re: bytes | None = None
        self._re1: bytes | None = None
        self.remote_static: bytes | None = None
        self._h = (PROTOCOL_NAME if hybrid else CLASSIC_NAME).ljust(HASH_LEN, b"\x00")
        self._ck = self._h
        self._cipher = CipherState()
        self._step = 0
        self.send_cipher: CipherState | None = None
        self.recv_cipher: CipherState | None = None
        self.payload_hash: bytes | None = None   # what the payload of the last message read is bound to
        self._mix_hash(prologue)

    # ---------------------------------------------------------- symmetric state
    def _mix_hash(self, data: bytes) -> None:
        self._h = _hash(self._h + data)

    def _mix_key(self, material: bytes) -> None:
        self._ck, temp = _hkdf(self._ck, material)
        self._cipher = CipherState(temp[:32])

    def _encrypt_and_hash(self, plaintext: bytes) -> bytes:
        ciphertext = self._cipher.encrypt(self._h, plaintext)
        self._mix_hash(ciphertext)
        return ciphertext

    def _decrypt_and_hash(self, ciphertext: bytes) -> bytes:
        plaintext = self._cipher.decrypt(self._h, ciphertext)
        self._mix_hash(ciphertext)
        return plaintext

    def _mix_dh(self, token: str) -> None:
        if token == "ee":
            self._mix_key(_dh(self._e, self._re))
        elif (token == "es") == self.initiator:
            self._mix_key(_dh(self._e, self.remote_static))
        else:
            self._mix_key(_dh(self._s, self._re))

    def _finish(self) -> None:
        self._step += 1
        if self._step == len(self._pattern):
            k1, k2 = _hkdf(self._ck, b"")
            c1, c2 = CipherState(k1[:32]), CipherState(k2[:32])
            self.send_cipher, self.recv_cipher = (c1, c2) if self.initiator else (c2, c1)
            self._s = self._e = self._e1 = None

    @property
    def complete(self) -> bool:
        return self.send_cipher is not None

    @property
    def handshake_hash(self) -> bytes:
        return self._h

    def _expect(self, writing: bool) -> tuple:
        if self._step >= len(self._pattern) or (self._step % 2 == 0) != (writing == self.initiator):
            raise NoiseError("handshake message out of order")
        return self._pattern[self._step]

    def _take(self, message: bytes, pos: int, size: int) -> tuple[bytes, int]:
        chunk = message[pos:pos + size]
        if len(chunk) != size:
            raise NoiseError("truncated handshake")
        return chunk, pos + size

    # ------------------------------------------------- one-time keys of a handshake
    # Fresh from the system's random source, every time. The vectors of the protocol
    # (rust/vecteurs_reseau.py) replay recorded handshakes by replacing these three in a
    # subclass; nothing else ever does.
    def _new_ephemeral(self) -> X25519PrivateKey:
        return X25519PrivateKey.generate()

    def _new_kem_key(self) -> MLKEM768PrivateKey:
        return MLKEM768PrivateKey.generate()

    def _encapsulate(self, kem_public: bytes) -> tuple[bytes, bytes]:
        """(shared secret, ciphertext) for the ML-KEM-768 public key of the peer."""
        try:
            return MLKEM768PublicKey.from_public_bytes(kem_public).encapsulate()
        except ValueError as e:
            raise NoiseError("invalid ML-KEM public key") from e

    # ----------------------------------------------------------------- messages
    def write(self, payload=b"") -> bytes:
        """`payload`: bytes, or a function that receives the hash of everything
        exchanged so far (this message's keys included) and returns the bytes."""
        out = b""
        for token in self._expect(True):
            if token == "e":
                if self._e is None:
                    self._e = self._new_ephemeral()
                pub = public_bytes(self._e)
                out += pub
                self._mix_hash(pub)
            elif token == "e1":
                self._e1 = self._new_kem_key()
                out += self._encrypt_and_hash(self._e1.public_key().public_bytes_raw())
            elif token == "ekem1":
                secret, ciphertext = self._encapsulate(self._re1)
                out += self._encrypt_and_hash(ciphertext)
                self._mix_key(secret)
            elif token == "s":
                out += self._encrypt_and_hash(public_bytes(self._s))
            else:
                self._mix_dh(token)
        if callable(payload):
            payload = payload(self._h)
        out += self._encrypt_and_hash(payload)
        self._finish()
        return out

    def read(self, message: bytes) -> bytes:
        if len(message) > MAX_MESSAGE:
            raise NoiseError("handshake message too long")
        pos = 0
        for token in self._expect(False):
            tag = TAG_LEN if self._cipher.has_key else 0
            if token == "e":
                self._re, pos = self._take(message, pos, DH_LEN)
                self._mix_hash(self._re)
            elif token == "e1":
                chunk, pos = self._take(message, pos, KEM_PUB_LEN + tag)
                self._re1 = self._decrypt_and_hash(chunk)
            elif token == "ekem1":
                chunk, pos = self._take(message, pos, KEM_CT_LEN + tag)
                ciphertext = self._decrypt_and_hash(chunk)
                try:
                    secret = self._e1.decapsulate(ciphertext)
                except ValueError as e:
                    raise NoiseError("invalid ML-KEM ciphertext") from e
                self._mix_key(secret)
            elif token == "s":
                chunk, pos = self._take(message, pos, DH_LEN + tag)
                self.remote_static = self._decrypt_and_hash(chunk)
            else:
                self._mix_dh(token)
        self.payload_hash = self._h
        payload = self._decrypt_and_hash(message[pos:])
        self._finish()
        return payload
