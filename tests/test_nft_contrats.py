"""Pièces uniques (NFT) dans les contrats (règle CONTRACT_NFTS) : les instructions
NFTOWNER, NFTSEND, NFTID et NFTNUMBER, et la transaction CONTRACT_CALL_NFT.

Un contrat sait à qui appartient une pièce et peut donner celles qu'il possède. Un appel
peut porter une pièce : elle passe du signataire au contrat avant que son code tourne,
et revient si l'appel échoue. Sans la règle, rien n'existe : la transaction est
inconnue et les quatre instructions sont invalides, exactement comme avant.
Author: Aziz Mernissi
"""
from __future__ import annotations

import hashlib
import os

import pytest

from regam import UNIT, Blockchain, KeyPair, nfts, transfer
from regam.chain import BlockError
from regam.executor import schedule_waves
from regam.mempool import MempoolError
from regam.nfts import Collection, Piece, get_piece, piece_id
from regam.rsvm import (GAS_SCHEDULE_CONTRACT_NFTS, MAX_CALLDATA, Machine, MemoryHost, Message,
                        assemble, contract_address, intrinsic_gas, to_word)
from regam.rsvm import opcodes as op
from regam.rsvm.contracts import simulate
from regam.rsvm.script import ScriptError, compile_script
from regam.state import apply_tx
from regam.transaction import (CONTRACT_CALL_NFT, CONTRACT_KINDS, Transaction, TxError,
                               collection_create, contract_call, contract_call_nft,
                               contract_call_token, contract_deploy, nft_burn, nft_mint,
                               nft_transfer, token_create)
from regam.upgrades import (ACTIVATIONS, CALL_TOKENS, CONTRACT_NFTS, CONTRACTS, NEVER, RULES,
                            TOKENS, activation_heights)

from test_regam import CID, FEE, P, funded_state, make_net
from test_rsvm import _apply

MAINNET = "0568fed9d5d2378f056064cd9a5ba1a59536f775bf0b273016557c9d8ff16bcd"
OWNER, ALICE, BOB = b"\x0a" * 32, b"\xa1" * 32, b"\xb2" * 32
A, B = b"\xc1" * 32, b"\xc2" * 32          # deux contrats du bac à sable
COLL = b"\x61" * 32                         # une collection du bac à sable
ON = {TOKENS: 0, CONTRACTS: 0, CALL_TOKENS: 0, CONTRACT_NFTS: 0}
EXAMPLES = os.path.join(os.path.dirname(__file__), "..", "docs", "exemples-rsvm")

# Renvoie la pièce jointe à l'appel : sa collection et son numéro, deux mots.
SHOW = """
    NFTID
    PUSH 0
    MSTORE
    NFTNUMBER
    PUSH 32
    MSTORE
    PUSH 64
    PUSH 0
    RETURN
"""
REVERT = "PUSH 0\n PUSH 0\n REVERT\n"


def owner_of(number: int, collection: bytes = COLL) -> str:
    """Un programme qui renvoie le propriétaire d'une pièce."""
    return f"PUSH {number}\n PUSH {to_word(collection)}\n NFTOWNER\n PUSH 0\n MSTORE\n PUSH 32\n PUSH 0\n RETURN\n"


def give(number: int, to: bytes, then: str = "", collection: bytes = COLL) -> str:
    """Un programme qui donne une pièce et renvoie 1 ou 0."""
    return (f"PUSH {to_word(to)}\n PUSH {number}\n PUSH {to_word(collection)}\n NFTSEND\n"
            f" PUSH 0\n MSTORE\n {then} PUSH 32\n PUSH 0\n RETURN\n")


def sandbox(contract_nfts: bool = True) -> MemoryHost:
    """Un bac à sable où Alice possède les pièces 1 et 2 de COLL, Bob la pièce 3."""
    host = MemoryHost(call_tokens=True, contract_nfts=contract_nfts)
    nfts.put_collection(host, COLL, Collection(OWNER, "ART", "Tableaux", 1, minted=3, live=3))
    for number, who in ((1, ALICE), (2, ALICE), (3, BOB)):
        nfts.put_piece(host, COLL, number, Piece(who, bytes(32), f"pièce {number}"))
    host.fund(ALICE, 100 * UNIT)
    host.flush()
    return host


def call(host, to=A, value=0, piece=0, collection=COLL, sender=ALICE, gas=1_000_000):
    r = Machine(host).call(Message(sender, to, value, b"", gas,
                                   nft=collection if piece else b"", nft_number=piece))
    if r.success:
        host.flush()
    return r


def holder(host, number: int) -> bytes:
    return get_piece(host, COLL, number).owner


# ==================================================================== la machine
def test_un_contrat_lit_la_piece_jointe():
    host = sandbox()
    host.set_code(A, assemble(SHOW))
    host.flush()
    r = call(host, piece=2)
    assert r.success and r.output == COLL + (2).to_bytes(32, "big")
    assert holder(host, 2) == A and holder(host, 1) == ALICE       # la pièce a bougé, elle seule
    r = call(host)                                                  # un appel sans pièce
    assert r.success and r.output == bytes(64)
    assert host.piece_moves == [(A, piece_id(COLL, 2))]


def test_la_piece_et_les_regam_arrivent_ensemble():
    host = sandbox()
    host.set_code(A, assemble(SHOW))
    host.flush()
    assert call(host, value=3 * UNIT, piece=1).success
    assert host.balance(A) == 3 * UNIT and holder(host, 1) == A


def test_un_appel_qui_echoue_rend_la_piece_et_les_regam():
    host = sandbox()
    host.set_code(A, assemble(REVERT))
    host.flush()
    r = call(host, value=3 * UNIT, piece=1)
    assert not r.success and r.error == "reverted"
    assert holder(host, 1) == ALICE and host.balance(ALICE) == 100 * UNIT and host.balance(A) == 0
    assert host.piece_moves == []
    host.set_code(B, assemble("NFTNUMBER\n PUSH 99999\n JUMP\n"))   # une faute, pas un revert
    host.flush()
    r = call(host, to=B, piece=1)
    assert not r.success and r.error == "BadJump" and r.gas_left == 0
    assert holder(host, 1) == ALICE


def test_on_ne_joint_que_sa_propre_piece():
    host = sandbox()
    host.set_code(A, assemble(SHOW))
    host.flush()
    for piece, collection in ((3, COLL), (9, COLL), (1, b"\x99" * 32)):   # à Bob, absente, inconnue
        r = call(host, value=3 * UNIT, piece=piece, collection=collection)
        assert not r.success and r.error == "the piece joined to the call is not the caller's"
        assert r.gas_left == 1_000_000                              # rien n'a tourné
        assert host.balance(A) == 0                                 # les RGC sont rendus aussi
    assert holder(host, 3) == BOB
    assert call(host, piece=3, sender=BOB).success                  # son propriétaire : accepté
    assert holder(host, 3) == A


def test_un_contrat_demande_a_qui_est_une_piece():
    host = sandbox()
    host.set_code(A, assemble(owner_of(1)))
    host.set_code(B, assemble(owner_of(3)))
    host.flush()
    assert call(host).output == ALICE and call(host, to=B).output == BOB
    # une pièce qui n'existe pas, le numéro zéro, un numéro qu'aucune pièce ne peut porter,
    # une collection inconnue : l'adresse zéro
    for k, code in enumerate((owner_of(9), owner_of(0), owner_of(1 << 64), owner_of(1 << 200),
                              owner_of(1, b"\x99" * 32))):
        target = bytes([0xd0 + k]) * 32
        host.set_code(target, assemble(code))
        host.flush()
        r = call(host, to=target)
        assert r.success and r.output == bytes(32), k


def test_un_contrat_donne_une_piece_qu_il_possede():
    host = sandbox()
    host.set_code(A, assemble(give(1, BOB)))
    host.flush()
    r = call(host)                                                  # A ne possède pas la pièce 1
    assert r.success and to_word(r.output) == 0 and holder(host, 1) == ALICE
    r = call(host, piece=1)                                         # jointe, puis donnée à Bob
    assert r.success and to_word(r.output) == 1 and holder(host, 1) == BOB
    assert host.piece_moves == [(A, piece_id(COLL, 1)), (BOB, piece_id(COLL, 1))]
    # jamais à l'adresse zéro, jamais une pièce d'un autre, jamais le numéro zéro
    for k, code in enumerate((give(2, bytes(32)), give(3, ALICE), give(0, ALICE),
                              give(1 << 64, ALICE), give(2, ALICE, collection=b"\x99" * 32))):
        target = bytes([0xe0 + k]) * 32
        host.set_code(target, assemble(code))
        host.flush()
        r = call(host, to=target, piece=2)                          # il possède la 2, pas le reste
        assert r.success and to_word(r.output) == 0, k
        assert holder(host, 2) == target and holder(host, 3) == BOB
        nfts.put_piece(host, COLL, 2, Piece(ALICE, bytes(32), "pièce 2"))   # rendue pour la suite
        host.flush()


def test_un_don_suivi_d_un_echec_est_annule():
    host = sandbox()
    host.set_code(A, assemble(give(1, BOB, then=REVERT)))
    host.flush()
    r = call(host, piece=1)
    assert not r.success and holder(host, 1) == ALICE and host.piece_moves == []


def test_un_contrat_appele_par_un_autre_ne_voit_aucune_piece_jointe():
    host = sandbox()
    host.set_code(B, assemble(SHOW))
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
    r = call(host, piece=1)
    assert r.success and r.output == bytes(64)                      # B : aucune pièce
    assert holder(host, 1) == A                                     # elle reste chez A


def test_les_prix_du_bareme_3():
    assert GAS_SCHEDULE_CONTRACT_NFTS == 3
    assert op.OPS[op.NFTID].gas == op.OPS[op.NFTNUMBER].gas == op.OPS[op.TOKENID].gas
    assert op.OPS[op.NFTOWNER].gas == op.GAS_TOKENBAL == 400
    assert op.OPS[op.NFTSEND].gas == op.GAS_CALL_NFT == op.GAS_TOKENSEND == 10_000
    assert intrinsic_gas(b"", False, joins_piece=True) == intrinsic_gas(b"", False) + 10_000
    assert (op.NFTOWNER, op.NFTSEND, op.NFTID, op.NFTNUMBER) == (0xB6, 0xB7, 0xB8, 0xB9)
    # aucun prix d'avant n'a bougé
    assert (op.GAS_TOKENSEND, op.GAS_CALL_TOKEN, op.GAS_TRANSFER, op.GAS_PQVERIFY) == (
        10_000, 10_000, 9_000, 50_000)


def test_sans_la_regle_les_quatre_instructions_sont_invalides_comme_avant():
    host = sandbox(contract_nfts=False)
    for k, code in enumerate((SHOW, "PUSH 1\n NFTNUMBER\n", owner_of(1), give(1, BOB))):
        target = bytes([0xf0 + k]) * 32
        host.set_code(target, assemble(code))
        host.flush()
        r = call(host, to=target)
        assert not r.success and r.error == "InvalidOpcode" and r.gas_left == 0
    host.set_code(A, assemble("STOP\n"))
    host.flush()
    r = call(host, piece=1)                                         # aucun appel n'y porte de pièce
    assert not r.success and holder(host, 1) == ALICE
    assert MemoryHost().contract_nfts is False                      # éteinte tant qu'on ne la demande pas
    assert host.call_tokens is True                                 # et l'autre règle n'y change rien


# ================================================================ la transaction
def setup(code: str = SHOW):
    """Alice crée une collection, y ajoute les pièces 1 et 2 pour elle et la 3 pour Bob,
    puis déploie un contrat ; renvoie l'état, les clés, la collection et l'adresse du
    contrat. Le prochain nonce d'Alice est 5."""
    alice, bob = KeyPair.generate(), KeyPair.generate()
    st = funded_state((alice, 1_000 * UNIT), (bob, 1_000 * UNIT))
    st.activations = dict(ON)
    _apply(st, collection_create(alice, "ART", "Tableaux", 0, FEE, CID))
    cid = nfts.collection_id(alice.address, 0)
    for nonce, to in ((1, alice), (2, alice), (3, bob)):
        _apply(st, nft_mint(alice, cid, to.address, nonce, FEE, CID))
    rec = _apply(st, contract_deploy(alice, assemble(code), 4, P.base_fee, CID, gas=300_000))
    assert rec.success
    return st, alice, bob, cid, contract_address(alice.address, 4)


def test_la_forme_de_la_transaction():
    alice = KeyPair.generate()
    tx = contract_call_nft(alice, A, COLL, 7, b"\x01\x02", 0, P.base_fee, CID, gas=100_000, amount=5)
    assert tx.kind == CONTRACT_CALL_NFT == 18 and tx.kind in CONTRACT_KINDS
    assert tx.payload == COLL + (7).to_bytes(8, "big") + b"\x01\x02"
    assert (tx.call_piece, tx.call_piece_number, tx.call_data) == (COLL, 7, b"\x01\x02")
    assert Transaction.decode(tx.encode()).hash == tx.hash
    on = {"tokens": True, "contracts": True, "call_tokens": True, "contract_nfts": True}
    tx.check_static(P, **on)
    # sans une des quatre règles, c'est une transaction inconnue, comme avant
    for missing in on:
        with pytest.raises(TxError, match="unknown transaction kind"):
            tx.check_static(P, **{**on, missing: False})
    for number in (0, 1 << 64, -1):
        with pytest.raises(TxError, match="names its collection and its number"):
            contract_call_nft(alice, A, COLL, number, b"", 0, P.base_fee, CID, gas=100_000)
    with pytest.raises(TxError, match="names its collection and its number"):
        contract_call_nft(alice, A, COLL[:31], 1, b"", 0, P.base_fee, CID, gas=100_000)

    def forged(payload: bytes, to: bytes = A) -> Transaction:
        return Transaction(CID, CONTRACT_CALL_NFT, alice.public, 0, to, 0, P.base_fee + 100_000,
                           payload=payload).sign(alice)

    one = COLL + (1).to_bytes(8, "big")
    with pytest.raises(TxError, match="names its collection and its number"):
        forged(COLL + bytes(7)).check_static(P, **on)                 # trop court
    with pytest.raises(TxError, match="pieces are numbered from 1"):
        forged(COLL + bytes(8)).check_static(P, **on)                 # numéro zéro
    with pytest.raises(TxError, match="a call names the contract"):
        forged(one, to=bytes(32)).check_static(P, **on)
    with pytest.raises(TxError, match="payload too large"):
        forged(one + bytes(MAX_CALLDATA + 1)).check_static(P, **on)
    forged(one + bytes(MAX_CALLDATA)).check_static(P, **on)
    # les autres appels ne changent pas de forme
    plain = contract_call(alice, A, b"\x01\x02", 0, P.base_fee, CID, gas=100_000)
    assert plain.call_data == plain.payload
    joined = contract_call_token(alice, A, COLL, 3, b"\x09", 0, P.base_fee, CID, gas=100_000)
    assert joined.call_data == b"\x09" and joined.call_token_amount == 3


def test_la_piece_passe_au_contrat_avec_l_appel():
    st, alice, bob, cid, addr = setup()
    before = st.get(alice.address).balance
    tx = contract_call_nft(alice, addr, cid, 2, b"", 5, P.base_fee, CID, gas=100_000)
    rec = _apply(st, tx, height=2)
    assert rec.success and rec.output == cid + (2).to_bytes(32, "big")
    assert get_piece(st, cid, 2).owner == addr and get_piece(st, cid, 1).owner == alice.address
    assert rec.piece_receivers == ((addr, piece_id(cid, 2)),) and rec.token_receivers == ()
    # elle paie le déplacement de la pièce, une fois, et rien d'autre de plus qu'un appel nu
    plain = _apply(st, contract_call(alice, addr, b"", 6, P.base_fee, CID, gas=100_000), height=2)
    assert rec.gas_used - plain.gas_used == op.GAS_CALL_NFT + 40 * 16     # et 40 octets de données
    assert st.get(alice.address).balance == before - 2 * P.base_fee - rec.gas_used - plain.gas_used
    assert st.get(alice.address).nonce == 7


def test_un_appel_refuse_avant_de_tourner_ne_touche_a_rien():
    st, alice, bob, cid, addr = setup()
    root = st.root()
    cases = (
        (contract_call_nft(alice, addr, cid, 3, b"", 5, P.base_fee, CID, gas=100_000),
         "only the owner of a piece may join it to a call"),        # la pièce de Bob
        (contract_call_nft(alice, addr, cid, 9, b"", 5, P.base_fee, CID, gas=100_000), "unknown piece"),
        (contract_call_nft(alice, addr, b"\x99" * 32, 1, b"", 5, P.base_fee, CID, gas=100_000),
         "unknown piece"),
        (contract_call_nft(alice, b"\x33" * 32, cid, 1, b"", 5, P.base_fee, CID, gas=100_000),
         "no contract at this address"),
        (contract_call_nft(alice, addr, cid, 1, b"", 5, P.base_fee, CID,
                           gas=intrinsic_gas(bytes(40), False, joins_piece=True) - 1),
         "the fee does not cover the gas"),
    )
    for tx, message in cases:
        with pytest.raises(TxError, match=message):
            apply_tx(st, tx, P.base_fee, 2)
        assert st.root() == root and st.get(alice.address).nonce == 5
    # juste assez de gas pour le déplacement : l'appel passe (SHOW coûte peu)
    assert _apply(st, contract_call_nft(alice, addr, cid, 1, b"", 5, P.base_fee, CID,
                                        gas=intrinsic_gas(bytes(40), False, joins_piece=True) + 500),
                  height=2).success


def test_un_appel_qui_echoue_rend_la_piece_et_paie_son_gas():
    st, alice, bob, cid, addr = setup(REVERT)
    before = st.get(alice.address).balance
    rec = _apply(st, contract_call_nft(alice, addr, cid, 1, b"", 5, P.base_fee, CID, gas=100_000,
                                       amount=2 * UNIT), height=2)
    assert not rec.success and rec.error == "reverted" and rec.piece_receivers == ()
    assert get_piece(st, cid, 1).owner == alice.address and st.get(addr).balance == 0
    assert st.get(alice.address).balance == before - P.base_fee - rec.gas_used
    assert st.get(alice.address).nonce == 6                         # la transaction est incluse


def test_sans_la_regle_la_transaction_est_inconnue_et_les_instructions_invalides():
    st, alice, bob, cid, addr = setup()
    for off in (CONTRACT_NFTS, CALL_TOKENS, TOKENS):
        st.activations = {**ON, off: NEVER}
        assert not st.nft_calls(2)
        tx = contract_call_nft(alice, addr, cid, 1, b"", st.get(alice.address).nonce, P.base_fee,
                               CID, gas=100_000)
        with pytest.raises(TxError, match="unknown transaction kind"):
            apply_tx(st, tx, P.base_fee, 2)
        rec = _apply(st, contract_call(alice, addr, b"", st.get(alice.address).nonce, P.base_fee,
                                       CID, gas=100_000), height=2)
        assert not rec.success and rec.error == "InvalidOpcode" and rec.gas_used == 100_000
    # la règle démarre à une hauteur : avant, rien ; à partir d'elle, tout
    st.activations = {**ON, CONTRACT_NFTS: 7}
    nonce = st.get(alice.address).nonce
    with pytest.raises(TxError, match="unknown transaction kind"):
        apply_tx(st, contract_call_nft(alice, addr, cid, 1, b"", nonce, P.base_fee, CID, gas=100_000),
                 P.base_fee, 6)
    rec = _apply(st, contract_call_nft(alice, addr, cid, 1, b"", nonce, P.base_fee, CID, gas=100_000),
                 height=7)
    assert rec.success and get_piece(st, cid, 1).owner == addr


def test_un_appel_avec_piece_est_une_barriere_dans_l_ordonnancement():
    alice, bob = KeyPair.generate(), KeyPair.generate()
    t1 = transfer(alice, bob.address, 1, 0, FEE, CID)
    c = contract_call_nft(alice, A, COLL, 1, b"", 1, P.base_fee, CID, gas=50_000)
    t2 = transfer(bob, alice.address, 1, 0, FEE, CID)
    waves = schedule_waves([t1, c, t2])
    assert [[tx.hash for tx in w] for w in waves] == [[t1.hash], [c.hash], [t2.hash]]


def test_la_lecture_seule_imagine_une_piece_jointe():
    st, alice, bob, cid, addr = setup()
    root = st.root()
    r, _ = simulate(st, alice.address, addr, b"", 0, 200_000, 2, 0, nft=cid, nft_number=1)
    assert r.success and r.output == cid + (1).to_bytes(32, "big")
    r, _ = simulate(st, bob.address, addr, b"", 0, 200_000, 2, 0, nft=cid, nft_number=1)
    assert not r.success and r.error == "the piece joined to the call is not the caller's"
    assert st.root() == root and get_piece(st, cid, 1).owner == alice.address   # rien n'est écrit


def test_regle_eteinte_la_chaine_donne_exactement_ce_qu_elle_donnait_avant():
    """Les deux valeurs ci-dessous ont été calculées le 22 décembre 2026 avec le code
    d'avant la règle (branche main, commit 022fd88) : la racine d'état et l'empreinte des
    reçus d'un petit scénario, qui crée une collection et une pièce, déploie et appelle
    un compteur, puis six contrats exécutant les octets B6 à B9, et tente une
    transaction de type 18. Règle éteinte, ce code doit donner les mêmes, octet pour
    octet : c'est ce qui garantit qu'un réseau qui n'a pas la règle (le mainnet) ne voit
    aucune différence."""
    root, digest, outcomes = scenario_without_the_rule()
    assert outcomes == [
        (True, 57_512), (True, 41_619), (True, 53_408), (False, 100_000), (True, 53_408),
        (False, 100_000), (True, 53_408), (False, 100_000), (True, 53_408), (False, 100_000),
        (True, 53_840), (False, 100_000), (True, 54_056), (False, 100_000)]
    assert root == "0fe2f2da5c1b488f2b5910fe9b1f4d7b1cd50c6b4e55e583170f836529ae8098"
    assert digest == "10e5315b811bf086c8963f950902ecf5a17aa559341bccf8c59eab2d452c0915"


def scenario_without_the_rule():
    alice = KeyPair.from_seed(b"\x01" * 32)
    st = funded_state((alice, 5_000 * UNIT))
    st.activations = {**{rule: NEVER for rule in RULES}, TOKENS: 0, CONTRACTS: 0, CALL_TOKENS: 0}
    digest = hashlib.sha256()

    def play(tx, height):
        st.block_gas_used = 0
        st.mut(b"\x50" * 32).balance += apply_tx(st, tx, P.base_fee, height)
        if st.receipts_rsvm:
            digest.update(st.receipts_rsvm[-1].hash())

    play(collection_create(alice, "ART", "Tableaux", 0, FEE, CID), 1)
    cid = nfts.collection_id(alice.address, 0)
    play(nft_mint(alice, cid, alice.address, 1, FEE, CID), 1)
    nonce = 2
    programs = ("60005460010160005560005460005260206000f3", "b6", "b7", "b8", "b9", "6001b8",
                "6001b900")
    for k, code in enumerate(programs):
        play(contract_deploy(alice, bytes.fromhex(code), nonce, P.base_fee, CID, gas=300_000), 2 + 2 * k)
        play(contract_call(alice, contract_address(alice.address, nonce), b"", nonce + 1,
                           P.base_fee, CID, gas=100_000), 3 + 2 * k)
        nonce += 2
    forged = Transaction(CID, 18, alice.public, nonce, contract_address(alice.address, 2), 0,
                         P.base_fee + 100_000, payload=cid + (1).to_bytes(8, "big")).sign(alice)
    with pytest.raises(TxError, match="unknown transaction kind"):
        apply_tx(st, forged, P.base_fee, 20)
    return st.root().hex(), digest.hexdigest(), [(r.success, r.gas_used) for r in st.receipts_rsvm]


# ==================================================================== le réseau
def test_le_mainnet_n_a_pas_la_regle_et_une_chaine_neuve_l_a():
    assert CONTRACT_NFTS in RULES and RULES[-1] == CONTRACT_NFTS    # ajoutée à la fin, rien ne bouge
    assert CONTRACT_NFTS not in ACTIVATIONS[MAINNET]
    assert activation_heights(bytes.fromhex(MAINNET))[CONTRACT_NFTS] == NEVER
    assert activation_heights(b"\x01" * 32)[CONTRACT_NFTS] == 0


def test_sur_un_reseau_les_noeuds_s_accordent_et_le_mempool_garde_la_piece():
    net, _, (alice, bob, _), _ = make_net(funds=500 * UNIT)
    cid, addr = nfts.collection_id(alice.address, 0), contract_address(alice.address, 1)
    net.submit(collection_create(alice, "ART", "Tableaux", 0, FEE, CID))
    net.submit(contract_deploy(alice, assemble(give(2, bob.address, collection=cid)), 1, P.base_fee,
                               CID, gas=300_000))
    net.step()
    net.step()
    for nonce in (2, 3, 4):
        net.submit(nft_mint(alice, cid, alice.address, nonce, FEE, CID))
    net.step()
    net.step()
    pool = net.nodes[0].mempool
    join = lambda number, nonce, to=addr, who=alice: contract_call_nft(
        who, to, cid, number, b"", nonce, P.base_fee, CID, gas=100_000)
    with pytest.raises(MempoolError, match="unknown piece"):
        pool.add(join(9, 5))
    with pytest.raises(MempoolError, match="only the owner of a piece may join it to a call"):
        pool.add(join(1, 0, who=bob))
    with pytest.raises(MempoolError, match="no contract at this address"):
        pool.add(join(1, 5, to=b"\x33" * 32))
    pool.add(join(2, 5))
    # la pièce 2 est prise : ni donnée, ni détruite, ni jointe une seconde fois
    for tx in (join(2, 6), nft_transfer(alice, cid, 2, bob.address, 6, FEE, CID),
               nft_burn(alice, cid, 2, 6, FEE, CID)):
        with pytest.raises(MempoolError, match="already being given or destroyed"):
            pool.add(tx)
    pool.add(nft_transfer(alice, cid, 1, bob.address, 6, FEE, CID))
    with pytest.raises(MempoolError, match="already being given or destroyed"):
        pool.add(join(1, 7))                                        # et dans l'autre sens
    for n in net.nodes[1:]:
        n.mempool.add(join(2, 5))
        n.mempool.add(nft_transfer(alice, cid, 1, bob.address, 6, FEE, CID))
    net.step()
    net.step()
    assert len({n.chain.state.root() for n in net.nodes}) == 1
    st = net.nodes[-1].chain.state
    # la pièce 2 : jointe au contrat, qui l'a donnée à Bob ; la 1 : donnée à Bob ; la 3 : à Alice
    assert [get_piece(st, cid, k).owner for k in (1, 2, 3)] == [bob.address, bob.address, alice.address]
    assert all(n.chain.state.check_supply() for n in net.nodes)
    # ce que chaque nœud sait qu'une adresse a reçu : la pièce venue d'un contrat y est
    for n in net.nodes:
        assert piece_id(cid, 2) in n.chain.store.assets(bob.address, 1, 10)
        assert piece_id(cid, 2) in n.chain.store.assets(addr, 1, 10)


def test_un_bloc_avec_un_appel_a_piece_est_refuse_avant_la_regle():
    net, vkeys, (alice, bob, _), genesis = make_net(funds=500 * UNIT)
    for n in net.nodes:
        n.chain.state.activations = {**ON, CONTRACT_NFTS: NEVER}
    tx = contract_call_nft(alice, A, COLL, 1, b"", 1, P.base_fee, CID, gas=100_000)
    with pytest.raises(MempoolError, match="unknown transaction kind"):
        net.nodes[0].mempool.add(tx)
    # Un proposeur qui applique la règle trop tôt met un tel appel dans un bloc : les
    # nœuds où elle n'a pas commencé le refusent, comme ils l'ont toujours fait.
    early = Blockchain(genesis)
    early.state.activations = dict(ON)
    cid, addr = nfts.collection_id(alice.address, 0), contract_address(alice.address, 2)
    block = early.build_block(
        [collection_create(alice, "ART", "Tableaux", 0, FEE, CID),
         nft_mint(alice, cid, alice.address, 1, FEE, CID),
         contract_deploy(alice, assemble(SHOW), 2, P.base_fee, CID, gas=300_000),
         contract_call_nft(alice, addr, cid, 1, b"", 3, P.base_fee, CID, gas=100_000)],
        [], vkeys[0].address, genesis.timestamp_ms + P.block_time_ms)
    assert [tx.kind for tx in block.txs] == [10, 11, 15, CONTRACT_CALL_NFT]
    with pytest.raises(BlockError, match="unknown transaction kind"):
        net.nodes[0].chain._check_static(block)
    # Là où la règle s'applique, un autre nœud exécute le bloc jusqu'à la même racine.
    other = Blockchain(genesis)
    other.state.activations = dict(ON)
    other._check_static(block)
    other.state.snapshot()
    assert other._execute(block) == block.header.state_root
    assert get_piece(other.state, cid, 1).owner == addr


# ==================================================================== le langage
GALLERY = """
contract Galerie {
    storage wanted: u256;
    storage count: u256;
    map from: u256 => address;

    init(c: u256) { wanted = c; }

    pub nft_payable fn deposit() -> u256 {
        require(nft_in == wanted, "wrong collection");
        from[nft_number] = caller;
        count += 1;
        return nft_number;
    }

    pub fn take_back(n: u256) {
        require(from[n] == caller, "not yours");
        from[n] = address(0);
        nft_send(wanted, n, caller);
    }

    pub fn try_give(n: u256, to: address) -> bool { return nft_send(wanted, n, to); }
    pub fn plain() -> u256 { return 7; }
    pub payable fn pay() -> u256 { return value; }
    pub view fn who(n: u256) -> address { return nft_owner(wanted, n); }
    pub view fn total() -> u256 { return count; }
    receive { }
}
"""


class Box:
    def __init__(self, source: str, *args) -> None:
        self.c = compile_script(source)
        self.host = sandbox()
        self.host.fund(BOB, 100 * UNIT)
        self.host.flush()
        r = Machine(self.host).deploy(OWNER, A, self.c.init, self.c.runtime,
                                      self.c.init_args(*args), 0, 1_000_000)
        assert r.success, r
        self.host.flush()

    def call(self, fn, *args, value=0, piece=0, collection=COLL, sender=ALICE):
        data = b"" if fn is None else self.c.call_data(fn, *args)
        self.host.logs.clear()
        r = Machine(self.host).call(Message(sender, A, value, data, 1_000_000,
                                            nft=collection if piece else b"", nft_number=piece))
        if r.success:
            self.host.flush()
        return r


def reverted(r, message: str) -> bool:
    return not r.success and r.output == message.encode()


def test_une_fonction_nft_payable_recoit_la_piece_et_les_autres_la_refusent():
    box = Box(GALLERY, to_word(COLL))
    assert box.c.abi["contract_nfts"] is True and box.c.abi["call_tokens"] is False
    flags = {n: f["nft_payable"] for n, f in box.c.abi["functions"].items()}
    assert flags == {"deposit": True, "take_back": False, "try_give": False, "plain": False,
                     "pay": False, "who": False, "total": False}
    r = box.call("deposit", piece=1)
    assert r.success and to_word(r.output) == 1 and holder(box.host, 1) == A
    assert box.call("who", 1).output == A and box.call("who", 3).output == BOB
    assert box.call("who", 9).output == bytes(32)
    # les fonctions qui ne sont pas nft_payable refusent une pièce jointe : elle revient
    for fn, args in (("plain", ()), ("pay", ()), ("total", ()), ("who", (1,)), (None, ())):
        assert reverted(box.call(fn, *args, piece=2), "piece not accepted"), fn
    assert holder(box.host, 2) == ALICE
    assert to_word(box.call("plain").output) == 7                   # sans pièce : comme toujours
    assert box.call(None, value=UNIT).success                       # receive accepte des RGC
    assert reverted(box.call("deposit", value=1, piece=2), "not payable")
    assert reverted(box.call("deposit"), "wrong collection")        # sans pièce, nft_in vaut 0
    # seul celui qui l'a déposée la reprend ; un nft_send qui échoue annule tout
    assert reverted(box.call("take_back", 1, sender=BOB), "not yours")
    assert box.call("take_back", 1).success and holder(box.host, 1) == ALICE
    assert reverted(box.call("take_back", 1), "not yours")
    # employé comme valeur, nft_send répond faux sans rien annuler
    r = box.call("try_give", 3, to_word(ALICE))                     # la pièce de Bob
    assert r.success and to_word(r.output) == 0 and holder(box.host, 3) == BOB


def test_le_contrat_verifie_quelle_collection_lui_arrive():
    box = Box(GALLERY, to_word(COLL))
    other = b"\x62" * 32                                            # une autre collection
    nfts.put_collection(box.host, other, Collection(ALICE, "FAUX", "Fausse", 1, minted=1, live=1))
    nfts.put_piece(box.host, other, 1, Piece(ALICE, bytes(32), "copie"))
    box.host.flush()
    assert reverted(box.call("deposit", piece=1, collection=other), "wrong collection")
    assert get_piece(box.host, other, 1).owner == ALICE             # rendue à Alice
    assert to_word(box.call("total").output) == 0


@pytest.mark.parametrize("src, message", [
    ("contract X { pub nft_payable fn f() -> u256 { return nft_number; } }",
     "ne vérifie pas nft_in"),
    ("contract X { pub fn f() -> u256 { return nft_number; } }", "demandent une fonction"),
    ("contract X { pub view fn f() -> u256 { return nft_in; } }", "demandent une fonction"),
    ("contract X { init() { let a = nft_in; } pub nft_payable fn f() { require(nft_in == 1, \"x\"); } }",
     "init ne reçoit pas de pièce"),
    ("contract X { pub view nft_payable fn f() -> u256 { return nft_in; } }", "nft_payable et view"),
    ("contract X { nft_payable fn f() -> u256 { return nft_in; } pub fn g() -> u256 { return f(); } }",
     "seule une fonction pub"),
    ("contract X { pub fn f(nft_in: u256) { } }", "nom réservé"),
    ("contract X { pub view fn f() { nft_send(1, 1, caller); } }", "view"),
    ("contract X { pub fn f() -> address { return nft_owner(1); } }", "attend 2 argument"),
])
def test_le_compilateur_refuse_les_erreurs_de_pieces(src, message):
    with pytest.raises(ScriptError, match=message):
        compile_script(src)


def test_un_contrat_sans_piece_se_compile_comme_avant():
    """Les exemples d'avant la règle n'emploient aucune de ses instructions : leur code
    est le même, octet pour octet, et tourne sur un réseau qui ne l'a pas."""
    expected = {
        "compteur.rsc": "b0be48a65e88cac13e7dadb190a5e6dc6fcb97a1f805325f5e7ca0d7cad400ef", "coffre.rsc": "ffde1b5fc0c64799f51d0e500407338674f80bbe8f36e00a73faab9a5ec455af", "sequestre.rsc": "1188f71cb3f8ffbfd38cdcea6b720f4d0914e6ec3bb310978a5259341785ed9d",
        "multisig.rsc": "50324c642c01233c60a6b90af840e7da187733aa5f95b9ca837e987d37459f21", "vente.rsc": "56ecaa5d2af765a35face0e6930730752a8ac07a3ab88f01b78533250645f301", "pool.rsc": "ecb82a4afe92cf43653c01329dd91f4c8e2dacd6a603bef98f130549f70da88c",
    }
    for name, digest in expected.items():
        with open(os.path.join(EXAMPLES, name), encoding="utf-8") as f:
            c = compile_script(f.read())
        assert c.abi["contract_nfts"] is False, name
        assert hashlib.sha256(c.init + c.runtime).hexdigest() == digest, name


# ============================================================= le marché d'exemple
def test_le_marche_de_pieces_d_exemple_avec_de_vraies_pieces():
    seller, buyer, other = KeyPair.generate(), KeyPair.generate(), KeyPair.generate()
    st = funded_state((seller, 100 * UNIT), (buyer, 100 * UNIT), (other, 100 * UNIT))
    st.activations = dict(ON)
    _apply(st, collection_create(seller, "ART", "Tableaux", 0, FEE, CID))
    cid = nfts.collection_id(seller.address, 0)
    _apply(st, nft_mint(seller, cid, seller.address, 1, FEE, CID))
    _apply(st, nft_mint(seller, cid, seller.address, 2, FEE, CID))
    with open(os.path.join(EXAMPLES, "marche-nft.rsc"), encoding="utf-8") as f:
        c = compile_script(f.read())
    assert c.abi["contract_nfts"] is True and c.abi["functions"]["sell"]["nft_payable"] is True
    rec = _apply(st, contract_deploy(seller, c.runtime, 3, P.base_fee, CID, gas=1_500_000, init=c.init))
    assert rec.success
    market = contract_address(seller.address, 3)
    coll = int.from_bytes(cid, "big")
    nonce = {buyer.address: 0, other.address: 0, seller.address: 4}

    def call(kp, fn, *args, value=0, piece=0):
        n = nonce[kp.address]
        nonce[kp.address] += 1
        data = c.call_data(fn, *args)
        if piece:
            tx = contract_call_nft(kp, market, cid, piece, data, n, P.base_fee, CID, gas=300_000)
        else:
            tx = contract_call(kp, market, data, n, P.base_fee, CID, gas=300_000, amount=value)
        return _apply(st, tx, 5)

    owner = lambda number: get_piece(st, cid, number).owner
    price = 12 * UNIT
    rec = call(seller, "sell", 0, piece=1)
    assert not rec.success and rec.output == b"price must not be zero" and owner(1) == seller.address
    rec = call(seller, "sell", price)                               # sans pièce jointe
    assert not rec.success and rec.output == b"join the piece to sell"
    rec = call(seller, "sell", price, piece=1)
    assert rec.success and owner(1) == market
    assert rec.logs[0].topics == (c.topic("Listed"),)
    assert call(buyer, "seller_of", coll, 1).output == seller.address
    assert to_word(call(buyer, "price_of", coll, 1).output) == price
    assert call(buyer, "holder_of", coll, 1).output == market
    # pas le bon prix, pas en vente, pas le vendeur : refusé, tout est rendu
    rec = call(buyer, "buy", coll, 1, value=price - 1)
    assert not rec.success and rec.output == b"pay the exact price"
    rec = call(buyer, "buy", coll, 2, value=price)
    assert not rec.success and rec.output == b"not for sale"
    rec = call(other, "withdraw", coll, 1)
    assert not rec.success and rec.output == b"only the seller"
    assert owner(1) == market and st.get(market).balance == 0
    # l'achat : la pièce à l'acheteur, les RGC au vendeur, dans la même transaction
    before = st.get(seller.address).balance
    rec = call(buyer, "buy", coll, 1, value=price)
    assert rec.success and owner(1) == buyer.address
    assert st.get(seller.address).balance == before + price and st.get(market).balance == 0
    assert rec.piece_receivers == ((buyer.address, piece_id(cid, 1)),)
    assert rec.logs[0].topics == (c.topic("Sold"),)
    rec = call(other, "buy", coll, 1, value=price)                  # déjà vendue
    assert not rec.success and rec.output == b"not for sale"
    assert to_word(call(other, "sold").output) == 1
    # le vendeur retire de la vente une pièce invendue et la reprend
    assert call(seller, "sell", price, piece=2).success and owner(2) == market
    assert call(seller, "withdraw", coll, 2).success and owner(2) == seller.address
    rec = call(buyer, "buy", coll, 2, value=price)
    assert not rec.success and rec.output == b"not for sale"
    # l'acheteur peut revendre sa pièce plus cher : le marché sert tout le monde
    assert call(buyer, "sell", 2 * price, piece=1).success
    assert call(other, "buy", coll, 1, value=2 * price).success and owner(1) == other.address
    assert st.check_supply()


# ================================================= une demande périmée dans la file
@pytest.mark.parametrize("late", ["appel", "don", "destruction"])
def test_une_demande_sur_une_piece_partie_quitte_la_file(late):
    """Relecture du 22 décembre 2026. Un nœud a pris une demande d'Alice sur sa pièce
    (la joindre à un appel, la donner, la détruire) sans savoir qu'une autre de ses
    transactions, vue par les autres nœuds, la donnait déjà à Bob. Une fois ce don dans un
    bloc, la demande ne peut plus jamais passer : elle quitte la file, le prochain numéro
    proposé à Alice est de nouveau celui que la chaîne attend, son paiement suivant passe,
    et Bob, le nouveau propriétaire, dispose de sa pièce."""
    net, _, (alice, bob, _), _ = make_net(funds=500 * UNIT)
    cid, addr = nfts.collection_id(alice.address, 0), contract_address(alice.address, 1)
    net.submit(collection_create(alice, "ART", "Tableaux", 0, FEE, CID))
    net.submit(contract_deploy(alice, assemble(SHOW), 1, P.base_fee, CID, gas=300_000))
    net.step()
    net.submit(nft_mint(alice, cid, alice.address, 2, FEE, CID))
    net.step()
    net.step()
    first, others = net.nodes[0], net.nodes[1:]
    assert get_piece(first.chain.state, cid, 1).owner == alice.address
    # les autres nœuds : Alice donne la pièce à Bob (numéro 3)
    given = nft_transfer(alice, cid, 1, bob.address, 3, FEE, CID)
    for n in others:
        n.mempool.add(given)
    # le premier nœud, qui n'en sait rien : une autre demande d'Alice sur la même pièce (numéro 4)
    stale = {"appel": contract_call_nft(alice, addr, cid, 1, b"", 4, P.base_fee, CID, gas=100_000),
             "don": nft_transfer(alice, cid, 1, b"\x77" * 32, 4, FEE, CID),
             "destruction": nft_burn(alice, cid, 1, 4, FEE, CID)}[late]
    first.mempool.add(stale)
    assert first.mempool.pending_nonce(alice.address) == 3          # il lui manque le numéro 3
    for _ in range(6):                                              # jusqu'à ce qu'un autre nœud propose
        net.step()
        if get_piece(first.chain.state, cid, 1).owner == bob.address:
            break
    st = first.chain.state
    assert get_piece(st, cid, 1).owner == bob.address and st.committed(alice.address).nonce == 4
    # la demande périmée a quitté la file : rien n'y attend plus pour Alice
    assert alice.address not in first.mempool.by_sender
    assert stale.hash not in {tx.hash for tx in first.mempool.select(P.base_fee, 100)}
    assert first.mempool.pending_nonce(alice.address) == 4          # celui que la chaîne attend
    # son paiement suivant passe tout de suite, et le nouveau propriétaire dispose de sa pièce
    before = st.committed(bob.address).balance
    net.submit(transfer(alice, bob.address, 5 * UNIT, 4, FEE, CID))
    net.submit(nft_transfer(bob, cid, 1, alice.address, 0, FEE, CID))
    net.step()
    net.step()
    assert len({n.chain.state.root() for n in net.nodes}) == 1
    st = first.chain.state
    assert st.committed(alice.address).nonce == 5
    assert before + 5 * UNIT - FEE <= st.committed(bob.address).balance < before + 5 * UNIT   # moins ses frais
    assert get_piece(st, cid, 1).owner == alice.address


def test_une_demande_encore_valable_reste_dans_la_file():
    """Le nettoyage ne retire que ce qui ne peut plus passer : une demande sur une pièce
    qu'Alice possède toujours reste en file, même quand un bloc porte une autre de ses
    transactions ou donne une autre de ses pièces."""
    net, _, (alice, bob, _), _ = make_net(funds=500 * UNIT)
    cid = nfts.collection_id(alice.address, 0)
    net.submit(collection_create(alice, "ART", "Tableaux", 0, FEE, CID))
    net.step()
    net.submit(nft_mint(alice, cid, alice.address, 1, FEE, CID))
    net.submit(nft_mint(alice, cid, alice.address, 2, FEE, CID))
    net.step()
    net.step()
    first = net.nodes[0]
    net.submit(nft_transfer(alice, cid, 1, bob.address, 3, FEE, CID))        # la pièce 1 part
    keep = nft_transfer(alice, cid, 2, bob.address, 5, FEE, CID)             # la 2 attend le numéro 4
    net.submit(keep)
    net.step()
    net.step()
    assert get_piece(first.chain.state, cid, 1).owner == bob.address
    assert [tx.hash for _, tx in first.mempool.by_sender[alice.address].values()] == [keep.hash]
    net.submit(transfer(alice, bob.address, 1, 4, FEE, CID))                 # le numéro qui manquait
    net.step()
    net.step()
    assert get_piece(first.chain.state, cid, 2).owner == bob.address


@pytest.mark.parametrize("late", ["don", "destruction"])
def test_regle_eteinte_la_file_se_nettoie_de_la_meme_facon(late):
    """Sur un réseau sans la règle (le mainnet), les demandes ordinaires sur une pièce
    partie quittent la file de la même façon ; l'appel avec pièce y reste une transaction
    inconnue. Le nettoyage est une affaire de file, hors consensus : aucun bloc ne change."""
    net, _, (alice, bob, _), _ = make_net(funds=500 * UNIT)
    for n in net.nodes:
        n.chain.state.activations = {**{rule: NEVER for rule in RULES}, TOKENS: 0}
    cid = nfts.collection_id(alice.address, 0)
    net.submit(collection_create(alice, "ART", "Tableaux", 0, FEE, CID))
    net.step()
    net.submit(nft_mint(alice, cid, alice.address, 1, FEE, CID))
    net.step()
    net.step()
    first, others = net.nodes[0], net.nodes[1:]
    with pytest.raises(MempoolError, match="unknown transaction kind"):
        first.mempool.add(contract_call_nft(alice, A, cid, 1, b"", 2, P.base_fee, CID, gas=100_000))
    for n in others:
        n.mempool.add(nft_transfer(alice, cid, 1, bob.address, 2, FEE, CID))
    stale = nft_transfer(alice, cid, 1, b"\x77" * 32, 3, FEE, CID) if late == "don" \
        else nft_burn(alice, cid, 1, 3, FEE, CID)
    first.mempool.add(stale)
    for _ in range(6):
        net.step()
        if get_piece(first.chain.state, cid, 1).owner == bob.address:
            break
    assert get_piece(first.chain.state, cid, 1).owner == bob.address
    assert alice.address not in first.mempool.by_sender
    assert first.mempool.pending_nonce(alice.address) == 3
    assert len({n.chain.state.root() for n in net.nodes}) == 1


def test_un_remplacement_reste_permis_sur_une_demande_de_piece():
    """Remplacer sa propre demande en attente par une autre au même numéro, avec des
    frais plus élevés, reste permis : le nettoyage n'y change rien, et rien n'est
    renuméroté ni signé à la place de quiconque."""
    net, _, (alice, bob, _), _ = make_net(funds=500 * UNIT)
    cid = nfts.collection_id(alice.address, 0)
    net.submit(collection_create(alice, "ART", "Tableaux", 0, FEE, CID))
    net.step()
    net.submit(nft_mint(alice, cid, alice.address, 1, FEE, CID))
    net.step()
    net.step()
    pool = net.nodes[0].mempool
    slow = nft_transfer(alice, cid, 1, bob.address, 2, FEE, CID)
    pool.add(slow)
    with pytest.raises(MempoolError, match="a replacement must accept a higher fee"):
        pool.add(nft_burn(alice, cid, 1, 2, FEE, CID))
    better = nft_burn(alice, cid, 1, 2, 2 * FEE, CID)                # même numéro, frais plus élevés
    pool.add(better)
    assert [tx.hash for _, tx in pool.by_sender[alice.address].values()] == [better.hash]
    for n in net.nodes[1:]:
        n.mempool.add(better)
    net.step()
    net.step()
    assert get_piece(net.nodes[0].chain.state, cid, 1) is None       # détruite, comme demandé
    assert alice.address not in pool.by_sender
