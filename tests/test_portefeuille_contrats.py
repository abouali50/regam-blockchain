"""The tab "Contrats" of the wallet page: a REGAM Script contract deployed and called
from the browser, by name, with the description written by "regam script-compile".
Needs Playwright and Chromium; skipped where they are missing. Author: Aziz Mernissi."""
import json
import os

import pytest

from regam.rsvm.script import compile_script

from test_cli import free_base_port, get, procs, regam, start_node, wait_for  # noqa: F401
from test_traduction import MARKS, garde, laisse, ouvert, traduit

playwright = pytest.importorskip("playwright.sync_api")
EXAMPLES = os.path.join(os.path.dirname(__file__), "..", "docs", "exemples-rsvm")


def _package(name: str) -> str:
    with open(os.path.join(EXAMPLES, name), encoding="utf-8") as f:
        return json.dumps(compile_script(f.read()).package())


def test_deploy_and_call_a_contract_from_the_browser(tmp_path, procs):
    net = str(tmp_path / "net")
    base = free_base_port(10)
    regam("init", "--dir", net, "--base-port", str(base), "--block-time-ms", "300")
    for i in range(1, 5):
        start_node(procs, os.path.join(net, f"node{i}"))
    rpc = base + 1
    url = f"http://127.0.0.1:{rpc}"
    wait_for(lambda: json.loads(get(rpc, "/status")[2])["height"] >= 3, timeout=60)
    faucet = os.path.join(net, "faucet.json")

    with playwright.sync_playwright() as p:
        try:
            browser = p.chromium.launch()
        except Exception as e:                       # no browser on this machine
            pytest.skip(f"Chromium absent: {e}")
        page = browser.new_page()
        errors, dialogs = [], []
        page.on("pageerror", lambda e: errors.append(str(e)))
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
        regam("send", "--rpc", url, "--key", faucet, "--to", address, "--amount", "20")
        wait_for(lambda: int(json.loads(get(rpc, f"/account/{address}")[2])["balance"]) > 0, timeout=60)

        # the network has contracts: the tab is there
        page.click("button:text-is('Contrats')")
        page.wait_for_selector("text=Charger le texte collé")
        page.fill("textarea", "pas du json")
        page.click("text=Charger le texte collé")
        page.wait_for_selector("text=fichier illisible")

        # the vault (coffre.rsc): deployed from the browser, its owner given as argument
        page.fill("textarea", _package("coffre.rsc"))
        page.click("text=Charger le texte collé")
        page.wait_for_selector("text=Déployer ce contrat")
        page.fill("input[placeholder^='RG…'] >> nth=0", address)          # owner = me
        page.fill("input[placeholder='0 (facultatif)']", "2")
        page.click("button:text-is('Déployer')")
        page.wait_for_selector("text=Contrat déployé à l’adresse", timeout=90_000)
        assert any("Déployer le contrat Coffre avec 2 RGC" in m for m in dialogs)
        contract = page.locator("text=Contrat déployé à l’adresse").inner_text().split("adresse ")[1].split(" ")[0]
        assert json.loads(get(rpc, f"/contract/{contract}")[2])["balance"] == str(2 * 10 ** 9)

        # a read: free, nothing signed
        n = len(dialogs)
        block = page.locator(".fnc", has_text="stats()")
        block.locator("button:text-is('Lire')").click()
        block.locator("text=stats = 0").wait_for()
        # le nom du contrat, ses fonctions, son adresse : rien à la merci d'une traduction automatique
        assert contract in garde(page) and "Coffre" in garde(page) and laisse(page, "Coffre") == []
        kept = garde(page)
        assert "stats" in kept and any(k.startswith("withdraw(u256)") for k in kept)
        assert ouvert(page, ".fnc .msg.ok") == "="                    # « stats = 0 » : le nom et la valeur sont des données
        assert ouvert(page, ".fnc > b, .fn label:has(+ input[placeholder^='nombre'])") == ""
        assert len(dialogs) == n

        # withdraw 1 RGC as the owner: signed, and the contract pays
        block = page.locator(".fnc", has_text="withdraw(u256)")
        block.locator("input").first.fill("1 rgc")
        block.locator("button:text-is('Envoyer')").click()
        block.locator("text=Fait (gas utilisé").wait_for(timeout=90_000)
        assert json.loads(get(rpc, f"/contract/{contract}")[2])["balance"] == str(10 ** 9)

        # more than it holds: refused by the contract, with its message
        block.locator("input").first.fill("5 rgc")
        block.locator("button:text-is('Envoyer')").click()
        block.locator("text=Refusé par le contrat : not enough").wait_for(timeout=90_000)

        # a typing mistake is refused before anything is signed
        n = len(dialogs)
        block.locator("input").first.fill("beaucoup")
        block.locator("button:text-is('Envoyer')").click()
        block.locator("text=amount : nombre entier attendu").wait_for()
        assert len(dialogs) == n
        assert laisse(page, "Coffre") == [] and not any(m in d for d in dialogs for m in MARKS)
        assert "amount" not in ouvert(page, ".fnc .msg.bad")
        assert not errors, errors
        browser.close()


def test_buy_from_the_pool_and_sell_back_from_the_browser(tmp_path, procs):
    """The pool with a lock (docs/POOL.md) used from the wallet page: a purchase paid in
    RGC, the token bought shown in the tab « Jetons », then a sale with the tokens joined
    to the call (rule CALL_TOKENS), all signed in the browser."""
    import re
    import time
    net = str(tmp_path / "net")
    base = free_base_port(10)
    regam("init", "--dir", net, "--base-port", str(base), "--block-time-ms", "300")
    for i in range(1, 5):
        start_node(procs, os.path.join(net, f"node{i}"))
    rpc = base + 1
    url = f"http://127.0.0.1:{rpc}"
    wait_for(lambda: json.loads(get(rpc, "/status")[2])["height"] >= 3, timeout=60)
    faucet = os.path.join(net, "faucet.json")
    source = os.path.join(EXAMPLES, "pool.rsc")

    def receipt(out: str) -> dict:
        tx_hash = re.search(r"transaction ([0-9a-f]{64})", out).group(1)
        wait_for(lambda: get(rpc, f"/receipt/{tx_hash}")[0] == 200, timeout=60)
        return json.loads(get(rpc, f"/receipt/{tx_hash}")[2])

    held = lambda who: int(json.loads(get(rpc, f"/token/{tid}/{who}")[2])["balance"]) \
        if get(rpc, f"/token/{tid}/{who}")[0] == 200 else 0

    # the creator (the faucet key) sets the pool up by the command line
    out = regam("token-create", "--rpc", url, "--key", faucet, "--symbol", "POOL",
                "--name", "Jeton du pool", "--supply", "1 000 000", "--decimals", "0").stdout
    tid = re.search(r"identifiant du jeton : ([0-9a-f]{64})", out).group(1)
    wait_for(lambda: get(rpc, f"/token/{tid}")[0] == 200, timeout=60)
    until = int(time.time() * 1000) + 30 * 86_400_000
    out = regam("contract-deploy", "--rpc", url, "--key", faucet, "--runtime", source,
                "--args", f"0x{tid} {until}", "--gas", "1500000").stdout
    pool = re.search(r"adresse du contrat : (RG[0-9a-f]+)", out).group(1)
    assert receipt(out)["success"] is True
    regam("token-send", "--rpc", url, "--key", faucet, "--token", tid, "--to", pool, "--amount", "100 000")
    wait_for(lambda: held(pool) == 100_000, timeout=60)
    assert receipt(regam("contract-call", "--rpc", url, "--key", faucet, "--to", pool, "--script", source,
                         "--fn", "open", "--params", "100000", "--amount", "1000",
                         "--gas", "300000").stdout)["success"] is True

    with playwright.sync_playwright() as p:
        try:
            browser = p.chromium.launch()
        except Exception as e:                       # no browser on this machine
            pytest.skip(f"Chromium absent: {e}")
        page = browser.new_page()
        errors, dialogs = [], []
        page.on("pageerror", lambda e: errors.append(str(e)))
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
        regam("send", "--rpc", url, "--key", faucet, "--to", address, "--amount", "30")
        wait_for(lambda: int(json.loads(get(rpc, f"/account/{address}")[2])["balance"]) > 0, timeout=60)

        page.click("button:text-is('Contrats')")
        page.wait_for_selector("text=Charger le texte collé")
        page.fill("textarea", _package("pool.rsc"))
        page.click("text=Charger le texte collé")
        page.wait_for_selector("text=Utiliser un contrat déployé")
        at = page.locator("input[placeholder='RG… (adresse du contrat)']")
        at.fill(pool)
        at.blur()

        # the price, read for free; then a purchase for 10 RGC
        block = page.locator(".fnc", has_text="quote_buy(u256)")
        block.locator("input").first.fill("10 rgc")
        block.locator("button:text-is('Lire')").click()
        block.locator("text=quote_buy = 987").wait_for()
        block = page.locator(".fnc", has_text="buy(u256)").first
        block.locator("input").first.fill("987")
        block.locator("input[placeholder='REGAM envoyés (RGC)']").fill("10")
        block.locator("button:text-is('Envoyer')").click()
        block.locator("text=Fait (gas utilisé").wait_for(timeout=90_000)
        assert "résultat : 987" in block.inner_text()
        assert held(address) == 987

        # the tab « Jetons » shows the token bought from the contract
        page.click("button:text-is('Jetons')")
        page.wait_for_selector("text=POOL", timeout=30_000)
        page.click("button:text-is('Contrats')")
        page.wait_for_selector("text=Utiliser un contrat déployé")
        page.locator("input[placeholder='RG… (adresse du contrat)']").fill(pool)

        # selling 500 of them: the tokens are joined to the call, one transaction
        block = page.locator(".fnc", has_text="sell(u256)").first
        assert "accepte des jetons joints à l’appel" in block.inner_text()
        block.locator("input").first.fill("0")
        token_input = block.locator("input[placeholder^='identifiant du jeton']")
        quantity = block.locator("input[placeholder^='quantité jointe']")
        n = len(dialogs)
        token_input.fill("pas-un-identifiant")
        quantity.fill("500")
        block.locator("button:text-is('Envoyer')").click()
        block.locator("text=identifiant du jeton : 64 caractères").wait_for()
        assert len(dialogs) == n                     # nothing was signed
        token_input.fill(tid)
        before = int(json.loads(get(rpc, f"/account/{address}")[2])["balance"])
        block.locator("button:text-is('Envoyer')").click()
        block.locator("text=Fait (gas utilisé").wait_for(timeout=90_000)
        assert any("avec 500 POOL joints à l’appel" in m for m in dialogs)
        assert held(address) == 487 and held(pool) == 100_000 - 487
        gained = int(json.loads(get(rpc, f"/account/{address}")[2])["balance"]) - before
        assert 4 * 10 ** 9 < gained < 6 * 10 ** 9     # about 5 RGC for 500 tokens

        # more tokens than the wallet holds: refused before anything moves
        quantity.fill("5000")
        block.locator("button:text-is('Envoyer')").click()
        block.locator("text=Refusé").wait_for(timeout=90_000)
        assert held(address) == 487

        # the history names both calls, with the contract and the REGAM sent
        page.click("button:text-is('Historique')")
        page.wait_for_selector("text=Appel de contrat avec jetons", timeout=30_000)
        text = page.locator("#app").inner_text() if page.locator("#app").count() else page.inner_text("body")
        assert "Appel de contrat avec jetons" in text and "Appel de contrat" in text
        assert "− 10 RGC" in text and pool[:14] in text
        assert not errors, errors

        # the node says which tokens came with the call, apart from "token" and "amount"
        rows = json.loads(get(rpc, f"/history/{address}")[2])["txs"]
        sale = next(t for t in rows if t["kind"] == 17)
        assert sale["joined_token"] == tid and sale["joined_amount"] == "500"
        assert sale["token"] is None and sale["amount"] == "0" and sale["to"] == pool
        assert all("joined_token" not in t for t in rows if t["kind"] != 17)

        # and the explorer shows them in the block of the sale
        page.goto(url + "/#/bloc/" + str(sale["height"]))
        page.wait_for_selector("text=Appel de contrat avec jetons", timeout=30_000)
        row = page.locator("tr", has_text="Appel de contrat avec jetons").inner_text()
        assert "500 unités · jeton" in row and "type 17" not in row
        # l'explorateur sous un traducteur qui réécrit tout ce qu'il a le droit de lire
        assert laisse(page) == []
        assert traduit(page) > 10
        row = page.locator("tr", has_text=tid[:6]).inner_text()
        assert "500" in row and "unités" not in row and pool[:10] in row
        assert not errors, errors
        browser.close()


def test_join_a_unique_piece_to_a_call_from_the_browser(tmp_path, procs):
    """Le marché de pièces d'exemple (marche-nft.rsc) depuis le portefeuille : la pièce du
    portefeuille est choisie dans une liste et jointe à l'appel de sell (règle
    CONTRACT_NFTS) ; elle passe au contrat, puis withdraw la rend."""
    import re
    net = str(tmp_path / "net")
    base = free_base_port(10)
    regam("init", "--dir", net, "--base-port", str(base), "--block-time-ms", "300")
    for i in range(1, 5):
        start_node(procs, os.path.join(net, f"node{i}"))
    rpc = base + 1
    url = f"http://127.0.0.1:{rpc}"
    wait_for(lambda: json.loads(get(rpc, "/status")[2])["height"] >= 3, timeout=60)
    assert json.loads(get(rpc, "/status")[2])["contract_nfts"] is True
    faucet = os.path.join(net, "faucet.json")

    with playwright.sync_playwright() as p:
        try:
            browser = p.chromium.launch()
        except Exception as e:                       # no browser on this machine
            pytest.skip(f"Chromium absent: {e}")
        page = browser.new_page()
        errors, dialogs = [], []
        page.on("pageerror", lambda e: errors.append(str(e)))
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
        regam("send", "--rpc", url, "--key", faucet, "--to", address, "--amount", "20")
        # a collection of the faucet, and two pieces given to the wallet of the browser
        out = regam("collection-create", "--rpc", url, "--key", faucet, "--symbol", "ART", "--name", "Tableaux").stdout
        cid = re.search(r"\b[0-9a-f]{64}\b", out).group(0)
        wait_for(lambda: get(rpc, f"/collection/{cid}")[0] == 200, timeout=60)
        for label in ("Lever de soleil", "Nuit"):
            regam("nft-mint", "--rpc", url, "--key", faucet, "--collection", cid, "--to", address, "--label", label)
        owner = lambda n: json.loads(get(rpc, f"/collection/{cid}/{n}")[2]).get("owner")   # noqa: E731
        wait_for(lambda: owner(2) == address, timeout=60)

        page.click("button:text-is('Contrats')")
        page.wait_for_selector("text=Charger le texte collé")
        page.fill("textarea", _package("marche-nft.rsc"))
        page.click("text=Charger le texte collé")
        page.wait_for_selector("text=Déployer ce contrat")
        page.click("button:text-is('Déployer')")
        page.wait_for_selector("text=Contrat déployé à l’adresse", timeout=90_000)
        market = page.locator("text=Contrat déployé à l’adresse").inner_text().split("adresse ")[1].split(" ")[0]

        # sell: the only function that takes a piece; the pieces of the wallet are listed
        block = page.locator(".fnc", has_text="sell(u256)")
        assert "accepte une pièce unique (NFT) jointe à l’appel" in block.inner_text()
        assert page.locator("select.piece-jointe").count() == 1
        pick = block.locator("select.piece-jointe")
        pick.locator("option", has_text="ART n° 2").wait_for(state="attached")
        assert pick.locator("option").count() == 3                       # aucune, la 1, la 2

        # without a piece joined the contract refuses, and says why
        block.locator("input").first.fill("3 rgc")
        block.locator("button:text-is('Envoyer')").click()
        block.locator("text=Refusé par le contrat : join the piece to sell").wait_for(timeout=90_000)

        # with the piece 2 joined: it goes to the contract with the call
        pick.select_option(f"{cid}:2")
        block.locator("button:text-is('Envoyer')").click()
        block.locator("text=Fait (gas utilisé").wait_for(timeout=90_000)
        assert any("avec la pièce ART n° 2 jointe à l’appel" in m and "revient si l’appel échoue" in m for m in dialogs)
        assert owner(2) == market and owner(1) == address
        sent = [t for t in json.loads(get(rpc, f"/history/{address}")[2])["txs"] if t["kind"] == 18]
        assert len(sent) == 1 and sent[0]["joined_collection"] == cid and sent[0]["joined_piece"] == 2

        # the price is recorded; a piece that is no longer in the wallet is not sent twice
        look = page.locator(".fnc", has_text="price_of(u256,u256)")
        look.locator("input >> nth=0").fill("0x" + cid)
        look.locator("input >> nth=1").fill("2")
        look.locator("button:text-is('Lire')").click()
        look.locator("text=price_of = 3").wait_for()
        n = len(dialogs)
        block.locator("button:text-is('Envoyer')").click()
        block.locator("text=cette pièce n’est plus dans ce portefeuille").wait_for()
        assert len(dialogs) == n                                         # nothing was signed

        # a wrong price with the piece 1: refused by the contract, the piece comes back
        pick.select_option(f"{cid}:1")
        block.locator("input").first.fill("0")
        block.locator("button:text-is('Envoyer')").click()
        block.locator("text=Refusé par le contrat : price must not be zero").wait_for(timeout=90_000)
        assert owner(1) == address

        # the seller takes the piece 2 back
        back = page.locator(".fnc", has_text="withdraw(u256,u256)")
        back.locator("input >> nth=0").fill("0x" + cid)
        back.locator("input >> nth=1").fill("2")
        back.locator("button:text-is('Envoyer')").click()
        back.locator("text=Fait (gas utilisé").wait_for(timeout=90_000)
        assert owner(2) == address
        assert not errors, errors
        browser.close()
