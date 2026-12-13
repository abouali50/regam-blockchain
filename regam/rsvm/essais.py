"""Real test contracts on a network that has contracts: the escrow, the 2-of-3
multisignature, the token sale and the pool with a lock of docs/exemples-rsvm, written
in REGAM Script, deployed and used by real transactions, with what must succeed and
what must be refused.

    rsvm rsvm-essais --key /var/lib/regam-rsvm/faucet.json

Four new keys play the people (buyer, seller, arbiter, a payee); they are funded
from the given key, then every step is checked against the chain itself (receipts,
balances, read-only calls). Nothing here can touch a network without the CONTRACTS
rule: the first request refuses. The pool sells back through tokens joined to a call:
it is tried only where the rule CALL_TOKENS applies too, and skipped elsewhere.

Author: Aziz Mernissi
"""
from __future__ import annotations

import os
import time

from .. import UNIT
from ..crypto import KeyPair, format_address
from ..tokens import token_id
from ..transaction import (contract_call, contract_call_token, contract_deploy, token_create,
                           token_transfer, transfer)
from . import contract_address, to_word
from .charge import ChargeError, _rpc, _try_receipt, _wait
from .script import compile_script

EXAMPLES = os.path.join(os.path.dirname(__file__), "..", "..", "docs", "exemples-rsvm")


class EssaiError(ChargeError):
    pass


class _Net:
    def __init__(self, rpc: str, log) -> None:
        self.rpc, self.log = rpc, log
        status = _rpc(rpc, "/status")
        if not status.get("contracts"):
            raise EssaiError("ce réseau n'a pas activé les contrats (règle CONTRACTS)")
        self.chain_id, self.base_fee = status["chain_id"], int(status["base_fee"])
        self.call_tokens = bool(status.get("call_tokens"))     # may a call join tokens?
        self.nonces: dict[bytes, int] = {}
        self.ok = self.ko = 0

    def nonce(self, kp: KeyPair) -> int:
        if kp.address not in self.nonces:
            self.nonces[kp.address] = _rpc(self.rpc, f"/account/{format_address(kp.address)}")["pending_nonce"]
        n = self.nonces[kp.address]
        self.nonces[kp.address] = n + 1
        return n

    def token_balance(self, tid: bytes, addr: bytes) -> int:
        try:
            return int(_rpc(self.rpc, f"/token/{tid.hex()}/{format_address(addr)}")["balance"])
        except ChargeError:
            return 0

    def balance(self, addr: bytes) -> int:
        return int(_rpc(self.rpc, f"/account/{format_address(addr)}")["balance"])

    def send(self, tx) -> dict:
        _rpc(self.rpc, "/tx", {"tx": tx.encode().hex()})
        h = tx.hash.hex()
        _wait(self.rpc, f"reçu de {h[:12]}…", lambda: _try_receipt(self.rpc, h) is not None)
        return _try_receipt(self.rpc, h)

    def read(self, contract: bytes, data: bytes) -> int:
        r = _rpc(self.rpc, "/contract/call", {"to": format_address(contract), "data": data.hex()})
        if not r["success"]:
            raise EssaiError(f"lecture refusée : {r['error']}")
        return to_word(bytes.fromhex(r["output"]))

    def check(self, what: str, good: bool, detail: str = "") -> None:
        self.ok += good
        self.ko += not good
        self.log(("  OK      " if good else "  ÉCHEC   ") + what + (f" ({detail})" if detail else ""))


def _refused(rec: dict, message: str) -> bool:
    return not rec["success"] and bytes.fromhex(rec["output"] or "") == message.encode()


def _source(name: str) -> str:
    with open(os.path.join(EXAMPLES, name), encoding="utf-8") as f:
        return f.read()


def run(rpc: str, funder: KeyPair, log=print) -> dict:
    net = _Net(rpc, log)
    buyer, seller, arbiter, payee = (KeyPair.generate() for _ in range(4))
    log("Personnages (clés neuves, gardées en mémoire le temps de l'essai) :")
    for name, kp in (("acheteur", buyer), ("vendeur", seller), ("arbitre", arbiter), ("bénéficiaire", payee)):
        log(f"  {name:<13} {format_address(kp.address)}")
    for kp in (buyer, seller, arbiter):
        net.nonces[kp.address] = 0
        _rpc(rpc, "/tx", {"tx": transfer(funder, kp.address, 20 * UNIT, net.nonce(funder),
                                         2 * net.base_fee, net.chain_id).encode().hex()})
    _wait(rpc, "arrivée des 20 RGC de chaque personnage",
          lambda: all(net.balance(k.address) >= 20 * UNIT for k in (buyer, seller, arbiter)))
    log("chacun a reçu 20 RGC\n")

    # ------------------------------------------------------------------ escrow
    log("1. Séquestre (docs/exemples-rsvm/sequestre.rsc)")
    esc = compile_script(_source("sequestre.rsc"))
    n = net.nonce(funder)
    rec = net.send(contract_deploy(funder, esc.runtime, n, net.base_fee, net.chain_id, 400_000,
                                   esc.init, esc.init_args(buyer.address, seller.address,
                                                           arbiter.address)))
    escrow = contract_address(funder.address, n)
    net.check("déploiement", rec["success"], format_address(escrow))
    call = lambda kp, fn, *a, value=0: net.send(contract_call(
        kp, escrow, esc.call_data(fn, *a), net.nonce(kp), net.base_fee, net.chain_id, 200_000, value))
    net.check("le vendeur ne peut pas déposer à la place de l'acheteur",
              _refused(call(seller, "deposit", value=UNIT), "only the buyer"))
    net.check("l'acheteur dépose 5 RGC", call(buyer, "deposit", value=5 * UNIT)["success"])
    net.check("le contrat détient 5 RGC", net.balance(escrow) == 5 * UNIT)
    net.check("le vendeur ne peut pas se payer lui-même",
              _refused(call(seller, "release"), "only the buyer or the arbiter"))
    before = net.balance(seller.address)
    rec = call(buyer, "release")
    net.check("l'acheteur libère le paiement", rec["success"])
    net.check("le vendeur a reçu 5 RGC", net.balance(seller.address) - before == 5 * UNIT,
              f"+{(net.balance(seller.address) - before) / UNIT} RGC")
    net.check("l'état du séquestre est « libéré » (2)", net.read(escrow, esc.call_data("state")) == 2)
    net.check("un second règlement est refusé",
              _refused(call(arbiter, "refund"), "already settled"))
    net.check("l'événement Released est dans le reçu",
              rec["logs"] and rec["logs"][0]["topics"][0] == esc.topic("Released").hex())

    # ------------------------------------------------------------------ multisig
    log("\n2. Multisignature 2 sur 3 (docs/exemples-rsvm/multisig.rsc)")
    ms = compile_script(_source("multisig.rsc"))
    n = net.nonce(funder)
    rec = net.send(contract_deploy(funder, ms.runtime, n, net.base_fee, net.chain_id, 400_000,
                                   ms.init, ms.init_args(buyer.address, seller.address,
                                                         arbiter.address), 10 * UNIT))
    wallet = contract_address(funder.address, n)
    net.check("déploiement avec 10 RGC", rec["success"] and net.balance(wallet) == 10 * UNIT,
              format_address(wallet))
    mcall = lambda kp, fn, *a: net.send(contract_call(
        kp, wallet, ms.call_data(fn, *a), net.nonce(kp), net.base_fee, net.chain_id, 300_000))
    net.check("un non-signataire ne peut rien proposer",
              _refused(mcall(funder, "propose", payee.address, UNIT), "not a signer"))
    rec = mcall(buyer, "propose", payee.address, 3 * UNIT)
    net.check("un signataire propose de payer 3 RGC", rec["success"] and to_word(bytes.fromhex(rec["output"])) == 1)
    net.check("une seule approbation : rien n'est parti", net.balance(payee.address) == 0)
    net.check("le même signataire ne peut pas approuver deux fois",
              _refused(mcall(buyer, "approve", 1), "already approved"))
    net.check("deuxième signature : le paiement part", mcall(arbiter, "approve", 1)["success"])
    net.check("le bénéficiaire a reçu 3 RGC", net.balance(payee.address) == 3 * UNIT)
    net.check("le portefeuille garde 7 RGC", net.balance(wallet) == 7 * UNIT)
    net.check("une approbation de plus est refusée",
              _refused(mcall(seller, "approve", 1), "already executed"))

    # ------------------------------------------------------------- token sale
    log("\n3. Vente de jetons (docs/exemples-rsvm/vente.rsc)")
    vs = compile_script(_source("vente.rsc"))
    n = net.nonce(seller)
    _rpc(rpc, "/tx", {"tx": token_create(seller, 1_000, 0, "ESSAI", "Jeton d'essai", n,
                                         2 * net.base_fee, net.chain_id).encode().hex()})
    tid = token_id(seller.address, n)
    _wait(rpc, "création du jeton ESSAI", lambda: net.token_balance(tid, seller.address) == 1_000)
    net.check("le vendeur a créé 1 000 jetons ESSAI", True, tid.hex()[:16] + "…")
    price = UNIT // 10
    n = net.nonce(seller)
    rec = net.send(contract_deploy(seller, vs.runtime, n, net.base_fee, net.chain_id, 1_000_000,
                                   vs.init, vs.init_args(int.from_bytes(tid, "big"), price, 50)))
    sale = contract_address(seller.address, n)
    net.check("déploiement de la vente : 0,1 RGC l'unité, 50 au plus par acheteur", rec["success"],
              format_address(sale))
    _rpc(rpc, "/tx", {"tx": token_transfer(seller, tid, sale, 100, net.nonce(seller),
                                           2 * net.base_fee, net.chain_id).encode().hex()})
    _wait(rpc, "dépôt de 100 jetons dans la vente", lambda: net.token_balance(tid, sale) == 100)
    net.check("le vendeur a déposé 100 jetons dans le contrat", True)
    vcall = lambda kp, fn, value=0: net.send(contract_call(
        kp, sale, vs.call_data(fn), net.nonce(kp), net.base_fee, net.chain_id, 200_000, value))
    rec = vcall(buyer, "buy", 3 * UNIT)
    net.check("l'acheteur paie 3 RGC et reçoit 30 jetons",
              rec["success"] and net.token_balance(tid, buyer.address) == 30)
    net.check("au-delà de 50 par acheteur : refusé",
              _refused(vcall(buyer, "buy", 3 * UNIT), "limit per buyer reached"))
    net.check("un montant qui n'est pas un multiple du prix : refusé",
              _refused(vcall(arbiter, "buy", UNIT // 20), "pay an exact multiple of the price"))
    net.check("un autre que le vendeur ne peut pas arrêter la vente",
              _refused(vcall(arbiter, "close"), "only the seller"))
    before = net.balance(seller.address)
    net.check("le vendeur encaisse les 3 RGC", vcall(seller, "collect")["success"]
              and net.balance(seller.address) > before + 3 * UNIT - UNIT // 100)
    net.check("le vendeur arrête la vente et reprend les 70 invendus",
              vcall(seller, "close")["success"] and net.token_balance(tid, seller.address) == 970)
    net.check("après l'arrêt, plus personne ne peut acheter",
              _refused(vcall(buyer, "buy", UNIT), "sale closed"))

    # ------------------------------------------------------- pool with a lock
    log("\n4. Pool avec cadenas (docs/exemples-rsvm/pool.rsc)")
    pool = _pool(net, creator=seller, trader=buyer, stranger=arbiter) if net.call_tokens else None
    if pool is None:
        log("  sauté : ce réseau ne permet pas de joindre des jetons à un appel "
            "(règle CALL_TOKENS), et la vente au pool en a besoin")

    log(f"\nRésultat : {net.ok} vérification(s) réussie(s), {net.ko} échec(s).")
    log(f"Séquestre  : {format_address(escrow)}")
    log(f"Multisig   : {format_address(wallet)}")
    log(f"Vente      : {format_address(sale)}")
    if pool is not None:
        log(f"Pool       : {format_address(pool)}")
    return {"ok": net.ok, "ko": net.ko, "escrow": escrow, "wallet": wallet, "sale": sale,
            "pool": pool}


def _pool(net: _Net, creator: KeyPair, trader: KeyPair, stranger: KeyPair) -> bytes:
    """The pool with a lock, by real transactions: the creator locks 100 000 tokens and
    5 RGC for 30 days, the trader buys then sells back with its tokens joined to the
    call, and everything the lock must refuse is tried."""
    rpc = net.rpc
    ps = compile_script(_source("pool.rsc"))
    n = net.nonce(creator)
    _rpc(rpc, "/tx", {"tx": token_create(creator, 1_000_000, 0, "POOL", "Jeton du pool", n,
                                         2 * net.base_fee, net.chain_id).encode().hex()})
    tid = token_id(creator.address, n)
    _wait(rpc, "création du jeton POOL", lambda: net.token_balance(tid, creator.address) == 1_000_000)
    net.check("le créateur a créé 1 000 000 de jetons POOL", True, tid.hex()[:16] + "…")
    day = 86_400_000
    until = int(time.time() * 1000) + 30 * day
    n = net.nonce(creator)
    rec = net.send(contract_deploy(creator, ps.runtime, n, net.base_fee, net.chain_id, 1_500_000,
                                   ps.init, ps.init_args(int.from_bytes(tid, "big"), until)))
    pool = contract_address(creator.address, n)
    net.check("déploiement du pool, cadenas de 30 jours", rec["success"], format_address(pool))
    read = lambda fn, *a: net.read(pool, ps.call_data(fn, *a))
    call = lambda kp, fn, *a, value=0: net.send(contract_call(
        kp, pool, ps.call_data(fn, *a), net.nonce(kp), net.base_fee, net.chain_id, 300_000, value))
    join = lambda kp, fn, *a, units, value=0: net.send(contract_call_token(
        kp, pool, tid, units, ps.call_data(fn, *a), net.nonce(kp), net.base_fee, net.chain_id,
        300_000, value))
    out = lambda rec: to_word(bytes.fromhex(rec["output"]))

    _rpc(rpc, "/tx", {"tx": token_transfer(creator, tid, pool, 100_000, net.nonce(creator),
                                           2 * net.base_fee, net.chain_id).encode().hex()})
    _wait(rpc, "dépôt de 100 000 jetons dans le pool", lambda: net.token_balance(tid, pool) == 100_000)
    net.check("un autre que le créateur ne peut pas ouvrir le pool",
              _refused(call(trader, "open", 100_000, value=UNIT), "only the creator"))
    net.check("le créateur ouvre le pool : 100 000 jetons et 5 RGC",
              call(creator, "open", 100_000, value=5 * UNIT)["success"])
    net.check("le pool est ouvert et sa liquidité est sous cadenas",
              read("state") == 1 and read("locked") == 1 and read("unlock_time") == until)

    # buying
    quote = read("quote_buy", UNIT)
    rec = call(trader, "buy", quote, value=UNIT)
    net.check("l'acheteur paie 1 RGC et reçoit le nombre de jetons annoncé",
              rec["success"] and out(rec) == quote and net.token_balance(tid, trader.address) == quote,
              f"{quote} jetons")
    net.check("le même paiement achète maintenant moins : le prix a monté",
              0 < read("quote_buy", UNIT) < quote)
    net.check("un acheteur qui exige plus que le prix du moment est refusé",
              _refused(call(trader, "buy", 10 ** 9, value=UNIT),
                       "price moved: less than the minimum asked"))

    # selling, with the tokens joined to the call
    half = quote // 2
    want = read("quote_sell", half)
    before = net.balance(trader.address)
    rec = join(trader, "sell", want, units=half)
    paid = net.balance(trader.address) - before
    net.check("il revend la moitié, jetons joints à l'appel : une seule transaction",
              rec["success"] and out(rec) == want
              and net.token_balance(tid, trader.address) == quote - half, f"{want / UNIT} RGC")
    net.check("il a reçu ces RGC, moins les frais de sa transaction", want - UNIT // 100 < paid < want)
    net.check("le pool compte ce qu'il détient vraiment",
              read("rgc_reserve") == net.balance(pool)
              and read("token_reserve") == net.token_balance(tid, pool))
    net.check("vendre sans joindre de jetons est refusé",
              _refused(call(stranger, "sell", 0), "wrong token"))
    net.check("des jetons joints à un achat sont refusés et rendus",
              _refused(join(trader, "buy", 0, units=5, value=UNIT // 10), "tokens not accepted")
              and net.token_balance(tid, trader.address) == quote - half)
    net.check("une vente à un prix exigé trop haut rend les jetons au vendeur",
              _refused(join(trader, "sell", 10 ** 12, units=10),
                       "price moved: less than the minimum asked")
              and net.token_balance(tid, trader.address) == quote - half)

    # the lock
    net.check("le créateur ne peut rien retirer avant la date",
              _refused(call(creator, "withdraw"), "still locked"))
    net.check("un autre ne peut rien retirer non plus",
              _refused(call(trader, "withdraw"), "only the creator"))
    net.check("la date du cadenas ne s'avance pas",
              _refused(call(creator, "extend", until - day), "the lock can only be extended"))
    net.check("elle se repousse", call(creator, "extend", until + 30 * day)["success"]
              and read("unlock_time") == until + 30 * day and read("locked") == 1)
    return pool
