"""The multi-site trial of version 0.9.5 (docs/ESSAI-MULTISITE.md, version 3), rehearsed
on this machine: the command of the operator's computer (deploy/essai-multisite.sh) drives
five "servers", each with its own folders and ports, through a stand-in for ssh
(tests/faux_ssh.sh). The tool of a server (deploy/essai_multisite.py) runs as on a real
one, except that the nodes are plain processes: here there is no systemd, no other user,
no firewall, and the mainnet validator beside each server is a stand-in that only answers
its height. No real validator, no real key, no real server is used.

Author: Aziz Mernissi."""
import http.server
import importlib.util
import inspect
import io
import json
import os
import re
import shutil
import socket
import subprocess
import tarfile
import threading
import time

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "deploy", "essai-multisite.sh")
TOOL = os.path.join(ROOT, "deploy", "essai_multisite.py")
BEFORE = "997a32de344e14ed701914c670e5596ed49a40ee"

needs_git = pytest.mark.skipif(shutil.which("git") is None or not os.path.isdir(os.path.join(ROOT, ".git")),
                               reason="il faut git et l'historique du dépôt")


def load_tool(name="essai_multisite_outil"):
    spec = importlib.util.spec_from_file_location(name, TOOL)
    tool = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tool)
    return tool


def free_ports():
    """A base port with every port the five servers will use free above it, below the
    ports the system hands out to outgoing connections (32768 and above)."""
    for base in range(23000, 31000, 200):
        held = []
        try:
            for n in range(1, 6):
                for offset in (0, 1):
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


class Mainnet:
    """A stand-in for the mainnet validator of every server: its height grows, until frozen,
    stopped, or sent back."""
    def __init__(self):
        self.height, self.frozen = 1000, False
        stand_in = self

        class Answer(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                if not stand_in.frozen:
                    stand_in.height += 1
                body = json.dumps({"height": stand_in.height, "validators": 5, "peers": 4,
                                   "is_validator": True}).encode()
                self.send_response(200 if self.path == "/status" else 404)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_):
                pass
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Answer)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def trial(tmp_path):
    depot, head = repository(tmp_path)
    mainnet = Mainnet()
    servers = tmp_path / "serveurs.txt"
    servers.write_text("# cinq serveurs\n" + "".join(f"srv{n} root@127.0.0.1\n" for n in range(1, 6)))
    env = dict(os.environ, FAUX_BASE=str(tmp_path / "serveurs"), FAUX_PORT=str(free_ports()),
               REGAM_SERVEURS=str(servers), REGAM_SSH=f"bash {os.path.join(ROOT, 'tests', 'faux_ssh.sh')}",
               REGAM_DEPOT=depot, REGAM_ESSAI_OUTIL=head, REGAM_ESSAI_OUTIL_FICHIER=TOOL,
               REGAM_ESSAI_DOSSIER=str(tmp_path / "ordinateur"), REGAM_ESSAI_BLOC_MS="1000", REGAM_ESSAI_EPOQUE="30",
               REGAM_ESSAI_BLOCS="32", REGAM_ESSAI_ATTENTE="90", REGAM_ESSAI_TENIR="5", REGAM_ESSAI_BATTEMENT_S="2",
               ESSAI_MAINNET_RPC=str(mainnet.port), ESSAI_GARDIEN_PAS_S="1", ESSAI_GARDIEN_MAINNET_S="8",
               ESSAI_GARDIEN_SILENCE_S="30")

    def run(*command, timeout=1800, script=SCRIPT, **extra):
        done = subprocess.run(["bash", script, *command], env=dict(env, **extra), capture_output=True, text=True,
                              timeout=timeout, stdin=subprocess.DEVNULL)
        return done.returncode, done.stdout + done.stderr
    try:
        yield run, tmp_path, head, mainnet
    finally:
        run("nettoyer")
        mainnet.close()


def nodes_running(tmp_path):
    out = subprocess.run(["pgrep", "-f", str(tmp_path / "serveurs")], capture_output=True, text=True).stdout.split()
    return [pid for pid in out if int(pid) != os.getpid()]


def server(tmp_path, n):
    return tmp_path / "serveurs" / f"srv{n}"


def nothing_left(tmp_path):
    for n in range(1, 6):
        root = server(tmp_path, n)
        assert not (root / "var/lib/regam-essai").exists() and not (root / "opt/regam-essai").exists()
        assert not (root / "var/lib/regam-essai.inventaire.json").exists()
    assert nodes_running(tmp_path) == []


@needs_git
def test_the_whole_trial_on_five_servers_of_one_machine(trial):
    run, tmp_path, head, mainnet = trial
    home = tmp_path / "ordinateur"

    code, said = run("releve")
    assert code == 0 and "Les 5 serveurs peuvent recevoir l'essai." in said, said
    assert not (server(tmp_path, 1) / "opt").exists()                   # the survey installs nothing

    code, said = run("essai", "0" * 39)                                # the version tried must be given in full
    assert code != 0 and "40 chiffres" in said and not (home / "tentative.txt").exists()

    code, said = run("essai", head)
    report = (home / "rapport-essai-multisite.md").read_text() if (home / "rapport-essai-multisite.md").exists() else ""
    assert code == 0, said[-8000:] + "\n" + report[:4000]
    assert "VERDICT : RÉUSSI" in said and "**Verdict de l'essai : RÉUSSI**" in report
    assert "ARRET" not in said and "DIVERGENCE" not in said
    for phase in ("0", "1", "2", "3", "4a", "4b", "4c", "4d", "4e", "6"):
        assert f"Phase {phase} :" in said, phase
    # each server updated, then asked for the proof, and back each time
    assert said.count(f"version {BEFORE[:12]} -> {head[:12]}, nœud relancé") == 6      # five updates, and back from a rollback
    assert said.count("réglage pinned, nœud relancé ; il dit l'avoir chargé") == 5
    # a restored node signs nothing before it has caught up, then gets its key back
    assert said.count("SANS sa clé de validateur : il démarrera en observateur") == 2
    assert said.count("clé de validateur rendue, nœud relancé") == 2
    # refused by the four others, three times, the chain going on with four
    assert said.count("aucun pair pendant 5 s : il est tenu à l'écart") == 3
    assert "1 différente(s) comme attendu" in said
    assert "refusé : il prouve une autre clé post-quantique" in said and "refusé : il ne prouve plus" in said
    # the measures: complete, on each server, once each
    for name in ("reference-1", "reference-2", "apres-mise-a-jour-learn", "pinned"):
        for n in range(1, 6):
            assert len(re.findall(rf"^\| {name} \| srv{n} \| .*\| oui \|$", report, re.M)) == 1, (name, n)
    assert "| final | srv3 | 4 | 4 | 0 | 0 |" in report and "| rotation-avant | srv1 | 3 | 3 | 1 | 0 |" in report
    assert "## Fautes inexpliquées\n\nAucune." in report
    # cleaned, checked against the state found before the install
    assert said.count("vérifié, le serveur est revenu à son état d'avant l'essai") == 5
    nothing_left(tmp_path)
    tentative = re.search(r"tentative : (\S+)", said).group(1)
    assert f"Tentative {tentative}." in report and f"version essayée {head}" in report

    code, again = run("rapport")
    assert code == 0 and (home / "rapport-essai-multisite.md").read_text() == report


@needs_git
def test_a_trial_stops_by_itself_and_never_reads_as_a_success(trial):
    run, tmp_path, head, mainnet = trial
    home = tmp_path / "ordinateur"

    # Something already there that the trial would take: nothing is installed anywhere.
    (server(tmp_path, 3) / "var/lib/regam-essai").mkdir(parents=True)
    code, said = run("essai", head)
    assert code != 0 and "existe déjà" in said and "Rien n'a ete installe" in said
    for n in (1, 2, 4, 5):
        assert not (server(tmp_path, n) / "opt").exists()
    code, said = run("nettoyer")                                       # not the trial's: left alone
    assert code != 0 and "rien n'est enlevé" in said
    assert (server(tmp_path, 3) / "var/lib/regam-essai").exists()
    shutil.rmtree(server(tmp_path, 3) / "var")

    # A pilot that is not the one of the frozen version: stopped, everything removed.
    other = tmp_path / "autre-pilote.sh"
    other.write_text(open(SCRIPT).read() + "\n# changé\n")
    code, said = run("essai", head, script=str(other))
    assert code == 2 and "ce pilote n'est pas celui de la version" in said and "VERDICT : INCOMPLET" in said, said[-3000:]
    nothing_left(tmp_path)

    # Phase 0 only, then the operator's computer goes silent: each watchdog stops its node.
    code, said = run("essai", head, REGAM_ESSAI_JUSQUA="0")
    assert code == 2 and "Phase 0 :" in said and "Phase 1 :" not in said, said[-4000:]
    deadline = time.time() + 90
    alarms = [server(tmp_path, n) / "var/lib/regam-essai/alarme.txt" for n in range(1, 6)]
    while time.time() < deadline and not all(a.exists() for a in alarms):
        time.sleep(1)
    for alarm in alarms:
        assert "aucun signal de l'ordinateur de l'opérateur" in alarm.read_text()
    time.sleep(3)
    running = subprocess.run(["pgrep", "-f", "lanceur_fautes.py"], capture_output=True, text=True).stdout.split()
    assert not [p for p in running if str(tmp_path) in open(f"/proc/{p}/cmdline").read()], "nœud d'essai encore en marche"
    code, said = run("etat")
    assert said.count("LE GARDIEN A ARRÊTÉ L'ESSAI") == 5
    code, said = run("rapport")                                        # half a trial is never a success
    assert code == 2 and "VERDICT : INCOMPLET" in said
    assert "phase 1 non faite" in (home / "rapport-essai-multisite.md").read_text()
    code, said = run("nettoyer")
    assert code == 0 and said.count("vérifié, le serveur est revenu à son état d'avant l'essai") == 5, said
    nothing_left(tmp_path)


@needs_git
def test_an_install_cut_short_is_cleaned_up_from_its_inventory(tmp_path):
    depot, head = repository(tmp_path)
    root = tmp_path / "srv"
    env = dict(os.environ, ESSAI_RACINE=str(root), ESSAI_SANS_SYSTEMD="1", ESSAI_PORT=str(free_ports() + 20),
               ESSAI_TENTATIVE="t-coupee", ESSAI_NOM="srv1")

    def tool(*args, **extra):
        return subprocess.run(["python3", TOOL, *args], env=dict(env, **extra), capture_output=True, text=True)
    done = tool("installer", "--depot", depot, "--outil", head, "--avant", BEFORE, "--apres", head,
                ESSAI_PANNE_APRES="dossiers")
    assert done.returncode != 0
    inventory = json.loads((root / "var/lib/regam-essai.inventaire.json").read_text())
    assert [c["genre"] for c in inventory["crees"]] == ["dossier", "dossier"]
    assert (root / "opt/regam-essai").exists()
    # a second install is refused: the first one is not cleaned yet
    again = tool("installer", "--depot", depot, "--outil", head, "--avant", BEFORE, "--apres", head)
    assert again.returncode != 0 and "existe déjà" in again.stderr
    # a folder in the list that no longer carries the mark of this attempt is left alone
    (root / "opt/regam-essai/.essai-multisite").write_text("autre-tentative\n")
    done = tool("nettoyer")
    assert done.returncode != 0 and "pas la marque de cette tentative" in done.stderr
    assert (root / "opt/regam-essai").exists() and not (root / "var/lib/regam-essai").exists()
    (root / "opt/regam-essai/.essai-multisite").write_text("t-coupee\n")
    done = tool("nettoyer")
    assert done.returncode == 0 and "revenu à son état d'avant l'essai" in done.stdout, done.stderr
    assert not (root / "opt/regam-essai").exists() and not (root / "var/lib/regam-essai.inventaire.json").exists()


# ----------------------------------------------------------------- unit tests of the tool

def test_the_trial_takes_its_own_folders_and_two_ports_and_no_load_test(monkeypatch):
    tool = load_tool()
    assert tool.CODE == "/opt/regam-essai" and tool.DONNEES == "/var/lib/regam-essai"
    assert not {tool.CODE, tool.DONNEES, tool.NOEUD} & set(tool.INTERDITS)
    assert tool.PORTS == (28600, 28601) and not set(tool.PORTS) & tool.PORTS_PRIS
    # no witness, no rain of handshakes, no third port: load tests are not for these servers
    source, pilot = open(TOOL).read(), open(SCRIPT).read()
    for word in ("temoin", "pluie", "28610", "28611", "PLUIES"):
        assert word not in source and word not in pilot, word
    # resources: the node and the watchdog together, against what must stay free
    node = tool.UNITE_NOEUD.format(marque=tool.MARQUE, tentative="t", user=tool.UTILISATEUR, code=tool.VERSION,
                                   outil=tool.OUTIL, home=tool.NOEUD, journal="j", memoire=tool.MEMOIRE_NOEUD_MO,
                                   cpu=tool.CPU_NOEUD)
    guard = tool.UNITE_GARDIEN.format(marque=tool.MARQUE, tentative="t", outil=tool.OUTIL, journal="j",
                                      memoire=tool.MEMOIRE_GARDIEN_MO, cpu=tool.CPU_GARDIEN)
    for line in ("# .essai-multisite t", "User=regam-essai", "Restart=no", "CPUQuota=50%", "CPUWeight=20",
                 "MemoryMax=512M", "Nice=10", "OOMScoreAdjust=500", "ProtectSystem=strict",
                 "ReadWritePaths=/var/lib/regam-essai/noeud", "NoNewPrivileges=yes"):
        assert line in node, line
    for line in ("# .essai-multisite t", "MemoryMax=96M", "CPUQuota=10%", "Restart=always"):
        assert line in guard, line
    assert "[Install]" not in node + guard
    assert tool.MEMOIRE_NOEUD_MO + tool.MEMOIRE_GARDIEN_MO + tool.GARDIEN_RESERVE <= tool.MEMOIRE_MIN
    assert {"sign_state.json", "sign_state.json.block", "key.json"} <= set(tool.CLES)
    assert tool.MAINNET_ATTENDU and "EXPECTED" in tool.mainnet.__doc__
    for code, data, port in (("/opt/regam", "/var/lib/regam-essai", 28600), ("/opt/regam-essai", "/var/lib/regam", 28600),
                             ("/opt/regam-essai", "/var/lib/regam-validator", 28600),
                             ("/opt/regam-essai", "/var/lib/regam-essai", 26600),
                             ("/opt/regam-essai", "/var/lib/regam-essai", 27600)):
        monkeypatch.setattr(tool, "CODE", code)
        monkeypatch.setattr(tool, "DONNEES", data)
        monkeypatch.setattr(tool, "PORTS", (port, port + 1))
        monkeypatch.setattr(os, "geteuid", lambda: 0)
        with pytest.raises(SystemExit):
            tool.garde_fous()


def test_only_the_pilot_renews_the_presence_signal(tmp_path, monkeypatch):
    """garde_fous, the measures and every other action leave the signal as it is: only
    the action "battement", sent by the operator's computer, writes it."""
    tool = load_tool()
    source = open(TOOL).read()
    writes = [m.start() for m in re.finditer(r"ecrit_json\(BATTEMENT", source)]
    assert len(writes) == 1 and source.rfind("def ", 0, writes[0]) == source.find("def a_battement")
    assert "BATTEMENT" not in inspect.getsource(tool.garde_fous) and "BATTEMENT" not in inspect.getsource(tool.a_mesurer)
    beat = tmp_path / "battement.json"
    beat.write_text(json.dumps({"tentative": "t", "quand": time.time() - 800}))
    before = beat.stat().st_mtime
    monkeypatch.setattr(tool, "BATTEMENT", str(beat))
    monkeypatch.setattr(tool, "ALARME", str(tmp_path / "alarme.txt"))
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    for _ in range(267):                                  # the 800 s measure of the review
        tool.garde_fous()
    assert beat.stat().st_mtime == before
    monkeypatch.setattr(tool, "MAINNET_ATTENDU", False)
    monkeypatch.setattr(tool, "GARDIEN_RESERVE", 1)
    assert "depuis 800 s" in tool.gardien_regarde({"tentative": "t"})


def test_the_watchdog_stops_the_trial_on_every_bad_sign(tmp_path, monkeypatch):
    tool = load_tool()
    beat = tmp_path / "battement.json"
    heights = {"now": 10}
    monkeypatch.setattr(tool, "MAINNET_ATTENDU", True)
    monkeypatch.setattr(tool, "BATTEMENT", str(beat))
    monkeypatch.setattr(tool, "GARDIEN_MAINNET", 40.0)
    monkeypatch.setattr(tool, "GARDIEN_SILENCE", 600.0)
    monkeypatch.setattr(tool, "GARDIEN_RESERVE", 1)
    monkeypatch.setattr(tool, "rpc", lambda port, path, timeout=4: None if heights["now"] is None else {"height": heights["now"]})

    def signal(age=0, tentative="t"):
        beat.write_text(json.dumps({"tentative": tentative, "quand": 1000.0 - age}))
    signal()
    memo = {"tentative": "t"}
    assert tool.gardien_regarde(memo, now=0, wall=1000) is None
    heights["now"] = 11
    assert tool.gardien_regarde(memo, now=30, wall=1000) is None
    assert tool.gardien_regarde(memo, now=69, wall=1000) is None
    assert "reste à la hauteur 11 depuis 40 s" in tool.gardien_regarde(memo, now=70, wall=1000)
    # a height going back is never progress
    memo, heights["now"] = {"tentative": "t"}, 500
    assert tool.gardien_regarde(memo, now=0, wall=1000) is None
    heights["now"] = 499
    assert "RECULE" in tool.gardien_regarde(memo, now=1, wall=1000)
    # gone altogether: an alarm, never "nothing to watch"
    memo, heights["now"] = {"tentative": "t"}, None
    assert tool.gardien_regarde(memo, now=0, wall=1000) is None
    assert "ne répond plus" in tool.gardien_regarde(memo, now=40, wall=1000)
    # the presence signal: missing, unreadable, too old, from the future, of another attempt
    heights["now"] = 50
    beat.unlink()
    assert "aucun signal de présence" in tool.gardien_regarde({}, now=0, wall=1000)
    beat.write_text("{pas du json")
    assert "illisible" in tool.gardien_regarde({}, now=0, wall=1000)
    signal(age=600)
    assert "depuis 600 s" in tool.gardien_regarde({"tentative": "t"}, now=0, wall=1000)
    signal(age=-3600)
    assert "futur" in tool.gardien_regarde({"tentative": "t"}, now=0, wall=1000)
    signal(tentative="autre")
    assert "autre tentative" in tool.gardien_regarde({"tentative": "t"}, now=0, wall=1000)
    signal()
    monkeypatch.setattr(tool, "GARDIEN_RESERVE", 10 ** 9)
    assert "mémoire libre" in tool.gardien_regarde({"tentative": "t"}, now=0, wall=1000)


def test_the_watchdog_stops_the_node_even_if_it_cannot_write_the_alarm(tmp_path, monkeypatch, capsys):
    tool = load_tool()
    stopped = []
    monkeypatch.setattr(tool, "gardien_arrete_noeud", lambda: stopped.append(True))
    monkeypatch.setattr(tool, "ALARME", str(tmp_path / "absent" / "alarme.txt"))
    tool.gardien_arrete_tout("essai")
    assert stopped == [True] and "n'a pas pu être écrite" in capsys.readouterr().out
    # once stopped, it keeps the node stopped, look after look
    data = tmp_path / "var/lib/regam-essai"
    data.mkdir(parents=True)
    (data / "alarme.txt").write_text("arrêté")
    monkeypatch.setattr(tool, "DONNEES", str(data))
    monkeypatch.setattr(tool, "ALARME", str(data / "alarme.txt"))
    monkeypatch.setattr(tool, "BATTEMENT", str(data / "battement.json"))
    running = iter([123, 123, None])
    monkeypatch.setattr(tool, "_pid", lambda name: next(running, None))
    looks = {"n": 0}

    def sleep(_):
        looks["n"] += 1
        if looks["n"] == 3:
            shutil.rmtree(data)
    monkeypatch.setattr(tool.time, "sleep", sleep)
    stopped.clear()
    tool.a_gardien(None)
    assert len(stopped) == 2


def test_nothing_goes_on_without_a_running_watchdog(tmp_path, monkeypatch):
    tool = load_tool()
    data = tmp_path / "var/lib/regam-essai"
    data.mkdir(parents=True)
    inventory = tmp_path / "var/lib/regam-essai.inventaire.json"
    inventory.write_text("{}")
    monkeypatch.setattr(tool, "DONNEES", str(data))
    monkeypatch.setattr(tool, "INVENTAIRE", str(inventory))
    monkeypatch.setattr(tool, "ALARME", str(data / "alarme.txt"))
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    monkeypatch.setattr(tool, "gardien_actif", lambda: False)
    with pytest.raises(SystemExit):
        tool.garde_fous()
    tool.garde_fous(gardien=False)                    # survey, signal, state, clean-up still work
    monkeypatch.setattr(tool, "gardien_actif", lambda: True)
    tool.garde_fous()


def test_a_backup_is_checked_whole_and_valid_and_a_restore_cannot_sign_first(tmp_path, monkeypatch):
    tool = load_tool()
    data = tmp_path / "var/lib/regam-essai"
    node = data / "noeud"
    node.mkdir(parents=True)
    for name in ("key.json", "node_key.json", "node_pq_key.json", "pq_pins.json", "config.json", "genesis.json"):
        (node / name).write_text(json.dumps({"fichier": name}))
    (node / "sign_state.json").write_text(json.dumps({"signed": [[499, 0, 1, "aa"], [501, 0, 2, "bb"]], "height": 501,
                                                      "locked_hash": None, "locked_round": 0}))
    for name, value in (("DONNEES", data), ("NOEUD", node), ("SAUVEGARDE", data / "sauvegarde.tar"),
                        ("MANIFESTE", data / "sauvegarde.json"), ("DEMARRAGES", data / "demarrages.json"),
                        ("CLE_EN_ATTENTE", data / "cle-en-attente.json"), ("HISTORIQUE", data / "fautes-historique.txt"),
                        ("ALARME", data / "alarme.txt"), ("INVENTAIRE", tmp_path / "rien.json")):
        monkeypatch.setattr(tool, name, str(value))
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    monkeypatch.setattr(tool, "_pid", lambda name: None)
    monkeypatch.setattr(tool, "actif", lambda: False)
    monkeypatch.setattr(tool, "a_nous", lambda path: None)
    tool.ecrit_json(str(data / "demarrages.json"), {"n": 3})
    tool.a_sauvegarder(None)
    manifest = json.loads((data / "sauvegarde.json").read_text())
    assert manifest["signe_jusqu_a"] == 501 and manifest["demarrages"] == 3
    # the node started again after the backup: it is no longer valid, nothing is erased
    tool.ecrit_json(str(data / "demarrages.json"), {"n": 4})
    with pytest.raises(SystemExit):
        tool.a_effacer_noeud(None)
    assert node.exists()
    tool.ecrit_json(str(data / "demarrages.json"), {"n": 3})
    # a damaged backup: nothing is erased
    good = (data / "sauvegarde.tar").read_bytes()
    (data / "sauvegarde.tar").write_bytes(good[:515] + bytes([good[515] ^ 1]) + good[516:])
    with pytest.raises(SystemExit):
        tool.a_effacer_noeud(None)
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        with tarfile.open(fileobj=io.BytesIO(good)) as src:
            for m in src:
                body = src.extractfile(m).read()
                if m.name == "sign_state.json":
                    body = b'{"signed": [], "height": 1}'
                m.size = len(body)
                tar.addfile(m, io.BytesIO(body))
    (data / "sauvegarde.tar").write_bytes(buf.getvalue())
    manifest["archive"] = tool.sha256(str(data / "sauvegarde.tar"))
    (data / "sauvegarde.json").write_text(json.dumps(manifest))
    with pytest.raises(SystemExit):                    # whole archive re-sealed, but a file inside changed
        tool.a_effacer_noeud(None)
    (data / "sauvegarde.tar").write_bytes(good)
    manifest["archive"] = tool.sha256(str(data / "sauvegarde.tar"))
    (data / "sauvegarde.json").write_text(json.dumps(manifest))
    # whole and valid: erased, then restored WITHOUT the validator key
    (node / "fautes.txt").write_text("1.0 1 1.2.3.4 poignée de main ratée\n")
    tool.a_effacer_noeud(None)
    assert "poignée de main ratée" in (data / "fautes-historique.txt").read_text()

    class A:
        sans_cle_pq = False
        hauteur_min = 0
    tool.a_restaurer(A)
    assert not (node / "key.json").exists() and (data / "cle-en-attente.json").exists()
    assert (node / "sign_state.json").exists()
    # the key comes back only once the chain is past the last height signed
    for height in (1, 6, 501):
        monkeypatch.setattr(tool, "rpc", lambda port, path, timeout=4, h=height: {"height": h})
        with pytest.raises(SystemExit):
            tool.a_reprendre_signature(A)
        assert not (node / "key.json").exists()
    monkeypatch.setattr(tool, "rpc", lambda port, path, timeout=4: {"height": 520})
    A.hauteur_min = 530
    with pytest.raises(SystemExit):                   # nor before it has caught up with the others
        tool.a_reprendre_signature(A)
    A.hauteur_min = 515
    monkeypatch.setattr(tool, "demarre", lambda: None)
    tool.a_reprendre_signature(A)
    assert (node / "key.json").exists() and not (data / "cle-en-attente.json").exists()


def test_a_peer_seen_once_while_it_must_be_kept_out_fails_the_check():
    tool = load_tool()
    assert tool.isole([(0, 0), (2, 1)] + [(t, 0) for t in range(3, 25)], 20) is False
    assert tool.isole([(t, 0) for t in range(0, 10)], 20) is None
    assert tool.isole([(t, 0) for t in range(0, 21)], 20) is True
    # a return: all peers, caught up, held 5 s with the height growing
    samples = [(0, 2, 100), (1, 4, 99), (2, 4, 101), (3, 4, 101), (6, 4, 102), (7, 4, 103)]
    assert tool.retour_stable(samples, 4, 101) == 2
    assert tool.retour_stable([(0, 4, 101), (3, 3, 102), (4, 4, 102), (8, 4, 102)], 4, 101) is None


def test_a_rotation_must_give_three_unchanged_guaranteed_and_one_difference():
    tool = load_tool()

    def seen(same, sure, diff, unseen=0, errors=()):
        return {"identiques": same, "garanties": sure, "differentes": diff, "pas_vues": unseen, "fixees": same,
                "erreurs": list(errors)}
    assert tool.verification_conforme(seen(3, 3, 1), 1, 4, differentes=1)
    assert not tool.verification_conforme(seen(3, 2, 1), 1, 4, differentes=1)          # one not guaranteed
    assert not tool.verification_conforme(seen(2, 2, 2), 1, 4, differentes=1)          # two differences
    assert not tool.verification_conforme(seen(3, 3, 1, unseen=1), 1, 4, differentes=1)
    assert not tool.verification_conforme(seen(3, 3, 1, errors=["ERREUR : x"]), 1, 4, differentes=1)
    assert not tool.verification_conforme(seen(3, 3, 1), 0, 4, differentes=1)          # code says all is well
    assert tool.verification_conforme(seen(4, 4, 0), 0, 4, fixees=True)
    assert not tool.verification_conforme(seen(4, 3, 0), 0, 4)
    text = ("IDENTIQUE a\nIDENTIQUE b\nIDENTIQUE c\nDIFFÉRENTE d\n"
            "associations vérifiées : 3 sur 4, dont 3 garantie(s) par la signature d'un membre du comité\n")
    assert tool.lire_verification(text) == seen(3, 3, 1) | {"fixees": 0}


def test_heights_seen_together_make_a_measure_incomplete():
    tool = load_tool()
    arrived, ambiguous = tool.arrivees([(0.0, 9), (0.5, 10), (1.0, 11), (1.6, 13), (2.0, 14), (2.1, None)], 10, 14)
    assert ambiguous == [12] and 12 not in arrived and arrived[13] == 1.6 and arrived[10] == 0.5


# ----------------------------------------------------------------- the verdict

NAMES = [f"srv{n}" for n in range(1, 6)]


def complete_attempt(tentative="t2"):
    """The results of a complete attempt that went well."""
    lines = []

    def r(phase, serveur, **fields):
        lines.append(dict(fields, phase=phase, serveur=serveur, tentative=tentative, quand=1000.0))
    r("installation", "ordinateur", debut={"tentative": tentative, "pilote": "p" * 64, "outil": "a" * 40,
                                           "avant": "b" * 40, "apres": "a" * 40,
                                           "serveurs": [{"nom": n, "adresse": f"10.0.0.{i}:28600", "identite": f"id{i}"}
                                                        for i, n in enumerate(NAMES)]})
    for phase in ("0", "1", "2", "3", "4a", "4b", "4c", "4d", "4e", "6"):
        r(phase, "ordinateur", etape=f"phase {phase}")
    r("6", "ordinateur", etape="essai termine")
    for n in NAMES:
        for phase in ("0", "1", "2", "3", "4e", "6"):
            r(phase, n, mainnet={"present": True, "avance": True})
        for phase in ("1", "3", "4e", "6"):
            r(phase, n, fautes={"nom": "x", "nombre": 0, "liste": []})
        for name, phase in (("reference-1", "0"), ("reference-2", "0"), ("apres-mise-a-jour-learn", "1"), ("pinned", "3")):
            r(phase, n, mesure={"nom": name, "blocs": 160, "complete": True, "arrivee_p95_ms": 2100, "tours_manques": 0,
                                "memoire_max_mo": 180.0})
        for name in ("avant-fixation", "apres-fixation", "apres-relance", "en-pinned", "apres-rotation", "final"):
            r("2", n, associations={"nom": name, "ok": True, "identiques": 4, "garanties": 4, "differentes": 0,
                                    "erreurs": []})
        r("nettoyage", n, nettoye={"enleve": [], "reste": [], "etat_initial": True})
    for n in NAMES[:4]:
        r("4d", n, associations={"nom": "rotation-avant", "ok": True, "identiques": 3, "garanties": 3, "differentes": 1,
                                 "erreurs": []})
        r("4c", n, journal={"motif": "autre-cle", "vu": True})
        r("4e", n, journal={"motif": "sans-preuve", "vu": True})
    for name, phase in (("tenu-a-l-ecart-autre-cle", "4c"), ("tenu-a-l-ecart-rotation", "4d"),
                        ("tenu-a-l-ecart-version-d-avant", "4e")):
        r(phase, "srv5", isolement={"nom": name, "tenu": True})
    for phase in ("4b", "4c"):
        r(phase, "srv5", reprise={"hauteur": 600, "signe_jusqu_a": 550})
        r(phase, "srv5", attente={"nom": "retour-apres-reprise-de-signature", "secondes": 12.0})
    return lines


def without(lines, test):
    return [r for r in lines if not test(r)]


def test_the_verdict_needs_every_proof_of_the_last_attempt_only():
    tool = load_tool()
    good = complete_attempt()
    assert tool.verdict(good)[0] == "RÉUSSI"
    # the six situations of the review: each one is INCOMPLETE, never a success
    six = {
        "mainnet": lambda r: "mainnet" in r and r["serveur"] == "srv2" and r["phase"] == "3",
        "fautes": lambda r: "fautes" in r and r["phase"] == "4e",
        "apres-relance": lambda r: "associations" in r and r["associations"]["nom"] == "apres-relance" and r["serveur"] == "srv4",
        "4e": lambda r: r.get("etape") == "phase 4e",
        "memoire": None,
        "reference": None,
    }
    for name, test in six.items():
        lines = [json.loads(json.dumps(r)) for r in good]
        if name == "memoire":
            next(r for r in lines if "mesure" in r and r["serveur"] == "srv3" and r["mesure"]["nom"] == "pinned")["mesure"] \
                .update(complete=False, memoire_max_mo=None)
        elif name == "reference":                      # the first reference counted twice, the second absent
            for r in lines:
                if "mesure" in r and r["mesure"]["nom"] == "reference-2" and r["serveur"] == "srv1":
                    r["mesure"]["nom"] = "reference-1"
        else:
            lines = without(lines, test)
        result, reasons, _, _ = tool.verdict(lines)
        assert result == "INCOMPLET", (name, result, reasons)
    # an older complete attempt never fills the gaps of a newer one
    old = complete_attempt("t1")
    newer = without(complete_attempt("t2"), lambda r: r.get("etape") in ("phase 6", "essai termine"))
    result, reasons, _, _ = tool.verdict(old + newer)
    assert result == "INCOMPLET" and "phase 6 non faite" in reasons
    # a peer admitted while it had to be kept out: a failure
    lines = [json.loads(json.dumps(r)) for r in good]
    next(r for r in lines if "isolement" in r)["isolement"]["tenu"] = False
    assert tool.verdict(lines)[0] == "ÉCHEC"
    # a server not back to the state found before the install: a failure
    lines = [json.loads(json.dumps(r)) for r in good]
    next(r for r in lines if "nettoye" in r)["nettoye"].update(reste=["/opt/regam-essai"], etat_initial=False)
    assert tool.verdict(lines)[0] == "ÉCHEC"
    # two of the five lines naming the same machine: a failure
    lines = [json.loads(json.dumps(r)) for r in good]
    lines[0]["debut"]["serveurs"][1]["identite"] = "id0"
    assert tool.verdict(lines)[0] == "ÉCHEC"
    # a return beyond 240 s, a rotation with two differences: failures
    lines = [json.loads(json.dumps(r)) for r in good]
    next(r for r in lines if "attente" in r)["attente"]["secondes"] = 241
    assert tool.verdict(lines)[0] == "ÉCHEC"
    lines = [json.loads(json.dumps(r)) for r in good]
    next(r for r in lines if "associations" in r and r["associations"]["nom"] == "rotation-avant")["associations"] \
        .update(identiques=2, garanties=2, differentes=2)
    assert tool.verdict(lines)[0] == "ÉCHEC"


def test_the_report_exit_code_says_the_verdict(tmp_path):
    for lines, code in ((complete_attempt(), 0), (complete_attempt()[:40], 2)):
        path = tmp_path / "resultats.txt"
        path.write_text("".join("RESULTAT " + json.dumps(r, ensure_ascii=False) + "\n" for r in lines))
        done = subprocess.run(["python3", TOOL, "rapport", "--fichier", str(path)], capture_output=True, text=True)
        assert done.returncode == code, done.stdout[:800]
    bad = complete_attempt()
    bad[1]["etape"] = "autre"
    path.write_text("".join("RESULTAT " + json.dumps(r) + "\n" for r in bad))
    assert subprocess.run(["python3", TOOL, "rapport", "--fichier", str(path)], capture_output=True).returncode == 2
