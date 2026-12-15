"""The script that seats a Rust validator on the RSVM testnet of a server
(deploy/valider-rust-testnet.sh, v1 step 5c, third stage), rehearsed on this machine:
a test network made by `regam init`, its four Python validators started by `regam node`
as on the server, then the script itself. The Rust node gets its deposit from the test
fund, mines its ticket, enters the committee, proposes and votes; the script says so,
refuses a second node on the same key, and gives the deposit back only once the seat is
left. Skipped where cargo is missing. Author: Aziz Mernissi."""
import http.server
import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "deploy", "valider-rust-testnet.sh")
cargo = shutil.which("cargo")


def free_base_port(count=8):
    """A base port with `count` free ports after it."""
    for base in range(38600, 48600, 20):
        try:
            held = []
            for port in range(base, base + count):
                s = socket.socket()
                s.bind(("127.0.0.1", port))
                held.append(s)
        except OSError:
            continue
        finally:
            for s in held:
                s.close()
        return base
    raise AssertionError("aucun port libre")


def said(env, *action, timeout=600):
    done = subprocess.run(["bash", SCRIPT, *action], env=env, capture_output=True, text=True, timeout=timeout)
    return done.returncode, done.stdout + done.stderr


@pytest.mark.skipif(cargo is None, reason="cargo absent")
def test_the_script_seats_a_rust_validator_on_a_test_network(tmp_path):
    data, home, tool = tmp_path / "rsvm", tmp_path / "rsvm-rust", tmp_path / "outil"
    base = free_base_port()
    made = subprocess.run([sys.executable, "-m", "regam", "init", "--dir", str(data), "--validators", "4",
                           "--host", "127.0.0.1", "--listen", "127.0.0.1", "--base-port", str(base),
                           "--block-time-ms", "500", "--epoch-blocks", "40", "--puzzle-bits", "2"],
                          cwd=ROOT, capture_output=True, text=True)
    assert made.returncode == 0, made.stdout + made.stderr
    env = dict(os.environ, RSVM_SANS_ROOT="1", RSVM_DATA=str(data), REGAM_VALIDATEUR_RUST=str(home),
               REGAM_RUST_DIR=str(tool), REGAM_VALIDATEUR_LOG=str(tmp_path / "journal.log"),
               REGAM_CARGO=cargo, REGAM_DUREE="600", REGAM_DEPOT="2000", REGAM_MESURE="1")
    nodes = [subprocess.Popen([sys.executable, "-m", "regam", "node", "--home", str(data / f"node{i}")], cwd=ROOT,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) for i in range(1, 5)]
    try:
        code, out = said(env)
        assert code == 0 and "VALIDATEUR RUST LANCE" in out, out
        # the delays of a Python node started by `regam node` on this network (0.5 s blocks)
        assert "delais 0.5,2,1,1,1" in out and "vote actif à partir du bloc" in out, out
        address = json.loads((home / "key.json").read_text())["address"]
        assert f"adresse : {address}" in out and "depot en place" in out

        # one key, one program at a time: a second launch starts nothing and shows the state
        pid = (home / "pid").read_text()
        code, out = said(env)
        assert "tourne deja" in out and (home / "pid").read_text() == pid, out

        end = time.time() + 180
        while True:                                    # it enters at the start of the next epoch
            code, out = said(env, "etat")
            # (the two APIs are compared on a block that holds still: with blocks this short, not every time)
            if ("VERDICT : le validateur Rust siège, propose et vote, sans double vote" in out
                    and "les mêmes pour le nœud Python et le nœud Rust" in out):
                break
            assert code == 0 and "ÉCHEC" not in out and time.time() < end, out
            time.sleep(3)
        assert "siège au comité : OUI (2 voix)" in out and "5 validateurs" in out, out
        # REGAM_MESURE=1 : the node notes where its votes go, and « etat » gives the summary
        assert f"mesure {home / 'mesure.tsv'}" in (tmp_path / "journal.log").read_text()
        assert f"Ou passent ses votes (deploy/lire-mesure-rust.py, fichier {home / 'mesure.tsv'})" in out, out
        assert "\nmesure : " in out and "quand son engagement part, engagements des autres déjà reçus : " in out, out
        assert "dépôt : 2000 RGC d'essai ; entier" in out and "preuve de double vote contre lui : aucune" in out, out

        # stopped while it sits: the deposit backs its votes and stays; once the seat is left it goes
        code, out = said(env, "arreter")
        assert code == 0 and "noeud Rust arrete" in out and not (home / "pid").exists(), out
        code, out = said(env, "retirer")
        assert code == 0 and "siege encore au comite" in out, out
        end = time.time() + 120
        while "siege encore au comite" in out:
            assert time.time() < end, out
            time.sleep(3)
            code, out = said(env, "retirer")
        assert code == 0 and "depot retire" in out, out
        time.sleep(3)
        code, out = said(env, "etat")
        assert code == 0 and "4 validateurs" in out and "et 2000 en cours de retrait ; entier" in out, out
        assert "VERDICT : le validateur Rust a siégé, proposé et voté, sans double vote" in out, out
        assert (home / "sign_state.json").exists()      # what it signed stays with its key
    finally:
        said(env, "arreter")
        for n in nodes:
            n.terminate()
        for n in nodes:
            n.wait(timeout=20)


@pytest.mark.parametrize("variable, folder, word", [
    ("RSVM_DATA", "/var/lib/regam", "celui du mainnet"),
    ("RSVM_DATA", "/var/lib/regam-validator", "celui du mainnet"),
    ("RSVM_DATA", "/var/lib/regam-public", "celui du mainnet"),
    ("REGAM_VALIDATEUR_RUST", "/var/lib/regam-validator", "a lui seul"),
    ("REGAM_VALIDATEUR_RUST", "/var/lib/regam-rsvm/node1", "a lui seul"),
])
def test_the_script_keeps_away_from_the_mainnet(variable, folder, word):
    """Before any key and any transaction: never the folders of the mainnet, never the
    folder of another node."""
    code, out = said(dict(os.environ, RSVM_SANS_ROOT="1", **{variable: folder}))
    assert code == 1 and "ERREUR" in out and word in out, out


def test_the_script_refuses_validators_older_than_a_rule_of_this_code(tmp_path):
    """A test network applies every rule from its first block. Validators started before a
    rule existed do not follow it, and do not name it in /status: a Rust node compiled from
    this code would not compute their chain. The script says so before any key and any
    transaction."""
    data, home = tmp_path / "rsvm", tmp_path / "rsvm-rust"
    base = free_base_port()
    made = subprocess.run([sys.executable, "-m", "regam", "init", "--dir", str(data), "--validators", "4",
                           "--host", "127.0.0.1", "--listen", "127.0.0.1", "--base-port", str(base)],
                          cwd=ROOT, capture_output=True, text=True)
    assert made.returncode == 0, made.stdout + made.stderr
    port = json.loads((data / "node1" / "config.json").read_text())["rpc_port"]
    answer = {"height": 7, "tokens": True, "contracts": True, "contract_receipts": True, "polw2": True,
              "call_tokens": True}                      # what a node of 14 December 2026 says

    class Old(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            body = json.dumps(answer if self.path == "/status" else {}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", port), Old)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        env = dict(os.environ, RSVM_SANS_ROOT="1", RSVM_DATA=str(data), REGAM_VALIDATEUR_RUST=str(home),
                   REGAM_RUST_DIR=str(tmp_path / "outil"), REGAM_VALIDATEUR_LOG=str(tmp_path / "journal.log"))
        code, out = said(env)
        assert code == 1 and "d'avant la regle « deposit_shares »" in out and "Rien n'a ete modifie" in out, out
        assert "RSVM_RESET=1 bash deploy/testnet-rsvm.sh" in out
        assert not home.exists() and not (tmp_path / "outil").exists() and not (tmp_path / "journal.log").exists()
        # (validators that name every rule of this code: the script goes on, as the trial above shows)
    finally:
        server.shutdown()
        server.server_close()


def test_another_trial_folder_has_its_own_journal(tmp_path):
    """A second trial is given another folder: it has its own journal too, so that what
    « etat » says of one trial is never read in the journal of the other."""
    data, home = tmp_path / "rsvm", tmp_path / "rsvm-rust2"
    made = subprocess.run([sys.executable, "-m", "regam", "init", "--dir", str(data), "--validators", "4",
                           "--host", "127.0.0.1", "--base-port", "39970"], cwd=ROOT, capture_output=True, text=True)
    assert made.returncode == 0, made.stdout + made.stderr
    home.mkdir()
    (home / "key.json").write_text(json.dumps({"address": "rgm1essai"}))
    env = dict(os.environ, RSVM_SANS_ROOT="1", RSVM_DATA=str(data), REGAM_VALIDATEUR_RUST=str(home))
    env.pop("REGAM_VALIDATEUR_LOG", None)
    code, out = said(env, "etat")                  # (no node answers here: only the first lines are read)
    assert "ARRETE (journal : /var/log/regam-validateur-rsvm-rust2.log)" in out, out
    code, out = said(dict(env, REGAM_VALIDATEUR_LOG=str(tmp_path / "ailleurs.log")), "etat")
    assert f"ARRETE (journal : {tmp_path / 'ailleurs.log'})" in out, out
    # nothing was written by « etat », and no measurement is shown where there is none
    assert sorted(p.name for p in home.iterdir()) == ["key.json"] and "Ou passent ses votes" not in out
    assert not os.path.exists("/var/log/regam-validateur-rsvm-rust2.log")


def test_the_script_refuses_a_test_chain_with_the_number_of_a_real_network(tmp_path):
    """The network number is in every signature: a test chain that carries the number of
    the mainnet gets no key, no deposit and no node."""
    data = tmp_path / "rsvm"
    made = subprocess.run([sys.executable, "-m", "regam", "init", "--dir", str(data), "--validators", "4",
                           "--host", "127.0.0.1", "--base-port", "39990"], cwd=ROOT, capture_output=True, text=True)
    assert made.returncode == 0, made.stdout + made.stderr
    genesis = json.loads((data / "genesis.json").read_text())
    genesis["params"]["chain_id"] = 7342
    (data / "genesis.json").write_text(json.dumps(genesis))
    home = tmp_path / "rsvm-rust"
    code, out = said(dict(os.environ, RSVM_SANS_ROOT="1", RSVM_DATA=str(data), REGAM_VALIDATEUR_RUST=str(home),
                          REGAM_RUST_DIR=str(tmp_path / "outil")))
    assert code == 1 and "numero d'un reseau reel" in out and not home.exists(), out
