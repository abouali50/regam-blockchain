"""deploy/mise-a-jour.sh on five real validators. Author: Aziz Mernissi.

An isolated network of five validator processes of this code (python -m regam node), ten
votes each (quorum 34 of 50), blocks every half second, on this machine only (127.0.0.1),
with test keys made for it (regam init): no real key, no real server. The script under
test updates validator 1, as on a server: it reads the real key file, talks to the real
API, counts the votes the chain counted, and restarts the real process. Only systemd is
played by a small stand-in that starts and stops that process.

What the second review of R2 (17 December 2026) asked to see on five validators:
- a normal update: the validator comes back, votes again, the chain never stops;
- 30 votes against a quorum of 34: one other validator is down; the script must not stop
  validator 1 (it would stop the chain);
- a late failure: the new version falls at start; the script puts the old one back, which
  votes again;
- a protected rollback: the reference disagrees and, meanwhile, another validator falls;
  going back would stop the chain: refused, the new version stays, the chain goes on;
- an interruption: the update is killed between the code and the restart; the next run
  resumes and finishes.
"""
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
GIT = ["git", "-c", "user.name=essai", "-c", "user.email=essai@example.org", "-c", "init.defaultBranch=main"]

SYSTEMCTL = r'''#!/bin/sh
S={state}
last=""; for a in "$@"; do last="$a"; done
echo "systemctl $*" >> $S/journal
case "$1" in
  show)
    case "$*" in
      *LoadState*)
        if [ "$last" = regam-validator ]; then echo LoadState=loaded; echo UnitFileState=enabled
        else echo LoadState=not-found; echo UnitFileState=; fi; exit 0 ;;
      *ExecStart*) echo "{{ path=/usr/bin/env ; argv[]=/usr/bin/env python3 -m regam node --home {home} ; }}"; exit 0 ;;
      *MainPID*) if [ "$last" = regam-validator ]; then cat $S/pid; else echo 0; fi; exit 0 ;;
    esac; exit 1 ;;
  is-active)
    [ "$last" = regam-validator ] || exit 3
    p="$(cat $S/pid)"
    if [ -d /proc/$p ] && ! grep -q '^State:.*Z' /proc/$p/status 2>/dev/null; then exit 0; fi
    exit 3 ;;
esac
exit 1
'''
# The restart: stops the running process of validator 1, starts the code in place.
RELANCE = r'''#!/bin/sh
S={state}
echo "relance $(git rev-parse HEAD)" >> $S/journal
old="$(cat $S/pid 2>/dev/null)"
if [ -n "$old" ] && kill -0 "$old" 2>/dev/null; then
  kill "$old"
  for i in $(seq 50); do kill -0 "$old" 2>/dev/null || break; sleep 0.2; done
  kill -9 "$old" 2>/dev/null
fi
nohup {python} -m regam node --home {home} >> $S/noeud1.log 2>&1 &
echo $! > $S/pid
sleep 1
'''
PREPARER = r'''#!/bin/sh
echo "preparer $(git rev-parse HEAD)" >> {state}/journal
[ -z "$PREPARE_SLEEP" ] || sleep "$PREPARE_SLEEP"
'''


def free_base():
    while True:
        base = 40000 + (os.getpid() * 37 + int(time.time() * 1000)) % 20000 // 10 * 10
        ok = True
        for port in range(base, base + 10):
            with socket.socket() as s:
                try:
                    s.bind(("127.0.0.1", port))
                except OSError:
                    ok = False
        if ok:
            return base
        time.sleep(0.1)


def git(cwd, *args):
    return subprocess.run([*GIT, *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def api(port, path, timeout=5):
    return json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=timeout))


def wait(predicate, timeout=60, step=0.5):
    end = time.time() + timeout
    while time.time() < end:
        try:
            if predicate():
                return True
        except Exception:      # noqa: BLE001 - a node that is not up yet
            pass
        time.sleep(step)
    return False


class Network:
    def __init__(self, tmp):
        self.tmp = tmp
        self.base = free_base()
        self.dir = tmp / "reseau"
        subprocess.run([sys.executable, "-m", "regam", "init", "--dir", str(self.dir), "--validators", "5",
                        "--host", "127.0.0.1", "--base-port", str(self.base), "--block-time-ms", "500"],
                       cwd=ROOT, check=True, capture_output=True)
        self.rpc = [json.load(open(self.dir / f"node{i}" / "config.json"))["rpc_port"] for i in range(1, 6)]
        # the code, as a server holds it: v1 (this code), v2 (the same, another version name),
        # v3 (falls when the node starts; it still loads, so the script installs it)
        self.source = tmp / "source"
        self.source.mkdir()
        files = subprocess.run(["git", "ls-files", "regam", "deploy", "pyproject.toml"], cwd=ROOT,
                               capture_output=True, text=True, check=True).stdout.split()
        for f in files:
            (self.source / f).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / f, self.source / f)
        for f in ("deploy/mise-a-jour.sh", "deploy/mise-a-jour-tous.sh", "regam/rpc.py"):   # the code under test
            shutil.copy2(ROOT / f, self.source / f)
        if os.environ.get("REGAM_SCRIPT_MAJ"):       # an older revision of the script, to compare
            shutil.copy2(os.environ["REGAM_SCRIPT_MAJ"], self.source / "deploy" / "mise-a-jour.sh")
        git(self.source, "init", "-q")
        git(self.source, "add", "-A")
        git(self.source, "commit", "-q", "-m", "v1")
        self.v1 = git(self.source, "rev-parse", "HEAD")
        init = self.source / "regam" / "__init__.py"
        text = init.read_text()
        version = text.split('__version__ = "', 1)[1].split('"', 1)[0]
        init.write_text(text.replace(f'__version__ = "{version}"', f'__version__ = "{version}+essai2"'))
        git(self.source, "commit", "-q", "-am", "v2")
        self.v2 = git(self.source, "rev-parse", "HEAD")
        main = self.source / "regam" / "__main__.py"
        main.write_text('raise SystemExit("panne au demarrage du noeud (version d\'essai)")\n' + main.read_text())
        git(self.source, "commit", "-q", "-am", "v3")
        self.v3 = git(self.source, "rev-parse", "HEAD")
        self.server = tmp / "opt-regam"
        git(tmp, "clone", "-q", str(self.source), str(self.server))
        git(self.server, "reset", "-q", "--hard", self.v1)
        self.others = tmp / "autres"
        git(tmp, "clone", "-q", str(self.source), str(self.others))
        git(self.others, "reset", "-q", "--hard", self.v1)
        # systemd, the restart and the preparation, played for validator 1
        self.state = tmp / "etat"
        self.state.mkdir()
        self.bin = tmp / "bin"
        self.bin.mkdir()
        home = self.dir / "node1"
        for name, text in (("systemctl", SYSTEMCTL), ("relance", RELANCE), ("preparer", PREPARER)):
            (self.bin / name).write_text(text.format(state=self.state, home=home, python=sys.executable))
            (self.bin / name).chmod(0o755)
        self.procs = {}
        for i in range(2, 6):
            self.start(i)
        subprocess.run([str(self.bin / "relance")], cwd=self.server, check=True)   # validator 1, v1
        assert wait(lambda: min(api(p, "/status")["height"] for p in self.rpc) > 5, 90), self.logs()
        self.genesis = api(self.rpc[0], "/status")["genesis_hash"]
        self.address = {i: json.load(open(self.dir / f"node{i}" / "key.json"))["address"] for i in range(1, 6)}

    def start(self, i):
        log = open(self.tmp / f"noeud{i}.log", "a")
        self.procs[i] = subprocess.Popen([sys.executable, "-m", "regam", "node", "--home", str(self.dir / f"node{i}")],
                                         cwd=self.others, stdout=log, stderr=subprocess.STDOUT)

    def kill(self, i):
        self.procs[i].kill()
        self.procs[i].wait()

    def pid1(self):
        return int((self.state / "pid").read_text())

    def env(self, **extra):
        env = dict(os.environ, PATH=f"{self.bin}:{os.environ['PATH']}", REGAM_ESSAI="1",
                   REGAM_RPC_PORT=str(self.rpc[0]), REGAM_PUBLIC_RPC_PORT=str(self.base + 9),
                   REGAM_VALIDATOR_DATA=str(self.dir / "node1"), REGAM_GENESE=self.genesis,
                   REGAM_RELANCE=str(self.bin / "relance"), REGAM_PREPARER=str(self.bin / "preparer"),
                   REGAM_REFERENCE=f"http://127.0.0.1:{self.rpc[1]}", REGAM_ATTENTE_API="90",
                   REGAM_ATTENTE_BLOC="40", REGAM_ATTENTE_VOTE="60", REGAM_ATTENTE_REFERENCE="20",
                   REGAM_PAUSE_SERVICE="1", REGAM_VERROU=str(self.tmp / "verrou"),
                   REGAM_JOURNAL=str(self.tmp / "journal-serveur.log"), PYTHONDONTWRITEBYTECODE="1")
        env.pop("REGAM_ADRESSE", None)
        env.update(extra)
        return env

    def update(self, target, timeout=600, **extra):
        r = subprocess.run(["bash", str(self.server / "deploy" / "mise-a-jour.sh"), target], cwd=self.server,
                           env=self.env(**extra), capture_output=True, text=True, timeout=timeout)
        return r.returncode, r.stdout + r.stderr

    def height(self, i=2):
        return api(self.rpc[i - 1], "/status")["height"]

    def signs_again(self, i=1, blocks=10):
        """Validator i is in the counted votes of most of `blocks` new blocks."""
        start = self.height()
        assert wait(lambda: self.height() >= start + blocks + 1, 60)
        got = [self.address[i] in api(self.rpc[1], f"/block/{h}")["counted_signers"]
               for h in range(start + 1, start + blocks + 1)]
        return sum(got) >= blocks - 2

    def advances(self, i=2):
        h = self.height(i)
        return wait(lambda: self.height(i) > h + 3, 30)

    def no_double_vote(self):
        top = self.height()
        return all(api(self.rpc[1], f"/block/{h}")["evidence"] == 0 for h in range(1, top))

    def logs(self):
        return "\n".join((self.tmp / f).read_text()[-1500:] for f in os.listdir(self.tmp) if f.startswith("noeud"))

    def stop(self):
        for p in self.procs.values():
            p.kill()
        try:
            os.kill(self.pid1(), signal.SIGKILL)
        except (OSError, ValueError):
            pass


@pytest.fixture
def net(tmp_path):
    n = Network(tmp_path)
    yield n
    n.stop()


def test_a_normal_update_of_one_of_five_real_validators(net):
    pid = net.pid1()
    code, out = net.update(net.v2)
    assert code == 0, out
    assert "RESULTAT : REUSSI - version" in out and "+essai2" in out
    assert "votes comptes par la chaine" in out and "sans celui-ci : 40 voix" in out
    assert f"identite : {net.address[1][:14]}" in out                      # read from the real key
    assert net.pid1() != pid                                                 # really restarted
    assert api(net.rpc[0], "/status")["version"].endswith("+essai2")
    assert net.signs_again(1) and net.advances() and net.no_double_vote()


def test_thirty_votes_against_a_quorum_of_34_the_validator_is_not_stopped(net):
    net.kill(3)                                                              # 40 votes left, 30 without validator 1
    assert net.advances()
    pid = net.pid1()
    code, out = net.update(net.v2)
    assert code == 1, out
    assert "sans celui-ci : 30 voix" in out and "rien n'a ete change" in out
    assert net.pid1() == pid and git(net.server, "rev-parse", "HEAD") == net.v1
    assert not any(line == f"relance {net.v2}" for line in (net.state / "journal").read_text().splitlines())
    assert net.advances()                                                    # the chain never stopped


def test_a_version_that_falls_at_start_is_replaced_by_the_old_one_which_votes_again(net):
    code, out = net.update(net.v3)
    assert code == 1, out
    assert "Retour a l'ancienne version" in out and "le retour ne retire aucune voix" in out
    assert git(net.server, "rev-parse", "HEAD") == net.v1
    assert wait(lambda: not api(net.rpc[0], "/status")["version"].endswith("+essai2"), 30)
    assert net.signs_again(1) and net.advances() and net.no_double_vote()


def test_going_back_is_refused_when_it_would_stop_the_chain(net):
    """The reference disagrees (a stand-in that changes the state roots of node 2's
    answers) and, as it answers, validator 3 falls: without validator 1, 30 votes."""
    fell = threading.Event()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/peers":
                body = {"node_id": "f" * 64}
            else:
                body = api(net.rpc[1], self.path)
                if self.path.startswith("/block/"):
                    body["state_root"] = "00" * 32
                    if not fell.is_set():
                        fell.set()
                        net.kill(3)
            data = json.dumps(body).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        code, out = net.update(net.v2, REGAM_REFERENCE=f"http://127.0.0.1:{server.server_address[1]}")
    finally:
        server.shutdown()
    assert fell.is_set()
    assert code == 2, out
    assert "RACINE D ETAT DIFFERENTE" in out and "quorum avant le retour" in out and "RETOUR REFUSE" in out
    assert git(net.server, "rev-parse", "HEAD") == net.v2                    # the new version stays
    assert net.advances() and net.signs_again(1)                             # and the chain goes on with it
    relances = [line for line in (net.state / "journal").read_text().splitlines() if line.startswith("relance ")]
    assert relances[1:] == [f"relance {net.v2}"]                             # stopped once, for the update only


def test_an_update_killed_before_the_restart_resumes_and_finishes(net):
    proc = subprocess.Popen(["bash", str(net.server / "deploy" / "mise-a-jour.sh"), net.v2], cwd=net.server,
                            env=net.env(PREPARE_SLEEP="30"), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    assert wait(lambda: f"preparer {net.v2}" in (net.state / "journal").read_text(), 120)
    proc.kill()
    proc.wait()
    subprocess.run(["pkill", "-f", "sleep 30"], check=False)
    pid = net.pid1()
    assert git(net.server, "rev-parse", "HEAD") == net.v2 and pid == net.pid1()   # code in place, not restarted
    code, out = net.update(net.v2)
    assert code == 0, out
    assert "reprise : une mise a jour" in out and "RESULTAT : REUSSI" in out
    assert net.pid1() != pid and net.signs_again(1) and net.no_double_vote()
