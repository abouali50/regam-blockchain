"""Jetons joints à un appel (règle CALL_TOKENS) : la transaction CONTRACT_CALL_TOKEN
et les instructions TOKENID et TOKENVALUE.

Un appel de contrat peut porter des unités d'un jeton natif : elles passent du
signataire au contrat avant que son code tourne, et reviennent si l'appel échoue.
Sans la règle, rien n'existe : la transaction est inconnue et les deux instructions
sont invalides, exactement comme avant.
Author: Aziz Mernissi
"""
from __future__ import annotations

import hashlib

import pytest

from regam import UNIT, Blockchain, KeyPair, tokens, transfer
from regam.chain import BlockError
from regam.executor import schedule_waves
from regam.mempool import MempoolError
from regam.rsvm import (MAX_CALLDATA, Machine, MemoryHost, Message, assemble, contract_address,
                        intrinsic_gas, to_word)
from regam.rsvm import opcodes as op
from regam.rsvm.contracts import simulate
from regam.rsvm.host import storage_key
from regam.rsvm.script import ScriptError, compile_script
from regam.state import apply_tx
from regam.tokens import Token, balance_of, token_id
from regam.transaction import (CONTRACT_CALL, CONTRACT_CALL_TOKEN, CONTRACT_KINDS, Transaction,
                               TxError, contract_call, contract_call_token, contract_deploy,
                               token_create, token_transfer)
from regam.upgrades import (ACTIVATIONS, CALL_TOKENS, CONTRACTS, NEVER, RULES, TOKENS,
                            activation_heights)

from test_regam import CID, FEE, P, funded_state, make_net
from test_rsvm import _apply

MAINNET = "0568fed9d5d2378f056064cd9a5ba1a59536f775bf0b273016557c9d8ff16bcd"
OWNER, ALICE, BOB = b"\x0a" * 32, b"\xa1" * 32, b"\xb2" * 32
A, B = b"\xc1" * 32, b"\xc2" * 32          # deux contrats du bac à sable
TID = b"\x71" * 32                          # un jeton du bac à sable

# Renvoie le jeton joint à l'appel et sa quantité : deux mots.
SHOW = """
    TOKENID
    PUSH 0
    MSTORE
    TOKENVALUE
    PUSH 32
    MSTORE
    PUSH 64
    PUSH 0
    RETURN
"""
REVERT = "PUSH 0\n PUSH 0\n REVERT\n"


def sandbox(call_tokens: bool = True) -> MemoryHost:
    """Un bac à sable où Alice détient 1 000 unités du jeton TID et 100 RGC."""
    host = MemoryHost(call_tokens=call_tokens)
    tokens.put_token(host, TID, Token(OWNER, 1_000, 0, "TEST", "Jeton", 1))
    tokens.set_balance(host, TID, ALICE, 1_000)
    host.fund(ALICE, 100 * UNIT)
    host.flush()
    return host


def call(host, to=A, value=0, token=b"", units=0, gas=1_000_000):
    r = Machine(host).call(Message(ALICE, to, value, b"", gas, token=token, token_value=units))
    if r.success:
        host.flush()
    return r


def held(host, who) -> int:
    return tokens.balance_of(host, TID, who)


# ==================================================================== la machine
def test_un_contrat_lit_le_jeton_joint_et_sa_quantite():
    host = sandbox()
    host.set_code(A, assemble(SHOW))
    host.flush()
    r = call(host, token=TID, units=250)
    assert r.success and r.output == TID + (250).to_bytes(32, "big")
    assert held(host, ALICE) == 750 and held(host, A) == 250       # les jetons ont bougé
    r = call(host)                                                  # un appel sans jeton
    assert r.success and r.output == bytes(64)
    assert held(host, ALICE) == 750 and held(host, A) == 250


def test_les_jetons_et_les_regam_arrivent_ensemble():
    host = sandbox()
    host.set_code(A, assemble(SHOW))
    host.flush()
    r = call(host, value=3 * UNIT, token=TID, units=10)
    assert r.success
    assert host.balance(A) == 3 * UNIT and held(host, A) == 10


def test_un_appel_qui_echoue_rend_les_jetons_et_les_regam():
    host = sandbox()
    host.set_code(A, assemble(REVERT))
    host.flush()
    r = call(host, value=3 * UNIT, token=TID, units=250)
    assert not r.success and r.error == "reverted"
    assert held(host, ALICE) == 1_000 and held(host, A) == 0
    assert host.balance(ALICE) == 100 * UNIT and host.balance(A) == 0
    host.set_code(B, assemble("TOKENVALUE\n PUSH 99999\n JUMP\n"))   # une faute, pas un revert
    host.flush()
    r = call(host, to=B, token=TID, units=250)
    assert not r.success and r.error == "BadJump" and r.gas_left == 0
    assert held(host, ALICE) == 1_000 and held(host, B) == 0


def test_on_ne_joint_pas_plus_que_ce_qu_on_detient():
    host = sandbox()
    host.set_code(A, assemble(SHOW))
    host.flush()
    r = call(host, value=3 * UNIT, token=TID, units=1_001)
    assert not r.success and r.error == "insufficient tokens for the call"
    assert r.gas_left == 1_000_000                                  # rien n'a tourné
    assert held(host, ALICE) == 1_000 and host.balance(A) == 0      # les RGC sont rendus aussi
    r = call(host, token=b"\x99" * 32, units=1)                     # un jeton qui n'existe pas
    assert not r.success and r.error == "insufficient tokens for the call"
    assert call(host, token=TID, units=1_000).success               # tout ce qu'elle a : accepté
    assert held(host, ALICE) == 0 and held(host, A) == 1_000


def test_un_contrat_appele_par_un_autre_ne_voit_aucun_jeton_joint():
    host = sandbox()
    host.set_code(B, assemble(SHOW))
    # A appelle B et renvoie ce que B a vu.
    host.set_code(A, assemble(f"""
        PUSH 64
        PUSH 0
        PUSH 0
        PUSH 0
        PUSH 0
        PUSH {to_word(B)}
        PUSH 100000
        CALL
        POP
        PUSH 64
        PUSH 0
        RETURN
    """))
    host.flush()
    r = call(host, token=TID, units=250)
    assert r.success and r.output == bytes(64)                      # B : ni jeton, ni quantité
    assert held(host, A) == 250 and held(host, B) == 0              # les jetons restent chez A


def test_les_deux_instructions_coutent_comme_callvalue():
    host = sandbox()
    host.set_code(A, assemble("CALLVALUE\n POP\n CALLVALUE\n POP\n STOP\n"))
    host.set_code(B, assemble("TOKENID\n POP\n TOKENVALUE\n POP\n STOP\n"))
    host.flush()
    assert call(host, to=A).gas_left == call(host, to=B).gas_left
    assert op.OPS[op.TOKENID].gas == op.OPS[op.TOKENVALUE].gas == op.OPS[op.CALLVALUE].gas
    assert op.GAS_CALL_TOKEN == op.GAS_TOKENSEND


def test_sans_la_regle_les_deux_instructions_sont_invalides_comme_avant():
    host = sandbox(call_tokens=False)
    host.set_code(A, assemble(SHOW))
    host.set_code(B, assemble("PUSH 1\n TOKENVALUE\n"))
    host.flush()
    for target in (A, B):
        r = call(host, to=target)
        assert not r.success and r.error == "InvalidOpcode" and r.gas_left == 0
    # et aucun appel ne peut y porter de jetons
    r = call(host, token=TID, units=10)
    assert not r.success and r.error == "insufficient tokens for the call"
    assert held(host, ALICE) == 1_000
    # un bac à sable est sans la règle tant qu'on ne la demande pas
    assert MemoryHost().call_tokens is False


# ================================================================ la transaction
def chain_state(*funded):
    st = funded_state(*((kp, 1_000 * UNIT) for kp in funded))
    st.activations = {TOKENS: 0, CONTRACTS: 0, CALL_TOKENS: 0}
    return st


def setup(code: str = SHOW):
    """Alice crée 1 000 unités d'un jeton et déploie un contrat ; renvoie l'état, les
    clés, le jeton et l'adresse du contrat. Le prochain nonce d'Alice est 2."""
    alice, bob = KeyPair.generate(), KeyPair.generate()
    st = chain_state(alice, bob)
    _apply(st, token_create(alice, 1_000, 0, "TEST", "Jeton", 0, FEE, CID))
    tid = token_id(alice.address, 0)
    rec = _apply(st, contract_deploy(alice, assemble(code), 1, P.base_fee, CID, gas=300_000))
    assert rec.success
    return st, alice, bob, tid, contract_address(alice.address, 1)


def test_la_forme_de_la_transaction():
    alice = KeyPair.generate()
    tx = contract_call_token(alice, A, TID, 40, b"\x01\x02", 0, P.base_fee, CID, gas=100_000,
                             amount=5)
    assert tx.kind == CONTRACT_CALL_TOKEN == 17 and tx.kind in CONTRACT_KINDS
    assert tx.payload == TID + (40).to_bytes(8, "big") + b"\x01\x02"
    assert (tx.call_token, tx.call_token_amount, tx.call_data) == (TID, 40, b"\x01\x02")
    assert Transaction.decode(tx.encode()).hash == tx.hash
    plain = contract_call(alice, A, b"\x01\x02", 0, P.base_fee, CID, gas=100_000)
    assert plain.call_data == plain.payload == b"\x01\x02"
    tx.check_static(P, tokens=True, contracts=True, call_tokens=True)
    # sans une des trois règles, c'est une transaction inconnue, comme avant
    for rules in ({}, {"contracts": True}, {"tokens": True, "contracts": True},
                  {"contracts": True, "call_tokens": True}, {"tokens": True, "call_tokens": True}):
        with pytest.raises(TxError, match="unknown transaction kind"):
            tx.check_static(P, **rules)
    on = {"tokens": True, "contracts": True, "call_tokens": True}
    for units in (0, 1 << 64, -1):
        with pytest.raises(TxError, match="names a token and a number of units"):
            contract_call_token(alice, A, TID, units, b"", 0, P.base_fee, CID, gas=100_000)
    with pytest.raises(TxError, match="names a token and a number of units"):
        contract_call_token(alice, A, TID[:31], 1, b"", 0, P.base_fee, CID, gas=100_000)

    def forged(payload: bytes, to: bytes = A) -> Transaction:
        return Transaction(CID, CONTRACT_CALL_TOKEN, alice.public, 0, to, 0, P.base_fee + 100_000,
                           payload=payload).sign(alice)

    with pytest.raises(TxError, match="names a token and a number of units"):
        forged(TID + bytes(7)).check_static(P, **on)                  # trop court
    with pytest.raises(TxError, match="token amount out of range"):
        forged(TID + bytes(8)).check_static(P, **on)                  # zéro unité
    with pytest.raises(TxError, match="a call names the contract"):
        forged(TID + (1).to_bytes(8, "big"), to=bytes(32)).check_static(P, **on)
    with pytest.raises(TxError, match="payload too large"):
        forged(TID + (1).to_bytes(8, "big") + bytes(MAX_CALLDATA + 1)).check_static(P, **on)
    forged(TID + (1).to_bytes(8, "big") + bytes(MAX_CALLDATA)).check_static(P, **on)


def test_une_transaction_porte_des_jetons_jusqu_au_contrat():
    st, alice, bob, tid, addr = setup()
    tx = contract_call_token(alice, addr, tid, 40, b"", 2, P.base_fee, CID, gas=100_000,
                             amount=2 * UNIT)
    before = st.get(alice.address).balance
    rec = _apply(st, tx, height=2)
    assert rec.success and rec.output == tid + (40).to_bytes(32, "big")
    assert balance_of(st, tid, alice.address) == 960 and balance_of(st, tid, addr) == 40
    assert st.get(addr).balance == 2 * UNIT
    assert st.get(alice.address).balance == before - 2 * UNIT - P.base_fee - rec.gas_used
    assert st.get(alice.address).nonce == 3
    # le même appel sans jeton : le contrat ne voit rien, et le gas diffère du prix du
    # déplacement et des 40 octets en plus, rien d'autre
    plain = _apply(st, contract_call(alice, addr, b"", 3, P.base_fee, CID, gas=100_000), height=3)
    assert plain.success and plain.output == bytes(64)
    assert rec.gas_used - plain.gas_used == op.GAS_CALL_TOKEN + 16 * 40
    assert intrinsic_gas(tx.payload, False, joins_tokens=True) == 21_000 + 16 * 40 + 10_000


def test_ce_qui_est_refuse_avant_de_tourner_ne_touche_a_rien():
    st, alice, bob, tid, addr = setup()
    root = st.root()

    def refused(tx, message, height=2):
        with pytest.raises(TxError, match=message):
            apply_tx(st, tx, P.base_fee, height)
        assert st.root() == root and st.get(tx.sender).nonce in (0, 2)

    make = lambda kp, nonce, token=tid, units=40, to=addr, gas=100_000, amount=0: \
        contract_call_token(kp, to, token, units, b"", nonce, P.base_fee, CID, gas=gas, amount=amount)
    refused(make(alice, 2, units=1_001), "insufficient token balance")
    refused(make(bob, 0), "insufficient token balance")              # Bob n'a aucun jeton
    refused(make(alice, 2, token=b"\x09" * 32), "unknown token")
    refused(make(alice, 2, to=b"\x33" * 32), "no contract at this address")
    refused(make(alice, 2, gas=21_000 + 16 * 40 + 9_999), "the fee does not cover the gas")
    refused(make(alice, 2, amount=2_000 * UNIT), "insufficient balance for the gas and the amount")
    assert _apply(st, make(alice, 2, gas=21_000 + 16 * 40 + 10_000 + 200), height=2).success


def test_un_contrat_qui_refuse_laisse_les_jetons_a_leur_proprietaire():
    st, alice, bob, tid, addr = setup(REVERT)
    before = st.get(alice.address).balance
    rec = _apply(st, contract_call_token(alice, addr, tid, 40, b"", 2, P.base_fee, CID,
                                         gas=100_000, amount=2 * UNIT), height=2)
    assert not rec.success and rec.error == "reverted" and rec.logs == []
    assert balance_of(st, tid, alice.address) == 1_000 and balance_of(st, tid, addr) == 0
    assert st.get(addr).balance == 0
    # la transaction est quand même incluse : le nonce avance, le gas utilisé est payé
    assert st.get(alice.address).nonce == 3
    assert st.get(alice.address).balance == before - P.base_fee - rec.gas_used


def test_sans_la_regle_la_transaction_est_inconnue_et_rien_ne_bouge():
    st, alice, bob, tid, addr = setup("PUSH 1\n PUSH 0\n SSTORE\n")
    tx = contract_call_token(alice, addr, tid, 40, b"", 2, P.base_fee, CID, gas=100_000)
    for off in ({CALL_TOKENS: NEVER}, {CALL_TOKENS: 3}, {CALL_TOKENS: 0, TOKENS: NEVER},
                {CALL_TOKENS: 0, CONTRACTS: NEVER}):
        st.activations = {TOKENS: 0, CONTRACTS: 0, **off}
        root = st.root()
        with pytest.raises(TxError, match="unknown transaction kind"):
            apply_tx(st, tx, P.base_fee, 2)
        assert st.root() == root and st.get(alice.address).nonce == 2
    st.activations = {TOKENS: 0, CONTRACTS: 0, CALL_TOKENS: 3}
    assert _apply(st, tx, height=3).success                         # le premier bloc de la règle
    assert balance_of(st, tid, addr) == 40


def test_sans_la_regle_un_contrat_qui_emploie_les_instructions_echoue_comme_avant():
    st, alice, bob, tid, addr = setup()                             # SHOW : TOKENID, TOKENVALUE
    st.activations = {TOKENS: 0, CONTRACTS: 0, CALL_TOKENS: NEVER}
    rec = _apply(st, contract_call(alice, addr, b"", 2, P.base_fee, CID, gas=100_000), height=2)
    assert not rec.success and rec.error == "InvalidOpcode"
    assert rec.gas_used == 100_000                                  # tout le gas, comme toute faute
    st.activations = {TOKENS: 0, CONTRACTS: 0, CALL_TOKENS: 3}
    rec = _apply(st, contract_call(alice, addr, b"", 3, P.base_fee, CID, gas=100_000), height=3)
    assert rec.success and rec.output == bytes(64)


def test_un_appel_avec_jetons_est_une_barriere_dans_l_ordonnancement():
    alice, bob = KeyPair.generate(), KeyPair.generate()
    t1 = transfer(alice, bob.address, 1, 0, FEE, CID)
    c = contract_call_token(alice, A, TID, 1, b"", 1, P.base_fee, CID, gas=50_000)
    t2 = transfer(bob, alice.address, 1, 0, FEE, CID)
    waves = schedule_waves([t1, c, t2])
    assert [[tx.hash for tx in w] for w in waves] == [[t1.hash], [c.hash], [t2.hash]]


def test_la_lecture_seule_imagine_des_jetons_joints():
    st, alice, bob, tid, addr = setup()
    root = st.root()
    r, _ = simulate(st, alice.address, addr, b"", 0, 200_000, 2, 0, token=tid, token_value=40)
    assert r.success and r.output == tid + (40).to_bytes(32, "big")
    # celui qui ne détient pas les jetons ne peut pas les imaginer
    r, _ = simulate(st, bob.address, addr, b"", 0, 200_000, 2, 0, token=tid, token_value=40)
    assert not r.success and r.error == "insufficient tokens for the call"
    assert st.root() == root and balance_of(st, tid, alice.address) == 1_000   # rien n'est écrit


def test_regle_eteinte_la_chaine_donne_exactement_ce_qu_elle_donnait_avant():
    """Les deux valeurs ci-dessous ont été calculées le 13 décembre 2026 avec le code
    d'avant la règle (commit c06f676) : la racine d'état et l'empreinte des reçus d'un
    petit scénario, qui déploie et appelle un compteur, puis quatre contrats exécutant
    les octets B4 et B5, et tente une transaction de type 17. Règle éteinte, ce code
    doit donner les mêmes, octet pour octet : c'est ce qui garantit qu'un réseau qui n'a
    pas la règle (le mainnet) ne voit aucune différence."""
    alice = KeyPair.from_seed(b"\x01" * 32)
    st = funded_state((alice, 5_000 * UNIT))
    st.activations = {**{rule: NEVER for rule in RULES}, TOKENS: 0, CONTRACTS: 0}
    digest = hashlib.sha256()

    def play(tx, height):
        st.block_gas_used = 0
        st.mut(b"\x50" * 32).balance += apply_tx(st, tx, P.base_fee, height)
        if st.receipts_rsvm:
            digest.update(st.receipts_rsvm[-1].hash())

    play(token_create(alice, 1_000, 0, "TEST", "Jeton", 0, FEE, CID), 1)
    tid = token_id(alice.address, 0)
    nonce = 1
    programs = ("60005460010160005560005460005260206000f3", "b4", "b5", "6001b4", "6001b500")
    for k, code in enumerate(programs):
        play(contract_deploy(alice, bytes.fromhex(code), nonce, P.base_fee, CID, gas=300_000), 2 + 2 * k)
        play(contract_call(alice, contract_address(alice.address, nonce), b"", nonce + 1,
                           P.base_fee, CID, gas=100_000), 3 + 2 * k)
        nonce += 2
    forged = Transaction(CID, 17, alice.public, nonce, contract_address(alice.address, 1), 0,
                         P.base_fee + 100_000, payload=tid + (5).to_bytes(8, "big")).sign(alice)
    with pytest.raises(TxError, match="unknown transaction kind"):
        apply_tx(st, forged, P.base_fee, 20)
    assert [(r.success, r.gas_used) for r in st.receipts_rsvm] == [
        (True, 57_512), (True, 41_619), (True, 53_408), (False, 100_000), (True, 53_408),
        (False, 100_000), (True, 53_840), (False, 100_000), (True, 54_056), (False, 100_000)]
    assert st.root().hex() == "94b684bb60383d64692540311f71e21e5e3ced634a88825a4c2e9d72c42505e9"
    assert digest.hexdigest() == "bc2f53cc86bc31e4c886e1e532e98ab7f9e869d6c2a2ad2438332539b3269a63"


# ==================================================================== le réseau
def test_le_mainnet_a_la_regle_avec_les_contrats_et_une_chaine_neuve_des_le_debut():
    assert CALL_TOKENS in RULES
    assert ACTIVATIONS[MAINNET][CALL_TOKENS] == 1_247_401                 # 0.9.3.2
    heights = activation_heights(bytes.fromhex(MAINNET))
    assert heights[CALL_TOKENS] == heights[CONTRACTS] == 1_247_401
    assert heights[TOKENS] == 300_601                               # les règles programmées restent
    assert activation_heights(b"\x01" * 32)[CALL_TOKENS] == 0


def test_sur_un_reseau_les_noeuds_s_accordent_et_le_mempool_compte_les_jetons_joints():
    net, _, (alice, bob, _), _ = make_net(funds=500 * UNIT)
    net.submit(token_create(alice, 100, 0, "TEST", "Jeton", 0, FEE, CID))
    net.submit(contract_deploy(alice, assemble(SHOW), 1, P.base_fee, CID, gas=300_000))
    net.step()
    net.step()
    tid, addr = token_id(alice.address, 0), contract_address(alice.address, 1)
    pool = net.nodes[0].mempool
    join = lambda units, nonce, token=tid, to=addr: contract_call_token(
        alice, to, token, units, b"", nonce, P.base_fee, CID, gas=100_000)
    pool.add(join(70, 2))
    with pytest.raises(MempoolError, match="insufficient token balance"):
        pool.add(join(31, 3))                                       # 70 attendent déjà
    with pytest.raises(MempoolError, match="insufficient token balance"):
        pool.add(token_transfer(alice, tid, bob.address, 31, 3, FEE, CID))
    with pytest.raises(MempoolError, match="unknown token"):
        pool.add(join(1, 3, token=b"\x09" * 32))
    with pytest.raises(MempoolError, match="no contract at this address"):
        pool.add(join(1, 3, to=b"\x33" * 32))
    pool.add(token_transfer(alice, tid, bob.address, 30, 3, FEE, CID))
    with pytest.raises(MempoolError, match="insufficient token balance"):
        pool.add(join(1, 4))                                        # 70 + 30 : tout est pris
    for n in net.nodes[1:]:
        n.mempool.add(join(70, 2))
        n.mempool.add(token_transfer(alice, tid, bob.address, 30, 3, FEE, CID))
    net.step()
    net.step()
    assert len({n.chain.state.root() for n in net.nodes}) == 1
    st = net.nodes[-1].chain.state
    assert [balance_of(st, tid, a) for a in (alice.address, addr, bob.address)] == [0, 70, 30]
    assert all(n.chain.state.check_supply() for n in net.nodes)


def test_un_bloc_avec_un_appel_a_jetons_est_refuse_avant_la_regle():
    net, vkeys, (alice, bob, _), genesis = make_net(funds=500 * UNIT)
    for n in net.nodes:
        n.chain.state.activations = {TOKENS: 0, CONTRACTS: 0, CALL_TOKENS: NEVER}
    tx = contract_call_token(alice, A, TID, 1, b"", 1, P.base_fee, CID, gas=100_000)
    with pytest.raises(MempoolError, match="unknown transaction kind"):
        net.nodes[0].mempool.add(tx)
    # Un proposeur qui applique la règle trop tôt met un tel appel dans un bloc : les
    # nœuds où elle n'a pas commencé le refusent, comme ils l'ont toujours fait.
    early = Blockchain(genesis)
    early.state.activations = {TOKENS: 0, CONTRACTS: 0, CALL_TOKENS: 0}
    tid, addr = token_id(alice.address, 0), contract_address(alice.address, 1)
    block = early.build_block(
        [token_create(alice, 100, 0, "TEST", "Jeton", 0, FEE, CID),
         contract_deploy(alice, assemble(SHOW), 1, P.base_fee, CID, gas=300_000),
         contract_call_token(alice, addr, tid, 40, b"", 2, P.base_fee, CID, gas=100_000)],
        [], vkeys[0].address, genesis.timestamp_ms + P.block_time_ms)
    assert [tx.kind for tx in block.txs] == [5, 15, CONTRACT_CALL_TOKEN]
    with pytest.raises(BlockError, match="unknown transaction kind"):
        net.nodes[0].chain._check_static(block)
    # Là où la règle s'applique, un autre nœud exécute le bloc jusqu'à la même racine.
    other = Blockchain(genesis)
    other.state.activations = {TOKENS: 0, CONTRACTS: 0, CALL_TOKENS: 0}
    other._check_static(block)
    other.state.snapshot()
    assert other._execute(block) == block.header.state_root
    assert balance_of(other.state, tid, addr) == 40
    assert CONTRACT_CALL == 16


# ==================================================================== le langage
TAKER = """
contract Guichet {
    storage wanted: u256;
    storage taken: u256;
    map credit: address => u256;

    init(t: u256) { wanted = t; }

    pub token_payable fn deposit() -> u256 {
        require(token_in == wanted, "wrong token");
        require(token_value > 0, "no tokens joined");
        credit[caller] += token_value;
        taken += token_value;
        return credit[caller];
    }

    pub payable token_payable fn both() -> u256 {
        require(token_in == wanted, "wrong token");
        return value + token_value;
    }

    pub fn plain() -> u256 { return 7; }
    pub payable fn pay() -> u256 { return value; }
    pub view fn total() -> u256 { return taken; }
    receive { }
}
"""


class Box:
    def __init__(self, source: str, *args) -> None:
        self.c = compile_script(source)
        self.host = sandbox()
        r = Machine(self.host).deploy(OWNER, A, self.c.init, self.c.runtime,
                                      self.c.init_args(*args), 0, 1_000_000)
        assert r.success, r
        self.host.flush()

    def call(self, fn, *args, value=0, token=b"", units=0):
        data = b"" if fn is None else self.c.call_data(fn, *args)
        r = Machine(self.host).call(Message(ALICE, A, value, data, 1_000_000, token=token,
                                            token_value=units))
        if r.success:
            self.host.flush()
        return r


def reverted(r, message: str) -> bool:
    return not r.success and r.output == message.encode()


def test_une_fonction_token_payable_recoit_les_jetons_et_les_autres_les_refusent():
    box = Box(TAKER, to_word(TID))
    assert box.c.abi["call_tokens"] is True
    flags = {n: f["token_payable"] for n, f in box.c.abi["functions"].items()}
    assert flags == {"deposit": True, "both": True, "plain": False, "pay": False, "total": False}
    r = box.call("deposit", token=TID, units=120)
    assert r.success and to_word(r.output) == 120
    assert held(box.host, A) == 120 and held(box.host, ALICE) == 880
    assert to_word(box.call("deposit", token=TID, units=30).output) == 150
    assert to_word(box.call("total").output) == 150
    # les fonctions qui ne sont pas token_payable refusent des jetons joints : tout revient
    for fn in ("plain", "pay", "total", None):
        r = box.call(fn, token=TID, units=5)
        assert reverted(r, "tokens not accepted"), fn
    assert held(box.host, A) == 150 and held(box.host, ALICE) == 850
    assert to_word(box.call("plain").output) == 7                   # sans jeton : comme toujours
    assert box.call(None, value=UNIT).success                       # receive accepte des RGC
    # deposit n'est pas payable : des RGC y sont refusés, des jetons acceptés
    assert reverted(box.call("deposit", value=1, token=TID, units=5), "not payable")
    r = box.call("both", value=3, token=TID, units=4)
    assert r.success and to_word(r.output) == 7
    # sans jeton joint, token_in vaut 0 : ce n'est pas le jeton attendu
    assert reverted(box.call("deposit"), "wrong token")


def test_le_contrat_verifie_quel_jeton_lui_arrive():
    box = Box(TAKER, to_word(TID))
    other = b"\x72" * 32                                           # un autre jeton, sans valeur
    tokens.put_token(box.host, other, Token(ALICE, 10 ** 9, 0, "FAUX", "Faux jeton", 1))
    tokens.set_balance(box.host, other, ALICE, 10 ** 9)
    box.host.flush()
    r = box.call("deposit", token=other, units=10 ** 9)
    assert reverted(r, "wrong token")
    assert tokens.balance_of(box.host, other, A) == 0               # rendus à Alice
    assert to_word(box.call("total").output) == 0


@pytest.mark.parametrize("src, message", [
    ("contract X { pub token_payable fn f() -> u256 { return token_value; } }",
     "ne vérifie pas token_in"),
    ("contract X { pub fn f() -> u256 { return token_value; } }", "demandent une fonction"),
    ("contract X { pub view fn f() -> u256 { return token_in; } }", "demandent une fonction"),
    ("contract X { init() { let a = token_in; } pub token_payable fn f() { require(token_in == 1, \"x\"); } }",
     "init ne reçoit pas de jetons"),
    ("contract X { pub view token_payable fn f() -> u256 { return token_in; } }",
     "token_payable et view"),
    ("contract X { token_payable fn f() -> u256 { return token_in; } pub fn g() -> u256 { return f(); } }",
     "seule une fonction pub"),
    ("contract X { pub fn f(token_in: u256) { } }", "nom réservé"),
    ("contract X { storage token_value: u256; pub fn f() { } }", "nom"),
])
def test_le_compilateur_refuse_les_erreurs_de_jetons(src, message):
    with pytest.raises(ScriptError, match=message):
        compile_script(src)


def test_token_in_peut_etre_verifie_dans_une_fonction_interne():
    src = """
    contract X {
        storage wanted: u256;
        fn check() { require(token_in == wanted, "wrong token"); }
        pub token_payable fn f() -> u256 { check(); return token_value; }
    }"""
    c = compile_script(src)
    assert c.abi["functions"]["f"]["token_payable"] is True


def test_un_contrat_sans_token_payable_se_compile_comme_avant():
    """Aucune instruction de la règle dans son code : il tourne là où elle n'existe pas."""
    src = """
    contract Compteur {
        storage count: u256;
        pub fn increment() -> u256 { count += 1; return count; }
        pub payable fn pay() -> u256 { return value; }
        receive { }
    }"""
    c = compile_script(src)
    assert c.abi["call_tokens"] is False
    assert "TOKENVALUE" not in c.asm_runtime and "TOKENID" not in c.asm_runtime
    host = sandbox(call_tokens=False)                               # un réseau sans la règle
    r = Machine(host).deploy(OWNER, A, c.init, c.runtime, b"", 0, 1_000_000)
    assert r.success
    host.flush()
    r = Machine(host).call(Message(ALICE, A, 0, c.call_data("increment"), 1_000_000))
    assert r.success and to_word(r.output) == 1
    # et le contrat qui prend des jetons, lui, ne tourne que là où la règle existe
    taker = compile_script(TAKER)
    assert "TOKENVALUE" in taker.asm_runtime
    host.set_code(B, taker.runtime)
    host.flush()
    r = Machine(host).call(Message(ALICE, B, 0, taker.call_data("plain"), 1_000_000))
    assert not r.success and r.error == "InvalidOpcode"


def test_le_stockage_d_un_contrat_garde_ce_qu_il_a_recu_par_une_vraie_transaction():
    alice = KeyPair.generate()
    st = chain_state(alice)
    _apply(st, token_create(alice, 1_000, 0, "TEST", "Jeton", 0, FEE, CID))
    tid = token_id(alice.address, 0)
    c = compile_script(TAKER)
    rec = _apply(st, contract_deploy(alice, c.runtime, 1, P.base_fee, CID, gas=1_500_000,
                                     init=c.init, args=c.init_args(to_word(tid))))
    assert rec.success
    addr = contract_address(alice.address, 1)
    rec = _apply(st, contract_call_token(alice, addr, tid, 300, c.call_data("deposit"), 2,
                                         P.base_fee, CID, gas=200_000), height=2)
    assert rec.success and to_word(rec.output) == 300
    assert balance_of(st, tid, addr) == 300
    assert st.record(storage_key(addr, (1).to_bytes(32, "big"))) == (300).to_bytes(32, "big")
    rec = _apply(st, contract_call_token(alice, addr, tid, 5, c.call_data("plain"), 3,
                                         P.base_fee, CID, gas=200_000), height=3)
    assert not rec.success and rec.output == b"tokens not accepted"
    assert balance_of(st, tid, addr) == 300 and balance_of(st, tid, alice.address) == 700


# ============================================= la liste des jetons d'une adresse
def test_un_jeton_recu_d_un_contrat_entre_dans_la_liste_de_l_adresse():
    """La liste des jetons d'une adresse (GET /assets) part d'un index de ce qu'elle a reçu.
    Un jeton payé par un contrat, ou joint à un appel, n'est dit par aucun champ de la
    transaction : le nœud le note en exécutant le bloc. Ce n'est pas du consensus : le
    reçu que deux nœuds comparent ne change pas."""
    net, _, (alice, bob, carol), _ = make_net(funds=500 * UNIT)
    # un contrat qui donne 10 unités du jeton qu'il détient à celui qui l'appelle,
    # et annule tout si on lui envoie des données
    give = lambda tid: f"""
        CALLDATASIZE
        PUSH @annule
        JUMPI
        PUSH 10
        CALLER
        PUSH {to_word(tid)}
        TOKENSEND
        STOP
        annule:
        PUSH 10
        CALLER
        PUSH {to_word(tid)}
        TOKENSEND
        PUSH 0
        PUSH 0
        REVERT
    """
    net.submit(token_create(alice, 1_000, 0, "TEST", "Jeton", 0, FEE, CID))
    net.step()
    tid = token_id(alice.address, 0)
    net.submit(contract_deploy(alice, assemble(give(tid)), 1, P.base_fee, CID, gas=300_000))
    net.step()
    addr = contract_address(alice.address, 1)
    chain = net.nodes[0].chain
    listed = lambda who: chain.store.assets(who, 0, 10)
    assert listed(alice.address) == [tid] and listed(addr) == [] and listed(bob.address) == []
    # Alice joint 100 jetons à un appel : le contrat les reçoit, et lui en rend 10
    net.submit(contract_call_token(alice, addr, tid, 100, b"", 2, P.base_fee, CID, gas=200_000))
    net.step()
    assert balance_of(chain.state, tid, addr) == 90 and listed(addr) == [tid]
    # Bob appelle : le contrat lui paie 10 jetons, et sa liste les connaît
    net.submit(contract_call(bob, addr, b"", 0, P.base_fee, CID, gas=200_000))
    net.step()
    assert balance_of(chain.state, tid, bob.address) == 10 and listed(bob.address) == [tid]
    receipt = chain.receipts_rsvm[contract_call(bob, addr, b"", 0, P.base_fee, CID, gas=200_000).hash][1]
    assert receipt.success and receipt.token_receivers == ((bob.address, tid),)
    # Carol appelle avec des données : le paiement est annulé, sa liste reste vide
    net.submit(contract_call(carol, addr, b"\x01", 0, P.base_fee, CID, gas=200_000))
    net.step()
    assert balance_of(chain.state, tid, carol.address) == 0 and listed(carol.address) == []
    # tous les nœuds ont le même état et la même liste
    assert len({n.chain.state.root() for n in net.nodes}) == 1
    assert all(n.chain.store.assets(bob.address, 0, 10) == [tid] for n in net.nodes)


def test_un_paiement_annule_dans_un_appel_interne_n_est_pas_note():
    """B paie des jetons puis annule ; A, qui l'a appelé, finit bien. Le paiement de B
    n'a pas eu lieu : il ne doit pas rester dans ce que le nœud note."""
    pay = f"PUSH 10\n PUSH {to_word(BOB)}\n PUSH {to_word(TID)}\n TOKENSEND\n"
    call_b = f"""
        PUSH 0
        PUSH 0
        PUSH 0
        PUSH 0
        PUSH 0
        PUSH {to_word(B)}
        PUSH 200000
        CALL
        STOP
    """
    for ending, moves, bob_holds in (("PUSH 0\n PUSH 0\n REVERT\n", [], 0),
                                      ("STOP\n", [(BOB, TID)], 10)):
        host = sandbox()
        tokens.set_balance(host, TID, B, 50)                 # B détient des jetons
        host.set_code(B, assemble(pay + ending))
        host.set_code(A, assemble(call_b))
        host.flush()
        host.token_moves.clear()
        r = Machine(host).call(Message(ALICE, A, 0, b"", 1_000_000))
        assert r.success
        assert host.token_moves == moves and held(host, BOB) == bob_holds


def test_ce_que_le_noeud_note_n_entre_pas_dans_le_recu_compare():
    from regam.rsvm.contracts import Receipt
    plain = Receipt(b"\x01" * 32, True, 5, b"", "", [], None)
    noted = Receipt(b"\x01" * 32, True, 5, b"", "", [], None, ((ALICE, TID),))
    assert plain.token_receivers == () and noted.token_receivers == ((ALICE, TID),)
    assert plain.encode() == noted.encode() and plain.hash() == noted.hash()
    assert "token_receivers" not in noted.to_json()


# ========================================================== la ligne de commande
def test_la_ligne_de_commande_refuse_de_deployer_ou_de_vendre_la_ou_la_regle_manque(monkeypatch):
    """Un contrat qui reçoit des jetons se déploierait sur un réseau sans la règle, puis
    aucun de ses appels ne réussirait : la commande refuse avant d'envoyer quoi que ce soit."""
    import os

    import regam.__main__ as cli
    from regam.crypto import format_address
    pool = os.path.join(os.path.dirname(__file__), "..", "docs", "exemples-rsvm", "pool.rsc")
    status = {"contracts": True, "tokens": True, "call_tokens": False,
              "base_fee": str(P.base_fee), "chain_id": CID}
    asked = []

    def rpc(url, path, body=None):
        asked.append(path)
        assert path == "/status", path                 # rien d'autre n'est demandé ni envoyé
        return status

    monkeypatch.setattr(cli, "_rpc", rpc)
    monkeypatch.setattr(cli, "_load_key", lambda path: KeyPair.generate())
    with pytest.raises(SystemExit, match="CALL_TOKENS"):
        cli.contract_deploy_cmd("http://x", "cle", pool, None, f"0x{'11' * 32} {10 ** 15}", "",
                                1_500_000)
    with pytest.raises(SystemExit, match="CALL_TOKENS"):
        cli.contract_call_cmd("http://x", "cle", format_address(A), "", "", 300_000, pool, "sell",
                              "0", "11" * 32, "5")
    with pytest.raises(SystemExit, match="--token"):
        cli.contract_call_cmd("http://x", "cle", format_address(A), "", "", 300_000, pool, "sell",
                              "0", None, "5")
    assert set(asked) == {"/status"}
