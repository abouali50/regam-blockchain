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
import re
import shutil
import signal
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


@pytest.fixture(scope="module")
def outil(tmp_path_factory):
    """Where the script puts the compiler and the compiled node: shared by the trials of
    this file, so that the node is compiled from scratch once."""
    return tmp_path_factory.mktemp("outil")


def said(env, *action, timeout=600):
    done = subprocess.run(["bash", SCRIPT, *action], env=env, capture_output=True, text=True, timeout=timeout)
    return done.returncode, done.stdout + done.stderr


@pytest.mark.skipif(cargo is None, reason="cargo absent")
def test_the_script_seats_a_rust_validator_on_a_test_network(tmp_path, outil):
    data, home, tool = tmp_path / "rsvm", tmp_path / "rsvm-rust", outil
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



# systemd as the script sees it, on a machine without it: the unit file is read, its
# ExecStart started in the background, its output kept by start (an InvocationID each),
# SIGTERM on stop, as systemctl and journalctl do.
FAKE_SYSTEMCTL = r"""#!/usr/bin/env python3
import os, shlex, signal, subprocess, sys, time, uuid
state = os.environ["FAKE_SYSTEMD"]
unit = os.path.join(os.environ["REGAM_UNIT_DIR"], "rsvm-rust.service")
args = [a for a in sys.argv[1:] if a not in ("-q", "--quiet", "--now", "--value")]
with open(os.path.join(state, "appels"), "a") as f:
    f.write(" ".join(sys.argv[1:]) + "\n")

def read(name):
    try:
        return open(os.path.join(state, name)).read().strip()
    except OSError:
        return ""

def alive():
    pid = read("pid")
    try:
        return bool(pid) and open(f"/proc/{pid}/stat").read().split(") ")[1][0] not in "ZX"
    except OSError:
        return False

def stop():
    if alive():
        pid = int(read("pid"))
        os.kill(pid, signal.SIGTERM)
        for _ in range(200):
            if not alive():
                break
            time.sleep(0.1)
        else:
            os.kill(pid, signal.SIGKILL)
    for name in ("pid", "id"):
        try:
            os.remove(os.path.join(state, name))
        except OSError:
            pass

def start():
    lines = open(unit).read().splitlines()
    command = shlex.split(next(l for l in lines if l.startswith("ExecStart="))[len("ExecStart="):])
    folder = next(l for l in lines if l.startswith("WorkingDirectory="))[len("WorkingDirectory="):]
    ident = uuid.uuid4().hex
    out = open(os.path.join(state, f"journal-{ident}.log"), "w")
    proc = subprocess.Popen(command, cwd=folder, stdout=out, stderr=subprocess.STDOUT,
                            stdin=subprocess.DEVNULL, start_new_session=True)
    open(os.path.join(state, "pid"), "w").write(str(proc.pid))
    open(os.path.join(state, "id"), "w").write(ident)
    with open(os.path.join(state, "journal-tous.log"), "a") as f:
        f.write(ident + "\n")

verb = args[0]
if verb == "daemon-reload":
    pass
elif verb == "enable":
    open(os.path.join(state, "enabled"), "w").close()
elif verb == "disable":
    stop()
    try:
        os.remove(os.path.join(state, "enabled"))
    except OSError:
        pass
elif verb == "stop":
    stop()
elif verb in ("restart", "start"):
    if verb == "restart":
        stop()
    if not alive():
        start()
elif verb == "is-active":
    sys.exit(0 if alive() else 3)
elif verb == "show":
    prop = args[2]
    print(read("id") if prop == "InvocationID" and alive() else ("0" if prop == "NRestarts" else ""))
else:
    sys.exit(f"systemctl factice : {sys.argv[1:]}")
"""

FAKE_JOURNALCTL = r"""#!/usr/bin/env python3
import os, sys
state = os.environ["FAKE_SYSTEMD"]
wanted = [a.split("=", 1)[1] for a in sys.argv[1:] if a.startswith("_SYSTEMD_INVOCATION_ID=")]
try:
    ids = wanted or open(os.path.join(state, "journal-tous.log")).read().split()
except OSError:
    ids = []
for ident in ids:
    try:
        sys.stdout.write(open(os.path.join(state, f"journal-{ident}.log")).read())
    except OSError:
        pass
"""


@pytest.mark.skipif(cargo is None, reason="cargo absent")
def test_the_script_installs_the_rust_validator_as_a_service(tmp_path, outil):
    """Step 6: « service » writes a systemd unit for the Rust validator of this folder, with
    no time limit, and starts it; « etat » reads it, « lancer » leaves it alone, a second
    « service » brings it up to date (a clean stop, then a new start), a kill and a restart
    sign nothing twice, a second folder gets no service while this one has it, « arreter »
    takes the service away, and the deposit comes back as after a trial by hand."""
    data, home, other = tmp_path / "rsvm", tmp_path / "rsvm-rust4", tmp_path / "rsvm-rust5"
    units, state = tmp_path / "unites", tmp_path / "systemd"
    state.mkdir()
    for name, text in (("systemctl", FAKE_SYSTEMCTL), ("journalctl", FAKE_JOURNALCTL)):
        (tmp_path / name).write_text(text)
        (tmp_path / name).chmod(0o755)
    base = free_base_port()
    made = subprocess.run([sys.executable, "-m", "regam", "init", "--dir", str(data), "--validators", "4",
                           "--host", "127.0.0.1", "--listen", "127.0.0.1", "--base-port", str(base),
                           "--block-time-ms", "500", "--epoch-blocks", "40", "--puzzle-bits", "2"],
                          cwd=ROOT, capture_output=True, text=True)
    assert made.returncode == 0, made.stdout + made.stderr
    env = dict(os.environ, RSVM_SANS_ROOT="1", RSVM_DATA=str(data), REGAM_VALIDATEUR_RUST=str(home),
               REGAM_RUST_DIR=str(outil), REGAM_CARGO=cargo, REGAM_DEPOT="2000",
               REGAM_SYSTEMCTL=str(tmp_path / "systemctl"), REGAM_JOURNALCTL=str(tmp_path / "journalctl"),
               REGAM_UNIT_DIR=str(units), FAKE_SYSTEMD=str(state),
               REGAM_VALIDATEUR_LOG=str(tmp_path / "journal-essai.log"))
    unit = units / "rsvm-rust.service"
    nodes = [subprocess.Popen([sys.executable, "-m", "regam", "node", "--home", str(data / f"node{i}")], cwd=ROOT,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) for i in range(1, 5)]

    def journal(ident=None):
        ident = ident or (state / "id").read_text()
        return (state / f"journal-{ident}.log").read_text()

    def seated():
        end = time.time() + 180
        while True:
            code, out = said(env, "etat")
            if ("VERDICT : le validateur Rust siège, propose et vote, sans double vote" in out
                    and "les mêmes pour le nœud Python et le nœud Rust" in out):
                return out
            assert code == 0 and "ÉCHEC" not in out and time.time() < end, out
            time.sleep(3)
    try:
        code, out = said(env, "service")
        assert code == 0 and "VALIDATEUR RUST INSTALLE COMME SERVICE SUR LE TESTNET RSVM (rsvm-rust)" in out, out
        assert "vote actif à partir du bloc" in out and "depot en place" in out, out
        text = unit.read_text()
        assert f"# REGAM_VALIDATEUR_RUST={home}\n" in text and f"ReadWritePaths={home}\n" in text, text
        assert f"ExecStart={outil / 'regam-noeud-service'} valide {home / 'genesis.json'} --pair 127.0.0.1:" in text, text
        assert " --duree 0 --api 127.0.0.1:0\n" in text and not re.search(r"@[A-Z_]+@", text), text
        assert (state / "enabled").exists() and not (home / "pid").exists()
        if shutil.which("systemd-analyze"):              # what systemd itself says of the unit: nothing
            checked = subprocess.run(["systemd-analyze", "verify", str(unit)], capture_output=True, text=True)
            assert checked.returncode == 0 and not (checked.stdout + checked.stderr).strip(), checked.stdout + checked.stderr
        out = seated()
        assert "en marche comme service rsvm-rust" in out and "journalctl -u rsvm-rust" in out, out

        # by hand, the same folder: it is the service's, nothing else starts
        code, out = said(env)
        assert "tourne deja" in out and not (home / "pid").exists(), out

        # a second « service » (after « git pull »): the node stops cleanly, then starts again
        first = (state / "id").read_text()
        code, out = said(env, "service")
        assert code == 0 and "VALIDATEUR RUST INSTALLE COMME SERVICE" in out, out
        assert "arrêt demandé : le nœud s'arrête proprement" in journal(first) and "RÉUSSI" in journal(first)
        assert (state / "id").read_text() != first and "vote actif" in journal()

        # killed, then started again by systemd (Restart=on-failure): no second vote anywhere
        os.kill(int((state / "pid").read_text()), signal.SIGKILL)
        time.sleep(1)
        code, out = said(env, "etat")
        assert "ARRETE : le service rsvm-rust est installe mais ne tourne pas" in out, out
        subprocess.run([str(tmp_path / "systemctl"), "restart", "rsvm-rust"], env=env, check=True)
        out = seated()
        assert "vote actif" in journal() and "preuve de double vote contre lui : aucune" in out, out

        # one service per server: another folder gets none, and nothing is made for it
        code, out = said(dict(env, REGAM_VALIDATEUR_RUST=str(other)), "service")
        assert code == 1 and f"deja celui d'un autre dossier ({home})" in out and not other.exists(), out
        assert f"# REGAM_VALIDATEUR_RUST={home}\n" in unit.read_text()

        # « arreter »: the service stops and goes; it will not start again with the server
        code, out = said(env, "arreter")
        assert code == 0 and "service rsvm-rust arrete et retire" in out, out
        assert not unit.exists() and not (state / "enabled").exists() and not (state / "pid").exists()
        code, out = said(env, "retirer")
        end = time.time() + 120
        while "siege encore au comite" in out:
            assert code == 0 and time.time() < end, out
            time.sleep(3)
            code, out = said(env, "retirer")
        assert code == 0 and "depot retire" in out, out
        time.sleep(3)
        code, out = said(env, "etat")
        assert code == 0 and "4 validateurs" in out and "et 2000 en cours de retrait ; entier" in out, out
        assert "VERDICT : le validateur Rust a siégé, proposé et voté, sans double vote" in out, out
    finally:
        subprocess.run([str(tmp_path / "systemctl"), "stop", "rsvm-rust"], env=env)
        for n in nodes:
            n.terminate()
        for n in nodes:
            n.wait(timeout=20)


def test_a_folder_with_a_service_is_not_launched_by_hand(tmp_path):
    """A folder whose service is installed, even stopped, gets no trial by hand: systemd
    could start it again beside it."""
    data, home, units = tmp_path / "rsvm", tmp_path / "rsvm-rust", tmp_path / "unites"
    made = subprocess.run([sys.executable, "-m", "regam", "init", "--dir", str(data), "--validators", "4",
                           "--host", "127.0.0.1", "--base-port", "39950"], cwd=ROOT, capture_output=True, text=True)
    assert made.returncode == 0, made.stdout + made.stderr
    units.mkdir()
    (units / "rsvm-rust.service").write_text(f"# REGAM_VALIDATEUR_RUST={home}\n[Service]\n")
    code, out = said(dict(os.environ, RSVM_SANS_ROOT="1", RSVM_DATA=str(data), REGAM_VALIDATEUR_RUST=str(home),
                          REGAM_UNIT_DIR=str(units), REGAM_SYSTEMCTL="false", REGAM_RUST_DIR=str(tmp_path / "outil")))
    assert code == 1 and "a un service rsvm-rust installe" in out and "Rien n'a ete modifie" in out, out
    assert not home.exists() and not (tmp_path / "outil").exists()
