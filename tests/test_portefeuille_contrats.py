"""The tab "Contrats" of the wallet page: a REGAM Script contract deployed and called
from the browser, by name, with the description written by "regam script-compile".
Needs Playwright and Chromium; skipped where they are missing. Author: Aziz Mernissi."""
import json
import os

import pytest

from regam.rsvm.script import compile_script

from test_cli import free_base_port, get, procs, regam, start_node, wait_for  # noqa: F401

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
        assert not errors, errors
        browser.close()
