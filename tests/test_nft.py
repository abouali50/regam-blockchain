"""Collections and unique pieces (NFT), third stage of the native tokens (nfts.py).
Decided 9 December 2026: a piece may be destroyed, by its owner only.
Author: Aziz Mernissi"""
import pytest

from regam import UNIT, KeyPair
from regam import nfts
from regam.executor import schedule_waves
from regam.mempool import MempoolError
from regam.nfts import (COLLECTION_CREATE_FEE, Collection, NftError, Piece, collection_id,
                        get_collection, get_piece, piece_id)
from regam.state import apply_tx
from regam.tokens import token_id
from regam.transaction import (COLLECTION_CLOSE, COLLECTION_CREATE, NFT_BURN, NFT_MINT, NFT_TRANSFER,
                               Transaction, TxError, collection_close, collection_create, nft_burn,
                               nft_mint, nft_transfer, token_create)
from regam.upgrades import NEVER, TOKENS

from test_regam import CID, FEE, P, funded_state, make_net

PROPOSER = b"\x50" * 32
DOC = bytes(range(32))


def _apply(st, tx, height=1):
    owed = apply_tx(st, tx, P.base_fee, height)
    st.mut(PROPOSER).balance += owed
    assert st.check_supply()
    return owed


def _collection(st, kp, nonce=0):
    _apply(st, collection_create(kp, "ART", "Collection de test", nonce, FEE, CID))
    return collection_id(kp.address, nonce)


def _refused(st, tx, match):
    root, nonce = st.root(), st.get(tx.sender).nonce
    with pytest.raises(TxError, match=match):
        apply_tx(st, tx, P.base_fee, 1)
    assert st.root() == root and st.get(tx.sender).nonce == nonce


def _owners(st, cid, upto):
    return [p.owner if (p := get_piece(st, cid, n)) else None for n in range(1, upto + 1)]


# ---------------------------------------------------------------- collections
def test_creer_une_collection_coute_100_regam_detruits():
    alice = KeyPair.generate()
    st = funded_state((alice, 500 * UNIT))
    burned, before = st.burned, st.get(alice.address).balance
    owed = _apply(st, collection_create(alice, "ART", "Collection de test", 0, FEE, CID), height=7)
    cid = collection_id(alice.address, 0)
    c = get_collection(st, cid)
    assert (c.creator, c.symbol, c.name, c.minted, c.live, c.open, c.created) == \
        (alice.address, "ART", "Collection de test", 0, 0, True, 7)
    assert COLLECTION_CREATE_FEE == UNIT // 10
    assert st.get(alice.address).balance == before - P.base_fee - COLLECTION_CREATE_FEE
    assert st.burned - burned == COLLECTION_CREATE_FEE + (P.base_fee - owed)


def test_sans_les_frais_de_creation_pas_de_collection():
    poor = KeyPair.generate()
    st = funded_state((poor, UNIT // 20))        # 0.05 REGAM: under the 0.1 of creation
    _refused(st, collection_create(poor, "ART", "x", 0, FEE, CID), "creation fee")


def test_une_collection_et_un_jeton_du_meme_createur_ne_se_confondent_pas():
    alice = KeyPair.generate()
    st = funded_state((alice, 500 * UNIT))
    cid = _collection(st, alice, nonce=0)
    _apply(st, token_create(alice, 10, 0, "ART", "Jeton", 1, FEE, CID))
    assert cid != token_id(alice.address, 0)             # same creator and nonce, other id
    assert nfts.collection_key(cid) != nfts.piece_key(cid, 1)
    assert len(st.records) == 3                          # collection, token, one balance


@pytest.mark.parametrize("symbol,name", [("", "x"), ("art", "x"), ("TOOLONGSYMBOL", "x"),
                                         ("ART", ""), ("ART", " x"), ("ART", "a\nb"), ("ART", "n" * 49)])
def test_une_collection_mal_decrite_est_refusee(symbol, name):
    with pytest.raises((NftError, UnicodeEncodeError, ValueError)):
        nfts.collection_payload(symbol, name)


def test_les_fiches_se_relisent_a_l_identique():
    c = Collection(b"\x07" * 32, "ART", "Collection", 42, minted=9, live=6, is_open=False)
    back = Collection.decode(c.encode())
    assert (back.creator, back.symbol, back.name, back.created, back.minted, back.live, back.open) == \
        (c.creator, "ART", "Collection", 42, 9, 6, False)
    p = Piece(b"\x08" * 32, DOC, "Acte n° 12")
    back = Piece.decode(p.encode())
    assert (back.owner, back.digest, back.label) == (p.owner, DOC, "Acte n° 12")
    with pytest.raises(NftError):
        Collection.decode(Collection(b"\x07" * 32, "ART", "x", 1, minted=2, live=3).encode())
    with pytest.raises(NftError):
        Piece.decode(p.encode() + b"\x00")


# --------------------------------------------------------------------- pieces
def test_le_createur_ajoute_des_pieces_numerotees_dans_l_ordre():
    alice, bob = KeyPair.generate(), KeyPair.generate()
    st = funded_state((alice, 500 * UNIT))
    cid = _collection(st, alice)
    _apply(st, nft_mint(alice, cid, alice.address, 1, FEE, CID, DOC, "Acte n° 12"))
    _apply(st, nft_mint(alice, cid, bob.address, 2, FEE, CID))
    assert _owners(st, cid, 3) == [alice.address, bob.address, None]
    first = get_piece(st, cid, 1)
    assert first.digest == DOC and first.label == "Acte n° 12"
    assert get_piece(st, cid, 2).digest == bytes(32) and get_piece(st, cid, 2).label == ""
    c = get_collection(st, cid)
    assert (c.minted, c.live) == (2, 2)
    assert bob.address not in st.accounts                # receiving a piece needs no REGAM


def test_personne_d_autre_que_le_createur_n_ajoute_de_piece():
    alice, bob = KeyPair.generate(), KeyPair.generate()
    st = funded_state((alice, 500 * UNIT), (bob, 5 * UNIT))
    cid = _collection(st, alice)
    _apply(st, nft_mint(alice, cid, bob.address, 1, FEE, CID))        # even an owner of a piece
    _refused(st, nft_mint(bob, cid, bob.address, 0, FEE, CID), "only the creator")
    _refused(st, collection_close(bob, cid, 0, FEE, CID), "only the creator")
    _refused(st, nft_mint(alice, b"\x09" * 32, bob.address, 2, FEE, CID), "unknown collection")


def test_seul_le_proprietaire_donne_sa_piece():
    alice, bob, carol = (KeyPair.generate() for _ in range(3))
    st = funded_state((alice, 500 * UNIT), (bob, 5 * UNIT), (carol, 5 * UNIT))
    cid = _collection(st, alice)
    _apply(st, nft_mint(alice, cid, bob.address, 1, FEE, CID, DOC, "Pièce"))
    # the creator no longer owns it: it cannot take it back, give it or destroy it
    _refused(st, nft_transfer(alice, cid, 1, alice.address, 2, FEE, CID), "only the owner")
    _refused(st, nft_burn(alice, cid, 1, 2, FEE, CID), "only the owner")
    _refused(st, nft_transfer(carol, cid, 1, carol.address, 0, FEE, CID), "only the owner")
    _apply(st, nft_transfer(bob, cid, 1, carol.address, 0, FEE, CID))
    piece = get_piece(st, cid, 1)
    assert piece.owner == carol.address and piece.digest == DOC and piece.label == "Pièce"
    _refused(st, nft_transfer(bob, cid, 1, bob.address, 1, FEE, CID), "only the owner")
    _refused(st, nft_transfer(carol, cid, 2, bob.address, 0, FEE, CID), "unknown piece")
    assert get_collection(st, cid).live == 1


def test_seul_le_proprietaire_detruit_sa_piece_et_son_numero_ne_revient_pas():
    alice, bob = KeyPair.generate(), KeyPair.generate()
    st = funded_state((alice, 500 * UNIT), (bob, 5 * UNIT))
    cid = _collection(st, alice)
    _apply(st, nft_mint(alice, cid, bob.address, 1, FEE, CID))
    _apply(st, nft_mint(alice, cid, alice.address, 2, FEE, CID))
    _refused(st, nft_burn(alice, cid, 1, 3, FEE, CID), "only the owner")     # decided 9 December
    _apply(st, nft_burn(bob, cid, 1, 0, FEE, CID))
    assert get_piece(st, cid, 1) is None and nfts.piece_key(cid, 1) not in st.records
    c = get_collection(st, cid)
    assert (c.minted, c.live) == (2, 1)
    _refused(st, nft_burn(bob, cid, 1, 1, FEE, CID), "unknown piece")        # destroyed once
    _refused(st, nft_transfer(bob, cid, 1, alice.address, 1, FEE, CID), "unknown piece")
    _apply(st, nft_mint(alice, cid, bob.address, 3, FEE, CID))
    assert _owners(st, cid, 3) == [None, alice.address, bob.address]         # n° 3, never n° 1 again


def test_fermer_une_collection_est_definitif():
    alice, bob = KeyPair.generate(), KeyPair.generate()
    st = funded_state((alice, 500 * UNIT), (bob, 5 * UNIT))
    cid = _collection(st, alice)
    _apply(st, nft_mint(alice, cid, bob.address, 1, FEE, CID))
    _apply(st, collection_close(alice, cid, 2, FEE, CID))
    assert get_collection(st, cid).open is False
    _refused(st, nft_mint(alice, cid, alice.address, 3, FEE, CID), "this collection is closed")
    _refused(st, collection_close(alice, cid, 3, FEE, CID), "this collection is closed")
    _apply(st, nft_transfer(bob, cid, 1, alice.address, 0, FEE, CID))        # pieces still move
    _apply(st, nft_burn(alice, cid, 1, 3, FEE, CID))                         # and can be destroyed
    c = get_collection(st, cid)
    assert (c.minted, c.live, c.open) == (1, 0, False)


def test_le_nombre_de_pieces_existantes_suit_chaque_operation():
    alice, bob = KeyPair.generate(), KeyPair.generate()
    st = funded_state((alice, 500 * UNIT), (bob, 50 * UNIT))
    cid = _collection(st, alice)
    steps = [nft_mint(alice, cid, alice.address, 1, FEE, CID), nft_mint(alice, cid, bob.address, 2, FEE, CID),
             nft_mint(alice, cid, bob.address, 3, FEE, CID), nft_burn(bob, cid, 2, 0, FEE, CID),
             nft_transfer(bob, cid, 3, alice.address, 1, FEE, CID), nft_burn(alice, cid, 3, 4, FEE, CID),
             nft_mint(alice, cid, bob.address, 5, FEE, CID)]
    for tx in steps:
        _apply(st, tx)
        c = get_collection(st, cid)
        assert c.live == sum(o is not None for o in _owners(st, cid, c.minted))
    assert (get_collection(st, cid).minted, get_collection(st, cid).live) == (4, 2)


# --------------------------------------------------------- shapes, activation
def test_les_formes_refusees_sans_regarder_l_etat():
    alice, bob = KeyPair.generate(), KeyPair.generate()
    cid, zero = b"\x01" * 32, b"\x00" * 32
    coll = nfts.collection_payload("ART", "x")
    piece = nfts.piece_payload(cid, DOC, "x")

    def tx(kind, to, amount, payload, ptype=0):
        return Transaction(CID, kind, alice.public, 0, to, amount, FEE, ptype, payload).sign(alice)

    bad = [tx(COLLECTION_CREATE, bob.address, 0, coll), tx(COLLECTION_CREATE, zero, 1, coll),
           tx(COLLECTION_CREATE, zero, 0, coll, 1), tx(COLLECTION_CREATE, zero, 0, coll + b"x"),
           tx(NFT_MINT, zero, 0, piece), tx(NFT_MINT, bob.address, 1, piece),
           tx(NFT_MINT, bob.address, 0, piece[:-1]), tx(NFT_MINT, bob.address, 0, cid + DOC),
           tx(NFT_MINT, bob.address, 0, cid + DOC + bytes([97]) + b"x" * 97),
           tx(NFT_TRANSFER, zero, 0, piece_id(cid, 1)), tx(NFT_TRANSFER, bob.address, 0, cid),
           tx(NFT_TRANSFER, bob.address, 0, piece_id(cid, 0)), tx(NFT_TRANSFER, bob.address, 2, piece_id(cid, 1)),
           tx(NFT_BURN, bob.address, 0, piece_id(cid, 1)), tx(NFT_BURN, zero, 0, piece_id(cid, 0)),
           tx(NFT_BURN, zero, 0, cid), tx(COLLECTION_CLOSE, zero, 0, piece_id(cid, 1)),
           tx(COLLECTION_CLOSE, bob.address, 0, cid), tx(COLLECTION_CLOSE, zero, 1, cid)]
    for t in bad:
        with pytest.raises(TxError):
            t.check_static(P, tokens=True)
    good = [collection_create(alice, "ART", "x", 0, FEE, CID), nft_mint(alice, cid, bob.address, 0, FEE, CID),
            nft_transfer(alice, cid, 1, bob.address, 0, FEE, CID), nft_burn(alice, cid, 1, 0, FEE, CID),
            collection_close(alice, cid, 0, FEE, CID)]
    for t in good:
        t.check_static(P, tokens=True)
        assert Transaction.decode(t.encode()).hash == t.hash
        with pytest.raises(TxError, match="unknown transaction kind"):
            t.check_static(P)                               # where the rule has not started


def test_avant_l_activation_ces_transactions_sont_inconnues():
    alice = KeyPair.generate()
    st = funded_state((alice, 500 * UNIT))
    st.activations = {TOKENS: 100}
    create = collection_create(alice, "ART", "x", 0, FEE, CID)
    root = st.root()
    for tx in (create, nft_mint(alice, b"\x01" * 32, alice.address, 0, FEE, CID),
               nft_burn(alice, b"\x01" * 32, 1, 0, FEE, CID)):
        with pytest.raises(TxError, match="unknown transaction kind"):
            apply_tx(st, tx, P.base_fee, 99)
    assert st.root() == root and not st.records
    apply_tx(st, create, P.base_fee, 100)
    assert get_collection(st, collection_id(alice.address, 0)) is not None


def test_un_reseau_ou_la_regle_n_a_pas_commence_refuse_une_collection():
    net, _, (alice, _, _), _ = make_net(funds=500 * UNIT)
    for n in net.nodes:
        n.chain.state.activations = {TOKENS: NEVER}
    with pytest.raises(MempoolError, match="unknown transaction kind"):
        net.nodes[0].mempool.add(collection_create(alice, "ART", "x", 0, FEE, CID))


# ------------------------------------------------------------ network, mempool
def test_sur_un_reseau_les_noeuds_s_accordent_sur_les_pieces():
    net, _, (alice, bob, carol), _ = make_net(funds=500 * UNIT)
    net.submit(collection_create(alice, "ART", "Collection", 0, FEE, CID))
    net.step()
    cid = collection_id(alice.address, 0)
    # one block: three pieces added in a row, numbered in the order of the nonces
    net.submit(nft_mint(alice, cid, alice.address, 1, FEE, CID, DOC, "un"))
    net.submit(nft_mint(alice, cid, bob.address, 2, FEE, CID, label="deux"))
    net.submit(nft_mint(alice, cid, carol.address, 3, FEE, CID, label="trois"))
    net.step()
    net.submit(nft_transfer(bob, cid, 2, carol.address, 0, FEE, CID))
    net.submit(nft_burn(carol, cid, 3, 0, FEE, CID))
    net.submit(collection_close(alice, cid, 4, FEE, CID))
    net.step()
    assert len({n.chain.state.root() for n in net.nodes}) == 1
    for n in net.nodes:
        st = n.chain.state
        assert _owners(st, cid, 3) == [alice.address, carol.address, None]
        assert [get_piece(st, cid, k).label for k in (1, 2)] == ["un", "deux"]
        c = get_collection(st, cid)
        assert (c.minted, c.live, c.open) == (3, 2, False) and st.check_supply()


def test_le_mempool_refuse_ce_que_le_bloc_refuserait():
    net, _, (alice, bob, carol), _ = make_net(funds=500 * UNIT)
    net.submit(collection_create(alice, "ART", "Collection", 0, FEE, CID))
    net.step()
    cid = collection_id(alice.address, 0)
    net.submit(nft_mint(alice, cid, bob.address, 1, FEE, CID))
    net.step()
    pool = net.next_proposer().mempool   # its queue goes in the next block
    for tx, why in [(nft_mint(bob, cid, bob.address, 0, FEE, CID), "only the creator"),
                    (collection_close(bob, cid, 0, FEE, CID), "only the creator"),
                    (nft_mint(alice, b"\x09" * 32, bob.address, 2, FEE, CID), "unknown collection"),
                    (nft_transfer(alice, cid, 1, alice.address, 2, FEE, CID), "only the owner"),
                    (nft_burn(carol, cid, 1, 0, FEE, CID), "only the owner"),
                    (nft_transfer(bob, cid, 2, carol.address, 0, FEE, CID), "unknown piece")]:
        with pytest.raises(MempoolError, match=why):
            pool.add(tx)
    # a piece is given once: what waits already decides what may follow
    pool.add(nft_transfer(bob, cid, 1, carol.address, 0, FEE, CID))
    for again in (nft_transfer(bob, cid, 1, alice.address, 1, FEE, CID), nft_burn(bob, cid, 1, 1, FEE, CID)):
        with pytest.raises(MempoolError, match="already being given or destroyed"):
            pool.add(again)
    pool.add(collection_close(alice, cid, 2, FEE, CID))
    for late in (nft_mint(alice, cid, alice.address, 3, FEE, CID), collection_close(alice, cid, 3, FEE, CID)):
        with pytest.raises(MempoolError, match="this collection is closed"):
            pool.add(late)
    poor = KeyPair.generate()
    with pytest.raises(MempoolError, match="insufficient balance"):
        pool.add(collection_create(poor, "ART", "x", 0, FEE, CID))
    net.step()                                              # that node proposes this block
    st = net.nodes[-1].chain.state
    assert get_piece(st, cid, 1).owner == carol.address and not get_collection(st, cid).open
    assert not pool.by_sender                                # nothing is left stuck


def test_les_vagues_gardent_l_ordre_dans_une_meme_collection():
    a, b, c = (KeyPair.generate() for _ in range(3))
    c1, c2 = b"\x01" * 32, b"\x02" * 32
    waves = schedule_waves([nft_mint(a, c1, b.address, 0, FEE, CID),
                            nft_transfer(b, c1, 1, c.address, 0, FEE, CID),   # maybe the piece just added
                            nft_transfer(c, c2, 1, a.address, 0, FEE, CID)])  # another collection
    assert [len(w) for w in waves] == [2, 1]
