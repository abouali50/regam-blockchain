"""La répartition de la monnaie : GET /distribution et la page #/repartition de l'explorateur.

Un lecteur de l'explorateur voyait combien de RGC existent et combien ont été minés, donc
combien la genèse en a créé, mais ni les adresses qui les détiennent, ni à quoi sert chaque
fonds, ni ce qui y est bloqué (29 décembre 2026). La réponse est lue dans la genèse du nœud
et dans l'état de la chaîne : aucun essai ici n'envoie quoi que ce soit à la chaîne.

Les essais de la page ont besoin de Playwright et de Chromium ; ils sont sautés là où ils
manquent. Author: Aziz Mernissi."""
import json
import re

import pytest

from regam import UNIT, Blockchain, Genesis, KeyPair, Params, format_address
from regam.config import YEAR_BLOCKS
from regam.distribution import distribution
from regam.shard import shard_of
from test_cli import get, procs  # noqa: F401
from test_explorateur import gateway  # noqa: F401
from test_traduction import laisse, ouvert

P = Params(committee_min=4)
DEPOSIT = 10 * P.min_deposit
MILLION = 1_000_000 * UNIT


def _genesis(params=P):
    """Une genèse comme celle de « regam init » : un fonds libre, deux fonds à calendrier."""
    free, eco, team, plain = (KeyPair.generate() for _ in range(4))
    vkeys = [KeyPair.generate() for _ in range(4)]
    balances = {free.address: 50 * MILLION, eco.address: 150 * MILLION,
                team.address: 100 * MILLION, plain.address: 7 * UNIT}
    labels = {free.address: "communauté et liquidité", eco.address: "fonds écosystème",
              team.address: "équipe fondatrice"}
    vesting = {eco.address: (0, 4 * YEAR_BLOCKS), team.address: (YEAR_BLOCKS, 5 * YEAR_BLOCKS)}
    genesis = Genesis(params, 1_700_000_000_000, balances,
                      [(k.public, DEPOSIT) for k in vkeys], vesting, labels)
    return genesis, (free, eco, team, plain), vkeys


def test_the_genesis_is_told_fund_by_fund():
    genesis, (free, eco, team, plain), vkeys = _genesis()
    chain = Blockchain(genesis)
    d = distribution(genesis, chain)
    created = 300 * MILLION + 7 * UNIT + 4 * DEPOSIT
    assert int(d["genesis_total"]) == created == int(d["total_supply"])
    assert int(d["max_supply"]) == P.max_supply and int(d["mining_reserve"]) == P.mining_reserve
    assert int(d["minted"]) == 0 and int(d["to_mine"]) == P.mining_reserve and d["height"] == 0
    assert d["genesis_timestamp_ms"] == genesis.timestamp_ms and d["block_time_ms"] == P.block_time_ms

    # le plus gros d'abord ; chaque fonds porte son nom, son calendrier et ce qu'il détient
    funds = d["funds"]
    assert [int(f["genesis_amount"]) for f in funds] == [150 * MILLION, 100 * MILLION, 50 * MILLION, 7 * UNIT]
    by = {f["label"]: f for f in funds}
    assert set(by) == {"communauté et liquidité", "fonds écosystème", "équipe fondatrice", None}
    assert by["fonds écosystème"]["vesting"] == {"cliff": 0, "end": 4 * YEAR_BLOCKS}
    assert by["équipe fondatrice"]["vesting"] == {"cliff": YEAR_BLOCKS, "end": 5 * YEAR_BLOCKS}
    assert by["communauté et liquidité"]["vesting"] is None and by[None]["vesting"] is None

    # « bloqué » est ce que la chaîne refuserait de dépenser au prochain bloc, comme /account
    state = chain.state
    for kp, label in ((free, "communauté et liquidité"), (eco, "fonds écosystème"),
                      (team, "équipe fondatrice"), (plain, None)):
        acc, f = state.committed(kp.address), by[label]
        assert int(f["balance"]) == acc.balance and int(f["deposit"]) == acc.stake == 0
        assert int(f["locked"]) == acc.locked(1) and int(f["spendable"]) == acc.spendable(1)
        assert int(f["locked"]) + int(f["spendable"]) == int(f["balance"])
    assert int(by["équipe fondatrice"]["locked"]) == 100 * MILLION          # tout, avant la falaise
    assert 0 < int(by["fonds écosystème"]["spendable"]) < UNIT * 10          # un bloc de libéré
    assert int(by["communauté et liquidité"]["locked"]) == 0
    assert int(d["locked"]) == sum(int(f["locked"]) for f in funds)

    # les premiers validateurs, avec leur dépôt
    assert [v["genesis_deposit"] for v in d["validators"]] == [str(DEPOSIT)] * 4
    assert [v["deposit"] for v in d["validators"]] == [str(DEPOSIT)] * 4
    assert json.loads(json.dumps(d)) == d                                    # rien que du JSON


def test_what_was_mined_is_taken_off_what_is_left():
    genesis, _, _ = _genesis()
    chain = Blockchain(genesis)
    chain.state.minted = 12_345 * UNIT          # ce que des blocs auraient créé
    d = distribution(genesis, chain)
    assert int(d["minted"]) == 12_345 * UNIT
    assert int(d["to_mine"]) == P.mining_reserve - 12_345 * UNIT
    chain.state.minted = P.mining_reserve + 1    # jamais négatif, quoi qu'il arrive
    assert distribution(genesis, chain)["to_mine"] == "0"


def test_an_address_of_another_shard_has_no_figures():
    params = Params(committee_min=4, shard_count=2)
    genesis, keys, vkeys = _genesis(params)
    chain = Blockchain(genesis, shard_id=0)
    d = distribution(genesis, chain)
    assert len(d["funds"]) == 4 and len(d["validators"]) == 4       # la genèse reste dite en entier
    for kp in keys:
        f = next(f for f in d["funds"] if f["address"] == format_address(kp.address))
        here = shard_of(kp.address, 2) == 0
        assert (f["balance"] is not None) == here and (f["locked"] is not None) == here
    for kp, v in zip(vkeys, d["validators"]):
        assert (v["deposit"] is not None) == (shard_of(kp.address, 2) == 0)


# ------------------------------------------------------------------ sur un vrai nœud
LABELS = {"communauté et liquidité", "réserve de sécurité réseau",
          "fonds écosystème et développement (déblocage linéaire sur 4 ans)",
          "équipe fondatrice (1 an de blocage, puis 4 ans linéaires)"}


def _distribution(port):
    status, ctype, body = get(port, "/distribution")
    assert status == 200 and ctype.startswith("application/json")
    return json.loads(body)


def test_the_gateway_answers_the_distribution(gateway):
    d = _distribution(gateway)
    # « regam init » répartit tout ce qui n'est pas réservé au minage
    assert int(d["genesis_total"]) + int(d["mining_reserve"]) == int(d["max_supply"])
    assert int(d["to_mine"]) == int(d["mining_reserve"]) - int(d["minted"]) and int(d["minted"]) > 0
    by = {f["label"]: f for f in d["funds"]}
    assert LABELS <= set(by) and len(d["validators"]) == 4
    team = by["équipe fondatrice (1 an de blocage, puis 4 ans linéaires)"]
    assert team["locked"] == team["genesis_amount"] == team["balance"] and team["spendable"] == "0"
    eco = by["fonds écosystème et développement (déblocage linéaire sur 4 ans)"]
    assert 0 < int(eco["spendable"]) and int(eco["locked"]) + int(eco["spendable"]) == int(eco["balance"])
    for label in ("communauté et liquidité", "réserve de sécurité réseau"):
        assert by[label]["vesting"] is None and by[label]["locked"] == "0"
    # les mêmes chiffres que la page d'une adresse : un fonds sans calendrier ne bouge pas tout seul
    free = by["communauté et liquidité"]
    account = json.loads(get(gateway, "/account/" + free["address"])[2])
    assert all(account[k] == free[k] for k in ("balance", "locked", "spendable", "deposit"))
    # un fonds à calendrier se libère bloc après bloc : /account, lu entre deux lectures, est entre les deux
    account = json.loads(get(gateway, "/account/" + eco["address"])[2])
    later = {f["label"]: f for f in _distribution(gateway)["funds"]}[eco["label"]]
    assert int(eco["locked"]) >= int(account["locked"]) >= int(later["locked"])
    # la somme des fonds et des dépôts est ce que la genèse a créé
    assert (sum(int(f["genesis_amount"]) for f in d["funds"])
            + sum(int(v["genesis_deposit"]) for v in d["validators"])) == int(d["genesis_total"])
    # lecture seule : pas d'autre méthode, pas d'autre chemin
    assert get(gateway, "/distribution", {"x": 1})[0] == 404 and get(gateway, "/distribution/x")[0] == 404


def test_the_page_shows_the_funds_and_what_is_locked(gateway):
    playwright = pytest.importorskip("playwright.sync_api")
    d = _distribution(gateway)
    with playwright.sync_playwright() as p:
        try:
            browser = p.chromium.launch()
        except Exception as e:                       # no browser on this machine
            pytest.skip(f"Chromium absent: {e}")
        page = browser.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        # depuis l'accueil, par le lien de l'en-tête
        page.goto(f"http://127.0.0.1:{gateway}/")
        page.wait_for_selector("#committee tr")
        page.click("header a[href='#/repartition']")
        page.wait_for_selector("#funds tr")
        page.wait_for_selector("#genesis-validators tr")
        assert page.locator("#funds tr").count() == len(d["funds"])
        assert page.locator("#genesis-validators tr").count() == 4
        text = page.inner_text("#view")
        for label in LABELS:                         # le nom de chaque fonds, tel que la genèse le donne
            assert label[1:] in text
        assert "Aucun blocage" in text and "Tout est bloqué jusqu’au bloc" in text
        assert "Libéré peu à peu depuis le premier bloc" in text and "vers " in text
        # les six compteurs : le maximum, la genèse, ce qui est bloqué, le minage
        shown = lambda box: re.sub(r"\D", "", page.inner_text(box))            # noqa: E731
        assert shown("#d-max") == str(int(d["max_supply"]) // UNIT)
        assert shown("#d-genesis") == str(int(d["genesis_total"]) // UNIT)
        assert shown("#d-reserve") == str(int(d["mining_reserve"]) // UNIT)
        assert int(shown("#d-locked")) > 0 and int(shown("#d-left")) > 0
        # rien à la merci d'une traduction : montants, adresses et hauteurs sont des données entières
        assert laisse(page) == []
        assert ouvert(page, "#d-max, #d-genesis, #d-locked, #d-reserve, #d-minted, #d-left, "
                            "#funds td:nth-child(n+2):nth-child(-n+6), #genesis-validators td") == ""
        # l'adresse d'un fonds mène à sa page, où le blocage se lit aussi
        team = next(f for f in d["funds"] if f["label"].startswith("équipe"))
        page.click(f"#funds a[href='#/adresse/{team['address']}']")
        page.wait_for_selector("dl")
        assert "Bloqué (déblocage progressif)" in page.inner_text("dl")
        # et la page s'ouvre aussi directement par son adresse
        page.goto(f"http://127.0.0.1:{gateway}/#/repartition")
        page.reload()
        page.wait_for_selector("#funds tr")
        assert not errors
        browser.close()
