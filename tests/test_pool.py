"""Le pool avec cadenas (docs/exemples-rsvm/pool.rsc) : un jeton natif contre des RGC,
liquidité bloquée jusqu'à une date.

Tout passe par de vraies transactions de la chaîne : un vrai jeton natif, un vrai
déploiement, de vrais appels. Le temps du bloc est avancé à la main pour franchir la
fin du cadenas.
Author: Aziz Mernissi
"""
from __future__ import annotations

import os
import random

from regam import UNIT, KeyPair
from regam.crypto import ZERO_ADDR
from regam.rsvm import MAX_DEPLOYABLE_CODE_V0, Machine, Message, contract_address, to_word
from regam.rsvm.contracts import GAS_PRICE
from regam.rsvm.host import StateHost
from regam.rsvm.script import compile_script
from regam.tokens import balance_of, token_id
from regam.transaction import (contract_call, contract_deploy, token_create, token_transfer,
                               transfer)
from regam.upgrades import CONTRACTS, TOKENS

from test_regam import CID, FEE, P, funded_state
from test_rsvm import _apply

SOURCE = os.path.join(os.path.dirname(__file__), "..", "docs", "exemples-rsvm", "pool.rsc")
DAY = 86_400_000                    # un jour, en millisecondes
T0 = 1_800_000_000_000              # l'heure du bloc au début de chaque essai (ms)
LOCK = T0 + 30 * DAY                # fin du cadenas : 30 jours plus tard
SUPPLY = 1_000_000                  # quantité du jeton d'essai
CREATED, OPEN, CLOSED = 0, 1, 2


def model_out(reserve_rgc: int, reserve_token: int, paid: int) -> int:
    """La règle du contrat, récrite en Python : frais arrondis vers le haut, jetons
    arrondis vers le bas."""
    fee = (paid * 30 + 9_999) // 10_000
    net = paid - fee
    return reserve_token * net // (reserve_rgc + net)


class Pool:
    """Un jeton neuf et son pool déployé, sur un état de chaîne neuf."""

    def __init__(self, until: int = LOCK, deploy: bool = True) -> None:
        with open(SOURCE, encoding="utf-8") as f:
            self.c = compile_script(f.read())
        self.creator, self.alice, self.bob = (KeyPair.generate() for _ in range(3))
        self.st = funded_state((self.creator, 10_000 * UNIT), (self.alice, 10_000 * UNIT),
                               (self.bob, 10_000 * UNIT))
        self.st.activations = {TOKENS: 0, CONTRACTS: 0}
        self.st.block_timestamp_ms = T0
        self.nonces: dict[bytes, int] = {}
        self.height = 1
        _apply(self.st, token_create(self.creator, SUPPLY, 0, "POOL", "Jeton du pool",
                                     self.nonce(self.creator), FEE, CID))
        self.tid = token_id(self.creator.address, 0)
        self.addr = b""
        if deploy:
            assert self.deploy(until).success

    # ------------------------------------------------------------- transactions
    def nonce(self, kp: KeyPair) -> int:
        n = self.nonces.get(kp.address, 0)
        self.nonces[kp.address] = n + 1
        return n

    def deploy(self, until: int, who: KeyPair | None = None):
        who = who or self.creator
        n = self.nonce(who)
        rec = _apply(self.st, contract_deploy(
            who, self.c.runtime, n, P.base_fee, CID, gas=1_500_000, init=self.c.init,
            args=self.c.init_args(int.from_bytes(self.tid, "big"), until)))
        self.addr = contract_address(who.address, n)
        return rec

    def call(self, kp: KeyPair, fn: str, *args, value: int = 0):
        self.height += 1
        return _apply(self.st, contract_call(kp, self.addr, self.c.call_data(fn, *args),
                                             self.nonce(kp), P.base_fee, CID, gas=300_000,
                                             amount=value), self.height)

    def send_tokens(self, kp: KeyPair, to: bytes, amount: int) -> None:
        _apply(self.st, token_transfer(kp, self.tid, to, amount, self.nonce(kp), FEE, CID))

    def open(self, tokens: int = 100_000, rgc: int = 1_000 * UNIT):
        """Le créateur envoie `tokens` jetons au pool puis l'ouvre avec `rgc` RGC."""
        self.send_tokens(self.creator, self.addr, tokens)
        rec = self.call(self.creator, "open", tokens, value=rgc)
        assert rec.success, rec.output
        return rec

    # ------------------------------------------------------------------ lectures
    def read(self, fn: str, *args) -> int:
        """Une lecture, sans transaction : rien n'est écrit, rien n'est payé."""
        host = StateHost(self.st, self.height + 1, self.st.block_timestamp_ms, ZERO_ADDR)
        r = Machine(host).call(Message(ZERO_ADDR, self.addr, 0, self.c.call_data(fn, *args),
                                       1_000_000))
        assert r.success, r
        return to_word(r.output)

    def tokens(self, who) -> int:
        return balance_of(self.st, self.tid, who if isinstance(who, bytes) else who.address)

    def rgc(self, who) -> int:
        return self.st.get(who if isinstance(who, bytes) else who.address).balance

    def at(self, timestamp_ms: int) -> None:
        self.st.block_timestamp_ms = timestamp_ms


def refused(rec, message: str) -> bool:
    return not rec.success and rec.output == message.encode()


def charged(rec) -> int:
    """Ce qu'une transaction de contrat coûte à celui qui l'envoie, en plus du montant."""
    return P.base_fee + rec.gas_used * GAS_PRICE


# ====================================================================== ouverture
def test_le_contrat_tient_dans_une_transaction_de_deploiement():
    with open(SOURCE, encoding="utf-8") as f:
        c = compile_script(f.read())
    assert 0 < len(c.runtime) <= MAX_DEPLOYABLE_CODE_V0
    public = {n for n, f in c.abi["functions"].items()}
    assert {"open", "buy", "extend", "withdraw", "cancel", "recover", "quote_buy"} <= public
    assert "sell" not in public                       # pas de vente tant qu'elle n'est pas sûre


def test_un_cadenas_deja_passe_est_refuse_au_deploiement():
    p = Pool(deploy=False)
    assert refused(p.deploy(T0), "the lock must end in the future")
    assert refused(p.deploy(T0 - DAY), "the lock must end in the future")
    assert p.deploy(T0 + 1).success


def test_seul_le_createur_ouvre_le_pool_et_une_seule_fois():
    p = Pool()
    assert p.read("state") == CREATED and p.read("locked") == 0
    assert p.read("owner") == int.from_bytes(p.creator.address, "big")
    assert p.read("token_id") == int.from_bytes(p.tid, "big")
    assert p.read("unlock_time") == LOCK and p.read("open_time") == 0
    # rien n'est encore dans le contrat
    assert refused(p.call(p.creator, "open", 100_000, value=1_000 * UNIT),
                   "send the tokens to the pool first")
    p.send_tokens(p.creator, p.addr, 100_000)
    assert refused(p.call(p.alice, "open", 100_000, value=1_000 * UNIT), "only the creator")
    assert refused(p.call(p.creator, "open", 100_001, value=1_000 * UNIT),
                   "send the tokens to the pool first")
    assert refused(p.call(p.creator, "open", 999, value=1_000 * UNIT), "not enough tokens")
    assert refused(p.call(p.creator, "open", 100_000, value=999), "not enough RGC")
    assert refused(p.call(p.creator, "open", 100_000), "not enough RGC")
    assert p.rgc(p.addr) == 0                          # les RGC des appels refusés sont rendus
    rec = p.call(p.creator, "open", 100_000, value=1_000 * UNIT)
    assert rec.success
    assert rec.logs[0].topics == (p.c.topic("Opened"),)
    assert rec.logs[0].data == b"".join(x.to_bytes(32, "big")
                                        for x in (100_000, 1_000 * UNIT, LOCK))
    assert p.read("state") == OPEN and p.read("locked") == 1 and p.read("open_time") == T0
    assert p.read("token_reserve") == 100_000 and p.read("rgc_reserve") == 1_000 * UNIT
    assert p.tokens(p.addr) == 100_000 and p.rgc(p.addr) == 1_000 * UNIT
    assert refused(p.call(p.creator, "open", 100_000, value=1_000 * UNIT), "already opened")
    assert refused(p.call(p.creator, "cancel"), "already opened")


def test_des_jetons_envoyes_par_un_autre_ne_changent_pas_le_premier_prix():
    p = Pool()
    p.send_tokens(p.creator, p.bob.address, 50_000)
    p.send_tokens(p.bob, p.addr, 50_000)               # Bob pousse des jetons avant l'ouverture
    p.open(tokens=100_000, rgc=1_000 * UNIT)
    assert p.tokens(p.addr) == 150_000                 # ils sont là...
    assert p.read("token_reserve") == 100_000          # ...mais ne comptent pas dans le prix
    assert p.read("quote_buy", 10 * UNIT) == model_out(1_000 * UNIT, 100_000, 10 * UNIT)


def test_le_createur_peut_renoncer_avant_l_ouverture():
    p = Pool()
    p.send_tokens(p.creator, p.addr, 100_000)
    assert refused(p.call(p.alice, "cancel"), "only the creator")
    rec = p.call(p.creator, "cancel")
    assert rec.success and rec.logs[0].topics == (p.c.topic("Cancelled"),)
    assert p.tokens(p.creator) == SUPPLY and p.tokens(p.addr) == 0
    assert p.read("state") == CLOSED
    p.send_tokens(p.creator, p.addr, 100_000)
    assert refused(p.call(p.creator, "open", 100_000, value=1_000 * UNIT), "already opened")
    assert refused(p.call(p.alice, "buy", 0, value=UNIT), "pool not open")
    assert p.call(p.creator, "recover").success        # rien ne reste coincé
    assert p.tokens(p.creator) == SUPPLY


# ========================================================================== achat
def test_un_achat_suit_le_produit_constant_et_fait_monter_le_prix():
    p = Pool()
    assert refused(p.call(p.alice, "buy", 0, value=10 * UNIT), "pool not open")
    assert p.read("quote_buy", 10 * UNIT) == 0         # pas encore ouvert : rien à acheter
    p.open(tokens=100_000, rgc=1_000 * UNIT)
    want = model_out(1_000 * UNIT, 100_000, 10 * UNIT)
    assert want == 987                                 # 10 RGC : un peu moins de 1 000 jetons
    assert p.read("quote_buy", 10 * UNIT) == want
    before = p.rgc(p.alice)
    rec = p.call(p.alice, "buy", want, value=10 * UNIT)
    assert rec.success and to_word(rec.output) == want
    assert rec.logs[0].topics == (p.c.topic("Bought"),)
    assert rec.logs[0].data == p.alice.address + (10 * UNIT).to_bytes(32, "big") \
        + want.to_bytes(32, "big")
    assert p.tokens(p.alice) == want and p.tokens(p.addr) == 100_000 - want
    assert p.rgc(p.alice) == before - 10 * UNIT - charged(rec)
    assert p.rgc(p.addr) == 1_010 * UNIT
    assert p.read("rgc_reserve") == 1_010 * UNIT and p.read("token_reserve") == 100_000 - want
    assert p.read("trade_count") == 1 and p.read("total_paid") == 10 * UNIT
    # le même paiement achète maintenant moins de jetons : le prix a monté
    again = p.read("quote_buy", 10 * UNIT)
    assert 0 < again < want
    assert again == model_out(1_010 * UNIT, 100_000 - want, 10 * UNIT)
    # le produit des deux réserves n'a pas baissé
    assert 1_010 * UNIT * (100_000 - want) >= 1_000 * UNIT * 100_000


def test_le_minimum_demande_protege_l_acheteur():
    p = Pool()
    p.open(tokens=100_000, rgc=1_000 * UNIT)
    quote = p.read("quote_buy", 10 * UNIT)
    assert p.call(p.bob, "buy", 0, value=100 * UNIT).success       # Bob passe avant Alice
    before = p.rgc(p.alice)
    rec = p.call(p.alice, "buy", quote, value=10 * UNIT)
    assert refused(rec, "price moved: less than the minimum asked")
    assert p.tokens(p.alice) == 0
    assert p.rgc(p.alice) == before - charged(rec)                 # ses 10 RGC sont rendus
    assert p.rgc(p.addr) == 1_100 * UNIT
    assert p.call(p.alice, "buy", p.read("quote_buy", 10 * UNIT), value=10 * UNIT).success


def test_les_montants_trop_petits_sont_refuses():
    p = Pool()
    p.open(tokens=100_000, rgc=1_000 * UNIT)
    assert refused(p.call(p.alice, "buy", 0), "amount too small")           # rien joint
    assert refused(p.call(p.alice, "buy", 0, value=1), "amount too small")  # tout part en frais
    assert refused(p.call(p.alice, "buy", 0, value=UNIT // 1_000), "amount too small")
    assert p.rgc(p.addr) == 1_000 * UNIT and p.tokens(p.addr) == 100_000
    assert p.read("trade_count") == 0


def test_les_frais_sont_arrondis_vers_le_haut_personne_n_achete_sans_frais():
    p = Pool()
    p.open(tokens=400_000, rgc=1_000)                  # très peu de RGC : chaque unité compte
    # 1 unité payée : elle part entière en frais, rien à recevoir
    assert p.read("quote_buy", 1) == 0
    assert refused(p.call(p.alice, "buy", 0, value=1), "amount too small")
    # 2 unités payées : 1 de frais, 1 qui achète
    assert p.read("quote_buy", 2) == 400_000 * 1 // 1_001 == 399
    rec = p.call(p.alice, "buy", 0, value=2)
    assert rec.success and to_word(rec.output) == 399
    assert 1_002 * (400_000 - 399) >= 1_000 * 400_000


def test_le_pool_ne_se_vide_jamais_et_reste_exact_sur_un_grand_nombre_d_achats():
    """Chaque achat du contrat est comparé à la règle récrite en Python ; les comptes
    du contrat restent égaux à ce qu'il détient vraiment, et le produit des réserves
    ne baisse jamais."""
    rng = random.Random(212)
    p = Pool()
    p.open(tokens=400_000, rgc=500 * UNIT)
    reserve_rgc, reserve_token = 500 * UNIT, 400_000
    buyers = [p.alice, p.bob]
    held = {k.address: 0 for k in buyers}
    done = 0
    for i in range(80):
        kp = buyers[i % 2]
        paid = rng.choice([rng.randrange(1, 50), rng.randrange(UNIT // 100, UNIT),
                           rng.randrange(UNIT, 60 * UNIT)])
        want = model_out(reserve_rgc, reserve_token, paid)
        assert p.read("quote_buy", paid) == want
        rec = p.call(kp, "buy", 0, value=paid)
        if want == 0:
            assert refused(rec, "amount too small")
            continue
        assert rec.success and to_word(rec.output) == want
        k = reserve_rgc * reserve_token
        reserve_rgc, reserve_token = reserve_rgc + paid, reserve_token - want
        held[kp.address] += want
        done += 1
        assert reserve_rgc * reserve_token >= k
        assert reserve_token >= 1
        assert p.read("rgc_reserve") == reserve_rgc == p.rgc(p.addr)
        assert p.read("token_reserve") == reserve_token == p.tokens(p.addr)
    assert done > 40
    assert p.read("trade_count") == done
    assert p.tokens(p.alice) == held[p.alice.address] and p.tokens(p.bob) == held[p.bob.address]
    assert p.tokens(p.creator) + p.tokens(p.addr) + p.tokens(p.alice) + p.tokens(p.bob) == SUPPLY


def test_envoyer_des_jetons_ou_des_rgc_au_pool_ne_change_pas_le_prix():
    p = Pool()
    p.open(tokens=100_000, rgc=1_000 * UNIT)
    quote = p.read("quote_buy", 10 * UNIT)
    p.send_tokens(p.creator, p.addr, 200_000)          # des jetons en plus, hors du prix
    _apply(p.st, transfer(p.bob, p.addr, 500 * UNIT, p.nonce(p.bob), FEE, CID))
    assert p.tokens(p.addr) == 300_000 and p.rgc(p.addr) == 1_500 * UNIT
    assert p.read("quote_buy", 10 * UNIT) == quote
    assert p.read("token_reserve") == 100_000 and p.read("rgc_reserve") == 1_000 * UNIT
    # un appel sans fonction, avec des RGC, est refusé : le contrat n'a pas de receive
    p.height += 1
    rec = _apply(p.st, contract_call(p.bob, p.addr, b"", p.nonce(p.bob), P.base_fee, CID,
                                     gas=100_000, amount=UNIT), p.height)
    assert refused(rec, "no receive")


# ======================================================================== cadenas
def test_avant_la_date_personne_ne_retire_rien():
    p = Pool()
    p.open(tokens=100_000, rgc=1_000 * UNIT)
    assert p.call(p.alice, "buy", 0, value=50 * UNIT).success
    for when in (T0, T0 + 29 * DAY, LOCK - 1):
        p.at(when)
        assert p.read("locked") == 1
        assert refused(p.call(p.creator, "withdraw"), "still locked")
        assert refused(p.call(p.alice, "withdraw"), "only the creator")
        assert refused(p.call(p.creator, "recover"), "pool not closed")
        assert refused(p.call(p.creator, "cancel"), "already opened")
    assert p.rgc(p.addr) == 1_050 * UNIT


def test_apres_la_date_les_achats_s_arretent_et_le_createur_reprend_tout():
    p = Pool()
    p.open(tokens=100_000, rgc=1_000 * UNIT)
    assert p.call(p.alice, "buy", 0, value=50 * UNIT).success
    left = p.tokens(p.addr)
    p.at(LOCK)                                         # la date du cadenas est atteinte
    assert p.read("locked") == 0 and p.read("state") == OPEN
    assert p.read("quote_buy", 10 * UNIT) == 0
    assert refused(p.call(p.bob, "buy", 0, value=10 * UNIT), "lock ended: buying is closed")
    assert refused(p.call(p.alice, "withdraw"), "only the creator")
    before_rgc, before_tok = p.rgc(p.creator), p.tokens(p.creator)
    rec = p.call(p.creator, "withdraw")
    assert rec.success and rec.logs[0].topics == (p.c.topic("Withdrawn"),)
    assert rec.logs[0].data == left.to_bytes(32, "big") + (1_050 * UNIT).to_bytes(32, "big")
    assert p.rgc(p.creator) == before_rgc + 1_050 * UNIT - charged(rec)
    assert p.tokens(p.creator) == before_tok + left
    assert p.rgc(p.addr) == 0 and p.tokens(p.addr) == 0
    assert p.read("state") == CLOSED and p.read("locked") == 0
    assert p.read("rgc_reserve") == 0 and p.read("token_reserve") == 0
    assert refused(p.call(p.creator, "withdraw"), "pool not open")
    assert refused(p.call(p.bob, "buy", 0, value=10 * UNIT), "pool not open")
    assert refused(p.call(p.creator, "extend", LOCK + DAY), "pool closed")
    assert p.tokens(p.alice) > 0                       # ce qu'Alice a acheté reste à elle


def test_le_cadenas_se_repousse_mais_ne_s_avance_jamais():
    p = Pool()
    p.open(tokens=100_000, rgc=1_000 * UNIT)
    assert refused(p.call(p.alice, "extend", LOCK + 30 * DAY), "only the creator")
    assert refused(p.call(p.creator, "extend", LOCK - 1), "the lock can only be extended")
    assert refused(p.call(p.creator, "extend", LOCK), "the lock can only be extended")
    assert refused(p.call(p.creator, "extend", T0 + DAY), "the lock can only be extended")
    rec = p.call(p.creator, "extend", LOCK + 30 * DAY)
    assert rec.success and rec.logs[0].topics == (p.c.topic("Extended"),)
    assert p.read("unlock_time") == LOCK + 30 * DAY
    p.at(LOCK + DAY)                                   # l'ancienne date est passée
    assert p.read("locked") == 1
    assert refused(p.call(p.creator, "withdraw"), "still locked")
    assert p.call(p.alice, "buy", 0, value=10 * UNIT).success      # les achats continuent
    p.at(LOCK + 30 * DAY)
    assert p.call(p.creator, "withdraw").success


def test_apres_la_date_le_createur_peut_remettre_un_cadenas():
    p = Pool()
    p.open(tokens=100_000, rgc=1_000 * UNIT)
    p.at(LOCK + DAY)
    assert refused(p.call(p.bob, "buy", 0, value=10 * UNIT), "lock ended: buying is closed")
    # une date déjà passée ne remet pas de cadenas
    assert refused(p.call(p.creator, "extend", LOCK + DAY), "the lock must end in the future")
    assert p.call(p.creator, "extend", LOCK + 60 * DAY).success
    assert p.read("locked") == 1
    assert p.call(p.bob, "buy", 0, value=10 * UNIT).success
    assert refused(p.call(p.creator, "withdraw"), "still locked")


def test_le_surplus_et_les_envois_tardifs_reviennent_au_createur():
    p = Pool()
    p.open(tokens=100_000, rgc=1_000 * UNIT)
    p.send_tokens(p.creator, p.addr, 7_000)            # surplus, hors du prix
    _apply(p.st, transfer(p.bob, p.addr, 3 * UNIT, p.nonce(p.bob), FEE, CID))
    p.at(LOCK)
    before = p.rgc(p.creator)
    rec = p.call(p.creator, "withdraw")
    assert rec.success
    assert p.tokens(p.creator) == SUPPLY               # les 107 000 jetons sont revenus
    assert p.rgc(p.creator) == before + 1_003 * UNIT - charged(rec)
    # un envoi fait par erreur après la fermeture n'est pas perdu
    p.send_tokens(p.creator, p.addr, 500)
    _apply(p.st, transfer(p.bob, p.addr, UNIT, p.nonce(p.bob), FEE, CID))
    assert refused(p.call(p.bob, "recover"), "only the creator")
    before = p.rgc(p.creator)
    rec = p.call(p.creator, "recover")
    assert rec.success and rec.logs[0].topics == (p.c.topic("Recovered"),)
    assert p.tokens(p.creator) == SUPPLY and p.tokens(p.addr) == 0
    assert p.rgc(p.creator) == before + UNIT - charged(rec) and p.rgc(p.addr) == 0


def test_on_ne_peut_pas_ouvrir_un_pool_dont_la_date_est_passee():
    p = Pool(until=T0 + DAY)
    p.send_tokens(p.creator, p.addr, 100_000)
    p.at(T0 + DAY)
    assert refused(p.call(p.creator, "open", 100_000, value=1_000 * UNIT),
                   "the lock date has passed")
    assert p.call(p.creator, "extend", T0 + 10 * DAY).success      # il repousse, puis ouvre
    assert p.call(p.creator, "open", 100_000, value=1_000 * UNIT).success
    assert p.read("locked") == 1 and p.read("open_time") == T0 + DAY


# =========================================================================== coût
def test_le_cout_en_gas_reste_dans_les_bornes_de_la_documentation():
    """docs/POOL.md donne ces coûts : s'ils montent, la documentation doit suivre."""
    p = Pool(deploy=False)
    assert p.deploy(LOCK).gas_used <= 800_000
    p.send_tokens(p.creator, p.addr, 100_000)
    assert p.call(p.creator, "open", 100_000, value=1_000 * UNIT).gas_used <= 110_000
    assert p.call(p.alice, "buy", 0, value=10 * UNIT).gas_used <= 95_000     # premier achat
    assert p.call(p.alice, "buy", 0, value=10 * UNIT).gas_used <= 65_000     # les suivants
    assert p.call(p.creator, "extend", LOCK + DAY).gas_used <= 35_000
    p.at(LOCK + DAY)
    assert p.call(p.creator, "withdraw").gas_used <= 65_000
