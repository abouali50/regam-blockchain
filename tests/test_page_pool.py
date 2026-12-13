"""La page d'un pool avec cadenas (GET /pools) et les réponses qu'elle lit
(GET /pool/<adresse>), sur un vrai réseau local de quatre validateurs, dans un vrai
navigateur : un pool ouvert, un contrat qui l'imite, une adresse sans contrat.
Needs Playwright and Chromium; skipped where they are missing. Author: Aziz Mernissi."""
import json
import os
import re
import time
import urllib.request

import pytest

from test_cli import free_base_port, get, procs, regam, start_node, wait_for  # noqa: F401
from test_fiche_pool import IMITATION

playwright = pytest.importorskip("playwright.sync_api")

EXAMPLES = os.path.join(os.path.dirname(__file__), "..", "docs", "exemples-rsvm")
# Un nom de jeton choisi pour nuire : du HTML, et un caractère qui inverse le sens de lecture.
HOSTILE = "<img src=x onerror=alert(1)>\u202eAtlas"


def test_the_pool_page_shows_what_the_chain_says(tmp_path, procs):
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
    read = lambda path: json.loads(get(rpc, path)[2])     # noqa: E731

    def receipt(out: str) -> dict:
        tx_hash = re.search(r"transaction ([0-9a-f]{64})", out).group(1)
        wait_for(lambda: get(rpc, f"/receipt/{tx_hash}")[0] == 200, timeout=60)
        return read(f"/receipt/{tx_hash}")

    # ---- un jeton au nom hostile, son pool ouvert avec un cadenas de 90 jours, un achat
    out = regam("token-create", "--rpc", url, "--key", faucet, "--symbol", "ATLAS",
                "--name", HOSTILE, "--supply", "1 000 000", "--decimals", "0").stdout
    tid = re.search(r"identifiant du jeton : ([0-9a-f]{64})", out).group(1)
    wait_for(lambda: get(rpc, f"/token/{tid}")[0] == 200, timeout=60)
    until = int(time.time() * 1000) + 90 * 86_400_000
    out = regam("contract-deploy", "--rpc", url, "--key", faucet, "--runtime", source,
                "--args", f"0x{tid} {until}", "--gas", "1500000").stdout
    pool = re.search(r"adresse du contrat : (RG[0-9a-f]+)", out).group(1)
    assert receipt(out)["success"] is True
    regam("token-send", "--rpc", url, "--key", faucet, "--token", tid, "--to", pool, "--amount", "600 000")
    wait_for(lambda: read(f"/token/{tid}/{pool}")["balance"] == "600000", timeout=60)
    buy = lambda rgc: receipt(regam(                       # noqa: E731
        "contract-call", "--rpc", url, "--key", faucet, "--to", pool, "--script", source,
        "--fn", "buy", "--params", "0", "--amount", str(rgc), "--gas", "300000").stdout)
    assert receipt(regam("contract-call", "--rpc", url, "--key", faucet, "--to", pool, "--script", source,
                         "--fn", "open", "--params", "600000", "--amount", "2000",
                         "--gas", "300000").stdout)["success"] is True
    assert buy(25)["success"] is True

    # ---- un contrat qui répond comme un pool et ment
    fake_source = str(tmp_path / "faux.rsc")
    with open(fake_source, "w", encoding="utf-8") as f:
        f.write(IMITATION)
    out = regam("contract-deploy", "--rpc", url, "--key", faucet, "--runtime", fake_source,
                "--gas", "1500000").stdout
    fake = re.search(r"adresse du contrat : (RG[0-9a-f]+)", out).group(1)
    assert receipt(out)["success"] is True
    creator = read(f"/pool/{pool}")["creator"]             # un compte, pas un contrat

    # ---- ce que le nœud répond
    sheet = read(f"/pool/{pool}")
    assert sheet["recognized"] is True and sheet["version"] == "PoolCadenas 1"
    assert sheet["state"] == "open" and sheet["buying"] is True and sheet["backed"] is True
    assert sheet["token"]["symbol"] == "ATLAS" and sheet["token"]["name"] == HOSTILE
    assert sheet["reserves"] == {"rgc": str(2025 * 10 ** 9), "token": sheet["held"]["token"]}
    assert 89 * 86_400_000 < sheet["lock"]["remaining_ms"] <= 90 * 86_400_000
    assert [s["code"] for s in sheet["signals"]] == ["lock", "token_fixed", "creator_share", "backed"]
    quote = read(f"/pool/{pool}/buy/{10 * 10 ** 9}")
    assert quote["side"] == "buy" and int(quote["out"]) > 0
    assert int(read(f"/pool/{pool}/sell/500")["out"]) > 0
    assert get(rpc, f"/pool/{pool}/buy/0")[0] == 400 and get(rpc, f"/pool/{pool}/swap/5")[0] == 400
    assert get(rpc, f"/pool/{pool}/buy/dix")[0] == 400
    assert get(rpc, f"/pool/{creator}")[0] == 404 and get(rpc, f"/pool/{creator}/buy/5")[0] == 404
    assert get(rpc, f"/pool/{pool[:-1]}0")[0] == 400       # une lettre mal copiée
    lie = read(f"/pool/{fake}")
    assert lie["recognized"] is False and lie["signals"] == [{"level": "danger", "code": "unknown_code"}]
    assert "reserves" not in lie and "lock" not in lie and "token" not in lie
    status, _, body = get(rpc, f"/pool/{fake}/buy/5")
    assert status == 400 and "not a recognised pool" in body

    # ---- la page : ses en-têtes de sécurité
    with urllib.request.urlopen(url + "/pools", timeout=5) as resp:
        policy = resp.headers["Content-Security-Policy"]
        assert resp.headers["Content-Type"].startswith("text/html")
        assert resp.headers["X-Frame-Options"] == "DENY"
    assert "default-src 'none'" in policy and "connect-src 'self'" in policy
    assert "frame-ancestors 'none'" in policy and "unsafe-eval" not in policy

    with playwright.sync_playwright() as p:
        try:
            browser = p.chromium.launch()
        except Exception as e:                       # no browser on this machine
            pytest.skip(f"Chromium absent: {e}")
        page = browser.new_context(locale="fr-FR").new_page()
        errors, dialogs = [], []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("dialog", lambda d: (dialogs.append(d.message), d.dismiss()))

        # l'accueil : la liste des pools. Le vrai pool y est, le contrat qui l'imite non.
        listed = read("/pool/list")
        assert listed["count"] == 1 and listed["next"] is None
        assert [p["address"] for p in listed["pools"]] == [pool]
        line = listed["pools"][0]
        assert line["state"] == "open" and line["rgc"] == str(2025 * 10 ** 9)
        assert line["token"]["symbol"] == "ATLAS" and line["lock"] == sheet["lock"] | {
            "remaining_ms": line["lock"]["remaining_ms"]}
        assert (line["alerts"], line["cautions"]) == (
            sum(s["level"] == "danger" for s in sheet["signals"]),
            sum(s["level"] == "warn" for s in sheet["signals"]))
        page.goto(url + "/pools")
        page.wait_for_selector(".list .item")
        assert "Voir le cadenas avant d’acheter" in page.inner_text(".intro")
        assert page.locator("#nocontracts").count() == 0      # ce réseau a les contrats
        assert page.inner_text("#count") == "Un seul pool pour l’instant."
        assert page.locator(".list .item").count() == 1 and page.locator("#more").is_hidden()
        row = page.inner_text(".list .item")
        assert "ATLAS" in row and "Sous cadenas encore 89 jours" in row and "2\u202f025 RGC" in row
        assert "<img src=x onerror=alert(1)>Atlas" in row and "\u202e" not in row
        assert page.locator("#view img").count() == 0 and not dialogs
        assert page.get_attribute(".list .item", "data-address") == pool
        # la ligne entière mène à la fiche ; le logo ramène à la liste
        page.click(".list .item")
        page.wait_for_selector(".lock h2")
        assert page.url.endswith("#/" + pool)
        page.click(".brand")
        page.wait_for_selector(".list .item")

        # la fiche du pool, par son adresse collée dans le champ
        page.fill("#q", pool)
        page.click("text=Voir la fiche")
        page.wait_for_selector(".lock h2")
        assert page.url.endswith("#/" + pool)
        who = page.inner_text(".who")
        assert "ATLAS" in who and "Contrat reconnu : PoolCadenas 1" in who
        # le nom hostile est du texte : aucune image créée, aucun script lancé, pas de
        # caractère qui inverse la lecture
        assert "<img src=x onerror=alert(1)>Atlas" in who and "\u202e" not in who
        assert page.locator("#view img").count() == 0 and not dialogs
        assert page.inner_text(".lock h2") == "La liquidité est sous cadenas encore 89 jours"
        assert page.locator(".lock .padlock").count() == 1 and page.locator(".lock.over").count() == 0
        shown = page.locator(".signals li").evaluate_all("items => items.map(i => [i.dataset.code, i.className])")
        assert shown == [[s["code"], s["level"]] for s in sheet["signals"]]
        assert "Le pool détient bien ce qu’il annonce" in page.inner_text(".signals")
        text = page.inner_text("#view")
        held = f"{int(sheet['held']['token']):,}".replace(",", "\u202f")
        assert f"2\u202f025 RGC et {held} ATLAS" in text
        assert "Quantité totale" in text and "1\u202f000\u202f000 ATLAS (fixe)" in text
        assert "Elle ne dit pas si le projet est sérieux" in text

        # le devis : celui du nœud, donc celui du contrat
        page.fill("#pay", "10")
        got = f"{int(quote['out']):,}".replace(",", "\u202f")
        page.locator("#got", has_text=f"Tu reçois {got} ATLAS").wait_for()
        page.fill("#sell", "2,5")                             # ce jeton ne se divise pas
        page.locator("#back", has_text="Un nombre entier").wait_for()
        page.fill("#pay", "abc")
        page.locator("#got", has_text="Écris un nombre").wait_for()

        # un achat se fait ailleurs : la fiche se met à jour seule, et garde ce qui est tapé
        page.fill("#sell", "500")
        page.focus("#sell")
        assert buy(40)["success"] is True
        page.locator("#view", has_text="2\u202f065 RGC et").wait_for(timeout=40_000)
        assert page.input_value("#sell") == "500"
        assert page.evaluate("document.activeElement.id") == "sell"
        page.locator("#back", has_text="Tu reçois").wait_for()

        # le contrat qui imite : une alerte, et rien de ce qu'il prétend
        page.goto(url + "/pools#/" + fake)
        page.wait_for_selector("#unknown")
        text = page.inner_text("#view")
        assert "Ce contrat n’est pas un pool reconnu" in text and lie["code_hash"] in text
        assert page.locator(".lock").count() == 0 and page.locator(".signals").count() == 0
        assert "5000" not in text and "5\u202f000" not in text and "cadenas encore" not in text

        # une adresse sans contrat, puis une adresse mal copiée
        page.goto(url + "/pools#/" + creator)
        page.locator("#message", has_text="Aucun contrat à cette adresse").wait_for()
        page.goto(url + "/pools#/" + pool[:-1] + "0")
        page.locator("#message", has_text="Cette adresse n’est pas valide").wait_for()

        # l'explorateur mène aux pools, puisque ce réseau a les contrats
        page.goto(url + "/")
        page.locator("#pools:not([hidden])").wait_for()
        page.click("#pools")
        page.wait_for_selector(".intro h1")

        # sur un réseau sans contrats (le mainnet aujourd'hui) : la page le dit, et
        # l'explorateur ne propose pas le lien. Le nœud répond ici « contracts: false ».
        status = read("/status")
        assert status["contracts"] is True
        page.route("**/status", lambda r: r.fulfill(json={**status, "contracts": False}))
        page.goto(url + "/pools")
        page.locator("#nocontracts", has_text="n’a pas encore les contrats").wait_for()
        page.goto(url + "/")
        page.locator("#net", has_text="réseau").wait_for()         # l'explorateur a lu /status
        assert page.locator("#pools").is_hidden()
        assert not errors, errors
        assert not dialogs, dialogs
        browser.close()
