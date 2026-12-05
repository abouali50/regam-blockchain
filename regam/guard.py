"""Protection against saturation: rate limits, misbehaviour scores, temporary bans.

Used by the P2P transport and by the HTTP API. Nothing here decides what is
valid on the chain: it only decides who a node keeps talking to.

  - TokenBucket: a rate with a burst. A sender that goes over it is cut off.
  - Guard: one score per IP address. Every fault adds to it; the score fades with
    time. Past the threshold, the address is banned, at first for a short time,
    then twice as long at each repeat, up to a ceiling. Loopback addresses (the
    other nodes of the same server) are never banned.

Bans are kept by IP address, not by node key: a new node key costs nothing, a new
address costs something.
"""
from __future__ import annotations

import ipaddress
import time

# Fault weights: the score at which an address is banned is BAN_SCORE.
BAN_SCORE = 100
FAULT_BAD_MESSAGE = 25       # a message that does not decode or does not verify
FAULT_FLOOD = 100            # over the message or byte rate: banned at once
FAULT_BAD_HANDSHAKE = 10     # a connection that fails or stalls the encrypted handshake
DECAY_PER_SECOND = 1.0       # the score fades: one honest mistake is forgotten in minutes


def is_loopback(ip: str) -> bool:
    try:
        return ipaddress.ip_address(ip.split("%")[0]).is_loopback
    except ValueError:
        return False


class TokenBucket:
    """`rate` tokens per second, at most `burst` saved up."""

    def __init__(self, rate: float, burst: float, clock=time.monotonic) -> None:
        self.rate = float(rate)
        self.burst = float(burst)
        self.clock = clock
        self.tokens = float(burst)
        self.stamp = clock()

    def take(self, n: float = 1.0) -> bool:
        now = self.clock()
        self.tokens = min(self.burst, self.tokens + (now - self.stamp) * self.rate)
        self.stamp = now
        if self.tokens >= n:
            self.tokens -= n
            return True
        return False


class Guard:
    def __init__(self, ban_seconds: float = 60.0, max_ban_seconds: float = 86_400.0,
                 trusted=(), clock=time.monotonic, max_entries: int = 10_000,
                 exempt_loopback: bool = True) -> None:
        self.exempt_loopback = exempt_loopback
        self.ban_seconds = ban_seconds
        self.max_ban_seconds = max_ban_seconds
        self.trusted = set(trusted)          # addresses never banned (besides loopback)
        self.clock = clock
        self.max_entries = max_entries
        self._score: dict[str, tuple[float, float]] = {}   # ip -> (score, at)
        self._banned: dict[str, float] = {}                 # ip -> until
        self._bans: dict[str, int] = {}                     # ip -> how many times banned
        self._buckets: dict[str, TokenBucket] = {}
        self.events: list[str] = []                         # last bans, for the log / API

    def exempt(self, ip: str) -> bool:
        return (self.exempt_loopback and is_loopback(ip)) or ip in self.trusted

    def is_banned(self, ip: str) -> bool:
        until = self._banned.get(ip)
        if until is None:
            return False
        if self.clock() >= until:
            del self._banned[ip]
            return False
        return True

    def banned(self) -> dict[str, float]:
        """Addresses banned right now, with the seconds left."""
        now = self.clock()
        return {ip: until - now for ip, until in self._banned.items() if until > now}

    def fault(self, ip: str, weight: float, reason: str = "") -> bool:
        """Count a fault. Returns True when it gets the address banned."""
        if self.exempt(ip):
            return False
        now = self.clock()
        score, at = self._score.get(ip, (0.0, now))
        score = max(0.0, score - (now - at) * DECAY_PER_SECOND) + weight
        if score < BAN_SCORE:
            self._remember(self._score, ip, (score, now))
            return False
        self._score.pop(ip, None)
        times = self._bans.get(ip, 0)
        duration = min(self.max_ban_seconds, self.ban_seconds * (2 ** min(times, 30)))
        self._remember(self._bans, ip, times + 1)
        self._remember(self._banned, ip, now + duration)
        self.events = (self.events + [f"{ip} banni {int(duration)} s : {reason or 'abus'}"])[-20:]
        return True

    def allow(self, ip: str, key: str, rate: float, burst: float) -> bool:
        """A per-address rate limit named `key` (for example connections per second)."""
        if self.exempt(ip):
            return True
        name = f"{key}|{ip}"
        bucket = self._buckets.get(name)
        if bucket is None:
            bucket = TokenBucket(rate, burst, self.clock)
            self._remember(self._buckets, name, bucket)
        return bucket.take()

    def _remember(self, table: dict, key, value) -> None:
        """Bounded tables: an attacker with many addresses cannot grow them forever."""
        if key not in table and len(table) >= self.max_entries:
            table.pop(next(iter(table)))
        table[key] = value
