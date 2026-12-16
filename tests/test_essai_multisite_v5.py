"""Regression tests of version 5 of the multi-site trial (docs/ESSAI-MULTISITE.md): the
three defects the review of version 4 reproduced (B1, B2, B3). Each test fails on the
tool of version 4 (REGAM_ESSAI_OUTIL_A_TESTER=<its file>) and passes on version 5. No real
server, validator or key.

Author: Aziz Mernissi."""
import json
import os
import socket
import subprocess

import pytest

from tests.essai_banc import TOOL, complete_attempt, load_tool
from tests.test_essai_multisite_v4 import key_given_back, owned_root, restored  # noqa: F401  (fixture)


# ================================================================= B1: incomplete answers are no proof

def answers(chain, **missing):
    """The RPC of the restored node, with some fields left out."""
    def rpc(port, path, timeout=4):
        if path == "/status":
            status = {"height": chain["height"], "is_validator": not chain["observer"]}
            for name in missing.get("status", ()):
                status.pop(name, None)
            return status
        h = int(path.rsplit("/", 1)[1])
        block = {"hash": f"bloc{h}", "signers": chain["signers"].get(h, ["RGautre"])}
        for name in missing.get("block", ()):
            block.pop(name, None)
        return block
    return rpc


@pytest.mark.parametrize("missing", [{"status": ["is_validator"]}, {"block": ["signers"]}, {"status": ["height"]},
                                     {"block": ["hash"]}])
def test_b1_a_missing_field_keeps_the_key_aside(restored, monkeypatch, missing):
    tool, data, node, chain, R = restored
    monkeypatch.setattr(tool, "rpc", answers(chain, **missing))
    assert not key_given_back(tool, R, node), missing
    assert (data / "cle-en-attente.json").exists()


@pytest.mark.parametrize("bad", [{"is_validator": "non"}, {"is_validator": None}, {"height": "560"}])
def test_b1_a_field_of_the_wrong_kind_keeps_the_key_aside(restored, monkeypatch, bad):
    tool, data, node, chain, R = restored

    def rpc(port, path, timeout=4):
        if path == "/status":
            return dict({"height": chain["height"], "is_validator": False}, **bad)
        h = int(path.rsplit("/", 1)[1])
        return {"hash": f"bloc{h}", "signers": ["RGautre"]}
    monkeypatch.setattr(tool, "rpc", rpc)
    assert not key_given_back(tool, R, node), bad


def test_b1_signers_that_are_not_a_list_keep_the_key_aside(restored, monkeypatch):
    tool, data, node, chain, R = restored

    def rpc(port, path, timeout=4):
        if path == "/status":
            return {"height": chain["height"], "is_validator": False}
        h = int(path.rsplit("/", 1)[1])
        return {"hash": f"bloc{h}", "signers": "RGautre"}
    monkeypatch.setattr(tool, "rpc", rpc)
    assert not key_given_back(tool, R, node)


def test_b1_the_complete_answers_still_give_the_key_back(restored):
    tool, data, node, chain, R = restored
    assert key_given_back(tool, R, node)


# ================================================================= B2: the mainnet after the clean-up

def closed_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def test_b2_a_clean_up_beside_a_stopped_mainnet_is_not_a_success(tmp_path):
    root, env = owned_root(tmp_path, "t3")
    done = subprocess.run(["python3", TOOL, "nettoyer"],
                          env=dict(env, ESSAI_TENTATIVE="t3", ESSAI_MAINNET_RPC=str(closed_port())),
                          capture_output=True, text=True)
    out = done.stdout + done.stderr
    assert done.returncode != 0, out
    assert "MAINNET" in out and "vérifié, le serveur est revenu" not in out
    result = json.loads(next(line[9:] for line in done.stdout.splitlines() if line.startswith("RESULTAT ")))
    assert result["nettoye"]["mainnet"]["ok"] is False
    assert not (root / "opt/regam-essai").exists()                  # the trial itself is removed all the same


def test_b2_the_verdict_needs_the_five_mainnet_validators_after_the_clean_up():
    tool = load_tool()
    good = complete_attempt(tool)
    assert tool.verdict(good)[0] == "RÉUSSI"

    def edit(fn):
        lines = [json.loads(json.dumps(r)) for r in good]
        fn(lines)
        return tool.verdict(lines)
    # one server's mainnet not checked after the clean-up: incomplete
    assert edit(lambda ls: ls.remove(next(r for r in ls if "nettoye" in r and r["serveur"] == "srv3")))[0] != "RÉUSSI"
    # a clean-up that found its mainnet stopped: failure, even if the trial is gone
    def stopped(ls):
        next(r for r in ls if "nettoye" in r and r["serveur"] == "srv2")["nettoye"]["mainnet"] = {
            "ok": False, "defauts": ["le service regam-validator ne tourne pas"], "present": True}
    assert edit(stopped)[0] == "ÉCHEC"
    # the final reading of the five, at the same moment, after the clean-up
    assert edit(lambda ls: ls.remove(next(r for r in ls if "mainnet" in r and r["phase"] == "final")))[0] != "RÉUSSI"
    def behind(ls):
        next(r for r in ls if "mainnet" in r and r["phase"] == "final")["mainnet"].update(
            avance=False, defauts=["sa hauteur reste à 2000 pendant 40 s"])
    assert edit(behind)[0] == "ÉCHEC"
    def apart(ls):
        next(r for r in ls if "mainnet_accord" in r and r["phase"] == "final")["mainnet_accord"].update(
            ok=False, problemes=["les cinq validateurs du mainnet n'ont pas le même bloc à la hauteur 2000"])
    verdict = edit(apart)
    assert verdict[0] == "ÉCHEC" and any("ALERTE MAINNET" in f for f in verdict[1])


def test_b2_the_final_reading_alerts_when_the_mainnet_is_stopped(tmp_path):
    root, env = owned_root(tmp_path, "t3")
    done = subprocess.run(["python3", TOOL, "controle-mainnet"],
                          env=dict(env, ESSAI_TENTATIVE="t3", ESSAI_PHASE="final", ESSAI_MAINNET_RPC=str(closed_port())),
                          capture_output=True, text=True)
    assert done.returncode != 0 and "ALERTE MAINNET" in done.stdout + done.stderr


# ================================================================= B3: the verdict checks the data

def edited(fn):
    tool = load_tool()
    lines = [json.loads(json.dumps(r)) for r in complete_attempt(tool)]
    fn(lines)
    return tool.verdict(lines)


@pytest.mark.parametrize("change", [{"blocs_comptes": 1}, {"attentes": 1}, {"blocs": 1, "blocs_comptes": 1, "attentes": 1},
                                    {"hauteurs_ambigues": 2}, {"hauteurs_manquantes": 1}, {"memoire_max_mo": 0},
                                    {"arrivee_p95_ms": None}])
def test_b3_a_measure_said_complete_but_not_whole_is_never_a_success(change):
    def measure(ls):
        next(r for r in ls if "mesure" in r and r["mesure"]["nom"] == "pinned")["mesure"].update(change)
    assert edited(measure)[0] != "RÉUSSI", change


@pytest.mark.parametrize("change", [{"blocs_sans_sa_signature": 0}, {"bloc_commun": 400},
                                    {"bloc_commun": 700}, {"hauteur": 500}])
def test_b3_a_key_given_back_without_its_evidence_is_never_a_success(change):
    def given(ls):
        next(r for r in ls if "reprise" in r)["reprise"].update(change)
    assert edited(given)[0] != "RÉUSSI", change


@pytest.mark.parametrize("kind,change", [("isolement", {"secondes": 2}), ("isolement", {"releves": 1}),
                                         ("associations", {"identiques": 4, "garanties": 4, "differentes": 1}),
                                         ("accord", {"serveurs": ["srv1"]})])
def test_b3_other_proofs_that_contradict_themselves_are_never_a_success(kind, change):
    def contradict(ls):
        next(r for r in ls if kind in r)[kind].update(change)
    assert edited(contradict)[0] != "RÉUSSI", (kind, change)


# ================================================================= found by the systemd rehearsal

def test_memory_is_measured_where_systemd_does_not_account_it(monkeypatch):
    """Under cgroup v1, `systemctl show` gives MemoryCurrent but neither CPUUsageNSec nor
    MemoryPeak: the measure must still have its CPU time and memory, from the process."""
    tool = load_tool()
    monkeypatch.setattr(tool, "SANS_SYSTEMD", False)
    monkeypatch.setattr(tool, "_pid", lambda name: os.getpid())

    class Shown:
        stdout = "CPUUsageNSec=[not set]\nMemoryCurrent=52428800\nMemoryPeak=[not set]\n"
    monkeypatch.setattr(tool, "lance", lambda *a, **k: Shown())
    cpu, current, peak = tool.usage()
    assert cpu > 0 and current == 52428800 and peak >= current

    class Accounted:
        stdout = "CPUUsageNSec=2500000000\nMemoryCurrent=52428800\nMemoryPeak=62914560\n"
    monkeypatch.setattr(tool, "lance", lambda *a, **k: Accounted())
    assert tool.usage() == (2.5, 52428800, 62914560)
