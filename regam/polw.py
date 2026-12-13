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

Version 2 (rule POLW2, upgrades.py): the definitive puzzle, Equihash. Solving one
instance fills and sorts a list of 2^(c+1) hashes (Wagner's algorithm, about one
second and a few dozen MB on a PC); checking a solution recomputes 32 hashes, a
few microseconds. The verification cost no longer limits the number of miners.
Its size follows the genesis: c = puzzle_log_n + 2 bits per collision (16 on the
mainnet: n = 96, k = 5). Any solution is accepted: one instance is the work, and an
instance without a solution (about one in six) is retried with the next nonce.
A faster machine earns nothing more: one ticket per identity and per epoch.

    header   = h("regam/eqh-head", seed of the epoch | address | nonce)
    X(i)     = first n bits of h("regam/equihash", header | i), i < 2^(c+1)
    solution = 32 distinct indices whose X XOR to zero, with Equihash's rules: in
               every subtree of 2^r indices the first r*c bits of the XOR are zero,
               and the left half starts with the smaller index (one order per
               solution).
"""
from __future__ import annotations

import hashlib

from .crypto import h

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


# ------------------------------------------------------------ version 2: Equihash
EQ_K = 5                      # 2^5 = 32 indices per solution
EQ_NONCE = 8
_EQ_CAP = 8                   # entries kept per collision bucket while solving


def eq_c(params) -> int:
    """Bits that collide at each step (16 on the mainnet)."""
    return params.puzzle_log_n + 2


def solution_len(params) -> int:
    """Bytes of a packed solution: 32 indices of c + 1 bits (68 on the mainnet)."""
    return (1 << EQ_K) * (eq_c(params) + 1) // 8


def proof_len(params) -> int:
    """Bytes of the puzzle part of a version 2 ticket: nonce and solution."""
    return EQ_NONCE + solution_len(params)


def eq_header(seed: bytes, address: bytes, nonce: bytes) -> bytes:
    return h(b"regam/eqh-head", seed, address, nonce)


def _xs(c: int, header: bytes, indices) -> list[int]:
    n = (EQ_K + 1) * c
    nbytes = (n + 7) // 8
    shift = nbytes * 8 - n
    base = hashlib.blake2b(digest_size=32, person=b"regam/equihash")
    base.update(header)
    out = []
    for i in indices:
        one = base.copy()
        one.update(i.to_bytes(4, "big"))
        out.append(int.from_bytes(one.digest()[:nbytes], "big") >> shift)
    return out


def pack(c: int, indices) -> bytes:
    bits = c + 1
    value = 0
    for i in indices:
        value = (value << bits) | i
    return value.to_bytes(len(indices) * bits // 8, "big")


def unpack(c: int, data: bytes) -> list[int] | None:
    bits = c + 1
    count = 1 << EQ_K
    if len(data) * 8 != count * bits:
        return None
    value = int.from_bytes(data, "big")
    mask = (1 << bits) - 1
    return [(value >> (bits * (count - 1 - j))) & mask for j in range(count)]


def eq_verify(c: int, header: bytes, indices) -> bool:
    """32 distinct indices that follow Equihash's rules (see the module text)."""
    if indices is None or len(indices) != 1 << EQ_K or len(set(indices)) != len(indices):
        return False
    n = (EQ_K + 1) * c
    level = list(zip(_xs(c, header, indices), [(i,) for i in indices]))
    for r in range(1, EQ_K + 1):
        nxt = []
        for a in range(0, len(level), 2):
            (xa, ia), (xb, ib) = level[a], level[a + 1]
            if ia[0] >= ib[0]:
                return False             # the left half must start with the smaller index
            x = xa ^ xb
            zero = n if r == EQ_K else r * c
            if x >> (n - zero):
                return False
            nxt.append((x, ia + ib))
        level = nxt
    return True


def eq_solve(c: int, header: bytes) -> list[tuple[int, ...]]:
    """Every solution found for one instance (Wagner's algorithm), often 1 or 2."""
    n = (EQ_K + 1) * c
    count = 1 << (c + 1)
    rows = list(zip(_xs(c, header, range(count)), [(i,) for i in range(count)]))
    for r in range(1, EQ_K):
        shift = n - r * c
        buckets: dict[int, list] = {}
        for row in rows:
            buckets.setdefault(row[0] >> shift, []).append(row)
        rows = []
        for group in buckets.values():
            size = min(len(group), _EQ_CAP)
            for a in range(size):
                xa, ia = group[a]
                for b in range(a + 1, size):
                    xb, ib = group[b]
                    x = xa ^ xb
                    if x and set(ia).isdisjoint(ib):
                        rows.append((x, ia + ib if ia[0] < ib[0] else ib + ia))
    buckets = {}
    for row in rows:
        buckets.setdefault(row[0], []).append(row)
    found = []
    for group in buckets.values():
        for a in range(len(group)):
            for b in range(a + 1, len(group)):
                ia, ib = group[a][1], group[b][1]
                if set(ia).isdisjoint(ib):
                    found.append(ia + ib if ia[0] < ib[0] else ib + ia)
    return found


def verify2(params, seed: bytes, address: bytes, proof: bytes) -> bool:
    """A version 2 puzzle proof: nonce, then the packed solution of that instance."""
    if len(proof) != proof_len(params):
        return False
    c = eq_c(params)
    return eq_verify(c, eq_header(seed, address, proof[:EQ_NONCE]), unpack(c, proof[EQ_NONCE:]))


def solve2(params, seed: bytes, address: bytes, stop=None, start: int = 0) -> bytes | None:
    """Nonce and solution of the first instance that has one. None when `stop` is set."""
    c = eq_c(params)
    counter = start
    while True:
        if stop is not None and stop.is_set():
            return None
        nonce = counter.to_bytes(EQ_NONCE, "big")
        header = eq_header(seed, address, nonce)
        for indices in eq_solve(c, header):
            if eq_verify(c, header, indices):
                return nonce + pack(c, indices)
        counter += 1


def make_proof(params, version: int, seed: bytes, kp, epoch: int, onion=None,
               stop=None) -> bytes | None:
    """What a miner puts in its ticket of `epoch` (transaction.ticket): the nonce in
    version 1; in version 2 the Equihash proof, then its beacon part (beacon.py),
    computed from `onion`, its chain as the state holds it (beacon.read_onion)."""
    if version < 2:
        return solve(params, seed, kp.public, stop)
    from . import beacon
    proof = solve2(params, seed, kp.address, stop)
    if proof is None:
        return None
    return proof + beacon.part(kp.seed(), onion, epoch)
