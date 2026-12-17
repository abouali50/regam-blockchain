"""The one-command validator update, run against a fake server. Author: Aziz Mernissi.

A throw-away git "origin" holds three versions (a good one, a newer good one, a broken
one); a clone plays the server's /opt/regam; two tiny HTTP servers play the validator's
local API (status, committee, who signed each block) and the public gateway's; `systemctl`
and the restart command are stubs that record what they were asked. The restart command
writes the version it "started", which the fake validator then announces, as a real
restarted node would; restarting the gateway does the same for the gateway.

The tests named test_d1_... to test_d7_... are the defects found by the independent review
of 17 December 2026 (version 0.9.3.1, commit 493e8f4): each one failed with the scripts of
that commit, and passes with the corrected ones (docs/MISE-A-JOUR.md).
"""
import json
import os
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent / "deploy"
GIT = ["git", "-c", "user.name=essai", "-c", "user.email=essai@example.org", "-c", "init.defaultBranch=main"]
ME = "RGme"
COMMITTEE = {ME: 10, "RGb": 10, "RGc": 10, "RGd": 10, "RGe": 10}


class FakeNode:
    """Answers like a node's local API: /status (the height follows the clock at `rate`
    blocks a second, unless frozen), /validators, /block/<h> with its signers.

    `state` is a folder where the fake restart command writes what was started: the
    version (`version_file`) and how long the replay lasts (down_until). A file
    silent_<address> holding a height: that member signs nothing from that height on (the
    restart writes it for this validator; a version under test can write it for another
    member). `silent_from` does the same, in memory. `local_error_older_than`: /block/<h> answers 500 for blocks
    that many blocks below the tip (an error of this node, not of a reference)."""

    def __init__(self, state, base=1000, root="r", rate=2.0, version_file="running_version"):
        self.frozen = False
        self.down = False
        self.base = base
        self.rate = rate
        self.start = time.time()
        self.silent = set()              # committee members that never sign
        self.silent_from = {}            # member -> first height it does not sign
        self.excluded = {}               # address -> until epoch
        self.local_error_older_than = None
        node = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                until = state / "down_until"
                if version_file == "running_version" and (
                        node.down or (until.exists() and time.time() < float(until.read_text()))):
                    self.send_error(503)
                    return
                height = node.height()
                running = state / version_file
                if self.path == "/status":
                    body = {"height": height, "genesis_hash": "ab" * 32, "validators": len(COMMITTEE),
                            "peers": 4, "tokens": False,
                            **({"version": running.read_text().strip()} if running.exists() else {})}
                elif self.path == "/validators":
                    body = {"validators": [{"address": a, "votes": n} for a, n in COMMITTEE.items()
                                           if a not in node.excluded],
                            "excluded": [{"address": a, "until_epoch": e} for a, e in node.excluded.items()]}
                elif self.path.startswith("/block/"):
                    h = int(self.path.rsplit("/", 1)[1])
                    if h > height:
                        self.send_error(404)
                        return
                    if node.local_error_older_than is not None and h < height - node.local_error_older_than:
                        self.send_error(500)
                        return
                    body = {"height": h, "hash": f"b{h}", "state_root": f"{root}{h}",
                            "signers": [a for a in COMMITTEE if node.signs(a, h, state)]}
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

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def height(self):
        return self.base if self.frozen else self.base + int((time.time() - self.start) * self.rate)

    def signs(self, a, h, state):
        if a in self.silent or a in self.excluded or h >= self.silent_from.get(a, 1 << 62):
            return False
        mark = state / f"silent_{a}"
        return not (mark.exists() and h >= int(mark.read_text()))

    def stop(self):
        self.server.shutdown()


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
    (state / "main_pid").write_text("4242\n")
    # systemctl: the validator and the gateway are installed (the miner only with
    # state/with_miner); a restart of the gateway starts the version of the code in
    # place, unless state/fail_<service>; state/down_<service>: the service is not active.
    (bin_dir / "systemctl").write_text(
        f'#!/bin/sh\necho "systemctl $*" >> {log}\n'
        'last=""; for a in "$@"; do last="$a"; done\n'
        'case "$1" in\n'
        '  is-enabled)\n'
        f'    case "$last" in regam-validator) [ -e {state}/no_validator ] && exit 1; exit 0;;\n'
        f'      regam-public) [ -e {state}/no_public ] && exit 1; exit 0;;\n'
        f'      regam-mineur) [ -e {state}/with_miner ] && exit 0; exit 1;; esac; exit 1;;\n'
        '  restart)\n'
        f'    [ -e {state}/fail_$last ] && exit 1\n'
        f'    [ "$last" = regam-public ] && python3 -c "import regam; print(regam.__version__)" > {state}/gateway_version\n'
        '    exit 0;;\n'
        '  is-active)\n'
        f'    [ "$last" = regam-validator ] && {{ [ -e {state}/service_down ] || [ -e {state}/no_validator ] && exit 3; exit 0; }}\n'
        f'    [ -e {state}/down_$last ] && exit 3; exit 0;;\n'
        '  show)\n'
        f'    [ "$last" = regam-validator ] && {{ cat {state}/main_pid; exit 0; }}\n'
        '    echo 1111; exit 0;;\n'
        'esac\nexit 1\n')
    # The restart: records what it started; the started node announces its version
    # (unless NO_VERSION), stays silent REPLAY seconds while it reads its chain, and, for
    # the version CRASH_VERSION, falls and is started again by systemd (another program);
    # for the version SILENT_VERSION, it runs but signs nothing from its restart on.
    (bin_dir / "relance").write_text(
        f'#!/bin/sh\necho "relance $(git rev-parse HEAD)" >> {log}\n'
        'V="$(python3 -c "import regam; print(regam.__version__)" 2>/dev/null)"\n'
        f'[ -n "$NO_VERSION" ] || echo "$V" > {state}/running_version\n'
        f'[ -z "$REPLAY" ] || python3 -c "import time; print(time.time() + $REPLAY)" > {state}/down_until\n'
        f'[ "$V" = "$CRASH_VERSION" ] && (sleep 6; echo 5151 > {state}/main_pid) &\n'
        f'[ "$V" = "$CRASH_VERSION" ] || echo 4242 > {state}/main_pid\n'
        f'if [ "$V" = "$SILENT_VERSION" ]; then python3 -c "import json,urllib.request; '
        f'print(json.load(urllib.request.urlopen(\'http://127.0.0.1:$REGAM_RPC_PORT/status\'))[\'height\'])" '
        f'> {state}/silent_{ME}; else rm -f {state}/silent_{ME}; fi\n'
        'exit ${RELANCE_CODE:-0}\n')
    for f in bin_dir.iterdir():
        f.chmod(0o755)
    (state / "running_version").write_text("1.0\n")
    (state / "gateway_version").write_text("1.0\n")
    node = FakeNode(state)
    gateway = FakeNode(state, version_file="gateway_version")
    env = dict(os.environ, PATH=f"{bin_dir}:{os.environ['PATH']}", REGAM_ESSAI="1", REGAM_RPC_PORT=str(node.port),
               REGAM_PUBLIC_RPC_PORT=str(gateway.port), REGAM_RELANCE=str(bin_dir / "relance"),
               REGAM_ATTENTE_API="12", REGAM_ATTENTE_BLOC="12", REGAM_ATTENTE_VOTE="20", REGAM_ADRESSE=ME,
               REGAM_REFERENCE="non", REGAM_PAUSE_SERVICE="1")
    yield type("World", (), dict(source=source, server=server, v1=v1, v2=v2, broken=broken, node=node,
                                 gateway=gateway, env=env, log=log, bin=bin_dir, tmp=tmp_path, state=state))
    node.stop()
    gateway.stop()


def record(script, code, out):
    """With REGAM_JOURNAL_ESSAIS=<file>: one line per run (test, script, exit code, last
    RESULTAT or ARRET line), the before/after evidence of the review document."""
    path = os.environ.get("REGAM_JOURNAL_ESSAIS")
    if path:
        last = [line for line in out.splitlines() if line.startswith(("RESULTAT : ", "ARRET : ", "TOUS LES"))]
        with open(path, "a") as f:
            f.write(json.dumps({"test": os.environ.get("PYTEST_CURRENT_TEST", "").split(" ")[0].split("::")[-1],
                                "script": script, "code": code, "fin": last[-1] if last else ""}) + "\n")


def update(world, target=None, timeout=180, **extra):
    cmd = ["bash", str(world.server / "deploy" / "mise-a-jour.sh")] + ([target] if target else [])
    env = {**world.env, **extra}
    for k in [k for k, v in env.items() if v is None]:
        del env[k]
    r = subprocess.run(cmd, cwd=world.server, env=env, capture_output=True, text=True, timeout=timeout)
    record("mise-a-jour.sh", r.returncode, r.stdout + r.stderr)
    return r.returncode, r.stdout + r.stderr


def head(world):
    return git(world.server, "rev-parse", "HEAD")


def journal(world):
    return world.log.read_text() if world.log.exists() else ""


def restarted(world):
    """What was restarted: the validator (relance) and the services."""
    return [line for line in journal(world).splitlines() if line.startswith(("relance", "systemctl restart"))]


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
    # the validator first, the gateway once the validator votes again
    order = restarted(world)
    assert order.index(f"relance {world.v2}") < order.index("systemctl restart regam-public")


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


def fleet(world, servers, target, ssh_ok=("un", "deux", "trois")):
    """Runs the all-servers script; `ssh` is a stub that runs the command on a local clone."""
    listing = world.tmp / "serveurs.txt"
    lines = []
    for name in servers:
        clone = world.tmp / f"srv-{name}"
        if not clone.exists():
            git(world.tmp, "clone", "-q", str(world.source), str(clone))
            git(clone, "reset", "-q", "--hard", world.v1)
        lines.append(f"{name} root@{name}")
    listing.write_text("# commentaire\n" + "\n".join(lines) + "\n")
    stub = world.bin / "ssh-essai"
    stub.write_text('#!/bin/bash\nhost="${@: -2:1}"; name="${host#root@}"\n'
                    f'case " {" ".join(ssh_ok)} " in *" $name "*) ;; *) echo "connexion refusee" >&2; exit 255;; esac\n'
                    f'cmd="${{@: -1}}"; cmd="${{cmd//\\/opt\\/regam/{world.tmp}/srv-$name}}"\nexec bash -c "$cmd"\n')
    stub.chmod(0o755)
    env = {**world.env, "REGAM_SERVEURS": str(listing), "REGAM_SSH": str(stub), "REGAM_DEPOT": str(world.source)}
    r = subprocess.run(["bash", str(SCRIPTS / "mise-a-jour-tous.sh")] + ([target] if target else []),
                       cwd=world.tmp, env=env, capture_output=True, text=True, timeout=600)
    record("mise-a-jour-tous.sh", r.returncode, r.stdout + r.stderr)
    return r.returncode, r.stdout + r.stderr


def test_all_servers_get_the_same_version_one_after_the_other(world):
    code, out = fleet(world, ["un", "deux"], world.v2)
    assert code == 0, out
    assert "TOUS LES SERVEURS SONT A JOUR (2 sur 2)" in out
    assert out.index("1/2  un") < out.index("2/2  deux")
    for name in ("un", "deux"):
        assert git(world.tmp / f"srv-{name}", "rev-parse", "HEAD") == world.v2


def test_the_first_failure_stops_everything_and_spares_the_next_servers(world):
    code, out = fleet(world, ["un", "deux", "trois"], world.v2, ssh_ok=("un", "trois"))
    assert code == 1
    assert "ARRET : deux" in out and "3/3" not in out
    assert git(world.tmp / "srv-un", "rev-parse", "HEAD") == world.v2
    assert git(world.tmp / "srv-trois", "rev-parse", "HEAD") == world.v1


def test_a_missing_server_list_is_created_empty_and_nothing_runs(world):
    listing = world.tmp / "nouveau" / "serveurs.txt"
    r = subprocess.run(["bash", str(SCRIPTS / "mise-a-jour-tous.sh")], cwd=world.tmp, capture_output=True, text=True,
                       env={**world.env, "REGAM_SERVEURS": str(listing), "REGAM_DEPOT": str(world.source)})
    assert r.returncode == 1 and listing.exists()
    assert oct(listing.stat().st_mode & 0o777) == "0o600"


# ---- 17 December 2026: after the first review of 0.9.3.1 (points 3 and 4) -------------

def side_version(world, version, table):
    """A version that follows v2 on its own branch (v2 itself is followed by the broken one)."""
    git(world.source, "checkout", "-q", "-b", f"branche-{version}", world.v2)
    made = commit(world.source, version, table=table)
    git(world.source, "checkout", "-q", "main")
    return made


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
    assert "l'ancienne version" in out and head(world) == world.v1


def test_no_going_back_to_a_version_that_cannot_follow_the_chain(world):
    """The new version applies a rule from block 1100, the chain is near it: going back would
    leave the old version unable to follow the chain. The new one stays, and the script says so."""
    soon = side_version(world, "2.1", {"ab" * 32: {"regle_a": 1100}})
    code, out = update(world, soon, RELANCE_CODE="1")
    assert code == 2, out
    assert "change la chaine a partir du bloc 1100" in out
    assert "RETOUR IMPOSSIBLE" in out and "Retour a l'ancienne version" not in out
    assert head(world) == soon


def test_going_back_is_still_possible_far_from_the_new_rule(world):
    far = side_version(world, "2.2", {"ab" * 32: {"regle_a": 10_000_000}})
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
    assert "sans celui-ci : 40 voix" in out
    assert "sa voix est dans 10 des 10 nouveaux blocs" in out and "le validateur suit la chaine et vote" in out


def test_a_validator_that_does_not_vote_again_goes_back_to_the_old_version(world):
    """The height moves, but its voice is in no certificate since its restart, late votes included."""
    code, out = update(world, world.v2, SILENT_VERSION="2.0")
    assert code == 1, out
    assert "sa voix n'est que dans 0 des 10 nouveaux blocs" in out and "le validateur ne vote pas" in out
    assert head(world) == world.v1


def test_an_excluded_validator_stops_the_rollout_without_going_back(world):
    """Set aside for a too long absence: the new version runs and follows the chain, but
    it cannot vote before the epoch says so. Code 3: the next server must wait."""
    world.node.excluded = {ME: 999}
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
    same = FakeNode(world.state, version_file="gateway_version")
    other = FakeNode(world.state, root="autre", version_file="gateway_version")
    try:
        code, out = update(world, world.v2, REGAM_REFERENCE=f"http://127.0.0.1:{same.port}")
        assert code == 0, out
        assert "meme empreinte, meme racine d etat" in out and "comparee avec" in out
        git(world.server, "reset", "-q", "--hard", world.v1)
        code, out = update(world, world.v2, REGAM_REFERENCE=f"http://127.0.0.1:{other.port}")
        assert code == 1, out
        assert "RACINE D ETAT DIFFERENTE" in out and "pas d'accord avec la reference" in out
        assert head(world) == world.v1
    finally:
        same.stop()
        other.stop()


def test_a_stop_without_going_back_stops_all_the_servers(world):
    """Code 3 on the first server: mise-a-jour-tous.sh touches no other."""
    world.node.excluded = {ME: 999}
    code, out = fleet(world, ["un", "deux"], world.v2)
    assert code == 1 and "ARRET : un" in out and "2/2" not in out, out
    assert git(world.tmp / "srv-deux", "rev-parse", "HEAD") == world.v1


# ---- 17 December 2026: the final review of 0.9.3.1, defects D1 to D7 -----------------
# Each test below failed with the scripts of commit 493e8f4 (the output of that run is in
# the review document) and passes with the corrected scripts.

def test_d1_old_signatures_do_not_prove_that_the_validator_votes_again(world):
    """Slow blocks (one every 5 s): right after the restart, the last ten blocks are still
    those signed before it. The validator signs nothing after its restart: the update
    must not end REUSSI on those old signatures."""
    world.node.rate = world.gateway.rate = 0.2
    code, out = update(world, world.v2, SILENT_VERSION="2.0", REGAM_ATTENTE_VOTE="70", REGAM_ATTENTE_BLOC="45",
                       timeout=400)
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
    side_version(world, "2.3", {})
    git(world.source, "checkout", "-q", "branche-2.3")
    (world.source / "regam" / "__init__.py").write_text(
        f'__version__ = "2.3"\nopen({str(world.state / "silent_RGb")!r}, "w").write("0")\n')
    git(world.source, "commit", "-q", "-am", "version 2.3 qui fait taire RGb")
    stop = git(world.source, "rev-parse", "HEAD")
    git(world.source, "checkout", "-q", "main")
    code, out = update(world, stop)
    assert code == 1, out
    assert out.count("sans celui-ci : 40 voix") == 1 and "sans celui-ci : 30 voix" in out
    assert "juste avant l'arret" in out and "RESULTAT : ECHEC" in out
    assert head(world) == world.v1 and restarted(world) == []


def test_d2_the_quorum_is_checked_again_just_before_the_stop(world):
    """Both checks are made on new blocks, and the second one comes right before the restart."""
    code, out = update(world, world.v2)
    assert code == 0, out
    assert out.count("sans celui-ci : 40 voix") == 2 and "juste avant l'arret" in out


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
    (world.state / "running_version").write_text("0.9\n")                    # an older program still runs
    code, out = update(world, world.v1)
    assert code == 1 and "annonce « 0.9 »" in out, out
    (world.state / "running_version").write_text("1.0\n")
    (world.state / f"silent_{ME}").write_text("0")                           # it signs nothing any more
    code, out = update(world, world.v1)
    assert code == 1 and "ne vote pas" in out and "DEJA A JOUR - " not in out, out


def test_d4_a_validator_whose_identity_cannot_be_read_is_not_updated(world):
    code, out = update(world, world.v2, REGAM_ADRESSE=None,
                       REGAM_VALIDATOR_DATA=str(world.tmp / "pas-de-cle"))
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
    code, out = fleet(world, ["un"], world.v2[:12])
    assert code == 1 and "40 caracteres" in out and "1/1" not in out, out


def test_d6_a_gateway_that_does_not_restart_is_reported_and_stops_the_rollout(world):
    (world.state / "fail_regam-public").write_text("")
    code, out = update(world, world.v2)
    assert code == 4, out
    assert "regam-public ne redemarre pas" in out and "RESULTAT : ARRET" in out
    assert head(world) == world.v2 and "Retour" not in out                   # the healthy validator is kept


def test_d6_a_gateway_that_announces_another_version_is_reported(world):
    restart = world.bin / "systemctl"
    restart.write_text(restart.read_text().replace(
        'python3 -c "import regam; print(regam.__version__)" > ', 'echo 1.0 > '))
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
    """The reference answers but is 40 blocks behind; reading the common block here fails:
    an error of this node, not of the reference."""
    lagging = FakeNode(world.state, base=world.node.height() - 40, version_file="gateway_version")
    world.node.local_error_older_than = 30
    try:
        code, out = update(world, world.v2, REGAM_REFERENCE=f"http://127.0.0.1:{lagging.port}")
        assert code != 0 and "RESULTAT : REUSSI" not in out, out
        assert "erreur locale" in out and "injoignable" not in out
    finally:
        lagging.stop()


def test_d7_no_reference_reached_is_said_and_is_no_success(world):
    code, out = update(world, world.v2, REGAM_REFERENCE="http://127.0.0.1:9")
    assert code == 5, out
    assert "comparaison non realisee" in out and "RESULTAT : ARRET" in out
    assert head(world) == world.v2 and "Retour" not in out


def test_d7_a_second_reference_is_used_when_the_first_does_not_answer(world):
    good = FakeNode(world.state, version_file="gateway_version")
    try:
        code, out = update(world, world.v2, REGAM_REFERENCE=f"http://127.0.0.1:9 http://127.0.0.1:{good.port}")
        assert code == 0, out
        assert "http://127.0.0.1:9 injoignable" in out and f"comparee avec http://127.0.0.1:{good.port}" in out
    finally:
        good.stop()
