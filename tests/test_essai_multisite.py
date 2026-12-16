"""The multi-site trial of version 0.9.5 (docs/ESSAI-MULTISITE.md), rehearsed on this
machine: the command of the operator's computer (deploy/essai-multisite.sh) drives five
"servers", each with its own folders and ports, through a stand-in for ssh
(tests/faux_ssh.sh). The tool of a server (deploy/essai_multisite.py) runs as on a real
one, except that the nodes are plain processes: here there is no systemd, no other user,
no firewall and no mainnet validator beside. Those are tried on the real servers only.

Author: Aziz Mernissi."""
import importlib.util
import os
import shutil
import socket
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "deploy", "essai-multisite.sh")
TOOL = os.path.join(ROOT, "deploy", "essai_multisite.py")
BEFORE = "997a32de344e14ed701914c670e5596ed49a40ee"

pytestmark = pytest.mark.skipif(shutil.which("git") is None or not os.path.isdir(os.path.join(ROOT, ".git")),
                                reason="il faut git et l'historique du dépôt")


def free_ports():
    """A base port with every port the five servers will use free above it. Below the
    ports the system hands out to outgoing connections (32768 and above): a node that
    calls a peer must not be given, by chance, the port another node is about to listen on.
    (On the servers the trial listens on 28600 to 28611, below that range as well.)"""
    for base in range(23000, 31000, 200):
        held = []
        try:
            for n in range(1, 6):
                for offset in (0, 1, 10, 11):
                    s = socket.socket()
                    s.bind(("127.0.0.1", base + 20 * n + offset))
                    held.append(s)
        except OSError:
            continue
        finally:
            for s in held:
                s.close()
        return base
    raise AssertionError("aucun port libre")


def repository(tmp_path):
    """A repository holding this code as it is now (committed or not), and its history."""
    depot = str(tmp_path / "depot")
    git = ["git", "-c", "user.name=essai", "-c", "user.email=essai@exemple.invalid"]
    subprocess.run(["git", "clone", "-q", ROOT, depot], check=True)
    changed = subprocess.run(["git", "ls-files", "-m", "-o", "--exclude-standard"], cwd=ROOT, capture_output=True,
                             text=True, check=True).stdout.split("\n")
    for name in filter(None, changed):
        if os.path.isfile(os.path.join(ROOT, name)):
            os.makedirs(os.path.dirname(os.path.join(depot, name)), exist_ok=True)
            shutil.copy(os.path.join(ROOT, name), os.path.join(depot, name))
    subprocess.run(git + ["add", "-A"], cwd=depot, check=True)
    subprocess.run(git + ["commit", "-q", "--allow-empty", "-m", "essai"], cwd=depot, check=True)
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=depot, capture_output=True, text=True, check=True).stdout.strip()
    assert subprocess.run(["git", "cat-file", "-e", BEFORE + "^{commit}"], cwd=depot).returncode == 0
    return depot, head


@pytest.fixture
def trial(tmp_path):
    depot, head = repository(tmp_path)
    servers = tmp_path / "serveurs.txt"
    servers.write_text("# cinq serveurs\n" + "".join(f"srv{n} root@127.0.0.1\n" for n in range(1, 6)))
    env = dict(os.environ, FAUX_BASE=str(tmp_path / "serveurs"), FAUX_PORT=str(free_ports()),
               REGAM_SERVEURS=str(servers), REGAM_SSH=f"bash {os.path.join(ROOT, 'tests', 'faux_ssh.sh')}",
               REGAM_DEPOT=depot, REGAM_ESSAI_OUTIL=head, REGAM_ESSAI_OUTIL_FICHIER=TOOL,
               REGAM_ESSAI_DOSSIER=str(tmp_path / "ordinateur"), REGAM_ESSAI_BLOC_MS="200", REGAM_ESSAI_EPOQUE="40",
               REGAM_ESSAI_BLOCS="45", REGAM_ESSAI_PLUIE_S="3", REGAM_ESSAI_PLUIE_DEBIT="20",
               REGAM_ESSAI_PLUIE_BLOCS="8", REGAM_ESSAI_ATTENTE="90", REGAM_ESSAI_TENIR="5")

    def run(*command, timeout=900):
        done = subprocess.run(["bash", SCRIPT, *command], env=env, capture_output=True, text=True, timeout=timeout,
                              stdin=subprocess.DEVNULL)
        return done.returncode, done.stdout + done.stderr
    try:
        yield run, tmp_path, head
    finally:
        run("nettoyer")


def nodes_running(tmp_path):
    out = subprocess.run(["pgrep", "-f", str(tmp_path / "serveurs")], capture_output=True, text=True).stdout.split()
    return [pid for pid in out if int(pid) != os.getpid()]


def test_the_whole_trial_on_five_servers_of_one_machine(trial):
    run, tmp_path, head = trial
    home = tmp_path / "ordinateur"

    code, said = run("releve")
    assert code == 0 and "Les 5 serveurs peuvent recevoir l'essai." in said and said.count("essai : pas installé") == 5
    assert not (tmp_path / "serveurs" / "srv1" / "opt").exists()           # the survey installs nothing

    code, said = run("installer")
    assert code == 0, said
    assert "Le reseau d'essai tourne sur les 5 serveurs" in said and "ce n'est pas celui du mainnet" in said
    assert "même chaîne sur 5 serveur(s)" in said
    # the keys of the trial validators were made on the first server and are no longer there
    assert not (tmp_path / "serveurs" / "srv1" / "var/lib/regam-essai/creation").exists()
    for n in range(1, 6):
        node = tmp_path / "serveurs" / f"srv{n}" / "var/lib/regam-essai/noeud"
        assert (node / "key.json").exists() and oct(os.stat(node).st_mode & 0o777) == "0o700"
    code, said = run("installer")                                        # not twice
    assert code != 0 and "deja installe" in said

    code, said = run("etat")
    assert code == 0 and said.count("réglage learn") == 5 and said.count(f"version {BEFORE[:12]}") == 5

    code, said = run("essai", timeout=1500)
    assert code == 0, said[-6000:]
    assert "L'ESSAI EST ALLE AU BOUT" in said and "ARRET" not in said and "DIVERGENCE" not in said
    for phase in range(7):
        assert f"Phase {phase} :" in said
    # each server was updated, asked for the proof, and came back each time
    assert said.count(f"version {BEFORE[:12]} -> {head[:12]}, nœud relancé") == 6      # five updates, and back from a rollback
    assert said.count("réglage pinned, nœud relancé") == 5
    # the incidents: refused by the four others, the chain goes on, then back
    assert "SANS la clé post-quantique" in said and "clé post-quantique de la sauvegarde remise en place" in said
    assert said.count("0 pair(s)") == 3                                  # another key, a rotation, the version before
    assert "1 différente(s) comme attendu" in said
    assert f"version {head[:12]} -> {BEFORE[:12]}, nœud relancé" in said
    assert "refusé : il prouve une autre clé post-quantique" in said and "refusé : il ne prouve plus" in said

    report = (home / "rapport-essai-multisite.md").read_text()
    for moment in ("avant-fixation", "apres-fixation", "apres-relance", "en-pinned", "apres-rotation", "final"):
        assert f"- {moment} : **20 associations identiques, 20 garanties**" in report, moment
    assert "- rotation-avant : **12 associations identiques, 12 garanties**" in report
    assert "| reference | srv1 |" in report and "| pinned | srv5 |" in report and "| apres-mise-a-jour-learn | srv3 |" in report
    assert "dans les seuils" in report and "À EXAMINER" not in report
    assert "| exemptee-preuve | srv1 |" in report and "| non-exemptee-fausse | srv1 |" in report
    assert "'acceptée (HELLO reçu)'" in report and "'refusée'" in report and "sans réponse" not in report
    assert "retour-apres-restauration | srv5" in report and "tenu-a-l-ecart-rotation : srv5 est resté sans aucun pair (0)" in report
    assert f"avant {BEFORE}, essayee {head}" in report
    # Every fault a node counted against a peer is explained: sent on purpose by a rain (to
    # srv2), or a handshake cut by the stop of a node. None is left over.
    lines = report.splitlines()
    assert "Fautes AUTRES, une par une :" in lines and lines[lines.index("Fautes AUTRES, une par une :") + 2] == "Aucune."
    explained = {name: line.split("|")[2:5] for line in lines for name in [line.split("|")[1].strip() if "|" in line else ""]
                 if name.startswith("srv") and line.count("|") == 5 and "Mo" not in line and "oui" not in line}
    assert set(explained) == {f"srv{n}" for n in range(1, 6)}, explained
    assert all(int(cells[2]) == 0 for cells in explained.values()), explained
    assert int(explained["srv2"][0]) > 0 and all(int(explained[f"srv{n}"][0]) == 0 for n in (1, 3, 4, 5))
    # before any rain, after five updates and five passages to pinned: nothing at all
    assert "| apres-pinned | 0 | 0 | 0 | 0 | 0 |" in lines

    code, said = run("rapport")
    assert code == 0 and (home / "rapport-essai-multisite.md").read_text() == report

    # a server whose trial node is down stops the trial at once, with a plain word
    env_node = dict(os.environ, ESSAI_RACINE=str(tmp_path / "serveurs" / "srv3"), ESSAI_SANS_SYSTEMD="1",
                    ESSAI_PORT=str(int(trial_port(tmp_path, 3))), ESSAI_NOM="srv3")
    tool = tmp_path / "serveurs" / "srv3" / "opt/regam-essai/outil/deploy/essai_multisite.py"
    assert subprocess.run([sys.executable, str(tool), "arreter"], env=env_node, capture_output=True).returncode == 0
    code, said = run("essai", "6")
    assert code != 0 and "ARRET DE L ESSAI" in said and "srv3" in said

    code, said = run("nettoyer")
    assert code == 0 and "L'essai est enleve des 5 serveurs" in said, said
    for n in range(1, 6):
        assert not (tmp_path / "serveurs" / f"srv{n}" / "opt").exists() or not os.listdir(tmp_path / "serveurs" / f"srv{n}" / "opt")
        assert not (tmp_path / "serveurs" / f"srv{n}" / "var/lib/regam-essai").exists()
    assert nodes_running(tmp_path) == []
    assert (home / "rapport-essai-multisite.md").exists() and not (home / "versions.txt").exists()


def trial_port(tmp_path, n):
    config = tmp_path / "serveurs" / f"srv{n}" / "var/lib/regam-essai/noeud/config.json"
    import json
    return json.load(open(config))["p2p_port"]


def test_the_server_tool_never_works_on_the_folders_or_ports_of_the_mainnet(monkeypatch):
    spec = importlib.util.spec_from_file_location("essai_multisite", TOOL)
    tool = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tool)
    # Its own folders are not those of the mainnet nor of the RSVM test network, its unit
    # leaves the node below a validator, never restarts it and does not start with the server.
    assert tool.CODE == "/opt/regam-essai" and tool.DONNEES == "/var/lib/regam-essai"
    assert not {tool.CODE, tool.DONNEES, tool.NOEUD, tool.TEMOIN} & set(tool.INTERDITS)
    assert not {tool.PORT, tool.PORT + 1, tool.PORT + 10, tool.PORT + 11} & tool.PORTS_PRIS
    unit = tool.UNITE.format(role="noeud", user=tool.UTILISATEUR, code=tool.VERSION, outil=tool.OUTIL, home=tool.NOEUD,
                             journal=tool.journal_de("noeud"))
    for line in ("User=regam-essai", "Restart=no", "CPUQuota=50%", "CPUWeight=20", "MemoryMax=768M", "Nice=10",
                 "ProtectSystem=strict", "ReadWritePaths=/var/lib/regam-essai/noeud", "NoNewPrivileges=yes"):
        assert line in unit, line
    assert "[Install]" not in unit and "WantedBy" not in unit
    # Told to work elsewhere, it refuses before doing anything.
    for code, data, port in (("/opt/regam", "/var/lib/regam-essai", 28600), ("/opt/regam-essai", "/var/lib/regam", 28600),
                             ("/opt/regam-essai", "/var/lib/regam-validator", 28600), ("/opt/regam-essai", "/var/lib/regam-essai", 26600),
                             ("/opt/regam-essai", "/var/lib/regam-essai", 27600), ("/opt/regam-essai", "/var/lib/regam-essai", 26590)):
        monkeypatch.setattr(tool, "CODE", code)
        monkeypatch.setattr(tool, "DONNEES", data)
        monkeypatch.setattr(tool, "PORT", port)
        monkeypatch.setattr(os, "geteuid", lambda: 0)
        with pytest.raises(SystemExit):
            tool.garde_fous()
    # the rounds missed, read from the wait between two blocks
    assert [tool.manques(gap, 2000) for gap in (2000, 2600, 5000, 9200, 14500)] == [0, 0, 1, 2, 3]
    assert [tool.manques(gap, 200) for gap in (200, 800, 3200, 7300)] == [0, 0, 1, 2]
