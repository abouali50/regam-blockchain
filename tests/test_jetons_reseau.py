"""Native tokens on a real local network: the command line, the RPC and the history.
Author: Aziz Mernissi"""
import json
import os
import re

from regam import KeyPair
from regam.crypto import format_address

from test_cli import free_base_port, get, procs, regam, start_node, wait_for  # noqa: F401


def test_creer_et_envoyer_un_jeton_en_ligne_de_commande(tmp_path, procs):
    net = str(tmp_path / "net")
    base = free_base_port(10)
    regam("init", "--dir", net, "--base-port", str(base), "--block-time-ms", "300")
    for i in range(1, 5):
        start_node(procs, os.path.join(net, f"node{i}"))
    rpc = base + 1
    url = f"http://127.0.0.1:{rpc}"
    wait_for(lambda: json.loads(get(rpc, "/status")[2])["height"] >= 2, timeout=60)
    faucet = os.path.join(net, "faucet.json")
    burned = int(json.loads(get(rpc, "/status")[2])["burned"])

    out = regam("token-create", "--rpc", url, "--key", faucet, "--symbol", "test",
                "--name", "Jeton de test", "--supply", "1 000 000", "--decimals", "2").stdout
    assert "1 000 000 TEST" in out and "100 REGAM" in out
    tid = re.search(r"identifiant du jeton : ([0-9a-f]{64})", out).group(1)
    wait_for(lambda: get(rpc, f"/token/{tid}")[0] == 200, timeout=60)
    info = json.loads(get(rpc, f"/token/{tid}")[2])
    assert (info["symbol"], info["name"], info["decimals"], info["supply"]) == \
        ("TEST", "Jeton de test", 2, "100000000")
    assert int(json.loads(get(rpc, "/status")[2])["burned"]) - burned >= 100 * 10 ** 8

    friend = format_address(KeyPair.generate().address)
    out = regam("token-send", "--rpc", url, "--key", faucet, "--token", tid, "--to", friend,
                "--amount", "250,5").stdout
    assert "250,5 TEST" in out
    wait_for(lambda: json.loads(get(rpc, f"/token/{tid}/{friend}")[2])["balance"] == "25050",
             timeout=60)
    assert "250,5 TEST" in regam("token", "--rpc", url, "--token", tid, "--address", friend).stdout
    assert "1 000 000 TEST" in regam("token", "--rpc", url, "--token", tid).stdout

    # the history of the friend names the token, on another node as well
    wait_for(lambda: json.loads(get(base + 3, f"/token/{tid}/{friend}")[2])["balance"] == "25050",
             timeout=30)
    hist = json.loads(get(rpc, f"/history/{friend}")[2])["txs"]
    assert hist and hist[0]["kind"] == 6 and hist[0]["token"] == tid
    assert get(rpc, "/token/" + "00" * 32)[0] == 404 and get(rpc, "/token/xyz")[0] == 404
    assert info["open"] is False and "fermée (quantité fixe)" in out_show(regam, url, tid)

    # a closed token cannot be issued; destroying what one holds lowers the supply
    refused = regam("token-mint", "--rpc", url, "--key", faucet, "--token", tid, "--amount", "1",
                    check=False)
    assert refused.returncode != 0 and "émission de ce jeton est fermée" in refused.stdout + refused.stderr
    out = regam("token-burn", "--rpc", url, "--key", faucet, "--token", tid, "--amount", "999 749,5").stdout
    assert "détruit : 999 749,5 TEST" in out
    wait_for(lambda: json.loads(get(rpc, f"/token/{tid}")[2])["supply"] == "25050", timeout=60)


def out_show(regam_cmd, url, tid):
    return regam_cmd("token", "--rpc", url, "--token", tid).stdout


def test_emettre_puis_fermer_un_jeton_ouvert_en_ligne_de_commande(tmp_path, procs):
    net = str(tmp_path / "net")
    base = free_base_port(10)
    regam("init", "--dir", net, "--base-port", str(base), "--block-time-ms", "300")
    for i in range(1, 5):
        start_node(procs, os.path.join(net, f"node{i}"))
    rpc = base + 1
    url = f"http://127.0.0.1:{rpc}"
    wait_for(lambda: json.loads(get(rpc, "/status")[2])["height"] >= 2, timeout=60)
    faucet = os.path.join(net, "faucet.json")

    out = regam("token-create", "--rpc", url, "--key", faucet, "--symbol", "OUV",
                "--name", "Jeton ouvert", "--supply", "1000", "--decimals", "0", "--open").stdout
    assert "émission : ouverte" in out
    tid = re.search(r"identifiant du jeton : ([0-9a-f]{64})", out).group(1)
    wait_for(lambda: get(rpc, f"/token/{tid}")[0] == 200, timeout=60)
    assert json.loads(get(rpc, f"/token/{tid}")[2])["open"] is True

    friend = format_address(KeyPair.generate().address)
    out = regam("token-mint", "--rpc", url, "--key", faucet, "--token", tid, "--to", friend,
                "--amount", "500").stdout
    assert "émis : 500 OUV" in out and friend in out
    wait_for(lambda: json.loads(get(rpc, f"/token/{tid}")[2])["supply"] == "1500", timeout=60)
    assert json.loads(get(rpc, f"/token/{tid}/{friend}")[2])["balance"] == "500"
    hist = json.loads(get(rpc, f"/history/{friend}")[2])["txs"]
    assert hist and hist[0]["kind"] == 7 and hist[0]["token"] == tid

    out = regam("token-close", "--rpc", url, "--key", faucet, "--token", tid).stdout
    assert "fermée" in out and "définitif" in out
    wait_for(lambda: json.loads(get(rpc, f"/token/{tid}")[2])["open"] is False, timeout=60)
    refused = regam("token-mint", "--rpc", url, "--key", faucet, "--token", tid, "--amount", "1",
                    check=False)
    assert refused.returncode != 0 and "émission de ce jeton est fermée" in refused.stdout + refused.stderr
    assert json.loads(get(rpc, f"/token/{tid}")[2])["supply"] == "1500"
