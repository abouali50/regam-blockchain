"""deploy/mise-a-jour.sh on five real validators, from the real version 0.9.3. Author: Aziz Mernissi.

An isolated network of five validator processes, ten votes each (quorum 34 of 50), blocks
every half second, on this machine only (127.0.0.1), with test keys made for it (regam
init): no real key, no real server. It starts as the mainnet runs today: every validator
runs the real version 0.9.3 (commit 4448d0b, its own files; its API gives neither
« version » nor counted_signers).

Validator 1 is installed as on a server, by the real deploy/validator.sh of 0.9.3, as root:
its systemd unit (/etc/systemd/system/regam-validator.service), its shortcut
(/usr/local/bin/regam), the account « regam » that runs it. The script under test is
extracted from the commit to install and checked as the documentation says, then run as
root: it reads the real key, API and base, and calls the real deploy/validator.sh of each
version (« preparer » and « relancer » of the new one; to go back, the update command of
0.9.3 itself, never one of the new version). Only systemd is played, by a stand-in
(SYSTEMCTL below): it keeps the unit as daemon-reload loaded it, starts its ExecStart as
its User in its WorkingDirectory, with its Environment, restarts it after a failure
(Restart=on-failure, RestartSec), and says active, activating or inactive, with the
MainPID. A real systemd could not be run here (see the review document).

These tests write in /etc/systemd/system and /usr/local/bin and create the account
« regam »: they run only as root, with REGAM_ESSAI_RESEAU=1, on a machine that holds no
validator (never on a server).

What the third review (R3, 17 December 2026) asked to see, from the real 0.9.3:
- the update itself (4448d0b to the version under test), and 30 votes against 34;
- going back (R4-02) with the real files of 0.9.3, its own deploy/validator.sh;
- going back refused while the participation of the validator cannot be read (R4-03);
- an interruption at each step of the migration, then the same command again (R4-04);
- Ctrl+C during the preparation: 0.9.3 and its unit back, nothing restarted.
"""
import json
import os
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from regam.block import Block
from regam.crypto import format_address

ROOT = Path(__file__).resolve().parent.parent
OLD = "4448d0b41fe8ff7d9e094d15171950f72cc9e522"          # the version 0.9.3 the servers run
UNIT = Path("/etc/systemd/system/regam-validator.service")
GIT = ["git", "-c", "user.name=essai", "-c", "user.email=essai@example.org", "-c", "commit.gpgsign=false"]

pytestmark = pytest.mark.skipif(
    os.geteuid() != 0 or os.environ.get("REGAM_ESSAI_RESEAU") != "1"
    or (UNIT.exists() and "regam-reseau-" not in UNIT.read_text()),
    reason="as root, with REGAM_ESSAI_RESEAU=1, on a machine without a validator")

SYSTEMCTL = r'''#!/bin/bash
# systemd, played for the unit regam-validator only (the others do not exist here)
S=__S__
U=/etc/systemd/system/regam-validator.service
echo "systemctl $*" >> $S/journal
last="${!#}"
couper() {   # ESSAI_COUPURE=<point>: the update is killed there (kill -9), ESSAI_INT: Ctrl+C
  if [ "${ESSAI_COUPURE:-}" = "$1" ]; then pkill -KILL -f "$S/maj.sh"; sleep 0.5; exit 1; fi
  if [ "${ESSAI_INT:-}" = "$1" ]; then pkill -INT -f "$S/maj.sh"; fi
}
vivant() { [ -n "$1" ] && [ "$1" != 0 ] && kill -0 "$1" 2>/dev/null && ! grep -q '^State:.*Z' /proc/$1/status 2>/dev/null; }
etat() {
  if [ -f $S/superviseur ] && vivant "$(cat $S/superviseur)"; then
    if vivant "$(cat $S/main 2>/dev/null)"; then echo active; else echo activating; fi
  else echo inactive; fi
}
arreter() {
  local s m i
  s="$(cat $S/superviseur 2>/dev/null)"; m="$(cat $S/main 2>/dev/null)"
  [ -z "$s" ] || kill -9 "$s" 2>/dev/null
  if vivant "$m"; then
    kill "$m"; for i in $(seq 50); do vivant "$m" || break; sleep 0.2; done; kill -9 "$m" 2>/dev/null
  fi
  rm -f $S/superviseur $S/main
}
case "$1" in
  daemon-reload)
    [ -f $U ] && cp $U $S/unite-chargee
    # ESSAI_PANNE_RETOUR=<pid>: when the code in place is 0.9.3 again (the return), that
    # process (another validator) is killed, then the command takes 4 s more
    if [ -n "${ESSAI_PANNE_RETOUR:-}" ] && [ "$(git rev-parse HEAD 2>/dev/null)" = "${ESSAI_ANCIENNE:-}" ]; then
      kill -9 "$ESSAI_PANNE_RETOUR" 2>/dev/null; echo "panne d un autre validateur" >> $S/journal; sleep 4
    fi
    couper daemon-reload; exit 0 ;;
  enable) touch $S/activee; exit 0 ;;
  show)
    if [ "$last" != regam-validator ]; then
      case "$*" in *LoadState*) echo LoadState=not-found; echo UnitFileState= ;; *ActiveState*) echo inactive ;;
                   *MainPID*) echo 0 ;; esac
      exit 0
    fi
    case "$*" in
      *LoadState*)
        if [ -f $S/unite-chargee ]; then echo LoadState=loaded
          if [ -f $S/activee ]; then echo UnitFileState=enabled; else echo UnitFileState=disabled; fi
        else echo LoadState=not-found; echo UnitFileState=; fi ;;
      *ExecStart*) l="$(sed -n 's/^ExecStart=//p' $S/unite-chargee)"; echo "{ path=${l%% *} ; argv[]=$l ; ignore_errors=no }" ;;
      *MainPID*) if [ "$(etat)" = active ]; then cat $S/main; else echo 0; fi ;;
      *ActiveState*) etat ;;
    esac
    exit 0 ;;
  is-active) e="$(etat)"; [[ "$*" == *--quiet* ]] || echo "$e"; [ "$e" = active ]; exit $? ;;
  is-enabled) [ -f $S/activee ]; exit $? ;;
  restart|start)
    [ "$last" = regam-validator ] || exit 5
    couper restart-avant
    arreter
    # started as systemd starts a service: none of the caller's descriptors (its output,
    # its lock) is inherited
    ( for f in /proc/self/fd/*; do n="${f##*/}"; if [ "$n" -gt 2 ] 2>/dev/null; then eval "exec $n>&-"; fi; done
      exec setsid bash $S/superviseur.sh >> $S/superviseur.log 2>&1 < /dev/null ) &
    echo $! > $S/superviseur
    echo "redemarrage effectue" >> $S/journal
    sleep 1
    couper restart-apres
    exit 0 ;;
  stop) arreter; exit 0 ;;
esac
exit 0
'''
# Restart=on-failure: the ExecStart of the loaded unit, as its User, in its
# WorkingDirectory, with its Environment; started again RestartSec later if it fails,
# not after a clean exit.
SUPERVISEUR = r'''#!/bin/bash
S=__S__
U=$S/unite-chargee
user="$(sed -n 's/^User=//p' $U)"; wd="$(sed -n 's/^WorkingDirectory=//p' $U)"
cmd="$(sed -n 's/^ExecStart=//p' $U)"; delai="$(sed -n 's/^RestartSec=//p' $U)"
envs=(); while IFS= read -r l; do envs+=("${l#Environment=}"); done < <(grep '^Environment=' $U)
while :; do
  cd "$wd" || exit 1
  # shellcheck disable=SC2086
  setpriv --reuid="$user" --regid="$user" --init-groups env "${envs[@]}" $cmd >> $S/noeud1.log 2>&1 &
  echo $! > $S/main
  wait $!; c=$?
  echo "$(date +%T) sortie $c" >> $S/superviseur.log
  [ "$c" = 0 ] && { rm -f $S/main; exit 0; }
  sleep "${delai:-3}"
done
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


def variant(src, base, name, version, main_line=None):
    """A test version on top of 0.9.3 (same rules: going back stays possible): the scripts
    of the version under test, the version field in /status, and, if given, a line run
    first by regam/__main__.py (the node falls, or stops cleanly, as soon as it starts)."""
    git(src, "checkout", "-q", "--detach", OLD)
    for f in ("deploy/mise-a-jour.sh", "deploy/mise-a-jour-tous.sh", "deploy/validator.sh"):
        shutil.copy2(ROOT / f, src / f)
    init = src / "regam" / "__init__.py"
    init.write_text(init.read_text().replace('__version__ = "0.9.3"', f'__version__ = "{version}"'))
    rpc = src / "regam" / "rpc.py"
    text = rpc.read_text()
    at = text.index('"chain_id": p.chain_id,', text.index('parts == ["status"]'))
    rpc.write_text(text[:at] + '"version": __import__("regam").__version__, ' + text[at:])
    if main_line:                       # right after « from __future__ import annotations »
        main = src / "regam" / "__main__.py"
        text = main.read_text()
        anchor = "from __future__ import annotations\n"
        assert text.count(anchor) == 1
        main.write_text(text.replace(anchor, anchor + main_line + "\n"))
    git(src, "add", "-A")
    git(src, "commit", "-q", "-m", name)
    git(src, "branch", "-f", f"essai-{name}", "HEAD")         # on a branch: the server fetches it
    return git(src, "rev-parse", "HEAD")


class Network:
    def __init__(self):
        self.procs = {}
        self.base = Path(tempfile.mkdtemp(prefix="regam-reseau-", dir="/tmp"))
        try:
            self.build()
        except BaseException:
            self.stop()
            raise

    def build(self):
        self.base.chmod(0o755)
        self.port0 = free_base()
        # the repository, with 0.9.3 and the version under test (this code, as it is now)
        self.src = self.base / "src"
        subprocess.run([*GIT, "clone", "-q", "--no-hardlinks", str(ROOT), str(self.src)], check=True,
                       capture_output=True)
        head = git(ROOT, "rev-parse", "HEAD")
        git(self.src, "checkout", "-q", "--detach", head)
        files = subprocess.run(["git", "ls-files", "-co", "--exclude-standard", "regam", "deploy", "pyproject.toml"],
                               cwd=ROOT, capture_output=True, text=True, check=True).stdout.split()
        for f in files:
            (self.src / f).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / f, self.src / f)
        git(self.src, "add", "-A", "regam", "deploy", "pyproject.toml")
        if git(self.src, "status", "--porcelain"):
            git(self.src, "commit", "-q", "-m", "version a l'essai (arbre de travail)")
        self.target = git(self.src, "rev-parse", "HEAD")
        git(self.src, "branch", "-f", "cible", self.target)
        assert subprocess.run(["git", "merge-base", "--is-ancestor", OLD, self.target], cwd=self.src).returncode == 0
        self.essai = variant(self.src, self.base, "essai", "0.9.3+essai")
        self.crash = variant(self.src, self.base, "panne", "0.9.3+panne",
                             'raise SystemExit("panne au demarrage du noeud (version d\'essai)")')
        self.exit0 = variant(self.src, self.base, "arret", "0.9.3+arret", "raise SystemExit(0)")
        git(self.src, "checkout", "-q", "--detach", OLD)
        # the four other validators run 0.9.3, from its own files
        self.old_code = self.base / "v093"
        git(self.src, "worktree", "add", "-q", "--detach", str(self.old_code), OLD)
        self.dir = self.base / "reseau"
        subprocess.run([sys.executable, "-m", "regam", "init", "--dir", str(self.dir), "--validators", "5",
                        "--host", "127.0.0.1", "--base-port", str(self.port0), "--block-time-ms", "500"],
                       cwd=self.old_code, check=True, capture_output=True)
        shutil.copy2(self.dir / "genesis.json", self.dir / "node1" / "genesis.json")   # as « regam join » leaves it
        self.rpc = [json.load(open(self.dir / f"node{i}" / "config.json"))["rpc_port"] for i in range(1, 6)]
        self.address = {i: json.load(open(self.dir / f"node{i}" / "key.json"))["address"] for i in range(1, 6)}
        for i in range(2, 6):
            self.start(i)
        # server 1: /opt/regam is a clone on branch main at 0.9.3, installed by 0.9.3 itself
        self.server = self.base / "m1" / "regam"
        self.server.parent.mkdir()
        subprocess.run([*GIT, "clone", "-q", str(self.src), str(self.server)], check=True, capture_output=True)
        git(self.server, "checkout", "-q", "-B", "main", OLD)
        self.state = self.base / "systemd"
        self.state.mkdir()
        self.bin = self.base / "bin"
        self.bin.mkdir()
        for name, text in (("systemctl", SYSTEMCTL), ("superviseur.sh", SUPERVISEUR)):
            path = (self.bin if name == "systemctl" else self.state) / name
            path.write_text(text.replace("__S__", str(self.state)))
            path.chmod(0o755)
        hook = self.server / ".git" / "hooks" / "post-merge"
        hook.write_text(f'#!/bin/sh\n[ "$ESSAI_COUPURE" != merge ] || pkill -KILL -f "{self.state}/maj.sh"\n')
        hook.chmod(0o755)
        r = subprocess.run(["bash", "deploy/validator.sh"], cwd=self.server, env=self.env(), capture_output=True,
                           text=True, timeout=120)
        assert r.returncode == 0, r.stdout + r.stderr
        assert "regam-reseau-" in UNIT.read_text()
        assert wait(lambda: min(api(p, "/status")["height"] for p in self.rpc) > 5, 120), self.logs()
        self.genesis = api(self.rpc[0], "/status")["genesis_hash"]
        assert "version" not in api(self.rpc[0], "/status")          # the API of 0.9.3

    def start(self, i):
        log = open(self.base / f"noeud{i}.log", "a")
        self.procs[i] = subprocess.Popen([sys.executable, "-m", "regam", "node", "--home", str(self.dir / f"node{i}")],
                                         cwd=self.old_code, stdout=log, stderr=subprocess.STDOUT)

    def kill(self, i):
        self.procs[i].kill()
        self.procs[i].wait()

    def env(self, **extra):
        env = {k: v for k, v in os.environ.items() if not k.startswith("REGAM_") and k != "PYTHONDONTWRITEBYTECODE"}
        env.update(PATH=f"{self.bin}:{os.environ['PATH']}", REGAM_RPC_PORT=str(self.rpc[0]),
                   REGAM_VALIDATOR_DATA=str(self.dir / "node1"), REGAM_PUBLIC_RPC_PORT=str(self.port0 + 9),
                   REGAM_REFERENCE=f"http://127.0.0.1:{self.rpc[1]}", REGAM_ATTENTE_API="120",
                   REGAM_ATTENTE_BLOC="40", REGAM_ATTENTE_VOTE="60", REGAM_ATTENTE_REFERENCE="20",
                   REGAM_PAUSE_SERVICE="1", REGAM_VERROU=str(self.base / "verrou"),
                   REGAM_JOURNAL=str(self.base / "journal-serveur.log"))
        if getattr(self, "genesis", None):
            env["REGAM_GENESE"] = self.genesis
        env.update(extra)
        return env

    def script(self, target):
        """The script of the version to install, extracted and checked as the documentation
        says (REGAM_SCRIPT_MAJ: an older revision of the script, to compare)."""
        path = self.state / "maj.sh"
        if os.environ.get("REGAM_SCRIPT_MAJ"):
            shutil.copy2(os.environ["REGAM_SCRIPT_MAJ"], path)
        else:
            subprocess.run(["git", "fetch", "-q", "origin"], cwd=self.server, check=True)
            path.write_text(subprocess.run(["git", "show", f"{target}:deploy/mise-a-jour.sh"], cwd=self.server,
                                           capture_output=True, text=True, check=True).stdout)
            same = subprocess.run(["git", "hash-object", str(path)], cwd=self.server, capture_output=True, text=True)
            ref = subprocess.run(["git", "rev-parse", f"{target}:deploy/mise-a-jour.sh"], cwd=self.server,
                                 capture_output=True, text=True)
            assert same.stdout == ref.stdout and subprocess.run(["bash", "-n", str(path)]).returncode == 0
        return path

    def update(self, target, timeout=900, **extra):
        r = subprocess.run(["bash", str(self.script(target)), target], cwd=self.server, env=self.env(**extra),
                           capture_output=True, text=True, timeout=timeout)
        record(r.returncode, r.stdout + r.stderr)
        return r.returncode, r.stdout + r.stderr

    def head(self):
        return git(self.server, "rev-parse", "HEAD")

    def pid1(self):
        return int((self.state / "main").read_text())

    def restarts(self):
        return (self.state / "journal").read_text().count("redemarrage effectue")

    def height(self, i=2):
        return api(self.rpc[i - 1], "/status")["height"]

    def counted(self, h, i=2):
        """The votes for block h that block h+1 carries, in the base of validator i (0.9.3)."""
        db = sqlite3.connect(f"file:{self.dir / f'node{i}' / 'chain.db'}?mode=ro", uri=True, timeout=5)
        try:
            row = db.execute("SELECT block FROM blocks WHERE height = ?", (h + 1,)).fetchone()
        finally:
            db.close()
        return {format_address(v.validator) for v in Block.decode(bytes(row[0])).votes}

    def signs_again(self, i=1, blocks=10):
        """Validator i is in the counted votes of most of `blocks` new blocks."""
        start = self.height()
        assert wait(lambda: self.height() >= start + blocks + 2, 90)
        got = [self.address[i] in self.counted(h) for h in range(start + 1, start + blocks + 1)]
        return sum(got) >= blocks - 2

    def advances(self, i=2):
        h = self.height(i)
        return wait(lambda: self.height(i) > h + 3, 30)

    def no_double_vote(self):
        top = self.height()
        return all(api(self.rpc[1], f"/block/{h}")["evidence"] == 0 for h in range(1, top))

    def node1_runs_as_regam(self):
        uid = [line.split()[1] for line in open(f"/proc/{self.pid1()}/status") if line.startswith("Uid:")][0]
        return uid == subprocess.run(["id", "-u", "regam"], capture_output=True, text=True).stdout.strip()

    def logs(self):
        return "\n".join(p.read_text()[-1500:] for p in self.base.glob("noeud*.log"))

    def stop(self):
        for p in self.procs.values():
            p.kill()
        if (self.base / "bin" / "systemctl").exists():
            subprocess.run([str(self.base / "bin" / "systemctl"), "stop", "regam-validator"], check=False)
        for f in (UNIT, Path("/usr/local/bin/regam")):
            if f.exists() and str(self.base) in f.read_text():
                f.unlink()
        shutil.rmtree(self.base, ignore_errors=True)


def record(code, out):
    """With REGAM_JOURNAL_ESSAIS=<file>: one line per run (test, exit code, RESULTAT line)."""
    path = os.environ.get("REGAM_JOURNAL_ESSAIS")
    if path:
        last = [line for line in out.splitlines() if line.startswith("RESULTAT : ")]
        with open(path, "a") as f:
            f.write(json.dumps({"test": os.environ.get("PYTEST_CURRENT_TEST", "").split(" ")[0].split("::")[-1],
                                "script": "mise-a-jour.sh (5 validateurs)", "code": code,
                                "fin": last[-1] if last else ""}) + "\n")


@pytest.fixture
def net():
    n = Network()
    try:
        yield n
    finally:
        n.stop()


def disagreeing_reference(net, on_first_block=None):
    """A reference that answers for validator 2, with other state roots: a disagreement.
    `on_first_block`: called once, at the first block it is asked for."""
    asked = threading.Event()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/peers":
                body = {"node_id": "f" * 64}
            else:
                body = api(net.rpc[1], self.path)
                if self.path.startswith("/block/"):
                    body["state_root"] = "00" * 32
                    if on_first_block and not asked.is_set():
                        asked.set()
                        on_first_block()
            data = json.dumps(body).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def test_the_migration_from_the_real_0_9_3(net):
    pid = net.pid1()
    code, out = net.update(net.target)
    assert code == 0, out
    assert "RESULTAT : REUSSI - version 0.9.3.1" in out
    assert "votes comptes par la chaine, lus dans la base de ce validateur" in out    # 0.9.3 has no counted_signers
    assert "au dernier bloc : 40 voix" in out and "version chargee : 0.9.3.1" in out
    assert net.pid1() != pid and net.restarts() == 2                     # installed once, updated once
    assert api(net.rpc[0], "/status")["version"] == "0.9.3.1" and net.node1_runs_as_regam()
    assert net.head() == net.target and net.signs_again(1) and net.advances() and net.no_double_vote()
    assert not list(net.server.rglob("__pycache__"))


def test_thirty_votes_against_a_quorum_of_34_nothing_is_stopped(net):
    net.kill(3)                                                          # 40 votes left, 30 without validator 1
    assert net.advances()
    pid = net.pid1()
    code, out = net.update(net.target)
    assert code == 1, out
    assert "au dernier bloc : 30 voix" in out and "rien n'a ete change" in out
    assert net.pid1() == pid and net.head() == OLD and net.restarts() == 1
    assert net.advances()                                                # the chain never stopped


def test_r4_02_going_back_uses_the_update_command_of_the_real_0_9_3(net):
    """The reference disagrees: back to 0.9.3, with ITS deploy/validator.sh (no argument).
    R3 called « deploy/validator.sh preparer », unknown to 0.9.3 (« action inconnue »)."""
    server = disagreeing_reference(net)
    try:
        code, out = net.update(net.essai, REGAM_REFERENCE=f"http://127.0.0.1:{server.server_address[1]}")
    finally:
        server.shutdown()
    assert code == 1, out
    assert "RACINE D ETAT DIFFERENTE" in out and "quorum avant le retour" in out
    assert "avec sa propre commande (bash deploy/validator.sh)" in out and "action inconnue" not in out
    assert "est revenue (elle annonce « ancienne »), elle suit la chaine et vote" in out
    assert net.head() == OLD and "version" not in api(net.rpc[0], "/status")        # 0.9.3 runs again
    assert net.restarts() == 3 and net.node1_runs_as_regam()
    assert "regam-reseau-" in UNIT.read_text() and f"--home {net.dir / 'node1'}" in UNIT.read_text()
    assert net.signs_again(1) and net.advances() and net.no_double_vote()


def test_r4_02_a_validator_stopped_for_good_goes_back_to_0_9_3(net):
    """The new version stops at once (cleanly: systemd does not start it again, it says
    « inactive »): no vote to lose. Back to 0.9.3 with its own command, which votes again."""
    code, out = net.update(net.exit0)
    assert code == 1, out
    assert "systemd dit que le validateur est arrete (inactive)" in out and "action inconnue" not in out
    assert net.head() == OLD and "version" not in api(net.rpc[0], "/status")
    assert net.signs_again(1) and net.advances()


def test_r4_03_going_back_is_refused_while_the_participation_cannot_be_read(net):
    """The new version falls at every start; systemd starts it again and again. Its API
    never answers: that does not prove it does not vote. R3 took it for a validator that
    no longer votes and went back without a quorum check. Refused: code 2, the chain goes
    on with the four others."""
    code, out = net.update(net.crash)
    assert code == 2, out
    assert "RETOUR REFUSE" in out and "le retour ne retire aucune voix" not in out
    assert net.head() == net.crash and net.advances()


@pytest.mark.parametrize("point", ["merge", "daemon-reload", "restart-avant", "restart-apres"])
def test_r4_04_an_update_killed_at_each_step_finishes_on_the_next_run(net, point):
    """kill -9 of the update: just after the code changed (merge), during the preparation
    (daemon-reload), just before the restart, just after it. The same command again
    finishes the update with all its checks, and restarts the validator once only. R3
    asked the version of the running node, which 0.9.3 does not give: « version
    illisible », at every run."""
    pid = net.pid1()
    code, out = net.update(net.target, ESSAI_COUPURE=point)
    assert code != 0 and "RESULTAT : REUSSI" not in out, out
    assert net.head() == net.target and net.advances()
    if point != "restart-apres":
        assert net.pid1() == pid and "version" not in api(net.rpc[0], "/status")   # 0.9.3 still runs
    code, out = net.update(net.target)
    assert code == 0, out
    if point == "restart-apres":
        assert "RESULTAT : DEJA A JOUR - version 0.9.3.1" in out and "coupee apres la relance" in out
    else:
        assert "reprise : une mise a jour" in out and "le validateur tourne encore : ancienne" in out
        assert "RESULTAT : REUSSI - version 0.9.3.1" in out
    assert net.restarts() == 2                                           # installed once, updated once
    assert api(net.rpc[0], "/status")["version"] == "0.9.3.1" and net.signs_again(1) and net.no_double_vote()


def test_ctrl_c_during_the_preparation_puts_0_9_3_and_its_unit_back(net):
    before = UNIT.read_text()
    pid = net.pid1()
    code, out = net.update(net.target, ESSAI_INT="daemon-reload")
    assert code == 1, out
    assert "interrompu avant la relance ; l'ancienne version est remise" in out
    assert net.head() == OLD and net.pid1() == pid and net.restarts() == 1
    assert UNIT.read_text() == before
    assert not (net.server / ".git" / "regam-maj-en-cours").exists()


# ---- R5 ----------------------------------------------------------------------------------

def test_r5_going_back_is_refused_when_another_validator_stops_first(net):
    """The reference disagrees and, as it is read, validator 3 falls: 40 votes left, 30
    without validator 1. Going back would stop the chain: refused, code 2, the new
    version stays and the chain goes on with it (the coverage of R3, given back)."""
    server = disagreeing_reference(net, on_first_block=lambda: net.kill(3))
    try:
        code, out = net.update(net.essai, REGAM_REFERENCE=f"http://127.0.0.1:{server.server_address[1]}")
    finally:
        server.shutdown()
    assert code == 2, out
    assert "RACINE D ETAT DIFFERENTE" in out and "quorum avant le retour" in out and "RETOUR REFUSE" in out
    assert net.head() == net.essai and net.restarts() == 2              # stopped once, for the update only
    assert net.advances() and net.signs_again(1)


def test_r5_01_a_validator_that_stops_during_the_old_command_refuses_the_return(net):
    """The reference disagrees: back to 0.9.3; the quorum holds at the decision. Then, while
    the command of 0.9.3 prepares (its daemon-reload), validator 3 falls and 4 s pass: the
    new blocks have 30 votes without validator 1. R4 restarted it all the same. The guard
    reads those blocks at the restart request: refused, code 2, nothing restarted, the new
    version and its unit stay, and the chain goes on."""
    server = disagreeing_reference(net)
    try:
        code, out = net.update(net.essai, REGAM_REFERENCE=f"http://127.0.0.1:{server.server_address[1]}",
                               ESSAI_PANNE_RETOUR=str(net.procs[3].pid), ESSAI_ANCIENNE=OLD)
    finally:
        server.shutdown()
    assert "panne d un autre validateur" in (net.state / "journal").read_text()
    assert net.restarts() == 2, out                                      # the update's only
    assert code == 2, out
    assert "quorum avant le retour" in out and "RETOUR REFUSE juste avant la demande de relance" in out
    assert "devenus verifiables depuis la decision" in out and "sans celui-ci, pas de quorum" in out
    assert net.head() == net.essai and "regam-reseau-" in UNIT.read_text()
    assert net.advances() and net.signs_again(1)

