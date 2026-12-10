"""Native tokens, first stage: creating a token and moving it (tokens.py).
Decided 10 December 2026: creation costs 0.1 REGAM, burned, and the fee may be changed
from a given height; anyone may create.
Author: Aziz Mernissi"""
import pytest

from regam import UNIT, Blockchain, KeyPair, transfer
from regam import tokens
from regam.chain import BlockError
from regam.executor import schedule_waves
from regam.mempool import MempoolError
from regam.state import State, apply_tx, verify_account_proof
from regam.tokens import TOKEN_CREATE_FEE, TokenError, balance_of, get_token, token_id
from regam.transaction import (TOKEN_CREATE, TOKEN_TRANSFER, Transaction, TxError, token_create,
                               token_transfer)
from regam.upgrades import ACTIVATIONS, MANDATE_LOCK, NEVER, TOKENS, activation_heights

from test_regam import CID, FEE, P, funded_state, make_net

PROPOSER = b"\x50" * 32
MAINNET = "0568fed9d5d2378f056064cd9a5ba1a59536f775bf0b273016557c9d8ff16bcd"


def _apply(st, tx, height):
    """Apply one transaction as a block would: the part of the fee that is not
    burned goes to the proposer, so the REGAM books must still balance."""
    owed = apply_tx(st, tx, P.base_fee, height)
    st.mut(PROPOSER).balance += owed
    assert st.check_supply()
    return owed


def _create(st, kp, supply=1_000_00, height=1, nonce=0, symbol="TEST", name="Jeton de test"):
    _apply(st, token_create(kp, supply, 2, symbol, name, nonce, FEE, CID), height)
    return token_id(kp.address, nonce)


# ------------------------------------------------------------------ the mainnet
def test_le_mainnet_prend_la_regle_au_bloc_programme():
    heights = activation_heights(bytes.fromhex(MAINNET))
    assert heights[TOKENS] == ACTIVATIONS[MAINNET][TOKENS] == 300_601
    assert (heights[TOKENS] - 1) % 1800 == 0               # the first block of an epoch
    assert heights[MANDATE_LOCK] == 205_201                 # the scheduled rule is untouched
    assert activation_heights(b"\x01" * 32)[TOKENS] == 0   # a new chain has it from the start


def test_avant_l_activation_un_jeton_est_une_transaction_inconnue():
    alice, bob = KeyPair.generate(), KeyPair.generate()
    st = funded_state((alice, 500 * UNIT))
    st.activations = {TOKENS: 100}
    create = token_create(alice, 1000, 0, "TEST", "Jeton", 0, FEE, CID)
    root = st.root()
    with pytest.raises(TxError, match="unknown transaction kind"):
        apply_tx(st, create, P.base_fee, 99)
    with pytest.raises(TxError, match="unknown transaction kind"):
        create.check_static(P)                              # as every node judged it before
    assert st.root() == root and not st.records
    create.check_static(P, tokens=True)
    apply_tx(st, create, P.base_fee, 100)                   # the first block of the rule
    assert balance_of(st, token_id(alice.address, 0), alice.address) == 1000
    assert bob.address not in st.accounts


def test_un_bloc_avec_un_jeton_est_refuse_avant_l_activation():
    net, vkeys, (alice, bob, _), genesis = make_net(funds=500 * UNIT)
    for n in net.nodes:
        n.chain.state.activations = {TOKENS: NEVER}
    with pytest.raises(MempoolError, match="unknown transaction kind"):
        net.nodes[0].mempool.add(token_create(alice, 1000, 0, "TEST", "Jeton", 0, FEE, CID))
    # A proposer that runs the rule too early builds a block with a token in it:
    # the nodes where the rule has not started refuse it, as they always did.
    early = Blockchain(genesis)
    early.state.activations = {TOKENS: 0}
    block = early.build_block([transfer(alice, bob.address, UNIT, 0, FEE, CID),
                               token_create(alice, 1000, 0, "TEST", "Jeton", 1, FEE, CID)],
                              [], vkeys[0].address, genesis.timestamp_ms + P.block_time_ms)
    assert [tx.kind for tx in block.txs] == [1, TOKEN_CREATE]
    with pytest.raises(BlockError, match="unknown transaction kind"):
        net.nodes[0].chain._check_static(block)
    early._check_static(block)


# --------------------------------------------------------------------- creation
def test_creer_un_jeton_coute_cent_regam_detruits_et_credite_le_createur():
    alice = KeyPair.generate()
    st = funded_state((alice, 500 * UNIT))
    burned, supply = st.burned, st.total_supply
    tid = _create(st, alice, supply=1_000_000_00, height=7)
    token = get_token(st, tid)
    assert (token.symbol, token.name, token.decimals, token.supply) == \
        ("TEST", "Jeton de test", 2, 1_000_000_00)
    assert token.creator == alice.address and token.created == 7
    assert balance_of(st, tid, alice.address) == 1_000_000_00
    assert st.get(alice.address).balance == 500 * UNIT - TOKEN_CREATE_FEE - P.base_fee
    assert st.burned - burned >= TOKEN_CREATE_FEE           # the fee of creation, in full
    assert supply - st.total_supply == st.burned - burned   # burned coins leave the supply


def test_il_faut_avoir_les_frais_de_creation():
    poor = KeyPair.generate()
    st = funded_state((poor, UNIT // 20))        # 0.05 REGAM: under the 0.1 of creation
    root = st.root()
    with pytest.raises(TxError, match="creation fee"):
        _create(st, poor)
    assert st.root() == root and st.get(poor.address).nonce == 0


def test_les_frais_de_creation_changent_a_la_hauteur_programmee():
    """The fee is 0.1 REGAM, and a change written for a height applies from that block
    on, to tokens and to collections; the blocks before it keep the fee of their time."""
    from regam import upgrades
    from regam.transaction import collection_create
    assert upgrades.CREATE_FEE == TOKEN_CREATE_FEE == UNIT // 10
    alice = KeyPair.generate()
    st = funded_state((alice, 500 * UNIT))
    low = UNIT // 100
    st.create_fees = ((0, UNIT // 10), (50, low))
    assert [st.create_fee(h) for h in (1, 49, 50, 51)] == [UNIT // 10, UNIT // 10, low, low]

    def paid(tx, height):
        before = st.get(alice.address).balance
        _apply(st, tx, height)
        return before - st.get(alice.address).balance - P.base_fee

    assert paid(token_create(alice, 1, 0, "AAA", "a", 0, FEE, CID), 49) == UNIT // 10
    assert paid(token_create(alice, 1, 0, "BBB", "b", 1, FEE, CID), 50) == low
    assert paid(collection_create(alice, "CCC", "c", 2, FEE, CID), 50) == low


def test_le_calendrier_des_frais_est_verifie(monkeypatch):
    from regam import upgrades
    g = bytes(32)
    assert upgrades.create_fees(g) == ((0, upgrades.CREATE_FEE),)
    monkeypatch.setitem(upgrades.CREATE_FEE_CHANGES, g.hex(), ((300, 5), (200, 7)))
    with pytest.raises(ValueError):
        upgrades.create_fees(g)                      # heights must rise
    monkeypatch.setitem(upgrades.CREATE_FEE_CHANGES, g.hex(), ((200, 7), (300, 5)))
    assert upgrades.create_fees(g) == ((0, upgrades.CREATE_FEE), (200, 7), (300, 5))
    assert upgrades.fee_at(upgrades.create_fees(g), 299) == 7


def test_le_mainnet_demarre_avec_les_frais_de_base():
    from regam import upgrades
    mainnet = bytes.fromhex("0568fed9d5d2378f056064cd9a5ba1a59536f775bf0b273016557c9d8ff16bcd")
    assert upgrades.create_fees(mainnet) == ((0, UNIT // 10),)


def test_deux_jetons_du_meme_createur_ont_deux_identifiants():
    alice = KeyPair.generate()
    st = funded_state((alice, 500 * UNIT))
    a = _create(st, alice, nonce=0)
    b = _create(st, alice, nonce=1)          # same symbol on purpose: only the id tells them apart
    assert a != b and get_token(st, a).symbol == get_token(st, b).symbol
    assert balance_of(st, a, alice.address) == balance_of(st, b, alice.address) == 1_000_00


@pytest.mark.parametrize("decimals,symbol,name", [
    (19, "TEST", "x"), (2, "", "x"), (2, "test", "x"), (2, "TOOLONGSYMBOL", "x"),
    (2, "TE ST", "x"), (2, "TEST", ""), (2, "TEST", " x"), (2, "TEST", "a\nb"),
    (2, "TEST", "n" * 49)])
def test_une_description_mal_formee_est_refusee(decimals, symbol, name):
    with pytest.raises((TokenError, UnicodeEncodeError, ValueError)):
        tokens.create_payload(decimals, symbol, name)


def test_les_formes_refusees_sans_regarder_l_etat():
    alice, bob = KeyPair.generate(), KeyPair.generate()
    ok = token_create(alice, 10, 0, "TEST", "Jeton", 0, FEE, CID)
    zero = Transaction(CID, TOKEN_CREATE, alice.public, 0, ok.to, 0, FEE, 0, ok.payload).sign(alice)
    to = Transaction(CID, TOKEN_CREATE, alice.public, 0, bob.address, 10, FEE, 0, ok.payload).sign(alice)
    hidden = Transaction(CID, TOKEN_CREATE, alice.public, 0, ok.to, 10, FEE, 1, ok.payload).sign(alice)
    short = Transaction(CID, TOKEN_TRANSFER, alice.public, 0, bob.address, 1, FEE, 0, b"\x01" * 31).sign(alice)
    nowhere = Transaction(CID, TOKEN_TRANSFER, alice.public, 0, ok.to, 1, FEE, 0, b"\x01" * 32).sign(alice)
    for tx in (zero, to, hidden, short, nowhere):
        with pytest.raises(TxError):
            tx.check_static(P, tokens=True)
    assert Transaction.decode(ok.encode()).hash == ok.hash     # the wire format is the usual one


# -------------------------------------------------------------------- transfers
def test_un_transfert_deplace_le_jeton_et_rien_d_autre():
    alice, bob = KeyPair.generate(), KeyPair.generate()
    st = funded_state((alice, 500 * UNIT))
    tid = _create(st, alice)
    before = st.get(alice.address).balance
    _apply(st, token_transfer(alice, tid, bob.address, 300, 1, FEE, CID), 2)
    assert balance_of(st, tid, alice.address) == 1_000_00 - 300
    assert balance_of(st, tid, bob.address) == 300
    assert st.get(alice.address).balance == before - P.base_fee     # only the fee, in REGAM
    assert bob.address not in st.accounts                   # holding a token opens no account
    assert get_token(st, tid).supply == 1_000_00


def test_on_ne_depense_pas_plus_que_ce_qu_on_detient():
    alice, bob = KeyPair.generate(), KeyPair.generate()
    st = funded_state((alice, 500 * UNIT), (bob, UNIT))
    tid = _create(st, alice, supply=100)
    root = st.root()
    with pytest.raises(TxError, match="insufficient token balance"):
        apply_tx(st, token_transfer(alice, tid, bob.address, 101, 1, FEE, CID), P.base_fee, 2)
    with pytest.raises(TxError, match="insufficient token balance"):
        apply_tx(st, token_transfer(bob, tid, alice.address, 1, 0, FEE, CID), P.base_fee, 2)
    with pytest.raises(TxError, match="unknown token"):
        apply_tx(st, token_transfer(alice, b"\x07" * 32, bob.address, 1, 1, FEE, CID), P.base_fee, 2)
    assert st.root() == root                                # a refused transaction changes nothing


def test_tout_envoyer_ne_laisse_aucune_trace_et_s_envoyer_a_soi_ne_cree_rien():
    alice, bob = KeyPair.generate(), KeyPair.generate()
    st = funded_state((alice, 500 * UNIT))
    tid = _create(st, alice, supply=100)
    apply_tx(st, token_transfer(alice, tid, alice.address, 40, 1, FEE, CID), P.base_fee, 2)
    assert balance_of(st, tid, alice.address) == 100        # to oneself: nothing appears
    apply_tx(st, token_transfer(alice, tid, bob.address, 100, 2, FEE, CID), P.base_fee, 2)
    assert tokens.balance_key(tid, alice.address) not in st.records
    assert balance_of(st, tid, bob.address) == 100


# ---------------------------------------------------------- state root, rollback
def test_les_jetons_sont_dans_la_racine_d_etat_et_s_annulent_avec_le_bloc():
    alice, bob = KeyPair.generate(), KeyPair.generate()
    st = funded_state((alice, 500 * UNIT))
    empty = st.root()
    st.snapshot()
    tid = _create(st, alice)
    apply_tx(st, token_transfer(alice, tid, bob.address, 5, 1, FEE, CID), P.base_fee, 1)
    assert st.root() != empty
    assert st.committed_record(tokens.token_key(tid)) is None      # not final yet
    st.revert()
    assert st.root() == empty and not st.records
    tid = _create(st, alice)
    with_token = st.root()
    apply_tx(st, token_transfer(alice, tid, bob.address, 5, 1, FEE, CID), P.base_fee, 1)
    assert st.root() != with_token                          # a balance moves the root

    # same transactions, another node: same root; and account proofs still verify
    other = funded_state((alice, 500 * UNIT))
    _create(other, alice)
    apply_tx(other, token_transfer(alice, tid, bob.address, 5, 1, FEE, CID), P.base_fee, 1)
    assert other.root() == st.root()
    assert verify_account_proof(st.root(), alice.address, st.prove(alice.address))


def test_un_etat_sans_jeton_garde_exactement_la_racine_d_avant():
    # The new code changes nothing to a chain that holds no token: same root as a
    # state built without any record, whatever the rule says.
    alice, bob = KeyPair.generate(), KeyPair.generate()
    a, b = funded_state((alice, 500 * UNIT)), funded_state((alice, 500 * UNIT))
    b.activations = {TOKENS: NEVER}
    for st in (a, b):
        apply_tx(st, transfer(alice, bob.address, UNIT, 0, FEE, CID), P.base_fee, 1)
    assert a.root() == b.root() and not a.records


# ------------------------------------------------------------ network, mempool
def test_sur_un_reseau_les_noeuds_s_accordent_sur_les_jetons():
    net, _, (alice, bob, carol), _ = make_net(funds=500 * UNIT)
    net.submit(token_create(alice, 1_000, 0, "TEST", "Jeton de test", 0, FEE, CID))
    net.step()
    tid = token_id(alice.address, 0)
    net.submit(token_transfer(alice, tid, bob.address, 400, 1, FEE, CID))
    net.step()
    net.submit(token_transfer(bob, tid, carol.address, 150, 0, FEE, CID))
    net.step()
    roots = {n.chain.state.root() for n in net.nodes}
    assert len(roots) == 1
    st = net.nodes[-1].chain.state
    assert [balance_of(st, tid, k.address) for k in (alice, bob, carol)] == [600, 250, 150]
    assert all(n.chain.state.check_supply() for n in net.nodes)


def test_le_mempool_compte_ce_qui_est_deja_en_attente_pour_le_jeton():
    net, _, (alice, bob, _), _ = make_net(funds=500 * UNIT)
    net.submit(token_create(alice, 100, 0, "TEST", "Jeton", 0, FEE, CID))
    net.step()
    tid = token_id(alice.address, 0)
    pool = net.nodes[0].mempool
    pool.add(token_transfer(alice, tid, bob.address, 70, 1, FEE, CID))
    with pytest.raises(MempoolError, match="insufficient token balance"):
        pool.add(token_transfer(alice, tid, bob.address, 31, 2, FEE, CID))
    pool.add(token_transfer(alice, tid, bob.address, 30, 2, FEE, CID))
    with pytest.raises(MempoolError, match="unknown token"):
        pool.add(token_transfer(alice, b"\x09" * 32, bob.address, 1, 3, FEE, CID))
    poor = KeyPair.generate()
    with pytest.raises(MempoolError, match="insufficient balance"):
        pool.add(token_create(poor, 1, 0, "X", "x", 0, FEE, CID))


def test_deux_transferts_sans_compte_commun_vont_dans_la_meme_vague():
    a, b, c, d = (KeyPair.generate() for _ in range(4))
    t1, t2 = b"\x01" * 32, b"\x02" * 32
    waves = schedule_waves([token_transfer(a, t1, b.address, 1, 0, FEE, CID),
                            token_transfer(c, t2, d.address, 1, 0, FEE, CID),
                            token_transfer(b, t1, d.address, 1, 0, FEE, CID)])
    assert [len(w) for w in waves] == [2, 1]     # the third waits for the first: same balance
