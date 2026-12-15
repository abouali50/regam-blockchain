"""Public gateway and the light miner for everyone (regam mineur).
Author: Aziz Mernissi."""
import json
import os
import re
import urllib.request

from regam.crypto import format_address
from regam.transaction import transfer
from regam.__main__ import _load_key

from test_cli import free_base_port, get, procs, regam, start_node, wait_for  # noqa: F401


def post_raw(port, path, body, headers=None):
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=body,
                                 headers=headers or {}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, dict(resp.headers), resp.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read().decode()


def test_public_gateway_and_miner_for_everyone(tmp_path, procs):
    net = str(tmp_path / "net")
    base = free_base_port(10)
    regam("init", "--dir", net, "--base-port", str(base), "--block-time-ms", "200",
          "--epoch-blocks", "40", "--puzzle-bits", "2")
    for i in range(1, 5):
        start_node(procs, os.path.join(net, f"node{i}"))
    status = lambda port: json.loads(get(port, "/status")[2])
    wait_for(lambda: status(base + 1)["height"] >= 3, timeout=60)

    # the gateway: an observer without key, next to node 1, open to transactions
    gw = str(tmp_path / "public")
    out = regam("passerelle", "--from", os.path.join(net, "node1"), "--home", gw,
                "--p2p-port", str(base + 8), "--rpc-port", str(base + 9)).stdout
    assert "Passerelle publique créée" in out
    cfg = json.load(open(os.path.join(gw, "config.json")))
    assert cfg["public_gateway"] and not os.path.exists(os.path.join(gw, "key.json"))
    start_node(procs, gw)
    rpc = base + 9
    wait_for(lambda: status(rpc)["height"] >= status(base + 1)["height"] - 2, timeout=60)
    assert not status(rpc)["is_validator"]

    # a browser wallet may call it from another site
    code, headers, _ = post_raw(rpc, "/tx", b"", {"Origin": "https://wallet.example"})
    assert headers.get("Access-Control-Allow-Origin") == "*"
    req = urllib.request.Request(f"http://127.0.0.1:{rpc}/status", method="OPTIONS")
    with urllib.request.urlopen(req, timeout=5) as resp:
        assert resp.status == 200 and "POST" in resp.headers["Access-Control-Allow-Methods"]

    # the miner for everyone: creates its key, waits for coins, locks the deposit, mines
    key = str(tmp_path / "home" / ".regam" / "mineur.json")
    gw_url = f"http://127.0.0.1:{rpc}"
    out = regam("mineur", "--rpc", gw_url, "--key", key, "--une-fois", check=False)
    assert out.returncode != 0 and "Nouvelle clé de mineur créée" in out.stdout
    assert "il faut 1 000 RGC en dépôt" in out.stdout
    assert oct(os.stat(key).st_mode & 0o777) == "0o600"
    address = re.search(r"Adresse du mineur : (\S+)", out.stdout).group(1)
    assert address == format_address(_load_key(key).address)

    regam("send", "--rpc", gw_url, "--key", os.path.join(net, "faucet.json"),
          "--to", address, "--amount", "1001")
    wait_for(lambda: int(json.loads(get(rpc, f"/account/{address}")[2])["balance"]) > 0,
             timeout=60)
    out = regam("mineur", "--rpc", gw_url, "--key", key, "--depot-auto", "--une-fois").stdout
    assert "dépôt de 1 000 RGC envoyé" in out and "ticket envoyé" in out
    acc = lambda: json.loads(get(rpc, f"/account/{address}")[2])
    wait_for(lambda: acc()["has_ticket"] and int(acc()["deposit"]) == 1000 * 10**9, timeout=60)
    hist = json.loads(get(rpc, f"/history/{address}")[2])["txs"]
    assert [t["kind"] for t in hist] == [4, 2, 1]          # ticket, deposit, coins received
    assert not hist[2]["outgoing"] and hist[1]["outgoing"]
    # a second run in the same epoch sends nothing twice
    out = regam("mineur", "--rpc", gw_url, "--key", key, "--une-fois").stdout
    assert "déjà son ticket" in out

    # forged signatures: refused, then the client is banned
    kp = _load_key(os.path.join(net, "faucet.json"))
    info = json.loads(get(rpc, f"/mining/{format_address(kp.address)}")[2])
    tx = transfer(kp, kp.address, 1, info["pending_nonce"], int(info["fee"]), info["chain_id"])
    raw = bytearray(tx.encode())
    raw[-5] ^= 1                              # breaks the signature
    body = json.dumps({"tx": raw.hex()}).encode()
    # as Caddy forwards it: the client is the address it saw
    via = {"X-Forwarded-For": "185.10.20.7"}
    answers = [post_raw(rpc, "/tx", body, via) for _ in range(4)]
    assert answers[0][0] == 400 and "signature" in answers[0][2]
    assert answers[3][0] == 429               # banned after three forged signatures
    assert get(rpc, "/status")[0] == 200      # other clients are still served


def test_the_miner_tries_itself_without_a_network(capsys, monkeypatch):
    """`regam mineur --essai`, and the built files with REGAM_MINEUR_ESSAI=1: a ticket of
    each form at the size of the mainnet, given to the rules of a node. It says so, and it
    says it failed when a ticket is refused."""
    import pytest

    import regam.__main__ as cli
    from regam import polw

    cli.essai_mineur()
    out = capsys.readouterr().out
    assert out.count("accepté") == 3 and "version 1 (scrypt)" in out and "époque suivante" in out
    assert out.rstrip().endswith("ESSAI RÉUSSI : ce mineur sait faire les deux formes de ticket")

    # a miner whose second-form proof is wrong must not say it works
    good = polw.make_proof

    def spoiled(params, version, *rest, **more):
        proof = good(params, version, *rest, **more)
        return proof if version < 2 else proof[:8] + bytes(len(proof) - 8)
    monkeypatch.setattr(polw, "make_proof", spoiled)
    with pytest.raises(SystemExit, match="ESSAI ÉCHOUÉ"):
        cli.essai_mineur()
    assert "ESSAI RÉUSSI" not in capsys.readouterr().out
