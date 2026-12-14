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


def test_the_rust_queue_says_what_the_python_queue_says(tmp_path):
    # everything offered to the queue of a Python node on two small networks, with what it
    # said: Rust is offered the same, between the same blocks, and must say the same,
    # hold the same transactions and hand them to a block in the same order. Fresh each run.
    fresh = str(tmp_path / "file.json.gz")
    made = subprocess.run([sys.executable, os.path.join(RUST, "vecteurs_file.py"), "--sortie", fresh,
                           "--graine", str(random.randrange(1 << 30))],
                          capture_output=True, text=True, timeout=900)
    assert made.returncode == 0, made.stderr
    for vectors in ({}, {"REGAM_VECTEURS_FILE": fresh}):          # the set of the repository, then the fresh one
        done = run(cargo, "test", "--release", "--quiet", "-p", "regam-core", "--test", "file", **vectors)
        assert done.returncode == 0, done.stdout + done.stderr


def test_the_rust_validator_answers_what_the_python_validator_answers(tmp_path):
    # everything one validator of two small Python networks was asked (proposals, quorums,
    # certificates, votes of others, restarts, a spoiled file) with what it answered and its
    # state after each request: Rust is asked the same with the same key, and must answer the
    # same, compose the same blocks byte for byte and write the same signing files. Fresh each run.
    fresh = str(tmp_path / "vote.json.gz")
    made = subprocess.run([sys.executable, os.path.join(RUST, "vecteurs_vote.py"), "--sortie", fresh,
                           "--graine", str(random.randrange(1 << 30))],
                          capture_output=True, text=True, timeout=900)
    assert made.returncode == 0, made.stderr
    for vectors in ({}, {"REGAM_VECTEURS_VOTE": fresh}):          # the set of the repository, then the fresh one
        done = run(cargo, "test", "--release", "--quiet", "-p", "regam-core", "--test", "vote", **vectors)
        assert done.returncode == 0, done.stdout + done.stderr


def test_the_rust_rounds_run_like_the_python_rounds(tmp_path):
    # Python validators ran together on a simulated clock through a mistreated network (a
    # proposer cut off, slow and lost messages, a clock ahead, a double vote, restarts), and
    # one of them was driven by hand through the cases a network seldom gives (exact quorums,
    # the budget of block bodies). Everything that reached the round driver of that one was
    # written down with its time, and everything that left it. The Rust driver is given the
    # same at the same times: same votes and proposals out, byte for byte, same alarms to the
    # last bit of their time, same state and same signing files after every line. Fresh each run.
    fresh = str(tmp_path / "tours.json.gz")
    made = subprocess.run([sys.executable, os.path.join(RUST, "vecteurs_tours.py"), "--sortie", fresh,
                           "--graine", str(random.randrange(1 << 30))],
                          capture_output=True, text=True, timeout=900)
    assert made.returncode == 0, made.stderr
    for vectors in ({}, {"REGAM_VECTEURS_TOURS": fresh}):         # the set of the repository, then the fresh one
        done = run(cargo, "test", "--release", "--quiet", "-p", "regam-core", "--test", "tours", **vectors)
        assert done.returncode == 0, done.stdout + done.stderr


def test_rust_reads_a_genesis_file_and_names_the_same_network(tmp_path):
    from regam import Blockchain, LocalNetwork
    from regam.upgrades import RULES
    net, _, genesis = LocalNetwork.create([10 * Params().min_deposit] * 3, {bytes(range(32)): 5})
    path = tmp_path / "genesis.json"
    path.write_text(genesis.to_json())
    done = run(cargo, "run", "--release", "--quiet", "--example", "outil", "--", "genese", str(path))
    assert done.returncode == 0, done.stderr
    lines = dict(line.rsplit(" ", 1) for line in done.stdout.splitlines())
    assert lines["genese"] == Blockchain(genesis).genesis_hash.hex() and lines["mainnet"] == "non"
    assert lines["validateurs"] == "3"
    # a new network takes every rule from its first block, in Rust as in Python
    assert all(lines[f"regle {rule}"] == "0" for rule in RULES)


def _stream(chain, first, last, bend=None):
    """Blocks as deploy/rejeu-rust.sh hands them to Rust: each with its certificate."""
    out = b""
    for height in range(first, last + 1):
        block, commit = chain.store.get(height)
        if bend and height == last:
            commit = bend(commit)
        out += len(block).to_bytes(4, "big") + block + len(commit).to_bytes(4, "big") + commit
    return out


def test_rust_replays_a_chain_with_its_certificates(tmp_path):
    from regam import UNIT, LocalNetwork, checkpoint
    from regam.block import Commit
    from regam.upgrades import RULES
    p = Params(epoch_blocks=5, committee_min=3, puzzle_log_n=4, puzzle_r=1, puzzle_bits=2)
    user = KeyPair.generate()
    net, keys, genesis = LocalNetwork.create([10 * p.min_deposit] * 4, {user.address: 50 * UNIT}, p,
                                             liquid=10 * UNIT)
    chain = net.nodes[0].chain
    for i in range(12):
        net.submit(transfer(user, keys[i % 4].address, UNIT, i, p.base_fee * 10, p.chain_id))
        net.mine()
        net.step()
        if i == 6:
            (tmp_path / "reprise.ckpt").write_bytes(checkpoint.encode(chain))
    (tmp_path / "genesis.json").write_text(genesis.to_json())
    (tmp_path / "regles.json").write_text(
        "{" + ", ".join(f'"{r}": {chain.state.activations[r]}' for r in RULES) + "}")
    base = [cargo, "run", "--release", "--quiet", "--example", "outil", "--", "rejoue",
            str(tmp_path / "genesis.json")]

    def replay(data, *more):
        done = subprocess.run(base + list(more), cwd=RUST, input=data, capture_output=True, timeout=900)
        lines = dict(line.split(" ", 1) for line in done.stdout.decode().splitlines())
        return done.returncode, lines

    code, said = replay(_stream(chain, 1, 12))
    assert code == 0 and "RÉUSSI" in said, said
    assert said["pointe"] == f"12 {chain.tip_hash.hex()}" and said["racine_etat"] == chain.tip.state_root.hex()
    assert said["blocs"] == "12" and said["en_circulation"] == str(chain.state.total_supply)
    # the rules given apart (a test network whose rules do not all start at block 1): the
    # same ones here, then the version 2 tickets said to start later, which this chain denies
    code, same = replay(_stream(chain, 1, 12), "--regles", str(tmp_path / "regles.json"))
    assert code == 0 and same["pointe"] == said["pointe"]
    (tmp_path / "autres.json").write_text('{"polw2": 6}')
    code, other = replay(_stream(chain, 1, 12), "--regles", str(tmp_path / "autres.json"))
    assert code == 1 and "le bloc 1 est refusé" in other["ÉCHEC"], other
    # from a picture of the state: its block first, then the blocks after it
    code, said = replay(_stream(chain, 7, 12), "--reprise", str(tmp_path / "reprise.ckpt"))
    assert code == 0 and said["depart"] == "7" and said["blocs"] == "5", said
    assert said["pointe"] == f"12 {chain.tip_hash.hex()}"
    code, said = replay(_stream(chain, 8, 12), "--reprise", str(tmp_path / "reprise.ckpt"))
    assert code == 1 and "ÉCHEC" in said                       # not the block of the picture

    # a certificate with a single vote: the block is refused, whatever its content
    def one_vote(raw):
        c = Commit.decode(raw)
        return Commit(c.height, c.round, c.block_hash, c.votes[:1]).encode()
    code, said = replay(_stream(chain, 1, 12, one_vote))
    assert code == 1 and said["ÉCHEC"] == ": le bloc 12 est refusé : commit lacks a 2/3 stake quorum", said
    code, said = replay(_stream(chain, 1, 12)[:-7])              # cut in the middle of a certificate
    assert code == 1 and "ÉCHEC" in said
    code, said = replay(_stream(chain, 2, 12))                   # block 1 missing
    assert code == 1 and "le bloc 2 est refusé" in said["ÉCHEC"]
