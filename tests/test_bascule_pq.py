"""The update of a running network to the post-quantum proof of the nodes' identity
(regam/pqauth.py), done the way the operator does it on the mainnet: server by server,
while the chain runs.

Every node here is a real process started from the command line. The nodes "before the
update" run the code the five mainnet validators run on 15 December 2026 (the tag
mineur-v0.9.2, commit 57ee5d0), taken from the tag as it is: nothing in this version is
asked to behave "like an old node". The network has five validators with equal votes, as
the mainnet has: four of five are needed for a block.

- the five validators are stopped and started again one by one with this version; the
  chain goes on at every step, and old and new nodes stay connected to each other;
- a node that starts from nothing catches up the chain through a node of the other
  version, in both directions;
- once all five are updated, each one remembers the ML-DSA key of the four others, and
  it is the key each of them shows for itself;
- the identity cards: each validator signs its own with the key the chain knows it by;
  on each server one command checks the cards of the four others against what the node
  keeps (twenty associations in all), another fixes them, without a restart;
- a server put back on the version before while the others are in `learn` is accepted,
  with a line in their log;
- `regam pq --mode pinned` is refused while a configured peer has not shown its key, and
  accepted after; the five are switched one by one;
- a server put back on the version before is then refused by the four others, which go
  on without it; updated again, it comes back with the same key;
- a server changes its ML-DSA key (`--nouvelle-cle`): refused by the others until its
  new card is fixed on each of them (`--fixer --rotation`), without restarting them;
- no fault is counted by any node, old or new, against any other, all along;
- the blocks never stop: the longest wait between two blocks is measured.

Author: Aziz Mernissi."""
import contextlib
import http.server
import json
import os
import shutil
import signal
import statistics
import subprocess
import sys
import tempfile
import threading
import time

import pytest

from regam import KeyPair, pqauth
from regam.chain import Genesis
from test_cli import ROOT, free_base_port, get, procs, wait_for   # noqa: F401 (procs: fixture)

OLD = "mineur-v0.9.2"       # commit 57ee5d0: what the five mainnet validators run
# The last version without the proof, with the chain rules of this one (the commit just
# before the proof was merged): what a TEST network would be updated from.
SAME_RULES = "997a32de344e14ed701914c670e5596ed49a40ee"
VALIDATORS = 5
# A test network applies every rule of the code from its first block (regam/upgrades.py),
# and this version has a rule mineur-v0.9.2 does not know (DEPOSIT_SHARES, paid at the
# first block of each epoch). On the mainnet that rule has no height: the two versions
# compute the same thing. To put them in the mainnet's situation, the test networks
# they share never reach the end of an epoch. The epochs are crossed, old and new
# together, with SAME_RULES (test_no_node_counts_a_fault…).
NO_EPOCH_END = 1_000_000
LAUNCHER = os.path.join(ROOT, "tests", "lanceur_fautes.py")


def regam(*args, check=True, input=None):
    """`regam …` of this version, as the operator types it. `input`: what he pastes."""
    out = subprocess.run([sys.executable, "-m", "regam", *args], cwd=ROOT, capture_output=True, text=True,
                         timeout=60, input=input)
    if check:
        assert out.returncode == 0, out.stdout + out.stderr
    return out


def old_code(tmp_path, version=OLD):
    """The code of a version before, taken from its tag or its commit."""
    folder = tmp_path / f"version-d-avant-{version[:12]}"
    folder.mkdir()
    archive = subprocess.run(["git", "-C", ROOT, "archive", version, "regam"], capture_output=True)
    if archive.returncode != 0:
        pytest.skip(f"version {version} absente de ce dépôt (git fetch origin, avec ses étiquettes)")
    subprocess.run(["tar", "-x", "-C", str(folder)], input=archive.stdout, check=True)
    assert not os.path.exists(folder / "regam" / "pqauth.py")       # it knows nothing of the proof
    return str(folder)


class Network:
    """Five validators made by `regam init` of the version before, each a process.
    `watched`: each node also notes every fault it counts against a peer."""

    def __init__(self, tmp_path, running, code, watched=False, epoch_blocks=NO_EPOCH_END):
        self.dir, self.running, self.base = str(tmp_path / "net"), running, free_base_port(2 * VALIDATORS + 6)
        self.watched = watched
        out = subprocess.run(
            [sys.executable, "-m", "regam", "init", "--dir", self.dir, "--validators", str(VALIDATORS),
             "--base-port", str(self.base), "--block-time-ms", "200", "--epoch-blocks", str(epoch_blocks),
             "--puzzle-bits", "2"], cwd=code, capture_output=True, text=True, timeout=60,
            env=dict(os.environ, PYTHONPATH=""))
        assert out.returncode == 0, out.stdout + out.stderr
        self.homes = [os.path.join(self.dir, f"node{i + 1}") for i in range(VALIDATORS)]
        # the node key of each one, as the others have it in their configuration
        keys = {}
        for i in range(VALIDATORS):
            others = [j for j in range(VALIDATORS) if j != i]
            for j, entry in zip(others, self.config(i)["peers"]):
                keys[j] = entry.split("@")[0]
        self.node_ids = [keys[i] for i in range(VALIDATORS)]
        self.procs = [None] * VALIDATORS
        self.read_from = [0] * VALIDATORS
        self.stops = []                      # (node, when it was told to stop, when it had stopped)

    def config(self, i):
        with open(os.path.join(self.homes[i], "config.json")) as f:
            return json.load(f)

    def launch(self, home, code):
        """`regam node --home …` with the code in `code`; its log goes to a file."""
        command = ([sys.executable, LAUNCHER, home] if self.watched else
                   [sys.executable, "-m", "regam", "node", "--home", home])
        with open(os.path.join(home, "journal.txt"), "ab") as log:
            p = subprocess.Popen(command, cwd=code, stdout=log, stderr=subprocess.STDOUT,
                                 env=dict(os.environ, PYTHONPATH="", PYTHONIOENCODING="utf-8"))
        self.running.append(p)
        return p

    def start(self, i, code):
        path = os.path.join(self.homes[i], "journal.txt")
        self.read_from[i] = os.path.getsize(path) if os.path.exists(path) else 0
        self.procs[i] = self.launch(self.homes[i], code)

    def halt(self, p):
        p.send_signal(signal.SIGTERM)
        p.wait(timeout=20)
        self.running.remove(p)

    def stop(self, i):
        asked = time.time()
        self.halt(self.procs[i])
        self.stops.append((i, asked, time.time()))
        self.procs[i] = None

    def log(self, i):
        """What node `i` wrote since it was last started."""
        with open(os.path.join(self.homes[i], "journal.txt"), "rb") as f:
            f.seek(self.read_from[i])
            return f.read().decode("utf-8", "replace")

    def faults(self, i):
        """Every fault node `i` counted against a peer since the network was made:
        (time, weight, address, reason)."""
        path = os.path.join(self.homes[i], "fautes.txt")
        lines = open(path).read().splitlines() if os.path.exists(path) else []
        return [(float(when), float(weight), ip, reason)
                for when, weight, ip, reason in (line.split(" ", 3) for line in lines)]

    def against_a_peer(self, i):
        """The faults of node `i` that say something of a peer. One kind does not: a node
        told to stop closes the connections it holds, and counts as a failed handshake
        the one a peer was opening at that instant. It is counted by a process in its
        last milliseconds, kept in memory only, and of every version alike (measured on
        networks of one version: docs/QUALIFICATION-0.9.5.md). Only that exact case is
        set aside: the reason, and a time inside this node's own stop."""
        def own_stop(when, reason):
            return reason == "poignée de main ratée" and any(
                j == i and asked <= when <= done + 0.05 for j, asked, done in self.stops)
        return [fault for fault in self.faults(i) if not own_stop(fault[0], fault[3])]

    def rpc(self, i, path):
        return json.loads(get(self.base + 2 * i + 1, path)[2])

    def status(self, i):
        return self.rpc(i, "/status")

    def height(self, i):
        return self.status(i)["height"]

    def peers(self, i):
        return self.status(i)["peers"]

    def block(self, i, height):
        return self.rpc(i, f"/block/{height}")

    def pq(self, i, *args, check=True, stdin=None):
        """`regam pq --home …` of this version, as the operator types it. `stdin`: what
        he pastes when the file of cards is `-`."""
        out = subprocess.run([sys.executable, "-m", "regam", "pq", "--home", self.homes[i], *args], cwd=ROOT,
                             input=stdin or "", capture_output=True, text=True, timeout=60)
        assert not check or out.returncode == 0, out.stdout + out.stderr
        return out

    def fingerprint(self, i):
        """The fingerprint node `i` shows for its own ML-DSA key."""
        with open(os.path.join(self.homes[i], "node_pq_key.json")) as f:
            data = json.load(f)
        assert pqauth.fingerprint(bytes.fromhex(data["public_key"])).hex() == data["fingerprint"]
        return data["fingerprint"]

    def pins(self, i):
        """(fixed, learned) node `i` keeps, node keys and fingerprints in hexadecimal."""
        path = os.path.join(self.homes[i], "pq_pins.json")
        if not os.path.exists(path):
            return {}, {}
        fixed, learned = pqauth.decode_pins(open(path, "rb").read())
        return tuple({k.hex(): v.hex() for k, v in pins.items()} for pins in (fixed, learned))

    def advance(self, nodes, blocks, timeout=60.0):
        """Wait until every node of `nodes` has made `blocks` more blocks."""
        start = max(self.height(i) for i in nodes)
        wait_for(lambda: min(self.height(i) for i in nodes) >= start + blocks, timeout)

    def together(self, timeout=60.0):
        """Wait until the five are connected to each other and within a few blocks.
        Returns the seconds it took."""
        everyone, begun = range(VALIDATORS), time.monotonic()

        def ok():
            heights = [self.height(i) for i in everyone]
            return all(self.peers(i) == VALIDATORS - 1 for i in everyone) and max(heights) - min(heights) <= 3
        wait_for(ok, timeout)
        return time.monotonic() - begun

    def same_chain(self):
        height = min(self.height(i) for i in range(VALIDATORS)) - 1
        assert len({self.block(i, height)["hash"] for i in range(VALIDATORS)}) == 1
        assert all(self.status(i)["validators"] == VALIDATORS for i in range(VALIDATORS))
        return height

    def observer(self, name, code, through, port):
        """A node that starts from nothing and knows one node only: `through`."""
        home = os.path.join(self.dir, name)
        os.makedirs(home)
        with open(os.path.join(home, "config.json"), "w") as f:
            json.dump({"listen_host": "127.0.0.1", "p2p_port": port, "rpc_host": "127.0.0.1", "rpc_port": port + 1,
                       "discover": False, "allowed_peers": [],
                       "peers": [f"{self.node_ids[through]}@127.0.0.1:{self.base + 2 * through}"]}, f)
        return self.launch(home, code), port + 1, home


def test_five_validators_are_updated_one_by_one_then_ask_for_the_proof(tmp_path, procs):
    old = old_code(tmp_path)
    net = Network(tmp_path, procs, old)
    everyone, last = range(VALIDATORS), VALIDATORS - 1
    four = list(range(last))
    for i in everyone:
        net.start(i, old)
    net.together()
    net.advance(everyone, 5)

    # Nothing of this version runs yet. The command of this version says so, and refuses
    # to ask for a proof no peer can give.
    out = net.pq(0).stdout
    assert "pas encore créée" in out and f"0 connu(s), {VALIDATORS - 1} pas encore" in out
    refused = net.pq(0, "--mode", "pinned", check=False)
    assert refused.returncode != 0 and "Rien n'a été modifié" in refused.stderr
    assert "pq_auth" not in net.config(0)
    assert "pas encore de clé post-quantique" in net.pq(0, "--fiche", check=False).stderr
    assert not any(os.path.exists(os.path.join(home, "node_pq_key.json")) for home in net.homes)
    assert not any("post-quantique" in net.log(i) for i in everyone)

    # --- 1. the update, server by server, while the chain runs
    back = []                                        # seconds until a restarted server is with the others again
    for i in everyone:
        others = [j for j in everyone if j != i]
        net.stop(i)
        net.advance(others, 5)                       # four of five: the chain goes on
        net.start(i, ROOT)
        back.append(net.together())
        assert "clé post-quantique du nœud : empreinte " + net.fingerprint(i) in net.log(i)
        assert "(pq_auth : learn)" in net.log(i)
        if i == 1:
            # Two updated servers, three of the version before, all connected: the two
            # know each other's key and remember nothing about the three others.
            wait_for(lambda: net.pins(0) == ({}, {net.node_ids[1]: net.fingerprint(1)})
                     and net.pins(1) == ({}, {net.node_ids[0]: net.fingerprint(0)}))
            net.advance(everyone, 5)
            out = net.pq(0).stdout
            assert "1 connu(s), 3 pas encore" in out and net.fingerprint(1) in out
            refused = net.pq(0, "--mode", "pinned", check=False)
            assert refused.returncode != 0 and "3 pair(s)" in refused.stderr and "pq_auth" not in net.config(0)
            # A node that starts from nothing catches up through a node of the OTHER
            # version: the version before through an updated server, this version
            # through a server not updated yet.
            tip = net.height(0)
            old_one, old_rpc, _ = net.observer("observateur-avant", old, through=0, port=net.base + 2 * VALIDATORS)
            new_one, new_rpc, new_home = net.observer("observateur", ROOT, through=last,
                                                      port=net.base + 2 * VALIDATORS + 2)
            for rpc in (old_rpc, new_rpc):
                wait_for(lambda: json.loads(get(rpc, "/status")[2])["height"] >= tip + 10, 60)
                assert json.loads(get(rpc, f"/block/{tip}")[2])["hash"] == net.block(0, tip)["hash"]
            assert "clé post-quantique du nœud" in open(os.path.join(new_home, "journal.txt")).read()
            net.halt(old_one), net.halt(new_one)
    net.advance(everyone, 5)

    # All five updated: each one remembers the four others, and what it remembers of a
    # node is the key that node shows for itself.
    prints = [net.fingerprint(i) for i in everyone]
    assert len(set(prints)) == VALIDATORS
    for i in everyone:
        expected = {net.node_ids[j]: prints[j] for j in everyone if j != i}
        wait_for(lambda: net.pins(i) == ({}, expected))
        assert os.stat(os.path.join(net.homes[i], "node_pq_key.json")).st_mode & 0o077 == 0
    out = net.pq(0).stdout
    assert f"{VALIDATORS - 1} connu(s), 0 pas encore" in out and "apprise à la première connexion" in out
    assert f"{VALIDATORS - 1} empreinte(s) apprise(s) à la première connexion, pas encore vérifiée(s)" in out
    net.same_chain()

    # --- 2. the identity cards. Each validator signs its own with the key the chain knows
    # it by; the five lines make one file, the same on every server.
    cards = [net.pq(i, "--fiche").stdout.strip() for i in everyone]
    for i, line in enumerate(cards):
        words = line.split()
        assert words[:3] == ["regam-pq1", net.node_ids[i], prints[i]] and len(words) == 5
        assert words[3] == json.load(open(os.path.join(net.homes[i], "key.json")))["public_key"]
    assert net.pq(0, "--fiche", "--courte").stdout.strip() == f"regam-pq1 {net.node_ids[0]} {prints[0]}"
    file = str(tmp_path / "fiches.txt")
    open(file, "w").write("# les cinq validateurs\n" + "\n".join(cards) + "\n")
    # On each server, one command: the cards of the four others against what this node
    # keeps. Five servers, four lines each: the twenty associations.
    checked = 0
    for i in everyone:
        out = net.pq(i, "--verifier", file).stdout
        lines = [line for line in out.splitlines() if line.startswith("IDENTIQUE")]
        assert len(lines) == VALIDATORS - 1 and all("membre du comité" in line and "apprise" in line for line in lines)
        assert (f"associations vérifiées : {VALIDATORS - 1} sur {VALIDATORS - 1}, dont {VALIDATORS - 1} garantie(s) "
                "par la signature d'un membre du comité") in out
        assert "la fiche de ce nœud dans le fichier est la bonne" in out and "ERREUR" not in out
        # each line names in full the validator that signed: five addresses, each one once
        signers = {line.split("fiche signée par ")[1].split(" ")[0] for line in out.splitlines() if "fiche signée par " in line}
        assert signers == {json.load(open(os.path.join(home, "key.json")))["address"] for home in net.homes}
        checked += len(lines)
    assert checked == 20
    # two cards mixed up, a card whose fingerprint was changed, a card that is missing:
    # said, and nothing is fixed from them
    wrong = {
        "DIFFÉRENTE": "\n".join(cards[:3] + [f"regam-pq1 {net.node_ids[3]} {prints[4]}",
                                              f"regam-pq1 {net.node_ids[4]} {prints[3]}"]),
        "SIGNATURE FAUSSE": "\n".join(cards[:4] + [cards[4].replace(prints[4], prints[3])]),
        "ABSENT DU FICHIER": "\n".join(cards[:4]),
    }
    for said, text in wrong.items():
        out = net.pq(0, "--verifier", "-", check=False, stdin=text)
        assert out.returncode != 0 and said in out.stdout + out.stderr, (said, out.stdout, out.stderr)
        if said != "ABSENT DU FICHIER":
            out = net.pq(0, "--fixer", "-", check=False, stdin=text)
            assert out.returncode != 0 and "Rien n'a été modifié" in out.stderr
    # the right statement for this network, signed by a key that is not in the committee
    genesis = Genesis.from_json(open(os.path.join(net.dir, "genesis.json")).read())
    forged = pqauth.make_card(bytes.fromhex(net.node_ids[4]), bytes.fromhex(prints[3]),
                              genesis.header(genesis.build_state(0)).hash, KeyPair.generate())
    out = net.pq(0, "--verifier", "-", check=False, stdin="\n".join(cards[:4] + [forged]))
    assert out.returncode != 0 and "PAS MEMBRE DU COMITÉ" in out.stdout
    out = net.pq(0, "--fixer", "-", check=False, stdin="\n".join(cards[:4] + [forged]))
    assert out.returncode != 0 and "pas au comité" in out.stderr
    assert all(net.pins(i)[0] == {} for i in everyone)
    # Fixed on each server: what was learned at a first connection is now what the
    # operator read on the cards. No server is restarted, none loses a peer.
    for i in everyone:
        assert f"{VALIDATORS - 1} empreinte(s) fixée(s)" in net.pq(i, "--fixer", file).stdout
        assert net.pins(i) == ({net.node_ids[j]: prints[j] for j in everyone if j != i}, {})
        assert "0 empreinte(s) fixée(s)" in net.pq(i, "--fixer", file).stdout          # twice changes nothing
        out = net.pq(i).stdout
        assert "fixée par fiche" in out and "pas encore vérifiée" not in out
    net.advance(everyone, 5)
    assert all(net.peers(i) == VALIDATORS - 1 for i in everyone)

    # --- A server put back on the version before while the others are still in `learn`
    # (the operator had to go back for another reason): it is accepted as it was before
    # the update, the others write that it no longer proves its key, and nothing they
    # remember of it changes.
    net.stop(last)
    net.start(last, old)
    net.together()
    assert "post-quantique" not in net.log(last)
    for i in four:
        wait_for(lambda: "attention : il ne prouve plus la clé post-quantique" in net.log(i))
        assert "refusé" not in net.log(i) and net.pins(i)[0][net.node_ids[last]] == prints[last]
    net.advance(everyone, 5)
    net.stop(last)
    net.start(last, ROOT)
    back.append(net.together())
    assert net.fingerprint(last) == prints[last]

    # --- A server that lost its ML-DSA key while the others are still in `learn` (its
    # folder was restored without that file): it starts with another key. `learn` refuses
    # nobody: the five stay connected and the chain goes on with five. The others say so
    # in their log, keep what they had fixed, and `--verifier` shows the difference until
    # the operator fixes its new card with --rotation.
    first = 1
    net.stop(first)
    os.rename(os.path.join(net.homes[first], "node_pq_key.json"), str(tmp_path / "cle-perdue.json"))
    net.start(first, ROOT)
    back.append(net.together())
    assert net.fingerprint(first) != prints[first]
    for i in everyone:
        if i != first:
            wait_for(lambda: "ATTENTION : il prouve une autre clé post-quantique" in net.log(i))
            assert "refusé :" not in net.log(i) and net.pins(i)[0][net.node_ids[first]] == prints[first]
    net.advance(everyone, 10)
    assert all(net.peers(i) == VALIDATORS - 1 for i in everyone) and net.same_chain()
    card = net.pq(first, "--fiche").stdout.strip()
    for i in everyone:
        if i != first:
            lines = net.pq(i, "--verifier", "-", check=False, stdin="\n".join(cards[:first] + [card] + cards[first + 1:]))
            assert lines.returncode != 0 and lines.stdout.count("DIFFÉRENTE") == 1
            assert "1 empreinte(s) fixée(s)" in net.pq(i, "--fixer", "-", "--rotation", stdin=card).stdout
    prints[first], cards[first] = net.fingerprint(first), card
    assert all(net.pins(i) == ({net.node_ids[j]: prints[j] for j in everyone if j != i}, {}) for i in everyone)

    # --- 3. the proof is asked for: pinned, server by server
    for i in everyone:
        out = net.pq(i, "--mode", "pinned").stdout
        assert "learn -> pinned" in out and net.config(i)["pq_auth"] == "pinned"
        net.stop(i)
        net.start(i, ROOT)
        back.append(net.together())
        assert "(pq_auth : pinned)" in net.log(i)
    assert "rien n'a été modifié" in net.pq(0, "--mode", "pinned").stdout       # already so
    net.advance(everyone, 5)
    net.same_chain()

    # --- 4. a server put back on the version before: it proves nothing any more
    net.stop(last)
    net.start(last, old)
    for i in four:
        wait_for(lambda: "ne prouve plus la clé post-quantique" in net.log(i) and "refusé" in net.log(i))
    net.advance(four, 10)                            # the four others go on without it
    assert net.peers(last) == 0 and all(net.peers(i) == last - 1 for i in four)
    assert net.height(last) < min(net.height(i) for i in four) - 5      # it does not follow
    # updated again: the same folder, so the same key, and it is back
    net.stop(last)
    net.start(last, ROOT)
    back.append(net.together())
    assert net.fingerprint(last) == prints[last]

    # --- 5. a server changes its ML-DSA key (a planned rotation; a lost key is the same
    # from the second line on)
    out = net.pq(last, "--nouvelle-cle").stdout
    assert "ancienne clé mise de côté" in out and "nouvelle clé post-quantique" in out
    assert net.fingerprint(last) != prints[last]
    aside = [name for name in os.listdir(net.homes[last]) if name.startswith("node_pq_key.json.remplacee-")]
    assert len(aside) == 1 and os.stat(os.path.join(net.homes[last], aside[0])).st_mode & 0o077 == 0
    net.stop(last)
    net.start(last, ROOT)
    for i in four:
        wait_for(lambda: "il prouve une autre clé post-quantique" in net.log(i))
    net.advance(four, 5)
    assert net.peers(last) == 0 and all(net.pins(i)[0][net.node_ids[last]] == prints[last] for i in four)
    # its new card, on each of the four others: refused as long as the operator does not
    # say it is a rotation; then taken at once, without restarting them
    card = net.pq(last, "--fiche").stdout.strip()
    assert card.split()[2] == net.fingerprint(last)
    for i in four:
        refused = net.pq(i, "--fixer", "-", check=False, stdin=card)
        assert refused.returncode != 0 and "--rotation" in refused.stderr and "Rien n'a été modifié" in refused.stderr
        assert net.pins(i)[0][net.node_ids[last]] == prints[last]
        assert "1 empreinte(s) fixée(s)" in net.pq(i, "--fixer", "-", "--rotation", stdin=card).stdout
    back.append(net.together())
    cards[last] = card
    for i in everyone:
        assert f"associations vérifiées : {VALIDATORS - 1} sur {VALIDATORS - 1}" in net.pq(
            i, "--verifier", "-", stdin="\n".join(cards)).stdout
        assert len(net.pins(i)[0]) == VALIDATORS - 1 and net.pins(i)[1] == {}
    net.advance(everyone, 5)
    tip = net.same_chain()

    # --- The blocks never stopped. Between two blocks: 0.2 s when nothing happens. The
    # long waits are rounds of consensus missed around a restart (3.2 s each, then one
    # second more per round): the turn of the server that was stopped, and with four of
    # five present, any vote that comes late. They are the same without any change of
    # version: tests/mesure_continuite.py measures both. Here: only that it never stops.
    stamps = [net.block(0, h)["timestamp_ms"] for h in range(1, tip + 1)]
    gaps = [b - a for a, b in zip(stamps, stamps[1:])]
    print(f"\ncontinuité : {tip} blocs, {VALIDATORS} validateurs, {len(back)} retours d'un serveur relancé ; "
          f"entre deux blocs : médiane {statistics.median(gaps)} ms, 99e centile "
          f"{sorted(gaps)[int(len(gaps) * 0.99)]} ms, maximum {max(gaps)} ms ; "
          f"retour d'un serveur relancé parmi les autres : {min(back):.1f} à {max(back):.1f} s")
    assert max(gaps) < 60_000 and statistics.median(gaps) < 1_000 and max(back) < 45


def test_no_node_counts_a_fault_against_a_node_of_the_other_version(tmp_path, procs):
    """Old and new nodes on one network from the start, each noting every fault it counts
    against a peer (tests/lanceur_fautes.py): a failed handshake, a message that does not
    verify, a flood. None must be counted for being of another version, for a restart,
    nor for being refused over its post-quantum key (`against_a_peer` says which single
    case is set aside, and why).

    The version before is here the last one without the proof (SAME_RULES): with the same
    chain rules on both sides, the network crosses the ends of its epochs old and new
    together."""
    old = old_code(tmp_path, SAME_RULES)
    net = Network(tmp_path, procs, old, watched=True, epoch_blocks=40)
    everyone, last = range(VALIDATORS), VALIDATORS - 1
    for i in everyone:
        net.start(i, old if i < 3 else ROOT)            # three of the version before, two of this one
    net.together()
    net.advance(everyone, 10)
    for i in (0, 3):                                    # restarts, one of each version
        net.stop(i)
        net.start(i, old if i < 3 else ROOT)
        net.together()
    # old and new together through the end of two epochs: the pool is paid, the committee
    # is drawn again, each validator mines its ticket, and all five still sit
    wait_for(lambda: min(net.height(i) for i in everyone) >= 90, 120)
    assert net.same_chain() >= 85
    for i in (0, 1, 2):                                 # the three others are updated
        net.stop(i)
        net.start(i, ROOT)
        net.together()
    # node 1 asks for the proof; the last one goes back to the version before: refused by
    # node 1, accepted by the others, then updated again
    wait_for(lambda: len(net.pins(0)[1]) == VALIDATORS - 1)
    net.pq(0, "--mode", "pinned")
    net.stop(0)
    net.start(0, ROOT)
    net.together()
    net.stop(last)
    net.start(last, old)
    wait_for(lambda: "refusé" in net.log(0) and "ne prouve plus" in net.log(0))
    net.advance([1, 2, 3], 10)
    wait_for(lambda: net.peers(last) == VALIDATORS - 2 and net.height(last) >= net.height(1) - 3)
    net.stop(last)                                      # (it followed by the three others)
    net.start(last, ROOT)
    net.together()
    # it changes its key: refused by node 1, which asks for the proof; accepted with a
    # line in their log by the three others, still in `learn`, which refuses nobody
    net.pq(last, "--nouvelle-cle")
    net.stop(last)
    net.start(last, ROOT)
    wait_for(lambda: "refusé : il prouve une autre clé post-quantique" in net.log(0))
    for i in (1, 2, 3):
        wait_for(lambda: "ATTENTION : il prouve une autre clé post-quantique" in net.log(i))
        assert "refusé :" not in net.log(i)
    wait_for(lambda: net.peers(last) == VALIDATORS - 2)
    net.advance(everyone, 10)
    counted = {i + 1: net.against_a_peer(i) for i in everyone}
    assert counted == {i + 1: [] for i in everyone}, counted
    assert all(os.path.exists(os.path.join(home, "journal.txt")) for home in net.homes)


def home_with(folder, **config):
    home = os.path.join(str(folder), "noeud")
    os.mkdir(home, 0o700)
    with open(os.path.join(home, "config.json"), "w") as f:
        json.dump(config, f)
    return home


def test_the_command_changes_nothing_it_was_not_asked_to(tmp_path):
    a, b, c = bytes([1]) * 32, bytes([2]) * 32, bytes([3]) * 32
    pin_a, pin_b, pin_c = (pqauth.fingerprint(KeyPair.generate().public) for _ in range(3))
    home = home_with(tmp_path, peers=[f"{a.hex()}@10.0.0.1:26600", "10.0.0.2:26600"], pq_pins={b.hex(): pin_b.hex()})
    pins, cfg = os.path.join(home, "pq_pins.json"), os.path.join(home, "config.json")
    open(pins, "wb").write(pqauth.encode_pins({c: pin_c}, {a: pin_a}))
    os.chmod(cfg, 0o640)
    config, kept = open(cfg).read(), open(pins).read()

    out = regam("pq", "--home", home).stdout
    assert "pq_auth : learn" in out and pin_a.hex() in out and "1 connu(s), 0 pas encore" in out
    assert "sans clé de nœud" in out and "autres nœuds retenus : 2" in out
    assert "apprise à la première connexion" in out and "1 empreinte(s) apprise(s)" in out

    # what is refused leaves both files as they were
    for args, said in ((("--oublier", "abcd"), "64 caractères"),
                       (("--oublier", b.hex()), "config.json (pq_pins)"),
                       (("--mode", "pinned", "--oublier", a.hex()), "une chose à la fois"),
                       (("--fiche", "--verifier", "x"), "une chose à la fois"),
                       (("--courte",), "--courte va avec --fiche"),
                       (("--rotation",), "--rotation avec --fixer"),
                       (("--sans-signature",), "--sans-signature va avec"),
                       (("--verifier", str(tmp_path / "rien.txt")), "fichier introuvable"),
                       (("--fiche",), "pas encore de clé post-quantique"),
                       (("--mode", "exigé"), "invalid choice")):
        refused = regam("pq", "--home", home, *args, check=False)
        assert refused.returncode != 0 and said in refused.stderr, refused.stderr
        assert open(cfg).read() == config and open(pins).read() == kept
    assert "rien n'a été modifié" in regam("pq", "--home", home, "--oublier", (bytes([9]) * 32).hex()).stdout
    refused = regam("pq", "--home", str(tmp_path / "ailleurs"), check=False)
    assert refused.returncode != 0 and "ailleurs" in refused.stderr

    # the mode, there and back; the rest of the configuration and its rights are kept
    assert "learn -> required" in regam("pq", "--home", home, "--mode", "required").stdout
    after = json.load(open(cfg))
    assert after.pop("pq_auth") == "required" and after == json.loads(config)
    assert "required -> learn" in regam("pq", "--home", home, "--mode", "learn").stdout
    assert os.stat(cfg).st_mode & 0o777 == 0o640

    # forgetting a node, learned or fixed
    assert "elle était apprise" in regam("pq", "--home", home, "--oublier", a.hex()).stdout
    assert pqauth.decode_pins(open(pins, "rb").read()) == ({c: pin_c}, {})
    assert "elle était fixée par fiche" in regam("pq", "--home", home, "--oublier", c.hex()).stdout
    assert pqauth.decode_pins(open(pins, "rb").read()) == ({}, {})
    assert "0 connu(s), 1 pas encore" in regam("pq", "--home", home).stdout
    refused = regam("pq", "--home", home, "--mode", "pinned", check=False)
    assert refused.returncode != 0 and "1 pair(s)" in refused.stderr

    # a damaged file is said, not replaced
    with open(pins, "w") as f:
        f.write("{")
    for args in ((), ("--oublier", a.hex()), ("--mode", "required")):
        refused = regam("pq", "--home", home, *args, check=False)
        assert refused.returncode != 0 and "illisible" in refused.stderr and open(pins).read() == "{"
    assert json.load(open(cfg))["pq_auth"] == "learn"            # not the mode asked over a damaged file
    # nothing is left behind in the folder: no temporary file under any name
    assert sorted(os.listdir(home)) == ["config.json", "pq_pins.json", "pq_pins.json.lock"]


@contextlib.contextmanager
def committee_answering(port, addresses):
    """What the command asks this server's own node: who sits in the committee. Here a
    stand-in for that node's API, on its port."""
    body = json.dumps({"validators": [{"address": a} for a in addresses]}).encode()

    class Answer(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200 if self.path == "/validators" else 404)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", port), Answer)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield
    finally:
        server.shutdown()
        server.server_close()


def test_cards_checked_and_fixed_by_the_command_alone(tmp_path):
    """The cards, with the committee answered by a stand-in for the node: signatures,
    who signed, another network, a card without signature, a rotation, a new key."""
    net = str(tmp_path / "net")
    regam("init", "--dir", net, "--validators", "3", "--base-port", str(free_base_port(6)))
    homes = [os.path.join(net, f"node{i}") for i in (1, 2, 3)]
    for home in homes:                                   # what the first start of a node makes
        pqauth.load_or_create_key(os.path.join(home, "node_pq_key.json"))
    keys = [json.load(open(os.path.join(home, "key.json"))) for home in homes]
    port = json.load(open(os.path.join(homes[0], "config.json")))["rpc_port"]
    pins_file = os.path.join(homes[0], "pq_pins.json")
    cards = [regam("pq", "--home", home, "--fiche").stdout.strip() for home in homes]
    assert all(len(card.split()) == 5 for card in cards)
    file = str(tmp_path / "fiches.txt")
    open(file, "w").write("\n".join(cards) + "\n")

    # The node of this server does not answer: nobody can say whether the signers sit in
    # the committee. Said, and nothing is fixed.
    out = regam("pq", "--home", homes[0], "--verifier", file, check=False)
    assert out.returncode != 0 and out.stdout.count("PAS ENCORE VUE") == 2 and "comité non consulté" in out.stdout
    assert "associations vérifiées : 0 sur 2, dont 0 garantie(s)" in out.stdout
    refused = regam("pq", "--home", homes[0], "--fixer", file, check=False)
    assert refused.returncode != 0 and "ne répond pas" in refused.stderr and "Rien n'a été modifié" in refused.stderr
    assert not os.path.exists(pins_file)

    members = [key["address"] for key in keys]
    with committee_answering(port, members):
        out = regam("pq", "--home", homes[0], "--fixer", file).stdout
        assert "2 empreinte(s) fixée(s)" in out and out.count("(membre du comité)") == 2 and "ATTENTION" not in out
        assert all(member in out for member in members[1:])            # who signed, in full
        out = regam("pq", "--home", homes[0], "--verifier", file).stdout
        assert out.count("IDENTIQUE") == 2 and "fixée par fiche" in out
        assert "associations vérifiées : 2 sur 2, dont 2 garantie(s) par la signature d'un membre du comité" in out
        assert f"la fiche de ce nœud dans le fichier est la bonne ; fiche signée par {members[0]}" in out
        assert "pas encore vérifiée" not in regam("pq", "--home", homes[0]).stdout
        # with the proof asked for, nothing more to wait for: the two peers are known
        assert "learn -> pinned" in regam("pq", "--home", homes[0], "--mode", "pinned").stdout
        kept = open(pins_file, "rb").read()

        # A member of the committee signs for ITS node only. Validator 2 signs a card that
        # gives its own fingerprint to the node of validator 3: with the card of node 3 in
        # the file the two disagree; without it, the same key has signed for two nodes.
        genesis = Genesis.from_json(open(os.path.join(net, "genesis.json")).read())
        genesis_hash = genesis.header(genesis.build_state(0)).hash
        thief = KeyPair.from_seed(bytes.fromhex(keys[1]["private_key"]))
        stolen = pqauth.make_card(bytes.fromhex(cards[2].split()[1]), bytes.fromhex(cards[1].split()[2]),
                                  genesis_hash, thief)
        for text, said in (("\n".join(cards + [stolen]), "deux empreintes pour le nœud"),
                           ("\n".join(cards[:2] + [stolen]), "signe les fiches de plusieurs nœuds")):
            for action in ("--verifier", "--fixer"):
                out = regam("pq", "--home", homes[0], action, "-", "--rotation" if action == "--fixer" else "--sans-signature",
                            check=False, input=text)
                assert out.returncode != 0 and said in out.stdout + out.stderr, (action, out.stdout, out.stderr)
        # Even with the right fingerprint: validator 2 vouching for node 3 is not validator 3
        # vouching for it. Nothing else is wrong in this file, and it is refused.
        echoed = pqauth.make_card(bytes.fromhex(cards[2].split()[1]), bytes.fromhex(cards[2].split()[2]),
                                  genesis_hash, thief)
        out = regam("pq", "--home", homes[0], "--verifier", "-", check=False, input="\n".join(cards[:2] + [echoed]))
        assert out.returncode != 0 and out.stdout.count("IDENTIQUE") == 2 and "dont 0 garantie(s)" in out.stdout
        assert "signe les fiches de plusieurs nœuds" in out.stdout
        # ... and this node's own card signed by another validator than its own is said
        mine = pqauth.make_card(bytes.fromhex(cards[0].split()[1]), bytes.fromhex(cards[0].split()[2]), genesis_hash, thief)
        out = regam("pq", "--home", homes[0], "--verifier", "-", check=False, input="\n".join([mine, cards[2]]))
        assert out.returncode != 0 and "signée par une autre clé que celle de ce validateur" in out.stdout
        # a validator that left the committee: its card is refused
        assert open(pins_file, "rb").read() == kept
    with committee_answering(port, members[:2]):
        out = regam("pq", "--home", homes[0], "--fixer", file, check=False)
        assert out.returncode != 0 and "pas au comité" in out.stderr
        out = regam("pq", "--home", homes[0], "--verifier", file, check=False)
        assert out.returncode != 0 and "PAS MEMBRE DU COMITÉ" in out.stdout and "dont 1 garantie(s)" in out.stdout
        # no option makes it pass
        out = regam("pq", "--home", homes[0], "--fixer", file, "--sans-signature", "--rotation", check=False)
        assert out.returncode != 0 and "pas au comité" in out.stderr

    with committee_answering(port, members):
        # the cards of another network (same code, another genesis) are worth nothing here
        other = str(tmp_path / "autre")
        regam("init", "--dir", other, "--validators", "1", "--base-port", str(free_base_port(2)))
        refused = regam("pq", "--home", os.path.join(other, "node1"), "--verifier", file, check=False)
        assert refused.returncode != 0 and "SIGNATURE FAUSSE" in refused.stderr
        # A card without signature is said to be one, and counts for nothing unless the
        # operator says he takes it on the word of the channel it came through.
        short = regam("pq", "--home", homes[1], "--fiche", "--courte").stdout.strip()
        assert len(short.split()) == 3 and short.split()[1:] == cards[1].split()[1:3]
        open(tmp_path / "courte.txt", "w").write(short + "\n" + cards[2] + "\n")
        out = regam("pq", "--home", homes[0], "--verifier", str(tmp_path / "courte.txt"), check=False)
        assert out.returncode != 0 and out.stdout.count("IDENTIQUE") == 2
        assert out.stdout.count("fiche sans signature") == 1 and out.stdout.count("fiche signée par") == 1
        assert "2 sur 2, dont 1 garantie(s)" in out.stdout and "ERREUR : 1 fiche(s) sans signature" in out.stdout
        out = regam("pq", "--home", homes[0], "--verifier", str(tmp_path / "courte.txt"), "--sans-signature").stdout
        assert "ATTENTION : 1 fiche(s) sans signature" in out and "ERREUR" not in out
        # a file with nothing but this node's own card fixes nothing
        open(tmp_path / "seule.txt", "w").write(cards[0])
        refused = regam("pq", "--home", homes[0], "--fixer", str(tmp_path / "seule.txt"), check=False)
        assert refused.returncode != 0 and "que la fiche de ce nœud" in refused.stderr

        # node 2 takes a new key: its old card no longer matches, the new one needs --rotation
        before = json.load(open(os.path.join(homes[1], "node_pq_key.json")))["fingerprint"]
        assert "nouvelle clé post-quantique" in regam("pq", "--home", homes[1], "--nouvelle-cle").stdout
        new_card = regam("pq", "--home", homes[1], "--fiche").stdout.strip()
        assert new_card.split()[2] != before
        open(tmp_path / "nouvelle.txt", "w").write(new_card + "\n")
        out = regam("pq", "--home", homes[0], "--verifier", str(tmp_path / "nouvelle.txt"), check=False)
        assert out.returncode != 0 and "DIFFÉRENTE" in out.stdout
        refused = regam("pq", "--home", homes[0], "--fixer", str(tmp_path / "nouvelle.txt"), check=False)
        assert refused.returncode != 0 and "--rotation" in refused.stderr
        # its new card without its signature: refused, rotation or not, unless the operator takes it as it is
        bare = " ".join(new_card.split()[:3])
        refused = regam("pq", "--home", homes[0], "--fixer", "-", "--rotation", check=False, input=bare)
        assert refused.returncode != 0 and "1 fiche(s) sans signature" in refused.stderr
        assert open(pins_file, "rb").read() == kept
        assert "1 empreinte(s) fixée(s)" in regam("pq", "--home", homes[0], "--fixer", str(tmp_path / "nouvelle.txt"),
                                                   "--rotation").stdout
    fixed, learned = pqauth.decode_pins(open(pins_file, "rb").read())
    assert fixed[bytes.fromhex(new_card.split()[1])].hex() == new_card.split()[2] and len(fixed) == 2 and not learned
    # the key file that was replaced is kept aside
    aside = [n for n in os.listdir(homes[1]) if n.startswith("node_pq_key.json.remplacee-")]
    assert len(aside) == 1 and json.load(open(os.path.join(homes[1], aside[0])))["fingerprint"] == before

    # Nodes that are not validators have cards without signature. The operator who takes
    # them says so, and the command says what they are worth.
    os.mkdir(tmp_path / "w")
    watcher = home_with(tmp_path / "w", peers=[f"{cards[1].split()[1]}@10.0.0.2:26600"], rpc_port=port)
    open(os.path.join(watcher, "genesis.json"), "w").write(open(os.path.join(net, "genesis.json")).read())
    refused = regam("pq", "--home", watcher, "--fixer", "-", check=False, input=bare)
    assert refused.returncode != 0 and "--sans-signature" in refused.stderr
    out = regam("pq", "--home", watcher, "--fixer", "-", "--sans-signature", input=bare).stdout
    assert "1 empreinte(s) fixée(s)" in out and "ATTENTION : 1 de ces fiches" in out and "canal" in out


@pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() != 0, reason="il faut être root")
def test_launched_as_root_the_command_writes_as_the_owner_of_the_folder():
    """Correction B, end to end. The folder belongs to the node's user; the operator types
    the command as root. Everything it writes belongs to that user, and what that user
    planted in the folder (links under the names a command could use) leads nowhere."""
    uid, gid = 12_345, 12_346
    a = bytes([1]) * 32
    base = tempfile.mkdtemp(prefix="regam-pq-root-", dir="/tmp")     # a place that user can reach
    try:
        os.chmod(base, 0o755)
        home = home_with(base, peers=[f"{a.hex()}@10.0.0.1:26600"])
        pins, cfg = os.path.join(home, "pq_pins.json"), os.path.join(home, "config.json")
        open(pins, "wb").write(pqauth.encode_pins({}, {a: bytes([7]) * 32}))
        victim = os.path.join(base, "fichier-de-root")
        open(victim, "w").write("à root")
        os.chmod(victim, 0o600)
        # what the node's user could prepare: the temporary names of version 0.9.4, as links
        planted = [os.path.join(home, name) for name in ("config.json.tmp", "pq_pins.json.tmp")]
        for link in planted:
            os.symlink(victim, link)
            os.lchown(link, uid, gid)
        for path in (home, pins, cfg):
            os.chown(path, uid, gid)

        def untouched():
            info = os.stat(victim)
            return open(victim).read() == "à root" and info.st_uid == 0 and info.st_mode & 0o777 == 0o600

        assert "learn -> pinned" in regam("pq", "--home", home, "--mode", "pinned").stdout
        assert "oubliée" in regam("pq", "--home", home, "--oublier", a.hex()).stdout
        assert "nouvelle clé" in regam("pq", "--home", home, "--nouvelle-cle").stdout
        for name in ("config.json", "pq_pins.json", "pq_pins.json.lock", "node_pq_key.json"):
            info = os.lstat(os.path.join(home, name))
            assert (info.st_uid, info.st_gid) == (uid, gid), name
        assert os.stat(os.path.join(home, "node_pq_key.json")).st_mode & 0o777 == 0o600
        assert untouched() and json.load(open(cfg))["pq_auth"] == "pinned"
        # the file itself turned into a link to a file of root's: as that user, the command
        # can neither read it nor write through it
        os.remove(pins)
        os.symlink(victim, pins)
        os.lchown(pins, uid, gid)
        for args in ((), ("--oublier", a.hex())):
            refused = regam("pq", "--home", home, *args, check=False)
            assert refused.returncode != 0 and "Traceback" not in refused.stderr, refused.stderr
        assert untouched()
        # a file the operator names (the cards) is read with his own rights, never through a link
        os.symlink(victim, os.path.join(base, "fiches-lien.txt"))
        refused = regam("pq", "--home", home, "--verifier", os.path.join(base, "fiches-lien.txt"), check=False)
        assert refused.returncode != 0 and "lien" in refused.stderr and untouched()
        # a folder of root's that others may write: refused before anything is read
        os.chown(home, 0, 0)
        os.chmod(home, 0o777)
        refused = regam("pq", "--home", home, check=False)
        assert refused.returncode != 0 and "chmod 700" in refused.stderr
    finally:
        shutil.rmtree(base, ignore_errors=True)


def test_a_node_whose_files_are_wrong_says_so_and_does_not_start(tmp_path):
    """A mode or a pin that is not one in config.json: the node says so and does not
    start with a rule the operator did not write."""
    out = subprocess.run([sys.executable, "-m", "regam", "init", "--dir", str(tmp_path / "net"), "--validators", "1",
                          "--base-port", str(free_base_port(2))], cwd=ROOT, capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    home = str(tmp_path / "net" / "node1")
    with open(os.path.join(home, "config.json")) as f:
        config = json.load(f)
    for extra, said in (({"pq_auth": "strict"}, "pq_auth vaut 'strict'"),
                        ({"pq_pins": {"abcd": "ef"}}, "pq_pins")):
        with open(os.path.join(home, "config.json"), "w") as f:
            json.dump(dict(config, **extra), f)
        run = regam("node", "--home", home, check=False)
        assert run.returncode != 0 and said in run.stderr, run.stderr
    with open(os.path.join(home, "config.json"), "w") as f:
        json.dump(config, f)
    # A damaged file of the folder: one line for the operator, and the file is left as
    # it is. Above all, a key that cannot be read is not replaced by a new one.
    for name in ("pq_pins.json", "node_pq_key.json"):
        path = os.path.join(home, name)
        with open(path, "w") as f:
            f.write("{")
        run = regam("node", "--home", home, check=False)
        assert run.returncode != 0 and "le nœud ne démarre pas" in run.stderr and name in run.stderr, run.stderr
        assert "Traceback" not in run.stderr and open(path).read() == "{"
        os.remove(path)
