"""The command line as an operator uses it: real processes, real sockets."""
import json
import os
import random
import re
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def regam(*args, check=True):
    out = subprocess.run([sys.executable, "-m", "regam", *args], cwd=ROOT, capture_output=True,
                         text=True, timeout=60)
    if check:
        assert out.returncode == 0, out.stdout + out.stderr
    return out


def free_base_port(count):
    for _ in range(50):
        base = random.randrange(30000, 55000, 2)
        try:
            for port in range(base, base + count):
                with socket.socket() as s:
                    s.bind(("127.0.0.1", port))
            return base
        except OSError:
            continue
    raise RuntimeError("no free port range")


def get(port, path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data)
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, resp.headers.get("Content-Type", ""), resp.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.headers.get("Content-Type", ""), e.read().decode()


def wait_for(cond, timeout=30.0):
    end = time.time() + timeout
    while time.time() < end:
        try:
            if cond():
                return
        except (OSError, ValueError, KeyError):
            pass
        time.sleep(0.2)
    raise AssertionError("timed out")


@pytest.fixture
def procs():
    running = []
    yield running
    for p in running:
        p.send_signal(signal.SIGTERM)
    for p in running:
        try:
            p.wait(timeout=10)
        except subprocess.TimeoutExpired:
            p.kill()


def start_node(procs, home):
    p = subprocess.Popen([sys.executable, "-m", "regam", "node", "--home", home], cwd=ROOT,
                         stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    procs.append(p)
    return p


def test_server_network_public_page_invite_and_join(tmp_path, procs):
    net = str(tmp_path / "net")
    base = free_base_port(12)
    regam("init", "--dir", net, "--host", "127.0.0.1", "--listen", "0.0.0.0",
          "--base-port", str(base), "--public-status")
    cfg1 = json.load(open(os.path.join(net, "node1", "config.json")))
    cfg2 = json.load(open(os.path.join(net, "node2", "config.json")))
    assert cfg1["rpc_host"] == "0.0.0.0" and cfg1["rpc_allow_tx"] is False
    assert cfg2["rpc_host"] == "127.0.0.1" and cfg2["rpc_allow_tx"] is True
    assert cfg1["listen_host"] == "0.0.0.0" and "@127.0.0.1:" in cfg1["peers"][0]
    assert regam("init", "--dir", net, check=False).returncode != 0     # never overwrites

    for i in range(1, 5):
        start_node(procs, os.path.join(net, f"node{i}"))
    status_port, tx_port = base + 1, base + 3
    wait_for(lambda: json.loads(get(tx_port, "/status")[2])["height"] >= 2)

    # public node: page and read API, but no transaction submission
    code, ctype, page = get(status_port, "/")
    assert code == 200 and ctype.startswith("text/html") and "REGAM Blockchain" in page
    assert get(status_port, "/status")[0] == 200
    code, _, body = get(status_port, "/tx", {"tx": "00"})
    assert code == 403 and "read-only" in body

    # a second machine joins from the invitation and follows the chain
    out = regam("invite", "--dir", net, "--host", "127.0.0.1").stdout
    token = re.search(r"--token (\S+)", out).group(1)
    assert f"join-server.sh {token}" in out
    auto = regam("invite", "--dir", net, check=False)     # without --host: detected, or a clear error
    assert "join-server.sh" in auto.stdout if auto.returncode == 0 else "--host" in auto.stderr
    home = str(tmp_path / "observer")
    regam("join", "--home", home, "--token", token, "--p2p-port", str(base + 8),
          "--rpc-port", str(base + 9))
    assert json.load(open(os.path.join(home, "genesis.json"))) == \
        json.load(open(os.path.join(net, "genesis.json")))
    assert not os.path.exists(os.path.join(home, "key.json"))            # observer: no validator key
    assert regam("join", "--home", home, "--token", token, check=False).returncode != 0
    assert regam("join", "--home", str(tmp_path / "x"), "--token", token[:-9] + "AAAAAAAAA",
                 check=False).returncode != 0
    start_node(procs, home)
    wait_for(lambda: (lambda st: st["peers"] == 4 and st["height"] >= 3 and not st["is_validator"])(
        json.loads(get(base + 9, "/status")[2])))

    # a transfer sent through a validator's API shows up on the observer
    dest = regam("keygen").stdout.split()[2]
    env_rpc = f"http://127.0.0.1:{tx_port}"
    sent = regam("send", "--rpc", env_rpc, "--key", os.path.join(net, "faucet.json"),
                 "--to", dest, "--amount", "12,5")
    assert "envoyé : 12,5 RGC" in sent.stdout
    for bad in ("0", "-3", "abc", "0.000000001"):
        refused = regam("send", "--rpc", env_rpc, "--key", os.path.join(net, "faucet.json"),
                        "--to", dest, "--amount", bad, check=False)
        assert refused.returncode != 0 and "montant" in refused.stderr
    wait_for(lambda: json.loads(get(base + 9, f"/account/{dest}")[2])["balance"] == "1250000000")
    shown = regam("balance", dest, "--rpc", f"http://127.0.0.1:{base + 9}").stdout
    lines = shown.splitlines()
    assert lines[0].startswith("Solde") and lines[0].endswith(": 12,5 RGC")
    assert lines[1].startswith("Mise en jeu") and lines[1].endswith(": 0 RGC")
    assert lines[-1].startswith("Transactions envoyées") and lines[-1].endswith(": 0")
    # the read-only node refuses the CLI's transaction with a clear message
    refused = regam("send", "--rpc", f"http://127.0.0.1:{status_port}",
                    "--key", os.path.join(net, "faucet.json"), "--to", dest, "--amount", "1",
                    check=False)
    assert refused.returncode != 0 and "read-only" in refused.stderr
    for p in procs:
        assert p.poll() is None, p.stderr.read().decode()
