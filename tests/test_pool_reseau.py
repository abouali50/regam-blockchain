"""Le pool avec cadenas sur un vrai réseau local, par la ligne de commande : les
commandes de docs/POOL.md, telles qu'on les tape sur un testnet, vente comprise (des
jetons joints à l'appel, règle CALL_TOKENS). Le passage de la date du cadenas est
vérifié dans tests/test_pool.py, où l'heure du bloc se règle à la main.
Author: Aziz Mernissi"""
import json
import os
import re
import time

from test_cli import free_base_port, get, procs, regam, start_node, wait_for  # noqa: F401

POOL = os.path.join(os.path.dirname(__file__), "..", "docs", "exemples-rsvm", "pool.rsc")
DAY = 86_400_000


def _receipt(rpc: int, out: str) -> dict:
    tx_hash = re.search(r"transaction ([0-9a-f]{64})", out).group(1)
    wait_for(lambda: get(rpc, f"/receipt/{tx_hash}")[0] == 200, timeout=60)
    return json.loads(get(rpc, f"/receipt/{tx_hash}")[2])


def _refused(receipt: dict, message: str) -> bool:
    return receipt["success"] is False and receipt["output"] == message.encode().hex()


def test_le_pool_avec_cadenas_en_ligne_de_commande(tmp_path, procs):
    net = str(tmp_path / "net")
    base = free_base_port(10)
    regam("init", "--dir", net, "--base-port", str(base), "--block-time-ms", "300")
    for i in range(1, 5):
        start_node(procs, os.path.join(net, f"node{i}"))
    rpc = base + 1
    url = f"http://127.0.0.1:{rpc}"
    wait_for(lambda: json.loads(get(rpc, "/status")[2])["height"] >= 2, timeout=60)
    status = json.loads(get(rpc, "/status")[2])
    assert status["contracts"] is True and status["tokens"] is True
    assert status["call_tokens"] is True                  # la vente joint des jetons à l'appel
    assert status["deposit_shares"] is True               # un nouveau réseau : le pool des mineurs selon le dépôt
    assert status["contract_nfts"] is True                # et les pièces uniques dans les contrats
    assert status["gas_schedule"] == 3                    # barème n° 3 : le n° 2 plus les prix des pièces
    creator = os.path.join(net, "faucet.json")            # le créateur du jeton et du pool
    buyer = str(tmp_path / "acheteur.json")
    buyer_addr = regam("keygen", "--out", buyer).stdout.split()[2]
    regam("send", "--rpc", url, "--key", creator, "--to", buyer_addr, "--amount", "100")

    def read(fn: str, params: str = "") -> int:
        out = regam("contract", "--rpc", url, "--address", pool, "--script", POOL, "--fn", fn,
                    "--params", params).stdout
        assert "appel (lecture seule) : succès" in out, out
        return int(re.search(r"\(= (\d+)\)", out).group(1))

    def call(key: str, fn: str, params: str = "", amount: str = "") -> dict:
        return _receipt(rpc, regam("contract-call", "--rpc", url, "--key", key, "--to", pool,
                                   "--script", POOL, "--fn", fn, "--params", params,
                                   "--amount", amount, "--gas", "300000").stdout)

    def held(address: str) -> int:
        status, _, body = get(rpc, f"/token/{tid}/{address}")
        return int(json.loads(body)["balance"]) if status == 200 else 0

    # 1. un jeton, sans décimales pour que les quantités se lisent telles quelles
    out = regam("token-create", "--rpc", url, "--key", creator, "--symbol", "POOL",
                "--name", "Jeton du pool", "--supply", "1 000 000", "--decimals", "0").stdout
    tid = re.search(r"identifiant du jeton : ([0-9a-f]{64})", out).group(1)
    wait_for(lambda: get(rpc, f"/token/{tid}")[0] == 200, timeout=60)

    # 2. le pool, avec un cadenas de 30 jours
    until = int(time.time() * 1000) + 30 * DAY
    out = regam("contract-deploy", "--rpc", url, "--key", creator, "--runtime", POOL,
                "--args", f"0x{tid} {until}", "--gas", "1500000").stdout
    pool = re.search(r"adresse du contrat : (RG[0-9a-f]+)", out).group(1)
    assert _receipt(rpc, out)["success"] is True
    assert read("state") == 0 and read("unlock_time") == until and read("locked") == 0

    # 3. le créateur envoie 100 000 jetons au pool, puis l'ouvre avec 1 000 RGC
    regam("token-send", "--rpc", url, "--key", creator, "--token", tid, "--to", pool,
          "--amount", "100 000")
    wait_for(lambda: get(rpc, f"/token/{tid}/{pool}")[0] == 200
             and json.loads(get(rpc, f"/token/{tid}/{pool}")[2])["balance"] == "100000", timeout=60)
    assert _refused(call(buyer, "open", "100000", "1"), "only the creator")
    assert call(creator, "open", "100000", "1000")["success"] is True
    assert read("state") == 1 and read("locked") == 1
    assert read("token_reserve") == 100_000 and read("rgc_reserve") == 1_000 * 10 ** 9

    # 4. un acheteur demande le prix, puis achète pour 10 RGC
    quote = read("quote_buy", "10rgc")
    assert quote == 987
    receipt = call(buyer, "buy", str(quote), "10")
    assert receipt["success"] is True and int(receipt["output"], 16) == 987
    assert json.loads(get(rpc, f"/token/{tid}/{buyer_addr}")[2])["balance"] == "987"
    # le portefeuille de l'acheteur le voit : la liste de ses jetons connaît un jeton reçu
    # d'un contrat, et le pool y trouve les siens
    listed = lambda address: {t["symbol"]: t["balance"]
                              for t in json.loads(get(rpc, f"/assets/{address}")[2])["tokens"]}
    wait_for(lambda: listed(buyer_addr) == {"POOL": "987"}, timeout=30)
    assert listed(pool) == {"POOL": str(100_000 - 987)}
    assert json.loads(get(rpc, f"/contract/{pool}")[2])["balance"] == str(1_010 * 10 ** 9)
    assert read("trade_count") == 1 and read("quote_buy", "10rgc") < quote

    # 5. l'acheteur revend 500 jetons, joints à son appel : une seule transaction
    out = regam("contract", "--rpc", url, "--address", pool, "--script", POOL, "--fn", "quote_sell",
                "--params", "500").stdout
    quote = int(re.search(r"\(= (\d+)\)", out).group(1))
    assert 4 * 10 ** 9 < quote < 6 * 10 ** 9              # environ 5 RGC pour 500 jetons
    # la lecture seule imagine la vente, jetons joints, sans rien écrire
    out = regam("contract", "--rpc", url, "--address", pool, "--script", POOL, "--fn", "sell",
                "--params", "0", "--from", buyer_addr, "--token", tid, "--token-amount", "500").stdout
    assert "appel (lecture seule) : succès" in out and f"(= {quote})" in out
    assert held(buyer_addr) == 987 and held(pool) == 100_000 - 987
    out = regam("contract-call", "--rpc", url, "--key", buyer, "--to", pool, "--script", POOL,
                "--fn", "sell", "--params", str(quote), "--token", tid, "--token-amount", "500",
                "--gas", "300000").stdout
    assert "avec 500 POOL" in out
    receipt = _receipt(rpc, out)
    assert receipt["success"] is True and int(receipt["output"], 16) == quote
    assert held(buyer_addr) == 487 and held(pool) == 100_000 - 487
    assert listed(buyer_addr) == {"POOL": "487"}
    assert json.loads(get(rpc, f"/contract/{pool}")[2])["balance"] == str(1_010 * 10 ** 9 - quote)
    assert read("trade_count") == 2 and read("total_paid_back") == quote
    # joindre des jetons à une fonction qui n'en prend pas est refusé avant tout envoi
    bad = regam("contract-call", "--rpc", url, "--key", buyer, "--to", pool, "--script", POOL,
                "--fn", "buy", "--params", "0", "--token", tid, "--token-amount", "5",
                "--gas", "300000", check=False)
    assert bad.returncode != 0 and "n'accepte pas de jetons" in bad.stderr + bad.stdout
    # et un mauvais prix rend les jetons au vendeur
    out = regam("contract-call", "--rpc", url, "--key", buyer, "--to", pool, "--script", POOL,
                "--fn", "sell", "--params", str(10 ** 12), "--token", tid, "--token-amount", "100",
                "--gas", "300000").stdout
    assert _refused(_receipt(rpc, out), "price moved: less than the minimum asked")
    assert held(buyer_addr) == 487
    pool_rgc = json.loads(get(rpc, f"/contract/{pool}")[2])["balance"]

    # 6. le cadenas tient : ni retrait, ni date avancée, pas même par le créateur
    assert _refused(call(creator, "withdraw"), "still locked")
    assert _refused(call(buyer, "withdraw"), "only the creator")
    assert _refused(call(creator, "extend", str(until - DAY)), "the lock can only be extended")
    assert call(creator, "extend", str(until + 30 * DAY))["success"] is True
    assert read("unlock_time") == until + 30 * DAY and read("locked") == 1
    assert json.loads(get(rpc, f"/contract/{pool}")[2])["balance"] == pool_rgc
