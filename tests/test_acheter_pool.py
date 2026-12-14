"""Acheter et vendre depuis la fiche d'un pool : la fiche (GET /pools) écrit un lien vers
le portefeuille (GET /portefeuille), qui garde la clé, revérifie le pool et demande avant
de signer. Sur un vrai réseau local de quatre validateurs, dans un vrai navigateur.
Needs Playwright and Chromium; skipped where they are missing. Author: Aziz Mernissi."""
import json
import os
import re
import time

import pytest

from regam.rsvm.script import compile_script
from regam.wallet_page import POOL_BUY, POOL_SELL, wallet_page

from test_cli import free_base_port, get, procs, regam, start_node, wait_for  # noqa: F401
from test_traduction import MARKS, laisse
from test_fiche_pool import IMITATION

playwright = pytest.importorskip("playwright.sync_api")

EXAMPLES = os.path.join(os.path.dirname(__file__), "..", "docs", "exemples-rsvm")
UNIT = 10 ** 9


def test_the_wallet_calls_the_functions_of_the_published_pool():
    """Le portefeuille appelle buy et sell par leur sélecteur : ce sont ceux du fichier
    publié, et la page les porte."""
    with open(os.path.join(EXAMPLES, "pool.rsc"), encoding="utf-8") as f:
        functions = compile_script(f.read()).abi["functions"]
    assert functions["buy"]["selector"] == POOL_BUY and functions["buy"]["signature"] == "buy(u256)"
    assert functions["sell"]["selector"] == POOL_SELL and functions["sell"]["signature"] == "sell(u256)"
    assert functions["sell"]["token_payable"] and functions["buy"]["payable"]
    page = wallet_page(7342)
    assert f"const POOL_BUY = '{POOL_BUY}', POOL_SELL = '{POOL_SELL}'" in page and "__POOL_" not in page


def test_the_sheet_and_the_wallet_word_the_weight_of_a_trade_alike():
    """La fiche et le portefeuille sont deux pages séparées : la phrase qui dit le poids
    d'un échange est écrite dans chacune. C'est le même texte, à la lettre près."""
    from regam.pool_page import POOL_PAGE
    WALLET_PAGE = wallet_page(7342)
    cut = lambda page: re.search(r"\nfunction weightOf\(side, q\) \{\n.*?\n\}\n", page, re.S).group(0)   # noqa: E731
    assert cut(POOL_PAGE) == cut(WALLET_PAGE)
    assert "pèse lourd dans ce pool" in cut(POOL_PAGE) and "Math.floor" in cut(POOL_PAGE)


def test_buy_and_sell_from_the_sheet_through_the_wallet(tmp_path, procs):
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

    # ---- un jeton à deux décimales ; son créateur en garde 70 % (la fiche le signale)
    out = regam("token-create", "--rpc", url, "--key", faucet, "--symbol", "ATLAS",
                "--name", "Atlas Coin", "--supply", "1 000 000", "--decimals", "2").stdout
    tid = re.search(r"identifiant du jeton : ([0-9a-f]{64})", out).group(1)
    wait_for(lambda: get(rpc, f"/token/{tid}")[0] == 200, timeout=60)
    until = int(time.time() * 1000) + 90 * 86_400_000
    out = regam("contract-deploy", "--rpc", url, "--key", faucet, "--runtime", source,
                "--args", f"0x{tid} {until}", "--gas", "1500000").stdout
    pool = re.search(r"adresse du contrat : (RG[0-9a-f]+)", out).group(1)
    assert receipt(out)["success"] is True
    regam("token-send", "--rpc", url, "--key", faucet, "--token", tid, "--to", pool, "--amount", "300 000")
    held = lambda who: int(read(f"/token/{tid}/{who}")["balance"])        # noqa: E731
    rgc = lambda who: int(read(f"/account/{who}")["balance"])             # noqa: E731
    wait_for(lambda: held(pool) > 0, timeout=60)
    in_pool = held(pool)
    assert in_pool == 300_000 * 100                       # en unités : deux décimales
    assert receipt(regam("contract-call", "--rpc", url, "--key", faucet, "--to", pool, "--script", source,
                         "--fn", "open", "--params", str(in_pool), "--amount", "2000",
                         "--gas", "300000").stdout)["success"] is True
    assert sum(s["level"] == "danger" for s in read(f"/pool/{pool}")["signals"]) == 1

    # ---- un contrat qui répond comme un pool et ment
    fake_source = str(tmp_path / "faux.rsc")
    with open(fake_source, "w", encoding="utf-8") as f:
        f.write(IMITATION)
    out = regam("contract-deploy", "--rpc", url, "--key", faucet, "--runtime", fake_source,
                "--gas", "1500000").stdout
    fake = re.search(r"adresse du contrat : (RG[0-9a-f]+)", out).group(1)
    assert receipt(out)["success"] is True

    with playwright.sync_playwright() as p:
        try:
            browser = p.chromium.launch()
        except Exception as e:                       # no browser on this machine
            pytest.skip(f"Chromium absent: {e}")
        page = browser.new_context(locale="fr-FR").new_page()
        errors, dialogs = [], []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("dialog", lambda d: (dialogs.append(d.message), d.accept()))
        result = lambda kind, text: page.locator(                          # noqa: E731
            f"#pool .msg.{kind}:not(#pool-alerts):not(#pool-weight)", has_text=text)

        # ---- la fiche : pas de bouton sans prix ; avec un prix, un lien vers le portefeuille
        page.goto(url + "/pools#/" + pool)
        page.wait_for_selector(".lock h2")
        assert page.locator("#buy").is_hidden() and page.locator("#sell-go").is_hidden()
        assert "Ta clé n’en sort pas" in page.inner_text("#how")
        page.fill("#pay", "10")
        page.locator("#got", has_text="Tu reçois").wait_for()
        assert page.get_attribute("#buy", "href") == f"/portefeuille#/pool/{pool}/acheter/{10 * UNIT}"
        page.fill("#sell", "5,5")
        page.locator("#back", has_text="Tu reçois").wait_for()
        assert page.get_attribute("#sell-go", "href") == f"/portefeuille#/pool/{pool}/vendre/550"
        page.fill("#pay", "abc")                                  # plus de prix : plus de bouton
        page.locator("#got", has_text="Écris un nombre").wait_for()
        assert page.locator("#buy").is_hidden()
        page.fill("#pay", "10")
        page.locator("#got", has_text="Tu reçois").wait_for()
        page.click("#buy")

        # ---- le portefeuille : aucun encore dans ce navigateur, on en crée un ; il mène au pool
        page.click("text=Créer un portefeuille")
        me = page.locator("p.mono").inner_text().strip()
        page.check("#copied")
        page.click("text=Continuer")
        page.fill("input >> nth=0", "mot-de-passe-solide")
        page.fill("input >> nth=1", "mot-de-passe-solide")
        page.click("text=Enregistrer dans ce navigateur")
        page.wait_for_selector("text=Mon adresse")
        page.wait_for_selector("#pool-go")
        assert page.input_value("#pool-amount") == "10"
        assert "ATLAS" in page.inner_text("#pool-token") and "Atlas Coin" in page.inner_text("#pool-token")
        assert laisse(page, "ATLAS", "Atlas Coin", "PoolCadenas") == []          # rien à la merci d'une traduction automatique
        assert "Contrat reconnu : PoolCadenas 1" in page.inner_text("#pool")
        assert "sous cadenas encore 89 jours" in page.inner_text("#pool")
        assert "signale une alerte" in page.inner_text("#pool-alerts")
        page.locator("#pool-quote", has_text="Tu reçois environ").wait_for()

        # sans RGC : refusé avant toute signature
        page.click("#pool-go")
        result("bad", "solde insuffisant").wait_for()
        assert not dialogs and held(me) == 0
        regam("send", "--rpc", url, "--key", faucet, "--to", me, "--amount", "50")
        wait_for(lambda: rgc(me) == 50 * UNIT, timeout=60)

        # le pool est relu au moment du clic : s'il ne vend plus, rien n'est signé
        closed = {**read(f"/pool/{pool}"), "buying": False}
        only_sheet = re.compile(rf"/pool/{pool}$")
        page.route(only_sheet, lambda r: r.fulfill(json=closed))
        page.click("#pool-go")
        result("bad", "ce pool ne vend pas en ce moment, rien n’est signé").wait_for()
        assert not dialogs and held(me) == 0
        page.unroute(only_sheet)

        # ---- l'achat : la question dit tout, puis les jetons arrivent
        quote = int(read(f"/pool/{pool}/buy/{10 * UNIT}")["out"])
        page.click("#pool-go")
        result("ok", "Acheté").wait_for(timeout=90_000)
        asked = dialogs[-1]
        assert len(dialogs) == 1 and "Acheter au pool" in asked and "Je paie 10 RGC" in asked
        assert "au moins" in asked and "ATLAS" in asked and tid[:10] in asked
        assert "la fiche de ce pool signale une alerte" in asked and "Réseau REGAM" in asked
        assert held(me) == quote and held(pool) == in_pool - quote
        paid = 50 * UNIT - rgc(me)
        assert 10 * UNIT < paid < 10 * UNIT + 10 ** 6             # le montant, plus les frais (moins de 0,001 RGC)

        # ---- le prix bouge entre le devis et la transaction : le contrat refuse, tout reste
        real = int(read(f"/pool/{pool}/buy/{5 * UNIT}")["out"])
        page.route(f"**/pool/{pool}/buy/*", lambda r: r.fulfill(json={
            "address": pool, "side": "buy", "in": str(5 * UNIT), "out": str(real * 2), "height": 0, "now_ms": 0}))
        tokens, coins = held(me), rgc(me)
        page.fill("#pool-amount", "5")
        page.locator("#pool-quote", has_text="Tu reçois environ").wait_for()
        page.click("#pool-go")
        result("bad", "Le prix a bougé de plus que l’écart accepté").wait_for(timeout=90_000)
        assert "Tes RGC te restent" in result("bad", "Le prix a bougé").inner_text()
        assert held(me) == tokens and 0 < coins - rgc(me) < 10 ** 6       # seuls les frais sont partis
        page.unroute(f"**/pool/{pool}/buy/*")

        # ---- la vente : les jetons partent joints à l'appel, les RGC reviennent
        page.click("#pool-sell")
        page.locator("#pool-held", has_text="Tu détiens").wait_for()
        page.fill("#pool-amount", "5,5")                          # 550 unités
        page.locator("#pool-quote", has_text="Tu reçois environ").wait_for()
        back = int(read(f"/pool/{pool}/sell/550")["out"])
        tokens, coins = held(me), rgc(me)
        page.click("#pool-go")
        result("ok", "Vendu").wait_for(timeout=90_000)
        assert laisse(page, "ATLAS", "Atlas Coin", "PoolCadenas") == []
        assert "Vendre au pool" in dialogs[-1] and "Je vends 5,5 ATLAS" in dialogs[-1]
        assert held(me) == tokens - 550
        assert back - 10 ** 6 < rgc(me) - coins < back            # ce que le pool a rendu, moins les frais
        kinds = [t["kind"] for t in read(f"/history/{me}")["txs"]]
        assert kinds.count(16) == 2 and kinds.count(17) == 1      # deux achats (un refusé), une vente
        # ---- le poids de l'échange dans le pool : dit sous le devis, puis dans la question
        def poids(side: str, amount: int) -> tuple[str, str]:
            q = read(f"/pool/{pool}/{side}/{amount}")
            bp = q["impact_bp"]
            lost = str(bp // 100) if bp >= 1000 else f"{bp // 10 / 10:.1f}".replace(".", ",")
            return q["impact"], f"tu reçois {lost} % de moins qu’au prix du moment."
        assert page.locator("#pool-weight").is_hidden()           # 5,5 ATLAS : rien à dire
        assert all("pèse" not in d for d in dialogs)              # ni dans les questions déjà posées
        regam("send", "--rpc", url, "--key", faucet, "--to", me, "--amount", "700")
        wait_for(lambda: rgc(me) > 700 * UNIT, timeout=60)
        page.click("#pool-buy")
        level, said = poids("buy", 150 * UNIT)
        assert level == "warn"
        page.fill("#pool-amount", "150")
        page.locator("#pool-weight.msg.warn", has_text="Ton achat pèse dans ce pool : " + said).wait_for()
        assert "moins cher par jeton" not in page.inner_text("#pool-weight")
        level, said = poids("buy", 600 * UNIT)
        assert level == "danger"
        heavy = "Ton achat pèse lourd dans ce pool : " + said + " Acheter moins coûte moins cher par jeton."
        page.fill("#pool-amount", "600")
        page.locator("#pool-weight.msg.bad", has_text=heavy).wait_for()
        tokens, quote = held(me), int(read(f"/pool/{pool}/buy/{600 * UNIT}")["out"])
        page.click("#pool-go")
        result("ok", "Acheté").wait_for(timeout=90_000)
        assert "Je paie 600 RGC" in dialogs[-1] and heavy in dialogs[-1]
        assert dialogs[-1].index(heavy) < dialogs[-1].index("la fiche de ce pool signale")
        assert held(me) == tokens + quote                         # la page le dit, elle ne bloque pas
        page.click("#pool-sell")
        level, said = poids("sell", 5_000_000)
        assert level == "danger"
        page.fill("#pool-amount", "50000")                        # 5 000 000 unités
        page.locator("#pool-weight.msg.bad", has_text="Ta vente pèse lourd dans ce pool : " + said
                     + " Vendre moins rapporte plus par jeton.").wait_for()
        page.fill("#pool-amount", "")                             # plus de montant : plus de ligne
        page.locator("#pool-weight").wait_for(state="hidden")
        page.fill("#pool-amount", "50000")
        page.locator("#pool-weight.msg.bad").wait_for()
        page.fill("#pool-amount", "5,5")
        page.locator("#pool-weight").wait_for(state="hidden")
        page.locator("#pool-quote", has_text="Tu reçois environ").wait_for()
        assert page.locator("#pool-weight").is_hidden()

        # plus que ce qu'on détient : refusé avant toute signature
        asked_before = len(dialogs)
        page.fill("#pool-amount", "999999")
        page.click("#pool-go")
        result("bad", "tu ne détiens que").wait_for()
        assert len(dialogs) == asked_before
        assert laisse(page, "ATLAS", "Atlas Coin", "PoolCadenas") == []
        assert not any(m in d for d in dialogs for m in MARKS)    # une question avant signature est du texte nu

        # ---- un lien vers un contrat qui imite le pool : rien n'est proposé
        page.goto(url + f"/portefeuille#/pool/{fake}/acheter/{UNIT}")
        page.locator("#pool-refused", has_text="pas un pool reconnu").wait_for()
        assert page.locator("#pool-go").count() == 0 and page.locator("#pool-amount").count() == 0
        # le portefeuille juge sur « recognized », pas sur le reste : une réponse qui dirait
        # « pas reconnu » tout en donnant un jeton et un prix est refusée de la même façon
        unknown = {**read(f"/pool/{pool}"), "recognized": False}
        page.route(only_sheet, lambda r: r.fulfill(json=unknown))
        page.goto(url + f"/portefeuille#/pool/{pool}/acheter/{UNIT}")
        page.locator("#pool-refused", has_text="pas un pool reconnu").wait_for()
        assert page.locator("#pool-go").count() == 0
        page.unroute(only_sheet)
        page.goto(url + f"/portefeuille#/pool/{fake}/acheter/{UNIT}")
        page.locator("#pool-refused", has_text="pas un pool reconnu").wait_for()
        # le même lien après un rechargement : le portefeuille est verrouillé, puis refuse pareil
        page.reload()
        page.locator("#pool-next", has_text="continuer vers le pool").wait_for()
        page.fill("input[type=password]", "mot-de-passe-solide")
        page.click("text=Ouvrir")
        page.locator("#pool-refused", has_text="pas un pool reconnu").wait_for()
        # un lien mal écrit : cette page ne le connaît pas, elle se recharge d'elle-même une fois
        # (un onglet resté ouvert pendant une mise à jour) ; le portefeuille s'ouvre ensuite comme
        # d'habitude, sans onglet « Pool »
        page.goto(url + "/portefeuille#/pool/xyz/acheter/1")
        page.locator("input[type=password]").wait_for()
        page.fill("input[type=password]", "mot-de-passe-solide")
        page.click("text=Ouvrir")
        page.wait_for_selector("text=Mon adresse")
        page.wait_for_selector("button:text-is('Contrats')")       # /status est lu : pas d'onglet Pool
        assert page.locator(".tabs button", has_text="Pool").count() == 0
        assert len(dialogs) == asked_before
        # un acheteur n'a créé aucun pool : son portefeuille n'a pas d'onglet « Mes pools »
        assert json.loads(get(rpc, f"/pool/of/{me}")[2])["count"] == 0
        assert page.locator(".tabs button", has_text="Mes pools").count() == 0
        assert not errors, errors

        # ---- sur une adresse sans https, le portefeuille ne peut pas s'ouvrir : la fiche le dit
        plain = browser.new_context(locale="fr-FR")
        plain.add_init_script("Object.defineProperty(window, 'isSecureContext', {get: () => false})")
        other = plain.new_page()
        other.goto(url + "/pools#/" + pool)
        other.locator("#insecure", has_text="adresse en https").wait_for()
        other.fill("#pay", "10")
        other.locator("#got", has_text="Tu reçois").wait_for()
        assert other.locator("#buy").is_hidden() and other.locator("#how").count() == 0
        browser.close()


def test_buy_through_the_public_gateway_of_the_test_network(tmp_path, procs):
    """Le testnet en HTTPS (deploy/testnet-rsvm-https.sh) : les pages ne viennent pas d'un
    validateur mais d'une passerelle publique, un observateur sans clé qui accepte les
    transactions signées avec des limites strictes. Ici le même montage : le réseau est
    créé comme par deploy/testnet-rsvm.sh, la passerelle par la même commande, et le
    navigateur s'annonce comme derrière le serveur web (X-Forwarded-For)."""
    net = str(tmp_path / "net")
    base = free_base_port(12)
    regam("init", "--dir", net, "--validators", "4", "--host", "127.0.0.1", "--listen", "127.0.0.1",
          "--base-port", str(base), "--public-status", "--block-time-ms", "300")
    for i in range(1, 5):
        start_node(procs, os.path.join(net, f"node{i}"))
    configs = [json.load(open(os.path.join(net, f"node{i}", "config.json"))) for i in range(1, 5)]
    # le nœud qui prend les transactions de la ligne de commande : pas celui de la page publique
    direct = next(c["rpc_port"] for c in configs if c.get("rpc_allow_tx", True))
    assert any(not c.get("rpc_allow_tx", True) for c in configs)
    wait_for(lambda: json.loads(get(direct, "/status")[2])["height"] >= 3, timeout=60)
    gw = str(tmp_path / "public")
    regam("passerelle", "--from", os.path.join(net, "node1"), "--home", gw,
          "--p2p-port", str(base + 10), "--rpc-port", str(base + 11))
    start_node(procs, gw)
    rpc = base + 11
    assert json.load(open(os.path.join(gw, "config.json")))["public_gateway"] is True
    wait_for(lambda: get(rpc, "/status")[0] == 200 and json.loads(get(rpc, "/status")[2])["height"] >= 3, timeout=60)
    cli, url = f"http://127.0.0.1:{direct}", f"http://127.0.0.1:{rpc}"
    faucet = os.path.join(net, "faucet.json")
    source = os.path.join(EXAMPLES, "pool.rsc")
    read = lambda path: json.loads(get(rpc, path)[2])     # noqa: E731  (lu sur la passerelle)

    def receipt(out: str) -> dict:
        tx_hash = re.search(r"transaction ([0-9a-f]{64})", out).group(1)
        wait_for(lambda: get(rpc, f"/receipt/{tx_hash}")[0] == 200, timeout=60)
        return read(f"/receipt/{tx_hash}")

    out = regam("token-create", "--rpc", cli, "--key", faucet, "--symbol", "ATLAS",
                "--name", "Atlas Coin", "--supply", "1 000 000", "--decimals", "0").stdout
    tid = re.search(r"identifiant du jeton : ([0-9a-f]{64})", out).group(1)
    wait_for(lambda: get(rpc, f"/token/{tid}")[0] == 200, timeout=60)
    until = int(time.time() * 1000) + 90 * 86_400_000
    out = regam("contract-deploy", "--rpc", cli, "--key", faucet, "--runtime", source,
                "--args", f"0x{tid} {until}", "--gas", "1500000").stdout
    pool = re.search(r"adresse du contrat : (RG[0-9a-f]+)", out).group(1)
    assert receipt(out)["success"] is True
    regam("token-send", "--rpc", cli, "--key", faucet, "--token", tid, "--to", pool, "--amount", "600 000")
    held = lambda who: int(read(f"/token/{tid}/{who}")["balance"])        # noqa: E731
    wait_for(lambda: held(pool) == 600_000, timeout=60)
    assert receipt(regam("contract-call", "--rpc", cli, "--key", faucet, "--to", pool, "--script", source,
                         "--fn", "open", "--params", "600000", "--amount", "2000",
                         "--gas", "300000").stdout)["success"] is True
    # la passerelle a suivi la chaîne : elle liste le pool et donne sa fiche
    wait_for(lambda: read("/pool/list")["count"] == 1, timeout=60)
    assert read(f"/pool/{pool}")["state"] == "open"

    with playwright.sync_playwright() as p:
        try:
            browser = p.chromium.launch()
        except Exception as e:                       # no browser on this machine
            pytest.skip(f"Chromium absent: {e}")
        context = browser.new_context(locale="fr-FR", extra_http_headers={"X-Forwarded-For": "203.0.113.9"})
        page = context.new_page()
        errors, dialogs, refused = [], [], []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("dialog", lambda d: (dialogs.append(d.message), d.accept()))
        page.on("response", lambda r: refused.append(r.url) if r.status == 429 else None)
        page.goto(url + "/pools")
        page.wait_for_selector(".list .item")
        page.click(".list .item")
        page.wait_for_selector(".lock h2")
        page.fill("#pay", "10")
        page.locator("#got", has_text="Tu reçois").wait_for()
        page.click("#buy")
        page.click("text=Créer un portefeuille")
        me = page.locator("p.mono").inner_text().strip()
        page.check("#copied")
        page.click("text=Continuer")
        page.fill("input >> nth=0", "mot-de-passe-solide")
        page.fill("input >> nth=1", "mot-de-passe-solide")
        page.click("text=Enregistrer dans ce navigateur")
        page.wait_for_selector("#pool-go")
        regam("send", "--rpc", cli, "--key", faucet, "--to", me, "--amount", "50")
        wait_for(lambda: int(read(f"/account/{me}")["balance"]) == 50 * UNIT, timeout=60)
        quote = int(read(f"/pool/{pool}/buy/{10 * UNIT}")["out"])
        page.click("#pool-go")
        page.locator("#pool .msg.ok", has_text="Acheté").wait_for(timeout=90_000)
        assert len(dialogs) == 1 and "Acheter au pool" in dialogs[0]
        assert held(me) == quote and held(pool) == 600_000 - quote
        # le validateur qui ne prend pas de transactions n'a rien eu à faire : tout est passé
        # par la passerelle, sans qu'elle refuse une requête pour excès de demandes
        assert not refused, refused
        assert not errors, errors
        browser.close()
