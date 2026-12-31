"""La base compacte : le certificat d'un bloc n'est gardé qu'une fois (docs/STOCKAGE.md)."""
import dataclasses
import os

import pytest

from regam import UNIT, Blockchain, Node, transfer
from regam.block import Block, Commit
from regam.compacte import copy_base
from regam.network import LocalNetwork
from regam.storage import MemoryStore, SqliteStore, carried_certificate

from test_reprise import FEE, Rig, P

CID = P.chain_id


def certs(store):
    return [bool(r[0]) for r in store.db.execute("SELECT commit_cert != x'' FROM blocks ORDER BY height")]


@pytest.fixture
def rig(tmp_path):
    r = Rig(tmp_path)
    for nonce in range(12):
        r.send(transfer(r.alice, r.bob.address, UNIT, nonce, FEE, CID))
        r.step()
    return r


def db(rig, i):
    return str(rig.tmp / f"node{i}" / "chain.db")


def swap(rig, i, compact=True):
    """Ce que fait l'opérateur : nœud arrêté, copie complétée, base remplacée."""
    rig.nodes[i].chain.store.close()
    new = db(rig, i) + ".nouvelle"
    copy_base(db(rig, i), new, compact)
    for end in ("", "-wal", "-shm"):
        if os.path.exists(db(rig, i) + end):
            os.remove(db(rig, i) + end)
    os.replace(new, db(rig, i))
    rig.nodes[i] = rig.boot(i)
    rig.net = LocalNetwork(list(rig.nodes))
    return rig.nodes[i]


def test_une_base_ordinaire_ne_change_pas(rig):
    """Tant que la base n'est pas convertie, l'ancienne version peut toujours la relire."""
    store = rig.nodes[0].chain.store
    assert not store.compact and certs(store) == [True] * 12


def test_le_noeud_sur_base_compacte_continue_et_la_base_reste_compacte(rig):
    node = swap(rig, 0)
    assert node.chain.resumed_at == 0 or node.chain.height == 12
    assert certs(node.chain.store) == [False] * 11 + [True]
    rig.step(5)
    assert certs(node.chain.store) == [False] * 16 + [True]
    assert len({n.chain.tip_hash for n in rig.nodes}) == 1
    assert len({n.chain.state.root() for n in rig.nodes}) == 1
    node = rig.restart(0)                                   # redémarrage sur la base compacte
    assert node.chain.height == 17
    rig.step(2)
    assert len({n.chain.tip_hash for n in rig.nodes}) == 1


def test_relecture_complete_depuis_la_genese(rig, monkeypatch):
    swap(rig, 0)
    monkeypatch.setenv("REGAM_REPLAY_ALL", "1")
    node = rig.restart(0)
    assert node.chain.height == 12 and node.chain.state.root() == rig.nodes[1].chain.state.root()


def test_un_nouveau_noeud_se_synchronise_depuis_une_base_compacte(rig):
    """Il revérifie tout, signatures et quorum, avec les règles d'aujourd'hui."""
    node = swap(rig, 0)
    late = Node(rig.genesis, store=MemoryStore())
    assert late.sync_from(node) == 12
    assert late.chain.tip_hash == node.chain.tip_hash


def test_tout_le_monde_en_base_compacte(rig):
    for i in range(len(rig.nodes)):
        swap(rig, i)
    rig.step(6)
    late = Node(rig.genesis, store=MemoryStore())
    assert late.sync_from(rig.nodes[2]) == 18


def test_copie_completee_pendant_que_le_noeud_avance(rig):
    node, new = rig.nodes[0], str(rig.tmp / "copie.db")
    assert copy_base(db(rig, 0), new)["copied"] == 12       # le nœud tourne
    rig.step(4)
    assert copy_base(db(rig, 0), new)["copied"] == 4
    assert copy_base(db(rig, 0), new)["copied"] == 0
    copy, own = SqliteStore(new), node.chain.store
    assert certs(copy) == [False] * 15 + [True]
    for height in range(1, 17):
        assert copy.get(height)[0] == own.get(height)[0]
    assert copy.indexed() == own.indexed() == 16 and copy.pools_indexed() == own.pools_indexed()
    for who in (rig.alice, rig.bob):
        assert copy.history(who.address, 50, 99) == own.history(who.address, 50, 99)
    copy.close()


def test_retour_a_une_base_complete(rig):
    swap(rig, 0)
    rig.step(3)
    node = swap(rig, 0, compact=False)
    assert certs(node.chain.store) == [True] * 15 and not node.chain.store.compact
    # comme le ferait une version d'avant : le certificat lu tel quel dans la table
    old = Blockchain(rig.genesis)
    for raw, cert in node.chain.store.db.execute("SELECT block, commit_cert FROM blocks ORDER BY height"):
        old.commit_block(Block.decode(raw), Commit.decode(cert))
    assert old.tip_hash == node.chain.tip_hash


def test_un_certificat_n_est_efface_que_si_le_bloc_suivant_le_rend(rig, tmp_path):
    source = rig.nodes[0].chain.store
    (b1, c1), (b2, c2) = source.get(1), source.get(2)
    two = Block.decode(b2)
    v = two.votes[0]
    for votes in ((), (v, v), (dataclasses.replace(v, round=v.round + 1),) + two.votes[1:],
                  (dataclasses.replace(v, block_hash=bytes(32)),) + two.votes[1:],
                  (dataclasses.replace(v, kind=1),) + two.votes[1:]):
        assert carried_certificate(b1, dataclasses.replace(two, votes=votes).encode()) is None
    assert carried_certificate(b1, source.get(3)[0]) is None and carried_certificate(b1, b"x") is None
    store = SqliteStore(str(tmp_path / "x.db"), compact=True)
    store.append(1, b1, c1)
    store.append(2, dataclasses.replace(two, votes=()).encode(), c2)
    assert store.get(1) == (b1, c1)                         # gardé
    store.close()


def test_un_vote_falsifie_dans_la_base_est_refuse_par_qui_le_recoit(rig):
    """La base n'est pas crue sur parole : le certificat reconstitué est revérifié."""
    node = swap(rig, 0)
    store = node.chain.store
    raw = bytearray(store.get(6)[0])
    raw[-1] ^= 1                                            # dernier octet : une signature de vote
    with store.db:
        store.db.execute("UPDATE blocks SET block = ? WHERE height = 6", (bytes(raw),))
    late = Node(rig.genesis, store=MemoryStore())
    with pytest.raises(Exception):
        late.sync_from(node)
    assert late.chain.height < 6


def test_bloc_manquant_dit_clairement(rig):
    store = swap(rig, 0).chain.store
    with store.db:
        store.db.execute("DELETE FROM blocks WHERE height > 8")
    with pytest.raises(ValueError, match="block 8"):
        store.get(8)


def test_arret_pendant_l_ecriture(rig, monkeypatch):
    """Le nouveau bloc et l'effacement de l'ancien certificat vont ensemble, ou pas du tout."""
    store = swap(rig, 0).chain.store
    block, cert = rig.nodes[1].chain.store.get(12)
    import regam.storage as storage

    def crash(*a):
        raise OSError("coupure")
    monkeypatch.setattr(storage, "carried_certificate", crash)
    with pytest.raises(OSError):
        store.append(13, block, cert)
    monkeypatch.undo()
    assert store.height() == 12 and certs(store)[-1]


def test_refus(rig, tmp_path):
    base, new = db(rig, 0), str(tmp_path / "n.db")
    with pytest.raises(ValueError):
        copy_base(str(tmp_path / "absente.db"), new)
    with pytest.raises(ValueError):
        copy_base(base, base)
    copy_base(base, new)
    with pytest.raises(ValueError):
        copy_base(base, new, compact=False)                 # pas la même forme
    other = Rig(tmp_path / "autre")
    other.step(20)
    with pytest.raises(ValueError):
        copy_base(db(other, 0), new)                        # une autre chaîne


def test_gain(rig, tmp_path):
    rig.step(60)
    out = copy_base(db(rig, 0), str(tmp_path / "n.db"))
    assert out["certificates"] == 1 and out["after"] < 0.7 * out["before"]
