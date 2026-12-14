"""Le robinet d'essai (regam/faucet.py, docs/ROBINET.md) : quelques pièces d'essai pour
qui les demande, dans des limites strictes, et jamais sur un réseau réel.

D'abord le robinet seul, sur un vrai réseau local en mémoire et avec une horloge que
l'essai avance lui-même ; puis les routes du nœud (GET et POST /faucet, GET /robinet,
/status), appelées comme un navigateur ou un programme les appelle.
Author: Aziz Mernissi
"""
from __future__ import annotations

import asyncio
import http.client
import json
import os
from dataclasses import replace

import pytest

import regam.faucet as faucet_module
import regam.rpc as rpc_module
from regam import UNIT, KeyPair
from regam.config import Params
from regam.crypto import format_address
from regam.faucet import AMOUNT, DAY_MS, LIMITS, MAX_AMOUNT, PER_CLIENT, PER_DAY, Faucet, FaucetRefused, client_key
from regam.faucet_page import FAUCET_PAGE, TAP_JS
from regam.guard import Guard
from regam.mempool import MempoolError
from regam.network import LocalNetwork
from regam.rpc import RpcServer
from regam.service import NodeService
from regam.transaction import TRANSFER
from regam.upgrades import ACTIVATIONS, NETWORK_NUMBERS
from regam.wallet_page import wallet_page

from test_cli import free_base_port, get, procs, regam, start_node, wait_for  # noqa: F401
from test_network import FAST, P as NETWORK_P, make_genesis, wait_until

# Un réseau d'essai a son propre numéro : jamais celui du mainnet (un robinet y serait refusé).
NUMBER = 734_200_001
P = Params(chain_id=NUMBER, epoch_blocks=5, committee_min=4, max_block_txs=100, puzzle_log_n=4, puzzle_r=1,
           puzzle_bits=2, unbonding_blocks=7)
FEE = P.base_fee * P.max_fee_multiplier
GIFT = 20 * UNIT
T0 = 1_700_000_000_000
NOON = 1_800_000_000_000          # l'heure du robinet, que l'essai avance lui-même
MAINNET = "0568fed9d5d2378f056064cd9a5ba1a59536f775bf0b273016557c9d8ff16bcd"


class Net:
    """Un réseau local de quatre validateurs, un robinet et sa réserve."""

    def __init__(self, reserve: int = 1_000 * UNIT, held: dict | None = None, **settings) -> None:
        self.key = KeyPair.generate()
        balances = {self.key.address: reserve}
        balances.update(held or {})
        self.net, _, self.genesis = LocalNetwork.create([10 * P.min_deposit] * 4, balances, P,
                                                        timestamp_ms=T0, liquid=10 * UNIT)
        self.node = self.net.nodes[0]
        self.chain = self.node.chain
        self.now = NOON
        self.tap = Faucet(self.key, clock=lambda: self.now, **settings)

    # ce que le robinet attend d'un service de nœud (regam/service.py)
    def submit_tx(self, tx) -> None:
        self.node.submit_tx(tx)                # refusée ici : MempoolError, comme sur un nœud
        for other in self.net.nodes[1:]:
            try:
                other.submit_tx(tx)
            except MempoolError:
                pass

    def give(self, to: bytes | None = None, client: str = "203.0.113.5"):
        return self.tap.give(self, KeyPair.generate().address if to is None else to, client)

    def refused(self, to: bytes | None = None, client: str = "203.0.113.5") -> FaucetRefused:
        with pytest.raises(FaucetRefused) as e:
            self.give(to, client)
        return e.value

    def block(self) -> None:
        self.net.mine()
        self.net.step()

    def balance(self, address: bytes) -> int:
        return self.chain.state.committed(address).balance


# ============================================================== le robinet seul
def test_un_don_est_un_envoi_ordinaire_qui_arrive_au_bloc_suivant():
    n = Net()
    me = KeyPair.generate().address
    tx = n.give(me)
    assert (tx.kind, tx.to, tx.amount, tx.fee, tx.sender) == (TRANSFER, me, GIFT, FEE, n.key.address)
    assert tx.verify_signature() and n.balance(me) == 0          # pas encore dans un bloc
    n.block()
    assert n.balance(me) == GIFT
    # le robinet offre les frais les plus hauts qu'un bloc puisse demander, et paie ceux du bloc
    assert n.balance(n.key.address) == 1_000 * UNIT - GIFT - P.base_fee and P.base_fee < FEE


def test_les_valeurs_par_defaut_sont_celles_annoncees():
    assert (AMOUNT, PER_CLIENT, PER_DAY) == (20 * UNIT, 3, 100) and DAY_MS == 86_400_000
    assert LIMITS == {"address", "client", "day", "busy"}


def test_une_adresse_recoit_une_fois_par_jour():
    n = Net()
    me = KeyPair.generate().address
    n.give(me)
    e = n.refused(me, client="198.51.100.9")                     # même depuis une autre connexion
    assert (e.reason, e.retry_ms) == ("address", DAY_MS)
    n.now += 3_600_000
    assert n.refused(me).retry_ms == DAY_MS - 3_600_000
    n.now = NOON + DAY_MS - 1
    assert n.refused(me).reason == "address"
    n.now = NOON + DAY_MS                                        # un jour plus tard, jour pour jour
    assert n.give(me).to == me


def test_une_adresse_qui_a_deja_assez_ne_recoit_rien():
    full, almost = KeyPair.generate().address, KeyPair.generate().address
    n = Net(held={full: GIFT, almost: GIFT - 1})
    e = n.refused(full)
    assert (e.reason, e.retry_ms) == ("enough", 0)
    assert n.give(almost).amount == GIFT
    # le don reçu compte aussi : le lendemain, l'adresse qui l'a gardé a « assez »
    me = KeyPair.generate().address
    n.give(me, client="198.51.100.1")
    n.block()
    n.now += DAY_MS
    assert n.refused(me, client="198.51.100.2").reason == "enough"


def test_quelques_dons_par_connexion_et_par_jour():
    n = Net()
    for _ in range(3):
        n.give()
        n.now += 60_000
    e = n.refused()                                              # le quatrième, 3 minutes après le premier
    assert (e.reason, e.retry_ms) == ("client", DAY_MS - 180_000)
    assert n.give(client="203.0.113.6").amount == GIFT           # une autre connexion n'est pas punie
    n.now = NOON + DAY_MS - 1
    assert n.refused().reason == "client"
    n.now = NOON + DAY_MS                                        # le premier don a un jour : une place
    n.give()
    assert n.refused().retry_ms == 60_000                        # la suivante, quand le deuxième aura un jour


def test_une_adresse_ipv6_compte_par_reseau():
    assert client_key("203.0.113.5") == "203.0.113.5"
    assert client_key("2001:db8:1:2:aaaa::1") == client_key("2001:db8:1:2:bbbb::9") == "2001:db8:1:2::/64"
    assert client_key("2001:db8:1:3::1") != client_key("2001:db8:1:2::1")
    assert client_key("client-sans-adresse") == "client-sans-adresse"
    n = Net(per_client=2)
    n.give(client="2001:db8:1:2::1")
    n.give(client="2001:db8:1:2:ffff::2")
    assert n.refused(client="2001:db8:1:2:1234::3").reason == "client"
    assert n.give(client="2001:db8:1:3::1").amount == GIFT


def test_un_total_par_jour_pour_tout_le_monde():
    n = Net(per_day=4)
    for i in range(4):
        n.give(client=f"203.0.113.{i}")
        n.now += 1_000
    e = n.refused(client="203.0.113.99")
    assert (e.reason, e.retry_ms) == ("day", DAY_MS - 4_000)
    assert n.tap.status(n)["left_today"] == 0
    n.now = NOON + DAY_MS
    assert n.give(client="203.0.113.99").amount == GIFT and n.tap.status(n)["left_today"] == 0


def test_un_refus_ne_consomme_rien():
    full = KeyPair.generate().address
    n = Net(held={full: GIFT}, per_client=1, per_day=1)
    for _ in range(5):
        assert n.refused(full).reason == "enough"
        assert n.refused(n.key.address).reason == "self"
    assert n.tap.status(n)["left_today"] == 1
    assert n.give().amount == GIFT                               # le seul don du jour est toujours là


def test_la_reserve_du_robinet_est_la_limite():
    assert Net(reserve=GIFT + FEE - 1).refused().reason == "empty"
    n = Net(reserve=2 * (GIFT + FEE))
    assert n.tap.status(n)["left_today"] == 2 and n.tap.status(n)["balance"] == str(2 * (GIFT + FEE))
    n.give(client="203.0.113.1")
    assert n.tap.status(n)["left_today"] == 1                    # le don en attente est déjà compté
    n.give(client="203.0.113.2")
    e = n.refused(client="203.0.113.3")                          # deux dons attendent : plus rien à promettre
    assert (e.reason, e.retry_ms) == ("empty", 0) and n.tap.status(n)["left_today"] == 0
    n.block()
    assert n.balance(n.key.address) == 2 * (FEE - P.base_fee)    # il ne reste que des frais non dépensés
    assert n.refused(client="203.0.113.3").reason == "empty"


def test_le_robinet_ne_se_paie_pas_lui_meme():
    n = Net()
    assert n.refused(n.key.address).reason == "self"


def test_beaucoup_de_dons_dans_le_meme_bloc_puis_il_faut_attendre():
    n = Net(reserve=100_000 * UNIT, per_day=500)
    for i in range(64):                                          # ce qu'un compte peut avoir en attente
        n.give(client=f"198.51.{i // 250}.{i % 250}")
    e = n.refused(client="192.0.2.1")
    assert (e.reason, e.retry_ms) == ("busy", 5_000)
    assert n.tap.status(n)["left_today"] == 500 - 64             # le refus n'a rien compté
    n.block()
    assert n.give(client="192.0.2.1").nonce == 64


def test_la_memoire_du_robinet_reste_petite():
    n = Net(per_day=50)
    for i in range(30):
        n.give(client=f"203.0.113.{i}")
    assert len(n.tap._by_address) == len(n.tap._by_client) == len(n.tap._gifts) == 30
    n.now += DAY_MS
    n.tap.status(n)
    assert not n.tap._by_address and not n.tap._by_client and not n.tap._gifts


def test_des_reglages_insenses_sont_refuses():
    key = KeyPair.generate()
    for bad in ({"amount": 0}, {"amount": -1}, {"amount": MAX_AMOUNT + 1}, {"per_client": 0}, {"per_day": 0}):
        with pytest.raises(ValueError):
            Faucet(key, **bad)
    assert Faucet(key, amount=MAX_AMOUNT).amount == 1_000 * UNIT


# ============================================================== jamais sur un réseau réel
def test_le_mainnet_est_un_reseau_reel_et_n_a_jamais_de_robinet(tmp_path, monkeypatch):
    assert MAINNET in ACTIVATIONS
    for listed in ACTIVATIONS:                                   # tout réseau listé est un réseau réel
        assert Faucet.allowed_on(bytes.fromhex(listed), NETWORK_NUMBERS[listed]) is False
        assert Faucet.allowed_on(bytes.fromhex(listed), NUMBER) is False
    assert Faucet.allowed_on(bytes(32), NUMBER) is True          # un réseau d'essai n'est pas listé
    path = str(tmp_path / "robinet.json")
    key = KeyPair.generate()
    with open(path, "w") as f:
        json.dump({"private_key": key._seed.hex()}, f)
    said = []
    assert Faucet.from_config({"key": path}, bytes.fromhex(MAINNET), 7342, said.append) is None
    assert len(said) == 1 and "ce réseau est un réseau réel" in said[0]
    assert isinstance(Faucet.from_config({"key": path}, bytes(32), NUMBER, said.append), Faucet)
    # même un robinet fabriqué à la main ne donne rien sur un réseau listé
    n = Net()
    monkeypatch.setattr(faucet_module, "ACTIVATIONS", {n.chain.genesis_hash.hex(): {}})
    e = n.refused()
    assert (e.reason, e.retry_ms) == ("real", 0) and len(n.node.mempool) == 0


def test_la_configuration_d_un_noeud(tmp_path):
    path = str(tmp_path / "robinet.json")
    key = KeyPair.generate()
    with open(path, "w") as f:
        json.dump({"address": format_address(key.address), "private_key": key._seed.hex()}, f)
    said = []
    assert Faucet.from_config(None, bytes(32), NUMBER, said.append) is None and not said     # pas demandé
    assert Faucet.from_config({}, bytes(32), NUMBER, said.append) is None and not said
    tap = Faucet.from_config({"key": path}, bytes(32), NUMBER, said.append)
    assert (tap.address, tap.amount, tap.per_client, tap.per_day) == (key.address, AMOUNT, 3, 100)
    assert "robinet d'essai ouvert" in said[-1] and format_address(key.address) in said[-1]
    assert key._seed.hex() not in " ".join(said)                 # la clé ne va pas dans le journal
    tap = Faucet.from_config({"key": path, "amount": 0.5, "per_client": 1, "per_day": 7}, bytes(32), NUMBER)
    assert (tap.amount, tap.per_client, tap.per_day) == (UNIT // 2, 1, 7)
    # une configuration illisible : le nœud démarre quand même, sans robinet
    for bad in ({"key": str(tmp_path / "absente.json")}, {"key": path, "amount": 0},
                {"key": path, "amount": 5_000}, {"key": path, "amount": "beaucoup"},
                {"key": path, "per_day": 0}, {"amount": 20}, "robinet.json"):
        said.clear()
        assert Faucet.from_config(bad, bytes(32), NUMBER, said.append) is None
        assert len(said) == 1 and "non démarré" in said[0]
    with open(path, "w") as f:
        f.write("{ pas du json")
    assert Faucet.from_config({"key": path}, bytes(32), NUMBER, said.append) is None


def test_pas_de_robinet_sur_un_reseau_qui_porte_le_numero_du_mainnet(tmp_path):
    """Un réseau d'essai qui porterait le numéro du mainnet : ce qu'un visiteur y signe
    vaudrait aussi sur le mainnet. Le robinet, qui invite les visiteurs, y reste fermé."""
    assert NETWORK_NUMBERS[MAINNET] == 7342 == Params().chain_id
    assert Faucet.allowed_on(bytes(32), 7342) is False and Faucet.allowed_on(bytes(32), 7343) is True
    path = str(tmp_path / "robinet.json")
    key = KeyPair.generate()
    with open(path, "w") as f:
        json.dump({"private_key": key._seed.hex()}, f)
    said = []
    assert Faucet.from_config({"key": path}, bytes(32), 7342, said.append) is None
    assert len(said) == 1 and "porte le numéro d'un réseau réel (7342)" in said[0]
    assert "son propre numéro" in said[0]
    # même fabriqué à la main, il ne donne rien
    shared = Params(epoch_blocks=5, committee_min=4, max_block_txs=100, puzzle_log_n=4, puzzle_r=1,
                    puzzle_bits=2, unbonding_blocks=7)                 # le numéro par défaut : 7342
    net, _, _ = LocalNetwork.create([10 * shared.min_deposit] * 4, {key.address: 1_000 * UNIT}, shared,
                                    timestamp_ms=T0, liquid=10 * UNIT)

    class Service:
        node = net.nodes[0]
        submit_tx = staticmethod(net.nodes[0].submit_tx)
    with pytest.raises(FaucetRefused) as e:
        Faucet(key).give(Service(), KeyPair.generate().address, "203.0.113.5")
    assert e.value.reason == "real" and len(net.nodes[0].mempool) == 0
    # et un nœud d'un tel réseau le dit en démarrant, avec ou sans robinet demandé

    async def scenario():
        genesis, _, _ = make_genesis()                             # numéro par défaut : 7342
        logs = []
        svc = NodeService(genesis, None, timing=FAST, log=logs.append, faucet={"key": path})
        assert svc.faucet is None
        assert sum("attention : ce réseau porte le numéro d'un réseau réel (7342)" in line for line in logs) == 1
        assert sum("robinet : refusé, ce réseau porte le numéro d'un réseau réel" in line for line in logs) == 1
        svc.node.chain.store.close()
        own, _, _ = make_genesis(params=replace(NETWORK_P, chain_id=NUMBER))
        logs.clear()
        svc = NodeService(own, None, timing=FAST, log=logs.append, faucet={"key": path})
        assert isinstance(svc.faucet, Faucet) and not any("attention" in line for line in logs)
        svc.node.chain.store.close()
    asyncio.run(scenario())


# ============================================================== les routes du nœud
class _Service:
    """Ce que le serveur d'API lit d'un nœud, autour du réseau local d'un essai."""

    class p2p:                                   # /status compte les pairs : aucun ici
        book: dict = {}

        @staticmethod
        def peer_count() -> int:
            return 0

    def __init__(self, n: Net) -> None:
        self.node, self.submit_tx = n.node, n.submit_tx


def _lines(method: str, **headers) -> list[str]:
    return [f"{method} /faucet HTTP/1.1"] + [f"{k.replace('_', '-')}: {v}" for k, v in headers.items()] + ["", ""]


def _ask(server: RpcServer, to, client: str = "203.0.113.5", **headers):
    body = to if isinstance(to, bytes) else json.dumps({"to": to}).encode()
    return server._faucet("POST", _lines("POST", **headers), client, body)


def test_la_route_donne_et_dit_pourquoi_elle_refuse():
    n = Net(per_client=2)
    server = RpcServer(_Service(n), "127.0.0.1", 0, faucet=n.tap)
    me = format_address(KeyPair.generate().address)
    status, body = _ask(server, me)
    assert status == 200 and body == {"hash": body["hash"], "to": me, "amount": str(GIFT)}
    assert len(n.node.mempool) == 1 and len(bytes.fromhex(body["hash"])) == 32
    status, body = _ask(server, me)
    assert status == 429 and body["reason"] == "address" and body["retry_ms"] == DAY_MS
    assert "address" in body["error"]
    assert _ask(server, format_address(KeyPair.generate().address))[0] == 200
    status, body = _ask(server, format_address(KeyPair.generate().address))
    assert status == 429 and body["reason"] == "client" and 0 < body["retry_ms"] <= DAY_MS
    status, body = _ask(server, format_address(n.key.address), client="198.51.100.1")
    assert status == 403 and (body["reason"], body["retry_ms"]) == ("self", 0)
    assert len(n.node.mempool) == 2                              # deux dons, pas un de plus


def test_la_route_refuse_ce_qui_n_est_pas_une_adresse():
    n = Net()
    server = RpcServer(_Service(n), "127.0.0.1", 0, faucet=n.tap)
    good = format_address(KeyPair.generate().address)
    wrong = good[:-1] + ("0" if good[-1] != "0" else "1")        # une lettre mal copiée
    for bad in (wrong, good[:-2], good + "00", "RG", "", "bonjour", 12, None, ["RG"], {"a": 1},
                b"pas du json", b"[]", b'"RG"', b'{"vers": "RG"}', b""):
        status, body = _ask(server, bad)
        assert status == 400 and body["reason"] == "format", bad
    assert len(n.node.mempool) == 0
    assert _ask(server, "  " + good + "\n")[0] == 200            # des espaces autour d'un copier-coller


def test_la_page_d_un_autre_site_ne_peut_pas_faire_demander_ses_visiteurs():
    n = Net(per_client=50)
    server = RpcServer(_Service(n), "127.0.0.1", 0, faucet=n.tap)
    fresh = lambda: format_address(KeyPair.generate().address)   # noqa: E731
    site = "testnet.pay212.online"
    for origin in ("https://autre-site.example", "https://testnet.pay212.online.example",
                   "https://pay212.online", "http://localhost:8000", "null", "", "testnet.pay212.online",
                   "https://testnet.pay212.online:8443", "https://TESTNET.PAY212.ONLINE.evil.example"):
        status, body = _ask(server, fresh(), Host=site, Origin=origin)
        assert status == 403 and body["reason"] == "origin", origin
    assert _ask(server, fresh(), Origin="https://testnet.pay212.online")[0] == 403    # sans nom de site : refusé
    assert len(n.node.mempool) == 0
    # la page du site lui-même, en https (derrière Caddy) ou en http (un essai local)
    assert _ask(server, fresh(), Host=site, Origin="https://testnet.pay212.online")[0] == 200
    assert _ask(server, fresh(), Host=site, origin="HTTPS://Testnet.Pay212.Online")[0] == 200
    assert _ask(server, fresh(), Host="127.0.0.1:27621", Origin="http://127.0.0.1:27621")[0] == 200
    # un programme (pas de page, donc pas d'Origin) : son adresse est comptée comme les autres
    assert _ask(server, fresh(), Host=site)[0] == 200
    assert len(n.node.mempool) == 4


def test_la_route_n_existe_pas_sur_un_noeud_sans_robinet():
    n = Net()
    server = RpcServer(_Service(n), "127.0.0.1", 0)
    me = format_address(KeyPair.generate().address)
    assert _ask(server, me) == (404, {"error": "no faucet on this node"})
    assert server._faucet("GET", _lines("GET"), "203.0.113.5", b"") == (404, {"error": "no faucet on this node"})
    # sans robinet, /status répond exactement comme avant que le robinet existe : rien de plus
    without = server._route("GET", "/status", b"")[1]
    assert "faucet" not in without and list(without)[-1] == "block_time_ms"
    assert len(n.node.mempool) == 0
    with_tap = RpcServer(_Service(n), "127.0.0.1", 0, faucet=n.tap)
    said = with_tap._route("GET", "/status", b"")[1]
    assert said["faucet"] is True and list(said) == list(without) + ["faucet"]
    assert {k: v for k, v in said.items() if k != "faucet"} == without
    status, said = with_tap._faucet("GET", _lines("GET"), "203.0.113.5", b"")
    assert status == 200 and said == {
        "enabled": True, "amount": str(GIFT), "address": format_address(n.key.address),
        "balance": str(1_000 * UNIT), "per_client": 3, "per_day": 100, "left_today": 49}
    assert n.key._seed.hex() not in json.dumps(said)             # jamais la clé


def _http(port: int, method: str, path: str, body=None, **headers):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        data = json.dumps(body).encode() if body is not None else None
        conn.request(method, path, body=data, headers={k.replace("_", "-"): v for k, v in headers.items()})
        resp = conn.getresponse()
        text = resp.read().decode()
        return resp.status, dict(resp.getheaders()), text
    finally:
        conn.close()


def test_un_noeud_avec_robinet_de_bout_en_bout(tmp_path, monkeypatch):
    """Quatre validateurs et une passerelle publique qui tient le robinet, comme sur le
    serveur du testnet : les demandes arrivent par un proxy qui nomme le client."""
    monkeypatch.setattr(rpc_module, "FAUCET_RATE", 0.0001)       # le seau ne se remplit pas pendant l'essai
    monkeypatch.setattr(rpc_module, "FAUCET_BURST", 7)
    monkeypatch.setattr(rpc_module, "PUBLIC_TX_RATE", 0.0001)    # celui des transactions non plus : ils sont à part
    monkeypatch.setattr(rpc_module, "PUBLIC_TX_BURST", 2)

    async def scenario():
        genesis, vkeys, (alice, _) = make_genesis(params=replace(NETWORK_P, chain_id=NUMBER))
        tap_key = KeyPair.generate()
        path = str(tmp_path / "robinet.json")
        with open(path, "w") as f:
            json.dump({"private_key": tap_key._seed.hex()}, f)
        nodes = []
        for key in vkeys:
            svc = NodeService(genesis, key, timing=FAST)
            await svc.start()
            for other in nodes:
                svc.p2p.add_peer("127.0.0.1", other.p2p.port)
            nodes.append(svc)
        logs = []
        gate = NodeService(genesis, None, timing=FAST, public_gateway=True, log=logs.append,
                           guard=Guard(exempt_loopback=False),
                           faucet={"key": path, "amount": 5, "per_client": 2, "per_day": 10})
        await gate.start()
        for other in nodes:
            gate.p2p.add_peer("127.0.0.1", other.p2p.port)
        port = gate.rpc.port
        call = lambda *a, **k: asyncio.to_thread(_http, port, *a, **k)     # noqa: E731
        try:
            assert any("robinet d'essai ouvert" in line for line in logs)
            assert nodes[0].faucet is None and (await asyncio.to_thread(_http, nodes[0].rpc.port, "GET", "/robinet"))[0] == 404
            await wait_until(lambda: gate.node.chain.height >= 2, timeout=30)
            # la réserve : un envoi ordinaire vers l'adresse du robinet
            from regam.transaction import transfer
            fee = genesis.params.base_fee * genesis.params.max_fee_multiplier
            nodes[0].submit_tx(transfer(alice, tap_key.address, 100 * UNIT, 0, fee, genesis.params.chain_id))
            await wait_until(lambda: gate.node.chain.state.committed(tap_key.address).balance == 100 * UNIT, timeout=30)

            status, headers, page = await call("GET", "/robinet", X_Forwarded_For="203.0.113.50")
            assert status == 200 and headers["Content-Type"].startswith("text/html") and page == FAUCET_PAGE
            assert "default-src 'none'" in headers["Content-Security-Policy"]
            assert "connect-src 'self'" in headers["Content-Security-Policy"]
            assert headers["X-Frame-Options"] == "DENY" and headers["Cache-Control"] == "no-store"
            status, _, text = await call("GET", "/status", X_Forwarded_For="203.0.113.50")
            assert json.loads(text)["faucet"] is True
            status, _, text = await call("GET", "/faucet", X_Forwarded_For="203.0.113.50")
            assert status == 200 and json.loads(text)["amount"] == str(5 * UNIT)
            assert json.loads(text)["left_today"] == 10

            me = KeyPair.generate().address
            ask = lambda to, ip, **h: call("POST", "/faucet", {"to": format_address(to)},      # noqa: E731
                                           X_Forwarded_For=ip, **h)
            status, _, text = await ask(me, "198.51.100.7, 203.0.113.50")       # le dernier est le vrai client
            assert status == 200 and json.loads(text)["amount"] == str(5 * UNIT)
            await wait_until(lambda: gate.node.chain.state.committed(me).balance == 5 * UNIT, timeout=30)
            assert nodes[0].node.chain.state.committed(me).balance == 5 * UNIT   # arrivé chez les validateurs
            status, _, text = await ask(me, "203.0.113.51")
            assert status == 429 and json.loads(text)["reason"] == "address"
            # le client est le dernier de X-Forwarded-For : en inventer un devant ne change rien
            assert (await ask(KeyPair.generate().address, "1.2.3.4, 203.0.113.50"))[0] == 200
            status, _, text = await ask(KeyPair.generate().address, "9.9.9.9, 203.0.113.50")
            assert status == 429 and json.loads(text)["reason"] == "client"
            # une page d'un autre site
            status, _, text = await ask(KeyPair.generate().address, "203.0.113.60", Origin="https://ailleurs.example")
            assert status == 403 and json.loads(text)["reason"] == "origin"
            # trop de demandes à la suite : le seau du robinet, à part de celui des transactions
            codes = [(await ask(KeyPair.generate().address, "203.0.113.50"))[0] for _ in range(6)]
            assert codes[-1] == 429 and 429 in codes
            status, _, text = await ask(KeyPair.generate().address, "203.0.113.50")
            assert status == 429 and "reason" not in json.loads(text)           # la limite de débit, pas le robinet
            assert (await ask(KeyPair.generate().address, "203.0.113.77"))[0] == 200   # un autre client passe
            # les demandes au robinet n'ont rien pris au débit des transactions du même client, et l'inverse
            send = lambda ip: call("POST", "/tx", {"tx": "00"}, X_Forwarded_For=ip)             # noqa: E731
            assert [(await send("203.0.113.50"))[0] for _ in range(3)] == [400, 400, 429]
            assert [(await send("203.0.113.88"))[0] for _ in range(3)] == [400, 400, 429]
            assert (await ask(KeyPair.generate().address, "203.0.113.88"))[0] == 200
        finally:
            for svc in nodes + [gate]:
                await svc.stop()

    asyncio.run(scenario())


def test_un_noeud_lance_par_la_commande_lit_son_robinet(tmp_path, procs):
    """Le chemin réel : la commande `regam node` lit "faucet" dans config.json."""
    net = str(tmp_path / "net")
    base = free_base_port(4)
    regam("init", "--dir", net, "--validators", "1", "--base-port", str(base), "--block-time-ms", "300")
    home = os.path.join(net, "node1")
    key = os.path.join(home, "robinet.json")
    regam("keygen", "--out", key)
    with open(os.path.join(home, "config.json")) as f:
        config = json.load(f)
    config["faucet"] = {"key": key, "amount": 2, "per_day": 9}
    with open(os.path.join(home, "config.json"), "w") as f:
        json.dump(config, f)
    start_node(procs, home)
    port = config["rpc_port"]
    wait_for(lambda: get(port, "/status")[0] == 200, timeout=60)
    assert json.loads(get(port, "/status")[2])["faucet"] is True
    with open(key) as f:
        address = json.load(f)["address"]
    assert json.loads(get(port, "/faucet")[2]) == {
        "enabled": True, "amount": str(2 * UNIT), "address": address, "balance": "0",
        "per_client": 3, "per_day": 9, "left_today": 0}          # pas encore de réserve : rien à donner
    assert get(port, "/robinet")[0] == 200
    status, _, body = get(port, "/faucet", {"to": address})
    assert status == 403 and json.loads(body)["reason"] == "self"


# ============================================================== les pages
def test_les_phrases_du_robinet_sont_les_memes_sur_sa_page_et_dans_le_portefeuille():
    code = TAP_JS.strip()
    assert code in FAUCET_PAGE and code in wallet_page(7342)
    for reason in ("address", "client", "day", "busy", "enough", "empty", "self", "origin", "format", "real"):
        assert f"case '{reason}':" in code, reason
    for reason in LIMITS:                                        # tout refus du robinet a sa phrase
        assert f"case '{reason}':" in code


def test_la_page_ne_demande_jamais_de_cle():
    page = FAUCET_PAGE
    assert page.count("<input") == 1 and 'id="to"' in page       # un seul champ : l'adresse
    assert "type=\"password\"" not in page and "localStorage" not in page and "sessionStorage" not in page
    assert "innerHTML" not in page and "eval(" not in page and "document.write" not in page
    assert "Ta clé, les 16 groupes, ne se donne à personne" in page
    assert "http://" not in page and "https://" not in page      # aucun autre site
    assert os.path.exists(os.path.join(os.path.dirname(__file__), "..", "docs", "ROBINET.md"))
