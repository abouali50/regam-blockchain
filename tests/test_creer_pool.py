"""Créer un pool avec cadenas depuis le portefeuille web (docs/POOL.md), sans ligne de
commande : le jeton, le contrat du pool, les jetons envoyés, l'ouverture. Dans un vrai
navigateur, sur un réseau local de quatre validateurs.
Author: Aziz Mernissi
"""
from __future__ import annotations

import json
import os
import re

import pytest

from regam import pools
from regam.crypto import h
from regam.pool_code import POOL_INIT, POOL_NAME, POOL_RUNTIME
from regam.rsvm.script import compile_script
from regam.wallet_page import wallet_page

from test_cli import free_base_port, get, procs, regam, start_node, wait_for  # noqa: F401
from test_traduction import MARKS, laisse

playwright = pytest.importorskip("playwright.sync_api")

EXAMPLES = os.path.join(os.path.dirname(__file__), "..", "docs", "exemples-rsvm")
UNIT = 10 ** 9
DAY = 86_400_000


def plain(text: str) -> str:
    """Les nombres écrits à la française ont des espaces fines : ici, des espaces simples."""
    return text.replace(chr(0x202F), " ").replace(chr(0xA0), " ")


def test_the_wallet_deploys_the_published_pool_and_no_other():
    """Le code que la page déploie est celui du fichier publié, compilé : un pool créé
    depuis le portefeuille est donc reconnu par les nœuds. Si le contrat ou le
    compilateur change, ce test échoue : une nouvelle version s'AJOUTE."""
    with open(os.path.join(EXAMPLES, "pool.rsc"), encoding="utf-8") as f:
        source = f.read()
    c = compile_script(source)
    assert (POOL_INIT, POOL_RUNTIME) == (c.init, c.runtime)
    assert pools.POOL_VERSIONS[h(b"regam/rsvm-hash", POOL_RUNTIME)] == POOL_NAME
    assert c.abi["init"] == [("t", "u256"), ("until", "u256")]       # le jeton, puis la fin du cadenas
    fn = c.abi["functions"]
    assert fn["open"]["payable"] and [t for _, t in fn["open"]["params"]] == ["u256"] and not fn["cancel"]["params"]
    page = wallet_page(7342)
    assert f"POOL_INIT = '{c.init.hex()}', POOL_RUNTIME = '{c.runtime.hex()}';" in page
    assert f"POOL_OPEN = '{fn['open']['selector']}', POOL_CANCEL = '{fn['cancel']['selector']}';" in page
    # ce que la page annonce est jugé par les seuils de la fiche, et par le minimum du contrat
    assert (f"SHARE_WARN_BP = BigInt('{pools.CREATOR_SHARE_WARN_BP}'), "
            f"SHARE_DANGER_BP = BigInt('{pools.CREATOR_SHARE_DANGER_BP}');") in page
    assert (f"LOCK_SHORT_DAYS = Number('{pools.LOCK_SHORT_MS // DAY}'), "
            f"LOCK_VERY_SHORT_DAYS = Number('{pools.LOCK_VERY_SHORT_MS // DAY}');") in page
    assert "const MIN_LIQUIDITY: u256 = 1_000;" in source and "const POOL_MIN = 1000n;" in page
    assert not re.findall(r"__[A-Z_]+__", page)
    # les refus du contrat que la page traduit sont bien ceux qu'il écrit
    assert f"POOL_EXTEND = '{fn['extend']['selector']}', POOL_WITHDRAW = '{fn['withdraw']['selector']}';" in page
    assert [t for _, t in fn["extend"]["params"]] == ["u256"] and not fn["withdraw"]["params"]
    assert not fn["extend"].get("payable") and not fn["withdraw"].get("payable")
    for why in ("the lock must end in the future", "the lock date has passed", "send the tokens to the pool first",
                "not enough tokens", "not enough RGC", "only the creator", "already opened",
                "the lock can only be extended", "still locked"):
        assert f'"{why}"' in source and f"'{why}': '" in page


def test_a_creator_makes_a_pool_from_the_wallet(tmp_path, procs):
    net = str(tmp_path / "net")
    base = free_base_port(10)
    regam("init", "--dir", net, "--base-port", str(base), "--block-time-ms", "300")
    for i in range(1, 5):
        start_node(procs, os.path.join(net, f"node{i}"))
    rpc = base + 1
    url = f"http://127.0.0.1:{rpc}"
    wait_for(lambda: json.loads(get(rpc, "/status")[2])["height"] >= 3, timeout=60)
    faucet = os.path.join(net, "faucet.json")
    read = lambda path: json.loads(get(rpc, path)[2])     # noqa: E731
    held = lambda tid, who: int(read(f"/token/{tid}/{who}")["balance"])   # noqa: E731

    with playwright.sync_playwright() as p:
        try:
            browser = p.chromium.launch()
        except Exception as e:                       # no browser on this machine
            pytest.skip(f"Chromium absent: {e}")
        page = browser.new_context(locale="fr-FR").new_page()
        errors, dialogs = [], []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("dialog", lambda d: (dialogs.append(plain(d.message)), d.accept()))
        said = lambda sel: plain(page.inner_text(sel))                    # noqa: E731

        def unlock():
            page.fill("input[type=password]", "mot-de-passe-solide")
            page.click("text=Ouvrir")

        # ---- la porte : la page des pools mène au portefeuille, qui seul signe
        page.goto(url + "/pools")
        page.locator("#makers:not([hidden])").wait_for()
        assert page.get_attribute("#create", "href") == "/portefeuille#/creer-pool"
        assert page.get_attribute("#mine", "href") == "/portefeuille#/mes-pools"
        page.click("#create")
        page.click("text=Créer un portefeuille")
        me = page.locator("p.mono").inner_text().strip()
        page.check("#copied")
        page.click("text=Continuer")
        page.fill("input >> nth=0", "mot-de-passe-solide")
        page.fill("input >> nth=1", "mot-de-passe-solide")
        page.click("text=Enregistrer dans ce navigateur")
        page.wait_for_selector("#create-token")
        assert page.locator(".tabs button.on").inner_text() == "Mes pools"
        page.locator("#mine-none", has_text="Tu n’as pas encore de pool").wait_for()
        row = lambda address: page.locator(f'.mine[data-pool="{address}"]')     # noqa: E731

        # ---- le jeton : aucun encore, la page propose de le créer ; rien n'est signé de travers
        assert page.locator("#create-new").is_visible() and page.locator("#create-go").is_hidden()
        assert page.locator("#create-days").is_hidden()            # le cadenas se demande une fois le jeton là
        refused = lambda text: page.locator("#create-new .msg.bad", has_text=text).wait_for()   # noqa: E731

        def token(symbol: str, name: str, supply: str):
            page.fill("#new-symbol", symbol)
            page.fill("#new-name", name)
            page.fill("#new-supply", supply)
            page.click("#new-go")
        token("atlas", "Atlas Coin", "1 000 000")
        refused("le symbole : 1 à 12 lettres majuscules ou chiffres")
        token("RGC", "Atlas Coin", "1 000 000")
        refused("RGC et REGAM désignent la monnaie")
        token("ATLAS", " ", "1 000 000")
        refused("le nom : 1 à 48 caractères")
        token("ATLAS", "Atlas Coin", "0")
        refused("le montant doit être positif")
        page.select_option("#new-decimals", "2")
        token("ATLAS", "Atlas Coin", "1 000 000,123")
        refused("ce jeton a 2 décimales au plus")
        token("ATLAS", "Atlas Coin", "1 000 000")                 # tout est bon, mais pas un RGC
        refused("solde insuffisant : créer un jeton coûte 0,1 RGC, rien n’est signé")
        assert not dialogs
        regam("send", "--rpc", url, "--key", faucet, "--to", me, "--amount", "200")
        wait_for(lambda: int(read(f"/account/{me}")["balance"]) == 200 * UNIT, timeout=60)
        page.click("#new-go")
        page.locator("#create-go:not([hidden])").wait_for(timeout=90_000)
        assert len(dialogs) == 1 and "Créer le jeton ATLAS (Atlas Coin)" in dialogs[0]
        assert "Quantité totale : 1 000 000 ATLAS, fixe pour toujours" in dialogs[0] and "coûte 0,1 RGC" in dialogs[0]
        mine = read(f"/assets/{me}")["tokens"]
        assert len(mine) == 1
        tid, made = mine[0]["id"], read(f"/token/{mine[0]['id']}")
        assert (made["symbol"], made["name"], made["decimals"], made["supply"], made["open"], made["creator"]) == (
            "ATLAS", "Atlas Coin", 2, str(1_000_000 * 100), False, me)
        assert held(tid, me) == 1_000_000 * 100
        assert page.input_value("#create-token") == tid and page.locator("#create-new").is_hidden()
        # le choix du jeton porte son symbole et son nom : un traducteur n'y touche pas
        assert page.get_attribute(f"#create-token option[value='{tid}']", "translate") == "no"
        assert laisse(page, "ATLAS", "Atlas Coin") == []
        assert page.locator("#create-days").is_visible()
        page.select_option("#create-token", "")                   # on peut encore préférer un autre jeton
        assert page.locator("#create-new").is_visible() and page.locator("#create-go").is_hidden()
        page.select_option("#create-token", tid)
        assert 200 * UNIT - int(read(f"/account/{me}")["balance"]) > UNIT // 10      # 0,1 RGC, plus les frais

        # ---- le cadenas : la page dit ce que dira la fiche, avec les seuils de la fiche
        lock = lambda level, text: page.locator(f"#create-lock-said.msg.{level}", has_text=text).wait_for()   # noqa: E731
        assert page.input_value("#create-days") == "180"
        lock("ok", "Rien à signaler")
        for days, level, text in (("30", "ok", "Rien à signaler"), ("29", "warn", "Moins de 30 jours : la fiche dira « cadenas court »"),
                                  ("7", "warn", "Moins de 30 jours"), ("6", "bad", "Moins de 7 jours : la fiche affichera une alerte"),
                                  ("0", "bad", "de 1 à 3650 jours"), ("3651", "bad", "de 1 à 3650 jours"),
                                  ("3650", "ok", "Rien à signaler"), ("dix", "bad", "de 1 à 3650 jours")):
            page.fill("#create-days", days)
            lock(level, text)
        page.click("#create-go")                                  # une durée fausse : rien n'est signé
        page.locator("#create .msg.bad:not(#create-lock-said)", has_text="de 1 à 3650 jours").wait_for()
        assert len(dialogs) == 1
        page.click("text=90 jours")
        assert page.input_value("#create-days") == "90"
        lock("ok", "Fin du cadenas : vers le")

        # ---- étape 1 : le contrat du pool, avec le code publié
        before = read("/status")["height"]
        page.click("#create-go")
        page.locator("#create-made").wait_for(timeout=90_000)
        assert laisse(page, "ATLAS", "Atlas Coin") == []
        assert len(dialogs) == 2 and "Créer le contrat du pool pour le jeton ATLAS" in dialogs[1]
        assert "(90 jours)" in dialogs[1] and "pas même toi" in dialogs[1] and "rien n’est encore bloqué" in dialogs[1]
        pool = page.locator("#create p.mono").inner_text().strip()
        sheet = read(f"/pool/{pool}")
        assert sheet["recognized"] is True and sheet["version"] == POOL_NAME and sheet["state"] == "created"
        assert sheet["creator"] == me and sheet["token"]["id"] == tid
        stamp = read(f"/block/{before}")["timestamp_ms"]          # l'heure de la chaîne au clic, à quelques blocs près
        assert stamp + 90 * DAY <= sheet["lock"]["until_ms"] < stamp + 90 * DAY + 60_000
        assert [x["address"] for x in read("/pool/list")["pools"]] == [pool]
        assert "Cadenas jusqu’au" in said("#create-lock") and "(89 jours)" in said("#create-lock")
        # « Mes pools » le connaît déjà, par le nœud : pas encore ouvert, et on peut le reprendre
        row(pool).locator(".mine-state", has_text="Pas encore ouvert : rien n’est bloqué.").wait_for()
        assert page.locator(".mine").count() == 1 and page.locator("#mine-none").count() == 0
        assert row(pool).locator("a").get_attribute("href") == "/pools#/" + pool
        assert row(pool).locator(".mine-extend-open, .mine-withdraw").count() == 0
        page.evaluate("document.getElementById('create-made').dataset.old = '1'")
        row(pool).locator(".mine-resume").click()
        page.locator("#create-made:not([data-old])").wait_for()     # l'étape est redessinée pour ce pool
        assert page.locator("#create p.mono").inner_text().strip() == pool
        assert page.locator("#create-send").is_hidden() and page.locator("#create-open").is_hidden()

        # ---- la liquidité : ce que la fiche dira de la part gardée, et le premier prix
        liquid = lambda level, text: page.locator(f"#create-said.msg.{level}", has_text=text).wait_for()   # noqa: E731
        page.fill("#create-tokens", "5")
        liquid("bad", "il faut déposer au moins 10 ATLAS")
        assert page.locator("#create-send").is_hidden()
        page.fill("#create-tokens", "2000000")
        liquid("bad", "tu ne détiens que")
        page.fill("#create-tokens", "400000")
        liquid("bad", "Tu gardes 60 % des jetons : la fiche affichera une alerte (plus de la moitié).")
        page.fill("#create-tokens", "500000")                     # la moitié pile : pas « plus de la moitié »
        liquid("warn", "Tu gardes 50 % des jetons : la fiche le signalera (plus de 20 %).")
        page.fill("#create-tokens", "800000")                     # 20 % pile : rien à signaler
        liquid("ok", "Tu gardes 20 % des jetons : rien à signaler sur la fiche.")
        page.fill("#create-tokens", "799999,99")
        liquid("warn", "la fiche le signalera")
        page.fill("#create-tokens", "600000")
        page.fill("#create-rgc", "20")
        liquid("warn", "Tu gardes 40 % des jetons")
        assert "Premier prix : 1 ATLAS = 0,000033333 RGC (30 000 ATLAS pour 1 RGC)." in said("#create-said")
        assert laisse(page, "ATLAS", "Atlas Coin") == []
        assert page.locator("#create-send").is_visible() and page.locator("#create-open").is_hidden()

        # ---- la page est fermée en route : au retour, le pool est retrouvé sur la chaîne
        page.reload()
        page.locator("#create-next", has_text="pour créer ton pool").wait_for()
        unlock()
        page.locator("#create-made").wait_for()
        assert page.locator("#create p.mono").inner_text().strip() == pool
        assert (page.input_value("#create-tokens"), page.input_value("#create-rgc")) == ("600000", "20")   # le brouillon
        page.evaluate("Object.keys(localStorage).filter(k => k.startsWith('regam-pool-brouillon')).forEach(k => localStorage.removeItem(k))")
        page.reload()
        unlock()
        page.locator("#create-made").wait_for()                   # sans brouillon : le pool est toujours là
        assert page.locator("#create p.mono").inner_text().strip() == pool
        assert (page.input_value("#create-tokens"), page.input_value("#create-rgc")) == ("", "")

        # ---- étape 2 : les jetons partent au pool
        page.fill("#create-tokens", "600000")
        page.click("#create-send")
        page.locator("#create-open:not([hidden])").wait_for(timeout=90_000)
        assert len(dialogs) == 3 and "Envoyer 600 000 ATLAS" in dialogs[2] and pool in dialogs[2]
        assert "tu peux renoncer et les reprendre" in dialogs[2]
        assert held(tid, pool) == 600_000 * 100 and held(tid, me) == 400_000 * 100
        assert plain(page.input_value("#create-tokens")) == "600 000" and page.locator("#create-send").is_hidden()
        assert "le pool en détient déjà 600 000" in said("#create")

        # ---- étape 3 : l'ouverture ; sans RGC ou avec trop, rien n'est signé
        page.click("#create-open")
        page.locator("#create .msg.bad:not(#create-said)", has_text="montant").wait_for()
        page.fill("#create-rgc", "99999")
        page.click("#create-open")
        page.locator("#create .msg.bad:not(#create-said)", has_text="solde insuffisant").wait_for()
        assert len(dialogs) == 3 and read(f"/pool/{pool}")["state"] == "created"
        page.fill("#create-rgc", "20")
        # le pool est relu au clic : s'il n'est plus à ouvrir, ou ne détient pas les jetons, rien n'est signé
        only_pool = re.compile(rf"/pool/{pool}$")
        answer = lambda body: (lambda r: r.fulfill(json=body))    # noqa: E731
        for changed, text in (({"state": "open"}, "ce pool n’est plus à ouvrir"), ({"recognized": False}, "ce pool n’est plus à ouvrir"),
                              ({"creator": read("/pool/list")["pools"][0]["address"]}, "ce pool n’est plus à ouvrir"),
                              ({"held": {"rgc": "0", "token": str(600_000 * 100 - 1)}}, "le pool ne détient pas encore ces jetons")):
            page.route(only_pool, answer({**read(f"/pool/{pool}"), **changed}))
            page.click("#create-open")
            page.locator("#create .msg.bad:not(#create-said)", has_text=text + ", rien n’est signé").wait_for()
            page.unroute(only_pool)
            page.fill("#create-rgc", "20")                        # (efface le message pour le tour suivant)
        assert len(dialogs) == 3
        page.click("#create-open")
        page.locator("#create-done").wait_for(timeout=90_000)
        assert laisse(page, "ATLAS", "Atlas Coin") == []
        assert len(dialogs) == 4 and "Je dépose 600 000 ATLAS et 20 RGC" in dialogs[3]
        assert "Premier prix : 1 ATLAS = 0,000033333 RGC (30 000 ATLAS pour 1 RGC)" in dialogs[3] and "pas même toi" in dialogs[3]
        assert "600 000 ATLAS et 20 RGC sous cadenas" in said("#create-done")
        assert page.get_attribute("#create-sheet", "href") == "/pools#/" + pool
        drafts = "Object.keys(localStorage).filter(k => k.startsWith('regam-pool-brouillon')).length"
        assert page.evaluate(drafts) == 0                         # le pool est ouvert : plus rien à retenir
        sheet = read(f"/pool/{pool}")
        assert sheet["state"] == "open" and sheet["buying"] is True and sheet["backed"] is True
        assert sheet["reserves"] == {"rgc": str(20 * UNIT), "token": str(600_000 * 100)}
        share = [s for s in sheet["signals"] if s["code"] == "creator_share"][0]
        assert (share["share_bp"], share["level"]) == (4_000, "warn")          # ce que la page avait annoncé
        assert [s["level"] for s in sheet["signals"] if s["code"] == "lock"] == ["ok"]

        # ---- « Mes pools » : la ligne du pool ouvert, le chemin de sa fiche, le cadenas qu'on repousse
        row(pool).locator(".mine-state", has_text="Ouvert, sous cadenas encore 89 jours (jusqu’au").wait_for()
        assert "Liquidité : 20 RGC." in said(f'.mine[data-pool="{pool}"] .mine-state')
        assert row(pool).locator("a").get_attribute("href") == "/pools#/" + pool
        assert row(pool).locator(".mine-withdraw").count() == 0 and row(pool).locator(".mine-resume").count() == 0
        assert row(pool).locator(".mine-extend").is_hidden()
        row(pool).locator(".mine-extend-open").click()
        assert row(pool).locator(".mine-days").input_value() == "30"
        row(pool).locator(".mine-next", has_text="Nouvelle fin du cadenas : vers le").wait_for()
        asked, until = len(dialogs), sheet["lock"]["until_ms"]
        for days, text in (("0", "les jours à ajouter : de 1 à 3650"), ("3651", "les jours à ajouter : de 1 à 3650"),
                           ("3600", "le cadenas ne peut pas dépasser 3650 jours à partir d’aujourd’hui, rien n’est signé")):
            row(pool).locator(".mine-days").fill(days)
            row(pool).locator(".mine-extend-go").click()
            row(pool).locator(".msg.bad", has_text=text).wait_for()
        for changed in ({"state": "closed"}, {"recognized": False}, {"creator": pool}):       # relu avant de signer
            page.route(only_pool, answer({**read(f"/pool/{pool}"), **changed}))
            row(pool).locator(".mine-days").fill("30")
            row(pool).locator(".mine-extend-go").click()
            row(pool).locator(".msg.bad", has_text="ce pool n’est plus ouvert, ou n’est pas à toi : rien n’est signé").wait_for()
            page.unroute(only_pool)
            row(pool).locator(".mine-days").fill("3651")
            row(pool).locator(".mine-extend-go").click()
            row(pool).locator(".msg.bad", has_text="les jours à ajouter").wait_for()
        assert len(dialogs) == asked and read(f"/pool/{pool}")["lock"]["until_ms"] == until
        row(pool).locator(".mine-days").fill("30")
        row(pool).locator(".mine-extend-go").click()
        page.locator("#mine-said", has_text="Le cadenas de ATLAS est repoussé jusqu’au").wait_for(timeout=90_000)
        assert laisse(page, "ATLAS", "Atlas Coin") == []
        assert not any(m in d for d in dialogs for m in MARKS)
        assert len(dialogs) == asked + 1 and "Repousser le cadenas du pool ATLAS" in dialogs[-1]
        assert "au lieu du" in dialogs[-1] and "pas même toi" in dialogs[-1] and "On ne peut pas revenir en arrière" in dialogs[-1]
        assert read(f"/pool/{pool}")["lock"]["until_ms"] == until + 30 * DAY       # trente jours de plus, exactement
        row(pool).locator(".mine-state", has_text="sous cadenas encore 119 jours").wait_for()
        # le cadenas tient : la liste n'offre pas de retirer ; et si une page le proposait quand même,
        # le pool est relu avant de signer, puis le contrat lui-même refuse
        mine_route = re.compile(rf"/pool/of/{me}$")
        ended = read(f"/pool/of/{me}")
        ended["pools"][0]["lock"] = {**ended["pools"][0]["lock"], "locked": False, "remaining_ms": 0, "until_ms": ended["now_ms"] - DAY}
        page.route(mine_route, answer(ended))
        page.click(".tabs button:text-is('Mes pools')")
        row(pool).locator(".mine-state", has_text="Le cadenas est terminé depuis le").wait_for()
        row(pool).locator(".mine-withdraw").click()
        row(pool).locator(".msg.bad", has_text="ce pool est encore sous cadenas jusqu’au").wait_for()
        assert len(dialogs) == asked + 1
        page.route(only_pool, answer({**read(f"/pool/{pool}"), "lock": ended["pools"][0]["lock"]}))
        row(pool).locator(".mine-withdraw").click()
        row(pool).locator(".msg.bad", has_text="Refusé par le contrat. Ce pool est encore sous cadenas.").wait_for(timeout=90_000)
        assert len(dialogs) == asked + 2 and "Retirer la liquidité du pool ATLAS" in dialogs[-1]
        page.unroute(only_pool)
        page.unroute(mine_route)
        assert read(f"/pool/{pool}")["state"] == "open" and held(tid, pool) == 600_000 * 100
        page.click(".tabs button:text-is('Mes pools')")
        row(pool).locator(".mine-state", has_text="sous cadenas encore 119 jours").wait_for()
        page.locator("#create-go:not([hidden])").wait_for()       # et, dessous, de quoi en créer un autre

        # ---- la fiche du pool créé : reconnu, sous cadenas, et on peut y acheter
        page.click(f'.mine[data-pool="{pool}"] a')
        page.wait_for_selector(".lock h2")
        assert "Contrat reconnu : PoolCadenas 1" in page.inner_text(".who")
        assert page.inner_text(".lock h2") == "La liquidité est sous cadenas encore 119 jours"
        out = regam("contract-call", "--rpc", url, "--key", faucet, "--to", pool, "--script",
                    os.path.join(EXAMPLES, "pool.rsc"), "--fn", "buy", "--params", "0", "--amount", "1", "--gas", "300000").stdout
        bought = re.search(r"transaction ([0-9a-f]{64})", out).group(1)
        wait_for(lambda: get(rpc, f"/receipt/{bought}")[0] == 200, timeout=60)
        assert read(f"/receipt/{bought}")["success"] is True and read(f"/pool/{pool}")["activity"]["trades"] == 1

        # ---- un second pool, puis on y renonce : les jetons reviennent, le contrat est fermé
        page.goto(url + "/portefeuille#/creer-pool")
        unlock()
        page.locator("#create-go:not([hidden])").wait_for()       # plus de pool en attente : le formulaire
        assert page.input_value("#create-token") == tid
        assert page.input_value("#create-days") == "180"          # rien ne reste du premier pool
        # la fin du cadenas se compte à l'heure de la chaîne : ici la chaîne « avance » de 5 jours
        ahead = read(f"/block/{read('/status')['height']}")["timestamp_ms"] + 5 * DAY
        blocks = re.compile(r"/block/\d+$")
        page.route(blocks, lambda r: r.fulfill(json={"timestamp_ms": ahead}))
        page.fill("#create-days", "25")
        page.click("#create-go")
        page.locator("#create-made").wait_for(timeout=90_000)
        assert laisse(page, "ATLAS", "Atlas Coin") == []
        page.unroute(blocks)
        second = page.locator("#create p.mono").inner_text().strip()
        assert "(25 jours)" in dialogs[-1] and read(f"/pool/{second}")["lock"]["until_ms"] == ahead + 25 * DAY
        assert second != pool and "(29 jours)" in said("#create-lock") and "cadenas court" in said("#create-lock")
        assert (page.input_value("#create-tokens"), page.input_value("#create-rgc")) == ("", "")
        page.fill("#create-tokens", "1000")
        page.click("#create-send")
        page.locator("#create-open:not([hidden])").wait_for(timeout=90_000)
        assert held(tid, second) == 1_000 * 100
        page.fill("#create-tokens", "999")
        page.locator("#create-said.msg.bad", has_text="le pool détient déjà 1 000 ATLAS : dépose au moins autant").wait_for()
        assert laisse(page, "ATLAS", "Atlas Coin") == []
        assert page.locator("#create-send").is_hidden() and page.locator("#create-open").is_hidden()
        page.fill("#create-tokens", "1500")                       # un complément : seule la différence part
        page.click("#create-send")
        page.locator("#create-send").wait_for(state="hidden", timeout=90_000)
        page.locator("#create-open:not([hidden])").wait_for(timeout=90_000)
        assert "Envoyer 500 ATLAS" in dialogs[-1] and held(tid, second) == 1_500 * 100
        # un pool créé puis oublié jusqu'après sa date : il ne peut plus ouvrir, il reste à y renoncer
        late = read(f"/pool/{second}")
        late["lock"] = {**late["lock"], "until_ms": late["now_ms"]}
        only_second = re.compile(rf"/pool/{second}$")
        page.route(only_second, lambda r: r.fulfill(json=late))
        page.reload()
        unlock()
        page.locator("#create-said.msg.bad", has_text="La date du cadenas est passée : ce pool ne peut plus être ouvert").wait_for()
        assert page.locator("#create-open").is_hidden() and page.locator("#create-send").is_hidden()
        assert page.locator("#create-quit").is_visible()
        page.unroute(only_second)
        # le portefeuille juge sur « recognized » : une réponse qui dirait « pas reconnu » tout en
        # donnant un créateur et un état n'est pas reprise comme un pool à ouvrir
        page.route(only_second, answer({**read(f"/pool/{second}"), "recognized": False}))
        page.reload()
        unlock()
        page.locator("#create-go:not([hidden])").wait_for()
        assert page.locator("#create-made").count() == 0
        page.unroute(only_second)
        page.reload()
        unlock()
        page.locator("#create-open:not([hidden])").wait_for()
        asked = len(dialogs)
        page.click("#create-quit")
        page.locator("#create-go:not([hidden])").wait_for(timeout=90_000)
        assert len(dialogs) == asked + 1 and "Renoncer au pool" in dialogs[-1] and "te reviennent" in dialogs[-1]
        assert page.evaluate(drafts) == 0
        assert read(f"/pool/{second}")["state"] == "closed" and held(tid, second) == 0
        assert held(tid, me) == 400_000 * 100
        assert [x["address"] for x in read("/pool/list")["pools"]] == [second, pool]
        row(second).locator(".mine-state", has_text="Fermé.").wait_for()          # « Mes pools » : deux lignes
        assert page.locator(".mine").count() == 2 and row(second).locator("button").count() == 0
        assert [x["address"] for x in read(f"/pool/of/{me}")["pools"]] == [second, pool]

        # ---- un troisième pool, au cadenas très court : une fois la date passée, on retire la liquidité
        # (la chaîne « recule » d'un jour moins 45 secondes : un cadenas d'un jour finit dans 45 secondes)
        back = read(f"/block/{read('/status')['height']}")["timestamp_ms"] - DAY + 45_000
        page.route(blocks, lambda r: r.fulfill(json={"timestamp_ms": back}))
        page.fill("#create-days", "1")
        page.click("#create-go")
        page.locator("#create-made").wait_for(timeout=90_000)
        assert laisse(page, "ATLAS", "Atlas Coin") == []
        page.unroute(blocks)
        third = page.locator("#create p.mono").inner_text().strip()
        assert read(f"/pool/{third}")["lock"]["until_ms"] == back + DAY
        page.fill("#create-tokens", "1000")
        page.fill("#create-rgc", "1")
        page.click("#create-send")
        page.locator("#create-open:not([hidden])").wait_for(timeout=90_000)
        page.click("#create-open")
        page.locator("#create-done").wait_for(timeout=90_000)
        assert laisse(page, "ATLAS", "Atlas Coin") == []
        assert read(f"/pool/{third}")["state"] == "open" and page.locator(".mine").count() == 3
        assert row(third).locator(".mine-withdraw").count() == 0                   # encore sous cadenas
        wait_for(lambda: read(f"/pool/{third}")["lock"]["locked"] is False, timeout=90)
        assert read(f"/pool/{third}")["buying"] is False
        page.click(".tabs button:text-is('Mes pools')")
        row(third).locator(".mine-state", has_text="Le cadenas est terminé depuis le").wait_for()
        assert "tu peux retirer la liquidité" in said(f'.mine[data-pool="{third}"] .mine-state')
        rgc_before, asked = int(read(f"/account/{me}")["balance"]), len(dialogs)
        row(third).locator(".mine-withdraw").click()
        page.locator("#mine-said", has_text="La liquidité de ATLAS t’est revenue. Ce pool est fermé.").wait_for(timeout=90_000)
        assert len(dialogs) == asked + 1 and "Retirer la liquidité du pool ATLAS" in dialogs[-1]
        assert "1 RGC et 1 000 ATLAS" in dialogs[-1] and "fermé pour toujours" in dialogs[-1]
        closed = read(f"/pool/{third}")
        assert closed["state"] == "closed" and closed["held"] == {"rgc": "0", "token": "0"}
        assert held(tid, me) == 400_000 * 100 and int(read(f"/account/{me}")["balance"]) > rgc_before + UNIT * 99 // 100
        row(third).locator(".mine-state", has_text="Fermé.").wait_for()
        assert row(third).locator("button").count() == 0 and row(pool).locator(".mine-extend-open").count() == 1
        from collections import Counter
        kinds = Counter(t["kind"] for t in read(f"/history/{me}")["txs"])
        # reçu ; le jeton ; 4 envois de jetons ; 3 contrats ; ouvrir ×2, repousser, retrait refusé, renoncer, retirer
        assert kinds == {1: 1, 5: 1, 6: 4, 15: 3, 16: 6}

        # ---- sans lien, le portefeuille d'un créateur garde « Mes pools » à portée, sans l'ouvrir d'office
        page.goto(url + "/portefeuille")
        page.reload()
        unlock()
        page.locator(".tabs button:text-is('Mes pools')").wait_for()
        assert page.locator(".tabs button.on").inner_text() == "Envoyer"
        # un lien connu suivi dans la page ouverte : pas de rechargement, pas de mot de passe
        page.evaluate("location.hash = '#/mes-pools'")
        page.locator(".tabs button.on:text-is('Mes pools')").wait_for()
        row(pool).wait_for()
        assert page.locator("input[type=password]").count() == 0
        # un lien que cette page ne connaît pas (un onglet resté ouvert pendant une mise à jour) :
        # elle se recharge une fois, pour laisser une version plus récente le reconnaître
        page.evaluate("location.hash = '#/un-lien-de-demain'")
        page.locator("input[type=password]").wait_for()
        assert page.evaluate("location.hash") == "#/un-lien-de-demain"
        unlock()
        page.locator(".tabs button.on:text-is('Envoyer')").wait_for()             # pas de boucle : une seule fois
        assert not errors, errors

        # ---- sans https, pas de portefeuille : la page des pools le dit à la place du bouton
        plain_ctx = browser.new_context(locale="fr-FR")
        plain_ctx.add_init_script("Object.defineProperty(window, 'isSecureContext', {get: () => false})")
        other = plain_ctx.new_page()
        other.goto(url + "/pools")
        other.locator("#create-insecure", has_text="adresse en https").wait_for()
        assert other.locator("#create").count() == 0
        # un réseau sans les jetons joints aux appels n'a pas de pool : pas de porte
        status = {**read("/status"), "call_tokens": False}
        other.route("**/status", lambda r: r.fulfill(json=status))
        other.goto(url + "/pools")
        other.wait_for_selector(".list .item")
        assert other.locator("#makers").is_hidden()
        browser.close()
