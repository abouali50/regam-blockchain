"""The one-command validator update, run against a fake server. Author: Aziz Mernissi.

A throw-away git "origin" holds three versions (a good one, a newer good one, a broken
one); a clone plays the server's /opt/regam; a tiny HTTP server plays the validator's
local API; `systemctl` and the restart command are stubs that record what they were asked.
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


class FakeNode:
    """Answers GET /status like a validator; the height follows the clock unless frozen."""

    def __init__(self):
        self.frozen = False
        self.down = False
        self.start = time.time()
        node = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                if node.down:
                    self.send_error(503)
                    return
                height = 1000 if node.frozen else 1000 + int((time.time() - node.start) * 2)
                body = json.dumps({"height": height, "genesis_hash": "ab" * 32, "validators": 4,
                                   "peers": 4, "tokens": False}).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def stop(self):
        self.server.shutdown()


def git(cwd, *args):
    return subprocess.run([*GIT, *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def commit(repo, version, body="", message="version"):
    (repo / "regam").mkdir(exist_ok=True)
    (repo / "regam" / "__init__.py").write_text(f'__version__ = "{version}"\n{body}\n')
    (repo / "regam" / "upgrades.py").write_text("ACTIVATIONS = {}\n")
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
    (bin_dir / "systemctl").write_text(f'#!/bin/sh\necho "systemctl $*" >> {log}\n[ "$1" = is-enabled ] && [ "$3" = regam-public ] && exit 0\n[ "$1" = restart ] && exit 0\nexit 1\n')
    (bin_dir / "relance").write_text(f'#!/bin/sh\necho "relance $(git rev-parse HEAD)" >> {log}\nexit ${{RELANCE_CODE:-0}}\n')
    for f in bin_dir.iterdir():
        f.chmod(0o755)
    node = FakeNode()
    env = dict(os.environ, PATH=f"{bin_dir}:{os.environ['PATH']}", REGAM_ESSAI="1", REGAM_RPC_PORT=str(node.port),
               REGAM_RELANCE=str(bin_dir / "relance"), REGAM_ATTENTE_API="12", REGAM_ATTENTE_BLOC="12")
    yield type("World", (), dict(source=source, server=server, v1=v1, v2=v2, broken=broken, node=node,
                                 env=env, log=log, bin=bin_dir, tmp=tmp_path))
    node.stop()


def update(world, target=None, **extra):
    cmd = ["bash", str(world.server / "deploy" / "mise-a-jour.sh")] + ([target] if target else [])
    r = subprocess.run(cmd, cwd=world.server, env={**world.env, **extra}, capture_output=True, text=True, timeout=120)
    return r.returncode, r.stdout + r.stderr


def head(world):
    return git(world.server, "rev-parse", "HEAD")


def journal(world):
    return world.log.read_text() if world.log.exists() else ""


def test_a_good_version_is_installed_and_the_services_restart(world):
    code, out = update(world, world.v2)
    assert code == 0, out
    assert "RESULTAT : REUSSI - version 2.0" in out
    assert head(world) == world.v2
    assert git(world.server, "rev-parse", "--abbrev-ref", "HEAD") == "main"      # still on its branch
    assert f"relance {world.v2}" in journal(world)
    assert "systemctl restart regam-public" in journal(world)
    assert "systemctl restart regam-mineur" not in journal(world)                # no miner on this server


def test_nothing_is_restarted_when_already_up_to_date(world):
    code, out = update(world, world.v1)
    assert code == 0, out
    assert "RESULTAT : DEJA A JOUR" in out
    assert journal(world) == ""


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
    assert head(world) == world.v1 and journal(world) == ""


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
    assert journal(world) == ""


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
                       cwd=world.tmp, env=env, capture_output=True, text=True, timeout=300)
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
