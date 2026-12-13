"""Relecture de sécurité du 8 décembre 2026 : un test par constat corrigé.

Chaque test rejoue le défaut décrit dans la relecture. S'il échoue, le défaut est revenu.
"""
import asyncio
from dataclasses import replace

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
    net, vkeys, (alice, _, _), _ = make_net(funds=3 * DEPOSIT, liquid=3 * P.min_deposit)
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
    assert chain.state.get(member.address).stake == DEPOSIT + P.min_deposit // 2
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
    assert activation_heights(b"\x00" * 32)[MANDATE_LOCK] == 0    # réseau non listé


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
        prefix = []

        async def readexactly(self, n):
            if n == 1:                         # the 2-byte length, read one byte at a time
                if not self.prefix:
                    self.prefix.extend((60_000).to_bytes(2, "big"))
                return bytes([self.prefix.pop(0)])
            return b"\x00" * n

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


# =============================== seconde relecture (8 décembre, après-midi)

from types import SimpleNamespace

from regam.block import Proposal
from regam.driver import ConsensusDriver
from regam.p2p import _global
from regam.upgrades import ACTIVATIONS

MAINNET = "0568fed9d5d2378f056064cd9a5ba1a59536f775bf0b273016557c9d8ff16bcd"


def test_le_mainnet_active_la_regle_a_une_hauteur_future_debut_d_epoque():
    h = ACTIVATIONS[MAINNET][MANDATE_LOCK]
    assert h > 118_451 + 43_200              # au moins un jour après le rejeu réussi
    assert (h - 1) % 1800 == 0               # premier bloc d'une époque
    assert activation_heights(bytes.fromhex(MAINNET))[MANDATE_LOCK] == h


def _set_rules(nodes, height):
    for n in nodes:
        n.chain.state.activations = {MANDATE_LOCK: height}


def test_transition_a_la_hauteur_h_avec_versions_melangees_avant_h():
    """Deux nœuds « anciens » (règle jamais active) et deux « nouveaux » (règle à H)
    s'accordent jusqu'à H-1. Tous sont à jour avant H, et s'accordent à H et après.
    Un membre qui a retiré une partie de son dépôt sous l'ancienne règle ne garde,
    à la reconduction de H, que les voix que son dépôt couvre encore."""
    net, vkeys, _, _ = make_net()
    H = 3 * P.epoch_blocks + 1                # premier bloc de l'époque 3
    old, new = net.nodes[:2], net.nodes[2:]
    _set_rules(old, 10 ** 9)
    _set_rules(new, H)
    chain = net.nodes[0].chain
    leaver = vkeys[0]
    net.step()
    net.submit(unstake(leaver, P.min_deposit, _validator_nonce(chain, leaver), FEE, CID))
    net.step()                                # accepté partout : la règle n'est pas encore active
    assert chain.state.get(leaver.address).stake == DEPOSIT - P.min_deposit
    while chain.height < H - 1:
        net.step()
    assert len({n.chain.state.root() for n in net.nodes}) == 1      # accord à H-1
    _set_rules(old, H)                        # les deux derniers sont mis à jour avant H
    roots = []
    for _ in range(2):                        # H et H+1
        net.step()
        roots.append({n.chain.state.root() for n in net.nodes})
    assert all(len(r) == 1 for r in roots)
    for n in net.nodes:                       # reconduction à H : 9 voix couvertes, pas 10
        assert n.chain.validators[leaver.address] == DEPOSIT // P.min_deposit - 1
    other = vkeys[1]                          # après H, un nouveau retrait est refusé
    with pytest.raises(MempoolError, match="backs the votes"):
        net.nodes[0].mempool.add(unstake(other, UNIT, _validator_nonce(chain, other), FEE, CID))


def test_sortie_d_un_validateur_remplacement_et_restitution_du_depot():
    params = replace(P, committee_min=3)
    keys = [KeyPair.generate()]
    net, vkeys, _ = LocalNetwork.create([DEPOSIT] * 4, {keys[0].address: 10 * UNIT}, params,
                                        liquid=10 * UNIT)
    chain = net.nodes[0].chain
    leaving_node, leaver = net.nodes[3], vkeys[3]
    # 1. il ne se porte plus candidat ; les trois autres oui
    net.mine(offline=[leaving_node])
    while chain.height < params.epoch_blocks:
        net.step()
    tx = unstake(leaver, DEPOSIT, _validator_nonce(chain, leaver), FEE, CID)
    with pytest.raises(MempoolError, match="backs the votes"):
        net.nodes[0].mempool.add(tx)          # 2. tant qu'il siège, son dépôt reste
    net.step()                                # 3. époque suivante : comité de trois
    assert leaver.address not in chain.validators and len(chain.validators) == 3
    net.submit(tx)                            # 4. il peut retirer tout son dépôt
    net.step()
    assert chain.state.get(leaver.address).stake == 0
    before = chain.state.get(leaver.address).balance
    for _ in range(params.unbonding_blocks):
        net.step()                            # 5. le quorum tient avec 30 voix sur 30
    assert chain.state.get(leaver.address).balance == before + DEPOSIT
    assert chain.state.check_supply()


def test_deux_departs_a_la_fois_sans_remplacant_le_comite_reste_et_les_depots_aussi():
    params = replace(P, committee_min=3)
    net, vkeys, _ = LocalNetwork.create([DEPOSIT] * 4, {}, params, liquid=10 * UNIT)
    chain = net.nodes[0].chain
    net.mine(offline=net.nodes[2:])           # deux candidats seulement : moins que 3
    while chain.height <= params.epoch_blocks:
        net.step()
    assert len(chain.validators) == 4         # comité reconduit
    for kp in vkeys[2:]:                      # la règle choisie : ils restent, garantis
        with pytest.raises(MempoolError, match="backs the votes"):
            net.nodes[0].mempool.add(unstake(kp, UNIT, _validator_nonce(chain, kp), FEE, CID))


def _held(d, **rounds):
    """Proposals as the driver keeps them: each body registered once, by id."""
    for r, block in rounds.items():
        d.proposals[int(r[1:])] = SimpleNamespace(block=d._hold(block) or block)


def _driver_for(node):
    d = ConsensusDriver(node, lambda *a: None, None)
    d.loop = SimpleNamespace(time=lambda: 0.0)
    d.height = node.chain.height + 1
    return d


def test_17_pilote_plusieurs_corps_un_seul_essai_par_contenu_le_bon_d_abord():
    net, vkeys, (alice, bob, _), genesis = make_net()
    node = net.nodes[0]
    tx = transfer(alice, bob.address, UNIT, 0, FEE, CID)
    good = Blockchain(genesis).build_block([tx], [], vkeys[0].address,
                                           genesis.timestamp_ms + P.block_time_ms)
    forged = Block(good.header, (), good.evidence, good.inbound, good.votes)
    copy = Block.decode(good.encode())        # autre objet, mêmes octets
    node.chain.execute_pending(good)
    d = _driver_for(node)
    _held(d, r0=forged, r1=copy, r2=good)
    found = d._find_block(good.hash)
    assert len(found) == 2 and found[0].encode() == good.encode()   # dédupliqués, le bon d'abord
    commit = _commit_for(good, vkeys)
    assert d._commit(found, 0, commit.votes)
    assert node.chain.height == 1 and node.chain.store.get(1)[0] == good.encode()


def test_17_pilote_sans_bon_corps_n_avance_pas_puis_avance_quand_il_arrive():
    net, vkeys, (alice, bob, _), genesis = make_net()
    node = net.nodes[0]
    tx = transfer(alice, bob.address, UNIT, 0, FEE, CID)
    good = Blockchain(genesis).build_block([tx], [], vkeys[0].address,
                                           genesis.timestamp_ms + P.block_time_ms)
    forged = Block(good.header, (), good.evidence, good.inbound, good.votes)
    d = _driver_for(node)
    votes = _commit_for(good, vkeys).votes
    _held(d, r0=forged)
    assert not d._commit(d._find_block(good.hash), 0, votes)          # rien d'écrit
    assert node.chain.height == 0
    _held(d, r1=good)                                                  # arrive en retard
    assert d._commit(d._find_block(good.hash), 0, votes)
    assert node.chain.height == 1


class _IndexFailsOnce(SqliteStore):
    fail_at = 2

    def index(self, height, entries, *more):
        if height == self.fail_at:
            self.fail_at = None
            raise OSError("index en panne")
        super().index(height, entries, *more)


def test_13_index_en_panne_a_h_aucun_paiement_ne_manque_apres_redemarrage(tmp_path):
    keys = [KeyPair.generate() for _ in range(2)]
    net, vkeys, genesis = LocalNetwork.create(
        [DEPOSIT] * 4, {k.address: 50 * UNIT for k in keys}, P, liquid=10 * UNIT)
    path = str(tmp_path / "chain.db")
    disk = Node(genesis, name="disk", store=_IndexFailsOnce(path))
    net.add_node(disk)
    for nonce in range(4):                    # un paiement par bloc : blocs 1 à 4
        net.submit(transfer(keys[0], keys[1].address, UNIT, nonce, FEE, CID))
        net.step()
    assert disk.chain.height == 4             # le nœud n'est pas tombé
    disk.chain.store.close()
    reopened = Blockchain(genesis, SqliteStore(path))
    heights = sorted(hh for hh, _ in reopened.store.history(keys[1].address, 50, 10))
    assert heights == [1, 2, 3, 4]            # le trou de la hauteur 2 est comblé
    reopened.store.close()


def test_7_file_reçue_dans_le_desordre_remplacement_retraits_et_pool_plein():
    net, _, (alice, bob, carol), _ = make_net(funds=10 * UNIT)
    pool = net.nodes[0].mempool
    # dans le désordre : le nonce 1 arrive d'abord, puis le 0 ne tient plus
    pool.add(transfer(alice, bob.address, 6 * UNIT, 1, FEE, CID))
    with pytest.raises(MempoolError, match="insufficient balance"):
        pool.add(transfer(alice, bob.address, 6 * UNIT, 0, FEE, CID))
    # un remplacement compte à la place de l'ancien, pas en plus
    pool.add(transfer(alice, bob.address, 3 * UNIT, 1, 2 * FEE, CID))
    pool.add(transfer(alice, bob.address, 6 * UNIT, 0, FEE, CID))
    # plusieurs retraits ne dépassent pas le dépôt
    net.submit(stake(carol, 2 * UNIT, 0, FEE, CID))
    net.step()
    pool.add(unstake(carol, UNIT, 1, FEE, CID))
    pool.add(unstake(carol, UNIT, 2, FEE, CID))
    with pytest.raises(MempoolError, match="insufficient deposit"):
        pool.add(unstake(carol, UNIT, 3, FEE, CID))
    # pool plein : une transaction bloquée laisse sa place à une qui peut passer
    pool.add(transfer(bob, carol.address, UNIT, 5, FEE, CID))      # bloquée (trou)
    pool.max_size = len(pool)                                       # le pool est plein
    pool.add(transfer(bob, carol.address, UNIT, 0, FEE, CID))      # exécutable : elle entre
    assert 0 in pool.by_sender[bob.address] and 5 not in pool.by_sender[bob.address]


def test_9_seules_les_adresses_publiques_globales_sont_composees():
    for addr in ("8.8.8.8", "2001:4860:4860::8888", "::ffff:8.8.8.8", "179.198.199.140"):
        assert _global(addr)
    for addr in ("100.64.1.1", "10.0.0.1", "127.0.0.1", "::1", "fe80::1", "fc00::1",
                 "::ffff:127.0.0.1", "203.0.113.5", "224.0.0.1", "nom.invalide"):
        assert not _global(addr)

    async def scenario(monkeypatch_loop):
        loop = asyncio.get_running_loop()

        async def mixed(host, port, **kw):       # une réponse publique, une interne
            return [(2, 1, 6, "", ("8.8.8.8", port)), (10, 1, 6, "", ("::1", port, 0, 0))]
        loop.getaddrinfo = mixed
        assert await _public_address("melange.example", 26600) is None
    asyncio.run(scenario(None))


# ===================== troisième relecture (8 décembre, fin d'après-midi)

def test_17_pilote_travail_borne_aucun_reencodage_un_essai_par_corps(monkeypatch):
    net, vkeys, (alice, bob, _), genesis = make_net()
    node = net.nodes[0]
    tx = transfer(alice, bob.address, UNIT, 0, FEE, CID)
    good = Blockchain(genesis).build_block([tx], [], vkeys[0].address,
                                           genesis.timestamp_ms + P.block_time_ms)
    forged = Block(good.header, (), good.evidence, good.inbound, good.votes)
    d = _driver_for(node)
    _held(d, r0=forged, r1=good)                   # les octets sont lus une fois ici
    calls = []
    real = Block.encode
    monkeypatch.setattr(Block, "encode", lambda self: calls.append(1) or real(self))
    for _ in range(200):                           # 200 quorums vus pour ce bloc...
        d._find_block(good.hash)
    assert calls == []                             # ... aucun bloc réencodé
    votes = _commit_for(good, vkeys).votes
    tried = []
    real_commit = node.on_commit
    node.on_commit = lambda b, c: tried.append(b) or real_commit(b, c)
    d._commit([forged], 0, votes)                  # refusé une fois...
    assert d._find_block(good.hash) == [good]      # ... et plus jamais proposé
    assert d._commit(d._find_block(good.hash), 0, votes) and len(tried) == 2


def test_17_pilote_au_plus_deux_corps_sous_un_meme_identifiant():
    net, vkeys, (alice, bob, _), genesis = make_net()
    node = net.nodes[0]
    txs = [transfer(alice, bob.address, UNIT, n, FEE, CID) for n in range(3)]
    good = Blockchain(genesis).build_block(txs, [], vkeys[0].address,
                                           genesis.timestamp_ms + P.block_time_ms)
    bodies = [good] + [Block(good.header, good.txs[:k], good.evidence, good.inbound, good.votes)
                       for k in range(3)]             # trois faux corps, tous différents
    d = _driver_for(node)
    d._running, d.round = True, 0
    node.check_proposal = lambda p: True           # signature supposée valide : le pire cas
    d._do_prevote = d._check_votes = lambda *a: None
    prop = lambda r, b: Proposal(d.height, r, b, -1, (), b"", b"")
    kept = [d.on_proposal(prop(r, b)) for r, b in enumerate(bodies)]
    assert kept == [True, True, False, False]
    # une copie aux mêmes octets, reçue à un autre tour, partage l'objet déjà gardé
    assert d.on_proposal(prop(9, Block.decode(good.encode())))
    assert d.proposals[9].block is d.proposals[0].block
    assert sum(len(v) for v in d._bodies.values()) == 2


def test_17_reseau_tcp_proposeur_malhonnete_la_victime_se_resynchronise():
    """Quatre vrais nœuds sur TCP. Le proposeur malhonnête envoie à une victime un
    corps faux sous l'en-tête et la signature du bon bloc ; les autres reçoivent le bon.
    La victime refuse le faux, ne reste pas bloquée, et récupère le bon bloc."""
    from test_network import launch, make_genesis, same_chain, wait_until
    from regam.block import Proposal
    from regam.p2p import MSG_PROPOSAL

    async def scenario():
        genesis, vkeys, users = make_genesis()
        services = await launch(genesis, vkeys)
        try:
            byz, victim = services[0], services[1]
            await wait_until(lambda: min(s.node.chain.height for s in services) >= 3)
            forged_sent, failed = [], []
            honest_send = byz.driver.broadcast

            def send(mtype, payload, exclude=None):
                if mtype != MSG_PROPOSAL:
                    return honest_send(mtype, payload)
                prop = Proposal.decode(payload)
                b = prop.block
                forged = replace(prop, block=Block(b.header, (), b.evidence, b.inbound, ()))
                for node_id, conns in byz.p2p.peers.items():
                    if node_id == victim.p2p.node_id and forged.block.encode() != b.encode():
                        conns[0].send(mtype, forged.encode())
                        forged_sent.append(prop.height)
                    else:
                        conns[0].send(mtype, payload)
            byz.driver.broadcast = send
            real_commit = victim.driver._commit

            def watch(blocks, round_, votes):
                ok = real_commit(blocks, round_, votes)
                if not ok:
                    failed.append(victim.driver.height)
                return ok
            victim.driver._commit = watch
            start = victim.node.chain.height
            await wait_until(lambda: forged_sent and victim.node.chain.height >= start + 12,
                             timeout=60)
            top = min(s.node.chain.height for s in services)
            for h_ in sorted(set(forged_sent)):
                if h_ <= top:   # la victime a bien le vrai bloc, pas le faux
                    assert victim.node.chain.store.get(h_)[0] == byz.node.chain.store.get(h_)[0]
            assert same_chain(services)
            return forged_sent, failed
        finally:
            for s in services:
                await s.stop()
    forged_sent, failed = asyncio.run(scenario())
    assert forged_sent and failed                  # faux corps reçus, refusés, puis rattrapés


class _Crash(Exception):
    """Le processus s'arrête net."""


def test_13_validateur_arrete_entre_ecriture_et_fin_de_finalisation(tmp_path):
    """L'arrêt tombe après SqliteStore.append et avant la fin de commit_block. Au
    redémarrage, le validateur rejoue le disque, retrouve la bonne pointe, ne signe
    rien de contraire à son journal, et le réseau continue avec lui."""
    keys = [KeyPair.generate() for _ in range(4)]
    alice = KeyPair.generate()
    from regam import Genesis
    genesis = Genesis(P, 1_700_000_000_000, {alice.address: 1_000 * UNIT},
                      [(k.public, DEPOSIT) for k in keys])
    db, journal = str(tmp_path / "v0.db"), str(tmp_path / "v0-sign.json")
    boot = lambda: Node(genesis, keys[0], SqliteStore(db), "v0", journal)
    nodes = [boot()] + [Node(genesis, k, MemoryStore(), f"v{i}", str(tmp_path / f"s{i}.json"))
                        for i, k in enumerate(keys[1:], 1)]
    net = LocalNetwork(nodes)
    for nonce in range(3):
        net.submit(transfer(alice, keys[1].address, UNIT, nonce, FEE, CID))
        net.step()
    v0 = nodes[0]
    real_commit = v0.chain.state.commit

    def crash():
        raise _Crash()
    v0.chain.state.commit = crash               # l'arrêt tombe juste après l'écriture
    real_on_commit = v0.on_commit
    crashed = []

    def on_commit(block, commit):
        try:
            real_on_commit(block, commit)
        except _Crash:
            crashed.append((block, commit))
    v0.on_commit = on_commit
    net.submit(transfer(alice, keys[1].address, UNIT, 3, FEE, CID))
    net.step()
    assert crashed
    block, commit = crashed[0]
    h_ = block.header.height
    assert v0.chain.store.height() == h_         # le bloc est sur le disque, la mémoire non
    v0.chain.state.commit = real_commit
    v0.chain.store.close()
    restarted = boot()                           # redémarrage : relit le disque, puis le journal
    assert restarted.chain.height == h_ == nodes[1].chain.height
    assert restarted.chain.state.root() == nodes[1].chain.state.root()
    assert restarted.chain.tip_hash == block.hash
    # sa première signature est pour le bloc suivant : la hauteur h_, déjà finale, est
    # derrière lui (le journal ne garde que les hauteurs au-delà de la pointe rejouée)
    assert restarted.sign_nil(0, PREVOTE).height == h_ + 1
    assert all(hh > h_ for hh, _, _ in restarted.signed)
    nodes[0] = restarted
    net = LocalNetwork(nodes)
    for _ in range(3):
        net.step()
    assert len({n.chain.state.root() for n in nodes}) == 1
    assert restarted.chain.height == h_ + 3


def test_7_retraits_en_attente_comptes_contre_la_garantie_du_mandat():
    net, vkeys, _, _ = make_net(liquid=3 * P.min_deposit)
    chain = net.nodes[0].chain
    member = vkeys[0]
    net.submit(stake(member, 2 * P.min_deposit, _validator_nonce(chain, member), FEE, CID))
    net.step()
    assert chain.state.get(member.address).stake == DEPOSIT + 2 * P.min_deposit
    pool = net.nodes[0].mempool
    n = _validator_nonce(chain, member)
    pool.add(unstake(member, P.min_deposit, n, FEE, CID))          # le surplus : 1 sur 2
    pool.add(unstake(member, P.min_deposit, n + 1, FEE, CID))      # 2 sur 2
    with pytest.raises(MempoolError, match="backs the votes"):     # le 3e entamerait la garantie
        pool.add(unstake(member, P.min_deposit, n + 2, FEE, CID))


# ======================== cinquième relecture (8 décembre, soir)

def test_17_pilote_une_hauteur_de_500_tours_reste_bornee(monkeypatch):
    """500 tours à la même hauteur, avec des copies du bon corps et un faux corps :
    deux corps gardés, des propositions qui partagent ces deux objets, et une
    recherche qui ne parcourt pas les tours."""
    net, vkeys, (alice, bob, _), genesis = make_net()
    node = net.nodes[0]
    tx = transfer(alice, bob.address, UNIT, 0, FEE, CID)
    good = Blockchain(genesis).build_block([tx], [], vkeys[0].address,
                                           genesis.timestamp_ms + P.block_time_ms)
    forged = Block(good.header, (), good.evidence, good.inbound, good.votes)
    d = _driver_for(node)
    d._running, d.round = True, 0
    node.check_proposal = lambda p: True
    d._do_prevote = d._check_votes = lambda *a: None
    for r in range(500):
        d.round = r                                # la hauteur dure : les tours avancent
        body = forged if r % 7 == 3 else good
        d.on_proposal(Proposal(d.height, r, Block.decode(body.encode()), -1, (), b"", b""))
    assert len(d.proposals) == 500
    assert sum(len(v) for v in d._bodies.values()) == 2          # deux corps en mémoire
    assert len({id(p.block) for p in d.proposals.values()}) == 2 # partagés par les 500 tours
    calls = []
    real = Block.encode
    monkeypatch.setattr(Block, "encode", lambda self: calls.append(1) or real(self))
    d.proposals = {}                               # la recherche ne passe plus par les tours
    assert len(d._find_block(good.hash)) == 2
    assert calls == []


def test_17_un_certificat_invalide_ne_condamne_pas_le_corps():
    net, vkeys, (alice, bob, _), genesis = make_net()
    node = net.nodes[0]
    tx = transfer(alice, bob.address, UNIT, 0, FEE, CID)
    good = Blockchain(genesis).build_block([tx], [], vkeys[0].address,
                                           genesis.timestamp_ms + P.block_time_ms)
    d = _driver_for(node)
    _held(d, r0=good)
    too_few = _commit_for(good, vkeys[:1]).votes   # 10 voix sur 40 : pas de quorum
    assert not d._commit(d._find_block(good.hash), 0, too_few)
    assert d._failed == set() and d._find_block(good.hash) == [good]   # le corps reste candidat
    assert d._commit(d._find_block(good.hash), 0, _commit_for(good, vkeys).votes)
    assert node.chain.height == 1


# ======================== sixième relecture (8 décembre, soir)

from regam import driver as driver_mod
from regam.chain import PendingProofError


def _blocks_with_ids(genesis, vkeys, alice, bob, n):
    """n corps valides, chacun avec son identifiant (horodatages différents)."""
    builder = Blockchain(genesis)
    txs = [transfer(alice, bob.address, UNIT, 0, FEE, CID)]
    return [builder.build_block(txs, [], vkeys[0].address,
                                genesis.timestamp_ms + P.block_time_ms * (k + 1))
            for k in range(n)]


def test_17_pilote_memoire_bornee_avec_des_identifiants_differents(monkeypatch):
    net, vkeys, (alice, bob, _), genesis = make_net()
    node = net.nodes[0]
    blocks = _blocks_with_ids(genesis, vkeys, alice, bob, 300)
    size = len(blocks[0].encode())
    monkeypatch.setattr(driver_mod, "MAX_HELD_BYTES", 5 * size)   # place pour ~5 corps
    d = _driver_for(node)
    d._running = True
    node.check_proposal = lambda p: True
    d._do_prevote = d._check_votes = lambda *a: None
    executed = blocks[2]
    node.chain.execute_pending(executed)           # le corps exécuté au tour 2
    for r, b in enumerate(blocks):                 # 300 tours, 300 identifiants
        d.round = r
        assert d.on_proposal(Proposal(d.height, r, b, -1, (), b"", b""))
        assert d._held <= 5 * size + size          # jamais plus que le plafond (+ le corps gardé)
    assert d.proposals.get(299) is not None        # le tour courant est gardé
    assert d._find_block(executed.hash) == [executed]    # le corps exécuté aussi
    assert d._find_block(blocks[10].hash) == []          # un vieux tour est parti...
    assert 10 not in d.proposals                         # ... avec sa proposition


def test_17_le_bloc_valide_du_noeud_reste_candidat_meme_si_l_identifiant_est_plein():
    net, vkeys, (alice, bob, _), genesis = make_net()
    node = net.nodes[0]
    txs = [transfer(alice, bob.address, UNIT, n, FEE, CID) for n in range(3)]
    good = Blockchain(genesis).build_block(txs, [], vkeys[0].address,
                                           genesis.timestamp_ms + P.block_time_ms)
    f1, f2 = (Block(good.header, good.txs[:k], good.evidence, good.inbound, good.votes)
              for k in (0, 1))
    d = _driver_for(node)
    _held(d, r0=f1, r1=f2)                         # les deux places sont prises par des faux
    node.valid_block = good                        # le nœud a validé le vrai
    found = d._find_block(good.hash)
    assert found[0] is good and len(found) == 3
    assert d._hold(good, 2) is good
    assert len(d._bodies[good.hash]) == driver_mod.MAX_BODIES_PER_ID
    assert d._commit(d._find_block(good.hash), 0, _commit_for(good, vkeys).votes)
    assert node.chain.store.get(1)[0] == good.encode()


def test_17_une_preuve_encore_absente_ne_condamne_pas_le_corps(monkeypatch):
    net, vkeys, (alice, bob, _), genesis = make_net()
    node = net.nodes[0]
    good = _blocks_with_ids(genesis, vkeys, alice, bob, 1)[0]
    d = _driver_for(node)
    _held(d, r0=good)
    real = node.chain.execute_pending
    calls = []

    def missing_once(block):
        calls.append(1)
        if len(calls) == 1:                        # la preuve de l'autre shard manque encore
            raise PendingProofError("the source block of a receipt is not known to be final")
        return real(block)
    monkeypatch.setattr(node.chain, "execute_pending", missing_once)
    votes = _commit_for(good, vkeys).votes
    assert not d._commit(d._find_block(good.hash), 0, votes)
    assert d._failed == set()                      # pas condamné : réessayé ensuite
    assert d._commit(d._find_block(good.hash), 0, votes) and node.chain.height == 1


# ======================== septième relecture (8 décembre, soir)

def _check_budget(d, cap):
    held = {raw: b for bodies in d._bodies.values() for raw, b in bodies.items()}
    objs = {id(b) for b in held.values()}
    assert all(id(p.block) in objs for p in d.proposals.values())      # rien hors compteur
    assert d._held == sum(len(r) for r in held)                         # tout est compté
    needed = [r for r in d._needed() if r in held]
    assert len(needed) <= 2                                             # exécuté + valide
    assert d._held <= cap + sum(len(r) for r in needed)                 # budget respecté
    assert all(len(x) == 32 for x in d._failed)                         # empreintes fixes


def test_17_budget_respecte_des_l_admission_propositions_futures_et_tardives(monkeypatch):
    net, vkeys, (alice, bob, _), genesis = make_net()
    node = net.nodes[0]
    blocks = _blocks_with_ids(genesis, vkeys, alice, bob, 120)
    size = len(blocks[0].encode())
    cap = 5 * size
    monkeypatch.setattr(driver_mod, "MAX_HELD_BYTES", cap)
    d = _driver_for(node)
    d._running, d.round = True, 0
    node.check_proposal = lambda p: True
    d._do_prevote = d._check_votes = lambda *a: None
    prop = lambda r, b: Proposal(d.height, r, b, -1, (), b"", b"")
    # 1. propositions FUTURES (tour local 0) : le budget se remplit, puis refuse
    kept = [d.on_proposal(prop(r, blocks[r])) for r in range(1, 41)]
    assert kept[:5] == [True] * 5 and not any(kept[5:])
    _check_budget(d, cap)
    # 2. le tour avance ; propositions TARDIVES (tours passés) : place faite aux plus vieux
    d.round = 60
    for r in range(41, 60):
        d.on_proposal(prop(r, blocks[r]))
        _check_budget(d, cap)
    # 3. tour courant : admis en évinçant les tours plus anciens
    assert d.on_proposal(prop(60, blocks[60]))
    _check_budget(d, cap)
    # 4. le bloc valide du nœud est gardé hors budget, même plein
    node.valid_block = blocks[100]
    assert d._find_block(blocks[100].hash) == [blocks[100]]
    assert d.on_proposal(prop(61, blocks[100]))
    _check_budget(d, cap)
    # 5. un corps refusé ne laisse qu'une empreinte de 32 octets
    forged = Block(blocks[60].header, (), (), (), ())
    d._commit([forged], 0, _commit_for(blocks[60], vkeys).votes)   # votes du tour 0
    _check_budget(d, cap)
    assert len(d._failed) == 1


# ======================== huitième relecture (8 décembre, soir)

def test_17_exemptions_qui_tournent_propositions_locales_successives(monkeypatch):
    """Le nœud construit et propose un nouveau bloc à chaque tour : le bloc « en
    attente » change à chaque fois. L'ancien perd son exemption et redevient compté ;
    la mémoire reste sous le budget plus les deux corps indispensables du moment."""
    from regam.driver import S_PROPOSE
    net, vkeys, (alice, bob, _), genesis = make_net()
    node = net.nodes[0]
    size = len(_blocks_with_ids(genesis, vkeys, alice, bob, 1)[0].encode())
    cap = 2 * size
    monkeypatch.setattr(driver_mod, "MAX_HELD_BYTES", cap)
    d = _driver_for(node)
    d._running = True
    d._do_prevote = lambda *a: None
    tx = transfer(alice, bob.address, UNIT, 0, FEE, CID)

    def propose(round_, now_ms):                    # un bloc neuf, différent, à chaque tour
        b = node.chain.build_block([tx], [], vkeys[0].address,
                                   genesis.timestamp_ms + P.block_time_ms * (round_ + 1))
        return Proposal(d.height, round_, b, -1, (), b"", b"")
    node.propose = propose
    for r in range(30):
        d.round, d.step = r, S_PROPOSE
        d._propose(d.height, r)
        assert d.proposals[r].block.encode() == node.chain._pending_raw   # le sien, gardé
        _check_budget(d, cap)
        if r % 5 == 0:                              # le bloc valide change aussi de temps en temps
            node.valid_block = d.proposals[r].block


def test_17_le_tour_courant_passe_avant_les_tours_futurs(monkeypatch):
    net, vkeys, (alice, bob, _), genesis = make_net()
    node = net.nodes[0]
    blocks = _blocks_with_ids(genesis, vkeys, alice, bob, 8)
    size = len(blocks[0].encode())
    cap = 5 * size
    monkeypatch.setattr(driver_mod, "MAX_HELD_BYTES", cap)
    d = _driver_for(node)
    d._running, d.round = True, 0
    node.check_proposal = lambda p: True
    d._do_prevote = d._check_votes = lambda *a: None
    prop = lambda r, b: Proposal(d.height, r, b, -1, (), b"", b"")
    for r in range(1, 6):                           # le budget est rempli par des tours futurs
        assert d.on_proposal(prop(r, blocks[r]))
    assert not d.on_proposal(prop(6, blocks[6]))    # un autre tour futur : refusé
    assert d.on_proposal(prop(0, blocks[0]))        # le tour courant : admis...
    assert 0 in d.proposals and 5 not in d.proposals      # ... à la place du plus lointain
    _check_budget(d, cap)


@pytest.mark.parametrize("event", ["buffered_round", "vote_quorum", "deferred_commit"])
def test_17_budget_after_execution_without_new_proposal(monkeypatch, event):
    net, keys, (alice, bob, _), genesis = make_net()
    node = net.nodes[0]
    prior, buffered, ordinary = _blocks_with_ids(genesis, keys, alice, bob, 3)
    cap = len(ordinary.encode())
    monkeypatch.setattr(driver_mod, "MAX_HELD_BYTES", cap)
    d = _driver_for(node)
    d._running = True
    d.t = driver_mod.Timing()
    # Drive rounds synchronously. Votes still execute the actual node callbacks.
    d._later = lambda *args: None
    d._emit = lambda vote: None
    node.chain.execute_pending(prior)
    node.valid_block = buffered
    for r, body in enumerate((prior, ordinary, buffered)):
        held = d._hold(body, r)
        d.proposals[r] = Proposal(d.height, r, held, -1, (), b"", b"")
    _check_budget(d, cap)

    if event == "buffered_round":
        monkeypatch.setattr(node, "check_proposal", lambda p: True)
        d._start_round(2)
        assert node.chain._pending_raw == buffered.encode()
    elif event == "vote_quorum":
        d.round, d.step = 2, driver_mod.S_PREVOTE
        for key in keys:
            d.on_vote(make_vote(key, CID, 0, d.height, 2, PREVOTE, buffered.hash))
        assert node.locked_hash == buffered.hash
    else:
        def wait_for_proof(block, certificate):
            node.chain.drop_pending()
            raise PendingProofError("waiting for finality")
        monkeypatch.setattr(node, "on_commit", wait_for_proof)
        assert not d._commit([buffered], 0, _commit_for(buffered, keys).votes)
        assert not d._failed
    _check_budget(d, cap)
    assert buffered in d._find_block(buffered.hash)


def test_17_budget_prefers_current_proposal_after_reserve_rotation(monkeypatch):
    net, keys, (alice, bob, _), genesis = make_net()
    node = net.nodes[0]
    old, active = _blocks_with_ids(genesis, keys, alice, bob, 2)
    cap = len(active.encode())
    monkeypatch.setattr(driver_mod, "MAX_HELD_BYTES", cap)
    d = _driver_for(node)
    node.chain.execute_pending(old)
    d._hold(old)
    d.proposals[d.round] = Proposal(d.height, d.round, d._hold(active), -1, (), b"", b"")
    with d.block_execution():
        node.chain.drop_pending()
    _check_budget(d, cap)
    assert d.proposals[d.round].block is active
    assert d._find_block(old.hash) == []


def test_17_sync_keeps_committed_prefix_on_storage_failure(monkeypatch):
    from regam.codec import Writer
    from regam.service import NodeService

    net, _, _, genesis = make_net()
    service = NodeService(genesis)
    service._loop = SimpleNamespace(time=lambda: 1.0)
    driver = service.driver
    driver.loop = service._loop
    driver._running = True
    monkeypatch.setattr(driver, "_later", lambda *args: None)
    driver.new_height()
    blocks = [net.step(), net.step()]
    payload = Writer().u32(len(blocks))
    for block, commit in blocks:
        payload.var(block.encode()).var(commit.encode())

    chain = service.node.chain
    append = chain.store.append

    def store_first_only(height, raw, cert):
        if height == 2:
            raise OSError("disk full")
        append(height, raw, cert)

    monkeypatch.setattr(chain.store, "append", store_first_only)
    with pytest.raises(OSError, match="disk full"):
        service._on_blocks(None, payload.done())
    assert chain.height == 1 and chain.tip_hash == blocks[0][0].hash
    assert driver.height == 2 and driver.proposals == {}
    _check_budget(driver, driver_mod.MAX_HELD_BYTES)


# ======================== neuvième relecture (8 décembre, soir) — vérification croisée

def _driver_full(monkeypatch, n_bodies_cap):
    net, vkeys, (alice, bob, _), genesis = make_net()
    node = net.nodes[0]
    blocks = _blocks_with_ids(genesis, vkeys, alice, bob, 6)
    size = len(blocks[0].encode())
    monkeypatch.setattr(driver_mod, "MAX_HELD_BYTES", n_bodies_cap * size)
    d = _driver_for(node)
    d._running, d.round = True, 0
    return net, vkeys, node, blocks, d, n_bodies_cap * size


def test_17_le_verrouillage_change_les_corps_indispensables_budget_retabli(monkeypatch):
    """Chemin 1 : au verrou (on_polka), le nœud exécute un autre bloc et en fait son
    bloc valide. Les anciens corps indispensables redeviennent ordinaires : le
    budget est rétabli tout de suite."""
    from regam.driver import S_PREVOTE
    net, vkeys, node, blocks, d, cap = _driver_full(monkeypatch, 1)
    node.chain.execute_pending(blocks[0])            # exécuté : indispensable
    node.valid_block = blocks[1]                     # valide : indispensable
    for r, b in enumerate(blocks[:3]):
        d.proposals[r] = Proposal(d.height, r, d._hold(b, r) or b, -1, (), b"", b"")
    d.round = 2                                      # le tour 2 propose blocks[2]
    _check_budget(d, cap)
    d.step = S_PREVOTE
    d.prevotes[2] = {k.address: make_vote(k, CID, 0, d.height, 2, PREVOTE, blocks[2].hash)
                     for k in vkeys}
    d._check_votes(2)                                # 2/3 de prévotes : verrou sur blocks[2]
    assert node.valid_block is d.proposals[2].block or node.valid_block.hash == blocks[2].hash
    assert node.chain._pending_raw == blocks[2].encode()
    _check_budget(d, cap)                            # blocks[0] et [1] ne sont plus exemptés


def test_17_un_essai_de_finalisation_rate_change_le_bloc_execute_budget_retabli(monkeypatch):
    """Chemin 2 : un faux corps essayé dans _commit fait perdre au nœud son bloc
    exécuté. L'ancien redevient ordinaire : le budget est rétabli tout de suite."""
    net, vkeys, node, blocks, d, cap = _driver_full(monkeypatch, 1)
    node.chain.execute_pending(blocks[0])            # exécuté : indispensable, hors budget
    for r, b in enumerate(blocks[:2]):
        d.proposals[r] = Proposal(d.height, r, d._hold(b, r) or b, -1, (), b"", b"")
    d.round = 2
    _check_budget(d, cap)
    forged = Block(blocks[0].header, (), (), (), ())
    assert not d._commit([forged], 0, _commit_for(blocks[0], vkeys).votes)
    assert node.chain._pending_raw is None           # le bloc exécuté a été abandonné
    _check_budget(d, cap)
