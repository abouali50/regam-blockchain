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
    assert "1 000 000 TEST" in out and "frais de création : 0,1 REGAM" in out
    tid = re.search(r"identifiant du jeton : ([0-9a-f]{64})", out).group(1)
    wait_for(lambda: get(rpc, f"/token/{tid}")[0] == 200, timeout=60)
    info = json.loads(get(rpc, f"/token/{tid}")[2])
    assert (info["symbol"], info["name"], info["decimals"], info["supply"]) == \
        ("TEST", "Jeton de test", 2, "100000000")
    assert int(json.loads(get(rpc, "/status")[2])["burned"]) - burned >= 10 ** 8          # 0.1 REGAM, the creation fee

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

    # what each address holds, as a wallet asks for it
    me = json.load(open(faucet))["address"]
    mine = json.loads(get(rpc, f"/assets/{me}")[2])
    assert [(t["id"], t["symbol"], t["decimals"], t["open"]) for t in mine["tokens"]] == [(tid, "TEST", 2, False)]
    assert mine["pieces"] == [] and mine["more"] is False
    theirs = json.loads(get(rpc, f"/assets/{friend}")[2])
    assert [(t["id"], t["balance"]) for t in theirs["tokens"]] == [(tid, "25050")]
    assert json.loads(get(rpc, f"/assets/{format_address(KeyPair.generate().address)}")[2])["tokens"] == []
    assert json.loads(get(rpc, "/status")[2])["tokens"] is True

    # a closed token cannot be issued; destroying what one holds lowers the supply
    refused = regam("token-mint", "--rpc", url, "--key", faucet, "--token", tid, "--amount", "1",
                    check=False)
    assert refused.returncode != 0 and "émission de ce jeton est fermée" in refused.stdout + refused.stderr
    out = regam("token-burn", "--rpc", url, "--key", faucet, "--token", tid, "--amount", "999 749,5").stdout
    assert "détruit : 999 749,5 TEST" in out
    wait_for(lambda: json.loads(get(rpc, f"/token/{tid}")[2])["supply"] == "25050", timeout=60)
    # everything destroyed: the token leaves the list of its former holder
    wait_for(lambda: json.loads(get(rpc, f"/assets/{me}")[2])["tokens"] == [], timeout=60)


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


def test_une_collection_et_ses_pieces_en_ligne_de_commande(tmp_path, procs):
    net = str(tmp_path / "net")
    base = free_base_port(10)
    regam("init", "--dir", net, "--base-port", str(base), "--block-time-ms", "300")
    for i in range(1, 5):
        start_node(procs, os.path.join(net, f"node{i}"))
    rpc = base + 1
    url = f"http://127.0.0.1:{rpc}"
    wait_for(lambda: json.loads(get(rpc, "/status")[2])["height"] >= 2, timeout=60)
    faucet = os.path.join(net, "faucet.json")
    me = json.load(open(faucet))["address"]

    out = regam("collection-create", "--rpc", url, "--key", faucet, "--symbol", "actes",
                "--name", "Actes de test").stdout
    assert "collection créée : ACTES" in out and "frais de création : 0,1 REGAM" in out
    cid = re.search(r"identifiant de la collection : ([0-9a-f]{64})", out).group(1)
    wait_for(lambda: get(rpc, f"/collection/{cid}")[0] == 200, timeout=60)

    doc = tmp_path / "acte.pdf"
    doc.write_bytes(b"un document de test")
    import hashlib
    mark = hashlib.sha256(b"un document de test").hexdigest()
    out = regam("nft-mint", "--rpc", url, "--key", faucet, "--collection", cid,
                "--label", "Acte n° 1", "--file", str(doc)).stdout
    assert "numéro attendu : n° 1" in out and mark in out
    wait_for(lambda: get(rpc, f"/collection/{cid}/1")[0] == 200, timeout=60)
    piece = json.loads(get(rpc, f"/collection/{cid}/1")[2])
    assert (piece["owner"], piece["label"], piece["digest"], piece["number"]) == (me, "Acte n° 1", mark, 1)
    assert piece["collection"]["pieces"] == 1 and piece["collection"]["open"] is True

    friend = format_address(KeyPair.generate().address)
    out = regam("nft-send", "--rpc", url, "--key", faucet, "--collection", cid, "--number", "1",
                "--to", friend).stdout
    assert "envoyé : ACTES n° 1" in out
    wait_for(lambda: json.loads(get(rpc, f"/collection/{cid}/1")[2])["owner"] == friend, timeout=60)
    shown = regam("collection", "--rpc", url, "--collection", cid, "--number", "1").stdout
    assert friend in shown and "Acte n° 1" in shown and mark in shown
    hist = json.loads(get(rpc, f"/history/{friend}")[2])["txs"]
    assert hist and (hist[0]["kind"], hist[0]["collection"], hist[0]["piece"]) == (12, cid, 1)

    # the list of pieces follows the owner, with what the piece carries
    theirs = json.loads(get(rpc, f"/assets/{friend}")[2])
    assert theirs["pieces"] == [{"collection": cid, "symbol": "ACTES", "name": "Actes de test", "number": 1,
                                 "label": "Acte n° 1", "digest": mark}]
    assert json.loads(get(rpc, f"/assets/{me}")[2])["pieces"] == []
    # two more pieces in a row: each takes its own number in the list of its owner
    for label in ("Acte n° 2", "Acte n° 3"):
        regam("nft-mint", "--rpc", url, "--key", faucet, "--collection", cid, "--label", label)
    wait_for(lambda: len(json.loads(get(rpc, f"/assets/{me}")[2])["pieces"]) == 2, timeout=60)
    assert [(q["number"], q["label"]) for q in json.loads(get(rpc, f"/assets/{me}")[2])["pieces"]] == \
        [(2, "Acte n° 2"), (3, "Acte n° 3")]

    # the piece now belongs to the friend: its former owner can no longer destroy it
    refused = regam("nft-burn", "--rpc", url, "--key", faucet, "--collection", cid, "--number", "1",
                    check=False)
    assert refused.returncode != 0 and "seul le propriétaire" in refused.stdout + refused.stderr

    out = regam("collection-close", "--rpc", url, "--key", faucet, "--collection", cid).stdout
    assert "fermée" in out and "définitif" in out
    wait_for(lambda: json.loads(get(rpc, f"/collection/{cid}")[2])["open"] is False, timeout=60)
    refused = regam("nft-mint", "--rpc", url, "--key", faucet, "--collection", cid, check=False)
    assert refused.returncode != 0 and "collection est fermée" in refused.stdout + refused.stderr
    assert "fermée" in regam("collection", "--rpc", url, "--collection", cid).stdout
    assert get(rpc, f"/collection/{cid}/4")[0] == 404 and get(rpc, "/collection/xyz")[0] == 404
