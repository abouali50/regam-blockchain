"""The explorer page (GET /) behind a content filter that answers in the node's place.
Seen on the mainnet on 9 December 2026: a filter on the reader's computer answered
204, empty, to every /h/<number>; the page took the empty answer for a block and
showed « nœud injoignable ». Needs Playwright and Chromium; skipped where they are
missing. Author: Aziz Mernissi."""
import json
import os

import pytest

from test_cli import free_base_port, get, procs, regam, start_node, wait_for  # noqa: F401
from test_traduction import garde, laisse, ouvert

playwright = pytest.importorskip("playwright.sync_api")


@pytest.fixture
def gateway(tmp_path, procs):
    net = str(tmp_path / "net")
    base = free_base_port(10)
    regam("init", "--dir", net, "--base-port", str(base), "--block-time-ms", "300",
          "--epoch-blocks", "40", "--puzzle-bits", "2")
    for i in range(1, 5):
        start_node(procs, os.path.join(net, f"node{i}"))
    gw = str(tmp_path / "public")
    regam("passerelle", "--from", os.path.join(net, "node1"), "--home", gw,
          "--p2p-port", str(base + 8), "--rpc-port", str(base + 9))
    start_node(procs, gw)
    wait_for(lambda: json.loads(get(base + 9, "/status")[2])["height"] >= 3, timeout=60)
    return base + 9


def _open(p):
    try:
        return p.chromium.launch()
    except Exception as e:                       # no browser on this machine
        pytest.skip(f"Chromium absent: {e}")


def test_a_block_has_three_names(gateway):
    answers = [json.loads(get(gateway, f"/{name}/2")[2]) for name in ("h", "bloc", "block")]
    assert answers[0]["height"] == 2 and answers[0] == answers[1] == answers[2]


@pytest.mark.parametrize("filtered", [("/h/",), ("/h/", "/block/"), ("/block/", "/bloc/")])
def test_blocks_shown_when_a_filter_empties_some_addresses(gateway, filtered):
    empty = {"status": 204, "headers": {"Access-Control-Allow-Credentials": "true"}, "body": ""}
    with playwright.sync_playwright() as p:
        browser = _open(p)
        page = browser.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        for prefix in filtered:
            page.route(f"**{prefix}*", lambda route: route.fulfill(**empty))
        page.goto(f"http://127.0.0.1:{gateway}/")
        page.wait_for_selector("#blocks tr")
        page.wait_for_selector("#committee tr")
        assert page.locator("#pill").inner_text() == "en marche"
        # les hauteurs, les heures, les empreintes et les adresses : rien à la merci d'une traduction
        assert page.locator("#height").inner_text().strip() in garde(page) and laisse(page) == []
        # les nombres sans unité aussi : chaque case des tableaux et chaque compteur est une donnée entière
        assert ouvert(page, "#blocks td, #committee td, #height, #peers, #tickets, #reward, #pool, "
                            "#supply, #minted, #burned") == ""
        number = str(json.loads(get(gateway, "/status")[2])["chain_id"])
        assert number in page.inner_text("#net") and number in page.inner_text("#footer")
        assert number not in ouvert(page, "#net, #footer") and "voix" in ouvert(page, "#validators")
        assert not any(c.isdigit() for c in ouvert(page, "#validators, #epoch"))
        assert not errors
        browser.close()


def test_every_block_address_filtered_is_said_plainly(gateway):
    with playwright.sync_playwright() as p:
        browser = _open(p)
        page = browser.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        for prefix in ("/h/", "/bloc/", "/block/"):
            page.route(f"**{prefix}*", lambda route: route.fulfill(status=204, body=""))
        page.goto(f"http://127.0.0.1:{gateway}/")
        page.wait_for_selector("#committee tr")          # the rest of the page still lives
        assert "filtre" in page.locator("#pill").inner_text()
        assert page.locator("#height").inner_text().strip() not in ("", "—")
        assert not errors
        browser.close()
