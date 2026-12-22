"""L'onglet « Marché NFT » du portefeuille : le marché de pièces uniques d'exemple
(docs/exemples-rsvm/marche-nft.rsc) en boutons. Vendre, acheter, retirer depuis le
navigateur, sans numéro de collection à coller. Needs Playwright and Chromium for the
browser part; skipped where they are missing. Author: Aziz Mernissi."""
import json
import os
import urllib.request

import pytest

from regam import KeyPair, nfts
from regam.crypto import format_address, h
from regam.rsvm import contract_address
from regam.rsvm.script import compile_script
from regam.transaction import collection_create, contract_call_nft, contract_deploy, nft_mint
from regam.wallet_page import MARKET_HASH, MARKET_SELECTORS, wallet_page

from test_cli import free_base_port, get, procs, regam, start_node, wait_for  # noqa: F401
from test_traduction import MARKS, laisse

SOURCE = os.path.join(os.path.dirname(__file__), "..", "docs", "exemples-rsvm", "marche-nft.rsc")
UNIT = 10 ** 9


def _market():
    with open(SOURCE, encoding="utf-8") as f:
        return compile_script(f.read())


def test_the_page_knows_the_code_of_the_example_market():
    """L'empreinte et les sélecteurs écrits dans la page sont ceux de l'exemple publié :
    si l'exemple change, ce test le dit avant que la page ne reconnaisse plus rien."""
    code = _market()
    assert h(b"regam/rsvm-hash", code.runtime).hex() == MARKET_HASH
    names = {"SELL": "sell", "BUY": "buy", "WITHDRAW": "withdraw", "SELLER": "seller_of", "PRICE": "price_of"}
    for mark, name in names.items():
        assert code.abi["functions"][name]["selector"] == MARKET_SELECTORS[mark]
    page = wallet_page(5)
    assert "__MARKET" not in page and MARKET_HASH in page
    assert all(f"'{s}'" in page for s in MARKET_SELECTORS.values())


def test_sell_buy_and_take_back_with_buttons(tmp_path, procs):
    playwright = pytest.importorskip("playwright.sync_api")
    net = str(tmp_path / "net")
    base = free_base_port(10)
    regam("init", "--dir", net, "--base-port", str(base), "--block-time-ms", "300")
    for i in range(1, 5):
        start_node(procs, os.path.join(net, f"node{i}"))
    rpc = base + 1
    url = f"http://127.0.0.1:{rpc}"
    wait_for(lambda: json.loads(get(rpc, "/status")[2])["height"] >= 3, timeout=60)
    status = json.loads(get(rpc, "/status")[2])
    assert status["contract_nfts"] is True
    cid_net = status["chain_id"]
    faucet_file = os.path.join(net, "faucet.json")
    with open(faucet_file) as f:
        faucet = KeyPair.from_seed(bytes.fromhex(json.load(f)["private_key"]))
    seller = format_address(faucet.address)
    account = lambda a: json.loads(get(rpc, f"/account/{a}")[2])                       # noqa: E731

    def send(make):                       # one transaction of the faucet, and its block
        n = account(seller)["pending_nonce"]
        tx = make(n, int(json.loads(get(rpc, "/status")[2])["base_fee"]))
        req = urllib.request.Request(url + "/tx", data=json.dumps({"tx": tx.encode().hex()}).encode())
        urllib.request.urlopen(req, timeout=15).read()
        wait_for(lambda: account(seller)["nonce"] > n, timeout=60)
        return n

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
        regam("send", "--rpc", url, "--key", faucet_file, "--to", address, "--amount", "20")
        buyer = bytes.fromhex(address[2:66])

        # the faucet: a collection, the piece 1 for the wallet of the browser, the piece 2
        # for itself; the market deployed; the piece 2 put on sale for 3 RGC
        code = _market()
        n = send(lambda n, fee: collection_create(faucet, "ART", "Tableaux", n, fee * 10, cid_net))
        cid = nfts.collection_id(faucet.address, n)
        send(lambda n, fee: nft_mint(faucet, cid, buyer, n, fee * 10, cid_net, label="Lever de soleil"))
        send(lambda n, fee: nft_mint(faucet, cid, faucet.address, n, fee * 10, cid_net, label="Nuit"))
        n = send(lambda n, fee: contract_deploy(faucet, code.runtime, n, fee, cid_net, 1_500_000, code.init))
        market_raw = contract_address(faucet.address, n)
        market = format_address(market_raw)
        send(lambda n, fee: contract_call_nft(faucet, market_raw, cid, 2, code.call_data("sell", 3 * UNIT), n, fee, cid_net, 300_000))
        owner = lambda k: json.loads(get(rpc, f"/collection/{cid.hex()}/{k}")[2]).get("owner")   # noqa: E731
        assert owner(1) == address and owner(2) == market

        # the tab is there; an address that is no market is refused, and nothing is kept
        page.click("button:text-is('Marché NFT')")
        page.wait_for_selector("#marche-adresse")
        page.fill("#marche-adresse", seller)
        page.click("#marche-ouvrir")
        page.wait_for_selector("text=Aucun marché à cette adresse sur ce réseau.")
        page.fill("#marche-adresse", "RGzz")
        page.click("#marche-ouvrir")
        page.wait_for_selector("text=adresse mal formée")

        # the market: what is for sale, with its price, and what this wallet can sell
        page.fill("#marche-adresse", market)
        page.click("#marche-ouvrir")
        sale = page.locator("#marche-ventes .asset", has_text="ART n° 2")
        sale.wait_for(timeout=30_000)
        text = sale.inner_text()
        assert "Nuit" in text and "3 RGC" in text and "vendeur " + seller[:10] in text
        assert page.locator("#marche-ventes .asset").count() == 1
        mine = page.locator("#marche-miennes .asset", has_text="ART n° 1")
        assert "Lever de soleil" in mine.inner_text() and page.locator("#marche-miennes .asset").count() == 1
        assert laisse(page) == []                    # a translator changes no name, no amount

        # a price that is none: nothing is signed
        mine.locator("button:text-is('Mettre en vente')").click()
        mine.locator("text=prix : montant invalide").wait_for()
        assert dialogs == []

        # sell the piece 1 for 2,5 RGC: one field, one button
        mine.locator("input").fill("2,5")
        mine.locator("button:text-is('Mettre en vente')").click()
        page.locator("#marche-note", has_text="est en vente au prix de 2,5 RGC").wait_for(timeout=90_000)
        assert owner(1) == market
        assert "Mettre en vente la pièce ART n° 1 — Lever de soleil" in dialogs[-1] and "au prix de 2,5 RGC" in dialogs[-1]
        assert "Elle revient si l’appel échoue" in dialogs[-1]
        own_sale = page.locator("#marche-ventes .asset", has_text="ART n° 1")
        own_sale.wait_for(timeout=30_000)
        assert "vendue par toi" in own_sale.inner_text() and "2,5 RGC" in own_sale.inner_text()
        assert own_sale.locator("button:text-is('Acheter')").count() == 0
        page.locator("text=Ce portefeuille n’a aucune pièce à vendre.").wait_for()

        # buy the piece 2: the exact price goes to the seller, the piece comes here
        before, mine_before = int(account(seller)["balance"]), int(account(address)["balance"])
        sale = page.locator("#marche-ventes .asset", has_text="ART n° 2")
        sale.locator("button:text-is('Acheter')").click()
        page.locator("#marche-note", has_text="Achat fait").wait_for(timeout=90_000)
        assert owner(2) == address
        assert "Acheter la pièce ART n° 2 — Nuit" in dialogs[-1] and "pour 3 RGC" in dialogs[-1]
        assert "Le prix va au vendeur " + seller[:10] in dialogs[-1]
        assert int(account(seller)["balance"]) == before + 3 * UNIT
        paid = mine_before - int(account(address)["balance"])
        assert 3 * UNIT < paid < 3 * UNIT + UNIT // 100          # the price and a little gas
        assert int(json.loads(get(rpc, f"/contract/{market}")[2])["balance"]) == 0
        page.locator("#marche-miennes .asset", has_text="ART n° 2").wait_for(timeout=30_000)

        # take the piece 1 back from the sale
        own_sale = page.locator("#marche-ventes .asset", has_text="ART n° 1")
        own_sale.locator("button:text-is('Retirer de la vente')").click()
        page.locator("#marche-note", has_text="est retirée de la vente").wait_for(timeout=90_000)
        assert owner(1) == address
        page.locator("text=Aucune pièce en vente pour l’instant.").wait_for(timeout=30_000)
        assert page.locator("#marche-miennes .asset").count() == 2
        assert not any(m in d for d in dialogs for m in MARKS)
        assert laisse(page) == []

        # the browser remembers the market: after a reload, no address is asked
        page.reload()
        page.fill("input[type=password]", "mot-de-passe-solide")
        page.keyboard.press("Enter")
        page.wait_for_selector("text=Mon adresse")
        page.click("button:text-is('Marché NFT')")
        page.locator("#marche-miennes .asset", has_text="ART n° 2").wait_for(timeout=30_000)
        assert page.locator("#marche-adresse").count() == 0

        # and a link opens a market by itself
        page.evaluate("k => localStorage.removeItem(k)", f"regam-marche-{cid_net}")
        page.goto("about:blank")
        page.goto(url + "/portefeuille#/marche/" + market)
        page.fill("input[type=password]", "mot-de-passe-solide")
        page.keyboard.press("Enter")
        page.locator("#marche-miennes .asset", has_text="ART n° 1").wait_for(timeout=30_000)
        assert not errors, errors
        browser.close()
