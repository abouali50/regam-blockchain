"""The post-quantum proof of the nodes' identity between the two implementations and
the two versions: a Rust node of one version among Python nodes of the other.

- the Rust node of the version BEFORE the proof (built from its commit), as a validator
  in a committee of Python validators of this version: it sits, votes, its blocks are
  final, and no Python node counts a fault against it;
- the Rust node of THIS version as a validator among Python validators of the version
  before, real processes: the same, through the ends of several epochs, and no Python
  node of the version before counts a fault against it.

The first build of the Rust node of the version before takes a few minutes; it is kept
in rust/target/ for the next runs.

Author: Aziz Mernissi."""
import asyncio
import json
import os
import shutil
import subprocess

import pytest

from regam import pqauth
from test_bascule_pq import ROOT, SAME_RULES, VALIDATORS, Network, old_code, wait_for
from test_cli import procs                                                         # noqa: F401 (fixture)
from test_network import heights, make_genesis, wait_until
from test_rust_validateur import (PARAMS, certificates, launch_watched, never_signed_twice, noeud,  # noqa: F401
                                  start_rust, stop_all)

RUST = os.path.join(ROOT, "rust")
cargo = shutil.which("cargo")
pytestmark = pytest.mark.skipif(cargo is None, reason="cargo absent")


@pytest.fixture(scope="module")
def old_noeud():
    """The Rust node of the version before the proof, built once from its commit."""
    folder = os.path.join(RUST, "target", f"avant-{SAME_RULES[:12]}")
    binary = os.path.join(folder, "rust", "target", "release", "regam-noeud")
    if not os.path.exists(binary):
        archive = subprocess.run(["git", "-C", ROOT, "archive", SAME_RULES, "rust"], capture_output=True)
        if archive.returncode != 0:
            pytest.skip(f"version {SAME_RULES[:12]} absente de ce dépôt (git fetch origin)")
        os.makedirs(folder, exist_ok=True)
        subprocess.run(["tar", "-x", "-C", folder], input=archive.stdout, check=True)
        done = subprocess.run([cargo, "build", "--release", "--quiet", "-p", "regam-noeud"],
                              cwd=os.path.join(folder, "rust"), capture_output=True, text=True, timeout=1800)
        assert done.returncode == 0, done.stderr[-3000:]
    assert not os.path.exists(os.path.join(folder, "rust", "regam-noeud", "src", "pqauth.rs"))
    return binary


def test_a_rust_validator_of_the_version_before_sits_among_python_validators_of_this_one(old_noeud, tmp_path):
    async def scenario():
        genesis, vkeys, _ = make_genesis(4, PARAMS)
        nodes = await launch_watched(genesis, vkeys[:3])           # this version, each with its proof
        rust = None
        try:
            assert all(n.pq_id is not None for n in nodes)
            await wait_until(lambda: min(heights(nodes)) >= 3)
            rust = await start_rust(old_noeud, tmp_path, genesis, vkeys[3], nodes, "--blocs", 40, duration=60)
            assert await rust.end() == 0, "\n".join(rust.lines[-30:])
            assert not rust.said("cle_pq")                         # it knows nothing of the proof
            # it voted: its signature is in the certificates of the blocks made meanwhile
            signed = sum(any(v.validator == vkeys[3].address for v in commit.votes)
                         for _, commit in certificates(nodes[0]))
            assert signed >= 25, signed
            proposed = sum(block.header.proposer == vkeys[3].address for block, _ in certificates(nodes[0]))
            assert proposed >= 3, proposed
            # the Python nodes took it as it is: a peer without proof, no fault, nothing remembered
            never_signed_twice(nodes, vkeys[3])
            assert all(n.p2p.pq_peer_count() == 2 for n in nodes)  # the two other Python nodes
        finally:
            await stop_all(nodes, *([rust] if rust else []))

    asyncio.run(scenario())


def test_a_rust_validator_of_this_version_sits_among_python_validators_of_the_version_before(noeud, tmp_path, procs):  # noqa: F811
    old = old_code(tmp_path, SAME_RULES)
    net = Network(tmp_path, procs, old, watched=True, epoch_blocks=40)
    four, last = range(VALIDATORS - 1), VALIDATORS - 1
    for i in four:
        net.start(i, old)                                          # the fifth validator will be the Rust node
    wait_for(lambda: all(net.peers(i) == VALIDATORS - 2 for i in four) and net.height(0) >= 5, 60)
    folder = str(tmp_path / "rust")
    os.makedirs(folder)
    command = [noeud, "valide", os.path.join(net.dir, "genesis.json"), "--cle", os.path.join(net.homes[last], "key.json"),
               "--dossier", folder, "--delais", "0.2,2.0,1.0,1.0,1.0", "--duree", "600"]
    for i in four:
        command += ["--pair", f"127.0.0.1:{net.base + 2 * i}@{net.node_ids[i]}"]
    with open(os.path.join(folder, "journal.txt"), "wb") as log:
        rust = subprocess.Popen(command, stdout=log, stderr=subprocess.STDOUT)
    procs.append(rust)
    said = lambda: open(os.path.join(folder, "journal.txt")).read()
    address = json.load(open(os.path.join(net.homes[last], "key.json")))["address"]
    # it catches up, sits and votes with them, through the ends of three epochs
    wait_for(lambda: net.height(0) >= 130, 240)
    tip = net.height(0) - 1
    recent = [net.block(0, h) for h in range(tip - 40, tip + 1)]
    assert sum(block["proposer"] == address for block in recent) >= 3, said()[-2000:]
    assert all(net.status(i)["validators"] == VALIDATORS for i in four)
    assert len({net.block(i, tip)["hash"] for i in four}) == 1
    # each Python node of the version before is a peer without proof for it, said once
    assert "cle_pq " in said() and "mode learn" in said()
    assert said().count("sans preuve post-quantique") == len(four) and "refusé" not in said()
    assert sorted(os.listdir(folder)) == ["journal.txt", "node_key.json", "node_pq_key.json", "noeud.lock",
                                          "sign_state.json", "sign_state.json.block"]
    assert pqauth.read_small(os.path.join(folder, "pq_pins.json")) is None       # nothing to remember
    # no node of the version before counted a fault against it
    assert {i: net.against_a_peer(i) for i in four} == {i: [] for i in four}
