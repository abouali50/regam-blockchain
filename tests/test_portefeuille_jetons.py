"""The tab "Jetons" of the wallet page: native tokens and unique pieces held by the
address, a token sent and a piece given from the browser, accepted by the chain.
Needs Playwright and Chromium; skipped where they are missing. Author: Aziz Mernissi."""
import json
import os
import re

import pytest

from regam.crypto import KeyPair, format_address

from test_cli import free_base_port, get, procs, regam, start_node, wait_for  # noqa: F401
from test_traduction import MARKS, garde, laisse, traduit

playwright = pytest.importorskip("playwright.sync_api")


def test_tokens_and_pieces_in_the_browser(tmp_path, procs):
    net = str(tmp_path / "net")
    base = free_base_port(10)
    regam("init", "--dir", net, "--base-port", str(base), "--block-time-ms", "200")
    for i in range(1, 5):
        start_node(procs, os.path.join(net, f"node{i}"))
    rpc = base + 1
    url = f"http://127.0.0.1:{rpc}"
    wait_for(lambda: json.loads(get(rpc, "/status")[2])["height"] >= 3, timeout=60)
    faucet = os.path.join(net, "faucet.json")
    read = lambda path: json.loads(get(rpc, path)[2])
    other = format_address(KeyPair.generate().address)

    with playwright.sync_playwright() as p:
        try:
            browser = p.chromium.launch()
        except Exception as e:                       # no browser on this machine
            pytest.skip(f"Chromium absent: {e}")
        page = browser.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        dialogs = []
        page.on("dialog", lambda d: (dialogs.append(d.message), d.accept()))
        page.goto(url + "/portefeuille")
        page.click("text=Créer un portefeuille")
        address = page.locator("p.mono").inner_text().strip()
        page.check("#copied")
        page.click("text=Continuer")
        page.fill("input >> nth=0", "mot-de-passe-solide")
        page.fill("input >> nth=1", "mot-de-passe-solide")
        page.click("text=Enregistrer dans ce navigateur")
        page.wait_for_selector("text=Mon adresse")

        # the network has native tokens: the tab is there, and empty for a new address
        page.click("button:text-is('Jetons')")
        page.wait_for_selector("text=Aucun jeton pour l’instant.")
        page.wait_for_selector("text=Aucune pièce pour l’instant.")

        # a token with 2 decimals and a piece arrive, and some REGAM for the fees
        regam("send", "--rpc", url, "--key", faucet, "--to", address, "--amount", "5")
        out = regam("token-create", "--rpc", url, "--key", faucet, "--symbol", "TEST",
                    "--name", "Jeton de test", "--supply", "1000", "--decimals", "2").stdout
        tid = re.search(r"identifiant du jeton : ([0-9a-f]{64})", out).group(1)
        out = regam("collection-create", "--rpc", url, "--key", faucet, "--symbol", "ACTES",
                    "--name", "Actes de test").stdout
        cid = re.search(r"identifiant de la collection : ([0-9a-f]{64})", out).group(1)
        wait_for(lambda: get(rpc, f"/collection/{cid}")[0] == 200, timeout=60)
        regam("token-send", "--rpc", url, "--key", faucet, "--token", tid, "--to", address,
              "--amount", "250,5")
        regam("nft-mint", "--rpc", url, "--key", faucet, "--collection", cid, "--to", address,
              "--label", "Acte n° 1")
        wait_for(lambda: read(f"/assets/{address}")["pieces"] and read(f"/assets/{address}")["tokens"],
                 timeout=60)

        page.click("button:text-is('Actualiser')")
        page.wait_for_selector("text=TEST — Jeton de test")
        row = page.locator(".asset", has_text="TEST — Jeton de test")
        assert "250,5 TEST" in row.inner_text() and "quantité fixe" in row.inner_text()
        assert tid[:10] in row.inner_text()              # the id is what tells two tokens apart
        piece = page.locator(".asset", has_text="ACTES n° 1")
        assert "Acte n° 1" in piece.inner_text() and "Actes de test" in piece.inner_text()
        # ce qu'une traduction automatique a changé le 14 décembre 2026 : le symbole et la quantité
        kept = garde(page)
        assert "250,5 TEST" in kept and "TEST" in kept and "Jeton de test" in kept and "ACTES n° 1" in kept
        assert laisse(page, "TEST", "Jeton de test", "ACTES", "Acte n° 1", "Actes de test") == []

        # refusals before anything is signed
        row.locator("button:text-is('Envoyer')").click()
        row.locator("input[placeholder='RG…']").fill(other)
        for bad, why in [("250,51", "supérieure"), ("0", "positif"), ("1,234", "2 décimales"), ("abc", "invalide")]:
            row.locator("input[placeholder='0']").fill(bad)
            row.get_by_role("button", name="Envoyer TEST", exact=True).click()
            row.locator(f".msg.bad:has-text('{why}')").wait_for()
        assert not dialogs                               # nothing was offered for signing
        assert laisse(page, "TEST", "Jeton de test", "ACTES") == []     # le formulaire ouvert non plus

        # a token sent from the browser
        row.locator("input[placeholder='0']").fill("100,25")
        row.get_by_role("button", name="Envoyer TEST", exact=True).click()
        page.wait_for_selector("text=Transmise au réseau")
        assert "100,25 TEST" in dialogs[-1] and other in dialogs[-1] and tid[:10] in dialogs[-1]
        wait_for(lambda: read(f"/token/{tid}/{other}")["balance"] == "10025", timeout=60)
        assert read(f"/token/{tid}/{address}")["balance"] == "15025"

        # a piece given from the browser
        page.click("button:text-is('Actualiser')")
        page.wait_for_selector("text=150,25 TEST")
        piece = page.locator(".asset", has_text="ACTES n° 1")
        piece.locator("button:text-is('Donner')").click()
        piece.locator("input[placeholder='RG…']").fill(other)
        piece.get_by_role("button", name="Donner ACTES n° 1", exact=True).click()
        piece.locator("text=Transmise au réseau").wait_for()
        assert "ACTES n° 1" in dialogs[-1] and "définitif" in dialogs[-1]
        wait_for(lambda: read(f"/collection/{cid}/1")["owner"] == other, timeout=60)
        page.click("button:text-is('Actualiser')")
        page.wait_for_selector("text=Aucune pièce pour l’instant.")
        assert [q["number"] for q in read(f"/assets/{other}")["pieces"]] == [1]

        # the history names what happened, and shows no REGAM amount for a token
        page.click("button:text-is('Historique')")
        page.wait_for_selector("text=Envoi de jeton")
        page.wait_for_selector("text=Jeton reçu")
        page.wait_for_selector("text=Pièce reçue")
        page.wait_for_selector("text=Don d’une pièce")
        shown = page.inner_text("body").replace("\u202f", " ").replace("\xa0", " ")
        assert "25 050" not in shown and "10 025" not in shown and "− 0 RGC" not in shown

        # un traducteur réécrit toute la page : les jetons se lisent toujours, et les onglets marchent
        # encore (un onglet se reconnaît à sa marque, pas à son texte)
        assert laisse(page, "TEST", "Jeton de test", "ACTES") == []
        assert traduit(page) > 10
        assert page.locator(".tabs button", has_text="Jetons").count() == 0      # le traducteur est passé
        page.click(".tabs [data-tab='Jetons']")
        page.locator(".tabs button.on[data-tab='Jetons']").wait_for()
        row = page.locator(".asset", has_text="150,25 TEST")
        row.wait_for()
        assert "Jeton de test" in row.inner_text() and tid[:10] in row.inner_text()
        assert laisse(page, "TEST", "Jeton de test") == []
        assert not any(m in d for d in dialogs for m in MARKS)

        # the explorer names the same transactions
        page.goto(url + "/#/adresse/" + other)
        page.wait_for_selector("text=Envoi de jeton")
        page.wait_for_selector("text=Don d’une pièce")
        body = page.inner_text("body").replace("\u202f", " ").replace("\xa0", " ")
        assert "10 025 unités · jeton " + tid[:6] in body and "n° 1" in body
        assert "10\u202f025" in garde(page) and other in garde(page) and laisse(page) == []
        assert any(k == tid[:6] + "…" + tid[-6:] for k in garde(page))   # l'identifiant abrégé du jeton
        assert not errors
        browser.close()
