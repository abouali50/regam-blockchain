"""L'index des pools avec cadenas : quels contrats de la chaîne sont des pools, dans
l'ordre de leur déploiement (regam/storage.py, Blockchain._pools_deployed).

Un vrai réseau local en mémoire : de vrais blocs, de vraies transactions de déploiement.
L'index est tenu bloc après bloc ; sur une base remplie avant qu'il existe, il est
complété une fois au démarrage.
Author: Aziz Mernissi
"""
from __future__ import annotations

import os
import time

import pytest

from regam import UNIT, Blockchain, KeyPair
from regam import pools
from regam.block import Block, Commit
from regam.config import Params
from regam.network import LocalNetwork
from regam.rsvm import contract_address
from regam.rsvm.script import compile_script
from regam.storage import MemoryStore, SqliteStore
from regam.tokens import token_id
from regam.transaction import CONTRACT_DEPLOY, contract_deploy, token_create

EXAMPLES = os.path.join(os.path.dirname(__file__), "..", "docs", "exemples-rsvm")
P = Params(epoch_blocks=5, committee_min=4, max_block_txs=100, puzzle_log_n=4, puzzle_r=1,
           puzzle_bits=2, unbonding_blocks=7)
CID = P.chain_id
FEE = P.base_fee * P.max_fee_multiplier
T0 = 1_700_000_000_000
# Les blocs du réseau local portent l'heure réelle : un cadenas d'un an à partir d'aujourd'hui.
FAR = int(time.time() * 1000) + 365 * 86_400_000


def _compile(name: str):
    with open(os.path.join(EXAMPLES, name), encoding="utf-8") as f:
        return compile_script(f.read())


POOL, COUNTER = _compile("pool.rsc"), _compile("compteur.rsc")


class Chain:
    """Un réseau de quatre validateurs et trois comptes, qui avance bloc par bloc."""

    def __init__(self) -> None:
        self.users = [KeyPair.generate() for _ in range(3)]
        self.net, _, self.genesis = LocalNetwork.create(
            [10 * P.min_deposit] * 4, {k.address: 6_000 * UNIT for k in self.users}, P,
            timestamp_ms=T0, liquid=10 * UNIT)
        self.chain = self.net.nodes[0].chain
        self.nonces = {k.address: 0 for k in self.users}

    def nonce(self, k: KeyPair) -> int:
        self.nonces[k.address] += 1
        return self.nonces[k.address] - 1

    def token(self, k: KeyPair) -> bytes:
        n = self.nonce(k)
        self.net.submit(token_create(k, 1_000_000, 0, "POOL", "Jeton", n, FEE, CID))
        return token_id(k.address, n)

    def pool(self, k: KeyPair, tid: bytes, until: int = FAR) -> bytes:
        """Envoie le déploiement d'un pool ; rend l'adresse qu'il aura s'il réussit."""
        n = self.nonce(k)
        self.net.submit(contract_deploy(k, POOL.runtime, n, P.base_fee, CID, 1_500_000, init=POOL.init,
                                        args=POOL.init_args(int.from_bytes(tid, "big"), until)))
        return contract_address(k.address, n)

    def counter(self, k: KeyPair) -> bytes:
        n = self.nonce(k)
        self.net.submit(contract_deploy(k, COUNTER.runtime, n, P.base_fee, CID, 400_000, init=COUNTER.init))
        return contract_address(k.address, n)

    def block(self) -> Block:
        self.net.mine(extra_keys=self.users)
        return self.net.step()[0]


def scenario() -> tuple[Chain, dict[str, bytes]]:
    """Quatre pools sur cinq blocs, parmi d'autres contrats et un déploiement raté."""
    c = Chain()
    a, b, d = c.users
    tid = c.token(a)
    c.block()                                        # bloc 1 : le jeton
    made = {"A": c.pool(a, tid), "compteur": c.counter(b)}
    c.block()                                        # bloc 2 : un pool, un autre contrat
    made["B"], made["C"] = c.pool(a, tid), c.pool(a, bytes(32))   # C : pour un jeton inconnu
    made["raté"] = c.pool(d, tid, until=1)           # date passée : le contrat refuse de naître
    c.block()                                        # bloc 3 : deux pools et un déploiement raté
    c.block()                                        # bloc 4 : rien
    made["D"] = c.pool(b, tid)
    c.block()                                        # bloc 5 : un pool
    return c, made


def positions(c: Chain) -> list[tuple[int, int, bytes]]:
    """Ce que l'index doit contenir, relu dans les blocs eux-mêmes : chaque déploiement
    dont le contrat existe avec le code du pool, du plus récent au plus ancien."""
    out = []
    for height in range(1, c.chain.height + 1):
        block = Block.decode(c.chain.store.get(height)[0])
        for i, tx in enumerate(block.txs):
            if tx.kind == CONTRACT_DEPLOY:
                addr = contract_address(tx.sender, tx.nonce)
                found = pools.version_of(c.chain.state, addr)
                if found and found[1]:
                    out.append((height, i, addr))
    return sorted(out, reverse=True)


def test_l_index_liste_les_pools_et_seulement_eux():
    c, made = scenario()
    listed = c.chain.store.pools(50)
    assert [addr for _, _, addr in listed] and listed == positions(c)
    assert {addr for _, _, addr in listed} == {made["A"], made["B"], made["C"], made["D"]}
    assert [h for h, _, _ in listed] == [5, 3, 3, 2]            # du plus récent au plus ancien
    assert listed[0][2] == made["D"] and listed[-1][2] == made["A"]
    assert c.chain.store.pool_count() == 4
    # ni le compteur (un autre contrat), ni le déploiement raté (aucun contrat à l'adresse)
    assert pools.version_of(c.chain.state, made["compteur"])[1] is None
    assert pools.version_of(c.chain.state, made["raté"]) is None
    assert c.chain.store.pools_indexed() == c.chain.store.indexed() == c.chain.height == 5


def test_les_quatre_validateurs_ont_le_meme_index():
    c, _ = scenario()
    lists = [n.chain.store.pools(50) for n in c.net.nodes]
    assert all(one == lists[0] for one in lists) and len(lists[0]) == 4


def test_la_liste_se_lit_par_pages():
    c, _ = scenario()
    everything = c.chain.store.pools(50)
    first = c.chain.store.pools(2)
    assert first == everything[:2]
    second = c.chain.store.pools(2, before=first[-1][:2])
    assert second == everything[2:4]
    assert c.chain.store.pools(2, before=second[-1][:2]) == []
    # un curseur au milieu d'un bloc : la page suivante reprend juste après, dans ce bloc
    in_block_3 = [row for row in everything if row[0] == 3]
    assert len(in_block_3) == 2
    assert c.chain.store.pools(1, before=in_block_3[0][:2]) == [in_block_3[1]]


def _copy_to_disk(c: Chain, path: str) -> Blockchain:
    """La même chaîne sur une base SQLite, bloc après bloc, comme un nœud qui la suit."""
    chain = Blockchain(c.genesis, store=SqliteStore(path))
    for height in range(1, c.chain.height + 1):
        raw_block, raw_commit = c.chain.store.get(height)
        chain.commit_block(Block.decode(raw_block), Commit.decode(raw_commit))
    return chain


def test_la_base_sur_disque_tient_le_meme_index(tmp_path):
    c, _ = scenario()
    path = str(tmp_path / "chain.db")
    disk = _copy_to_disk(c, path)
    assert disk.store.pools(50) == c.chain.store.pools(50) == positions(c)
    assert disk.store.pools(2, before=disk.store.pools(2)[-1][:2]) == positions(c)[2:4]
    assert disk.store.pool_count() == 4 and disk.store.pools_indexed() == 5
    disk.store.close()
    # un redémarrage relit la chaîne : rien n'est ajouté deux fois, rien n'est perdu
    again = Blockchain(c.genesis, store=SqliteStore(path))
    assert again.store.pools(50) == positions(c) and again.store.pool_count() == 4


@pytest.mark.parametrize("reached", [0, 2, 3])
def test_une_base_remplie_avant_l_index_est_completee_au_demarrage(tmp_path, reached):
    """Le testnet de Paris avait déjà ses pools quand la liste est arrivée : ses blocs
    étaient indexés, sans les pools. Ici la base est remise dans cet état (la marque des
    pools arrêtée au bloc `reached`, rien au-delà), puis le nœud redémarre."""
    c, _ = scenario()
    path = str(tmp_path / "chain.db")
    _copy_to_disk(c, path).store.close()
    store = SqliteStore(path)
    with store.db:
        store.db.execute("DELETE FROM pool WHERE height > ?", (reached,))
        store.db.execute("INSERT OR REPLACE INTO meta VALUES ('pools_to', ?)", (reached,))
    assert len(store.pools(50)) == len([row for row in positions(c) if row[0] <= reached])
    store.close()
    chain = Blockchain(c.genesis, store=SqliteStore(path))
    assert chain.store.pools(50) == positions(c)
    assert chain.store.pools_indexed() == chain.store.indexed() == 5


def test_le_rattrapage_ne_se_fait_qu_une_fois(tmp_path):
    """La marque dit jusqu'où l'index est complet : à jour, les blocs ne sont pas relus.
    (Ici des lignes sont effacées sous une marque à jour : elles ne reviennent pas.)"""
    c, _ = scenario()
    path = str(tmp_path / "chain.db")
    _copy_to_disk(c, path).store.close()
    store = SqliteStore(path)
    with store.db:
        store.db.execute("DELETE FROM pool")
    store.close()
    chain = Blockchain(c.genesis, store=SqliteStore(path))
    assert chain.store.pools(50) == [] and chain.store.pools_indexed() == 5


def test_un_reseau_sans_contrats_ne_relit_aucun_bloc(monkeypatch):
    """Sur le mainnet d'aujourd'hui la règle des contrats n'a pas de hauteur : il ne peut
    y avoir aucun pool, et le rattrapage ne décode pas un seul bloc."""
    from regam.upgrades import CONTRACTS, NEVER
    c, _ = scenario()
    store = MemoryStore()
    for height in range(1, c.chain.height + 1):
        store.append(height, *c.chain.store.get(height))
    store._indexed = c.chain.height                   # indexée, sans les pools
    chain = c.chain
    chain.store = store
    chain.state.activations = {**chain.state.activations, CONTRACTS: NEVER}
    monkeypatch.setattr(Block, "decode", lambda *a, **k: pytest.fail("un bloc a été relu"))
    chain._backfill_pools()
    assert store.pools(50) == [] and store.pools_indexed() == chain.height


def test_la_ligne_de_la_liste_resume_la_fiche():
    c, made = scenario()
    chain = c.chain
    where = (chain.height + 1, chain.tip.timestamp_ms + chain.params.block_time_ms, 1)
    full = pools.sheet(chain.state, made["A"], *where)
    line = pools.summary(full, 2)
    assert line == {
        "address": full["address"], "version": "PoolCadenas 1", "created_height": 2,
        "state": "created", "buying": False,
        "token": {"id": full["token"]["id"], "known": True, "symbol": "POOL", "name": "Jeton", "decimals": 0},
        "lock": full["lock"], "rgc": "0", "worst": full["worst"],
        "alerts": sum(s["level"] == "danger" for s in full["signals"]),
        "cautions": sum(s["level"] == "warn" for s in full["signals"])}
    # un pool créé pour un jeton inconnu : une alerte, et pas de nom à montrer
    unknown = pools.summary(pools.sheet(chain.state, made["C"], *where), 3)
    assert unknown["token"] == {"id": bytes(32).hex(), "known": False}
    assert unknown["alerts"] >= 1 and unknown["worst"] == "danger"


# ============================================================== la route du nœud
def _route(chain, path: str):
    from regam.rpc import RpcServer

    class _Node:
        pass

    class _Service:
        node = _Node()
    _Service.node.chain = chain
    return RpcServer(_Service(), "127.0.0.1", 0)._route("GET", path, b"")


def test_la_liste_du_noeud_se_lit_par_pages_de_vingt():
    """Vingt-trois pools : une page de vingt et son curseur, puis les trois derniers."""
    c = Chain()
    a = c.users[0]
    tid = c.token(a)
    c.block()
    made = []
    for size in (4, 4, 4, 4, 4, 3):
        made += [c.pool(a, tid) for _ in range(size)]
        c.block()
    chain = c.chain
    everything = [addr for _, _, addr in chain.store.pools(100)]
    assert len(everything) == 23 and set(everything) == set(made)

    code, first = _route(chain, "/pool/list")
    assert code == 200 and first["count"] == 23 and len(first["pools"]) == pools.LIST_PAGE == 20
    assert first["height"] == chain.height and first["next"] is not None
    code, second = _route(chain, "/pool/list/" + first["next"])
    assert code == 200 and len(second["pools"]) == 3 and second["next"] is None
    from regam.crypto import format_address
    got = [p["address"] for p in first["pools"] + second["pools"]]
    assert got == [format_address(addr) for addr in everything]       # tous, une fois, dans l'ordre
    # chaque ligne est le résumé de la fiche du même pool, lue au même bloc
    code, full = _route(chain, "/pool/" + got[0])
    created = chain.store.pools(1)[0][0]
    assert code == 200 and first["pools"][0] == pools.summary(full, created)
    assert first["pools"][0]["created_height"] > first["pools"][-1]["created_height"]


@pytest.mark.parametrize("cursor", ["abc", "5", "5.x", ""])
def test_un_curseur_mal_ecrit_est_refuse(cursor):
    c, _ = scenario()
    if cursor == "":
        assert _route(c.chain, "/pool/list/")[0] == 200          # sans curseur : la première page
        return
    with pytest.raises(ValueError):                              # le nœud en fait une erreur 400
        _route(c.chain, "/pool/list/" + cursor)


def test_une_chaine_sans_pool_donne_une_liste_vide():
    c = Chain()
    c.counter(c.users[0])
    c.block()
    code, body = _route(c.chain, "/pool/list")
    assert code == 200 and body["pools"] == [] and body["count"] == 0 and body["next"] is None
