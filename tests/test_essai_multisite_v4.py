"""Regression tests of version 4 of the multi-site trial (docs/ESSAI-MULTISITE.md): one or
more for each observation of the review of version 3. Rehearsals run on this machine only,
with stand-ins for ssh and for the mainnet validator; no real server, validator or key.

Author: Aziz Mernissi."""
import fcntl
import json
import os
import re
import shutil
import signal
import subprocess
import time

import pytest

from tests.essai_banc import (BEFORE, FAUX_SSH, NAMES, ROOT, SCRIPT, TOOL, Mainnet, complete_attempt, environment,
                              load_tool, nothing_left, repository)
from tests.test_essai_multisite import backup_bench, status_of

needs_git = pytest.mark.skipif(shutil.which("git") is None or not os.path.isdir(os.path.join(ROOT, ".git")),
                               reason="il faut git et l'historique du dépôt")


@pytest.fixture
def bench(tmp_path):
    depot, head = repository(tmp_path)
    mainnet = Mainnet()
    env = environment(tmp_path, depot, head, mainnet)

    def start(*command, script=SCRIPT, **extra):
        return subprocess.Popen(["bash", script, *command], env=dict(env, **extra), stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True, stdin=subprocess.DEVNULL)

    def run(*command, timeout=1800, **extra):
        p = start(*command, **extra)
        out, _ = p.communicate(timeout=timeout)
        return p.returncode, out
    try:
        yield run, start, tmp_path, head, mainnet, env
    finally:
        if (tmp_path / "ordinateur" / "courante").exists():
            run("nettoyer")
        mainnet.close()


def transcription(tmp_path):
    folders = sorted((tmp_path / "ordinateur" / "tentatives").glob("*"), key=os.path.getmtime)
    return (folders[-1] / "transcription.txt").read_text() if folders else ""


def wait_for(test, seconds, what):
    limit = time.time() + seconds
    while time.time() < limit:
        if test():
            return
        time.sleep(0.5)
    raise AssertionError(f"jamais vu : {what}")


def beat_of(tmp_path, n=1):
    path = tmp_path / "serveurs" / f"srv{n}" / "var/lib/regam-essai/battement.json"
    try:
        return json.loads(path.read_text())["quand"]
    except (OSError, ValueError):
        return None


def ssh_wrapper(tmp_path, body):
    """A stand-in for ssh that does `body` first (bash), then plays the fake ssh."""
    path = tmp_path / "ssh-enveloppe.sh"
    path.write_text("#!/usr/bin/env bash\n" + body + f"\nexec bash {FAUX_SSH} \"$@\"\n")
    return f"bash {path}"


# ================================================================= 1. the presence signal

@needs_git
def test_1_the_signal_dies_with_the_pilot_and_the_watchdogs_stop_the_trial(bench):
    run, start, tmp_path, head, mainnet, env = bench
    pilot = start("essai", head)
    wait_for(lambda: "Phase 0 :" in transcription(tmp_path), 300, "phase 0")
    pilot.send_signal(signal.SIGKILL)                 # the pilot dies without a word
    pilot.wait()
    killed = time.time()
    time.sleep(8)
    last = beat_of(tmp_path)
    assert last is not None and last <= killed + 2.5, "le signal a continué après la mort du pilote"
    time.sleep(4)
    assert beat_of(tmp_path) == last
    alarms = [tmp_path / "serveurs" / f"srv{n}" / "var/lib/regam-essai/alarme.txt" for n in range(1, 6)]
    wait_for(lambda: all(a.exists() for a in alarms), 90, "les cinq alarmes")
    code, said = run("nettoyer")
    assert code == 0, said
    nothing_left(tmp_path)


@needs_git
def test_1_every_send_of_the_signal_is_checked(bench):
    run, start, tmp_path, head, mainnet, env = bench
    flag = tmp_path / "srv2-muet"
    wrapper = ssh_wrapper(tmp_path, f'case "$*" in *ESSAI_NOM=srv2*battement*) [ ! -e "{flag}" ] || exit 255 ;; esac')
    flag.write_text("")                                 # refused from the first send
    code, said = run("essai", head, REGAM_SSH=wrapper)
    assert code == 1 and "premier signal refuse par srv2" in said and "VERDICT : ÉCHEC" in said, said[-3000:]
    nothing_left(tmp_path)
    flag.unlink()                                       # then refused three times in a row during phase 0
    pilot = start("essai", head, REGAM_SSH=wrapper, REGAM_ESSAI_BATTEMENT_S="1")
    wait_for(lambda: "Phase 0 :" in transcription(tmp_path), 300, "phase 0")
    flag.write_text("")
    out, _ = pilot.communicate(timeout=600)
    assert pilot.returncode == 1 and "n arrive plus a srv2 (trois fois de suite)" in out and "VERDICT : ÉCHEC" in out, out[-3000:]
    nothing_left(tmp_path)


@needs_git
def test_1_a_blocked_pilot_sends_no_more_signal(bench):
    run, start, tmp_path, head, mainnet, env = bench
    code, said = run("essai", head, REGAM_ESSAI_BLOQUE_S="4", REGAM_ESSAI_BLOCS="60", ESSAI_GARDIEN_SILENCE_S="12")
    assert code == 1 and "VERDICT : ÉCHEC" in said, said[-3000:]
    assert "aucun signal de l'ordinateur de l'opérateur" in said and "ALARME GARDÉE POUR LE VERDICT" in said
    nothing_left(tmp_path)


# ================================================================= 2. the mainnet

def test_2_the_mainnet_must_be_the_mainnet_a_validator_with_peers():
    tool = load_tool()
    good = {"present": True, "service": True, "hauteur": 10, "numero": 7342, "genese": tool.MAINNET_GENESE,
            "siege": True, "pairs": 4}
    assert tool.mainnet_defauts(good) == []
    for change, said in (({"service": False}, "ne tourne pas"), ({"hauteur": None}, "ne répond pas"),
                         ({"numero": 999}, "pas sur le mainnet"), ({"genese": "00"}, "genèse"),
                         ({"siege": False}, "pas validateur"), ({"pairs": 0}, "aucun pair")):
        wrong = tool.mainnet_defauts(dict(good, **change))
        assert wrong and said in " ".join(wrong), change


def test_2_the_watchdog_sees_another_chain_a_lost_seat_and_no_peer(tmp_path, monkeypatch):
    tool = load_tool()
    beat = tmp_path / "battement.json"
    beat.write_text(json.dumps({"tentative": "t", "quand": 1000.0}))
    answer = {}
    monkeypatch.setattr(tool, "MAINNET_ATTENDU", True)
    monkeypatch.setattr(tool, "SANS_SYSTEMD", True)
    monkeypatch.setattr(tool, "BATTEMENT", str(beat))
    monkeypatch.setattr(tool, "GARDIEN_RESERVE", 1)
    monkeypatch.setattr(tool, "DONNEES", str(tmp_path / "absent"))
    monkeypatch.setattr(tool, "rpc", lambda port, path, timeout=4: answer["s"])
    for change, said in (({"chain_id": 999}, "autre chaîne"), ({"genesis_hash": "00" * 32}, "autre chaîne"),
                         ({"is_validator": False}, "n'est plus validateur")):
        answer["s"] = status_of(10, **change)
        assert said in tool.gardien_regarde({"tentative": "t"}, now=0, wall=1000), change
    memo = {"tentative": "t"}
    answer["s"] = status_of(10, peers=0)
    assert tool.gardien_regarde(memo, now=0, wall=1000) is None
    answer["s"] = status_of(11, peers=0)
    assert "aucun pair depuis 40 s" in tool.gardien_regarde(memo, now=40, wall=1000)


def test_2_the_five_mainnet_validators_must_agree(monkeypatch, capsys):
    tool = load_tool()
    monkeypatch.setattr(tool, "TENTATIVE", "t")
    monkeypatch.setattr(tool, "PHASE", "0")

    def readings(hashes):
        lines = []
        for n, h in zip(NAMES, hashes):
            lines.append("RESULTAT " + json.dumps({"serveur": n, "tentative": "t", "phase": "0", "mainnet": {
                "present": True, "avance": True, "genese": tool.MAINNET_GENESE, "hauteur": 100,
                "recents": {"99": "x", "100": h}}}))
        return "\n".join(lines) + "\n"

    class A:
        serveurs = 5
    import io as _io
    monkeypatch.setattr("sys.stdin", _io.StringIO(readings(["a"] * 5)))
    tool.a_comparer_mainnet(A)
    monkeypatch.setattr("sys.stdin", _io.StringIO(readings(["a", "a", "b", "a", "a"])))
    with pytest.raises(SystemExit):
        tool.a_comparer_mainnet(A)
    assert "pas le même bloc" in capsys.readouterr().err


@needs_git
@pytest.mark.parametrize("mode,said", [("observateur", "il n'est pas validateur"), ("seul", "il n'a aucun pair"),
                                       ("autre-chaine", "pas sur le mainnet"), ("autre-genese", "genèse")])
def test_2_nothing_is_installed_beside_a_wrong_mainnet(bench, mode, said):
    run, start, tmp_path, head, mainnet, env = bench
    mainnet.mode = mode
    code, out = run("releve")
    assert code == 1 and said in out and "OBSTACLE : mainnet" in out, out
    code, out = run("essai", head)
    assert code == 1 and "Rien n'a ete installe" in out
    assert not (tmp_path / "serveurs" / "srv1" / "opt").exists()


# ================================================================= 3. the watchdog

def watchdog_bench(tmp_path, monkeypatch, tool):
    data = tmp_path / "var/lib/regam-essai"
    data.mkdir(parents=True)
    inventory = tmp_path / "inv.json"
    inventory.write_text(json.dumps({"tentative": "t", "identite": tool.identite(), "crees": []}))
    for name, value in (("DONNEES", data), ("INVENTAIRE", inventory), ("GARDIEN_VU", data / "gardien-vu.json"),
                        ("ALARME", data / "alarme.txt"), ("NOEUD", data / "noeud")):
        monkeypatch.setattr(tool, name, str(value))
    monkeypatch.setattr(tool, "gardien_vivant", lambda: True)
    return data


def test_3_a_watchdog_counts_only_if_it_looked_recently_saw_nothing_wrong_and_watches_this_attempt(tmp_path, monkeypatch):
    tool = load_tool()
    data = watchdog_bench(tmp_path, monkeypatch, tool)
    assert not tool.gardien_actif()                            # never looked
    for vu, ok in (({"quand": time.time(), "ok": True, "tentative": "t"}, True),
                   ({"quand": time.time() - 60, "ok": True, "tentative": "t"}, False),
                   ({"quand": time.time(), "ok": False, "tentative": "t"}, False),
                   ({"quand": time.time(), "ok": True, "tentative": "autre"}, False)):
        (data / "gardien-vu.json").write_text(json.dumps(vu))
        assert tool.gardien_actif() is ok, vu
    monkeypatch.setattr(tool, "gardien_vivant", lambda: False)
    (data / "gardien-vu.json").write_text(json.dumps({"quand": time.time(), "ok": True, "tentative": "t"}))
    assert not tool.gardien_actif()


def test_3_no_node_starts_before_a_good_look_of_the_watchdog(tmp_path, monkeypatch):
    tool = load_tool()
    watchdog_bench(tmp_path, monkeypatch, tool)
    monkeypatch.setattr(tool, "actif", lambda: False)
    with pytest.raises(SystemExit):
        tool.demarre()


def test_3_the_watchdog_takes_its_attempt_from_the_inventory(tmp_path, monkeypatch):
    tool = load_tool()
    data = watchdog_bench(tmp_path, monkeypatch, tool)
    (tmp_path / "inv.json").write_text(json.dumps({"tentative": "t", "identite": "autre-machine", "crees": []}))
    stopped, said = [], []
    monkeypatch.setattr(tool, "gardien_arrete_noeud", lambda: stopped.append(1) or True)
    monkeypatch.setattr(tool, "_pid", lambda name: None)

    def sleep(_):
        said.append((data / "alarme.txt").read_text())
        shutil.rmtree(data)
    monkeypatch.setattr(tool.time, "sleep", sleep)
    tool.a_gardien(None)
    assert stopped and "inventaire absent, abîmé ou d'une autre machine" in said[0]


def test_3_a_node_that_does_not_stop_is_said(tmp_path, monkeypatch, capsys):
    tool = load_tool()
    monkeypatch.setattr(tool, "SANS_SYSTEMD", True)
    monkeypatch.setattr(tool, "_pid", lambda name: 999999)
    monkeypatch.setattr(tool.os, "kill", lambda pid, sig: None)
    monkeypatch.setattr(tool, "ALARME", str(tmp_path / "alarme.txt"))
    assert tool.gardien_arrete_noeud(wait=0.3) is False
    assert tool.gardien_arrete_tout("essai") is False
    assert "NE S'ARRÊTE PAS" in (tmp_path / "alarme.txt").read_text()


# ================================================================= 4. clean-up and ownership

def owned_root(tmp_path, tentative, identity=None):
    """A machine (a root folder) where attempt `tentative` is installed, by its inventory."""
    root = tmp_path / "srv"
    env = dict(os.environ, ESSAI_RACINE=str(root), ESSAI_SANS_SYSTEMD="1", ESSAI_NOM="srv1")
    if identity is None:
        identity = subprocess.run(["python3", TOOL, "identite"], env=env, capture_output=True,
                                  text=True).stdout.split()[-1]
    for path in (root / "opt/regam-essai", root / "var/lib/regam-essai"):
        path.mkdir(parents=True)
        (path / ".essai-multisite").write_text(tentative + "\n")
    inventory = {"tentative": tentative, "identite": identity, "crees": [
        {"genre": "dossier", "nom": str(root / "var/lib/regam-essai")}, {"genre": "dossier", "nom": str(root / "opt/regam-essai")}],
        "avant_installation": {"unites": [], "utilisateur": False, "ufw": [], "nft": False, "ports_libres": [True, True],
                               "dossiers": [False, False]}}
    (root / "var/lib/regam-essai.inventaire.json").write_text(json.dumps(inventory))
    return root, env


def test_4_an_attempt_changes_nothing_of_another_attempt(tmp_path):
    root, env = owned_root(tmp_path, "t3")
    for action in (["nettoyer"], ["arreter"], ["battement"], ["demarrer"]):
        done = subprocess.run(["python3", TOOL, *action], env=dict(env, ESSAI_TENTATIVE="t2"), capture_output=True,
                              text=True)
        assert done.returncode != 0 and "rien n'est" in done.stderr, (action, done.stderr)
    assert (root / "opt/regam-essai").exists() and (root / "var/lib/regam-essai").exists()
    # a wait of the tool left behind by a stopped attempt: the clean-up stops it too
    left = subprocess.Popen(["python3", "-c", "import time; time.sleep(120)",
                             str(root / "opt/regam-essai/outil/deploy/essai_multisite.py"), "mesurer"])
    try:
        done = subprocess.run(["python3", TOOL, "nettoyer"], env=dict(env, ESSAI_TENTATIVE="t3"), capture_output=True,
                              text=True)
        assert done.returncode == 0, done.stderr
        assert left.wait(timeout=10) != 0
    finally:
        left.kill()
    assert not (root / "opt/regam-essai").exists()


def test_4_an_inventory_of_another_machine_changes_nothing(tmp_path):
    root, env = owned_root(tmp_path, "t3", identity="une-autre-machine")
    done = subprocess.run(["python3", TOOL, "nettoyer"], env=dict(env, ESSAI_TENTATIVE="t3"), capture_output=True, text=True)
    assert done.returncode != 0 and "pas celui de cette machine" in done.stderr
    assert (root / "opt/regam-essai").exists()


def test_4_two_installs_or_clean_ups_at_once_are_refused(tmp_path):
    root, env = owned_root(tmp_path, "t3")
    (root / "run").mkdir()
    with open(root / "run/regam-essai.verrou", "w") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        done = subprocess.run(["python3", TOOL, "nettoyer"], env=dict(env, ESSAI_TENTATIVE="t3"), capture_output=True,
                              text=True)
    assert done.returncode != 0 and "une autre installation ou un autre nettoyage" in done.stderr
    assert (root / "opt/regam-essai").exists()


@needs_git
def test_4_a_survey_cut_short_cleans_nothing(bench):
    run, start, tmp_path, head, mainnet, env = bench
    log = tmp_path / "commandes.txt"
    wrapper = ssh_wrapper(tmp_path, f'printf "%s\\n" "$*" >> "{log}"; case "$*" in *releve*) sleep 4 ;; esac')
    pilot = start("releve", REGAM_SSH=wrapper)
    wait_for(lambda: log.exists(), 30, "la première commande")
    pilot.send_signal(signal.SIGINT)
    pilot.communicate(timeout=60)
    time.sleep(1)
    sent = log.read_text()
    assert "releve" in sent and "nettoyer" not in sent and "installer" not in sent


def test_4_the_pilot_never_takes_the_tool_of_main_and_runs_once_at_a_time(tmp_path):
    pilot = open(SCRIPT).read()
    assert "refs/heads/main" not in pilot and "commits/main" not in pilot and "derniere_version" not in pilot
    servers = tmp_path / "serveurs.txt"
    servers.write_text("".join(f"srv{n} root@127.0.0.1\n" for n in range(1, 6)))
    env = dict(os.environ, REGAM_SERVEURS=str(servers), REGAM_ESSAI_DOSSIER=str(tmp_path / "ordinateur"))
    done = subprocess.run(["bash", SCRIPT, "nettoyer"], env=env, capture_output=True, text=True)
    assert done.returncode != 0 and "Aucune tentative en place" in done.stderr
    done = subprocess.run(["bash", SCRIPT, "nettoyer", "20261216-000000-1"], env=env, capture_output=True, text=True)
    assert done.returncode != 0 and "rien n'est fait" in done.stderr
    (tmp_path / "ordinateur" / "verrou").mkdir(parents=True, exist_ok=True)
    (tmp_path / "ordinateur" / "verrou" / "pid").write_text(str(os.getpid()))
    done = subprocess.run(["bash", SCRIPT, "nettoyer", "20261216-000000-1"], env=env, capture_output=True, text=True)
    assert done.returncode != 0 and "Une autre commande de l'essai tourne deja" in done.stderr


# ================================================================= 5. restore and signing

@pytest.fixture
def restored(tmp_path, monkeypatch):
    """A node backed up at signed height 501, erased, restored as an observer; the chain
    answers through `chain` (height, observer, blocks and their signers)."""
    tool = load_tool()
    data, node = backup_bench(tmp_path, monkeypatch, tool)
    tool.a_sauvegarder(None)
    tool.a_effacer_noeud(None)

    class A:
        sans_cle_pq = False
    tool.a_restaurer(A)
    chain = {"height": 560, "observer": True, "signers": {}}

    def rpc(port, path, timeout=4):
        if path == "/status":
            return {"height": chain["height"], "is_validator": not chain["observer"]}
        h = int(path.rsplit("/", 1)[1])
        return {"hash": f"bloc{h}", "signers": chain["signers"].get(h, ["RGautre"])}
    monkeypatch.setattr(tool, "rpc", rpc)

    class R:
        hauteur_min = 555
        delai = 0.5
        bloc = ["555:bloc555"] * 4
    return tool, data, node, chain, R


def key_given_back(tool, R, node):
    try:
        tool.a_reprendre_signature(R)
    except SystemExit:
        pass
    return (node / "key.json").exists()


def test_5_the_key_comes_back_only_when_everything_holds(restored):
    tool, data, node, chain, R = restored
    assert key_given_back(tool, R, node)


def test_5_an_unreadable_manifest_keeps_the_node_an_observer(restored):
    tool, data, node, chain, R = restored
    chain["height"] = 500
    (data / "sauvegarde.json").write_text("{illisible")
    assert not key_given_back(tool, R, node)
    assert (data / "cle-en-attente.json").exists()


def test_5_a_key_changed_after_the_restore_is_refused(restored):
    tool, data, node, chain, R = restored
    (data / "cle-en-attente.json").write_text(json.dumps({"address": "RGcle", "secret": "autre"}))
    assert not key_given_back(tool, R, node)


@pytest.mark.parametrize("case", ["hauteur-500", "hauteur-501", "trop-peu-de-blocs", "pas-observateur", "trois-blocs", "blocs-differents",
                                  "bloc-ancien", "mon-bloc-different", "autre-signataire", "etat-signe-apres",
                                  "derriere-les-autres"])
def test_5_any_doubt_keeps_the_node_an_observer(restored, case):
    tool, data, node, chain, R = restored
    if case == "hauteur-500":
        chain["height"] = 500
    elif case == "hauteur-501":
        chain["height"] = 501
    elif case == "trop-peu-de-blocs":                       # 502 to 505: four blocks since the backup
        chain["height"], R.hauteur_min, R.bloc = 505, 503, ["503:bloc503"] * 4
    elif case == "pas-observateur":
        chain["observer"] = False
    elif case == "trois-blocs":
        R.bloc = ["555:bloc555"] * 3
    elif case == "blocs-differents":
        R.bloc = ["555:bloc555"] * 3 + ["555:autre"]
    elif case == "bloc-ancien":
        R.bloc = ["400:bloc400"] * 4
    elif case == "mon-bloc-different":
        R.bloc = ["555:pas-le-mien"] * 4
    elif case == "autre-signataire":
        chain["signers"][530] = ["RGautre", "RGcle"]          # someone signs with ITS key
    elif case == "etat-signe-apres":
        (node / "sign_state.json").write_text(json.dumps({"signed": [[520, 0, 1, "aa"]], "height": 521}))
    elif case == "derriere-les-autres":
        R.hauteur_min = 600
    assert not key_given_back(tool, R, node), case
    assert (data / "cle-en-attente.json").exists()


# ================================================================= 6. network isolation

def test_6_the_trial_port_answers_the_four_other_servers_only(monkeypatch):
    tool = load_tool()
    monkeypatch.setattr(tool, "TENTATIVE", "t9")
    rules = tool.regles_nft(["10.0.0.2", "10.0.0.3", "10.0.0.4", "10.0.0.5"])
    assert "table inet regam_essai" in rules and '"' + ".essai-multisite t9" + '"' in rules
    assert "tcp dport 28600 ip saddr != { 10.0.0.2, 10.0.0.3, 10.0.0.4, 10.0.0.5 } drop" in rules
    assert 'tcp dport 28601 iifname != "lo" drop' in rules and "meta nfproto ipv6" in rules
    for port in range(26600, 26608):
        assert str(port) not in rules                                       # the mainnet's ports are never touched


def test_6_a_node_open_to_others_or_discovering_peers_breaks_the_agreement(monkeypatch, capsys):
    tool = load_tool()
    monkeypatch.setattr(tool, "TENTATIVE", "t")
    committee = [f"RG{i}" for i in range(5)]
    ids = [f"id{i}" for i in range(5)]

    def state(i, **change):
        others = sorted(x for j, x in enumerate(ids) if j != i)
        e = {"pour": "x", "repond": True, "gardien": True, "alarme": None, "mainnet": {"present": False},
             "decouverte": False, "pairs_autorises": others, "pairs_attendus": others, "genese": "g", "numero": 5,
             "hauteur": 100, "recents": {"100": "h"}, "noeud": ids[i], "connectes": others, "comite": committee,
             "signataires": {m: 1 for m in committee}}
        e.update(change)
        return "RESULTAT " + json.dumps({"serveur": NAMES[i], "tentative": "t", "etat": e})

    class A:
        nom, serveurs, comite, ecart, participation = "x", 5, ",".join(committee), 15, True
    import io as _io
    monkeypatch.setattr("sys.stdin", _io.StringIO("\n".join(state(i) for i in range(5)) + "\n"))
    tool.a_comparer(A)
    for change in ({"decouverte": True}, {"pairs_autorises": []}):
        lines = [state(i, **(change if i == 2 else {})) for i in range(5)]
        monkeypatch.setattr("sys.stdin", _io.StringIO("\n".join(lines) + "\n"))
        with pytest.raises(SystemExit):
            tool.a_comparer(A)
        assert "pas limité à ses quatre pairs" in capsys.readouterr().err


# ================================================================= 7. timing of the incidents

def test_7_a_second_stop_does_not_restart_the_clock(tmp_path, monkeypatch):
    tool = load_tool()
    monkeypatch.setattr(tool, "RELANCE", str(tmp_path / "relance.json"))
    monkeypatch.setattr(tool, "SANS_SYSTEMD", True)
    monkeypatch.setattr(tool, "actif", lambda: False)
    monkeypatch.setattr(tool.os, "kill", lambda pid, sig: None)
    monkeypatch.setattr(tool.os, "waitpid", lambda pid, flags: None)
    states = iter([123, None, 123, None])
    monkeypatch.setattr(tool, "_pid", lambda name: next(states, None))
    tool.arrete()
    first = json.loads((tmp_path / "relance.json").read_text())
    time.sleep(0.05)
    tool.arrete()
    assert json.loads((tmp_path / "relance.json").read_text()) == first


def test_7_a_return_announced_shorter_than_it_was_or_beyond_240_s_fails():
    tool = load_tool()
    good = complete_attempt(tool)

    def changed(seconds_said, seconds_past):
        lines = [json.loads(json.dumps(r)) for r in good]
        i = next(i for i, r in enumerate(lines) if "attente" in r and r["attente"]["nom"] == "retour-apres-rotation")
        stop = next(j for j in range(i - 1, -1, -1) if "arret" in lines[j] and lines[j]["serveur"] == lines[i]["serveur"])
        lines[stop]["arret"]["debut"] = lines[i]["quand"] - seconds_past
        lines[i]["attente"]["secondes"] = seconds_said
        return tool.verdict(lines)
    result, reasons, _, _ = changed(0.5, 16.402)
    assert result == "ÉCHEC" and any("annonce 0.5 s" in r for r in reasons)
    result, reasons, _, _ = changed(300, 300)
    assert result == "ÉCHEC" and any("au-delà de 240 s" in r for r in reasons)


# ================================================================= 8. continuity of the observations

def test_8_an_interrupted_observation_proves_nothing():
    tool = load_tool()
    assert tool.isole([(0, 0), (20, 0)], 20) is None                      # 79 answers missing out of 81
    samples = [(t / 4, 0) for t in range(0, 40)] + [(10.0, None)] + [(10 + t / 4, 0) for t in range(1, 60)]
    assert tool.isole(samples, 20) is None                                # broken at 10 s: started again from zero
    assert tool.isole(samples + [(10 + t / 4, 0) for t in range(60, 82)], 20) is True
    hold = [(t, 4, 100 + t) for t in range(0, 4)] + [(4, None, None)] + [(t, 4, 100 + t) for t in range(5, 9)]
    assert tool.retour_stable(hold, 4, 100) is None                        # a missing answer breaks the hold
    assert tool.retour_stable([(0, 4, 100), (5, 4, 101)], 4, 100) is None  # so does a gap


# ================================================================= 9. the verdict

KINDS = ("accord", "attente", "etat", "mode", "version", "gardien", "filtrage", "limites", "mainnet", "mainnet_accord",
         "fautes", "mesure", "associations", "isolement", "journal", "sauvegarde", "restauration", "reprise", "nettoye",
         "etape", "debut")


@pytest.mark.parametrize("kind", KINDS)
def test_9_without_any_proof_of_one_kind_the_attempt_never_succeeds(kind):
    tool = load_tool()
    lines = [r for r in complete_attempt(tool) if kind not in r]
    assert tool.verdict(lines)[0] != "RÉUSSI", kind


def test_9_what_the_review_removed_or_changed_never_succeeds():
    tool = load_tool()
    good = complete_attempt(tool)

    def edit(fn):
        lines = [json.loads(json.dumps(r)) for r in good]
        return tool.verdict(fn(lines) or lines)
    for kind in ("accord", "attente", "etat", "mode", "version", "gardien"):
        assert edit(lambda ls, k=kind: [r for r in ls if k not in r])[0] == "INCOMPLET", kind
    # two key returns in 4b, none in 4c
    def two_in_4b(ls):
        for r in ls:
            if "reprise" in r and r["phase"] == "4c":
                r["phase"] = "4b"
    assert edit(two_in_4b)[0] == "INCOMPLET"
    # a key given back at height 1 while the backup had signed above
    def at_height_1(ls):
        next(r for r in ls if "reprise" in r)["reprise"]["hauteur"] = 1
    assert edit(at_height_1)[0] == "ÉCHEC"
    # four rotation proofs, all from server 1
    def all_from_srv1(ls):
        for r in ls:
            if "associations" in r and r["associations"]["nom"] == "rotation-avant":
                r["serveur"], r["identite"] = "srv1", "id0"
    assert edit(all_from_srv1)[0] == "ÉCHEC"
    # a late alarm, kept by the clean-up
    def late_alarm(ls):
        next(r for r in ls if "nettoye" in r)["nettoye"]["alarmes"] = ["12:00 : GARDIEN : le mainnet ne suit plus"]
    assert edit(late_alarm)[0] == "ÉCHEC"
    # a result from a machine that is not the one frozen for that server
    def other_machine(ls):
        next(r for r in ls if "mesure" in r)["identite"] = "intrus"
    assert edit(other_machine)[0] == "ÉCHEC"
    # stopped by the operator: incomplete; stopped by a problem: failure
    def stop(operator):
        return lambda ls: ls.append({"interruption": {"raison": "x", "operateur": operator}, "serveur": "ordinateur",
                                     "tentative": "t2", "phase": "6", "quand": 9999.0})
    assert edit(stop(True))[0] == "INCOMPLET"
    assert edit(stop(False))[0] == "ÉCHEC"


# ================================================================= 10. faults and measures

def test_10_every_fault_is_analysed_and_explained_only_by_the_stop_of_that_very_peer():
    tool = load_tool()
    good = complete_attempt(tool)
    lines = [json.loads(json.dumps(r)) for r in good]
    final = next(r for r in lines if "fautes" in r and r["phase"] == "6" and r["serveur"] == "srv1")
    final["fautes"]["liste"] = [[2000.0 + i, 1, "10.0.0.9", "poignée de main ratée"] for i in range(601)]
    final["fautes"]["nombre"] = 601
    result, _, others, _ = tool.verdict(lines)
    assert result == "ÉCHEC" and len(others) == 601
    # a failed handshake while srv5 (10.0.0.5) was stopped: explained if it came from srv5 only
    lines = [json.loads(json.dumps(r)) for r in good]
    stop = next(r for r in lines if "arret" in r and r["serveur"] == "srv5")
    when = stop["arret"]["debut"] + 0.2
    final = next(r for r in lines if "fautes" in r and r["phase"] == "6" and r["serveur"] == "srv1")
    final["fautes"].update(liste=[[when, 1, "10.0.0.5", "poignée de main ratée"]], nombre=1)
    assert tool.verdict(lines)[0] == "RÉUSSI"
    final["fautes"].update(liste=[[when, 1, "10.0.0.3", "poignée de main ratée"]], nombre=1)
    assert tool.verdict(lines)[0] == "ÉCHEC"
    final["fautes"].update(liste=[[when, 1, "10.0.0.5", "poignée de main ratée"]], nombre=2)
    assert tool.verdict(lines)[0] == "ÉCHEC"                                # a list shorter than the count


def test_10_a_window_of_n_blocks_counts_n_blocks():
    source = open(TOOL).read()
    assert "for h in range(a.de + 1, a.a + 1):" in source and "blocs_comptes=a.a - a.de" in source


# ================================================================= 11. resources

def test_11_auxiliary_commands_have_their_own_ceiling(monkeypatch):
    tool = load_tool()
    monkeypatch.setattr(tool, "SANS_SYSTEMD", False)
    monkeypatch.setattr(tool.shutil, "which", lambda name: "/usr/bin/" + name)
    command = tool.auxiliaire(["git", "clone"])
    assert command[:2] == ["systemd-run", "--scope"] and "MemoryMax=256M" in command and "CPUQuota=25%" in command
    assert command[command.index("nice"):][:3] == ["nice", "-n", "19"] and command[-2:] == ["git", "clone"]
    monkeypatch.setattr(tool, "SANS_SYSTEMD", True)
    assert tool.auxiliaire(["git"])[0] == "nice"
    source = open(TOOL).read()
    assert source.count("auxiliaire(") >= 6                                # clone, worktree, checkout, init, pq


def nft_usable():
    if shutil.which("nft") is None:
        return False
    return subprocess.run(["nft", "list", "tables"], capture_output=True).returncode == 0


@pytest.mark.skipif(not nft_usable(), reason="nftables n'est pas utilisable ici")
def test_6_the_firewall_table_really_filters_and_goes_away(monkeypatch):
    """On this test machine only (never a server): the trial's own table, loaded for real,
    leaves port 28600 without an answer for a source that is not one of the four, keeps
    28601 for this machine, and leaves nothing behind once deleted."""
    tool = load_tool()
    monkeypatch.setattr(tool, "TENTATIVE", "essai-nft")
    monkeypatch.setattr(tool, "SANS_SYSTEMD", False)
    if tool.table_nft() is not None:
        pytest.skip("une table regam_essai existe déjà sur cette machine")
    rules = tool.regles_nft(["10.9.9.2", "10.9.9.3", "10.9.9.4", "10.9.9.5"])
    assert subprocess.run(["nft", "-f", "-"], input=rules, text=True).returncode == 0
    try:
        assert ".essai-multisite essai-nft" in tool.table_nft()
        assert tool.joignable("127.0.0.1:28600", timeout=3) == "filtre"
        assert tool.joignable("127.0.0.1:28601", timeout=3) == "ferme"
    finally:
        subprocess.run(["nft", "delete", "table", "inet", "regam_essai"])
    assert tool.table_nft() is None and tool.joignable("127.0.0.1:28600", timeout=3) == "ferme"


@pytest.mark.skipif(shutil.which("systemd-analyze") is None, reason="systemd-analyze absent")
def test_11_systemd_reads_both_units_without_a_word(tmp_path):
    """The two units as systemd itself reads them (syntax, MemoryMax, CPUQuota...): no
    warning. Their effect on a running system is checked on the servers (action « limites »)."""
    tool = load_tool()
    (tmp_path / "regam-essai.service").write_text(tool.UNITE_NOEUD.format(
        marque=tool.MARQUE, tentative="t", user="root", code=str(tmp_path), outil=str(tmp_path), home=str(tmp_path),
        journal=str(tmp_path / "j"), memoire=tool.MEMOIRE_NOEUD_MO, cpu=tool.CPU_NOEUD))
    (tmp_path / "regam-essai-gardien.service").write_text(tool.UNITE_GARDIEN.format(
        marque=tool.MARQUE, tentative="t", outil=str(tmp_path), journal=str(tmp_path / "j"),
        memoire=tool.MEMOIRE_GARDIEN_MO, cpu=tool.CPU_GARDIEN))
    done = subprocess.run(["systemd-analyze", "verify", "--man=no", "regam-essai.service", "regam-essai-gardien.service"],
                          cwd=tmp_path, capture_output=True, text=True)
    assert done.returncode == 0 and not done.stderr.strip(), done.stderr


# ================================================================= 12. the full profile

@needs_git
@pytest.mark.skipif(os.environ.get("REGAM_ESSAI_PROFIL_COMPLET") != "1",
                    reason="répétition au profil complet (une heure environ) : REGAM_ESSAI_PROFIL_COMPLET=1")
def test_12_the_whole_trial_with_the_full_profile(tmp_path):
    """The profile planned for the servers: 160 blocks a measure, epochs of 150 blocks, the
    normal block time (that of the mainnet: none given), 20 s of isolation, returns within
    240 s, the watchdog's normal times. On this machine only, with stand-ins."""
    depot, head = repository(tmp_path)
    mainnet = Mainnet(block_s=2.0)
    env = environment(tmp_path, depot, head, mainnet, REGAM_ESSAI_BLOC_MS="0", REGAM_ESSAI_EPOQUE="150",
                      REGAM_ESSAI_BLOCS="160", REGAM_ESSAI_TENIR="20", REGAM_ESSAI_ATTENTE="240",
                      REGAM_ESSAI_BATTEMENT_S="60", ESSAI_GARDIEN_PAS_S="3", ESSAI_GARDIEN_MAINNET_S="40",
                      ESSAI_GARDIEN_SILENCE_S="600")
    try:
        done = subprocess.run(["bash", SCRIPT, "essai", head], env=env, capture_output=True, text=True, timeout=7000,
                              stdin=subprocess.DEVNULL)
        said = done.stdout + done.stderr
        report = (tmp_path / "ordinateur" / "rapport-essai-multisite.md").read_text()
        keep = os.environ.get("REGAM_ESSAI_GARDER_RAPPORT")
        if keep:
            shutil.copy(tmp_path / "ordinateur" / "rapport-essai-multisite.md", keep + ".md")
            folder = next((tmp_path / "ordinateur" / "tentatives").iterdir())
            shutil.copy(folder / "transcription.txt", keep + "-transcription.txt")
        assert done.returncode == 0, said[-6000:] + report[:4000]
        assert "**Verdict de l'essai : RÉUSSI**" in report
        assert "époque de 150 blocs" in said and "aucun pair pendant 20 s d'observation continue" in said
        for name in ("reference-1", "reference-2", "apres-mise-a-jour-learn", "pinned"):
            assert len(re.findall(rf"^\| {name} \| srv\d \| 160 \| 160 \| .*\| oui \|$", report, re.M)) == 5, name
        seconds = [float(m) for m in re.findall(r"^\| \w+ \| retour-[\w-]+ \| srv\d \| ([\d.]+) \|$", report, re.M)]
        assert seconds and max(seconds) <= 240
        nothing_left(tmp_path)
    finally:
        if (tmp_path / "ordinateur" / "courante").exists():
            subprocess.run(["bash", SCRIPT, "nettoyer"], env=env, capture_output=True, timeout=600)
        mainnet.close()


def test_3_a_wait_left_behind_stops_with_the_trial(monkeypatch):
    """A measure or a wait whose attempt was stopped (alarm, clean-up) checks the guards
    again every few seconds, also while the node no longer answers, and ends there."""
    from types import SimpleNamespace
    tool = load_tool()
    calls = []

    def guards(**kw):
        calls.append(1)
        if len(calls) > 2:
            raise SystemExit(1)
    monkeypatch.setattr(tool, "GARDE_PAS", 0.0)
    monkeypatch.setattr(tool, "garde_fous", guards)
    monkeypatch.setattr(tool, "rpc", lambda *a, **k: None)
    monkeypatch.setattr(tool.time, "sleep", lambda s: None)
    for fn, args in ((tool.a_mesurer, SimpleNamespace(nom="x", de=10, a=20, delai=1800)),
                     (tool.a_attendre, SimpleNamespace(nom="depart", isole=False, pairs=4, hauteur_min=0, delai=1800,
                                                       tenir=20)),
                     (tool.a_attend_journal, SimpleNamespace(motif="autre-cle", delai=1800))):
        calls.clear()
        with pytest.raises(SystemExit):
            fn(args)
        assert len(calls) == 3, fn.__name__


def test_5_the_reference_block_is_chosen_above_the_height_the_restored_node_gives(restored, capsys):
    tool, data, node, chain, R = restored
    tool.a_seuil_reprise(None)
    seuil = int(capsys.readouterr().out.split("SEUIL ")[1])
    assert seuil == 506                                       # above 501 signed, 5 blocks since 502
    R.hauteur_min, R.bloc = 501, ["501:bloc501"] * 4          # a reference at or below the height signed
    assert not key_given_back(tool, R, node)
    assert "n'est pas au-dessus de la dernière hauteur signée" in capsys.readouterr().err
    pilot = open(SCRIPT).read()
    assert 'seuil-reprise' in pilot and '[ "$h" -lt $((seuil + 2)) ] || break' in pilot
