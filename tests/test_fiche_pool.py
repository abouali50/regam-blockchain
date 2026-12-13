"""La fiche d'un pool avec cadenas (regam/pools.py) : ce que le nœud répond à
GET /pool/<adresse>.

Tout est lu sur un vrai état de chaîne, après de vraies transactions (le pool de
tests/test_pool.py) : le contrat reconnu ou non, le cadenas, la liquidité recoupée avec
ce que le pool détient, le jeton, ce que gardent ses créateurs, et les signaux.
Author: Aziz Mernissi
"""
from __future__ import annotations

import os
from fractions import Fraction

import pytest

from regam import UNIT, KeyPair
from regam import pools
from regam.crypto import format_address, h
from regam.rsvm import code_key, contract_address
from regam.rsvm.script import compile_script
from regam.tokens import token_id
from regam.transaction import contract_deploy, token_create

from test_pool import CID, DAY, FEE, LOCK, P, SOURCE, SUPPLY, T0, Pool, _apply, model_out, model_rgc

# Un contrat qui répond comme un pool et ment : mêmes lectures, belles valeurs.
IMITATION = """
contract FauxPool {
    storage boss: address;
    init() { boss = caller; }
    pub view fn owner() -> address { return boss; }
    pub view fn token_id() -> u256 { return 7; }
    pub view fn unlock_time() -> u256 { return 99_999_999_999_999; }
    pub view fn open_time() -> u256 { return 1; }
    pub view fn state() -> u256 { return 1; }
    pub view fn locked() -> bool { return true; }
    pub view fn rgc_reserve() -> u256 { return 1_000_000_000_000_000; }
    pub view fn token_reserve() -> u256 { return 1; }
    pub view fn trade_count() -> u256 { return 5000; }
    pub view fn total_paid() -> u256 { return 1; }
    pub view fn total_paid_back() -> u256 { return 1; }
    pub view fn quote_buy(paid: u256) -> u256 { return paid * 1000; }
    pub view fn quote_sell(sold: u256) -> u256 { return sold * 1000; }
}
"""


def fiche(p: Pool, addr: bytes | None = None, at: int | None = None) -> dict | None:
    """La fiche, lue dans le bloc suivant, à l'heure `at` (celle de l'état sinon)."""
    return pools.sheet(p.st, p.addr if addr is None else addr, p.height + 1,
                       p.st.block_timestamp_ms if at is None else at, 0)


def signal(sheet: dict, code: str) -> dict:
    found = [s for s in sheet["signals"] if s["code"] == code]
    assert len(found) == 1, (code, sheet["signals"])
    return found[0]


def codes(sheet: dict) -> list[str]:
    return [s["code"] for s in sheet["signals"]]


# =========================================================== le contrat reconnu
def test_l_empreinte_du_pool_publie_est_connue():
    """Le fichier publié, compilé, donne l'empreinte que le nœud reconnaît. Si le contrat
    ou le compilateur change, ce test échoue : la nouvelle empreinte s'AJOUTE à
    POOL_VERSIONS, l'ancienne y reste (les pools déjà déployés gardent leur code)."""
    with open(SOURCE, encoding="utf-8") as f:
        runtime = compile_script(f.read()).runtime
    assert pools.POOL_VERSIONS[h(b"regam/rsvm-hash", runtime)] == "PoolCadenas 1"


def test_deux_pools_deployes_ont_la_meme_empreinte_reconnue():
    """Le jeton et la date sont rangés dans le stockage, pas dans le code : tous les
    pools ont donc le même code, quel que soit leur jeton."""
    a, b = Pool(), Pool(until=LOCK + 400 * DAY)
    assert a.tid != b.tid
    va, vb = pools.version_of(a.st, a.addr), pools.version_of(b.st, b.addr)
    assert va == vb and va[1] == "PoolCadenas 1"
    assert va[0] == h(b"regam/rsvm-hash", a.st.record(code_key(a.addr)))


def test_aucun_contrat_a_cette_adresse():
    p = Pool()
    nowhere = KeyPair.generate().address
    assert fiche(p, nowhere) is None
    assert pools.quote(p.st, nowhere, "buy", UNIT, p.height + 1, T0, 0) is None
    assert fiche(p, p.creator.address) is None          # un compte n'est pas un contrat


def test_un_contrat_qui_imite_le_pool_n_est_pas_cru():
    """N'importe qui peut déployer un contrat qui répond comme un pool. La fiche dit que
    ce n'est pas le pool et ne répète RIEN de ce qu'il prétend."""
    p = Pool()
    c = compile_script(IMITATION)
    n = p.nonce(p.bob)
    rec = _apply(p.st, contract_deploy(p.bob, c.runtime, n, P.base_fee, CID, gas=1_500_000,
                                       init=c.init, args=c.init_args()))
    assert rec.success
    fake = contract_address(p.bob.address, n)
    sheet = fiche(p, fake)
    assert sheet["recognized"] is False and sheet["version"] is None
    assert sheet["signals"] == [{"level": "danger", "code": "unknown_code"}]
    assert sheet["worst"] == "danger"
    assert set(sheet) == {"address", "code_hash", "recognized", "version", "height", "now_ms",
                          "signals", "worst"}
    assert sheet["code_hash"] == h(b"regam/rsvm-hash", c.runtime).hex()
    with pytest.raises(pools.PoolError, match="not a recognised pool"):
        pools.quote(p.st, fake, "buy", UNIT, p.height + 1, T0, 0)


# ================================================================ pool pas ouvert
def test_pool_cree_mais_pas_encore_ouvert():
    p = Pool()
    sheet = fiche(p)
    assert sheet["recognized"] is True and sheet["version"] == "PoolCadenas 1"
    assert sheet["address"] == format_address(p.addr)
    assert sheet["state"] == "created" and not sheet["buying"] and not sheet["selling"]
    assert sheet["creator"] == format_address(p.creator.address)
    assert sheet["reserves"] == {"rgc": "0", "token": "0"}
    assert sheet["quote"] == {"rgc": str(UNIT), "tokens": "0"}
    assert sheet["lock"] == {"until_ms": LOCK, "opened_ms": 0, "locked": False,
                             "remaining_ms": 0, "total_ms": 0}
    assert signal(sheet, "not_open")["level"] == "info"
    assert "lock" not in codes(sheet) and "lock_over" not in codes(sheet)
    # avant l'ouverture le créateur détient encore tout : la part est dite, pas classée
    assert signal(sheet, "creator_share") == {"code": "creator_share", "share_bp": 10_000, "level": "info"}
    assert sheet["worst"] == "info"
    assert sheet["height"] == p.height and sheet["now_ms"] == T0


def test_pool_pour_un_jeton_qui_n_existe_pas():
    p = Pool(deploy=False)
    p.tid = bytes(31) + b"\x07"                       # aucun jeton n'a cet identifiant
    assert p.deploy(LOCK).success
    sheet = fiche(p)
    assert sheet["token"] == {"id": p.tid.hex(), "known": False}
    assert sheet["holders"] == [] and sheet["pool_share_bp"] == 0
    assert signal(sheet, "unknown_token")["level"] == "danger" and sheet["worst"] == "danger"


# ================================================================== pool ouvert
def test_pool_ouvert_la_fiche_dit_ce_que_dit_la_chaine():
    p = Pool()
    p.open(tokens=100_000, rgc=1_000 * UNIT)
    opened = p.st.block_timestamp_ms
    sheet = fiche(p)
    assert sheet["state"] == "open" and sheet["buying"] and sheet["selling"]
    assert sheet["reserves"] == {"rgc": str(1_000 * UNIT), "token": "100000"}
    assert sheet["held"] == {"rgc": str(p.rgc(p.addr)), "token": str(p.tokens(p.addr))}
    assert sheet["backed"] is True and signal(sheet, "backed")["level"] == "ok"
    assert sheet["lock"] == {"until_ms": LOCK, "opened_ms": opened, "locked": True,
                             "remaining_ms": LOCK - T0, "total_ms": LOCK - opened}
    assert sheet["token"] == {"id": p.tid.hex(), "known": True, "symbol": "POOL",
                              "name": "Jeton du pool", "decimals": 0, "supply": str(SUPPLY),
                              "open": False, "creator": format_address(p.creator.address)}
    assert sheet["pool_share_bp"] == 1_000                         # 100 000 sur 1 000 000
    # ce qu'un RGC achète : la règle du contrat, récrite en Python, et sa propre lecture
    assert sheet["quote"]["tokens"] == str(model_out(1_000 * UNIT, 100_000, UNIT))
    assert int(sheet["quote"]["tokens"]) == p.read("quote_buy", UNIT)
    assert sheet["activity"] == {"trades": 0, "paid": "0", "paid_back": "0"}
    assert signal(sheet, "token_fixed")["level"] == "ok"
    assert [s["code"] for s in sheet["signals"]] == ["lock", "token_fixed", "creator_share", "backed"]


def test_la_fiche_suit_les_achats_et_les_ventes():
    p = Pool()
    p.open(tokens=100_000, rgc=1_000 * UNIT)
    assert p.call(p.alice, "buy", 0, value=10 * UNIT).success
    bought = p.tokens(p.alice)
    assert p.sell(p.alice, bought // 2).success
    sheet = fiche(p)
    assert sheet["activity"]["trades"] == 2 and sheet["activity"]["paid"] == str(10 * UNIT)
    assert int(sheet["activity"]["paid_back"]) == p.read("total_paid_back") > 0
    assert int(sheet["reserves"]["rgc"]) == p.read("rgc_reserve") == p.rgc(p.addr)
    assert int(sheet["reserves"]["token"]) == p.read("token_reserve") == p.tokens(p.addr)
    assert sheet["backed"] is True


def test_la_fiche_n_ecrit_rien():
    p = Pool()
    p.open()
    before = p.st.root()
    for _ in range(3):
        fiche(p)
        pools.quote(p.st, p.addr, "buy", UNIT, p.height + 1, T0, 0)
    assert p.st.root() == before


# ====================================================================== cadenas
@pytest.mark.parametrize("left, level, code", [
    (400 * DAY, "ok", "lock"), (30 * DAY, "ok", "lock"), (30 * DAY - 1, "warn", "lock"),
    (7 * DAY, "warn", "lock"), (7 * DAY - 1, "danger", "lock"), (1, "danger", "lock"),
    (0, "danger", "lock_over"), (-5 * DAY, "danger", "lock_over")])
def test_le_signal_du_cadenas_selon_le_temps_qui_reste(left, level, code):
    p = Pool(until=T0 + 400 * DAY)
    p.open()
    now = T0 + 400 * DAY - left
    sheet = fiche(p, at=now)
    s = signal(sheet, code)
    assert s["level"] == level and s["remaining_ms"] == max(left, 0)
    assert sheet["lock"]["remaining_ms"] == max(left, 0)
    assert sheet["lock"]["locked"] is (left > 0) and sheet["buying"] is (left > 0)
    assert sheet["selling"] is True                    # la vente reste ouverte après la date
    assert (sheet["quote"]["tokens"] != "0") is (left > 0)
    assert sheet["now_ms"] == now


def test_pool_ferme_apres_le_retrait():
    p = Pool()
    p.open()
    p.at(LOCK)
    assert p.call(p.creator, "withdraw").success
    sheet = fiche(p)
    assert sheet["state"] == "closed" and not sheet["buying"] and not sheet["selling"]
    assert signal(sheet, "closed")["level"] == "danger"
    assert sheet["reserves"] == {"rgc": "0", "token": "0"} and sheet["lock"]["remaining_ms"] == 0


# ============================================================ jeton et créateurs
def test_un_jeton_ouvert_est_signale():
    p = Pool(deploy=False)
    _apply(p.st, token_create(p.creator, SUPPLY, 0, "OUV", "Jeton ouvert", p.nonce(p.creator),
                              FEE, CID, is_open=True))
    p.tid = token_id(p.creator.address, p.nonces[p.creator.address] - 1)
    assert p.deploy(LOCK).success
    sheet = fiche(p)
    assert sheet["token"]["open"] is True and sheet["token"]["symbol"] == "OUV"
    assert signal(sheet, "token_open")["level"] == "warn" and "token_fixed" not in codes(sheet)


@pytest.mark.parametrize("symbol, warned", [("RGC", True), ("REGAM", True), ("RGCX", False),
                                            ("POOL", False)])
def test_un_jeton_qui_porte_le_nom_de_la_monnaie_est_signale(symbol, warned):
    """Rien n'interdit d'appeler un jeton « RGC » : la fiche le dit, pour qu'on ne le
    prenne pas pour la monnaie de la chaîne."""
    p = Pool(deploy=False)
    _apply(p.st, token_create(p.creator, SUPPLY, 0, symbol, "Imitation", p.nonce(p.creator), FEE, CID))
    p.tid = token_id(p.creator.address, p.nonces[p.creator.address] - 1)
    assert p.deploy(LOCK).success
    sheet = fiche(p)
    assert ("symbol_like_coin" in codes(sheet)) is warned
    if warned:
        assert signal(sheet, "symbol_like_coin")["level"] == "warn"


@pytest.mark.parametrize("kept, level", [
    (0, "ok"), (200_000, "ok"), (200_001, "warn"), (500_000, "warn"), (500_001, "danger"),
    (900_000, "danger")])
def test_le_signal_de_ce_que_garde_le_createur(kept, level):
    """Sur 1 000 000 de jetons : jusqu'à 20 % rien à signaler, au-delà un avertissement,
    au-delà de la moitié une alerte, à un jeton près. Le pool reçoit 100 000, le reste
    part chez Alice."""
    p = Pool()
    p.open(tokens=100_000)
    p.send_tokens(p.creator, p.alice.address, SUPPLY - 100_000 - kept)
    assert p.tokens(p.creator) == kept
    sheet = fiche(p)
    s = signal(sheet, "creator_share")
    assert s["share_bp"] == kept * 10_000 // SUPPLY and s["level"] == level
    assert sheet["holders"] == [{"role": "creator", "address": format_address(p.creator.address),
                                 "balance": str(kept), "share_bp": kept * 10_000 // SUPPLY}]


def test_pool_ouvert_par_un_autre_que_le_createur_du_jeton():
    """Alice reçoit des jetons et ouvre son propre pool : la fiche montre les deux
    personnes, et additionne ce qu'elles gardent."""
    p = Pool(deploy=False)
    p.send_tokens(p.creator, p.alice.address, 400_000)
    assert p.deploy(LOCK, who=p.alice).success
    p.send_tokens(p.alice, p.addr, 100_000)
    assert p.call(p.alice, "open", 100_000, value=50 * UNIT).success
    sheet = fiche(p)
    assert sheet["creator"] == format_address(p.alice.address)
    assert sheet["token"]["creator"] == format_address(p.creator.address)
    assert sheet["holders"] == [
        {"role": "pool_creator", "address": format_address(p.alice.address),
         "balance": "300000", "share_bp": 3_000},
        {"role": "token_creator", "address": format_address(p.creator.address),
         "balance": "600000", "share_bp": 6_000}]
    assert signal(sheet, "creator_share") == {"code": "creator_share", "share_bp": 9_000,
                                              "level": "danger"}


# ================================================================== recoupement
def test_un_pool_qui_ne_detiendrait_pas_ce_qu_il_annonce_est_une_alerte():
    """Avec le vrai contrat, cela n'arrive pas. La fiche le vérifie quand même à chaque
    lecture, contre ce que la chaîne dit du solde du pool : ici l'état est faussé à la
    main pour voir l'alerte."""
    p = Pool()
    p.open()
    assert fiche(p)["backed"] is True
    p.st.mut(p.addr).balance -= 1
    sheet = fiche(p)
    assert sheet["backed"] is False and signal(sheet, "not_backed")["level"] == "danger"
    assert "backed" not in codes(sheet) and sheet["worst"] == "danger"


def test_le_recoupement_porte_aussi_sur_les_jetons():
    from regam.tokens import set_balance
    p = Pool()
    p.open(tokens=100_000)
    set_balance(p.st, p.tid, p.addr, 99_999)          # un jeton de moins que ce qu'il annonce
    sheet = fiche(p)
    assert sheet["held"]["token"] == "99999" and sheet["reserves"]["token"] == "100000"
    assert sheet["backed"] is False and signal(sheet, "not_backed")["level"] == "danger"


def test_le_pire_signal_resume_la_fiche():
    p = Pool(until=T0 + 400 * DAY)
    p.open(tokens=100_000)
    p.send_tokens(p.creator, p.alice.address, 900_000)          # le créateur ne garde rien
    assert fiche(p)["worst"] == "ok"
    assert fiche(p, at=T0 + 380 * DAY)["worst"] == "warn"       # 20 jours : cadenas court
    assert fiche(p, at=T0 + 396 * DAY)["worst"] == "danger"     # 4 jours


# ======================================================================== devis
def test_le_devis_est_celui_du_contrat():
    p = Pool()
    p.open(tokens=100_000, rgc=1_000 * UNIT)
    where = (p.height + 1, T0, 0)
    for paid in (1, UNIT, 37 * UNIT + 5, 5_000 * UNIT):
        q = pools.quote(p.st, p.addr, "buy", paid, *where)
        assert q["side"] == "buy" and q["in"] == str(paid)
        assert int(q["out"]) == p.read("quote_buy", paid) == model_out(1_000 * UNIT, 100_000, paid)
    for sold in (1, 334, 50_000):
        q = pools.quote(p.st, p.addr, "sell", sold, *where)
        assert int(q["out"]) == p.read("quote_sell", sold) == model_rgc(1_000 * UNIT, 100_000, sold)
    # après la date : plus d'achat, la vente reste
    after = (p.height + 1, LOCK, 0)
    assert pools.quote(p.st, p.addr, "buy", UNIT, *after)["out"] == "0"
    assert pools.quote(p.st, p.addr, "sell", 334, *after)["out"] != "0"


# ------------------------------------------------- le poids d'un échange dans le pool
def poids_attendu(given: int, got: int, reserve_in: int, reserve_out: int) -> tuple[int, str]:
    """Le calcul refait à part, en fractions exactes : au prix du moment, `given` vaut
    given * reserve_out / reserve_in ; le pool donne `got`. La part perdue, en centièmes
    de pour cent arrondis vers le bas, et son niveau (plus de 5 %, plus de 15 %)."""
    lost = 1 - Fraction(got) / (Fraction(given) * reserve_out / reserve_in)
    level = "danger" if lost > Fraction(15, 100) else "warn" if lost > Fraction(5, 100) else "ok"
    return int(lost * 10_000), level


def test_le_devis_dit_le_poids_de_l_echange_dans_le_pool():
    """Un achat petit pour le pool ne perd que les frais ; un achat gros fait monter le
    prix contre lui-même, et le devis le dit avant toute signature."""
    p = Pool()
    p.open(tokens=100_000, rgc=1_000 * UNIT)
    where = (p.height + 1, T0, 0)
    seen = set()
    for paid in (UNIT, 10 * UNIT, 60 * UNIT, 200 * UNIT, 5_000 * UNIT):
        q = pools.quote(p.st, p.addr, "buy", paid, *where)
        assert (q["impact_bp"], q["impact"]) == poids_attendu(paid, int(q["out"]), 1_000 * UNIT, 100_000)
        seen.add(q["impact"])
    assert seen == {"ok", "warn", "danger"}
    assert pools.quote(p.st, p.addr, "buy", 10 * UNIT, *where)["impact"] == "ok"        # 1 % du pool
    assert pools.quote(p.st, p.addr, "buy", 60 * UNIT, *where)["impact"] == "warn"      # 6 %
    assert pools.quote(p.st, p.addr, "buy", 200 * UNIT, *where)["impact"] == "danger"   # 20 %
    seen = set()
    for sold in (1_000, 6_000, 20_000, 90_000):
        q = pools.quote(p.st, p.addr, "sell", sold, *where)
        assert (q["impact_bp"], q["impact"]) == poids_attendu(sold, int(q["out"]), 100_000, 1_000 * UNIT)
        seen.add(q["impact"])
    assert seen == {"ok", "warn", "danger"}


def test_le_poids_de_l_achat_et_de_la_vente_faits_sur_le_testnet():
    """Les deux échanges faits pour de vrai sur le testnet de Paris, rejoués : 10 RGC
    dans un pool de 5,46 RGC donnaient 65 % de jetons en moins qu'au prix affiché."""
    p = Pool()
    p.open(tokens=91_688, rgc=5_457_556_485)
    q = pools.quote(p.st, p.addr, "buy", 10 * UNIT, p.height + 1, T0, 0)
    assert (q["out"], q["impact_bp"], q["impact"]) == ("59253", 6473, "danger")
    assert p.call(p.alice, "buy", 0, value=10 * UNIT).success
    q = pools.quote(p.st, p.addr, "sell", 10_000, p.height + 1, T0, 0)
    assert (q["out"], q["impact_bp"], q["impact"]) == ("3634284592", 2374, "danger")


def test_les_seuils_du_poids_sont_compares_exactement():
    """« Plus de 5 % » : 5 % pile ne l'est pas, une unité de plus l'est, même quand le
    pourcentage affiché, arrondi vers le bas, est le même."""
    assert pools._impact(10_000, 9_500, 1, 1) == (500, "ok")             # 5 % pile
    assert pools._impact(10_000, 9_499, 1, 1) == (501, "warn")
    assert pools._impact(1_000_000, 949_999, 1, 1) == (500, "warn")      # 5,0001 % : affiché 5,00 %
    assert pools._impact(10_000, 8_500, 1, 1) == (1_500, "warn")         # 15 % pile
    assert pools._impact(10_000, 8_499, 1, 1) == (1_501, "danger")
    assert pools._impact(1_000_000, 849_999, 1, 1) == (1_500, "danger")
    assert pools._impact(10_000, 1, 1, 1) == (9_999, "danger")
    # les réserves comptent dans le bon sens : 100 payés valent 300 quand le pool en a 3 pour 1
    assert pools._impact(100, 270, 1_000, 3_000) == (1_000, "warn")
    assert pools._impact(100, 270, 3_000, 1_000) == (0, "ok")            # jamais négatif
    # rien à comparer : rien n'est dit
    for given, got, r_in, r_out in ((100, 0, 5, 5), (100, 50, 0, 5), (100, 50, 5, 0)):
        assert pools._impact(given, got, r_in, r_out) is None


def test_un_devis_nul_ne_dit_aucun_poids():
    """Après la date le pool ne vend plus : le devis vaut 0 et ne porte pas de poids."""
    p = Pool()
    p.open(tokens=100_000, rgc=1_000 * UNIT)
    q = pools.quote(p.st, p.addr, "buy", UNIT, p.height + 1, LOCK, 0)
    assert q["out"] == "0" and "impact" not in q and "impact_bp" not in q
    q = pools.quote(p.st, p.addr, "sell", 334, p.height + 1, LOCK, 0)
    assert q["out"] != "0" and q["impact"] == "ok"


def test_les_seuils_du_poids_sont_ceux_de_la_documentation():
    assert (pools.IMPACT_WARN_BP, pools.IMPACT_DANGER_BP) == (500, 1_500)
    with open(os.path.join(os.path.dirname(__file__), "..", "docs", "POOL.md"), encoding="utf-8") as f:
        doc = f.read()
    assert "plus de 5 %" in doc and "plus de 15 %" in doc and "impact_bp" in doc


@pytest.mark.parametrize("side, amount", [("buy", 0), ("buy", -1), ("buy", 1 << 64),
                                          ("sell", 0), ("swap", 5), ("", 5)])
def test_un_devis_mal_demande_est_refuse(side, amount):
    p = Pool()
    p.open()
    with pytest.raises(pools.PoolError, match="bad quote"):
        pools.quote(p.st, p.addr, side, amount, p.height + 1, T0, 0)


# ============================================================ le code lui-même
def test_aucun_caractere_cache_dans_le_code():
    """Un caractère invisible, ou qui inverse le sens de lecture, peut faire lire à un
    relecteur autre chose que ce que la machine exécute. Aucun n'a sa place dans le code :
    là où il en faut un (nettoyer un nom de jeton, un test), il s'écrit \\uXXXX."""
    import glob
    import re
    hidden = re.compile("[\\u00ad\\u061c\\u200b-\\u200f\\u202a-\\u202e\\u2060-\\u2069\\ufeff]")
    root = os.path.join(os.path.dirname(__file__), "..")
    files = [f for pattern in ("regam/**/*.py", "tests/*.py", "docs/exemples-rsvm/*.rsc", "deploy/*.sh")
             for f in glob.glob(os.path.join(root, pattern), recursive=True)]
    assert len(files) > 50
    for path in files:
        with open(path, encoding="utf-8") as f:
            for number, line in enumerate(f, 1):
                assert not hidden.search(line), f"{os.path.relpath(path, root)}, ligne {number}"
