"""REGAM Script (RSVM v0.2): the language compiled to RSVM bytecode.

Each program is compiled, deployed and called on the reference machine; the last
tests run the compiled code inside real transactions of a chain.
Author: Aziz Mernissi
"""
from __future__ import annotations

import hashlib
import os

import pytest

from regam import UNIT, KeyPair
from regam.rsvm import Machine, MemoryHost, Message, contract_address, to_word
from regam.rsvm.script import ScriptError, compile_script, selector_of
from regam.transaction import contract_call, contract_deploy
from regam.upgrades import CONTRACTS, TOKENS

from test_regam import CID, P, funded_state
from test_rsvm import _apply

OWNER, ALICE, BOB, C = b"\x0a" * 32, b"\xa1" * 32, b"\xb2" * 32, b"\xcc" * 32
DAVE = b"\xdd" * 32
EXAMPLES = os.path.join(os.path.dirname(__file__), "..", "docs", "exemples-rsvm")


class Box:
    """A compiled contract deployed on a sandbox."""

    def __init__(self, source: str, *args, value: int = 0) -> None:
        self.c = compile_script(source)
        self.host = MemoryHost()
        for who in (OWNER, ALICE, BOB):
            self.host.fund(who, 1_000 * UNIT)
        self.host.flush()
        r = Machine(self.host).deploy(OWNER, C, self.c.init, self.c.runtime,
                                      self.c.init_args(*args), value, 1_000_000)
        assert r.success, r
        self.host.flush()

    def call(self, fn: str | None, *args, sender: bytes = ALICE, value: int = 0, data=None):
        if data is None:
            data = b"" if fn is None else self.c.call_data(fn, *args)
        self.host.logs.clear()
        r = Machine(self.host).call(Message(sender, C, value, data, 1_000_000))
        if r.success:
            self.host.flush()
        return r

    def get(self, fn: str, *args, **kw) -> int:
        r = self.call(fn, *args, **kw)
        assert r.success, r
        return to_word(r.output)


def reverted(r, message: str) -> bool:
    return not r.success and r.output == message.encode()


COUNTER = """
contract Compteur {
    storage count: u256;
    event Incremented(by: address, count: u256);

    pub fn increment() -> u256 {
        count += 1;
        emit Incremented(caller, count);
        return count;
    }

    pub fn add(n: u256) -> u256 {
        count = count + n;
        return count;
    }

    pub view fn get() -> u256 { return count; }
}
"""


def test_un_compteur_compile_se_deploie_et_compte():
    box = Box(COUNTER)
    assert box.get("increment") == 1
    assert box.get("increment") == 2
    log = box.host.logs[0] if box.host.logs else None
    assert box.get("get") == 2
    box.call("increment")
    log = box.host.logs[-1]
    assert log.topics == (box.c.topic("Incremented"),)
    assert log.data == ALICE + (3).to_bytes(32, "big")
    assert box.c.topic("Incremented") == hashlib.blake2b(b"Incremented(address,u256)",
                                                        digest_size=32).digest()
    assert box.get("add", 10) == 13


def test_le_selecteur_est_le_blake2b_de_la_signature():
    c = compile_script(COUNTER)
    assert c.abi["functions"]["add"]["selector"] == f"{selector_of('add(u256)'):08x}"
    assert selector_of("add(u256)") == int.from_bytes(
        hashlib.blake2b(b"add(u256)", digest_size=32).digest()[:4], "big")
    assert c.call_data("add", 5) == bytes.fromhex(c.abi["functions"]["add"]["selector"]) \
        + (5).to_bytes(32, "big")


def test_appels_refuses_par_le_repartiteur():
    box = Box(COUNTER)
    assert reverted(box.call(None, data=b"\x01\x02\x03\x04"), "unknown function")
    assert reverted(box.call(None, data=b"\x01"), "unknown function")
    assert reverted(box.call(None), "no receive")                      # pas de receive
    assert reverted(box.call("increment", value=1), "not payable")     # REGAM refusés
    good = box.c.call_data("add", 1)
    assert reverted(box.call(None, data=good[:-1]), "bad arguments")
    assert reverted(box.call(None, data=good + b"\x00"), "bad arguments")
    assert box.get("get") == 0                                          # rien n'a changé


def _coffre() -> str:
    with open(os.path.join(EXAMPLES, "coffre.rsc"), encoding="utf-8") as f:
        return f.read()


def test_le_coffre_d_exemple_depot_retrait_et_refus():
    box = Box(_coffre(), OWNER)
    assert box.call(None, sender=ALICE, value=5 * UNIT).success           # dépôt par receive
    assert box.call(None, sender=BOB, value=2 * UNIT).success
    assert box.get("deposited", ALICE) == 5 * UNIT
    assert box.get("deposited", BOB) == 2 * UNIT
    assert box.get("stats") == 7 * UNIT
    assert box.host.balance(C) == 7 * UNIT
    assert reverted(box.call("withdraw", UNIT, sender=ALICE), "not owner")
    assert reverted(box.call("withdraw", 8 * UNIT, sender=OWNER), "not enough")
    before = box.host.balance(OWNER)
    assert box.call("withdraw", 3 * UNIT, sender=OWNER).success
    assert box.host.balance(OWNER) == before + 3 * UNIT
    assert box.host.balance(C) == 4 * UNIT
    assert box.host.logs[-1].topics == (box.c.topic("Withdraw"),)


def test_l_arithmetique_est_verifiee():
    src = """
    contract Calcul {
        pub fn add(a: u256, b: u256) -> u256 { return a + b; }
        pub fn sub(a: u256, b: u256) -> u256 { return a - b; }
        pub fn mul(a: u256, b: u256) -> u256 { return a * b; }
        pub fn div(a: u256, b: u256) -> u256 { return a / b; }
        pub fn rem(a: u256, b: u256) -> u256 { return a % b; }
    }"""
    box = Box(src)
    top = (1 << 256) - 1
    assert box.get("add", 2, 3) == 5 and box.get("sub", 9, 4) == 5
    assert box.get("mul", 6, 7) == 42 and box.get("div", 42, 5) == 8 and box.get("rem", 42, 5) == 2
    assert box.get("mul", 0, top) == 0 and box.get("mul", top, 1) == top
    assert box.get("add", top, 0) == top and box.get("sub", 5, 5) == 0
    assert reverted(box.call("add", top, 1), "overflow")
    assert reverted(box.call("sub", 4, 5), "overflow")
    assert reverted(box.call("mul", 1 << 128, 1 << 128), "overflow")
    assert reverted(box.call("div", 1, 0), "division by zero")
    assert reverted(box.call("rem", 1, 0), "division by zero")


def test_controle_de_flux_fonctions_internes_et_maps_a_deux_cles():
    src = """
    contract Divers {
        map allowance: (address, address) => u256;
        const LIMIT: u256 = 100;

        fn square(x: u256) -> u256 { return x * x; }

        fn clamp(x: u256) -> u256 {
            if x > LIMIT { return LIMIT; } else if x == 0 { return 1; }
            return x;
        }

        pub fn sum_squares(n: u256) -> u256 {
            let total = 0;
            let i: u256 = 1;
            while i <= n {
                total += square(i);
                i += 1;
            }
            return total;
        }

        pub fn clamped(x: u256) -> u256 { return clamp(x); }

        pub fn approve(spender: address, amount: u256) {
            allowance[caller, spender] = amount;
        }

        pub view fn allowed(owner: address, spender: address) -> u256 {
            return allowance[owner, spender];
        }

        pub view fn both(a: bool, b: bool) -> bool { return a && b || !a && !b; }

        pub view fn h(a: u256, b: address) -> u256 { return hash(a, b); }

        pub view fn rgc() -> u256 { return 5 rgc; }
    }"""
    box = Box(src)
    assert box.get("sum_squares", 4) == 1 + 4 + 9 + 16
    assert box.get("clamped", 500) == 100 and box.get("clamped", 0) == 1 and box.get("clamped", 7) == 7
    box.call("approve", BOB, 42, sender=ALICE)
    assert box.get("allowed", ALICE, BOB) == 42 and box.get("allowed", BOB, ALICE) == 0
    assert box.get("both", True, True) == 1 and box.get("both", False, False) == 1
    assert box.get("both", True, False) == 0
    # un bool autre que 0 ou 1 est refusé
    data = box.c.call_data("both", True, True)[:-1] + b"\x02"
    assert reverted(box.call(None, data=data), "bad arguments")
    want = hashlib.blake2b((7).to_bytes(32, "big") + BOB, digest_size=32).digest()
    assert box.get("h", 7, BOB) == int.from_bytes(want, "big")
    assert box.get("rgc") == 5 * UNIT


def test_un_appel_court_circuite_ne_s_execute_pas():
    src = """
    contract Court {
        storage n: u256;
        fn bump() -> bool { n += 1; return true; }
        pub fn f(a: bool) -> u256 {
            if a || bump() { }
            if a && bump() { }
            return n;
        }
    }"""
    box = Box(src)
    assert box.get("f", True) == 1         # || n'appelle pas bump, && l'appelle
    assert box.get("f", False) == 2        # || l'appelle, && non


def test_payable_et_transfert_qui_echoue():
    src = """
    contract Caisse {
        pub payable fn pay() -> u256 { return value; }
        pub fn give(to: address, amount: u256) { transfer(to, amount); }
        pub fn try_give(to: address, amount: u256) -> bool { return transfer(to, amount); }
    }"""
    box = Box(src, value=0)
    assert box.get("pay", value=3 * UNIT) == 3 * UNIT
    assert reverted(box.call("give", BOB, 10 * UNIT), "transfer failed")   # solde trop petit
    assert box.get("try_give", BOB, 10 * UNIT) == 0                        # l'expression rend faux
    assert box.call("give", BOB, UNIT).success
    assert box.host.balance(C) == 2 * UNIT


@pytest.mark.parametrize("src, message", [
    ("contract X { pub fn f() -> u256 { return true; } }", "renvoie u256"),
    ("contract X { storage a: u256; pub view fn f() { a = 1; } }", "view ne peut pas"),
    ("contract X { pub fn f() -> u256 { if true { return 1; } } }", "tous ses chemins"),
    ("contract X { fn a() { b(); } fn b() { a(); } pub fn f() { a(); } }", "récursif"),
    ("contract X { pub fn f() -> u256 { return y; } }", "nom inconnu"),
    ("contract X { pub fn f(a: address) -> u256 { return a + 1; } }", "s'applique à des u256"),
    ("contract X { pub fn f() { 1; } }", "ne fait rien"),
    ("contract X { pub fn f() { emit E(1); } }", "événement inconnu"),
    ("contract X { fn f() { } }", "ni fonction pub"),
    ("contract X { pub fn f() -> u256 { return -1; } }", "pas de nombres négatifs"),
    ("contract X { pub fn f() -> u256 { return 1 } }", "« ; » attendu"),
    ("contract X { map m: address => u256; pub fn f() -> u256 { return m[1]; } }", "clé"),
    ("contract X { pub view fn f(a: address) { transfer(a, 1); } }", "view ne peut pas"),
    ("contract X { pub fn f(value: u256) { } }", "nom réservé"),
])
def test_le_compilateur_refuse_avec_la_ligne(src, message):
    with pytest.raises(ScriptError, match=message):
        compile_script(src)


def test_l_erreur_donne_la_ligne_et_la_colonne():
    with pytest.raises(ScriptError) as e:
        compile_script("contract X {\n  pub fn f() -> u256 {\n    return z;\n  }\n}")
    assert e.value.line == 3 and "ligne 3" in str(e.value)


def test_les_exemples_compilent_dans_la_limite_d_une_transaction_v0():
    from regam.rsvm import MAX_DEPLOYABLE_CODE_V0
    names = [n for n in os.listdir(EXAMPLES) if n.endswith(".rsc")]
    assert {"compteur.rsc", "coffre.rsc", "sequestre.rsc", "multisig.rsc", "vente.rsc"} <= set(names)
    for n in names:
        with open(os.path.join(EXAMPLES, n), encoding="utf-8") as f:
            c = compile_script(f.read())
        assert 0 < len(c.runtime) <= MAX_DEPLOYABLE_CODE_V0, n


def test_le_sequestre_d_exemple():
    with open(os.path.join(EXAMPLES, "sequestre.rsc"), encoding="utf-8") as f:
        src = f.read()
    box = Box(src, ALICE, BOB, OWNER)                  # acheteur, vendeur, arbitre
    assert reverted(box.call("deposit", sender=BOB, value=UNIT), "only the buyer")
    assert box.call("deposit", sender=ALICE, value=4 * UNIT).success
    assert reverted(box.call("release", sender=BOB), "only the buyer or the arbiter")
    seller = box.host.balance(BOB)
    assert box.call("release", sender=ALICE).success
    assert box.host.balance(BOB) == seller + 4 * UNIT
    assert reverted(box.call("refund", sender=OWNER), "already settled")
    # un second séquestre, remboursé par l'arbitre
    box2 = Box(src, ALICE, BOB, OWNER)
    box2.call("deposit", sender=ALICE, value=2 * UNIT)
    buyer = box2.host.balance(ALICE)
    assert box2.call("refund", sender=OWNER).success
    assert box2.host.balance(ALICE) == buyer + 2 * UNIT
    assert box2.get("state") == 3


def test_la_multisignature_d_exemple():
    with open(os.path.join(EXAMPLES, "multisig.rsc"), encoding="utf-8") as f:
        src = f.read()
    box = Box(src, OWNER, ALICE, BOB, value=10 * UNIT)          # 2 signatures sur 3
    assert box.get("propose", DAVE, 3 * UNIT, sender=ALICE) == 1
    assert reverted(box.call("propose", DAVE, UNIT, sender=DAVE), "not a signer")
    assert box.get("approvals", 1) == 1
    assert reverted(box.call("approve", 1, sender=ALICE), "already approved")
    assert box.host.balance(DAVE) == 0
    assert box.call("approve", 1, sender=BOB).success           # 2e signature : paiement
    assert box.host.balance(DAVE) == 3 * UNIT
    assert reverted(box.call("approve", 1, sender=OWNER), "already executed")
    assert box.host.balance(DAVE) == 3 * UNIT


def test_un_contrat_compile_dans_de_vraies_transactions():
    """Le code compilé se déploie et s'appelle par des transactions de la chaîne."""
    alice = KeyPair.generate()
    st = funded_state((alice, 100 * UNIT))
    st.activations = {TOKENS: 0, CONTRACTS: 0}
    c = compile_script(COUNTER)
    rec = _apply(st, contract_deploy(alice, c.runtime, 0, P.base_fee, CID, gas=300_000))
    assert rec.success
    addr = contract_address(alice.address, 0)
    rec = _apply(st, contract_call(alice, addr, c.call_data("add", 41), 1, P.base_fee, CID,
                                   gas=100_000), height=2)
    assert rec.success and to_word(rec.output) == 41
    rec = _apply(st, contract_call(alice, addr, c.call_data("increment"), 2, P.base_fee, CID,
                                   gas=100_000), height=3)
    assert rec.success and to_word(rec.output) == 42
    assert rec.logs[0].topics == (c.topic("Incremented"),)


def test_la_ligne_de_commande_lit_des_valeurs_lisibles(tmp_path, capsys):
    from regam.__main__ import _script_values, script_compile
    from regam.crypto import format_address
    params = [("to", "address"), ("ok", "bool"), ("sum", "u256"), ("n", "u256")]
    vals = _script_values(params, f"{format_address(BOB)} true 1,5rgc 0x10", "f")
    assert vals == [BOB, True, 1_500_000_000, 16]
    with pytest.raises(SystemExit, match="attend 4 valeur"):
        _script_values(params, "1 2", "f")
    with pytest.raises(SystemExit, match="valeur refusée"):
        _script_values(params, f"{format_address(BOB)} oui 1 2", "f")
    script_compile(os.path.join(EXAMPLES, "sequestre.rsc"), str(tmp_path))
    out = capsys.readouterr().out
    assert "contrat Sequestre" in out and "release()" in out
    assert (tmp_path / "Sequestre.bin").exists() and (tmp_path / "Sequestre.abi.json").exists()


def test_la_vente_de_jetons_d_exemple_avec_de_vrais_jetons_natifs():
    from regam.tokens import balance_of, token_id
    from regam.transaction import token_create, token_transfer
    from test_regam import FEE
    seller, buyer, other = KeyPair.generate(), KeyPair.generate(), KeyPair.generate()
    st = funded_state((seller, 100 * UNIT), (buyer, 100 * UNIT), (other, 100 * UNIT))
    st.activations = {TOKENS: 0, CONTRACTS: 0}
    _apply(st, token_create(seller, 1_000, 0, "VNT", "Jeton en vente", 0, FEE, CID))
    tid = token_id(seller.address, 0)
    with open(os.path.join(EXAMPLES, "vente.rsc"), encoding="utf-8") as f:
        c = compile_script(f.read())
    price = UNIT // 10                                   # 0,1 RGC l'unité
    rec = _apply(st, contract_deploy(seller, c.runtime, 1, P.base_fee, CID, gas=1_000_000, init=c.init,
                                     args=c.init_args(int.from_bytes(tid, "big"), price, 50)))
    assert rec.success
    sale = contract_address(seller.address, 1)
    _apply(st, token_transfer(seller, tid, sale, 100, 2, FEE, CID))
    nonce = {buyer.address: 0, other.address: 0, seller.address: 3}

    def call(kp, fn, value=0, height=5):
        n = nonce[kp.address]
        nonce[kp.address] += 1
        return _apply(st, contract_call(kp, sale, c.call_data(fn), n, P.base_fee, CID,
                                        gas=200_000, amount=value), height)

    rec = call(buyer, "buy", 3 * UNIT)                   # 3 RGC -> 30 unités
    assert rec.success and to_word(rec.output) == 30
    assert balance_of(st, tid, buyer.address) == 30 and balance_of(st, tid, sale) == 70
    assert st.get(sale).balance == 3 * UNIT
    assert rec.logs[0].topics == (c.topic("Bought"),)
    rec = call(buyer, "buy", 3 * UNIT)                   # 30 de plus dépasserait 50 par acheteur
    assert not rec.success and rec.output == b"limit per buyer reached"
    rec = call(other, "buy", UNIT // 20)                 # 0,05 RGC : pas un multiple du prix
    assert not rec.success and rec.output == b"pay an exact multiple of the price"
    assert st.get(sale).balance == 3 * UNIT              # REGAM des achats refusés rendus
    rec = call(other, "close")
    assert not rec.success and rec.output == b"only the seller"
    before = st.get(seller.address).balance
    assert call(seller, "collect").success
    assert st.get(seller.address).balance > before + 3 * UNIT - UNIT // 100
    assert call(seller, "close").success
    assert balance_of(st, tid, seller.address) == 1_000 - 30 and balance_of(st, tid, sale) == 0
    rec = call(other, "buy", UNIT)
    assert not rec.success and rec.output == b"sale closed"
