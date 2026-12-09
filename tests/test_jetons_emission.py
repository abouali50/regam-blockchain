"""Native tokens, second stage: issuing more of an open token, destroying units,
closing the issue for good (tokens.py).
Author: Aziz Mernissi"""
import pytest

from regam import UNIT, KeyPair
from regam import tokens
from regam.executor import schedule_waves
from regam.mempool import MempoolError
from regam.state import apply_tx
from regam.tokens import MAX_SUPPLY, Token, TokenError, balance_of, get_token, token_id
from regam.transaction import (TOKEN_BURN, TOKEN_CLOSE, TOKEN_MINT, Transaction, TxError, token_burn,
                               token_close, token_create, token_mint, token_transfer)
from regam.upgrades import TOKENS

from test_regam import CID, FEE, P, funded_state, make_net

PROPOSER = b"\x50" * 32


def _apply(st, tx, height=1):
    owed = apply_tx(st, tx, P.base_fee, height)
    st.mut(PROPOSER).balance += owed
    assert st.check_supply()
    return owed


def _create(st, kp, supply=1_000, nonce=0, is_open=True):
    _apply(st, token_create(kp, supply, 0, "TEST", "Jeton de test", nonce, FEE, CID, is_open))
    return token_id(kp.address, nonce)


def _refused(st, tx, match):
    """A refused transaction leaves the state exactly as it was."""
    root, nonce = st.root(), st.get(tx.sender).nonce
    with pytest.raises(TxError, match=match):
        apply_tx(st, tx, P.base_fee, 1)
    assert st.root() == root and st.get(tx.sender).nonce == nonce


# ------------------------------------------------------------------- creation
def test_un_jeton_nait_ferme_sauf_si_son_createur_le_demande():
    alice = KeyPair.generate()
    st = funded_state((alice, 500 * UNIT))
    closed = _create(st, alice, nonce=0, is_open=False)
    opened = _create(st, alice, nonce=1, is_open=True)
    assert get_token(st, closed).open is False and get_token(st, opened).open is True
    assert tokens.parse_create(tokens.create_payload(2, "TEST", "x"))[1] is False
    with pytest.raises(TokenError, match="closed .0. or open .1."):
        tokens.parse_create(bytes([2, 2, 1]) + b"T" + bytes([1]) + b"x")


def test_la_fiche_d_un_jeton_se_relit_a_l_identique():
    t = Token(b"\x07" * 32, 12345, 6, "TEST", "Jeton de test", 42, True)
    back = Token.decode(t.encode())
    assert (back.creator, back.supply, back.decimals, back.open, back.symbol, back.name,
            back.created) == (t.creator, 12345, 6, True, "TEST", "Jeton de test", 42)
    raw = bytearray(t.encode())
    raw[1 + 32 + 16 + 1] = 2                       # the byte that says open or closed
    with pytest.raises(TokenError):
        Token.decode(bytes(raw))


# ---------------------------------------------------------------------- issue
def test_le_createur_emet_de_nouvelles_unites_d_un_jeton_ouvert():
    alice, bob = KeyPair.generate(), KeyPair.generate()
    st = funded_state((alice, 500 * UNIT))
    tid = _create(st, alice)
    before = st.get(alice.address).balance
    _apply(st, token_mint(alice, tid, bob.address, 250, 1, FEE, CID))
    _apply(st, token_mint(alice, tid, alice.address, 50, 2, FEE, CID))
    assert get_token(st, tid).supply == 1_300
    assert balance_of(st, tid, bob.address) == 250 and balance_of(st, tid, alice.address) == 1_050
    assert st.get(alice.address).balance == before - 2 * P.base_fee   # the block fee, nothing more
    assert bob.address not in st.accounts            # receiving a token needs no REGAM


def test_personne_d_autre_que_le_createur_ne_peut_emettre():
    alice, bob = KeyPair.generate(), KeyPair.generate()
    st = funded_state((alice, 500 * UNIT), (bob, 500 * UNIT))
    tid = _create(st, alice)
    _apply(st, token_transfer(alice, tid, bob.address, 900, 1, FEE, CID))   # even a large holder
    _refused(st, token_mint(bob, tid, bob.address, 1, 0, FEE, CID), "only the creator")
    _refused(st, token_close(bob, tid, 0, FEE, CID), "only the creator")
    assert get_token(st, tid).supply == 1_000 and get_token(st, tid).open


def test_un_jeton_ferme_ne_peut_jamais_etre_emis():
    alice = KeyPair.generate()
    st = funded_state((alice, 500 * UNIT))
    tid = _create(st, alice, is_open=False)
    _refused(st, token_mint(alice, tid, alice.address, 1, 1, FEE, CID), "issue of this token is closed")
    _refused(st, token_close(alice, tid, 1, FEE, CID), "issue of this token is closed")


def test_fermer_l_emission_est_definitif():
    alice = KeyPair.generate()
    st = funded_state((alice, 500 * UNIT))
    tid = _create(st, alice)
    _apply(st, token_mint(alice, tid, alice.address, 10, 1, FEE, CID))
    _apply(st, token_close(alice, tid, 2, FEE, CID))
    t = get_token(st, tid)
    assert t.open is False and t.supply == 1_010 and t.creator == alice.address
    _refused(st, token_mint(alice, tid, alice.address, 1, 3, FEE, CID), "issue of this token is closed")
    _refused(st, token_close(alice, tid, 3, FEE, CID), "issue of this token is closed")
    _apply(st, token_transfer(alice, tid, b"\x09" * 32, 5, 3, FEE, CID))   # it still moves
    _apply(st, token_burn(alice, tid, 5, 4, FEE, CID))                      # and can be destroyed
    assert get_token(st, tid).supply == 1_005


def test_la_quantite_d_un_jeton_ne_depasse_jamais_le_plafond():
    alice = KeyPair.generate()
    st = funded_state((alice, 500 * UNIT))
    tid = _create(st, alice)
    t = get_token(st, tid)
    t.supply = MAX_SUPPLY - 5                      # as after a very long series of issues
    tokens.put_token(st, tid, t)
    _refused(st, token_mint(alice, tid, alice.address, 6, 1, FEE, CID), "largest supply")
    _apply(st, token_mint(alice, tid, alice.address, 5, 1, FEE, CID))
    assert get_token(st, tid).supply == MAX_SUPPLY
    Token.decode(get_token(st, tid).encode())      # the record still holds it
    _refused(st, token_mint(alice, tid, alice.address, 1, 2, FEE, CID), "largest supply")


# ---------------------------------------------------------------- destruction
def test_un_detenteur_detruit_ce_qu_il_detient_et_la_quantite_baisse():
    alice, bob = KeyPair.generate(), KeyPair.generate()
    st = funded_state((alice, 500 * UNIT), (bob, 5 * UNIT))
    tid = _create(st, alice, is_open=False)        # a closed token burns too
    _apply(st, token_transfer(alice, tid, bob.address, 300, 1, FEE, CID))
    regam_burned = st.burned
    _apply(st, token_burn(bob, tid, 120, 0, FEE, CID))
    assert balance_of(st, tid, bob.address) == 180 and get_token(st, tid).supply == 880
    assert balance_of(st, tid, alice.address) == 700            # nobody else is touched
    assert st.burned - regam_burned <= P.base_fee               # no REGAM destroyed but the fee's share
    _refused(st, token_burn(bob, tid, 181, 1, FEE, CID), "insufficient token balance")
    _apply(st, token_burn(bob, tid, 180, 1, FEE, CID))
    assert tokens.balance_key(tid, bob.address) not in st.records   # no dust left in the state
    assert get_token(st, tid).supply == 700


def test_on_ne_detruit_pas_les_jetons_d_un_autre():
    alice, bob = KeyPair.generate(), KeyPair.generate()
    st = funded_state((alice, 500 * UNIT), (bob, 5 * UNIT))
    tid = _create(st, alice)
    # The creator holds everything, bob nothing: bob can destroy nothing, and a
    # destruction never names somebody else.
    _refused(st, token_burn(bob, tid, 1, 0, FEE, CID), "insufficient token balance")
    aimed = Transaction(CID, TOKEN_BURN, bob.public, 0, alice.address, 1, FEE, 0, tid).sign(bob)
    with pytest.raises(TxError, match="takes no recipient"):
        aimed.check_static(P, tokens=True)
    assert balance_of(st, tid, alice.address) == 1_000


def test_la_somme_des_soldes_reste_egale_a_la_quantite():
    alice, bob, carol = (KeyPair.generate() for _ in range(3))
    st = funded_state((alice, 500 * UNIT), (bob, 5 * UNIT), (carol, 5 * UNIT))
    tid = _create(st, alice)
    steps = [token_mint(alice, tid, bob.address, 400, 1, FEE, CID),
             token_transfer(bob, tid, carol.address, 150, 0, FEE, CID),
             token_burn(carol, tid, 40, 0, FEE, CID),
             token_mint(alice, tid, carol.address, 7, 2, FEE, CID),
             token_burn(alice, tid, 1_000, 3, FEE, CID),
             token_close(alice, tid, 4, FEE, CID),
             token_burn(bob, tid, 250, 1, FEE, CID)]
    for tx in steps:
        _apply(st, tx)
        held = sum(balance_of(st, tid, k.address) for k in (alice, bob, carol))
        assert held == get_token(st, tid).supply
    assert get_token(st, tid).supply == 117


# --------------------------------------------------------- shapes, activation
def test_les_formes_refusees_sans_regarder_l_etat():
    alice, bob = KeyPair.generate(), KeyPair.generate()
    tid = b"\x01" * 32
    zero = b"\x00" * 32

    def tx(kind, to, amount, payload=tid, ptype=0):
        return Transaction(CID, kind, alice.public, 0, to, amount, FEE, ptype, payload).sign(alice)

    bad = [tx(TOKEN_MINT, zero, 5),                 # an issue names who receives
           tx(TOKEN_MINT, bob.address, 0),
           tx(TOKEN_MINT, bob.address, 5, tid[:31]),
           tx(TOKEN_BURN, bob.address, 5),          # a destruction names nobody
           tx(TOKEN_BURN, zero, 0),
           tx(TOKEN_BURN, zero, 5, ptype=1),
           tx(TOKEN_CLOSE, zero, 1),                # closing carries no amount
           tx(TOKEN_CLOSE, bob.address, 0),
           tx(TOKEN_CLOSE, zero, 0, b"")]
    for t in bad:
        with pytest.raises(TxError):
            t.check_static(P, tokens=True)
    for t in (token_mint(alice, tid, bob.address, 5, 0, FEE, CID), token_burn(alice, tid, 5, 0, FEE, CID),
              token_close(alice, tid, 0, FEE, CID)):
        t.check_static(P, tokens=True)
        assert Transaction.decode(t.encode()).hash == t.hash
        with pytest.raises(TxError, match="unknown transaction kind"):
            t.check_static(P)                       # where the rule has not started


def test_avant_l_activation_ces_transactions_sont_inconnues():
    alice = KeyPair.generate()
    st = funded_state((alice, 500 * UNIT))
    st.activations = {TOKENS: 100}
    tid = b"\x01" * 32
    root = st.root()
    for tx in (token_mint(alice, tid, alice.address, 5, 0, FEE, CID),
               token_burn(alice, tid, 5, 0, FEE, CID), token_close(alice, tid, 0, FEE, CID)):
        with pytest.raises(TxError, match="unknown transaction kind"):
            apply_tx(st, tx, P.base_fee, 99)
        with pytest.raises(TxError, match="unknown token"):
            apply_tx(st, tx, P.base_fee, 100)
    assert st.root() == root and not st.records


# ------------------------------------------------------------ network, mempool
def test_sur_un_reseau_les_noeuds_s_accordent_sur_l_emission_et_la_destruction():
    net, _, (alice, bob, carol), _ = make_net(funds=500 * UNIT)
    net.submit(token_create(alice, 1_000, 0, "TEST", "Jeton de test", 0, FEE, CID, True))
    net.step()
    tid = token_id(alice.address, 0)
    # one block holds an issue, a transfer and a destruction of the same token
    net.submit(token_mint(alice, tid, bob.address, 500, 1, FEE, CID))
    net.submit(token_transfer(alice, tid, carol.address, 200, 2, FEE, CID))
    net.submit(token_burn(alice, tid, 300, 3, FEE, CID))
    net.step()
    net.submit(token_burn(bob, tid, 100, 0, FEE, CID))
    net.submit(token_close(alice, tid, 4, FEE, CID))
    net.step()
    assert len({n.chain.state.root() for n in net.nodes}) == 1
    for n in net.nodes:
        st = n.chain.state
        assert [balance_of(st, tid, k.address) for k in (alice, bob, carol)] == [500, 400, 200]
        t = get_token(st, tid)
        assert t.supply == 1_100 and t.open is False and st.check_supply()
    with pytest.raises(MempoolError, match="issue of this token is closed"):
        net.nodes[0].mempool.add(token_mint(alice, tid, alice.address, 1, 5, FEE, CID))


def test_le_mempool_refuse_ce_que_le_bloc_refuserait():
    net, _, (alice, bob, _), _ = make_net(funds=500 * UNIT)
    net.submit(token_create(alice, 100, 0, "TEST", "Jeton", 0, FEE, CID, True))
    net.step()
    tid = token_id(alice.address, 0)
    pool = net.nodes[0].mempool
    with pytest.raises(MempoolError, match="only the creator"):
        pool.add(token_mint(bob, tid, bob.address, 1, 0, FEE, CID))
    with pytest.raises(MempoolError, match="only the creator"):
        pool.add(token_close(bob, tid, 0, FEE, CID))
    with pytest.raises(MempoolError, match="unknown token"):
        pool.add(token_burn(alice, b"\x09" * 32, 1, 1, FEE, CID))
    # sent and destroyed together must fit in what is held
    pool.add(token_transfer(alice, tid, bob.address, 60, 1, FEE, CID))
    with pytest.raises(MempoolError, match="insufficient token balance"):
        pool.add(token_burn(alice, tid, 41, 2, FEE, CID))
    pool.add(token_burn(alice, tid, 40, 2, FEE, CID))
    with pytest.raises(MempoolError, match="insufficient token balance"):
        pool.add(token_transfer(alice, tid, bob.address, 1, 3, FEE, CID))
    pool.add(token_mint(alice, tid, alice.address, 1, 3, FEE, CID))
    # a closing that waits already forbids a later issue, and a second closing
    pool.add(token_close(alice, tid, 4, FEE, CID))
    for late in (token_mint(alice, tid, alice.address, 1, 5, FEE, CID), token_close(alice, tid, 5, FEE, CID)):
        with pytest.raises(MempoolError, match="issue of this token is closed"):
            pool.add(late)
    # an issue that waits is not counted as held: nothing rests on a block to come
    with pytest.raises(MempoolError, match="insufficient token balance"):
        pool.add(token_burn(alice, tid, 1, 5, FEE, CID))
    for _ in range(12):               # until the node that holds them proposes a block
        if not pool.by_sender.get(alice.address):
            break
        net.step()
    st = net.nodes[-1].chain.state
    assert get_token(st, tid).supply == 100 - 40 + 1 and not get_token(st, tid).open
    assert not pool.by_sender.get(alice.address)              # nothing is left stuck


def test_les_vagues_ne_melangent_pas_deux_ecritures_de_la_meme_fiche():
    a, b, c = (KeyPair.generate() for _ in range(3))
    t1, t2 = b"\x01" * 32, b"\x02" * 32
    waves = schedule_waves([token_mint(a, t1, b.address, 1, 0, FEE, CID),
                            token_burn(c, t1, 1, 0, FEE, CID),         # same token: its supply
                            token_burn(b, t2, 1, 0, FEE, CID)])        # another token, another payer
    assert [len(w) for w in waves] == [2, 1]
    waves = schedule_waves([token_close(a, t1, 0, FEE, CID), token_mint(c, t1, b.address, 1, 0, FEE, CID)])
    assert [len(w) for w in waves] == [1, 1]
