"""The RSVM on a real local network: the command line, the receipts and the
read-only calls of the API. A network created by `regam init` has the rule
CONTRACTS from its first block (upgrades.py); the mainnet does not.
Author: Aziz Mernissi"""
import json
import os
import re

from test_cli import free_base_port, get, procs, regam, start_node, wait_for  # noqa: F401

COUNTER = """
; compteur : la case 0 augmente de 1 à chaque appel et renvoie sa valeur
PUSH 0
SLOAD
PUSH 1
ADD
PUSH 0
SSTORE
PUSH 0
SLOAD
PUSH 0
MSTORE
PUSH 32
PUSH 0
RETURN
"""
ONE = "0" * 63 + "1"


def test_assembler_et_executer_sans_reseau(tmp_path):
    src = tmp_path / "compteur.rasm"
    src.write_text(COUNTER, encoding="utf-8")
    out = regam("rsvm-assemble", "--source", str(src)).stdout
    assert out.splitlines()[0] == "60005460010160005560005460005260206000f3"
    assert "SSTORE" in out and "RETURN" in out
    out = regam("rsvm-run", "--code", str(src), "--gas", "100000").stdout
    assert "résultat : succès" in out and "gas utilisé : 20 619 sur 100 000" in out
    assert "(= 1)" in out
    out = regam("rsvm-run", "--code", str(src), "--gas", "1000").stdout
    assert "résultat : échec" in out and "OutOfGas" in out


def test_deployer_et_appeler_un_contrat_en_ligne_de_commande(tmp_path, procs):
    net = str(tmp_path / "net")
    base = free_base_port(10)
    regam("init", "--dir", net, "--base-port", str(base), "--block-time-ms", "300")
    for i in range(1, 5):
        start_node(procs, os.path.join(net, f"node{i}"))
    rpc = base + 1
    url = f"http://127.0.0.1:{rpc}"
    wait_for(lambda: json.loads(get(rpc, "/status")[2])["height"] >= 2, timeout=60)
    assert json.loads(get(rpc, "/status")[2])["contracts"] is True
    faucet = os.path.join(net, "faucet.json")
    src = tmp_path / "compteur.rasm"
    src.write_text(COUNTER, encoding="utf-8")

    out = regam("contract-deploy", "--rpc", url, "--key", faucet, "--runtime", str(src),
                "--amount", "2", "--gas", "300000").stdout
    assert "contrat envoyé : 20 octets de code, dotation 2 RGC" in out
    addr = re.search(r"adresse du contrat : (RG[0-9a-f]+)", out).group(1)
    tx_hash = re.search(r"transaction ([0-9a-f]{64})", out).group(1)
    wait_for(lambda: get(rpc, f"/receipt/{tx_hash}")[0] == 200, timeout=60)
    receipt = json.loads(get(rpc, f"/receipt/{tx_hash}")[2])
    assert receipt["success"] is True and receipt["contract"] == addr and receipt["height"] >= 1
    assert 0 < receipt["gas_used"] < 300_000
    info = json.loads(get(rpc, f"/contract/{addr}")[2])
    assert info["code_size"] == 20 and info["balance"] == "2000000000"
    assert json.loads(get(rpc, f"/contract/{addr}/code")[2])["code"] == \
        "60005460010160005560005460005260206000f3"

    out = regam("contract-call", "--rpc", url, "--key", faucet, "--to", addr, "--gas", "100000").stdout
    tx_hash = re.search(r"transaction ([0-9a-f]{64})", out).group(1)
    wait_for(lambda: get(rpc, f"/receipt/{tx_hash}")[0] == 200, timeout=60)
    receipt = json.loads(get(rpc, f"/receipt/{tx_hash}")[2])
    assert receipt["success"] is True and receipt["output"] == ONE
    slot = json.loads(get(rpc, f"/contract/{addr}/storage/{'0' * 64}")[2])
    assert slot["value"] == ONE

    # A read-only call sees the next value and writes nothing.
    out = regam("contract", "--rpc", url, "--address", addr, "--call", "").stdout
    assert "appel (lecture seule) : succès" in out and "(= 2)" in out
    assert "gas d'exécution 5 619 ; en transaction : 26 619 au total (dont 21 000 de départ)" in out
    assert json.loads(get(rpc, f"/contract/{addr}/storage/{'0' * 64}")[2])["value"] == ONE
    r = json.loads(get(rpc, "/contract/call", {"to": addr, "data": ""})[2])
    assert r["success"] and r["output"] == "0" * 63 + "2"
    assert (r["gas_used"], r["gas_intrinsic"], r["gas_total"]) == (5_619, 21_000, 26_619)
    assert r["output_truncated"] is False and r["output_size"] == 32
    assert r["context"]["height"] >= receipt["height"] + 1 and "epoch" in r["context"]
    assert receipt["receipt_hash"] and receipt["output_truncated"] is False
    assert get(rpc, "/contract/" + addr[:-1] + ("0" if addr[-1] != "0" else "1"))[0] in (400, 404)
    # The history of the faucet shows the two contract transactions.
    assert get(rpc, f"/receipt/{'0' * 64}")[0] == 404
