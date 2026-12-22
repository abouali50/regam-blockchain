"""The wallet page (GET /portefeuille): a key made in the browser, a transfer and a
deposit signed in the browser, accepted by the chain. Needs Playwright and Chromium;
skipped where they are missing. Author: Aziz Mernissi."""
import json
import os
import urllib.request

import pytest

from regam.crypto import KeyPair, format_address

from test_cli import free_base_port, get, procs, regam, start_node, wait_for  # noqa: F401
from test_traduction import MARKS, garde, laisse, ouvert

playwright = pytest.importorskip("playwright.sync_api")


def test_wallet_in_the_browser(tmp_path, procs):
    net = str(tmp_path / "net")
    base = free_base_port(10)
    regam("init", "--dir", net, "--base-port", str(base), "--block-time-ms", "200",
          "--epoch-blocks", "40", "--puzzle-bits", "2")
    for i in range(1, 5):
        start_node(procs, os.path.join(net, f"node{i}"))
    gw = str(tmp_path / "public")
    regam("passerelle", "--from", os.path.join(net, "node1"), "--home", gw,
          "--p2p-port", str(base + 8), "--rpc-port", str(base + 9))
    start_node(procs, gw)
    rpc = base + 9
    url = f"http://127.0.0.1:{rpc}"
    wait_for(lambda: json.loads(get(rpc, "/status")[2])["height"] >= 3, timeout=60)

    with urllib.request.urlopen(url + "/portefeuille", timeout=5) as resp:
        assert resp.status == 200
        csp = resp.headers["Content-Security-Policy"]
    assert "connect-src 'self'" in csp and "frame-ancestors 'none'" in csp

    account = lambda a: json.loads(get(rpc, f"/account/{a}")[2])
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
        seed = "".join(page.locator(".seed span").all_inner_texts())
        address = page.locator("p.mono").inner_text().strip()
        # the browser and the chain agree on the key and the address
        assert address == format_address(KeyPair(bytes.fromhex(seed)).address)
        # la clé à l'écran n'est jamais donnée à un traducteur automatique, donc jamais envoyée
        # à son service ; l'adresse et le code de contrôle non plus (docs/TRADUCTION.md)
        kept = garde(page)
        assert seed in kept and address in kept and laisse(page) == []
        assert page.get_attribute(".seed", "translate") == "no"
        page.check("#copied")
        page.click("text=Continuer")
        page.fill("input >> nth=0", "mot-de-passe-solide")
        page.fill("input >> nth=1", "mot-de-passe-solide")
        page.click("text=Enregistrer dans ce navigateur")
        page.wait_for_selector("text=Mon adresse")
        stored = page.evaluate("localStorage.getItem('regam-portefeuille-v1')")
        assert seed not in stored                    # only the encrypted key is kept

        regam("send", "--rpc", url, "--key", os.path.join(net, "faucet.json"),
              "--to", address, "--amount", "2000")
        wait_for(lambda: int(account(address)["balance"]) == 2000 * 10**9, timeout=60)

        page.fill("input[placeholder='RG…']", other)
        page.fill("input[placeholder='0,0']", "12,5")
        page.click("button:text-is('Envoyer') >> nth=1")      # nth=0 is the tab
        page.wait_for_selector("text=Transmise au réseau")
        wait_for(lambda: int(account(other)["balance"]) == 12_500_000_000, timeout=60)
        page.click("button:text-is('Historique')")
        page.wait_for_selector("text=− 12,5 RGC")
        assert "− 12,5 RGC" in garde(page) and laisse(page) == []
        # le solde, « Disponible » et « Dépôt » : des données entières ; la date et le bloc d'une ligne aussi
        assert ouvert(page, ".big, .grid div:nth-child(-n+2) b") == ""
        assert not any(c.isdigit() for c in ouvert(page, "#app"))
        page.wait_for_selector("text=Reçu")                  # the 2 000 RGC of the faucet

        # mining needs the deposit first, and says so (the miner in the page, 9 December)
        page.click("button:text-is('Miner')")
        # a new network shares the miners' pool by deposit, and the page says so (15 December)
        page.wait_for_selector("text=Le pool de l’heure est partagé selon le dépôt")
        page.click("text=Miner le ticket de cette heure")
        page.wait_for_selector("text=il faut d’abord bloquer 1 000 RGC")
        assert laisse(page) == []

        page.click("button:text-is('Dépôt')")
        page.fill("input[placeholder='1 000']", "1000")
        page.click("button:text-is('Bloquer')")
        page.wait_for_selector("text=Transmise au réseau")
        wait_for(lambda: int(account(address)["deposit"]) == 1000 * 10**9, timeout=60)

        # the puzzle solved and the ticket signed in the browser, accepted by the chain;
        # a second ticket in the same epoch is not sent. Epochs are short here, so
        # the ticket is looked for in the blocks, not in the account of the moment.
        seen = {"height": 0, "count": 0}       # each block is read once: the gateway
        def tickets_of(addr):                   # gives local requests one small quota
            top = json.loads(get(rpc, "/status")[2])["height"]
            for h in range(seen["height"] + 1, top + 1):
                seen["count"] += sum(1 for tx in json.loads(get(rpc, f"/h/{h}")[2])["txs"]
                                     if tx["kind"] == 4 and tx["from"] == addr)
                seen["height"] = h
            return seen["count"]
        page.click("button:text-is('Miner')")
        page.click("text=Miner le ticket de cette heure")
        page.wait_for_selector("text=Ticket envoyé pour l’époque", timeout=120_000)
        assert laisse(page) == []
        wait_for(lambda: tickets_of(address) >= 1, timeout=60)
        assert page.evaluate("autoMine") is False
        page.check("input[type=checkbox]")
        assert page.evaluate("autoMine") is True
        # automatic mining is the reader's choice to keep the wallet open: hidden or
        # idle past the limits, it does not lock, and the tickets keep leaving
        page.evaluate("lastUse = Date.now() - 6 * 60 * 1000; hiddenSince = Date.now() - 3 * 60 * 1000")
        assert page.evaluate("expired()") is False
        page.keyboard.press("Shift")
        assert page.evaluate("wallet !== null")
        page.evaluate("hiddenSince = 0")
        # the choice is remembered: locked, then opened again, mining resumes by itself
        page.click("text=Verrouiller")
        assert page.evaluate("autoMine") is False
        page.fill("input[type=password]", "mot-de-passe-solide")
        page.click("button:text-is('Ouvrir')")
        page.wait_for_selector("text=Mon adresse")
        assert page.evaluate("autoMine") is True
        before = tickets_of(address)
        wait_for(lambda: tickets_of(address) > before, timeout=90)     # sent with no click
        page.click("button:text-is('Miner')")
        page.uncheck("input[type=checkbox]")
        assert page.evaluate("autoMine") is False and page.evaluate("localStorage.getItem('regam-minage-auto')") is None

        # a typo in an address is caught before anything is signed
        page.click("button:text-is('Envoyer')")
        page.fill("input[placeholder='RG…']", other[:-1] + ("0" if other[-1] != "0" else "1"))
        page.fill("input[placeholder='0,0']", "1")
        page.click("button:text-is('Envoyer') >> nth=1")
        page.wait_for_selector("text=faute de frappe")

        # locked, then opened again with the password
        page.click("text=Verrouiller")
        page.fill("input[type=password]", "mauvais-mot-de-passe")
        page.click("button:text-is('Ouvrir')")
        page.wait_for_selector("text=mot de passe incorrect")
        page.fill("input[type=password]", "mot-de-passe-solide")
        page.click("button:text-is('Ouvrir')")
        page.wait_for_selector("text=Mon adresse")

        # the same transaction sent twice: the second answer is "already known",
        # shown as pending with its id, not as a refusal (fourth review)
        twice = page.evaluate("""async (dest) => {
            const p = await prepareTx(KINDS.TRANSFER, parseAddress(dest), 1000);
            const a = await sendTx(p), b = await sendTx(p);
            return [!!a.known, !!b.known, a.hash === b.hash];
        }""", other)
        assert twice == [False, True, True]

        # what is signed was shown: network and maximum fee (second review, point 14)
        number = json.loads(get(rpc, "/status")[2])["chain_id"]      # le numéro propre à ce réseau d'essai
        assert number != 7342
        assert any(f"Réseau REGAM {number}" in m and "frais maximum" in m for m in dialogs)

        # « Revoir ma clé » : les 16 groupes reviennent à l'écran, toujours hors de portée d'un traducteur
        page.click("button:text-is('Ma clé')")
        page.fill("input[type=password]", "mot-de-passe-solide")
        page.click("text=Afficher pendant une minute")
        page.wait_for_selector(".seed span")
        assert "".join(page.locator(".seed span").all_inner_texts()) == seed
        assert seed in garde(page) and page.get_attribute(".seed", "translate") == "no" and laisse(page) == []
        assert not any(m in d for d in dialogs for m in MARKS)

        # left unused past the limit, the next touch locks instead of renewing (point 15)
        page.evaluate("lastUse = Date.now() - 6 * 60 * 1000")
        page.keyboard.press("Shift")
        page.wait_for_selector("button:text-is('Ouvrir')")
        assert page.evaluate("wallet === null")
        assert page.evaluate("autoMine") is False        # a locked wallet mines nothing
        browser.close()
    assert not errors


def test_a_mining_view_left_open_follows_the_rule_of_the_pool(tmp_path, procs):
    """Review of 0.9.3.1, point 6 (17 December 2026): the mining view reads /status again
    every minute. Before the switch it announces the block and the first epoch paid by
    deposit; after it, the rule in force; while the network is silent, no rule at all.
    /status is answered by the test (as a node before the switch would answer), then by
    the real gateway (a new network: the rule in force), then not at all."""
    net = str(tmp_path / "net")
    base = free_base_port(10)
    regam("init", "--dir", net, "--base-port", str(base), "--block-time-ms", "200",
          "--epoch-blocks", "40", "--puzzle-bits", "2")
    for i in range(1, 5):
        start_node(procs, os.path.join(net, f"node{i}"))
    gw = str(tmp_path / "public")
    regam("passerelle", "--from", os.path.join(net, "node1"), "--home", gw,
          "--p2p-port", str(base + 8), "--rpc-port", str(base + 9))
    start_node(procs, gw)
    rpc = base + 9
    url = f"http://127.0.0.1:{rpc}"
    wait_for(lambda: json.loads(get(rpc, "/status")[2])["height"] >= 3, timeout=60)
    real = json.loads(get(rpc, "/status")[2])
    assert real["deposit_shares"] is True and real["deposit_shares_from"] is None
    before = {**real, "deposit_shares": False, "deposit_shares_from": 682_201, "epoch_blocks": 1800}
    mode = {"status": "before"}

    def status(route):
        if mode["status"] == "before":
            route.fulfill(status=200, content_type="application/json", body=json.dumps(before))
        elif mode["status"] == "silent":
            route.abort()
        else:
            route.continue_()

    with playwright.sync_playwright() as p:
        try:
            browser = p.chromium.launch()
        except Exception as e:                       # no browser on this machine
            pytest.skip(f"Chromium absent: {e}")
        page = browser.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("dialog", lambda d: d.accept())
        page.goto(url + "/portefeuille")
        page.click("text=Créer un portefeuille")
        page.check("#copied")
        page.click("text=Continuer")
        page.fill("input >> nth=0", "mot-de-passe-solide")
        page.fill("input >> nth=1", "mot-de-passe-solide")
        page.click("text=Enregistrer dans ce navigateur")
        page.wait_for_selector("text=Mon adresse")
        page.clock.install()                         # the minute of the view, made short
        page.route("**/status", status)
        page.click("button:text-is('Miner')")
        page.wait_for_selector("text=Le pool de l’heure est partagé à parts égales entre tous les tickets.")
        said = page.inner_text("#app")
        assert "À partir du bloc 682201, il sera partagé selon le dépôt" in said
        assert "le pool de l’époque 378, payé à ce bloc, sera le premier partagé ainsi" in said
        assert laisse(page) == []                    # the numbers are kept from translators

        mode["status"] = "real"                      # the switch has happened: the rule in force
        page.clock.fast_forward(61_000)
        page.wait_for_selector("text=Le pool de l’heure est partagé selon le dépôt")
        assert "parts égales" not in page.inner_text("#app")

        mode["status"] = "silent"                    # no answer: no rule claimed
        page.clock.fast_forward(61_000)
        page.wait_for_selector("text=Partage du pool : réseau injoignable")
        said = page.inner_text("#app")
        assert "selon le dépôt" not in said and "parts égales" not in said

        mode["status"] = "real"
        page.clock.fast_forward(61_000)
        page.wait_for_selector("text=Le pool de l’heure est partagé selon le dépôt")
        assert errors == []
        browser.close()
