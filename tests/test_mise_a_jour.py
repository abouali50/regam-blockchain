"""The one-command validator update, run against a fake server. Author: Aziz Mernissi.

A throw-away git "origin" holds three versions (a good one, a newer good one, a broken
one); a clone plays the server's /opt/regam; tiny HTTP servers play the validator's local
API (status, role, network identity, committee, who signed each block and which of those
votes the chain counted), the public gateway's, and reference nodes; `systemctl`, the
preparation and the restart command are stubs that record what they were asked. The
restart command writes the version it "started", which the fake validator then announces,
as a real restarted node would; restarting the gateway does the same for the gateway.

The tests named test_d1_... to test_d7_... are the defects found by the independent
review of 17 December 2026 (version 0.9.3.1, commit 493e8f4). The tests named test_r2_...
are the counter-examples of the second review (R2, commit f8207d2, same day): each one
failed with the scripts of f8207d2 and passes with the scripts of this revision. The same
second review is run on five real validators in tests/test_mise_a_jour_reseau.py, and its
quorum case on the real consensus in tests/test_mise_a_jour_quorum.py.
"""
import json
import os
import signal
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent / "deploy"
GIT = ["git", "-c", "user.name=essai", "-c", "user.email=essai@example.org", "-c", "init.defaultBranch=main"]
GENESIS = "ab" * 32
ME = "RGme"
COMMITTEE = {ME: 10, "RGb": 10, "RGc": 10, "RGd": 10, "RGe": 10}
ADDRESS_OF = {"un": ME, "deux": "RGb", "trois": "RGc", "quatre": "RGd", "cinq": "RGe"}


class FakeNode:
    """Answers like a node's local API: /status (the height follows the clock at `rate`
    blocks a second, unless frozen), /peers (its own network identity), /validators,
    /block/<h> with `signers` and `counted_signers`.

    `state` is a folder where the stubs write what happened: the version started
    (`version_file`), how long the replay lasts (down_until), silent_<address> (that
    member signs nothing from the height written), excluded_<address> (set aside),
    validator_down (the validator stops answering), local_bad_block (its blocks lose their
    state root), fail_status (the n-th next /status fails once)."""

    def __init__(self, state, base=1000, root="r", rate=2.0, version_file="running_version"):
        self.frozen = False
        self.down = False
        self.base = base
        self.rate = rate
        self.start = time.time()
        self.node_id = os.urandom(16).hex()
        self.silent = set()              # committee members that never sign
        self.silent_from = {}            # member -> first height it does not sign
        self.excluded = {}               # address -> until epoch
        self.uncounted = set()           # shown in signers, never counted by the chain
        self.counted = True              # False: an older node, without counted_signers
        self.role_off = False            # the process says is_validator=false
        self.omit_status = set()         # fields left out of /status
        self.omit_block = set()          # fields left out of /block/<h>
        self.state, self.version_file, self.root = state, version_file, root
        self.servers = {}
        self.port = self.port_for(ME)

    def port_for(self, address):
        """The API of the validator `address`: one more port on the same node (same chain,
        same committee), whose /status says is_validator for that identity only."""
        if address not in self.servers:
            server = HTTPServer(("127.0.0.1", 0), self.handler(address))
            threading.Thread(target=server.serve_forever, daemon=True).start()
            self.servers[address] = server
        return self.servers[address].server_address[1]

    def handler(self, self_address):
        node, state, version_file = self, self.state, self.version_file
        validator = version_file == "running_version"

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                until = state / "down_until"
                if validator and (node.down or (state / "validator_down").exists()
                                  or (until.exists() and time.time() < float(until.read_text()))):
                    self.send_error(503)
                    return
                countdown = state / f"fail_status_{version_file}"
                if self.path == "/status" and countdown.exists():
                    n = int(countdown.read_text()) - 1
                    if n <= 0:
                        countdown.unlink()
                        self.send_error(503)
                        return
                    countdown.write_text(str(n))
                height = node.height()
                running = state / version_file
                excluded = dict(node.excluded)
                excluded.update({a: 999 for a in COMMITTEE if (state / f"excluded_{a}").exists()})
                if self.path == "/status":
                    body = {"height": height, "genesis_hash": GENESIS, "validators": len(COMMITTEE),
                            "peers": 4, "tokens": False,
                            "is_validator": not node.role_off and self_address in COMMITTEE
                                            and self_address not in excluded,
                            **({"version": running.read_text().strip()} if running.exists() else {})}
                    for field in node.omit_status:
                        body.pop(field, None)
                elif self.path == "/peers":
                    body = {"node_id": node.node_id, "connected": []}
                elif self.path == "/validators":
                    body = {"validators": [{"address": a, "votes": n} for a, n in COMMITTEE.items()
                                           if a not in excluded],
                            "excluded": [{"address": a, "until_epoch": e} for a, e in excluded.items()]}
                elif self.path.startswith("/block/"):
                    h = int(self.path.rsplit("/", 1)[1])
                    if h > height:
                        self.send_error(404)
                        return
                    counted = [a for a in COMMITTEE if a not in excluded and node.signs(a, h, state)]
                    body = {"height": h, "hash": f"b{h}", "state_root": f"{node.root}{h}",
                            "signers": sorted(set(counted) | node.uncounted)}
                    if node.counted:
                        body["counted_signers"] = counted
                    for field in node.omit_block:
                        body.pop(field, None)
                    if validator and (state / "local_bad_block").exists():
                        body.pop("state_root")
                else:
                    self.send_error(404)
                    return
                data = json.dumps(body).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args):
                pass

        return Handler

    def height(self):
        return self.base if self.frozen else self.base + int((time.time() - self.start) * self.rate)

    def signs(self, a, h, state):
        if a in self.silent or h >= self.silent_from.get(a, 1 << 62):
            return False
        mark = state / f"silent_{a}"
        return not (mark.exists() and h >= int(mark.read_text()))

    def stop(self):
        for server in self.servers.values():
            server.shutdown()


UPGRADES = """NEVER = 1 << 62
TABLE = {table!r}


def activation_heights(genesis_hash):
    out = {{"regle_a": NEVER, "regle_b": 205}}
    out.update(TABLE.get(genesis_hash.hex(), {{}}))
    return out
"""


def git(cwd, *args):
    return subprocess.run([*GIT, *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def commit(repo, version, body="", message="version", table=None):
    (repo / "regam").mkdir(exist_ok=True)
    (repo / "regam" / "__init__.py").write_text(f'__version__ = "{version}"\n{body}\n')
    (repo / "regam" / "upgrades.py").write_text(UPGRADES.format(table=table or {}))
    (repo / "deploy").mkdir(exist_ok=True)
    for name in ("mise-a-jour.sh", "mise-a-jour-tous.sh"):
        (repo / "deploy" / name).write_text((SCRIPTS / name).read_text())
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", f"{message} {version}")
    return git(repo, "rev-parse", "HEAD")


SYSTEMCTL = r'''#!/bin/sh
echo "systemctl $*" >> {log}
S={state}
last=""; for a in "$@"; do last="$a"; done
[ -e $S/systemd_broken ] && exit 1
case "$1" in
  show)
    case "$*" in
      *LoadState*)
        case "$last" in
          regam-validator)
            if [ -e $S/no_validator ]; then echo LoadState=not-found; echo UnitFileState=
            elif [ -e $S/disabled_validator ]; then echo LoadState=loaded; echo UnitFileState=disabled
            else echo LoadState=loaded; echo UnitFileState=enabled; fi ;;
          regam-public)
            if [ -e $S/no_public ]; then echo LoadState=not-found; echo UnitFileState=
            else echo LoadState=loaded; echo UnitFileState=enabled; fi ;;
          regam-mineur)
            if [ -e $S/with_miner ]; then echo LoadState=loaded; echo UnitFileState=enabled
            else echo LoadState=not-found; echo UnitFileState=; fi ;;
          *) echo LoadState=not-found ;;
        esac; exit 0 ;;
      *ExecStart*) cat $S/execstart; exit 0 ;;
      *MainPID*)
        if [ "$last" = regam-validator ]; then cat $S/main_pid; else cat $S/pid_$last 2>/dev/null || echo 0; fi
        exit 0 ;;
    esac; exit 1 ;;
  restart)
    [ -e $S/fail_$last ] && exit 1
    python3 -c "import random; print(random.randint(2000, 99999))" > $S/pid_$last
    if [ "$last" = regam-public ]; then
      if [ -e $S/gateway_fixed_version ]; then cp $S/gateway_fixed_version $S/gateway_version
      else python3 -B -c "import regam; print(regam.__version__)" > $S/gateway_version; fi
    fi
    [ -e $S/kill_validator_on_$last ] && touch $S/validator_down
    exit 0 ;;
  is-enabled)
    # for older revisions of the script, which asked this: the same answers as above
    case "$last" in
      regam-validator) [ -e $S/no_validator ] || [ -e $S/disabled_validator ] && exit 1; exit 0 ;;
      regam-public) [ -e $S/no_public ] && exit 1; exit 0 ;;
      regam-mineur) [ -e $S/with_miner ] && exit 0; exit 1 ;;
    esac; exit 1 ;;
  is-active)
    if [ "$last" = regam-validator ]; then
      if [ -e $S/service_down ] || [ -e $S/no_validator ] || [ -e $S/validator_down ]; then exit 3; fi
      exit 0
    fi
    [ -e $S/down_$last ] && exit 3; exit 0 ;;
esac
exit 1
'''

# The restart: records what it started; the started node announces its version (unless
# NO_VERSION), stays silent REPLAY seconds while it reads its chain, and, for the version
# CRASH_VERSION, falls and is started again by systemd (another program); for the version
# SILENT_VERSION, it runs but this validator signs nothing from its restart on; with
# SILENT_OTHER, RGb stops signing when the new version starts; with LOCAL_BAD_BLOCK, the
# new version's blocks lose their state root.
RELANCE = r'''#!/bin/sh
S={state}
echo "relance $(git rev-parse HEAD)" >> {log}
V="$(python3 -B -c "import regam; print(regam.__version__)" 2>/dev/null)"
H="$(python3 -c "import json,urllib.request; print(json.load(urllib.request.urlopen('http://127.0.0.1:$REGAM_RPC_PORT/status'))['height'])" 2>/dev/null || echo 0)"
[ -n "$NO_VERSION" ] || echo "$V" > $S/running_version
[ -z "$REPLAY" ] || python3 -c "import time; print(time.time() + $REPLAY)" > $S/down_until
[ "$V" = "$CRASH_VERSION" ] && (sleep 6; echo 5151 > $S/main_pid) &
[ "$V" = "$CRASH_VERSION" ] || echo 4242 > $S/main_pid
if [ "$V" = "$SILENT_VERSION" ]; then echo "$H" > $S/silent_$REGAM_ADRESSE; else rm -f $S/silent_$REGAM_ADRESSE; fi
if [ -n "$SILENT_OTHER" ] && [ "$V" = "$SILENT_OTHER" ]; then echo "$H" > $S/silent_RGb; fi
if [ -n "$LOCAL_BAD_BLOCK" ] && [ "$V" = "$LOCAL_BAD_BLOCK" ]; then touch $S/local_bad_block; else rm -f $S/local_bad_block; fi
exit ${{RELANCE_CODE:-0}}
'''
PREPARER = r'''#!/bin/sh
echo "preparer $(git rev-parse HEAD)" >> {log}
[ -z "$PREPARE_SLEEP" ] || sleep "$PREPARE_SLEEP"
exit ${{PREPARE_CODE:-0}}
'''


@pytest.fixture
def world(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    git(source, "init", "-q")
    v1 = commit(source, "1.0")
    server = tmp_path / "opt-regam"
    git(tmp_path, "clone", "-q", str(source), str(server))
    v2 = commit(source, "2.0")
    broken = commit(source, "3.0", body="raise RuntimeError('version cassee')")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "journal.txt"
    state = tmp_path / "etat-service"
    state.mkdir()
    data = tmp_path / "donnees-validateur"
    data.mkdir()
    (state / "main_pid").write_text("4242\n")
    (state / "pid_regam-public").write_text("1111\n")
    (state / "execstart").write_text(f"{{ path=/usr/bin/env ; argv[]=/usr/bin/env python3 -m regam node "
                                     f"--home {data} ; ignore_errors=no }}\n")
    for name, text in (("systemctl", SYSTEMCTL), ("relance", RELANCE), ("preparer", PREPARER)):
        (bin_dir / name).write_text(text.format(log=log, state=state))
        (bin_dir / name).chmod(0o755)
    (state / "running_version").write_text("1.0\n")
    (state / "gateway_version").write_text("1.0\n")
    node = FakeNode(state)
    gateway = FakeNode(state, version_file="gateway_version")
    env = dict(os.environ, PATH=f"{bin_dir}:{os.environ['PATH']}", REGAM_ESSAI="1", REGAM_RPC_PORT=str(node.port),
               REGAM_PUBLIC_RPC_PORT=str(gateway.port), REGAM_RELANCE=str(bin_dir / "relance"),
               REGAM_PREPARER=str(bin_dir / "preparer"), REGAM_ATTENTE_API="12", REGAM_ATTENTE_BLOC="12",
               REGAM_ATTENTE_VOTE="20", REGAM_ADRESSE=ME, REGAM_REFERENCE="non", REGAM_PAUSE_SERVICE="1",
               REGAM_GENESE=GENESIS, REGAM_VALIDATOR_DATA=str(data), REGAM_PUBLIC_DATA=str(tmp_path / "public"),
               REGAM_VERROU=str(tmp_path / "verrou"), REGAM_JOURNAL=str(tmp_path / "journal-serveur.log"),
               REGAM_VERROU_LOT=str(tmp_path / "lot.verrou"), REGAM_ATTENTE_REFERENCE="10",
               PYTHONDONTWRITEBYTECODE="1")
    world = type("World", (), dict(source=source, server=server, v1=v1, v2=v2, broken=broken, node=node,
                                   gateway=gateway, env=env, log=log, bin=bin_dir, tmp=tmp_path, state=state,
                                   data=data, references=[]))
    yield world
    for n in [node, gateway, *world.references]:
        n.stop()


def update(world, target, timeout=240, **extra):
    cmd = ["bash", str(world.server / "deploy" / "mise-a-jour.sh"), target]
    env = {**world.env, **extra}
    for k in [k for k, v in env.items() if v is None]:
        del env[k]
    r = subprocess.run(cmd, cwd=world.server, env=env, capture_output=True, text=True, timeout=timeout)
    record("mise-a-jour.sh", r.returncode, r.stdout + r.stderr)
    return r.returncode, r.stdout + r.stderr


def record(script, code, out):
    """With REGAM_JOURNAL_ESSAIS=<file>: one line per run (test, script, exit code, last
    RESULTAT or ARRET line), the before/after evidence of the review document."""
    path = os.environ.get("REGAM_JOURNAL_ESSAIS")
    if path:
        last = [line for line in out.splitlines() if line.startswith(("RESULTAT : ", "ARRET : ", "TOUS LES"))]
        with open(path, "a") as f:
            f.write(json.dumps({"test": os.environ.get("PYTEST_CURRENT_TEST", "").split(" ")[0].split("::")[-1],
                                "script": script, "code": code, "fin": last[-1] if last else ""}) + "\n")


def head(world):
    return git(world.server, "rev-parse", "HEAD")


def journal(world):
    return world.log.read_text() if world.log.exists() else ""


def restarted(world):
    """What was restarted: the validator (relance) and the services."""
    return [line for line in journal(world).splitlines() if line.startswith(("relance", "systemctl restart"))]


def reference(world, **attrs):
    """An independent node of the same network: same chain, same clock, its own identity."""
    ref = FakeNode(world.state, version_file="version_de_reference")
    ref.start = world.node.start
    for k, v in attrs.items():
        setattr(ref, k, v)
    return ref


def side_version(world, version, table, body=""):
    """A version that follows v2 on its own branch (v2 itself is followed by the broken one)."""
    git(world.source, "checkout", "-q", "-b", f"branche-{version}", world.v2)
    made = commit(world.source, version, table=table, body=body)
    git(world.source, "checkout", "-q", "main")
    return made


# ---- the update itself ------------------------------------------------------------------

def test_a_good_version_is_installed_and_the_services_restart(world):
    code, out = update(world, world.v2)
    assert code == 0, out
    assert "RESULTAT : REUSSI - version 2.0" in out
    assert head(world) == world.v2
    assert git(world.server, "rev-parse", "--abbrev-ref", "HEAD") == "main"      # still on its branch
    assert f"relance {world.v2}" in journal(world)
    assert "systemctl restart regam-public" in journal(world)
    assert "systemctl restart regam-mineur" not in journal(world)                # no miner on this server
    assert "passerelle regam-public : version 2.0" in out
    # prepared with the new code, the validator first, the gateway once the validator votes again
    order = journal(world).splitlines()
    assert order.index(f"preparer {world.v2}") < order.index(f"relance {world.v2}")
    assert order.index(f"relance {world.v2}") < order.index("systemctl restart regam-public")
    assert "Controle final du validateur" in out
    assert (world.tmp / "journal-serveur.log").read_text().count("RESULTAT : REUSSI") == 1   # its own journal


def test_nothing_is_restarted_when_already_up_to_date(world):
    code, out = update(world, world.v1)
    assert code == 0, out
    assert "RESULTAT : DEJA A JOUR" in out
    assert restarted(world) == []


def test_a_version_that_does_not_load_is_never_started(world):
    code, out = update(world, world.broken)
    assert code == 1
    assert "ne se charge pas" in out and "RESULTAT : ECHEC" in out
    assert head(world) == world.v1
    assert "relance" not in journal(world)


def test_it_refuses_to_start_when_the_chain_is_not_advancing(world):
    world.node.frozen = True
    code, out = update(world, world.v2)
    assert code == 1
    assert "la chaine n'avance pas" in out and "rien n'a ete change" in out
    assert head(world) == world.v1 and restarted(world) == []


def test_it_goes_back_to_the_old_version_when_the_restart_fails(world):
    code, out = update(world, world.v2, RELANCE_CODE="1")
    assert code != 0
    assert "Retour a l'ancienne version" in out and "RESULTAT : ECHEC" in out
    assert head(world) == world.v1


def test_it_refuses_code_edited_on_the_server_and_unknown_versions(world):
    code, out = update(world, "0123456789abcdef0123456789abcdef01234567")
    assert code == 1 and "version inconnue" in out
    (world.server / "regam" / "__init__.py").write_text('__version__ = "bricole"\n')
    code, out = update(world, world.v2)
    assert code == 1 and "ont ete modifies sur ce serveur" in out
    assert restarted(world) == []


def test_only_a_full_commit_identifier_is_accepted(world):
    for target in (world.v2[:12], "origin/main", ""):
        code, out = update(world, target)
        assert code == 1 and "40 caracteres" in out, out
    assert restarted(world) == [] and head(world) == world.v1


def fleet(world, servers, target, ssh_ok=None, lines=None, expected=None, **extra):
    """Runs the all-servers script; `ssh` is a stub that runs the command on a local clone,
    the validator of each clone having the identity ADDRESS_OF[its host name]."""
    listing = world.tmp / "serveurs.txt"
    for name in {line.split()[1].split("@")[1] for line in (lines or [f"{s} root@{s}" for s in servers])
                 if len(line.split()) == 2} | set(servers):
        clone = world.tmp / f"srv-{name}"
        if not clone.exists():
            git(world.tmp, "clone", "-q", str(world.source), str(clone))
            git(clone, "reset", "-q", "--hard", world.v1)
    listing.write_text("# commentaire\n" + "\n".join(lines or [f"{s} root@{s}" for s in servers]) + "\n")
    ports = {a: world.node.port_for(a) for a in [*ADDRESS_OF.values(), "RGinconnu"]}
    stub = world.bin / "ssh-essai"
    stub.write_text('#!/bin/bash\nhost="${@: -2:1}"; name="${host#*@}"\n'
                    f'case " {" ".join(ssh_ok or servers)} " in *" $name "*) ;; *) echo "connexion refusee" >&2; exit 255;; esac\n'
                    f'cmd="${{@: -1}}"; cmd="${{cmd//\\/opt\\/regam/{world.tmp}/srv-$name}}"\n'
                    f"export REGAM_ADRESSE=\"$(python3 -c 'import json,sys; print(json.loads(sys.argv[1]).get(sys.argv[2], \"RGinconnu\"))' '{json.dumps(ADDRESS_OF)}' \"$name\")\"\n"
                    f"export REGAM_RPC_PORT=\"$(python3 -c 'import json,sys; print(json.loads(sys.argv[1])[sys.argv[2]])' '{json.dumps(ports)}' \"$REGAM_ADRESSE\")\"\n"
                    'bash -c "$cmd"; c=$?\n'
                    'if [ -n "$STUB_EXTRA" ] && [[ "$cmd" == *REGAM_LOT=1* ]] && [[ "$cmd" != *--identite* ]]; then echo "une autre ligne de fin"; fi\n'
                    'exit $c\n')
    stub.chmod(0o755)
    env = {**world.env, "REGAM_SERVEURS": str(listing), "REGAM_SSH": str(stub),
           "REGAM_VALIDATEURS_ATTENDUS": str(expected or len(servers)), **extra}
    # The lot gives its own reference mode (« lot »). An older revision of the lot gives
    # none: its servers would then use their default, the public gateway of the mainnet,
    # never to be reached from the tests. They get an independent node of the test network.
    world.references.append(reference(world))
    env["REGAM_REFERENCE"] = f"http://127.0.0.1:{world.references[-1].port}"
    r = subprocess.run(["bash", str(SCRIPTS / "mise-a-jour-tous.sh")] + ([target] if target else []),
                       cwd=world.tmp, env=env, capture_output=True, text=True, timeout=900)
    record("mise-a-jour-tous.sh", r.returncode, r.stdout + r.stderr)
    return r.returncode, r.stdout + r.stderr


def test_all_servers_get_the_same_version_one_after_the_other(world):
    code, out = fleet(world, ["un", "deux"], world.v2)
    assert code == 0, out
    assert "TOUS LES SERVEURS SONT A JOUR (2 sur 2)" in out
    assert "2 identites distinctes" in out
    assert out.index("1/2  un") < out.index("2/2  deux")
    assert "chaine comparee avec deux : bloc" in out and "chaine comparee avec un : bloc" in out
    assert "comparaison de chaine : par le lot" in out
    for name in ("un", "deux"):
        assert git(world.tmp / f"srv-{name}", "rev-parse", "HEAD") == world.v2


def test_the_first_failure_stops_everything_and_spares_the_next_servers(world):
    """The inventory reads every server first: one that cannot be reached stops the lot
    before any update."""
    code, out = fleet(world, ["un", "deux", "trois"], world.v2, ssh_ok=("un", "trois"))
    assert code == 1
    assert "ARRET : deux" in out and "1/3" not in out
    for name in ("un", "trois"):
        assert git(world.tmp / f"srv-{name}", "rev-parse", "HEAD") == world.v1


def test_a_failure_during_the_updates_stops_the_next_servers(world):
    """Server deux fails after server un was updated: trois is not touched."""
    for name in ("un", "deux", "trois"):
        clone = world.tmp / f"srv-{name}"
        git(world.tmp, "clone", "-q", str(world.source), str(clone))
        git(clone, "reset", "-q", "--hard", world.v1)
    (world.tmp / "srv-deux" / "regam" / "__init__.py").write_text('__version__ = "bricole"\n')
    code, out = fleet(world, ["un", "deux", "trois"], world.v2)
    assert code == 1 and "ARRET : deux" in out and "3/3" not in out, out
    assert git(world.tmp / "srv-un", "rev-parse", "HEAD") == world.v2
    assert git(world.tmp / "srv-trois", "rev-parse", "HEAD") == world.v1


def test_a_missing_server_list_is_created_empty_and_nothing_runs(world):
    listing = world.tmp / "nouveau" / "serveurs.txt"
    r = subprocess.run(["bash", str(SCRIPTS / "mise-a-jour-tous.sh")], cwd=world.tmp, capture_output=True, text=True,
                       env={**world.env, "REGAM_SERVEURS": str(listing)})
    assert r.returncode == 1 and listing.exists()
    assert oct(listing.stat().st_mode & 0o777) == "0o600"


# ---- 17 December 2026: after the first review of 0.9.3.1 (points 3 and 4) -------------

def test_a_long_replay_is_waited_for_and_not_taken_for_a_failure(world):
    """The API stays shut while the chain is read again; the same program runs: wait."""
    code, out = update(world, world.v2, REPLAY="20", REGAM_ATTENTE_API="60")
    assert code == 0, out
    assert "RESULTAT : REUSSI - version 2.0" in out and "Retour" not in out


def test_the_wait_follows_the_height_of_the_chain(world):
    """No fixed 900 s: three times the replay measured in Paris, plus ten minutes."""
    world.node.base = world.gateway.base = 1_000_000
    code, out = update(world, world.v2, REGAM_ATTENTE_API=None)
    assert code == 0, out
    assert "jusqu'a 160 min" in out


def test_a_node_that_falls_during_the_replay_is_a_failure_and_the_old_version_comes_back(world):
    """systemd starting another program while the API is still shut: the node fell."""
    code, out = update(world, world.v2, REPLAY="30", CRASH_VERSION="2.0", REGAM_ATTENTE_API="60")
    assert code == 1, out
    assert "il est tombe" in out and "Retour a l'ancienne version" in out
    assert "le retour ne retire aucune voix" in out and head(world) == world.v1


def test_no_going_back_to_a_version_that_cannot_follow_the_chain(world):
    """The new version applies a rule from block 1100, the chain is near it: going back would
    leave the old version unable to follow the chain. The new one stays, and the script says so."""
    soon = side_version(world, "2.1", {GENESIS: {"regle_a": 1100}})
    code, out = update(world, soon, RELANCE_CODE="1")
    assert code == 2, out
    assert "change la chaine a partir du bloc 1100" in out
    assert "RETOUR IMPOSSIBLE" in out and "Retour a l'ancienne version" not in out
    assert head(world) == soon


def test_going_back_is_still_possible_far_from_the_new_rule(world):
    far = side_version(world, "2.2", {GENESIS: {"regle_a": 10_000_000}})
    code, out = update(world, far, RELANCE_CODE="1")      # the restart fails both ways here
    assert code != 0 and "RETOUR IMPOSSIBLE" not in out, out
    assert "change la chaine a partir du bloc 10000000" in out and "Retour a l'ancienne version" in out
    assert head(world) == world.v1


def test_rules_that_differ_only_far_ahead_or_not_at_all_are_compared_rule_by_rule(world):
    """A rule moved later is a change from its earlier height; an unreadable table: prudence."""
    script = (SCRIPTS / "mise-a-jour.sh").read_text()
    body = script[script.index("divergence() {"):script.index("\nPY\n}", script.index("divergence() {")) + 5]

    def run(a, b):
        r = subprocess.run(["bash", "-c", body + f'\ndivergence "{a}" "{b}"'], capture_output=True, text=True)
        return r.stdout.strip()
    assert run("a=5 b=9", "a=5 b=9") == ""
    assert run("a=5 b=4611686018427387904", "a=5 b=682201") == "682201"
    assert run("a=5 b=700", "a=5 b=900") == "700"
    assert run("a=5", "a=5 c=12") == "12"
    assert run("?", "a=5") == "1"


def test_it_refuses_to_start_when_stopping_this_validator_would_lose_the_quorum(world):
    """Five validators of 10 votes, quorum 34: with one of the others already silent,
    stopping this one leaves 30. Nothing is touched."""
    world.node.silent = {"RGb"}
    code, out = update(world, world.v2)
    assert code == 1, out
    assert "quorum : 34 voix" in out and "sans celui-ci : 30 voix" in out
    assert "n'ont plus le quorum" in out and "rien n'a ete change" in out
    assert head(world) == world.v1 and restarted(world) == []


def test_with_all_the_others_voting_the_quorum_holds(world):
    code, out = update(world, world.v2)
    assert code == 0, out
    assert "sans celui-ci : 40 voix" in out and "[40, 40, 40, 40, 40]" in out
    assert "sa voix est dans 10 des 10 nouveaux blocs" in out and "le validateur suit la chaine et vote" in out
    assert "votes comptes par la chaine" in out


def test_a_validator_that_does_not_vote_again_goes_back_to_the_old_version(world):
    """The height moves, but its voice is in no counted vote since its restart."""
    code, out = update(world, world.v2, SILENT_VERSION="2.0")
    assert code == 1, out
    assert "sa voix n'est que dans 0 des 10 nouveaux blocs" in out and "le validateur ne vote pas" in out
    assert head(world) == world.v1


def test_an_excluded_validator_stops_the_rollout_without_going_back(world):
    """Set aside for a too long absence: the new version runs and follows the chain, but
    it cannot vote before the epoch says so. Code 3: the next server must wait."""
    world.node.excluded = {ME: 999}                 # set aside: no seat, is_validator false
    code, out = update(world, world.v2, REGAM_FORCER="1")
    assert code == 3, out
    assert "mis a l'ecart jusqu'a l'epoque 999" in out and "RESULTAT : ARRET" in out
    assert head(world) == world.v2 and "Retour" not in out


def test_a_restart_that_still_runs_the_old_version_goes_back(world):
    code, out = update(world, world.v2, NO_VERSION="1")
    assert code == 1, out
    assert "ne tourne pas la nouvelle version (il annonce « 1.0 », attendu 2.0)" in out
    assert head(world) == world.v1


def test_the_chain_is_compared_with_a_reference(world):
    same = reference(world)
    other = reference(world, )
    other_root = reference(world, root="autre")
    try:
        code, out = update(world, world.v2, REGAM_REFERENCE=f"http://127.0.0.1:{same.port}")
        assert code == 0, out
        assert "meme empreinte, meme racine d etat" in out and "comparee avec" in out
        git(world.server, "reset", "-q", "--hard", world.v1)
        code, out = update(world, world.v2, REGAM_REFERENCE=f"http://127.0.0.1:{other_root.port}")
        assert code == 1, out
        assert "RACINE D ETAT DIFFERENTE" in out and "pas d'accord avec la reference" in out
        assert head(world) == world.v1
    finally:
        same.stop()
        other.stop()
        other_root.stop()


def test_a_stop_without_going_back_stops_all_the_servers(world):
    """Code 3 on the first server: mise-a-jour-tous.sh touches no other."""
    world.node.excluded = {ME: 999}
    code, out = fleet(world, ["un", "deux"], world.v2)
    assert code == 1 and "ARRET : un" in out and "2/2" not in out, out
    assert git(world.tmp / "srv-deux", "rev-parse", "HEAD") == world.v1


# ---- 17 December 2026: the final review of 0.9.3.1 (R1), defects D1 to D7 -------------

def test_d1_old_signatures_do_not_prove_that_the_validator_votes_again(world):
    """Slow blocks (one every 5 s): right after the restart, the last ten blocks are still
    those signed before it. The validator signs nothing after its restart: the update
    must not end REUSSI on those old signatures."""
    world.node.rate = world.gateway.rate = 0.2
    code, out = update(world, world.v2, SILENT_VERSION="2.0", REGAM_ATTENTE_VOTE="70", REGAM_ATTENTE_BLOC="45",
                       timeout=600)
    assert code != 0 and "RESULTAT : REUSSI" not in out, out
    assert "sa voix n'est que dans 0 des 10 nouveaux blocs" in out and "hauteur de reprise" in out
    assert head(world) == world.v1


def test_d2_a_member_silent_for_the_last_blocks_is_not_counted_as_voting(world):
    """Slow blocks; RGb stopped signing just now. In the last 20 blocks it still signs most:
    by that history it votes. Counted on new blocks, it does not: without this validator
    30 votes, quorum 34. Nothing is touched."""
    world.node.rate = world.gateway.rate = 0.5
    world.node.silent_from["RGb"] = world.node.height()
    code, out = update(world, world.v2, REGAM_ATTENTE_BLOC="40")
    assert code == 1, out
    assert "sans celui-ci : 30 voix" in out and "n'ont plus le quorum" in out
    assert head(world) == world.v1 and restarted(world) == []


def test_d2_a_member_that_stops_after_the_first_check_is_seen_just_before_the_stop(world):
    """RGb votes during the first check, then stops (the new version, when it is loaded,
    plays that: it silences RGb). The second check, right before the stop, sees it: the
    old version stays, nothing is restarted."""
    stop = side_version(world, "2.3", {}, body=f'open({str(world.state / "silent_RGb")!r}, "w").write("0")')
    code, out = update(world, stop)
    assert code == 1, out
    assert out.count("sans celui-ci : 40 voix") == 1 and "sans celui-ci : 30 voix" in out
    assert "juste avant l'arret" in out and "RESULTAT : ECHEC" in out
    assert head(world) == world.v1 and restarted(world) == []


def test_d2_the_quorum_is_checked_again_just_before_the_stop(world):
    """Both checks are made on new blocks, and the second one comes right before the
    restart, after the preparation."""
    code, out = update(world, world.v2)
    assert code == 0, out
    assert out.count("sans celui-ci : 40 voix") == 2 and "juste avant l'arret" in out
    assert out.index("preparation de la relance") < out.index("quorum juste avant l'arret")


def test_d3_already_installed_but_still_set_aside_stays_a_stop(world):
    """First run: excluded, the version installed, code 3. Second run, same version, still
    excluded: not DEJA A JOUR with code 0, but the same stop."""
    world.node.excluded = {ME: 999}
    code, out = update(world, world.v2, REGAM_FORCER="1")
    assert code == 3, out
    code, out = update(world, world.v2)
    assert code == 3, out
    assert "mis a l'ecart jusqu'a l'epoque 999" in out and "RESULTAT : ARRET" in out
    assert restarted(world).count(f"relance {world.v2}") == 1               # nothing restarted the second time


def test_d3_already_installed_checks_the_running_version_and_the_votes(world):
    code, out = update(world, world.v1, NO_VERSION="1")
    assert code == 0, out
    assert "version chargee : 1.0" in out                                    # the version, asserted
    (world.state / "running_version").write_text("0.9\n")                    # an older program still runs
    code, out = update(world, world.v1)
    assert code == 1 and "annonce « 0.9 »" in out, out
    (world.state / "running_version").write_text("1.0\n")
    (world.state / f"silent_{ME}").write_text("0")                           # it signs nothing any more
    code, out = update(world, world.v1)
    assert code == 1 and "ne vote pas" in out and "DEJA A JOUR - " not in out, out


def test_d4_a_validator_whose_identity_cannot_be_read_is_not_updated(world):
    code, out = update(world, world.v2, REGAM_ADRESSE=None)                  # no key.json in its folder
    assert code == 1, out
    assert "identite du validateur illisible" in out and "rien n'a ete change" in out
    assert head(world) == world.v1 and restarted(world) == []


def test_d4_an_identity_outside_the_committee_is_not_updated(world):
    code, out = update(world, world.v2, REGAM_ADRESSE="RGinconnu")
    assert code == 1, out
    assert "n'est pas au comite" in out and "rien n'a ete change" in out
    assert head(world) == world.v1 and restarted(world) == []


def test_d4_a_machine_without_a_validator_is_named_and_left_alone(world):
    (world.state / "no_validator").write_text("")
    code, out = update(world, world.v2)
    assert code == 1, out
    assert "pas de validateur" in out and "passerelle observatrice" in out
    assert head(world) == world.v1 and restarted(world) == []


def test_d5_a_version_that_does_not_exist_on_the_servers_is_no_global_success(world):
    missing = "0123456789abcdef0123456789abcdef01234567"
    code, out = fleet(world, ["un", "deux"], missing)
    assert code == 1, out
    assert "TOUS LES SERVEURS SONT A JOUR" not in out
    assert "indisponible" in out and "ARRET : un" in out and "2/2" not in out
    for name in ("un", "deux"):
        assert git(world.tmp / f"srv-{name}", "rev-parse", "HEAD") == world.v1


def test_d5_a_short_or_malformed_version_is_refused_before_any_server(world):
    code, out = fleet(world, ["un"], world.v2[:12], expected=2)
    assert code == 1 and "40 caracteres" in out and "1/1" not in out, out


def test_d6_a_gateway_that_does_not_restart_is_reported_and_stops_the_rollout(world):
    (world.state / "fail_regam-public").write_text("")
    code, out = update(world, world.v2)
    assert code == 4, out
    assert "regam-public ne redemarre pas" in out and "RESULTAT : ARRET" in out
    assert head(world) == world.v2 and "Retour" not in out                   # the healthy validator is kept


def test_d6_a_gateway_that_announces_another_version_is_reported(world):
    (world.state / "gateway_fixed_version").write_text("1.0\n")
    code, out = update(world, world.v2)
    assert code == 4, out
    assert "regam-public annonce la version « 1.0 », attendu 2.0" in out


def test_d6_a_miner_that_is_not_active_is_reported(world):
    (world.state / "with_miner").write_text("")
    (world.state / "down_regam-mineur").write_text("")
    code, out = update(world, world.v2)
    assert code == 4, out
    assert "systemctl restart regam-mineur" in journal(world) and "regam-mineur ne tourne pas" in out


def test_d7_a_local_error_is_not_taken_for_a_missing_reference(world):
    """The reference answers well; this node, once restarted, answers its blocks without a
    state root: an error of this node, not of the reference. Back to the old version."""
    good = reference(world)
    try:
        code, out = update(world, world.v2, REGAM_REFERENCE=f"http://127.0.0.1:{good.port}", LOCAL_BAD_BLOCK="2.0")
        assert code == 1 and "RESULTAT : REUSSI" not in out, out
        assert "erreur locale" in out and "injoignable" not in out
        assert head(world) == world.v1
    finally:
        good.stop()


def test_d7_no_reference_reached_is_said_and_is_no_success(world):
    code, out = update(world, world.v2, REGAM_REFERENCE="http://127.0.0.1:9")
    assert code == 5, out
    assert "comparaison non realisee" in out and "RESULTAT : ARRET" in out
    assert head(world) == world.v2 and "Retour" not in out


def test_d7_a_second_reference_is_used_when_the_first_does_not_answer(world):
    good = reference(world)
    try:
        code, out = update(world, world.v2, REGAM_REFERENCE=f"http://127.0.0.1:9 http://127.0.0.1:{good.port}")
        assert code == 0, out
        assert "http://127.0.0.1:9 : independance non demontree" in out
        assert f"comparee avec http://127.0.0.1:{good.port}" in out
    finally:
        good.stop()


# ---- 17 December 2026: the second review (R2, f8207d2), its counter-examples ----------
# replay.py, scenarios_http.py and observations.py of the review, made into tests.

def test_r2_noheight_an_unreadable_height_never_becomes_a_restart_height_of_zero(world):
    """replay.py « noheight »: the first height read after the restart works, the second
    fails (HTTP 503). R2 took the failure for 0 and counted ten old blocks: REUSSI for a
    validator that signs nothing after its restart."""
    relance = world.bin / "relance"
    relance.write_text(relance.read_text().replace(
        'exit ${RELANCE_CODE:-0}',
        f'[ "$V" = 2.0 ] && echo 2 > {world.state}/fail_status_running_version\nexit ${{RELANCE_CODE:-0}}'))
    code, out = update(world, world.v2, SILENT_VERSION="2.0")
    assert code != 0 and "RESULTAT : REUSSI" not in out, out
    assert "hauteur de reprise 0" not in out and "sa voix n'est que dans 0 des 10 nouveaux blocs" in out
    assert head(world) == world.v1


def test_r2_noheight_again_already_installed_with_an_unreadable_height(world):
    """replay.py « noheight_again » and scenarios_http « transient »: the same failed read
    on the « already installed » path, with a validator that signs nothing."""
    (world.state / f"silent_{ME}").write_text("0")
    (world.state / "fail_status_running_version").write_text("3")
    code, out = update(world, world.v1)
    assert code == 1 and "DEJA A JOUR - " not in out, out
    assert "hauteur de reprise 0" not in out and "ne vote pas" in out


def test_r2_frozen_a_frozen_gateway_is_no_success_on_the_already_installed_path(world):
    """replay.py « frozen » and scenarios_http « gateway »: right version, right genesis,
    but its chain does not move. R2 said DEJA A JOUR (code 0) and the lot went on."""
    world.gateway.frozen = True
    code, out = update(world, world.v1)
    assert code == 4, out
    assert "la chaine n'avance pas chez elle" in out and "DEJA A JOUR - " not in out


def test_r2_gateway_a_frozen_gateway_stops_the_lot(world):
    world.gateway.frozen = True
    code, out = fleet(world, ["un", "deux"], world.v1)
    assert code == 1 and "ARRET : un" in out and "TOUS LES SERVEURS" not in out, out


def test_r2_lost_the_validator_that_falls_after_the_gateway_restart_is_no_success(world):
    """replay.py « lost » and observations « late_down »: the validator stops answering
    while the gateway is restarted. R2 printed « hauteur 1000 -> 0 » and REUSSI."""
    (world.state / "kill_validator_on_regam-public").write_text("")
    code, out = update(world, world.v2)
    assert code == 2, out
    assert "controle final" in out and "RESULTAT : REUSSI" not in out


def test_r2_miner_a_miner_waiting_after_a_code_5_is_restarted_on_the_next_run(world):
    """replay.py « miner »: code 5 (no reference), then the same command once a reference
    answers. R2 left the miner on the old program (0 restarts)."""
    (world.state / "with_miner").write_text("")
    code, out = update(world, world.v2, REGAM_REFERENCE="http://127.0.0.1:9")
    assert code == 5, out
    assert journal(world).count("systemctl restart regam-mineur") == 0
    good = reference(world)
    try:
        code, out = update(world, world.v2, REGAM_REFERENCE=f"http://127.0.0.1:{good.port}")
    finally:
        good.stop()
    assert code == 0, out
    assert "regam-mineur attend sa relance" in out and "regam-public attend sa relance" in out
    assert journal(world).count("systemctl restart regam-mineur") == 1
    assert journal(world).count("systemctl restart regam-public") == 1


def test_r2_stale_a_reference_far_behind_validates_nothing(world):
    """replay.py « stale »: a reference at height 3 against 101. R2 compared block 1 and
    said « d'accord ». A reference more than 30 blocks behind is not used."""
    old = reference(world, base=world.node.height() - 500, frozen=True)
    try:
        code, out = update(world, world.v1, REGAM_REFERENCE=f"http://127.0.0.1:{old.port}",
                           REGAM_ATTENTE_BLOC="12")
    finally:
        old.stop()
    assert code == 5, out
    assert "perimee, inutilisable" in out and "DEJA A JOUR - " not in out


def test_r2_malformed_an_incomplete_reference_is_skipped_for_the_next_one(world):
    """replay.py « malformed » and observations « bad_ref »: a reference without height,
    another without state root, then a good one. R2 crashed on KeyError and went back."""
    no_height = reference(world, omit_status={"height"})
    no_root = reference(world, omit_block={"state_root"})
    good = reference(world)
    try:
        refs = " ".join(f"http://127.0.0.1:{n.port}" for n in (no_height, no_root, good))
        code, out = update(world, world.v2, REGAM_REFERENCE=refs)
    finally:
        for n in (no_height, no_root, good):
            n.stop()
    assert code == 0, out
    assert "reponse incomplete" in out and "illisible ou incomplet chez elle" in out
    assert f"comparee avec http://127.0.0.1:{good.port}" in out and "Retour" not in out


def test_r2_a_reference_on_this_machine_is_not_independent(world):
    """The default reference can be the gateway of this very server: not independent."""
    code, out = update(world, world.v2, REGAM_REFERENCE=f"http://127.0.0.1:{world.gateway.port}")
    assert code == 5, out
    assert "c'est un noeud de cette machine" in out


def test_r2_duplicate_two_names_for_one_machine_are_refused_before_any_update(world):
    """replay.py « duplicate »: five names, four machines. R2 updated 5 sur 5."""
    lines = ["un root@un", "deux root@deux", "trois admin@un"]
    code, out = fleet(world, ["un", "deux", "trois"], world.v2, lines=lines, ssh_ok=("un", "deux"))
    assert code == 1, out
    assert "meme identite que un" in out and "1/3" not in out
    assert git(world.tmp / "srv-un", "rev-parse", "HEAD") == world.v1


def test_r2_duplicate_the_same_destination_twice_is_refused(world):
    code, out = fleet(world, ["un", "deux"], world.v2, lines=["un root@un", "deux ROOT@UN"])
    assert code == 1 and "est deja celle de un" in out, out


def test_r2_short_an_incomplete_line_is_refused(world):
    """replay.py « short »: a fifth line without destination. R2 updated 4 sur 4."""
    code, out = fleet(world, ["un", "deux"], world.v2, lines=["un root@un", "deux root@deux", "trois"], expected=3)
    assert code == 1 and "exactement un nom et une destination" in out, out
    code, out = fleet(world, ["un", "deux"], world.v2, lines=["un root@un", "deux root@deux"], expected=3)
    assert code == 1 and "3 validateurs attendus" in out, out


def test_r2_extra_a_line_after_the_result_is_no_success(world):
    """replay.py « extra »: text after the RESULTAT line. R2 accepted it."""
    code, out = fleet(world, ["un", "deux"], world.v2, STUB_EXTRA="1")
    assert code == 1 and "n'est pas la derniere" in out and "TOUS LES SERVEURS" not in out, out


def test_r2_epoch_an_identity_that_leaves_the_committee_before_the_stop_is_not_restarted(world):
    """observations « epoch »: this validator leaves the committee between the two checks
    (the new version, when loaded, plays that). R2 restarted it, then said code 3."""
    gone = side_version(world, "2.4", {}, body=f'open({str(world.state / f"excluded_{ME}")!r}, "w").write("1")')
    code, out = update(world, gone)
    assert code == 1, out
    assert "n'est plus au comite depuis le debut" in out and restarted(world) == [] and head(world) == world.v1


def test_r2_is_validator_a_process_that_does_not_validate_is_no_success(world):
    """observations « is_validator »: the key names a member, the process answers
    is_validator=false. R2 said DEJA A JOUR."""
    world.node.role_off = True
    code, out = update(world, world.v1)
    assert code == 1, out
    assert "is_validator=false" in out and "DEJA A JOUR - " not in out


def test_r2_rollback_going_back_checks_the_quorum_first(world):
    """observations « rollback »: RGb goes silent while the new version is checked, then the
    reference disagrees. R2 stopped the validator a second time without looking: 30 votes
    of 50. The quorum is checked before going back; it does not hold: the new version stays."""
    other_root = reference(world, root="autre")
    try:
        code, out = update(world, world.v2, REGAM_REFERENCE=f"http://127.0.0.1:{other_root.port}",
                           SILENT_OTHER="2.0")
    finally:
        other_root.stop()
    assert code == 2, out
    assert "RACINE D ETAT DIFFERENTE" in out and "quorum avant le retour" in out and "RETOUR REFUSE" in out
    assert restarted(world) == [f"relance {world.v2}"] and head(world) == world.v2


def test_r2_rollback_with_the_quorum_held_going_back_proceeds(world):
    other_root = reference(world, root="autre")
    try:
        code, out = update(world, world.v2, REGAM_REFERENCE=f"http://127.0.0.1:{other_root.port}")
    finally:
        other_root.stop()
    assert code == 1, out
    assert "quorum avant le retour" in out and "Retour a l'ancienne version" in out
    assert restarted(world) == [f"relance {world.v2}", f"relance {world.v1}"] and head(world) == world.v1


def test_r2_a_forged_vote_shown_in_signers_is_never_counted(world):
    """« Vérifier les votes réellement validés »: RGb is silent, but a stored certificate
    shows it among the signers. The counted votes say the truth: 30, refused."""
    world.node.silent = {"RGb"}
    world.node.uncounted = {"RGb"}
    code, out = update(world, world.v2)
    assert code == 1 and "sans celui-ci : 30 voix" in out, out


def test_r2_an_older_node_without_counted_votes_is_said(world):
    world.node.counted = False
    code, out = update(world, world.v2)
    assert code == 0, out
    assert "ATTENTION : votes lus dans le certificat brut" in out


def test_r2_test_overrides_are_ignored_outside_tests(world):
    """observations: REGAM_ADRESSE replaced the key even outside the tests. Outside them
    (REGAM_ESSAI unset), the key is read: here there is none."""
    if os.geteuid() != 0:
        pytest.skip("the script asks for root outside the tests")
    code, out = update(world, world.v2, REGAM_ESSAI=None)
    assert code == 1 and "identite du validateur illisible" in out, out
    assert restarted(world) == [] and head(world) == world.v1


def test_r2_the_service_must_use_the_key_read_here(world):
    (world.state / "execstart").write_text("{ argv[]=/usr/bin/env python3 -m regam node --home /ailleurs ; }\n")
    code, out = update(world, world.v2)
    assert code == 1 and "n'utilise pas le dossier" in out, out
    assert restarted(world) == []


def test_r2_a_systemd_that_cannot_be_read_is_not_an_absent_unit(world):
    (world.state / "systemd_broken").write_text("")
    code, out = update(world, world.v2)
    assert code == 1 and "lecture de systemd impossible" in out and "pas de validateur" not in out, out


def test_r2_a_disabled_validator_unit_is_named(world):
    (world.state / "disabled_validator").write_text("")
    code, out = update(world, world.v2)
    assert code == 1 and "est desactivee" in out, out


def test_r2_bypass_options_are_refused_in_a_lot(world):
    code, out = update(world, world.v2, REGAM_LOT="1", REGAM_FORCER="1")
    assert code == 1 and "interdit dans une mise a jour du lot" in out
    code, out = update(world, world.v2, REGAM_LOT="1", REGAM_REFERENCE="non")
    assert code == 1 and "interdit dans une mise a jour du lot" in out
    code, out = update(world, world.v2, REGAM_REFERENCE="lot")
    assert code == 1 and "ne sert qu'a mise-a-jour-tous.sh" in out
    (world.tmp / "l.txt").write_text("un root@un\ndeux root@deux\n")
    r = subprocess.run(["bash", str(SCRIPTS / "mise-a-jour-tous.sh"), world.v2], cwd=world.tmp, capture_output=True,
                       text=True, env={**world.env, "REGAM_FORCER": "1", "REGAM_SERVEURS": str(world.tmp / "l.txt"),
                                       "REGAM_VALIDATEURS_ATTENDUS": "2"})
    assert r.returncode == 1 and "REGAM_FORCER est interdit pour un lot" in r.stderr


def test_r2_a_wrong_genesis_is_refused_before_anything(world):
    code, out = update(world, world.v2, REGAM_GENESE="cd" * 32)
    assert code == 1 and "n'est pas sur la genese attendue" in out, out
    assert restarted(world) == []


def test_r2_one_update_at_a_time_on_a_machine(world):
    holder = subprocess.Popen(["flock", str(world.tmp / "verrou"), "sleep", "20"])
    try:
        time.sleep(1)
        code, out = update(world, world.v2)
    finally:
        holder.kill()
    assert code == 1 and "une autre mise a jour tourne deja" in out, out


def test_r2_one_lot_at_a_time_on_a_computer(world):
    (world.tmp / "lot.verrou").mkdir()
    code, out = fleet(world, ["un", "deux"], world.v2)
    assert code == 1 and "un autre lot tourne deja" in out, out


# ---- interruptions and resumption ------------------------------------------------------

def start(world, target, **extra):
    env = {**world.env, **extra}
    return subprocess.Popen(["bash", str(world.server / "deploy" / "mise-a-jour.sh"), target], cwd=world.server,
                            env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)


def wait_for(path, text, timeout=60):
    end = time.time() + timeout
    while time.time() < end:
        if path.exists() and text in path.read_text():
            return
        time.sleep(0.2)
    raise AssertionError(f"{text!r} jamais vu dans {path}")


def test_an_interruption_before_the_restart_puts_the_old_version_back(world):
    proc = start(world, world.v2, PREPARE_SLEEP="4")
    wait_for(world.log, f"preparer {world.v2}")
    proc.send_signal(signal.SIGTERM)
    out, _ = proc.communicate(timeout=120)
    assert proc.returncode == 1, out
    assert "interrompu avant la relance" in out and head(world) == world.v1 and restarted(world) == []
    assert not (world.server / ".git" / "regam-maj-en-cours").exists()


def test_an_update_killed_before_the_restart_resumes_on_the_next_run(world):
    """SIGKILL (no trap runs) after the code was installed, before the restart: the next
    run sees it and finishes the update, with all its checks."""
    proc = start(world, world.v2, PREPARE_SLEEP="30")
    wait_for(world.log, f"preparer {world.v2}")
    proc.kill()
    proc.wait()
    subprocess.run(["pkill", "-f", "sleep 30"], check=False)
    assert head(world) == world.v2 and (world.server / ".git" / "regam-maj-en-cours").exists()
    code, out = update(world, world.v2)
    assert code == 0, out
    assert "reprise : une mise a jour" in out and "RESULTAT : REUSSI - version 2.0" in out
    assert "quorum juste avant l'arret" in out and restarted(world).count(f"relance {world.v2}") == 1
    assert not (world.server / ".git" / "regam-maj-en-cours").exists()


def test_a_lost_connection_does_not_stop_an_update_half_way(world):
    """SIGHUP and a closed output (an SSH connection that drops) during the update: the
    script goes on to the end, its journal on the server says the result."""
    proc = start(world, world.v2)
    wait_for(world.tmp / "journal-serveur.log", "== 4/7")
    proc.stdout.close()
    proc.send_signal(signal.SIGHUP)
    proc.wait(timeout=240)
    text = (world.tmp / "journal-serveur.log").read_text()
    assert "RESULTAT : REUSSI - version 2.0" in text, text[-2000:]
    assert proc.returncode == 0 and head(world) == world.v2
