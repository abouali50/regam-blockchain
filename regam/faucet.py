"""The tap of a test network (« robinet d'essai », docs/ROBINET.md).

A test network is only useful to strangers if they can get its coins without asking
anyone to type a command on a server. A node of a TEST network can hold a small wallet
and give a few coins from it to whoever asks (POST /faucet), within strict limits. The
coins of a test network are worth nothing, yet the tap must not be emptied by one
visitor, and must never exist on a real network:

- it exists only when the configuration of the node names a key for it, and never on a
  network listed in upgrades.ACTIVATIONS: a listed network is a running, real one
  (the mainnet), and a tap configured there by mistake stays closed;
- nor on a network that carries the number of a listed one (upgrades.NETWORK_NUMBERS):
  what a visitor signs there would be valid on the real network too, and a tap is what
  invites visitors. Such a test network starts again with a number of its own first;
- one gift per address and per day, a few per client address and per day, a total per
  day, and nothing to an address that already holds as much as a gift;
- its wallet holds little: what it can lose is what was put into it.

Nothing here is a rule of the chain: a gift is an ordinary transfer, signed with the
key of the tap and sent like any other. The counts are kept in memory: a restart of the
node forgets them, and the wallet of the tap stays the limit that cannot be passed.
Author: Aziz Mernissi
"""
from __future__ import annotations

import ipaddress
import json
import time

from .crypto import KeyPair, format_address
from .mempool import MempoolError
from .transaction import transfer
from .upgrades import ACTIVATIONS, reserved_number

UNIT = 10 ** 9
DAY_MS = 86_400_000
AMOUNT = 20 * UNIT          # one gift: enough to create a token and a pool, and to trade
PER_CLIENT = 3              # gifts per client address and per day
PER_DAY = 100               # gifts per day, in all
MAX_AMOUNT = 1_000 * UNIT   # a configuration asking for more is a mistake
# Refusals that pass with time (HTTP 429); the others are refusals of principle (403).
LIMITS = frozenset({"address", "client", "day", "busy"})


class FaucetRefused(Exception):
    """No gift, and why: `reason` is a short code a page turns into a sentence,
    `retry_ms` how long to wait when waiting helps (0 otherwise)."""

    def __init__(self, reason: str, retry_ms: int = 0) -> None:
        super().__init__(reason)
        self.reason = reason
        self.retry_ms = max(int(retry_ms), 0)


def client_key(client: str) -> str:
    """Who is counted as one client. An IPv6 address counts by its /64: whoever holds
    one address there usually holds them all."""
    try:
        ip = ipaddress.ip_address(client)
    except ValueError:
        return client
    if ip.version == 6:
        return str(ipaddress.ip_network(f"{ip}/64", strict=False).network_address) + "/64"
    return str(ip)


class Faucet:
    def __init__(self, keypair: KeyPair, amount: int = AMOUNT, per_client: int = PER_CLIENT,
                 per_day: int = PER_DAY, clock=None) -> None:
        if not 0 < amount <= MAX_AMOUNT or per_client < 1 or per_day < 1:
            raise ValueError("bad faucet settings")
        self.key = keypair
        self.address = keypair.address
        self.amount = amount
        self.per_client = per_client
        self.per_day = per_day
        self._clock = clock or (lambda: int(time.time() * 1000))
        self._by_address: dict[bytes, int] = {}        # address -> time of its gift
        self._by_client: dict[str, list[int]] = {}     # client -> times of its gifts
        self._gifts: list[int] = []                    # times of all the gifts of the day

    @staticmethod
    def allowed_on(genesis_hash: bytes, chain_id: int) -> bool:
        """Never on a listed network: a running, real one (upgrades.ACTIVATIONS). Nor on
        a network that carries the number of one: what is signed there is valid on the
        real network too (upgrades.NETWORK_NUMBERS)."""
        return genesis_hash.hex() not in ACTIVATIONS and not reserved_number(chain_id)

    @classmethod
    def from_config(cls, cfg, genesis_hash: bytes, chain_id: int, log=None) -> "Faucet | None":
        """The tap the configuration of a node asks for ({"key": path, "amount": coins,
        "per_client": n, "per_day": n}), or None: not asked for, a real network, a network
        that shares the number of one, or a configuration that cannot be read. A node
        always starts, with or without it."""
        say = log or (lambda _msg: None)
        if not cfg:
            return None
        if genesis_hash.hex() in ACTIVATIONS:
            say("robinet : refusé, ce réseau est un réseau réel (aucune pièce n'est donnée)")
            return None
        if not cls.allowed_on(genesis_hash, chain_id):
            say(f"robinet : refusé, ce réseau porte le numéro d'un réseau réel ({chain_id}) : ce qui "
                "est signé ici vaudrait aussi là-bas. Il lui faut d'abord son propre numéro (une "
                "nouvelle chaîne d'essai)")
            return None
        try:
            with open(cfg["key"], encoding="utf-8") as f:
                key = KeyPair.from_seed(bytes.fromhex(json.load(f)["private_key"]))
            tap = cls(key, int(round(float(cfg.get("amount", AMOUNT // UNIT)) * UNIT)),
                      int(cfg.get("per_client", PER_CLIENT)), int(cfg.get("per_day", PER_DAY)))
        except Exception as e:   # noqa: BLE001 - whatever is wrong, the node starts without the tap
            say(f"robinet : non démarré, configuration illisible ({type(e).__name__})")
            return None
        say(f"robinet d'essai ouvert : {tap.amount / UNIT:g} par adresse et par jour, "
            f"{tap.per_day} dons par jour au plus, portefeuille {format_address(tap.address)}")
        return tap

    def _forget(self, now: int) -> None:
        since = now - DAY_MS
        self._gifts = [t for t in self._gifts if t > since]
        self._by_address = {a: t for a, t in self._by_address.items() if t > since}
        self._by_client = {c: kept for c, times in self._by_client.items()
                           if (kept := [t for t in times if t > since])}

    def _room(self, service) -> tuple[int, int, int]:
        """(fee of a gift, nonce of the next one, gifts the wallet still covers), the
        gifts that wait for a block counted as given: every transaction of the tap is
        a gift, and one that waits is already promised."""
        chain = service.node.chain
        fee = chain.params.base_fee * chain.params.max_fee_multiplier
        account = chain.state.committed(self.address)
        nonce = service.node.mempool.pending_nonce(self.address)
        return fee, nonce, account.balance // (self.amount + fee) - (nonce - account.nonce)

    def status(self, service) -> dict:
        now = self._clock()
        self._forget(now)
        room = self._room(service)[2]
        return {"enabled": True, "amount": str(self.amount), "address": format_address(self.address),
                "balance": str(service.node.chain.state.committed(self.address).balance),
                "per_client": self.per_client, "per_day": self.per_day,
                "left_today": max(min(self.per_day - len(self._gifts), room), 0)}

    def give(self, service, to: bytes, client: str):
        """Send one gift to `to`, asked by `client`. Returns the transaction, already
        in the mempool of this node and on its way to the others. Raises FaucetRefused."""
        now = self._clock()
        self._forget(now)
        chain = service.node.chain
        who = client_key(client)
        if not self.allowed_on(chain.genesis_hash, chain.params.chain_id):
            # however this tap was made: never real coins, nor signatures a real network takes
            raise FaucetRefused("real")
        if to == self.address:
            raise FaucetRefused("self")
        if to in self._by_address:
            raise FaucetRefused("address", self._by_address[to] + DAY_MS - now)
        if chain.state.committed(to).balance >= self.amount:
            raise FaucetRefused("enough")
        asked = self._by_client.get(who, [])
        if len(asked) >= self.per_client:
            raise FaucetRefused("client", asked[0] + DAY_MS - now)
        if len(self._gifts) >= self.per_day:
            raise FaucetRefused("day", self._gifts[0] + DAY_MS - now)
        fee, nonce, room = self._room(service)
        if room < 1:
            raise FaucetRefused("empty")
        p = chain.params
        tx = transfer(self.key, to, self.amount, nonce, fee, p.chain_id)
        try:
            service.submit_tx(tx)
        except MempoolError:
            # Too many gifts waiting for a block, or a wallet that cannot cover them all.
            raise FaucetRefused("busy", 5_000) from None
        self._gifts.append(now)
        self._by_address[to] = now
        self._by_client.setdefault(who, []).append(now)
        return tx
