"""The Rust code (rust/regam-core, v1 step 1) against the Python reference: fresh
vectors each run, and a signature made by Rust checked by Python. Skipped where
cargo is missing. Author: Aziz Mernissi."""
import os
import random
import shutil
import subprocess
import sys

import pytest

from regam import KeyPair, Params, beacon, polw, transfer
from regam.crypto import verify
from regam.transaction import TRANSFER, Transaction

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RUST = os.path.join(ROOT, "rust")
cargo = shutil.which("cargo")
pytestmark = pytest.mark.skipif(cargo is None, reason="cargo absent")


def run(*args, **env):
    return subprocess.run(args, cwd=RUST, env={**os.environ, **env}, capture_output=True,
                          text=True, timeout=900)


def test_rust_gives_the_same_bytes_as_python(tmp_path):
    # the set kept in the repository, then a larger one nobody has seen before
    done = run(cargo, "test", "--release", "--quiet")
    assert done.returncode == 0, done.stdout + done.stderr
    fresh = str(tmp_path / "vecteurs.json")
    made = subprocess.run([sys.executable, os.path.join(RUST, "vecteurs.py"), "--sortie", fresh,
                           "--taille", "3", "--graine", str(random.randrange(1 << 30))],
                          capture_output=True, text=True, timeout=600)
    assert made.returncode == 0, made.stderr
    done = run(cargo, "test", "--release", "--quiet", REGAM_VECTEURS=fresh)
    assert done.returncode == 0, done.stdout + done.stderr


def test_python_accepts_what_rust_signs():
    kp = KeyPair(bytes(range(32)))
    tx = Transaction(Params().chain_id, TRANSFER, kp.public, 0, bytes(range(1, 33)), 5, 1000)
    done = run(cargo, "run", "--release", "--quiet", "--example", "outil", "--", "signe",
               kp.seed().hex(), tx.hash.hex())
    assert done.returncode == 0, done.stderr
    public, signature = (bytes.fromhex(line) for line in done.stdout.split())
    assert public == kp.public                         # the same key from the same seed
    tx.signature = signature
    assert tx.verify_signature() and verify(kp.public, tx.hash, signature)
    assert Transaction.decode(tx.encode()).hash == tx.hash
    assert signature != transfer(kp, tx.to, 5, 0, 1000, tx.chain_id).signature   # Python's is randomized


def outil(*args):
    done = run(cargo, "run", "--release", "--quiet", "--example", "outil", "--", *map(str, args))
    assert done.returncode == 0, done.stderr
    return bytes.fromhex(done.stdout.strip())


def test_python_accepts_what_rust_mines():
    # the puzzle of the mainnet's size, solved by Rust, checked by Python
    kp = KeyPair(bytes(range(32)))
    for log_n in (4, 14):
        params = Params(puzzle_log_n=log_n)
        seed = bytes([log_n]) * 32
        proof = outil("mine", log_n, seed.hex(), kp.address.hex())
        assert len(proof) == polw.proof_len(params) and polw.verify2(params, seed, kp.address, proof)
        assert not polw.verify2(params, seed, bytes(32), proof)
    # the beacon part of a ticket: an anchor first, then the next value of the chain
    anchor = outil("part", kp.seed().hex(), 7)
    assert anchor == beacon.part(kp.seed(), None, 7) and anchor[0] == beacon.ANCHOR
    onion = (7, 7, anchor[1:])
    reveal = outil("part", kp.seed().hex(), 9, 7, 7, anchor[1:].hex())
    assert reveal[0] == beacon.REVEAL
    beacon.check(onion, 9, reveal[0], reveal[1:])            # Python accepts Rust's value


def test_the_rust_machine_agrees_with_the_python_machine(tmp_path):
    # thousands of fresh random programs, the example contracts with random calls:
    # the same receipts, byte for byte, and the same state after every transaction
    fresh = str(tmp_path / "rsvm.json")
    made = subprocess.run([sys.executable, os.path.join(RUST, "vecteurs_rsvm.py"), "--sortie", fresh,
                           "--hasard", "4000", "--exemples", "6",
                           "--graine", str(random.randrange(1 << 30))],
                          capture_output=True, text=True, timeout=600)
    assert made.returncode == 0, made.stderr
    done = run(cargo, "test", "--release", "--quiet", "--test", "rsvm", REGAM_VECTEURS_RSVM=fresh)
    assert done.returncode == 0, done.stdout + done.stderr


def test_rust_rebuilds_the_state_root_from_a_python_checkpoint(tmp_path):
    # pictures of a live network and random writes, fresh each run: the same roots
    fresh = str(tmp_path / "etat.json")
    made = subprocess.run([sys.executable, os.path.join(RUST, "vecteurs_etat.py"), "--sortie", fresh,
                           "--blocs", "16", "--series", "300",
                           "--graine", str(random.randrange(1 << 30))],
                          capture_output=True, text=True, timeout=600)
    assert made.returncode == 0, made.stderr
    done = run(cargo, "test", "--release", "--quiet", "--test", "etat", REGAM_VECTEURS_ETAT=fresh)
    assert done.returncode == 0, done.stdout + done.stderr


def test_the_rust_rules_agree_with_the_python_node(tmp_path):
    # whole chains replayed from their genesis (the same state root at every block) and
    # thousands of transactions, good and bad: accepted with the same result, or
    # refused with the same words. Fresh keys, traffic and transactions each run.
    fresh = str(tmp_path / "regles.json.gz")
    made = subprocess.run([sys.executable, os.path.join(RUST, "vecteurs_regles.py"), "--sortie", fresh,
                           "--essais", "0.2", "--graine", str(random.randrange(1 << 30))],
                          capture_output=True, text=True, timeout=900)
    assert made.returncode == 0, made.stderr
    done = run(cargo, "test", "--release", "--quiet", "--test", "regles", REGAM_VECTEURS_REGLES=fresh)
    assert done.returncode == 0, done.stdout + done.stderr


def test_rust_reads_a_genesis_file_and_names_the_same_network(tmp_path):
    from regam import Blockchain, LocalNetwork
    net, _, genesis = LocalNetwork.create([10 * Params().min_deposit] * 3, {bytes(range(32)): 5})
    path = tmp_path / "genesis.json"
    path.write_text(genesis.to_json())
    done = run(cargo, "run", "--release", "--quiet", "--example", "outil", "--", "genese", str(path))
    assert done.returncode == 0, done.stderr
    lines = dict(line.rsplit(" ", 1) for line in done.stdout.splitlines())
    assert lines["genese"] == Blockchain(genesis).genesis_hash.hex() and lines["mainnet"] == "non"
    assert lines["validateurs"] == "3" and lines["regle polw2"] == "0"
