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

from regam.config import UNIT

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def regam(*args, check=True):
    out = subprocess.run([sys.executable, "-m", "regam", *args], cwd=ROOT, capture_output=True,
                         text=True, timeout=60)
    if check:
        assert out.returncode == 0, out.stdout + out.stderr
    return out


def free_base_port(count):
    for _ in range(50):
        # below the range the system uses for outgoing connections (32768 and up)
        base = random.randrange(20000, 30000, 2)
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
    # fast blocks and short epochs for the test; the money rules are the real ones
    out = regam("init", "--dir", net, "--host", "127.0.0.1", "--listen", "0.0.0.0",
                "--base-port", str(base), "--public-status",
                "--block-time-ms", "200", "--epoch-blocks", "40", "--puzzle-bits", "2").stdout
    assert "600 000 000" in out and "fonds/equipe.json" in out
    cfg1 = json.load(open(os.path.join(net, "node1", "config.json")))
    cfg2 = json.load(open(os.path.join(net, "node2", "config.json")))
    assert cfg1["rpc_host"] == "0.0.0.0" and cfg1["rpc_allow_tx"] is False
    assert cfg2["rpc_host"] == "127.0.0.1" and cfg2["rpc_allow_tx"] is True
    assert cfg1["listen_host"] == "0.0.0.0" and "@127.0.0.1:" in cfg1["peers"][0]
    assert regam("init", "--dir", net, check=False).returncode != 0     # never overwrites

    # the genesis follows the white paper: 400 million allocated, 600 million left to mine
    genesis = json.load(open(os.path.join(net, "genesis.json")))
    allocated = sum(int(a["amount"]) for a in genesis["allocations"]) \
        + sum(int(v["deposit"]) for v in genesis["validators"])
    assert allocated == 400_000_000 * 10 ** 9 and genesis["params"]["mining_reserve"] == 600_000_000 * 10 ** 9
    vested = sorted(int(a["amount"]) // 10 ** 15 for a in genesis["allocations"] if "vesting" in a)
    assert vested == [100, 150]                                # team and ecosystem funds, in millions
    for name in ("faucet.json", "fonds/ecosysteme.json", "fonds/equipe.json", "fonds/reserve.json"):
        assert oct(os.stat(os.path.join(net, name)).st_mode & 0o777) == "0o600"

    for i in range(1, 5):
        start_node(procs, os.path.join(net, f"node{i}"))
    status_port, tx_port = base + 1, base + 3
    rpc = f"http://127.0.0.1:{tx_port}"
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
    # the invitation can also be left with the nodes: another server then needs the address only
    assert get(status_port, "/invite")[0] == 404
    saved = regam("invite", "--dir", net, "--host", "127.0.0.1", "--save").stdout
    assert f"join-server.sh http://127.0.0.1:{status_port}\n" in saved and token not in saved
    code, _, body = get(status_port, "/invite")
    assert code == 200 and json.loads(body)["invitation"] == token
    home = str(tmp_path / "observer")
    regam("join", "--home", home, "--token", token, "--p2p-port", str(base + 8),
          "--rpc-port", str(base + 9))
    assert json.load(open(os.path.join(home, "genesis.json"))) == genesis
    assert not os.path.exists(os.path.join(home, "key.json"))            # observer: no validator key
    assert regam("join", "--home", home, "--token", token, check=False).returncode != 0
    assert regam("join", "--home", str(tmp_path / "x"), "--token", token[:-9] + "AAAAAAAAA",
                 check=False).returncode != 0
    start_node(procs, home)
    observer_rpc = f"http://127.0.0.1:{base + 9}"
    wait_for(lambda: (lambda st: st["peers"] == 4 and st["height"] >= 3 and not st["is_validator"])(
        json.loads(get(base + 9, "/status")[2])))

    # a transfer sent through a validator's API shows up on the observer
    faucet = os.path.join(net, "faucet.json")
    miner_key = str(tmp_path / "mineur.json")
    made = regam("keygen", "--out", miner_key).stdout
    dest = made.split()[2]
    assert oct(os.stat(miner_key).st_mode & 0o777) == "0o600"
    assert regam("keygen", "--out", miner_key, check=False).returncode != 0   # never overwrites a key
    sent = regam("send", "--rpc", rpc, "--key", faucet, "--to", dest, "--amount", "2 000,5")
    assert "envoyé : 2 000,5 REGAM" in sent.stdout
    for bad in ("0", "-3", "abc", "0.0000000001"):
        refused = regam("send", "--rpc", rpc, "--key", faucet, "--to", dest, "--amount", bad,
                        check=False)
        assert refused.returncode != 0 and "montant" in refused.stderr
    wrong = dest[:-1] + ("0" if dest[-1] != "0" else "1")      # one character mistyped
    typo = regam("send", "--rpc", rpc, "--key", faucet, "--to", wrong, "--amount", "1",
                 check=False)
    assert typo.returncode != 0 and "adresse" in typo.stderr
    wait_for(lambda: json.loads(get(base + 9, f"/account/{dest}")[2])["balance"] == "2000500000000")
    lines = regam("balance", dest, "--rpc", observer_rpc).stdout.splitlines()
    assert lines[0].startswith("Solde") and lines[0].endswith(": 2 000,5 REGAM")
    assert lines[1].startswith("Dépôt") and lines[1].endswith(": 0 REGAM")
    assert lines[-1].startswith("Transactions envoyées") and lines[-1].endswith(": 0")
    # the read-only node refuses the CLI's transaction with a clear message
    refused = regam("send", "--rpc", f"http://127.0.0.1:{status_port}", "--key", faucet,
                    "--to", dest, "--amount", "1", check=False)
    assert refused.returncode != 0 and "lecture seule" in refused.stderr

    # light mining from the command line: deposit, then one ticket per epoch
    early = regam("mine", "--rpc", rpc, "--key", miner_key, check=False)
    assert early.returncode != 0 and "dépôt minimum" in early.stderr
    assert "dépôt envoyé : 1 000 REGAM" in regam("stake", "--rpc", rpc, "--key", miner_key,
                                               "--amount", "1000").stdout
    wait_for(lambda: json.loads(get(tx_port, f"/account/{dest}")[2])["deposit"] == str(1000 * 10 ** 9))

    def account():
        return json.loads(get(tx_port, f"/account/{dest}")[2])

    def mined():
        # A ticket is only good for its epoch: start again if the epoch ends before it is in.
        if account()["has_ticket"]:
            return True
        out = regam("mine", "--rpc", rpc, "--key", miner_key, check=False)
        assert "ticket envoyé" in out.stdout or "ticket" in out.stderr or "époque" in out.stderr, \
            out.stdout + out.stderr
        time.sleep(0.6)
        return account()["has_ticket"]

    wait_for(mined, timeout=60)
    again = regam("mine", "--rpc", rpc, "--key", miner_key, check=False)
    if account()["has_ticket"]:                               # unless the epoch just ended
        assert again.returncode != 0 and "déjà son ticket" in again.stderr
    shown = regam("balance", dest, "--rpc", rpc).stdout
    assert "Ticket de l'époque    : " in shown and "Voix au comité        : 0" in shown
    # at the end of the epoch the light miner receives its share of the pool
    liquid = 1000.5 * 10 ** 9
    wait_for(lambda: int(json.loads(get(base + 9, f"/account/{dest}")[2])["balance"]) > liquid,
             timeout=60)
    status = regam("status", "--rpc", observer_rpc).stdout.splitlines()
    assert re.match(r"hauteur \d+  validateurs 4  pairs 4  mempool \d+$", status[0])
    assert re.match(r"époque \d+ \(bloc \d+/40\)  tickets \d+  pool des mineurs .* REGAM$", status[1])
    assert status[2].startswith("en circulation 400 00") and "minés" in status[2]
    assert status[3].startswith("récompense 9,512937595 REGAM par bloc  frais 0,0001 REGAM")
    # the validators kept their seats: they mine too, as candidates
    committee = json.loads(get(tx_port, "/status")[2])
    assert committee["validators"] == 4 and committee["votes"] == 40   # one per 1 000 locked
    withdrawn = regam("unstake", "--rpc", rpc, "--key", miner_key, "--amount", "1000").stdout
    assert "retrait demandé : 1 000 REGAM" in withdrawn
    wait_for(lambda: "En cours de retrait   : 1 000 REGAM" in
             regam("balance", dest, "--rpc", observer_rpc).stdout)
    for p in procs:
        assert p.poll() is None, p.stderr.read().decode()


def test_validators_split_between_two_servers(tmp_path, procs):
    first, second = str(tmp_path / "first"), str(tmp_path / "second")
    base = free_base_port(8)
    code = regam("code").stdout.strip()
    assert re.fullmatch(r"[A-HJKMNP-Z2-9]{4}(-[A-HJKMNP-Z2-9]{4}){3}", code)
    assert regam("code").stdout.strip() != code

    def init(directory, *more, check=True):
        return regam("init", "--dir", directory, "--host", "127.0.0.1", "--listen", "0.0.0.0",
                     "--base-port", str(base), "--public-status", "--block-time-ms", "200",
                     "--epoch-blocks", "40", "--puzzle-bits", "2", *more, check=check)

    # a code too short, or with characters that are easy to misread, creates nothing
    for bad in ("ABCD-EFGH", "ABCD-EFGH-JKMN-PQR0", ""):
        refused = init(first, "--remote", "2", "--code", bad, check=False)
        assert refused.returncode != 0 and "code refusé" in refused.stderr
    assert init(first, "--remote", "4", "--code", code, check=False).returncode != 0
    assert not os.path.exists(first)
    out = init(first, "--remote", "2", "--code", code).stdout
    assert "node1 … node2" in out and "second serveur" in out

    # the first server holds two validators out of four, and none of the keys of the others
    assert sorted(n for n in os.listdir(first) if n.startswith("node")) == ["node1", "node2"]
    genesis = json.load(open(os.path.join(first, "genesis.json")))
    assert len(genesis["validators"]) == 4
    cfg1 = json.load(open(os.path.join(first, "node1", "config.json")))
    assert len(cfg1["peers"]) == 1 and cfg1["peers"][0].endswith(f"@127.0.0.1:{base + 2}")
    start_node(procs, os.path.join(first, "node1"))
    start_node(procs, os.path.join(first, "node2"))
    status_port = base + 1
    wait_for(lambda: json.loads(get(status_port, "/status")[2])["peers"] == 1)
    regam("invite", "--dir", first, "--host", "127.0.0.1", "--save")
    token = json.loads(get(status_port, "/invite")[2])["invitation"]

    # the second server needs the invitation and the code, nothing else
    for wrong in (regam("code").stdout.strip(), "abc"):
        refused = regam("adopt", "--dir", second, "--token", token, "--code", wrong,
                        "--base-port", str(base), check=False)
        assert refused.returncode != 0 and "code refusé" in refused.stderr
    assert not os.path.exists(second)
    mistaken = regam("adopt", "--dir", first, "--token", token, "--code", code,
                     "--base-port", str(base), check=False)       # pasted on the wrong server
    assert mistaken.returncode != 0 and "second serveur" in mistaken.stderr
    assert sorted(n for n in os.listdir(first) if n.startswith("node")) == ["node1", "node2"]
    spaced = code.lower().replace("-", " ")                       # typed loosely: the same code
    out = regam("adopt", "--dir", second, "--token", token, "--code", spaced,
                "--base-port", str(base)).stdout
    assert "Validateurs 3 et 4 créés" in out
    assert json.load(open(os.path.join(second, "genesis.json"))) == genesis
    wanted = [v["pubkey"] for v in genesis["validators"]]
    for i in (3, 4):
        home = os.path.join(second, f"node{i}")
        key = json.load(open(os.path.join(home, "key.json")))
        assert key["public_key"] == wanted[i - 1]
        assert oct(os.stat(os.path.join(home, "key.json")).st_mode & 0o777) == "0o600"
        cfg = json.load(open(os.path.join(home, "config.json")))
        assert cfg["listen_host"] == "127.0.0.1" and cfg["rpc_host"] == "127.0.0.1"
        assert cfg["p2p_port"] == base + 2 * (i - 1) and len(cfg["peers"]) == 3
    again = regam("adopt", "--dir", second, "--token", token, "--code", code,
                  "--base-port", str(base)).stdout
    assert "déjà en place" in again

    # two validators hold half of the votes: no block until the second server runs its own
    time.sleep(2)
    status = json.loads(get(status_port, "/status")[2])
    assert status["height"] == 0 and status["validators"] == 4 and status["votes"] == 40
    start_node(procs, os.path.join(second, "node3"))
    start_node(procs, os.path.join(second, "node4"))
    wait_for(lambda: json.loads(get(status_port, "/status")[2])["height"] >= 4, timeout=60)
    wait_for(lambda: json.loads(get(base + 7, "/status")[2])["height"] >= 4)
    there = json.loads(get(base + 7, "/status")[2])
    assert there["is_validator"] and there["peers"] == 3
    assert there["genesis_hash"] == json.loads(get(status_port, "/status")[2])["genesis_hash"]
    block = json.loads(get(status_port, "/block/2")[2])
    assert len(block["signers"]) >= 3

    # a network created again gives other keys, even with the same code
    other = str(tmp_path / "other")
    base2 = free_base_port(8)
    regam("init", "--dir", other, "--base-port", str(base2), "--remote", "2", "--code", code)
    assert json.load(open(os.path.join(other, "genesis.json")))["validators"][2]["pubkey"] \
        != wanted[2]


def test_genesis_ceremony_keys_created_on_each_server(tmp_path, procs):
    """Version 0.9: each validator makes its own key; only signed public candidatures
    travel; the genesis is built from them and each server starts with its own key."""
    base = free_base_port(10)
    homes, lines = [], []
    for i in range(4):
        home = str(tmp_path / f"serveur{i + 1}")
        out = regam("candidate", "--home", home, "--host", "127.0.0.1", "--name", f"srv-{i + 1}",
                    "--p2p-port", str(base + 2 * i), "--rpc-port", str(base + 2 * i + 1)).stdout
        lines.append(out.strip().splitlines()[-1])
        homes.append(home)
        with open(os.path.join(home, "key.json")) as f:
            private = json.load(f)["private_key"]
        assert private not in lines[-1]                       # nothing secret in a candidature
    # running it again prints the same candidature and keeps the key
    assert regam("candidate", "--home", homes[0]).stdout.strip().splitlines()[-1] == lines[0]

    cands = tmp_path / "candidatures.txt"
    # a candidature whose address was changed after signing is refused
    import base64
    raw = json.loads(base64.urlsafe_b64decode(lines[0].split(":", 1)[1]))
    raw["addr"] = "127.0.0.1:1"
    forged = "regam-candidat:" + base64.urlsafe_b64encode(json.dumps(raw).encode()).decode()
    cands.write_text("\n".join([forged] + lines[1:]) + "\n")
    out = regam("init", "--dir", str(tmp_path / "net0"), "--candidatures", str(cands), check=False)
    assert out.returncode != 0 and "signature invalide" in out.stderr

    cands.write_text("# serveurs du réseau\n" + "\n".join(lines) + "\n")
    out = regam("init", "--dir", str(tmp_path / "net"), "--candidatures", str(cands),
                "--block-time-ms", "300", "--epoch-blocks", "40", "--puzzle-bits", "2").stdout
    assert "4 validateurs" in out and "srv-3" in out
    assert not any(n.startswith("node") for n in os.listdir(tmp_path / "net"))   # no keys made here
    token = (tmp_path / "net" / "invitation.txt").read_text().strip()

    # a server whose key is not in the genesis is refused
    stranger = str(tmp_path / "intrus")
    regam("candidate", "--home", stranger, "--host", "127.0.0.1", "--p2p-port", "1")
    out = regam("join", "--home", stranger, "--token", token, check=False)
    assert out.returncode != 0 and "pas dans cette genèse" in out.stderr

    for home in homes:
        assert "Validateur prêt" in regam("join", "--home", home, "--token", token).stdout
        start_node(procs, home)
    status = lambda: json.loads(get(base + 1, "/status")[2])
    wait_for(lambda: status()["height"] >= 5 and status()["peers"] == 3, timeout=60)
    st = status()
    assert st["is_validator"] and st["validators"] == 4
    peers = json.loads(get(base + 1, "/peers")[2])
    assert peers["public_address"] == f"127.0.0.1:{base}" and len(peers["connected"]) == 3

    # A fifth server enters the running network later: deposit, then its own ticket.
    late = str(tmp_path / "serveur5")
    out = regam("candidate", "--home", late, "--host", "127.0.0.1", "--name", "srv-5",
                "--p2p-port", str(base + 8), "--rpc-port", str(base + 9)).stdout
    address = re.search(r"adresse du validateur : (\S+)", out).group(1)
    out = regam("join", "--home", late, "--token", token, "--late").stdout
    assert "Nouveau validateur prêt" in out and address in out
    start_node(procs, late)
    rpc1 = f"http://127.0.0.1:{base + 1}"
    regam("send", "--rpc", rpc1, "--key", str(tmp_path / "net" / "faucet.json"),
          "--to", address, "--amount", "2001")
    balance = lambda: json.loads(get(base + 9, f"/account/{address}")[2])
    wait_for(lambda: int(balance()["balance"]) >= 2000 * UNIT, timeout=60)
    regam("stake", "--rpc", f"http://127.0.0.1:{base + 9}", "--key",
          os.path.join(late, "key.json"), "--amount", "2000")
    members = lambda: [v["address"] for v in
                       json.loads(get(base + 1, "/validators")[2])["validators"]]
    wait_for(lambda: address in members(), timeout=120)
    assert len(members()) == 5
    wait_for(lambda: json.loads(get(base + 9, "/status")[2])["is_validator"], timeout=30)
