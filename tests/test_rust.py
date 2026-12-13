"""The Rust code (rust/regam-core, v1 step 1) against the Python reference: fresh
vectors each run, and a signature made by Rust checked by Python. Skipped where
cargo is missing. Author: Aziz Mernissi."""
import os
import random
import shutil
import subprocess
import sys

import pytest

from regam import KeyPair, Params, transfer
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
