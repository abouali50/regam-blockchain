"""Proof of Light Work: the puzzle a light miner solves once per epoch.

The puzzle is memory-hard (scrypt) and its difficulty is FIXED: it does not rise
when the network grows, so there is no race for hardware, and one identity gets
at most one ticket per epoch whatever its computing power.

    digest = scrypt(seed of the epoch | public key | nonce)
    the ticket is valid when the first `puzzle_bits` bits of digest are zero

The seed is the hash of the last block of the previous epoch, so nobody can
prepare tickets in advance; the public key ties the work to one identity.

Checking a ticket costs one scrypt evaluation, the same as one attempt. That is
why blocks carry a bounded number of tickets and why results are cached.
"""
from __future__ import annotations

import hashlib

_SALT = b"regam/polw/1"
_cache: dict[tuple, bool] = {}
_CACHE_MAX = 50_000


def digest(params, seed: bytes, pub: bytes, nonce: bytes) -> bytes:
    n = 1 << params.puzzle_log_n
    memory = 128 * params.puzzle_r * n
    return hashlib.scrypt(seed + pub + nonce, salt=_SALT, n=n, r=params.puzzle_r, p=1,
                          maxmem=2 * memory + (1 << 20), dklen=32)


def meets(params, value: bytes) -> bool:
    return int.from_bytes(value, "big") >> (256 - params.puzzle_bits) == 0


def verify(params, seed: bytes, pub: bytes, nonce: bytes) -> bool:
    key = (params.puzzle_log_n, params.puzzle_r, params.puzzle_bits, seed, pub, nonce)
    known = _cache.get(key)
    if known is None:
        if len(nonce) != 8:
            return False
        known = meets(params, digest(params, seed, pub, nonce))
        if len(_cache) >= _CACHE_MAX:
            _cache.clear()
        _cache[key] = known
    return known


def solve(params, seed: bytes, pub: bytes, stop=None, start: int = 0,
          max_tries: int | None = None) -> bytes | None:
    """Search a nonce. `stop` is a threading.Event that aborts the search
    (for instance when the epoch ends). Returns None when aborted."""
    tries = 0
    counter = start
    while max_tries is None or tries < max_tries:
        if stop is not None and stop.is_set():
            return None
        nonce = counter.to_bytes(8, "big")
        if meets(params, digest(params, seed, pub, nonce)):
            key = (params.puzzle_log_n, params.puzzle_r, params.puzzle_bits, seed, pub, nonce)
            _cache[key] = True
            return nonce
        counter += 1
        tries += 1
    return None
