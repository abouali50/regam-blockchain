"""Where the votes of a Rust node go (rust/regam-noeud, v1 step 6, the measurement):
`regam-noeud valide --mesure <file>` notes one line per block it makes final, and
deploy/lire-mesure-rust.py reads that file. The measurement changes nothing to what the
node does. The live tests are skipped where cargo is missing. Author: Aziz Mernissi."""
import asyncio
import importlib.util
import os
import subprocess
import sys

import pytest

from regam import UNIT, transfer
from regam.block import Block
from test_network import FEE, heights, make_genesis, wait_until
from test_rust_validateur import (PARAMS, cargo, certificates, launch_watched, never_signed_twice, noeud,  # noqa: F401
                                  refuses, start_rust, stop_all, write_key)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOOL = os.path.join(ROOT, "deploy", "lire-mesure-rust.py")

_spec = importlib.util.spec_from_file_location("lire_mesure_rust", TOOL)
tool = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(tool)


def line(*cells):
    return "\t".join(str(c) for c in cells) + "\n"


# bloc tour propose attente de la proposition | vote disque avant | ce que l'engagement attendait, son attente |
# engagement disque avant | final | réception max somme nombre |
# envoi max somme nombre | votes reçus | engagements reçus
BY_HAND = "".join([
    "\t".join(tool.COLUMNS) + "\n",
    line(10, 0, 0, 300, 4000, 1000, 1, 6000, 200, 9000, 2000, 0, 15000, 300, 900, 9, 200, 1200, 12, "3000,5000,6000", "10000,11000,12000"),
    line(11, 0, 0, 700, 6000, 3000, 3, 6000, 0, 14000, 4000, 3, 16000, 700, 2100, 7, 400, 1600, 8, "2000,3000,4000", "9000,10000,11000"),
    line(12, 0, 1, "", 500, 400, 0, 5500, 100, 8000, 1500, 1, 12000, 100, 400, 8, 600, 3000, 10, "3500,4500,5500", "7000,9500,10500"),
    "\t".join(tool.COLUMNS) + "\n",                                            # a header again: skipped
    line(13, 1, 0, 90, 1000, 900, 0, 300, 10, 2500000, 800, 3, 2600000, 90, 500, 20, 80, 900, 30, "100,200,300", "2400000,2450000"),
    line(14, 0, 0, 50, "", "", "", "", "", "", "", "", 9000, 50, 200, 5, 0, 0, 0, "1000,2000,3000", "4000,5000,6000"),
    line("x", 0, 0, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, "", ""),              # not a number: skipped
    line(15, 0, 0, 400, 5000, 2000, 1, 7000, 300, 11000, 2500, 0, 20000, 500, 1000, 10, 0, 0, 0, "4000,7000", "12000,13000"),
    "16\t0\t0\t40",                                                             # cut by a stop: skipped
])


def read(tmp_path, *args, text=BY_HAND):
    path = tmp_path / "mesure.tsv"
    path.write_text(text, encoding="utf-8")
    done = subprocess.run([sys.executable, "-I", TOOL, str(path), *args], capture_output=True, text=True, timeout=60)
    assert done.stderr == "", done.stderr
    return done.returncode, done.stdout.splitlines()


def test_the_reader_says_where_the_votes_went(tmp_path):
    """A file written by hand, with its answer worked out by hand: the blocks made final at
    a later round and the block without votes are counted apart, the lines that are not
    whole are skipped."""
    code, said = read(tmp_path)
    assert code == 0
    assert said == [
        "mesure : 6 blocs, du bloc 10 au bloc 15 ; 1 proposés par ce nœud ; "
        "1 rendus finals après le premier tour et 1 sans ses deux votes (comptés à part)",
        "quand son vote part, votes des autres déjà reçus : 0 : 25 %, 1 : 50 %, 3 : 25 %",
        "quand son engagement part, engagements des autres déjà reçus : 0 : 50 %, 1 : 25 %, 3 : 25 %",
        "depuis la proposition, la moitié du temps en moins de (ms) : son vote 5,00, son engagement 11,00, "
        "le bloc final 16,00",
        "de la proposition à son vote, la moitié du temps en moins de (ms) : attente avant la boucle du nœud 0,40, "
        "calcul (vérifier, exécuter le bloc, signer) 2,60, disque 2,00",
        "du dernier vote attendu à son engagement, la moitié du temps en moins de (ms) : attente avant la boucle du nœud "
        "0,20, calcul (vérifier les votes, signer) 1,20, disque 2,50",
        "après ce dernier vote (ms, la moitié du temps en moins de) : son engagement part 4,00 plus tard ; "
        "ceux des autres arrivent 4,00, 5,00, 5,00 plus tard",
        "arrivée des votes des autres, du premier au dernier (ms, la moitié du temps en moins de) : 3,00, 5,00, 6,00",
        "arrivée des engagements des autres, du premier au dernier (ms, la moitié du temps en moins de) : "
        "10,00, 11,00, 12,00",
        "écriture sur le disque avant de signer (ms) : pour le vote 2,00 la moitié du temps, 3,00 neuf fois sur dix ; "
        "pour l'engagement 2,50 et 4,00",
        "attente entre le fil qui écoute et la boucle du nœud (ms) : en moyenne 0,10 la moitié du temps ; "
        "la pire d'un bloc, 0,50 la moitié du temps, 0,70 neuf fois sur dix, 0,70 au plus",
        "attente entre la boucle du nœud et le fil qui envoie (ms) : en moyenne 0,20 la moitié du temps ; "
        "la pire d'un bloc, 0,40 la moitié du temps, 0,60 neuf fois sur dix, 0,60 au plus",
    ]


def test_the_reader_keeps_to_the_blocks_asked_for(tmp_path):
    code, said = read(tmp_path, "--depuis", "11", "--jusqu-a", "12")
    assert code == 0 and said[0].startswith("mesure : 2 blocs, du bloc 11 au bloc 12 ; 1 proposés par ce nœud ; 0 rendus")
    assert said[1] == "quand son vote part, votes des autres déjà reçus : 0 : 50 %, 3 : 50 %"
    assert "son vote 6,00, son engagement 14,00, le bloc final 16,00" in said[3]
    # only blocks it proposed: their times are given, and said to be those
    code, said = read(tmp_path, "--jusqu-a", "12", "--depuis", "12")
    assert code == 0 and said[0].startswith("mesure : 1 blocs, du bloc 12 au bloc 12 ; 1 proposés")
    assert said[3].endswith("son vote 0,50, son engagement 8,00, le bloc final 12,00 (blocs qu'il propose)")
    # (no proposal received: the three parts of its vote are not given; those of its commitment are)
    assert said[4].endswith("attente avant la boucle du nœud 0,10, calcul (vérifier les votes, signer) 0,90, disque 1,50")
    assert said[5].endswith("son engagement part 2,50 plus tard ; ceux des autres arrivent 1,50, 4,00, 5,00 plus tard")
    assert said[6].endswith(": 3,50, 4,50, 5,50")
    # a later round, a block without its votes: nothing to say of its votes
    code, said = read(tmp_path, "--depuis", "13", "--jusqu-a", "14")
    assert code == 0 and said == [
        "mesure : 2 blocs, du bloc 13 au bloc 14 ; 0 proposés par ce nœud ; "
        "1 rendus finals après le premier tour et 1 sans ses deux votes (comptés à part)",
        "mesure : ce nœud n'a voté dans aucun de ces blocs"]
    assert read(tmp_path, "--depuis", "40") == (0, ["mesure : aucun bloc lu"])
    assert read(tmp_path, text="") == (0, ["mesure : aucun bloc lu"])


@pytest.mark.parametrize("args", [["--depuis"], ["--depuis", "dix"], ["--vers", "3"], ["--depuis", "3", "reste"]])
def test_the_reader_refuses_what_it_does_not_understand(tmp_path, args):
    code, said = read(tmp_path, *args)
    assert code == 2 and said == ["usage : lire-mesure-rust.py <mesure.tsv> [--depuis <bloc>] [--jusqu-a <bloc>]"]


def test_the_reader_says_when_the_file_is_not_there(tmp_path):
    done = subprocess.run([sys.executable, "-I", TOOL, str(tmp_path / "absent.tsv")], capture_output=True, text=True)
    assert done.returncode == 1 and done.stdout.startswith(f"mesure : {tmp_path / 'absent.tsv'} ne se lit pas")
    done = subprocess.run([sys.executable, "-I", TOOL], capture_output=True, text=True)
    assert done.returncode == 2 and "lire-mesure-rust.py <mesure.tsv>" in done.stdout


def rows_of(path):
    with open(path, encoding="utf-8") as f:
        lines = f.read().split("\n")
    assert lines[-1] == "", "la dernière ligne est entière"
    return lines[:-1]


@pytest.mark.skipif(cargo is None, reason="cargo absent")
def test_a_rust_validator_notes_where_its_votes_go(noeud, tmp_path):  # noqa: F811
    """Three Python validators and a Rust one that measures. One line per block it makes
    final, the times in order, the blocks it proposed marked as its own; a second launch
    goes on in the same file; and it holds the same chain as the others, without a fault:
    measuring changes nothing to what it does."""
    async def scenario():
        genesis, vkeys, users = make_genesis(4, PARAMS)
        nodes = await launch_watched(genesis, vkeys[:3])
        path = str(tmp_path / "mesure.tsv")
        runs = []
        try:
            await wait_until(lambda: min(heights(nodes)) >= 6)
            sent = 0
            for _ in range(2):
                rust = await start_rust(noeud, tmp_path, genesis, vkeys[3], nodes, "--blocs", 45, "--mesure", path,
                                        duration=60)
                runs.append(rust)
                while rust.proc.returncode is None:
                    nodes[sent % 3].submit_tx(transfer(users[0], users[1].address, UNIT, sent, FEE, PARAMS.chain_id))
                    sent += 1
                    await asyncio.sleep(0.1)
                assert await rust.end() == 0 and rust.said("RÉUSSI"), "\n".join(rust.lines[-30:])
                assert rust.value("mesure") == path and rust.value("ecartes") == "0"

            lines = rows_of(path)
            # the columns the reader expects, said once, by the first launch
            assert lines[0] == "\t".join(tool.COLUMNS) and lines.count(lines[0]) == 1
            rows = tool.read(path)
            assert len(rows) == len(lines) - 1, "une ligne ne se lit pas"
            # one line per block made final by this node, each launch going on where the file was
            finals = [int(r.value("finals").split()[0]) for r in runs]
            assert finals[0] >= 45 and finals[1] >= 45 and len(rows) == sum(finals)
            blocks = [r["bloc"] for r in rows]
            assert blocks == sorted(set(blocks))
            tips = [int(r.value("pointe").split()[0]) for r in runs]
            assert blocks[finals[0] - 1] <= tips[0] < blocks[finals[0]] and blocks[-1] <= tips[1]

            await wait_until(lambda: min(heights(nodes)) >= tips[1])
            proposer = {block.header.height: block.header.proposer for block, _ in certificates(nodes[0])}
            started = [int(r.said("vote actif")[0].split()[-1]) for r in runs]
            voted = 0
            for i, row in enumerate(rows):
                run = 0 if i < finals[0] else 1
                # the blocks it proposed are marked, and only those
                assert bool(row["propose"]) == (proposer[row["bloc"]] == vkeys[3].address), row
                assert row["attente_reception_max"] <= row["attente_reception_somme"] <= (
                    row["attente_reception_max"] * max(1, row["attente_reception_nombre"])), row
                assert row["attente_envoi_max"] <= row["attente_envoi_somme"] <= (
                    row["attente_envoi_max"] * max(1, row["attente_envoi_nombre"])), row
                if row["bloc"] < started[run]:
                    # before its vote is active it follows: no vote of its own to time
                    assert row["vote"] is None and row["engagement"] is None and not row["propose"], row
                    continue
                if row["tour"] != 0 or row["vote"] is None or row["engagement"] is None:
                    continue
                voted += 1
                # the proposal, then its vote, then its commitment, then the block is final
                assert row["vote"] <= row["engagement"] <= row["final"], row
                if row["propose"]:
                    assert row["vote"] >= 0 and row["proposition_attente"] is None, row
                else:
                    assert row["attente_reception_nombre"] >= 1, row      # the proposal at least was heard
                    # it waited, then the block was checked and the vote written to disk before it left
                    assert 0 <= row["proposition_attente"] <= row["attente_reception_max"], row
                    if row["vote"] >= 0:
                        assert row["proposition_attente"] + row["vote_disque"] <= row["vote"] + 2, row
                assert row["vote_disque"] >= 0 and row["engagement_disque"] >= 0, row
                # what the disk took for the commitment was spent between its two votes
                assert row["engagement_disque"] <= row["engagement"] - row["vote"] + 2, row
                # what its commitment waited for last: its own vote leaving, or a vote of the others
                # it had read; then that vote waited for the loop, and the disk, before the commitment left
                last = row["engagement_declencheur"]
                assert (last == row["vote"] and row["engagement_attente"] == 0) or (
                    last in row["votes_recus"] and last > row["vote"]), row
                assert last + row["engagement_attente"] + row["engagement_disque"] <= row["engagement"] + 3, row
                # three other validators: at most three votes of each kind, noted in the order they came
                for kind, before, mine in (("votes_recus", "votes_recus_avant", "vote"),
                                           ("engagements_recus", "engagements_recus_avant", "engagement")):
                    assert len(row[kind]) <= 3 and row[kind] == sorted(row[kind]), row
                    # those it had when its own left had all been read before
                    assert 0 <= row[before] <= sum(1 for t in row[kind] if t <= row[mine]), row
                # its commitment needs the votes of two others, read before it; the final block,
                # three commitments of four: its own and two others, read before it
                assert sum(1 for t in row["votes_recus"] if t <= row["engagement"]) >= 2, row
                assert sum(1 for t in row["engagements_recus"] if t <= row["final"]) >= 2, row
            assert voted >= 60, f"{voted} blocs seulement avec ses deux votes au premier tour"
            # most of the time its commitment waited for a vote of the others, read after its own had left
            assert sum(1 for row in rows if row["engagement_declencheur"] is not None
                       and row["engagement_declencheur"] > row["vote"]) >= 10
            # and what waited for the loop of the node is noted: a proposal, a vote that was needed
            assert any(row["proposition_attente"] for row in rows) and any(row["engagement_attente"] for row in rows)
            assert any(row["vote_disque"] for row in rows) and any(row["attente_envoi_nombre"] for row in rows)

            # the reader gives its summary of this file
            done = subprocess.run([sys.executable, "-I", TOOL, path], capture_output=True, text=True, timeout=60)
            said = done.stdout.splitlines()
            assert done.returncode == 0 and done.stderr == "" and len(said) == 12, done.stdout + done.stderr
            assert said[0].startswith(f"mesure : {len(rows)} blocs, du bloc {blocks[0]} au bloc {blocks[-1]} ; "
                                      f"{sum(1 for r in rows if r['propose'])} proposés par ce nœud ; ")
            assert said[1].startswith("quand son vote part, votes des autres déjà reçus : ")
            assert said[2].startswith("quand son engagement part, engagements des autres déjà reçus : ")
            assert "?" not in done.stdout, done.stdout

            # measuring changed nothing: the same chain as the Python validators, and no fault
            height, tip = runs[1].value("pointe").split()
            for n in nodes:
                block = Block.decode(n.node.chain.store.get(int(height))[0])
                assert block.hash.hex() == tip and block.header.state_root.hex() == runs[1].value("racine_etat")
            signed = sum(any(v.validator == vkeys[3].address for v in commit.votes)
                         for block, commit in certificates(nodes[0], since=started[0]))
            assert signed >= 45
            never_signed_twice(nodes, vkeys[3])
        finally:
            await stop_all(nodes, *runs)

    asyncio.run(scenario())


@pytest.mark.skipif(cargo is None, reason="cargo absent")
def test_a_rust_node_without_the_option_writes_no_measurement(noeud, tmp_path):  # noqa: F811
    """Without `--mesure` nothing is noted; and a file it cannot write stops the node before it votes."""
    async def scenario():
        genesis, vkeys, _ = make_genesis(4, PARAMS)
        nodes = await launch_watched(genesis, vkeys[:3])
        rust = None
        try:
            rust = await start_rust(noeud, tmp_path, genesis, vkeys[3], nodes, "--blocs", 12, duration=40)
            assert await rust.end() == 0 and not rust.said("mesure"), "\n".join(rust.lines[-30:])
            assert not [name for name in os.listdir(tmp_path) if name.endswith(".tsv")]
            # its keys for the network (the second one, what it remembers of its peers' and
            # the lock taken to write that file: docs/AUTHENTIFICATION-PQ.md), what it signed,
            # the lock that keeps the folder to one node (rust/README.md, step 6, fifth part),
            # and nothing else
            assert sorted(os.listdir(tmp_path / "rust")) == ["node_key.json", "node_pq_key.json", "noeud.lock",
                                                             "pq_pins.json", "pq_pins.json.lock",
                                                             "sign_state.json", "sign_state.json.block"]
        finally:
            await stop_all(nodes, *([rust] if rust else []))

    asyncio.run(scenario())
    genesis, vkeys, _ = make_genesis(4, PARAMS)
    write_key(tmp_path / "cle.json", vkeys[3])
    out = refuses(noeud, tmp_path, genesis, "--ecoute", "127.0.0.1:0", "--cle", tmp_path / "cle.json",
                  "--dossier", tmp_path / "seul", "--mesure", tmp_path / "pas-la" / "mesure.tsv", "--duree", 5)
    assert "pas-la/mesure.tsv" in out
    assert not (tmp_path / "seul" / "sign_state.json").exists(), "rien n'est signé avant ce refus"


@pytest.mark.skipif(cargo is None, reason="cargo absent")
def test_later_rounds_and_a_node_that_does_not_vote_are_noted_as_such(noeud, tmp_path):  # noqa: F811
    """Four seats, one validator absent: when it is its turn to propose, the block is made
    final at a later round. The Rust validator notes the round, and one vote of each kind
    for each of the two others whatever the number of rounds. A Rust node without a key,
    beside it, notes the blocks it sees final with no vote of its own. The reader counts
    both apart."""
    async def scenario():
        genesis, vkeys, _ = make_genesis(4, PARAMS)
        nodes = await launch_watched(genesis, vkeys[:2])
        voter_file, follower_file = str(tmp_path / "votant.tsv"), str(tmp_path / "suiveur.tsv")
        rust = follower = None
        try:
            rust = await start_rust(noeud, tmp_path, genesis, vkeys[3], nodes, "--blocs", 40, "--mesure", voter_file,
                                    duration=90)
            follower = await start_rust(noeud, tmp_path, genesis, None, nodes, "--blocs", 25, "--mesure", follower_file,
                                        name="suiveur", duration=90)
            assert await follower.end() == 0, "\n".join(follower.lines[-30:])
            assert await rust.end() == 0, "\n".join(rust.lines[-30:])
            assert follower.value("vote_actif") == "non" and follower.value("votes") == "0"

            rows = tool.read(voter_file)
            assert len(rows) == int(rust.value("finals").split()[0]) >= 40
            await wait_until(lambda: min(heights(nodes)) >= rows[-1]["bloc"])
            rounds = {block.header.height: commit.round for block, commit in certificates(nodes[0])}
            later = [row for row in rows if row["tour"] > 0]
            assert len(later) >= 3, "aucun bloc rendu final après le premier tour : l'essai ne dit rien"
            for row in rows:
                assert row["tour"] == rounds[row["bloc"]], row
                # two other validators awake: one vote of each kind from each, the first it read
                assert len(row["votes_recus"]) <= 2 and len(row["engagements_recus"]) <= 2, row
                assert row["votes_recus_avant"] in (0, 1, 2, None) and row["engagements_recus_avant"] in (0, 1, 2, None), row
                if row["tour"] == 0 and row["engagement"] is not None:
                    # its commitment needs two votes of the others read before it, the final block two commitments
                    assert sum(1 for t in row["votes_recus"] if t <= row["engagement"]) == 2, row
                    assert sum(1 for t in row["engagements_recus"] if t <= row["final"]) == 2, row
            done = subprocess.run([sys.executable, "-I", TOOL, voter_file], capture_output=True, text=True, timeout=60)
            assert done.returncode == 0 and f"; {len(later)} rendus finals après le premier tour et " in done.stdout, done.stdout

            # the node without a key: a line for each block it made final, and no vote to time
            rows = tool.read(follower_file)
            assert len(rows) == int(follower.value("finals").split()[0]) >= 25
            for row in rows:
                assert row["vote"] is None and row["engagement"] is None and not row["propose"], row
                assert row["votes_recus_avant"] is None and row["vote_disque"] is None, row
                assert row["engagement_declencheur"] is None and row["engagement_attente"] is None, row
                assert row["tour"] == rounds[row["bloc"]], row
            assert any(row["final"] is not None and row["engagements_recus"] for row in rows)
            assert all((row["proposition_attente"] is None) == (row["final"] is None) for row in rows)
            done = subprocess.run([sys.executable, "-I", TOOL, follower_file], capture_output=True, text=True, timeout=60)
            assert done.returncode == 0 and done.stdout.splitlines()[1:] == [
                "mesure : ce nœud n'a voté dans aucun de ces blocs"], done.stdout
            never_signed_twice(nodes, vkeys[3])
        finally:
            await stop_all(nodes, *[r for r in (rust, follower) if r])

    asyncio.run(scenario())
