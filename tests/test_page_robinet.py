"""La page du robinet d'essai (GET /robinet), son bouton dans le portefeuille et son lien
dans la page des pools, dans un vrai navigateur, sur un vrai réseau local : quatre
validateurs et une passerelle publique qui tient le robinet, comme sur le serveur du
testnet. Les validateurs, eux, n'ont pas de robinet : rien ne s'y montre.
Needs Playwright and Chromium; skipped where they are missing. Author: Aziz Mernissi."""
from __future__ import annotations

import json
import os

import pytest

from regam.crypto import KeyPair, format_address

from test_cli import free_base_port, get, procs, regam, start_node, wait_for  # noqa: F401
from test_traduction import garde, laisse, ouvert
from test_creer_pool import plain

playwright = pytest.importorskip("playwright.sync_api")

UNIT = 10 ** 9


def test_the_tap_in_a_real_browser(tmp_path, procs):
    net = str(tmp_path / "net")
    base = free_base_port(12)
    regam("init", "--dir", net, "--base-port", str(base), "--block-time-ms", "300")
    for i in range(1, 5):
        start_node(procs, os.path.join(net, f"node{i}"))
    rpc = base + 1
    wait_for(lambda: json.loads(get(rpc, "/status")[2])["height"] >= 3, timeout=60)

    # ---- la passerelle publique et son robinet : une clé à part, une petite réserve
    gw = str(tmp_path / "passerelle")
    regam("passerelle", "--from", os.path.join(net, "node1"), "--home", gw,
          "--p2p-port", str(base + 8), "--rpc-port", str(base + 9))
    key = os.path.join(gw, "robinet.json")
    regam("keygen", "--out", key)
    with open(key) as f:
        tap = json.load(f)["address"]
    with open(os.path.join(gw, "config.json")) as f:
        config = json.load(f)
    config["faucet"] = {"key": key, "amount": 20, "per_client": 3, "per_day": 4}
    with open(os.path.join(gw, "config.json"), "w") as f:
        json.dump(config, f)
    regam("send", "--rpc", f"http://127.0.0.1:{rpc}", "--key", os.path.join(net, "faucet.json"),
          "--to", tap, "--amount", "100")
    start_node(procs, gw)
    gate = base + 9
    url = f"http://127.0.0.1:{gate}"
    read = lambda path: json.loads(get(gate, path)[2])     # noqa: E731
    wait_for(lambda: read("/faucet")["balance"] == str(100 * UNIT), timeout=60)
    assert read("/status")["faucet"] is True and "faucet" not in json.loads(get(rpc, "/status")[2])
    assert read("/faucet") == {"enabled": True, "amount": str(20 * UNIT), "address": tap,
                               "balance": str(100 * UNIT), "per_client": 3, "per_day": 4, "left_today": 4}
    assert get(rpc, "/robinet")[0] == 404 and get(rpc, "/faucet")[0] == 404     # un validateur n'a pas de robinet
    fresh = lambda: format_address(KeyPair.generate().address)                  # noqa: E731
    balance = lambda who: int(read(f"/account/{who}")["balance"])               # noqa: E731

    with playwright.sync_playwright() as p:
        try:
            browser = p.chromium.launch()
        except Exception as e:                       # no browser on this machine
            pytest.skip(f"Chromium absent: {e}")
        page = browser.new_context(locale="fr-FR").new_page()
        errors, dialogs, posts = [], [], []
        page.on("pageerror", lambda e: errors.append(str(e)))
        # (une réponse 4xx du robinet est un refus attendu : le navigateur la note, ce n'est pas une faute)
        page.on("console", lambda m: errors.append(m.text)
                if m.type == "error" and not m.text.startswith("Failed to load resource") else None)
        page.on("dialog", lambda d: (dialogs.append(d.message), d.dismiss()))
        page.on("request", lambda r: posts.append(r.post_data) if r.method == "POST" else None)
        said = lambda sel: plain(page.inner_text(sel))                          # noqa: E731

        # ---- la page des pools d'un réseau d'essai mène au robinet ; celle d'un validateur, non
        page.goto(f"http://127.0.0.1:{rpc}/pools")
        page.wait_for_selector("#count")
        assert page.locator("#tap-nav").count() == 0 and page.locator("#tap-link").count() == 0
        page.goto(url + "/pools")
        page.wait_for_selector("#tap-link")
        assert said("#tap-link") == ("Ce réseau est un réseau d’essai : ses RGC ne valent rien. "
                                     "Pour essayer, reçois des RGC d’essai au robinet.")
        assert page.get_attribute("#tap-nav", "href") == "/robinet" and said("#tap-nav") == "Robinet d’essai"
        assert page.locator("#tap-nav").count() == 1
        page.click(".brand")                                    # l'accueil relu : le lien n'est pas ajouté deux fois
        page.wait_for_function("location.hash === '#/'")
        page.wait_for_selector("#tap-link")
        page.wait_for_timeout(300)
        assert page.locator("#tap-nav").count() == 1 and page.locator("#tap-link").count() == 1
        page.click("#tap-link a")

        # ---- la page : ce qu'elle annonce vient du nœud
        page.wait_for_selector("#today:not([hidden])")
        assert page.url == url + "/robinet"
        assert said("h1") == "Des RGC d’essai, pour tout essayer"
        assert said("#gift") == "20" and said("#go") == "Recevoir 20 RGC d’essai"
        assert said("#left") == "Il reste 4 dons sur 4 aujourd’hui."
        assert said("#reserve") == "Réserve du robinet : 100 RGC d’essai."
        assert said("#rule-client") == "3 dons par jour au plus depuis la même connexion Internet."
        assert said("#rule-enough") == "Rien pour une adresse qui a déjà 20 RGC ou plus."
        assert ouvert(page, "#gift") == "" and laisse(page) == []     # rien à la merci d'une traduction automatique
        assert page.get_attribute("#tank", "class") == "tank"
        assert page.evaluate("document.querySelector('#tank i').style.width") == "100%"
        assert page.locator("input").count() == 1 and page.locator("input[type=password]").count() == 0

        # ---- ce qui n'est pas une adresse : dit sur place, rien n'est demandé au robinet
        for bad in ("", "bonjour", "RG123", fresh()[:-1], fresh() + "0", fresh().upper(), "0x" + "ab" * 36):
            page.fill("#to", bad)
            page.click("#go")
            assert said("#said-text") == ("Ce n’est pas une adresse REGAM. Copie ton adresse en entier depuis "
                                          "ton portefeuille : elle commence par RG.")
            assert page.get_attribute("#said-text", "class") == "said no"
        assert posts == []
        # une lettre mal copiée : la forme est bonne, le nœud refuse par le contrôle de l'adresse
        good = fresh()
        page.fill("#to", good[:-1] + ("0" if good[-1] != "0" else "1"))
        page.click("#go")
        page.locator("#said-text.no", has_text="Ce n’est pas une adresse REGAM").wait_for()
        assert len(posts) == 1 and balance(good) == 0

        # ---- une adresse : le don part, puis arrive ; la page le dit et mène à la suite
        page.fill("#to", "  " + good + " ")
        page.click("#go")
        page.locator("#said-text.wait", has_text="C’est parti : 20 RGC d’essai vont vers ton adresse.").wait_for()
        assert "20 RGC" in garde(page) and laisse(page) == []     # rien à la merci d'une traduction automatique
        assert json.loads(posts[-1]) == {"to": good}                  # l'adresse, et rien d'autre
        page.locator("#said-text.ok").wait_for(timeout=30_000)
        assert said("#said-text") == "Arrivés : ton adresse a maintenant 20 RGC d’essai."
        assert laisse(page) == []
        assert balance(good) == 20 * UNIT
        assert page.get_attribute("#to-wallet", "href") == "/portefeuille"
        assert page.get_attribute("#to-pools", "href") == "/pools"
        page.locator("#left", has_text="Il reste 3 dons sur 4 aujourd’hui.").wait_for()
        assert page.evaluate("document.querySelector('#tank i').style.width") == "75%"
        # relue dès l'arrivée du don, sans attendre la relecture de la demi-minute ; en pièces entières
        page.locator("#reserve", has_text="Réserve du robinet : 79 RGC d’essai.").wait_for(timeout=5_000)
        assert "79 RGC" in garde(page) and laisse(page) == []
        # la même adresse une seconde fois : une fois par jour
        page.click("#go")
        page.locator("#said-text.no", has_text="Cette adresse a déjà reçu ses RGC d’essai aujourd’hui.").wait_for()
        assert said("#said-text").endswith("Reviens dans 24 h.") or said("#said-text").endswith("Reviens dans 23 h 59.")
        assert balance(good) == 20 * UNIT and len(posts) == 3

        # ---- le portefeuille : son bouton demande pour sa propre adresse, sans quitter la page
        page.goto(url + "/portefeuille")
        page.click("text=Créer un portefeuille")
        me = page.locator("p.mono").inner_text().strip()
        page.check("#copied")
        page.click("text=Continuer")
        page.fill("input >> nth=0", "mot-de-passe-solide")
        page.fill("input >> nth=1", "mot-de-passe-solide")
        page.click("text=Enregistrer dans ce navigateur")
        page.locator("#tap:not([hidden])").wait_for()
        assert said("#tap-go") == "Recevoir 20 RGC d’essai"
        assert "Réseau d’essai : ces RGC ne valent rien" in said("#tap")
        seen = len(posts)
        page.click("#tap-go")
        page.locator("#tap-said.msg.ok", has_text="C’est parti : 20 RGC d’essai arrivent sur ton adresse").wait_for()
        assert laisse(page) == []
        assert len(posts) == seen + 1 and json.loads(posts[-1]) == {"to": me}
        page.locator(".big", has_text="20 RGC").wait_for(timeout=30_000)
        assert balance(me) == 20 * UNIT
        # un refus se dit dans le portefeuille avec les mêmes phrases (réponses mises en scène)
        answer = lambda status, body: (lambda route: route.fulfill(status=status, json=body)     # noqa: E731
                                       if route.request.method == "POST" else route.fallback())
        for status, body, sentence in (
                (429, {"reason": "address", "retry_ms": 3_600_000}, "Cette adresse a déjà reçu ses RGC d’essai aujourd’hui. Reviens dans 1 h."),
                (403, {"reason": "enough", "retry_ms": 0}, "Cette adresse a déjà 20 RGC ou plus : le robinet garde ses pièces pour les adresses vides."),
                (429, {"error": "too many requests, slow down"}, "Trop de demandes à la suite. Attends quelques secondes, puis réessaie.")):
            handler = answer(status, body)
            page.route("**/faucet", handler)
            page.click("#tap-go")
            page.locator("#tap-said.msg.bad", has_text=sentence).wait_for()
            assert said("#tap-said") == sentence and page.locator("#tap-go").is_enabled()
            assert laisse(page) == []
            page.unroute("**/faucet", handler)
        assert balance(me) == 20 * UNIT
        seen = len(posts)

        # ---- le lien du portefeuille vers la page : l'adresse est déjà dans le champ
        third = fresh()
        page.goto(url + "/robinet#" + third)
        page.wait_for_selector("#today:not([hidden])")
        assert page.input_value("#to") == third
        assert said("#left") == "Il reste 2 dons sur 4 aujourd’hui."
        page.goto(url + "/robinet#%3Cimg%20src%3Dx%20onerror%3Dalert(1)%3E")       # un lien piégé : ignoré
        page.reload()
        page.wait_for_selector("#today:not([hidden])")
        assert page.input_value("#to") == "" and page.locator("main img").count() == 0
        page.goto(url + "/robinet#%")                                               # un lien illisible aussi
        page.reload()
        page.wait_for_selector("#today:not([hidden])")
        assert page.input_value("#to") == ""

        # ---- trois dons depuis la même connexion, pas un de plus
        # (le don n'est dit « arrivé » que lorsque le solde le montre : ici, les deux
        # premières lectures du solde répondent encore zéro)
        early = []

        def not_yet(route):
            early.append(1)
            if len(early) <= 2:
                route.fulfill(json={"balance": "0"})
            else:
                route.fallback()
        page.route(f"**/account/{third}", not_yet)
        page.fill("#to", third)
        page.click("#go")
        page.locator("#said-text.wait", has_text="C’est parti").wait_for()
        page.locator("#said-text.ok").wait_for(timeout=30_000)
        assert said("#said-text") == "Arrivés : ton adresse a maintenant 20 RGC d’essai." and len(early) >= 3
        page.unroute(f"**/account/{third}", not_yet)
        page.locator("#left", has_text="Il reste 1 don sur 4 aujourd’hui.").wait_for()
        fourth = fresh()
        page.fill("#to", fourth)
        page.click("#go")
        page.locator("#said-text.no", has_text="Tu as déjà reçu plusieurs dons aujourd’hui depuis cette connexion Internet.").wait_for()
        assert "Reviens dans 2" in said("#said-text") and balance(fourth) == 0
        assert read("/faucet")["left_today"] == 1 and len(posts) == seen + 2

        # ---- chaque refus a sa phrase (réponses mises en scène : le robinet n'est pas sollicité)
        staged = [
            (403, {"reason": "enough", "retry_ms": 0}, "Cette adresse a déjà 20 RGC ou plus : le robinet garde ses pièces pour les adresses vides."),
            (429, {"reason": "day", "retry_ms": 3 * 3_600_000 + 5 * 60_000}, "Le robinet a tout donné pour aujourd’hui. Reviens dans 3 h 05."),
            (429, {"reason": "client", "retry_ms": 40 * 60_000}, "Tu as déjà reçu plusieurs dons aujourd’hui depuis cette connexion Internet. Reviens dans 40 minutes."),
            (429, {"reason": "address", "retry_ms": 30_000}, "Cette adresse a déjà reçu ses RGC d’essai aujourd’hui. Reviens dans une minute."),
            (429, {"reason": "busy", "retry_ms": 5_000}, "Le robinet est très demandé en ce moment. Réessaie dans quelques secondes."),
            (403, {"reason": "empty", "retry_ms": 0}, "Le robinet est vide pour l’instant. Reviens plus tard."),
            (403, {"reason": "self", "retry_ms": 0}, "Cette adresse est celle du robinet lui-même."),
            (403, {"reason": "origin", "retry_ms": 0}, "Cette demande vient d’une autre page : le robinet ne répond qu’à sa propre page."),
            (403, {"reason": "real", "retry_ms": 0}, "Ce réseau est un réseau réel : il n’a pas de robinet."),
            (404, {"error": "no faucet on this node"}, "Ce réseau n’a pas de robinet."),
            (429, {"error": "too many requests, slow down"}, "Trop de demandes à la suite. Attends quelques secondes, puis réessaie."),
            (502, {}, "Le robinet ne répond pas. Réessaie dans un instant."),
            (403, {"reason": "<b>inconnue</b>", "retry_ms": "<i>"}, "Le robinet ne répond pas. Réessaie dans un instant."),
        ]
        for status, body, sentence in staged:
            handler = answer(status, body)
            page.route("**/faucet", handler)
            page.click("#go")
            page.locator("#said-text.no", has_text=sentence).wait_for()
            assert said("#said-text") == sentence
            assert laisse(page) == []
            page.unroute("**/faucet", handler)
        cut = lambda route: route.abort() if route.request.method == "POST" else route.fallback()   # noqa: E731
        page.route("**/faucet", cut)                                    # la connexion tombe
        page.click("#go")
        page.locator("#said-text.no", has_text="Le robinet ne répond pas.").wait_for()
        page.unroute("**/faucet", cut)
        assert balance(fourth) == 0 and read("/faucet")["left_today"] == 1

        # ---- le réservoir vide, un don qui n'est pas un nombre rond, un nœud qui n'a plus de robinet
        # revenir sur l'onglet relit les chiffres tout de suite (sans attendre la relecture de la demi-minute)
        back = "document.dispatchEvent(new Event('visibilitychange'))"
        dry = lambda route: route.fulfill(json={"enabled": True, "amount": str(5 * UNIT // 2), "address": tap,   # noqa: E731
                                                "balance": str(7 * UNIT + 999_999_999), "per_client": 1, "per_day": 4, "left_today": 0})
        page.route("**/faucet", dry)
        page.evaluate(back)
        page.locator("#left", has_text="Le robinet n’a plus rien à donner pour l’instant.").wait_for(timeout=5_000)
        assert page.get_attribute("#tank", "class") == "tank dry"
        assert page.evaluate("document.querySelector('#tank i').style.width") == "0%"
        assert said("#reserve") == "Réserve du robinet : 7 RGC d’essai."
        assert said("#rule-client") == "Un seul don par jour depuis la même connexion Internet."
        assert said("#gift") == "2,5" and said("#go") == "Recevoir 2,5 RGC d’essai"
        assert said("#rule-enough") == "Rien pour une adresse qui a déjà 2,5 RGC ou plus."
        page.unroute("**/faucet", dry)
        last = lambda route: route.fulfill(json={"enabled": True, "amount": str(20 * UNIT), "address": tap,    # noqa: E731
                                                 "balance": str(21 * UNIT), "per_client": 3, "per_day": 100, "left_today": 1})
        page.route("**/faucet", last)
        page.evaluate(back)
        page.locator("#left", has_text="Il reste 1 don sur 100 aujourd’hui.").wait_for(timeout=5_000)
        assert page.get_attribute("#tank", "class") == "tank"
        assert page.evaluate("document.querySelector('#tank i').style.width") == "3%"     # un fond reste visible
        page.unroute("**/faucet", last)
        gone = lambda route: route.fulfill(status=404, json={"error": "no faucet on this node"})          # noqa: E731
        page.route("**/faucet", gone)
        assert page.locator("#today").is_visible()
        page.evaluate(back)
        page.locator("#today").wait_for(state="hidden", timeout=5_000)
        page.unroute("**/faucet", gone)

        # ---- un portefeuille sur un réseau sans robinet : aucun bouton
        def no_tap(route):
            body = route.fetch().json()
            del body["faucet"]
            route.fulfill(json=body)
        page.route("**/status", no_tap)
        page.goto(url + "/portefeuille")
        page.fill("input[type=password]", "mot-de-passe-solide")
        page.click("text=Ouvrir")
        page.locator(".big", has_text="20 RGC").wait_for(timeout=30_000)
        page.wait_for_timeout(500)
        assert page.locator("#tap").is_hidden() and page.locator("#tap-go").is_hidden()
        page.unroute("**/status", no_tap)

        # ---- sur un téléphone, rien ne déborde
        phone = browser.new_context(locale="fr-FR", viewport={"width": 360, "height": 740}).new_page()
        phone.goto(url + "/robinet#" + fourth)
        phone.wait_for_selector("#today:not([hidden])")
        assert phone.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        assert not errors and not dialogs
        browser.close()
