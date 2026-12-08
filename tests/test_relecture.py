"""Relecture de sécurité du 8 décembre 2026 : un test par constat corrigé.

Chaque test rejoue le défaut décrit dans la relecture. S'il échoue, le défaut est revenu.
"""
import asyncio

import pytest

from regam import UNIT, Blockchain, KeyPair, LocalNetwork, Node, stake, transfer, unstake
from regam import mempool as mempool_mod
from regam.block import PRECOMMIT, PREVOTE, Block, Commit, Evidence
from regam.chain import BlockError
from regam.consensus import make_vote
from regam.crypto import h
from regam.mempool import MempoolError
from regam.p2p import _public_address
from regam.rpc import UNKNOWN_CLIENT, RpcServer
from regam.state import State, apply_tx, verify_account_proof
from regam.storage import MemoryStore, SqliteStore
from regam.transaction import TxError
from regam.upgrades import MANDATE_LOCK, activation_heights

from test_regam import CID, DEPOSIT, FEE, P, funded_state, make_net, run_to_epoch


# ------------------------------------------------------- 1. preuves de compte

def test_1_une_preuve_ne_fait_pas_disparaitre_un_compte_present():
    a, b = KeyPair.generate(), KeyPair.generate()
    st = funded_state((a, 7 * UNIT), (b, 3 * UNIT))
    root = st.root()
    honest = st.prove(a.address)
    assert verify_account_proof(root, a.address, honest)                   # inclusion
    nobody = KeyPair.generate().address
    assert verify_account_proof(root, nobody, st.prove(nobody))            # vraie absence
    (addr, leaf), = [e for e in honest["bucket"] if e[0] == a.address]
    pairs = [e for e in honest["bucket"] if e[0] != a.address]
    # les mêmes octets découpés autrement : l'adresse collée à son empreinte
    glued = sorted(pairs + [(addr + leaf, b"")])
    assert not verify_account_proof(root, a.address, dict(honest, account=None, bucket=glued))
    # autres formes irrégulières
    for bucket in ([(addr, leaf), (addr, leaf)],                 # doublon
                   [(addr, leaf[:-1])],                          # empreinte courte
                   [(addr[:-1], leaf)]):                         # adresse courte
        assert not verify_account_proof(root, a.address, dict(honest, bucket=bucket))
    assert not verify_account_proof(root, a.address, dict(honest, siblings=honest["siblings"][:-1]))
    assert not verify_account_proof(root, a.address, {"bucket": []})       # preuve incomplète


# -------------------------------------- 2, 3. voix couvertes par le dépôt

def _validator_nonce(chain, kp):
    return chain.state.get(kp.address).nonce


def test_2_un_membre_du_comite_ne_retire_pas_le_depot_de_ses_voix():
    net, vkeys, (alice, _, _), _ = make_net(funds=3 * DEPOSIT)
    chain = net.nodes[0].chain
    member = vkeys[0]
    assert chain.validators[member.address] == DEPOSIT // P.min_deposit
    # le dépôt entier couvre ses 10 voix : même un REGAM ne peut pas sortir
    tx = unstake(member, UNIT, _validator_nonce(chain, member), FEE, CID)
    with pytest.raises(MempoolError, match="backs the votes"):
        net.nodes[0].mempool.add(tx)
    st = chain.state
    st.snapshot()
    with pytest.raises(TxError, match="backs the votes"):
        apply_tx(st, tx, P.base_fee, chain.height + 1)
    st.revert()
    # ajouter puis retirer ce qui dépasse ses voix reste possible
    net.submit(stake(member, P.min_deposit // 2, _validator_nonce(chain, member), FEE, CID))
    net.step()
    net.submit(unstake(member, P.min_deposit // 2, _validator_nonce(chain, member), FEE, CID))
    net.step()
    assert chain.state.get(member.address).stake == DEPOSIT
    # quelqu'un qui ne siège pas retire son dépôt comme avant
    net.submit(stake(alice, DEPOSIT, 0, FEE, CID))
    net.step()
    net.submit(unstake(alice, DEPOSIT, 1, FEE, CID))
    net.step()
    assert chain.state.get(alice.address).stake == 0


def test_2_le_verrou_tient_quand_le_comite_est_reconduit():
    net, vkeys, _, _ = make_net()
    chain = net.nodes[0].chain
    before = chain.state.committee
    run_to_epoch(net, 1)          # personne ne mine : pas assez de candidats, comité reconduit
    net.step()
    assert chain.state.committee == before
    for member in vkeys:          # 3. aucun membre ne peut vider le comité en partant
        tx = unstake(member, DEPOSIT, _validator_nonce(chain, member), FEE, CID)
        with pytest.raises(MempoolError, match="backs the votes"):
            net.nodes[0].mempool.add(tx)
    assert sum(chain.validators.values()) == 4 * DEPOSIT // P.min_deposit


def test_2_avant_la_hauteur_d_activation_l_ancienne_regle_s_applique():
    member = KeyPair.generate()
    st = State(P)
    acc = st.mut(member.address)
    acc.balance, acc.stake, acc.pubkey = UNIT, DEPOSIT, member.public
    st.total_supply = UNIT + DEPOSIT
    st.committee, st.committee_votes, st.committee_missed = (member.address,), (10,), (0,)
    tx = unstake(member, DEPOSIT, 0, FEE, CID)
    st.activations = {MANDATE_LOCK: 100}
    st.snapshot()
    apply_tx(st, tx, P.base_fee, 99)          # bloc 99 : rejoué tel qu'il a été accepté
    st.revert()
    with pytest.raises(TxError):
        apply_tx(st, tx, P.base_fee, 100)     # à partir du bloc 100 : refusé
    assert activation_heights(b"\x00" * 32) == {MANDATE_LOCK: 0}   # réseau non listé


# ------------------------------- 5b. preuve de double vote à la dernière hauteur

def test_5b_preuve_refusee_le_bloc_ou_le_depot_retire_est_libere():
    net, vkeys, _, genesis = make_net()
    chain = Blockchain(genesis)
    cheater = vkeys[1]
    vote_height = 5
    ev = Evidence(*(make_vote(cheater, CID, 0, vote_height, 0, PREVOTE, h(b"regam/test", x))
                    for x in (b"x", b"y")))
    boundary = vote_height + P.unbonding_blocks   # un retrait fait au bloc 5 est libéré ici
    chain._check_evidence(ev, boundary - 1)       # encore saisissable : acceptée
    with pytest.raises(BlockError, match="too old"):
        chain._check_evidence(ev, boundary)       # libéré avant la lecture : trop tard
    chain.state.activations = {MANDATE_LOCK: boundary + 1}
    chain._check_evidence(ev, boundary)           # avant l'activation : l'ancienne fenêtre


# ------------------------ 13, 17. le bloc écrit est celui qui a été exécuté

def _commit_for(block, vkeys):
    votes = tuple(make_vote(k, CID, 0, block.header.height, 0, PRECOMMIT, block.hash)
                  for k in vkeys)
    return Commit(block.header.height, 0, block.hash, votes)


def test_17_un_corps_different_sous_le_meme_en_tete_n_est_jamais_ecrit():
    net, vkeys, (alice, bob, _), genesis = make_net()
    store = MemoryStore()
    chain = Blockchain(genesis, store)
    builder = Blockchain(genesis)
    tx = transfer(alice, bob.address, UNIT, 0, FEE, CID)
    good = builder.build_block([tx], [], vkeys[0].address, genesis.timestamp_ms + P.block_time_ms)
    forged = Block(good.header, (), good.evidence, good.inbound, good.votes)
    assert forged.hash == good.hash and forged.encode() != good.encode()
    chain.execute_pending(good)                   # le bon corps a été validé
    commit = _commit_for(good, vkeys)
    with pytest.raises(BlockError):
        chain.commit_block(forged, commit)        # le faux corps est revérifié et refusé
    assert chain.height == 0 and store.height() == 0
    chain.commit_block(good, commit)
    assert store.get(1)[0] == good.encode()
    reopened = Blockchain(genesis, store)         # la relecture à froid donne le même état
    assert reopened.state.root() == chain.state.root()


class _FailingStore(MemoryStore):
    fail = True

    def append(self, height, block, commit):
        if self.fail:
            raise OSError("disque plein")
        super().append(height, block, commit)


def test_13_un_echec_d_ecriture_ne_fait_pas_avancer_le_noeud():
    net, vkeys, (alice, bob, _), genesis = make_net()
    store = _FailingStore()
    chain = Blockchain(genesis, store)
    root = chain.state.root()
    tx = transfer(alice, bob.address, UNIT, 0, FEE, CID)
    block = Blockchain(genesis).build_block([tx], [], vkeys[0].address,
                                            genesis.timestamp_ms + P.block_time_ms)
    commit = _commit_for(block, vkeys)
    with pytest.raises(OSError):
        chain.commit_block(block, commit)
    assert chain.height == 0 and chain.state.root() == root and store.height() == 0
    assert chain.state.get(alice.address).nonce == 0
    store.fail = False                            # le disque revient : le même bloc passe
    chain.commit_block(block, commit)
    assert chain.height == 1 and store.height() == 1


# --------------------------------------------------------------- 7. mempool

def test_7_le_mempool_ne_garde_pas_de_transactions_impossibles(monkeypatch):
    net, _, (alice, bob, carol), _ = make_net(funds=10 * UNIT)
    pool = net.nodes[0].mempool
    gap = mempool_mod.MAX_NONCE_GAP
    with pytest.raises(MempoolError, match="too far ahead"):
        pool.add(transfer(alice, bob.address, UNIT, gap + 1, FEE, CID))
    pool.add(transfer(alice, bob.address, UNIT, gap, FEE, CID))      # un petit écart est admis
    # le solde est compté sur l'ensemble des transactions en attente du compte
    net.submit(transfer(bob, alice.address, 6 * UNIT, 0, FEE, CID))   # à tous les nœuds
    with pytest.raises(MempoolError, match="insufficient balance"):
        pool.add(transfer(bob, alice.address, 6 * UNIT, 1, FEE, CID))
    net.submit(transfer(bob, alice.address, 3 * UNIT, 1, FEE, CID))
    # une transaction bloquée derrière un nonce manquant finit par partir
    monkeypatch.setattr(mempool_mod, "GAP_EXPIRY_BLOCKS", 1)
    pool.add(transfer(carol, bob.address, UNIT, 3, FEE, CID))
    for _ in range(4):
        net.step()
    assert alice.address not in pool.by_sender and carol.address not in pool.by_sender
    assert net.nodes[0].chain.state.get(bob.address).nonce == 2   # les deux bonnes sont passées


# --------------------------------------------- 9. découverte et adresses internes

def test_9_une_adresse_apprise_qui_mene_a_une_machine_interne_est_ignoree(monkeypatch):
    async def scenario():
        loop = asyncio.get_running_loop()
        answers = {"interne.example": "127.0.0.1", "prive.example": "10.0.0.5",
                   "public.example": "8.8.8.8"}

        async def fake_getaddrinfo(host, port, **kw):
            return [(2, 1, 6, "", (answers[host], port))]
        monkeypatch.setattr(loop, "getaddrinfo", fake_getaddrinfo)
        assert await _public_address("interne.example", 26600) is None
        assert await _public_address("prive.example", 26600) is None
        assert await _public_address("127.0.0.1", 26600) is None
        assert await _public_address("public.example", 26600) == "8.8.8.8"
        assert await _public_address("1.1.1.1", 26600) == "1.1.1.1"
    asyncio.run(scenario())


# ------------------------------------- 11. passerelle : client sans adresse

class _Writer:
    def get_extra_info(self, _):
        return ("127.0.0.1", 5555)


def test_11_une_requete_locale_sans_adresse_n_est_pas_exemptee_sur_une_passerelle():
    lines = ["POST /tx HTTP/1.1", "Host: x"]
    assert RpcServer._client(_Writer(), lines, public=True) == UNKNOWN_CLIENT
    assert RpcServer._client(_Writer(), lines, public=False) == "127.0.0.1"
    with_xff = lines + ["X-Forwarded-For: 198.51.100.4"]
    assert RpcServer._client(_Writer(), with_xff, public=True) == "198.51.100.4"


# ------------------------------------------ 16. historique sur plusieurs pages

@pytest.mark.parametrize("kind", ["memoire", "sqlite"])
def test_16_l_historique_rend_chaque_transaction_une_fois(kind, tmp_path):
    store = MemoryStore() if kind == "memoire" else SqliteStore(str(tmp_path / "h.db"))
    addr = b"\x11" * 32
    store.index(1, [(addr, i) for i in range(3)])
    store.index(2, [(addr, i) for i in range(70)])       # un bloc plus grand qu'une page
    store.index(3, [(addr, 0)])
    seen, before, before_idx = [], 4, None
    while True:
        rows = store.history(addr, 50, before, before_idx)
        seen += rows
        if len(rows) < 50:
            break
        before, before_idx = rows[-1]
    assert len(seen) == len(set(seen)) == 74
    assert seen == sorted(seen, reverse=True)


# ------------------------------- redémarrage : rejouer les blocs historiques

def test_rejeu_d_une_chaine_avec_depots_retraits_et_verrou(tmp_path):
    keys = [KeyPair.generate() for _ in range(2)]
    net, vkeys, genesis = LocalNetwork.create(
        [DEPOSIT] * 4, {k.address: 5_000 * UNIT for k in keys}, P, liquid=10 * UNIT)
    path = str(tmp_path / "chain.db")
    disk = Node(genesis, name="disk", store=SqliteStore(path))
    net.add_node(disk)
    user = keys[0]
    net.submit(stake(user, 2 * P.min_deposit, 0, FEE, CID))
    net.step()
    net.submit(unstake(user, P.min_deposit, 1, FEE, CID))
    for _ in range(P.unbonding_blocks + 2):
        net.step()
    run_to_epoch(net, 1)
    net.step()
    root, height = disk.chain.state.root(), disk.chain.height
    disk.chain.store.close()
    reopened = Blockchain(genesis, SqliteStore(path))
    assert reopened.height == height and reopened.state.root() == root
    assert reopened.state.check_supply()
    assert [r for r in reopened.store.history(user.address, 50, height + 1)]   # index reconstruit
    reopened.store.close()


# ------------------------------------ 8. quotas P2P comptés à la réception

def test_8_les_octets_d_un_pair_sont_comptes_avant_d_etre_dechiffres():
    from regam.guard import TokenBucket
    from regam.p2p import Peer, PeerFlood

    class _Rx:
        decrypted = 0

        def decrypt(self, _ad, record):
            _Rx.decrypted += 1
            if _Rx.decrypted == 1:             # en-tête : une trame de 16 Mo annoncée
                return (16 << 20).to_bytes(4, "big") + record[4:]
            return record

    class _Reader:
        async def readexactly(self, n):
            return (60_000).to_bytes(2, "big") if n == 2 else b"\x00" * n

    class _W:
        def get_extra_info(self, _):
            return ("198.51.100.1", 1)

    async def scenario():
        peer = Peer(_Reader(), _W(), False)
        peer._rx = _Rx()
        peer.bytes = TokenBucket(0, 200_000)       # quota : un peu plus de trois enregistrements
        with pytest.raises(PeerFlood):
            await peer.read()                       # trame de 16 Mo envoyée morceau par morceau
        assert _Rx.decrypted <= 3                   # le travail s'arrête au quota
    asyncio.run(scenario())
