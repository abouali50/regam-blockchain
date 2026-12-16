"""The multi-site trial of version 0.9.5 (docs/ESSAI-MULTISITE.md, version 4), rehearsed
on this machine: the command of the operator's computer (deploy/essai-multisite.sh) drives
five "servers", each with its own folders and ports, through a stand-in for ssh
(tests/faux_ssh.sh). The tool of a server (deploy/essai_multisite.py) runs as on a real
one, except that the nodes are plain processes: here there is no systemd, no other user,
no firewall, and the mainnet validator beside each server is a stand-in that only answers
its API. No real validator, no real key, no real server is used.

The tests of version 3 are kept here, brought to version 4; the new ones are in
tests/test_essai_multisite_v4.py.

Author: Aziz Mernissi."""
import io
import inspect
import json
import os
import re
import shutil
import subprocess
import tarfile
import time

import pytest

from tests.essai_banc import (BEFORE, ROOT, SCRIPT, TOOL, Mainnet, complete_attempt, environment, free_ports,
                              load_tool, nothing_left, repository)

needs_git = pytest.mark.skipif(shutil.which("git") is None or not os.path.isdir(os.path.join(ROOT, ".git")),
                               reason="il faut git et l'historique du dépôt")


@pytest.fixture
def trial(tmp_path):
    depot, head = repository(tmp_path)
    mainnet = Mainnet()
    env = environment(tmp_path, depot, head, mainnet)

    def run(*command, timeout=2400, script=SCRIPT, **extra):
        done = subprocess.run(["bash", script, *command], env=dict(env, **extra), capture_output=True, text=True,
                              timeout=timeout, stdin=subprocess.DEVNULL)
        return done.returncode, done.stdout + done.stderr
    try:
        yield run, tmp_path, head, mainnet
    finally:
        if (tmp_path / "ordinateur" / "courante").exists():
            run("nettoyer")
        mainnet.close()


def server(tmp_path, n):
    return tmp_path / "serveurs" / f"srv{n}"


def report_of(tmp_path):
    path = tmp_path / "ordinateur" / "rapport-essai-multisite.md"
    return path.read_text() if path.exists() else ""


@needs_git
def test_the_whole_trial_on_five_servers_of_one_machine(trial):
    run, tmp_path, head, mainnet = trial

    code, said = run("releve")
    assert code == 0 and "Les 5 serveurs peuvent recevoir l'essai." in said, said
    assert not (server(tmp_path, 1) / "opt").exists()                   # the survey installs nothing

    code, said = run("essai", "0" * 39)                                # the version tried must be given in full
    assert code != 0 and "40 chiffres" in said and not (tmp_path / "ordinateur" / "courante").exists()

    code, said = run("essai", head)
    report = report_of(tmp_path)
    assert code == 0, said[-8000:] + "\n" + report[:6000]
    assert "VERDICT : RÉUSSI" in said and "**Verdict de l'essai : RÉUSSI**" in report
    assert "RÉPÉTITION sur une seule machine" in report
    assert "ARRET" not in said and "DIVERGENCE" not in said
    for phase in ("0", "1", "2", "3", "4a", "4b", "4c", "4d", "4e", "6"):
        assert f"Phase {phase} :" in said, phase
    assert said.count(f"version {BEFORE[:12]} -> {head[:12]}, nœud relancé") == 6
    assert said.count("réglage pinned, nœud relancé ; il dit l'avoir chargé") == 5
    assert said.count("gardien démarré ; son premier regard est bon") == 5
    assert "chaque nœud n'accepte que les quatre autres, sans découverte de pairs" in said
    # a restored node signs nothing before it has caught up, then gets its key back
    assert said.count("SANS sa clé de validateur : il démarrera en observateur") == 2
    assert said.count("aucune signature de sa clé depuis la sauvegarde ; clé de validateur rendue") == 2
    # refused by the four others, three times, the chain going on with four
    assert said.count("aucun pair pendant 6 s d'observation continue : il est tenu à l'écart") == 3
    assert "1 différente(s) comme attendu" in said
    assert "refusé : il prouve une autre clé post-quantique" in said and "refusé : il ne prouve plus" in said
    # the mainnet stand-ins, read and compared at each phase
    assert said.count("même chaîne officielle sur les cinq serveurs, même bloc à la hauteur commune") == 8
    # after the clean-up, the five read again at the same moment (version 5)
    assert said.count("après le nettoyage, le validateur du mainnet suit sa chaîne") == 5
    assert "ALERTE MAINNET" not in said
    # the measures: complete, on each server, once each, 32 blocks counted for a window of 32
    for name in ("reference-1", "reference-2", "apres-mise-a-jour-learn", "pinned"):
        for n in range(1, 6):
            assert len(re.findall(rf"^\| {name} \| srv{n} \| 32 \| 32 \| .*\| oui \|$", report, re.M)) == 1, (name, n)
    assert "| final | srv3 | 4 | 4 | 0 | 0 |" in report and "| rotation-avant | srv1 | 3 | 3 | 1 | 0 |" in report
    assert "## Fautes inexpliquées\n\nAucune." in report
    # the return after the rotation is timed from the change of key: the isolation is in it
    rotation = re.search(r"^\| 4d \| retour-apres-rotation \| srv5 \| ([\d.]+) \|$", report, re.M)
    assert rotation and float(rotation.group(1)) > 6
    # cleaned, checked against the state found before the install
    assert said.count("vérifié, le serveur est revenu à son état d'avant l'essai") == 5
    nothing_left(tmp_path)
    tentative = re.search(r"tentative : (\S+)", said).group(1)
    assert f"Tentative {tentative}." in report and f"version essayée {head}" in report
    assert (tmp_path / "ordinateur" / "tentatives" / tentative / "transcription.txt").exists()

    code, again = run("rapport")
    assert code == 0 and report_of(tmp_path) == report


@needs_git
def test_a_trial_stops_by_itself_and_never_reads_as_a_success(trial):
    run, tmp_path, head, mainnet = trial

    # Something already there that the trial would take: nothing is installed anywhere,
    # and nothing is removed either.
    (server(tmp_path, 3) / "var/lib/regam-essai").mkdir(parents=True)
    code, said = run("essai", head)
    assert code != 0 and "existe déjà" in said and "Rien n'a ete installe" in said
    for n in (1, 2, 4, 5):
        assert not (server(tmp_path, n) / "opt").exists()
    code, said = run("nettoyer")
    assert code != 0 and "Aucune tentative en place" in said
    assert (server(tmp_path, 3) / "var/lib/regam-essai").exists()
    shutil.rmtree(server(tmp_path, 3) / "var")

    # A pilot that is not the one of the frozen version: stopped, everything removed, ÉCHEC.
    other = tmp_path / "autre-pilote.sh"
    other.write_text(open(SCRIPT).read() + "\n# changé\n")
    code, said = run("essai", head, script=str(other))
    assert code == 1 and "ce pilote n'est pas celui de la version" in said and "VERDICT : ÉCHEC" in said, said[-3000:]
    nothing_left(tmp_path)

    # Phase 0 only, then the operator's computer goes silent: each watchdog stops its node.
    code, said = run("essai", head, REGAM_ESSAI_JUSQUA="0")
    assert code == 2 and "Phase 0 :" in said and "Phase 1 :" not in said, said[-4000:]
    deadline = time.time() + 120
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
    assert "« phase 1 » absent" in report_of(tmp_path)
    code, said = run("nettoyer")
    assert code == 0 and said.count("vérifié, le serveur est revenu à son état d'avant l'essai") == 5, said
    assert said.count("ALARME GARDÉE POUR LE VERDICT") >= 5
    nothing_left(tmp_path)
    code, said = run("rapport")                                        # the alarms are kept until the verdict
    assert code == 1 and "VERDICT : ÉCHEC" in said and "alarme du gardien" in report_of(tmp_path)


@needs_git
def test_an_install_cut_short_is_cleaned_up_from_its_inventory(tmp_path):
    depot, head = repository(tmp_path)
    root = tmp_path / "srv"
    env = dict(os.environ, ESSAI_RACINE=str(root), ESSAI_SANS_SYSTEMD="1", ESSAI_PORT=str(free_ports() + 20),
               ESSAI_TENTATIVE="t-coupee", ESSAI_NOM="srv1")

    def tool(*args, **extra):
        return subprocess.run(["python3", TOOL, *args], env=dict(env, **extra), capture_output=True, text=True)
    install = ("installer", "--depot", depot, "--outil", head, "--avant", BEFORE, "--apres", head,
               "--sources", "127.0.0.1,127.0.0.1,127.0.0.1,127.0.0.1")
    done = tool(*install, ESSAI_PANNE_APRES="dossiers")
    assert done.returncode != 0
    inventory = json.loads((root / "var/lib/regam-essai.inventaire.json").read_text())
    assert [c["genre"] for c in inventory["crees"]] == ["dossier", "dossier"] and inventory["tentative"] == "t-coupee"
    assert (root / "opt/regam-essai").exists()
    again = tool(*install)                                              # not cleaned yet: refused
    assert again.returncode != 0 and "existe déjà" in again.stderr
    done = tool("nettoyer", ESSAI_TENTATIVE="t-autre")                  # another attempt may not clean it
    assert done.returncode != 0 and "rien n'est enlevé" in done.stderr and (root / "opt/regam-essai").exists()
    (root / "opt/regam-essai/.essai-multisite").write_text("autre-tentative\n")
    done = tool("nettoyer")
    assert done.returncode != 0 and "pas la marque de cette tentative" in done.stderr
    assert (root / "opt/regam-essai").exists() and not (root / "var/lib/regam-essai").exists()
    assert (root / "var/lib/regam-essai.inventaire.json").exists()      # kept, since the clean-up failed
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
    source, pilot = open(TOOL).read(), open(SCRIPT).read()
    for word in ("temoin", "pluie", "28610", "28611", "PLUIES"):
        assert word not in source and word not in pilot, word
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
    assert tool.MEMOIRE_NOEUD_MO + tool.MEMOIRE_GARDIEN_MO + tool.MEMOIRE_AUX_MO + tool.GARDIEN_RESERVE <= tool.MEMOIRE_MIN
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
            tool.garde_fous(tentative=False)


def test_only_the_pilot_renews_the_presence_signal(tmp_path, monkeypatch):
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
    for _ in range(267):                                  # the 800 s measure of the review of version 2
        tool.garde_fous(tentative=False)
    assert beat.stat().st_mtime == before
    monkeypatch.setattr(tool, "MAINNET_ATTENDU", False)
    monkeypatch.setattr(tool, "GARDIEN_RESERVE", 1)
    assert "depuis 800 s" in tool.gardien_regarde({"tentative": "t"})


def status_of(height, **changes):
    return dict({"height": height, "chain_id": 7342, "genesis_hash": Mainnet.GENESE, "is_validator": True, "peers": 4},
                **changes)


def test_the_watchdog_stops_the_trial_on_every_bad_sign(tmp_path, monkeypatch):
    tool = load_tool()
    beat = tmp_path / "battement.json"
    answer = {"status": status_of(10)}
    monkeypatch.setattr(tool, "MAINNET_ATTENDU", True)
    monkeypatch.setattr(tool, "SANS_SYSTEMD", True)
    monkeypatch.setattr(tool, "BATTEMENT", str(beat))
    monkeypatch.setattr(tool, "DONNEES", str(tmp_path / "absent"))
    monkeypatch.setattr(tool, "GARDIEN_MAINNET", 40.0)
    monkeypatch.setattr(tool, "GARDIEN_SILENCE", 600.0)
    monkeypatch.setattr(tool, "GARDIEN_RESERVE", 1)
    monkeypatch.setattr(tool, "rpc", lambda port, path, timeout=4: answer["status"])

    def signal(age=0, tentative="t"):
        beat.write_text(json.dumps({"tentative": tentative, "quand": 1000.0 - age}))
    signal()
    memo = {"tentative": "t"}
    assert tool.gardien_regarde(memo, now=0, wall=1000) is None
    answer["status"] = status_of(11)
    assert tool.gardien_regarde(memo, now=30, wall=1000) is None
    assert tool.gardien_regarde(memo, now=69, wall=1000) is None
    assert "reste à la hauteur 11 depuis 40 s" in tool.gardien_regarde(memo, now=70, wall=1000)
    memo, answer["status"] = {"tentative": "t"}, status_of(500)
    assert tool.gardien_regarde(memo, now=0, wall=1000) is None
    answer["status"] = status_of(499)
    assert "RECULE" in tool.gardien_regarde(memo, now=1, wall=1000)
    memo, answer["status"] = {"tentative": "t"}, None
    assert tool.gardien_regarde(memo, now=0, wall=1000) is None
    assert "ne répond plus" in tool.gardien_regarde(memo, now=40, wall=1000)
    answer["status"] = status_of(50)
    beat.unlink()
    assert "aucun signal de présence" in tool.gardien_regarde({"tentative": "t"}, now=0, wall=1000)
    beat.write_text("{pas du json")
    assert "illisible" in tool.gardien_regarde({"tentative": "t"}, now=0, wall=1000)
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
    monkeypatch.setattr(tool, "gardien_arrete_noeud", lambda: stopped.append(True) or True)
    monkeypatch.setattr(tool, "ALARME", str(tmp_path / "absent" / "alarme.txt"))
    tool.gardien_arrete_tout("essai")
    assert stopped == [True] and "n'a pas pu être écrite" in capsys.readouterr().out
    data = tmp_path / "var/lib/regam-essai"
    data.mkdir(parents=True)
    (data / "alarme.txt").write_text("arrêté")
    monkeypatch.setattr(tool, "DONNEES", str(data))
    monkeypatch.setattr(tool, "ALARME", str(data / "alarme.txt"))
    monkeypatch.setattr(tool, "GARDIEN_VU", str(data / "gardien-vu.json"))
    monkeypatch.setattr(tool, "inventaire_valide", lambda: {"tentative": "t"})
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
    inventory.write_text(json.dumps({"tentative": "t", "identite": tool.identite(), "crees": []}))
    monkeypatch.setattr(tool, "DONNEES", str(data))
    monkeypatch.setattr(tool, "INVENTAIRE", str(inventory))
    monkeypatch.setattr(tool, "ALARME", str(data / "alarme.txt"))
    monkeypatch.setattr(tool, "TENTATIVE", "t")
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    monkeypatch.setattr(tool, "gardien_actif", lambda: False)
    with pytest.raises(SystemExit):
        tool.garde_fous()
    tool.garde_fous(gardien=False)
    monkeypatch.setattr(tool, "gardien_actif", lambda: True)
    tool.garde_fous()


def backup_bench(tmp_path, monkeypatch, tool):
    """A trial node folder with a signing state that says 501, the tool pointed at it."""
    data = tmp_path / "var/lib/regam-essai"
    node = data / "noeud"
    node.mkdir(parents=True)
    for name in ("node_key.json", "node_pq_key.json", "pq_pins.json", "config.json", "genesis.json"):
        (node / name).write_text(json.dumps({"fichier": name}))
    (node / "key.json").write_text(json.dumps({"address": "RGcle"}))
    (node / "sign_state.json").write_text(json.dumps({"signed": [[499, 0, 1, "aa"], [501, 0, 2, "bb"]], "height": 501,
                                                      "locked_hash": None, "locked_round": 0}))
    for name, value in (("DONNEES", data), ("NOEUD", node), ("SAUVEGARDE", data / "sauvegarde.tar"),
                        ("MANIFESTE", data / "sauvegarde.json"), ("DEMARRAGES", data / "demarrages.json"),
                        ("CLE_EN_ATTENTE", data / "cle-en-attente.json"), ("HISTORIQUE", data / "fautes-historique.txt"),
                        ("RELANCE", data / "relance.json"), ("ALARME", data / "alarme.txt")):
        monkeypatch.setattr(tool, name, str(value))
    monkeypatch.setattr(tool, "garde_fous", lambda **kw: None)
    monkeypatch.setattr(tool, "_pid", lambda name: None)
    monkeypatch.setattr(tool, "actif", lambda: False)
    monkeypatch.setattr(tool, "a_nous", lambda path: None)
    monkeypatch.setattr(tool, "demarre", lambda: None)
    monkeypatch.setattr(tool, "rpc", lambda port, path, timeout=4: {"height": 500} if path == "/status" else None)
    tool.ecrit_json(str(data / "demarrages.json"), {"n": 3})
    return data, node


def test_a_backup_is_checked_whole_and_valid_and_a_restore_cannot_sign_first(tmp_path, monkeypatch):
    tool = load_tool()
    data, node = backup_bench(tmp_path, monkeypatch, tool)
    tool.a_sauvegarder(None)
    manifest = json.loads((data / "sauvegarde.json").read_text())
    assert manifest["signe_jusqu_a"] == 501 and manifest["demarrages"] == 3
    tool.ecrit_json(str(data / "demarrages.json"), {"n": 4})          # started again since: no longer valid
    with pytest.raises(SystemExit):
        tool.a_effacer_noeud(None)
    assert node.exists()
    tool.ecrit_json(str(data / "demarrages.json"), {"n": 3})
    good = (data / "sauvegarde.tar").read_bytes()
    (data / "sauvegarde.tar").write_bytes(good[:515] + bytes([good[515] ^ 1]) + good[516:])
    with pytest.raises(SystemExit):
        tool.a_effacer_noeud(None)
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar, tarfile.open(fileobj=io.BytesIO(good)) as src:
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
    (node / "fautes.txt").write_text("1.0 1 1.2.3.4 poignée de main ratée\n")
    tool.a_effacer_noeud(None)
    assert "poignée de main ratée" in (data / "fautes-historique.txt").read_text()

    class A:
        sans_cle_pq = False
    tool.a_restaurer(A)
    assert not (node / "key.json").exists() and (data / "cle-en-attente.json").exists()
    assert (node / "sign_state.json").exists()


def test_a_peer_seen_once_while_it_must_be_kept_out_fails_the_check():
    tool = load_tool()
    assert tool.isole([(0, 0), (2, 1)] + [(t, 0) for t in range(3, 25)], 20) is False
    assert tool.isole([(t, 0) for t in range(0, 10)], 20) is None
    assert tool.isole([(t, 0) for t in range(0, 21)], 20) is True
    samples = [(0, 2, 100), (1, 4, 99), (2, 4, 101), (3, 4, 101), (4, 4, 101), (5, 4, 102), (6, 4, 102), (7, 4, 103)]
    assert tool.retour_stable(samples, 4, 101) == 7
    assert tool.retour_stable([(0, 4, 101), (1, 3, 102), (2, 4, 102), (3, 4, 102), (4, 4, 102), (5, 4, 102), (6, 4, 102)],
                             4, 101) is None


def test_a_rotation_must_give_three_unchanged_guaranteed_and_one_difference():
    tool = load_tool()

    def seen(same, sure, diff, unseen=0, errors=()):
        return {"identiques": same, "garanties": sure, "differentes": diff, "pas_vues": unseen, "fixees": same,
                "erreurs": list(errors)}
    assert tool.verification_conforme(seen(3, 3, 1), 1, 4, differentes=1)
    assert not tool.verification_conforme(seen(3, 2, 1), 1, 4, differentes=1)
    assert not tool.verification_conforme(seen(2, 2, 2), 1, 4, differentes=1)
    assert not tool.verification_conforme(seen(3, 3, 1, unseen=1), 1, 4, differentes=1)
    assert not tool.verification_conforme(seen(3, 3, 1, errors=["ERREUR : x"]), 1, 4, differentes=1)
    assert not tool.verification_conforme(seen(3, 3, 1), 0, 4, differentes=1)
    assert tool.verification_conforme(seen(4, 4, 0), 0, 4, fixees=True)
    assert not tool.verification_conforme(seen(4, 3, 0), 0, 4)
    text = ("IDENTIQUE a\nIDENTIQUE b\nIDENTIQUE c\nDIFFÉRENTE d\n"
            "associations vérifiées : 3 sur 4, dont 3 garantie(s) par la signature d'un membre du comité\n")
    assert tool.lire_verification(text) == seen(3, 3, 1) | {"fixees": 0}


def test_heights_seen_together_make_a_measure_incomplete():
    tool = load_tool()
    arrived, ambiguous = tool.arrivees([(0.0, 9), (0.5, 10), (1.0, 11), (1.6, 13), (2.0, 14), (2.1, None)], 10, 14)
    assert ambiguous == [12] and 12 not in arrived and arrived[13] == 1.6 and arrived[10] == 0.5


def test_the_verdict_needs_every_proof_of_the_last_attempt_only():
    tool = load_tool()
    good = complete_attempt(tool)
    result, reasons, _, _ = tool.verdict(good)
    assert result == "RÉUSSI", reasons

    def copy():
        return [json.loads(json.dumps(r)) for r in good]
    # the six situations of the review of version 2
    lines = [r for r in copy() if not ("mainnet" in r and r["serveur"] == "srv2" and r["phase"] == "3")]
    assert tool.verdict(lines)[0] == "INCOMPLET"
    lines = [r for r in copy() if not ("fautes" in r and r["phase"] == "4e")]
    assert tool.verdict(lines)[0] == "INCOMPLET"
    lines = [r for r in copy() if not ("associations" in r and r["associations"]["nom"] == "apres-relance"
                                       and r["serveur"] == "srv4")]
    assert tool.verdict(lines)[0] == "INCOMPLET"
    lines = [r for r in copy() if r.get("etape") != "phase 4e"]
    assert tool.verdict(lines)[0] == "INCOMPLET"
    lines = copy()
    next(r for r in lines if "mesure" in r and r["serveur"] == "srv3" and r["mesure"]["nom"] == "pinned")["mesure"] \
        .update(complete=False, memoire_max_mo=None)
    assert tool.verdict(lines)[0] == "INCOMPLET"
    lines = copy()
    for r in lines:
        if "mesure" in r and r["mesure"]["nom"] == "reference-2" and r["serveur"] == "srv1":
            r["mesure"]["nom"] = "reference-1"
    assert tool.verdict(lines)[0] == "INCOMPLET"
    # an older complete attempt never fills the gaps of a newer one
    newer = [r for r in complete_attempt(tool, "t3") if r.get("etape") not in ("phase 6", "essai termine")]
    result, reasons, _, _ = tool.verdict(good + newer)
    assert result == "INCOMPLET" and any("phase 6" in x for x in reasons)
    lines = copy()
    next(r for r in lines if "isolement" in r)["isolement"]["tenu"] = False
    assert tool.verdict(lines)[0] == "ÉCHEC"
    lines = copy()
    next(r for r in lines if "nettoye" in r)["nettoye"].update(reste=["/opt/regam-essai"], etat_initial=False)
    assert tool.verdict(lines)[0] == "ÉCHEC"
    lines = copy()
    lines[0]["debut"]["serveurs"][1]["identite"] = "id0"
    assert tool.verdict(lines)[0] == "ÉCHEC"


def test_the_report_exit_code_says_the_verdict(tmp_path):
    tool = load_tool()
    path = tmp_path / "resultats.txt"
    full = complete_attempt(tool)
    for lines, code in ((full, 0), (full[:40], 2)):
        path.write_text("".join("RESULTAT " + json.dumps(r, ensure_ascii=False) + "\n" for r in lines))
        done = subprocess.run(["python3", TOOL, "rapport", "--fichier", str(path)], capture_output=True, text=True)
        assert done.returncode == code, done.stdout[:1500]
    bad = [json.loads(json.dumps(r)) for r in full]
    next(r for r in bad if "isolement" in r)["isolement"]["tenu"] = False
    path.write_text("".join("RESULTAT " + json.dumps(r) + "\n" for r in bad))
    assert subprocess.run(["python3", TOOL, "rapport", "--fichier", str(path)], capture_output=True).returncode == 1
