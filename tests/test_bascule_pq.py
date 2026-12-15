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
- once all five are updated, each one remembers the ML-DSA key of the four others, and
  it is the key each of them shows for itself;
- a server put back on the version before while the others are in `learn` is accepted,
  with a line in their log;
- `regam pq --mode pinned` is refused while a configured peer has not shown its key, and
  accepted after; the five are switched one by one;
- a server put back on the version before is then refused by the four others, which go
  on without it; updated again, it comes back with the same key;
- a server whose ML-DSA key was lost shows a new one and is refused; `regam pq --oublier`
  on each of the others lets it back in, without restarting them.

Author: Aziz Mernissi."""
import json
import os
import signal
import subprocess
import sys

import pytest

from regam import KeyPair, pqauth
from test_cli import ROOT, free_base_port, get, procs, regam, wait_for   # noqa: F401 (procs: fixture)

OLD = "mineur-v0.9.2"       # commit 57ee5d0: what the five mainnet validators run
VALIDATORS = 5


def old_code(tmp_path):
    """The code of the version before, taken from its tag."""
    folder = tmp_path / "version-d-avant"
    folder.mkdir()
    archive = subprocess.run(["git", "-C", ROOT, "archive", OLD, "regam"], capture_output=True)
    if archive.returncode != 0:
        pytest.skip(f"étiquette {OLD} absente de ce dépôt (git fetch origin tag {OLD})")
    subprocess.run(["tar", "-x", "-C", str(folder)], input=archive.stdout, check=True)
    assert not os.path.exists(folder / "regam" / "pqauth.py")       # it knows nothing of the proof
    return str(folder)


class Network:
    """Five validators made by `regam init` of the version before, each a process."""

    def __init__(self, tmp_path, running, code):
        self.dir, self.running, self.base = str(tmp_path / "net"), running, free_base_port(2 * VALIDATORS)
        out = subprocess.run(
            [sys.executable, "-m", "regam", "init", "--dir", self.dir, "--validators", str(VALIDATORS),
             "--base-port", str(self.base), "--block-time-ms", "200", "--epoch-blocks", "100",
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

    def config(self, i):
        with open(os.path.join(self.homes[i], "config.json")) as f:
            return json.load(f)

    def start(self, i, code):
        """`regam node --home …` with the code in `code`; its log goes to a file."""
        path = os.path.join(self.homes[i], "journal.txt")
        self.read_from[i] = os.path.getsize(path) if os.path.exists(path) else 0
        with open(path, "ab") as log:
            p = subprocess.Popen([sys.executable, "-m", "regam", "node", "--home", self.homes[i]], cwd=code,
                                 stdout=log, stderr=subprocess.STDOUT,
                                 env=dict(os.environ, PYTHONPATH="", PYTHONIOENCODING="utf-8"))
        self.procs[i] = p
        self.running.append(p)

    def stop(self, i):
        p = self.procs[i]
        p.send_signal(signal.SIGTERM)
        p.wait(timeout=20)
        self.running.remove(p)
        self.procs[i] = None

    def log(self, i):
        """What node `i` wrote since it was last started."""
        with open(os.path.join(self.homes[i], "journal.txt"), "rb") as f:
            f.seek(self.read_from[i])
            return f.read().decode("utf-8", "replace")

    def status(self, i):
        return json.loads(get(self.base + 2 * i + 1, "/status")[2])

    def height(self, i):
        return self.status(i)["height"]

    def peers(self, i):
        return self.status(i)["peers"]

    def block_hash(self, i, height):
        return json.loads(get(self.base + 2 * i + 1, f"/block/{height}")[2])["hash"]

    def pq(self, i, *args, check=True):
        """`regam pq --home …` of this version, as the operator types it."""
        return regam("pq", "--home", self.homes[i], *args, check=check)

    def fingerprint(self, i):
        """The fingerprint node `i` shows for its own ML-DSA key."""
        with open(os.path.join(self.homes[i], "node_pq_key.json")) as f:
            data = json.load(f)
        assert pqauth.fingerprint(bytes.fromhex(data["public_key"])).hex() == data["fingerprint"]
        return data["fingerprint"]

    def pins(self, i):
        path = os.path.join(self.homes[i], "pq_pins.json")
        if not os.path.exists(path):
            return {}
        with open(path) as f:
            return json.load(f)

    def advance(self, nodes, blocks, timeout=60.0):
        """Wait until every node of `nodes` has made `blocks` more blocks."""
        start = max(self.height(i) for i in nodes)
        wait_for(lambda: min(self.height(i) for i in nodes) >= start + blocks, timeout)

    def together(self, timeout=60.0):
        """Wait until the five are connected to each other and within a few blocks."""
        everyone = range(VALIDATORS)

        def ok():
            heights = [self.height(i) for i in everyone]
            return all(self.peers(i) == VALIDATORS - 1 for i in everyone) and max(heights) - min(heights) <= 3
        wait_for(ok, timeout)

    def same_chain(self):
        height = min(self.height(i) for i in range(VALIDATORS)) - 1
        assert len({self.block_hash(i, height) for i in range(VALIDATORS)}) == 1
        assert all(self.status(i)["validators"] == VALIDATORS for i in range(VALIDATORS))
        return height


def test_five_validators_are_updated_one_by_one_then_ask_for_the_proof(tmp_path, procs):
    old = old_code(tmp_path)
    net = Network(tmp_path, procs, old)
    everyone, last = range(VALIDATORS), VALIDATORS - 1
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
    assert not any(os.path.exists(os.path.join(home, "node_pq_key.json")) for home in net.homes)
    assert not any("post-quantique" in net.log(i) for i in everyone)

    # --- 1. the update, server by server, while the chain runs
    for i in everyone:
        others = [j for j in everyone if j != i]
        net.stop(i)
        net.advance(others, 5)                       # four of five: the chain goes on
        net.start(i, ROOT)
        net.together()
        assert "clé post-quantique du nœud : empreinte " + net.fingerprint(i) in net.log(i)
        assert "(pq_auth : learn)" in net.log(i)
        if i == 1:
            # Two updated servers, three of the version before, all connected: the two
            # know each other's key and remember nothing about the three others.
            wait_for(lambda: net.pins(0) == {net.node_ids[1]: net.fingerprint(1)}
                     and net.pins(1) == {net.node_ids[0]: net.fingerprint(0)})
            net.advance(everyone, 5)
            out = net.pq(0).stdout
            assert "1 connu(s), 3 pas encore" in out and net.fingerprint(1) in out
            refused = net.pq(0, "--mode", "pinned", check=False)
            assert refused.returncode != 0 and "3 pair(s)" in refused.stderr and "pq_auth" not in net.config(0)
    net.advance(everyone, 5)

    # All five updated: each one remembers the four others, and what it remembers of a
    # node is the key that node shows for itself.
    prints = [net.fingerprint(i) for i in everyone]
    assert len(set(prints)) == VALIDATORS
    for i in everyone:
        expected = {net.node_ids[j]: prints[j] for j in everyone if j != i}
        wait_for(lambda: net.pins(i) == expected)
        assert os.stat(os.path.join(net.homes[i], "node_pq_key.json")).st_mode & 0o077 == 0
    assert f"{VALIDATORS - 1} connu(s), 0 pas encore" in net.pq(0).stdout
    net.same_chain()

    # --- A server put back on the version before while the others are still in `learn`
    # (the operator had to go back for another reason): it is accepted as it was before
    # the update, the others write that it no longer proves its key, and nothing they
    # remember of it changes.
    four = list(range(last))
    net.stop(last)
    net.start(last, old)
    net.together()
    assert "post-quantique" not in net.log(last)
    for i in four:
        wait_for(lambda: "attention : il ne prouve plus la clé post-quantique" in net.log(i))
        assert "refusé" not in net.log(i) and net.pins(i)[net.node_ids[last]] == prints[last]
    net.advance(everyone, 5)
    net.stop(last)
    net.start(last, ROOT)
    net.together()
    assert net.fingerprint(last) == prints[last]

    # --- 2. the proof is asked for: pinned, server by server
    for i in everyone:
        out = net.pq(i, "--mode", "pinned").stdout
        assert "learn -> pinned" in out and net.config(i)["pq_auth"] == "pinned"
        net.stop(i)
        net.start(i, ROOT)
        net.together()
        assert "(pq_auth : pinned)" in net.log(i)
    assert "rien n'a été modifié" in net.pq(0, "--mode", "pinned").stdout       # already so
    net.advance(everyone, 5)
    net.same_chain()

    # --- 3. a server put back on the version before: it proves nothing any more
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
    net.together()
    assert net.fingerprint(last) == prints[last]

    # --- 4. a server whose ML-DSA key is lost: its folder as it was before the update
    net.stop(last)
    for name in ("node_pq_key.json", "pq_pins.json"):
        os.remove(os.path.join(net.homes[last], name))
    net.start(last, ROOT)
    wait_for(lambda: os.path.exists(os.path.join(net.homes[last], "node_pq_key.json")))
    assert net.fingerprint(last) != prints[last]
    for i in four:
        wait_for(lambda: "il prouve une autre clé post-quantique" in net.log(i))
    net.advance(four, 5)
    assert net.peers(last) == 0 and all(net.pins(i)[net.node_ids[last]] == prints[last] for i in four)
    # The operator tells each of the four others to forget the lost key: one command per
    # server, and no restart.
    for i in four:
        assert "oubliée" in net.pq(i, "--oublier", net.node_ids[last]).stdout
    net.together()
    for i in four:
        wait_for(lambda: net.pins(i).get(net.node_ids[last]) == net.fingerprint(last))
        assert len(net.pins(i)) == VALIDATORS - 1                        # the others were kept
    net.advance(everyone, 5)
    net.same_chain()


def home_with(tmp_path, **config):
    home = tmp_path / "noeud"
    home.mkdir()
    with open(home / "config.json", "w") as f:
        json.dump(config, f)
    return str(home)


def test_the_command_changes_nothing_it_was_not_asked_to(tmp_path):
    a, b = bytes([1]) * 32, bytes([2]) * 32
    pin_a, pin_b = (pqauth.fingerprint(KeyPair.generate().public) for _ in range(2))
    home = home_with(tmp_path, peers=[f"{a.hex()}@10.0.0.1:26600", "10.0.0.2:26600"], pq_pins={b.hex(): pin_b.hex()})
    pins = os.path.join(home, "pq_pins.json")
    with open(pins, "w") as f:
        json.dump({a.hex(): pin_a.hex()}, f)
    config = open(os.path.join(home, "config.json")).read()
    # On a server the folder belongs to the node's user, and the operator types the
    # command as root: what the command rewrites must stay the node's.
    as_root = hasattr(os, "geteuid") and os.geteuid() == 0
    owner = lambda path: (os.stat(path).st_uid, os.stat(path).st_gid, os.stat(path).st_mode & 0o777)
    for path, mode in ((os.path.join(home, "config.json"), 0o640), (pins, 0o600)):
        os.chmod(path, mode)
        if as_root:
            os.chown(path, 12_345, 12_346)
    owned = {path: owner(path) for path in (os.path.join(home, "config.json"), pins)}

    out = regam("pq", "--home", home).stdout
    assert "pq_auth : learn" in out and pin_a.hex() in out and "1 connu(s), 0 pas encore" in out
    assert "sans clé de nœud" in out and "autres nœuds retenus : 1" in out

    # what is refused leaves both files as they were
    for args, said in ((("--oublier", "abcd"), "64 caractères"),
                       (("--oublier", b.hex()), "config.json (pq_pins)"),
                       (("--mode", "pinned", "--oublier", a.hex()), "une chose à la fois"),
                       (("--mode", "exigé"), "invalid choice")):
        refused = regam("pq", "--home", home, *args, check=False)
        assert refused.returncode != 0 and said in refused.stderr, refused.stderr
        assert open(os.path.join(home, "config.json")).read() == config
        assert json.load(open(pins)) == {a.hex(): pin_a.hex()}
    assert "rien n'a été modifié" in regam("pq", "--home", home, "--oublier", (bytes([3]) * 32).hex()).stdout
    refused = regam("pq", "--home", str(tmp_path / "ailleurs"), check=False)
    assert refused.returncode != 0 and "config.json absent" in refused.stderr

    # the mode, there and back; the rest of the configuration is kept
    assert "learn -> required" in regam("pq", "--home", home, "--mode", "required").stdout
    after = json.load(open(os.path.join(home, "config.json")))
    assert after.pop("pq_auth") == "required" and after == json.loads(config)
    assert "required -> learn" in regam("pq", "--home", home, "--mode", "learn").stdout
    assert owner(os.path.join(home, "config.json")) == owned[os.path.join(home, "config.json")]

    # forgetting a node
    assert "oubliée" in regam("pq", "--home", home, "--oublier", a.hex()).stdout
    assert json.load(open(pins)) == {} and owner(pins) == owned[pins]
    out = regam("pq", "--home", home).stdout
    assert "0 connu(s), 1 pas encore" in out
    refused = regam("pq", "--home", home, "--mode", "pinned", check=False)
    assert refused.returncode != 0 and "1 pair(s)" in refused.stderr

    # a damaged file is said, not replaced
    with open(pins, "w") as f:
        f.write("{")
    refused = regam("pq", "--home", home, check=False)
    assert refused.returncode != 0 and "illisible" in refused.stderr and open(pins).read() == "{"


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
