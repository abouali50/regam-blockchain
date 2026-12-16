"""The post-quantum proof of a node's identity (regam/pqauth.py).

A node used to prove who it is with its X25519 node key alone. It now also proves an
ML-DSA-65 key bound to that node key, inside the same handshake. These tests cover:

- the proof itself: what it is bound to, and everything that is not a proof;
- two nodes that prove both keys and remember each other's;
- nodes of the version before, which send no proof, on one network with the others;
- the attacker this is for: someone who holds a node's X25519 key (a quantum computer
  would find it from the public key) but not its ML-DSA key;
- the three modes for a peer that shows no proof: learn, pinned, required.

The update of a running network, node by node, is in tests/test_bascule_pq.py.

Author: Aziz Mernissi."""
import asyncio
import json
import os
import shutil
import stat

import pytest

from regam import KeyPair, noise, pqauth
from regam.noise import NoiseXX
from regam.pqauth import LEARN, PINNED, REQUIRED, Pins, ProofError
from regam.service import NodeService
from test_network import FAST, heights, make_genesis, wait_until

TRANSCRIPT, NODE_KEY = bytes(range(64)), bytes(range(32))


# ------------------------------------------------------------------ the proof itself

def test_a_proof_is_bound_to_the_handshake_the_role_and_the_node_key():
    key = KeyPair.generate()
    proof = pqauth.make_proof(key, True, TRANSCRIPT, NODE_KEY)
    assert len(proof) == pqauth.PROOF_LEN == 1 + 1953 + 3309 and proof[0] == 1
    assert pqauth.check_proof(proof, True, TRANSCRIPT, NODE_KEY) == key.public
    # the same bytes in another handshake, in the other role, or for another node key
    other = bytes([TRANSCRIPT[0] ^ 1]) + TRANSCRIPT[1:]
    for args in ((True, other, NODE_KEY), (False, TRANSCRIPT, NODE_KEY), (True, TRANSCRIPT, bytes(32))):
        with pytest.raises(ProofError, match="invalid"):
            pqauth.check_proof(proof, *args)
    # 32 bytes that tell one ML-DSA key from another
    assert len(pqauth.fingerprint(key.public)) == 32
    assert pqauth.fingerprint(key.public) != pqauth.fingerprint(KeyPair.generate().public)


def test_what_is_not_a_proof_is_never_taken_for_no_proof():
    key = KeyPair.generate()
    proof = pqauth.make_proof(key, False, TRANSCRIPT, NODE_KEY)
    assert pqauth.check_proof(b"", False, TRANSCRIPT, NODE_KEY) is None      # a node of the version before
    damaged = {
        "one byte": b"\x01",
        "truncated": proof[:-1],
        "too long": proof + b"\x00",
        "another version": b"\x02" + proof[1:],
        "version zero": b"\x00" + proof[1:],
        "another algorithm": proof[:1] + b"\x02" + proof[2:],
        "a bit of the key": proof[:100] + bytes([proof[100] ^ 1]) + proof[101:],
        "a bit of the signature": proof[:-10] + bytes([proof[-10] ^ 1]) + proof[-9:],
        "the signature of someone else": proof[:1954] + KeyPair.generate().sign(b"x"),
        "zeros": bytes(pqauth.PROOF_LEN),
    }
    for name, payload in damaged.items():
        try:
            pqauth.check_proof(payload, False, TRANSCRIPT, NODE_KEY)
        except ProofError:
            continue
        raise AssertionError(f"taken for a proof, or for no proof: {name}")


def handshake_with_proofs(a_pq, b_pq, tamper=None):
    """A whole handshake between an initiator and a responder that each add their proof.
    Returns what each side verified: (the responder's key seen by A, the initiator's seen by B)."""
    a_key, b_key = noise.generate_key(), noise.generate_key()
    a, b = NoiseXX(True, a_key, b"net"), NoiseXX(False, b_key, b"net")
    b.read(a.write())
    m2 = b.write(lambda t: pqauth.make_proof(b_pq, False, t, noise.public_bytes(b_key)))
    seen_by_a = pqauth.check_proof(a.read(m2), False, a.payload_hash, a.remote_static)
    m3 = a.write(lambda t: pqauth.make_proof(a_pq, True, t, noise.public_bytes(a_key)))
    payload = b.read(m3)
    if tamper:
        payload = tamper(payload)
    seen_by_b = pqauth.check_proof(payload, True, b.payload_hash, b.remote_static)
    assert a.complete and b.complete
    return seen_by_a, seen_by_b


def test_in_a_real_handshake_each_side_verifies_the_other_and_a_recorded_proof_is_useless():
    a_pq, b_pq = KeyPair.generate(), KeyPair.generate()
    assert handshake_with_proofs(a_pq, b_pq) == (b_pq.public, a_pq.public)
    # A proof recorded in one connection, played in another: the two handshakes do not
    # have the same one-time keys, so not the same hash.
    recorded = []
    handshake_with_proofs(a_pq, b_pq, tamper=lambda p: recorded.append(p) or p)
    with pytest.raises(ProofError, match="invalid"):
        handshake_with_proofs(KeyPair.generate(), b_pq, tamper=lambda p: recorded[0])
    # the proof is the payload of the message: nothing else changes on the wire
    sizes = []
    for payload in (b"", lambda t: pqauth.make_proof(b_pq, False, t, bytes(32))):
        a, b = NoiseXX(True, noise.generate_key(), b"p"), NoiseXX(False, noise.generate_key(), b"p")
        b.read(a.write())
        sizes.append(len(b.write(payload)))
    assert sizes[0] == noise.DH_LEN + (noise.KEM_CT_LEN + 16) + (noise.DH_LEN + 16) + 16
    assert sizes[1] == sizes[0] + pqauth.PROOF_LEN


def test_the_key_file(tmp_path):
    path = str(tmp_path / "node_pq_key.json")
    key = pqauth.load_or_create_key(path)
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    assert pqauth.load_or_create_key(path).public == key.public
    assert json.load(open(path))["fingerprint"] == pqauth.fingerprint(key.public).hex()
    # a key file that cannot be read is never replaced by a new key
    damaged = str(tmp_path / "damaged.json")
    for content in ("{", "{}", '{"private_key": "zz"}'):
        open(damaged, "w").write(content)
        with pytest.raises(pqauth.FileError, match="illisible"):
            pqauth.load_or_create_key(damaged)
        assert open(damaged).read() == content
    # ... and a link is never followed, neither to read a key nor to create one
    elsewhere = str(tmp_path / "elsewhere.json")
    os.symlink(path, elsewhere)
    with pytest.raises(pqauth.FileError):
        pqauth.load_or_create_key(elsewhere)
    dangling = str(tmp_path / "dangling.json")
    os.symlink(str(tmp_path / "target-that-must-not-appear"), dangling)
    with pytest.raises((pqauth.FileError, OSError)):
        pqauth.load_or_create_key(dangling)
    assert not os.path.exists(tmp_path / "target-that-must-not-appear")


A, B, C, D = (bytes([n]) * 32 for n in (1, 2, 3, 4))


def pin(n):
    return bytes([n]) * 32


def on_disk(file):
    """(fixed, learned) as any program reads the file."""
    return pqauth.decode_pins(open(file, "rb").read())


def test_what_a_node_remembers_and_where_it_comes_from(tmp_path):
    file = str(tmp_path / "pq_pins.json")
    pins = Pins(file, config={A: pin(10)})
    assert pins.get(A) == pin(10) and pins.origin(A) == "config" and pins.get(B) is None
    assert pins.learn(B, pin(20)) and not pins.learn(B, pin(21)) and not pins.learn(A, pin(11))
    assert pins.get(B) == pin(20) and pins.origin(B) == "learned" and pins.origin(C) is None
    assert on_disk(file) == ({}, {B: pin(20)}) and stat.S_IMODE(os.stat(file).st_mode) == 0o600
    # after a restart: what was learned is on the disk; what config.json said is not in the file
    again = Pins(file)
    assert again.get(B) == pin(20) and again.get(A) is None
    # the three origins, the first that speaks wins: config.json, fixed by the command, learned
    assert again.fix({B: pin(20), C: pin(30)}) == [B, C]            # B: learned, now fixed
    assert on_disk(file) == ({B: pin(20), C: pin(30)}, {}) and again.origin(B) == "fixed"
    assert Pins(file, config={B: pin(99)}).get(B) == pin(99)
    assert again.fix({B: pin(20)}) == []                            # nothing to change
    # another fingerprint for a node that has one: a rotation, and it must be said
    with pytest.raises(pqauth.RotationNeeded) as refused:
        again.fix({B: pin(21), D: pin(40)})
    assert refused.value.node_keys == [B] and on_disk(file) == ({B: pin(20), C: pin(30)}, {})
    assert again.fix({B: pin(21), D: pin(40)}, rotation=True) == [B, D] and again.get(B) == pin(21)
    assert again.forget(B) == "fixed" and again.forget(B) is None and again.get(B) is None
    assert again.learn(B, pin(22)) and again.forget(B) == "learned"
    # the pins of config.json
    with pytest.raises(ValueError):
        Pins(None, config={A: b"short"})
    assert pqauth.parse_pins({A.hex(): pin(5).hex()}) == {A: pin(5)} and pqauth.parse_pins(None) == {}
    for bad in ({"zz": pin(5).hex()}, {A.hex(): "00"}, {A.hex()[:10]: pin(5).hex()}, {A.hex(): 7}):
        with pytest.raises(ValueError, match="pq_pins"):
            pqauth.parse_pins(bad)


def test_the_file_of_pins_is_read_strictly(tmp_path):
    """An entry that cannot be read is never dropped in silence, and a file that is not
    one stops the node: forgetting who is who is the operator's decision."""
    file = str(tmp_path / "pq_pins.json")
    good = {A.hex(): pin(1).hex()}
    # the file of version 0.9.4 (a bare table of learned pins) is still read ...
    json.dump(good, open(file, "w"))
    old = Pins(file)
    assert (old.fixed, old.learned) == ({}, {A: pin(1)})
    # ... and written in today's form at the next change
    assert old.learn(B, pin(2)) and json.load(open(file))["version"] == 2
    assert on_disk(file) == ({}, {A: pin(1), B: pin(2)})
    for content in ("{not json", "[]", '"text"', json.dumps({"version": 3, "learned": good}),
                    json.dumps({"version": True, "learned": good}), json.dumps({"version": 2, "apprises": good}),
                    json.dumps({"version": 2, "learned": {"zz": "00"}}), json.dumps({A.hex(): "00"}),
                    json.dumps({"version": 2, "learned": {A.hex(): pin(1).hex()[:-2]}}),
                    json.dumps({"version": 2, "fixed": good, "learned": good}),
                    json.dumps({"version": 2, "fixed": [], "learned": good})):
        open(file, "w").write(content)
        with pytest.raises(pqauth.FileError, match="illisible"):
            Pins(file)
        assert open(file).read() == content
    # a link, a folder: never followed, never read
    os.remove(file)
    os.symlink(str(tmp_path / "other.json"), file)
    json.dump(good, open(tmp_path / "other.json", "w"))
    with pytest.raises(pqauth.FileError):
        Pins(file)
    os.remove(file)
    os.mkdir(file)
    with pytest.raises(pqauth.FileError):
        Pins(file)


def test_configured_and_allowed_peers_are_always_remembered(tmp_path, monkeypatch):
    """Correction A. The limit on learned pins is for ordinary peers. Whatever strangers
    filled, a configured or allowed peer that shows its key later is remembered."""
    monkeypatch.setattr(pqauth, "MAX_LEARNED", 5)
    file = str(tmp_path / "pq_pins.json")
    pins = Pins(file)
    pins.priority.update({A, B})
    strangers = [bytes([200 + i]) * 32 for i in range(8)]
    assert [pins.learn(k, pin(9)) for k in strangers] == [True] * 5 + [False] * 3
    assert all(pins.get(k) is None for k in strangers[5:])
    # full for strangers; the two configured peers still come in, and are on the disk
    assert pins.learn(A, pin(1)) and pins.learn(B, pin(2))
    assert on_disk(file)[1] == {A: pin(1), B: pin(2), **{k: pin(9) for k in strangers[:5]}}
    # they do not count as ordinary ones: a place freed is a place for a stranger again
    assert pins.forget(strangers[0]) == "learned" and pins.learn(strangers[7], pin(9))
    assert not pins.learn(strangers[6], pin(9))
    # the same without a file (a node without a folder)
    bare = Pins()
    bare.priority.add(A)
    assert [bare.learn(k, pin(9)) for k in strangers[:6]] == [True] * 5 + [False] and bare.learn(A, pin(1))
    # the real limit
    monkeypatch.undo()
    assert pqauth.MAX_LEARNED == 4_096


def test_the_file_is_the_reference_for_a_running_node(tmp_path):
    """What the operator's command writes counts at once for the node that runs: fixed,
    forgotten, replaced. And the node never writes back what the operator removed."""
    file = str(tmp_path / "pq_pins.json")
    said = []
    node = Pins(file, report=said.append)                   # the running node
    assert node.learn(A, pin(10)) and node.learn(B, pin(20))
    command = Pins(file, wait=5.0)                          # the operator's command
    assert command.forget(A) == "learned" and command.fix({C: pin(30)}) == [C]
    # the node still has its own view; it looks at the file before it decides anything
    assert node.get(A) == pin(10) and node.get(C) is None
    node.refresh()
    assert node.get(A) is None and node.get(B) == pin(20) and node.get(C) == pin(30) and node.origin(C) == "fixed"
    # without that look, a change the node makes still starts from the file, not from its memory
    node2 = Pins(file)
    assert command.forget(B) == "learned"
    assert node2.get(B) == pin(20) and node2.learn(D, pin(40))
    assert on_disk(file) == ({C: pin(30)}, {D: pin(40)}) and node2.get(B) is None
    # the operator fixed a pin at the very moment the node was about to learn another one
    assert command.fix({A: pin(11)}) == [A]
    assert not node2.learn(A, pin(12)) and node2.get(A) == pin(11)
    # a rotation fixed by the command: the node takes it at its next look
    assert command.fix({C: pin(31)}, rotation=True) == [C]
    node.refresh()
    assert node.get(C) == pin(31)
    # the file removed by the operator: the node forgets with it
    os.remove(file)
    node.refresh()
    assert node.get(C) is None and node.get(D) is None
    # a file that cannot be read changes nothing, and is said once, then said when it is over
    assert node.learn(A, pin(1)) and not said
    open(file, "w").write("{")
    node.refresh(), node.refresh()
    assert node.get(A) == pin(1) and len(said) == 1 and "illisible" in said[0] and "garde" in said[0]
    assert node.learn(B, pin(2)) and node.get(B) == pin(2)          # kept in memory: the file is not replaced
    assert open(file).read() == "{" and len(said) == 2 and "écriture impossible" in said[1]
    os.remove(file)
    node.RETRY = 0.0
    node.refresh()                                                  # readable again: what waited is written
    assert on_disk(file) == ({}, {B: pin(2)}) and not node.unsaved
    assert [line for line in said[2:] if "de nouveau possible" in line]


def test_a_pin_that_cannot_be_written_is_kept_and_written_later(tmp_path, monkeypatch):
    file = str(tmp_path / "pq_pins.json")
    said = []
    node = Pins(file, report=said.append)
    assert node.learn(A, pin(1))
    real = pqauth.write_atomic

    def full_disk(*_args, **_kwargs):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(pqauth, "write_atomic", full_disk)
    assert node.learn(B, pin(2)) and node.learn(C, pin(3))          # the node goes on
    assert node.get(B) == pin(2) and node.unsaved == {B: pin(2), C: pin(3)}
    assert on_disk(file) == ({}, {A: pin(1)}) and len(said) == 1 and "écriture impossible" in said[0]
    # the operator's command, it, must know that nothing was written
    with pytest.raises(OSError):
        Pins(file).fix({D: pin(4)})
    with pytest.raises(OSError):
        Pins(file).forget(A)
    assert on_disk(file) == ({}, {A: pin(1)})
    node.refresh()                                                  # too early to try again
    assert on_disk(file) == ({}, {A: pin(1)})
    monkeypatch.setattr(pqauth, "write_atomic", real)
    # meanwhile the operator fixed another key for C: the file knows better than what waited
    assert Pins(file).fix({C: pin(33)}) == [C]
    node.RETRY = 0.0
    node.refresh()
    assert on_disk(file) == ({C: pin(33)}, {A: pin(1), B: pin(2)}) and node.get(C) == pin(33) and not node.unsaved
    assert "de nouveau possible" in said[-1]


def _learn_many(file, first, count):
    pins = Pins(file, wait=30.0)
    for i in range(first, first + count):
        assert pins.learn(i.to_bytes(32, "big"), pin(i % 250 + 1))


def test_several_programs_write_the_file_at_once(tmp_path):
    """The node, the command and anything else that writes pq_pins.json take turns: no
    pin written by one is lost by another, and the file is whole at every moment."""
    import multiprocessing
    file = str(tmp_path / "pq_pins.json")
    ctx = multiprocessing.get_context("fork")
    writers = [ctx.Process(target=_learn_many, args=(file, 1_000 * n, 40)) for n in range(1, 5)]
    for w in writers:
        w.start()
    command = Pins(file, wait=30.0)
    fixed = {}
    for i in range(25):                                     # the operator's command, meanwhile
        key = (90_000 + i).to_bytes(32, "big")
        fixed[key] = pin(7)
        assert command.fix({key: pin(7)}) == [key]
        on_disk(file)                                       # readable at every moment
    for w in writers:
        w.join(60)
        assert w.exitcode == 0
    kept_fixed, learned = on_disk(file)
    assert kept_fixed == fixed
    assert learned == {i.to_bytes(32, "big"): pin(i % 250 + 1) for n in range(1, 5) for i in range(1_000 * n, 1_000 * n + 40)}
    assert not [name for name in os.listdir(tmp_path) if name.endswith(".tmp")]
    # the Rust node writes the same file under the same lock: two of them join the others
    rust = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "rust", "target", "release",
                        "regam-noeud")
    if os.path.exists(rust):
        import subprocess
        again = [ctx.Process(target=_learn_many, args=(file, 10_000 * n, 40)) for n in range(1, 3)]
        nodes = [subprocess.Popen([rust, "essai-empreintes", str(tmp_path), str(100_000 * n), "40"],
                                  stdout=subprocess.PIPE, text=True) for n in range(1, 3)]
        for w in again:
            w.start()
        for i in range(25):
            assert command.forget((90_000 + i).to_bytes(32, "big")) == "fixed"       # the command, meanwhile
        for w in again:
            w.join(60)
            assert w.exitcode == 0
        assert [n.communicate(timeout=60)[0].strip() for n in nodes] == ["retenues 40"] * 2
        kept_fixed, both = on_disk(file)
        assert kept_fixed == {} and len(both) == len(learned) + 160
        assert all(both[i.to_bytes(32, "big")] == pin(i % 250 + 1)
                   for first in (10_000, 20_000, 100_000, 200_000) for i in range(first, first + 40))
        assert json.load(open(file))["version"] == 2 and open(file, "rb").read() == pqauth.encode_pins({}, both)
    # a lock nobody releases: the node does not wait for ever, and keeps the pin in memory
    if pqauth.fcntl is not None:
        said = []
        with pqauth._Lock(file, 1.0):
            stuck = Pins(file, report=said.append, wait=0.05)
            assert stuck.learn(A, pin(1)) and stuck.unsaved == {A: pin(1)} and "écriture impossible" in said[0]
            with pytest.raises(OSError):
                Pins(file, wait=0.05).forget(A)


def test_a_file_is_replaced_entirely_or_not_at_all(tmp_path):
    """Correction B, the writing itself: never through a link, never under a name someone
    could have prepared, with the rights of the file it replaces."""
    file = str(tmp_path / "config.json")
    open(file, "w").write("old")
    os.chmod(file, 0o640)
    pqauth.write_atomic(file, b"new")
    assert open(file).read() == "new" and stat.S_IMODE(os.stat(file).st_mode) == 0o640
    pqauth.write_atomic(str(tmp_path / "fresh.json"), b"x")
    assert stat.S_IMODE(os.stat(tmp_path / "fresh.json").st_mode) == 0o600
    # the name version 0.9.4 used for its temporary file, prepared as a link by someone else
    victim = tmp_path / "victim"
    victim.write_text("precious")
    os.symlink(str(victim), file + ".tmp")
    pqauth.write_atomic(file, b"newer")
    assert victim.read_text() == "precious" and os.path.islink(file + ".tmp") and open(file).read() == "newer"
    # the file itself replaced by a link: refused, nothing written anywhere
    os.remove(file)
    os.symlink(str(victim), file)
    with pytest.raises(pqauth.FileError, match="ordinaire"):
        pqauth.write_atomic(file, b"gotcha")
    assert victim.read_text() == "precious"
    assert pqauth.read_small(str(tmp_path / "nothing")) is None
    with pytest.raises(pqauth.FileError):
        pqauth.read_small(file)                             # a link is not read either
    # nothing is left behind, even when the writing fails
    with pytest.raises(OSError):
        pqauth.write_atomic(str(tmp_path / "no-such-folder" / "f"), b"x")
    assert sorted(os.listdir(tmp_path)) == ["config.json", "config.json.tmp", "fresh.json", "victim"]


def test_the_one_rule_of_admission():
    """pqauth.decide: every case, written out. The same table is in the vectors the Rust
    node reads (rust/vecteurs_reseau.py), so that both decide alike."""
    kept, other = pin(1), pin(2)
    cases = {
        # (mode, kept, proved) -> verdict
        (LEARN, None, None): "accept", (PINNED, None, None): "accept", (REQUIRED, None, None): "refuse-no-proof",
        (LEARN, kept, None): "accept-warn", (PINNED, kept, None): "refuse-withdrawn",
        (REQUIRED, kept, None): "refuse-no-proof",
        (LEARN, None, kept): "accept", (PINNED, None, kept): "accept", (REQUIRED, None, kept): "accept",
        (LEARN, kept, kept): "accept", (PINNED, kept, kept): "accept", (REQUIRED, kept, kept): "accept",
        (LEARN, kept, other): "accept-other-key", (PINNED, kept, other): "refuse-other-key",
        (REQUIRED, kept, other): "refuse-other-key",
    }
    assert len(cases) == 15
    for (mode, pinned, proved), verdict in cases.items():
        assert pqauth.decide(mode, pinned, proved) == verdict, (mode, pinned, proved)
    # `learn` refuses nobody, whatever is kept and whatever is proved: for an honest peer
    # it is the version before. And nothing is accepted that is not in ACCEPTED.
    assert all(pqauth.decide(LEARN, pinned, proved) in pqauth.ACCEPTED
               for pinned in (None, kept) for proved in (None, kept, other))
    assert set(pqauth.ACCEPTED) == {v for v in cases.values() if v.startswith("accept")}


def test_an_identity_card_is_bound_to_its_network_its_node_and_its_fingerprint():
    genesis, other_network = bytes([7]) * 32, bytes([8]) * 32
    validator = KeyPair.generate()
    short = pqauth.make_card(A, pin(1))
    assert short == f"regam-pq1 {A.hex()} {pin(1).hex()}"
    assert pqauth.parse_card(short, genesis) == pqauth.Card(A, pin(1)) and pqauth.parse_card(short, genesis).address is None
    signed = pqauth.make_card(A, pin(1), genesis, validator)
    card = pqauth.parse_card(signed, genesis)
    assert (card.node_key, card.pin, card.signer, card.address) == (A, pin(1), validator.public, validator.address)
    # the same signature under another network, another node key, another fingerprint
    words = signed.split()
    for changed in ([words[0], B.hex()] + words[2:], words[:2] + [pin(2).hex()] + words[3:]):
        with pytest.raises(ValueError, match="SIGNATURE FAUSSE"):
            pqauth.parse_card(" ".join(changed), genesis)
    with pytest.raises(ValueError, match="SIGNATURE FAUSSE"):
        pqauth.parse_card(signed, other_network)
    # a card signs nothing else: its digest has a tag of its own
    assert pqauth.card_digest(genesis, A, pin(1)) != pqauth._signed(True, genesis, A)
    for bad in ("", "regam-pq1", f"regam-pq2 {A.hex()} {pin(1).hex()}", f"regam-pq1 {A.hex()} zz",
                f"regam-pq1 {A.hex()[:-2]} {pin(1).hex()}", " ".join(words[:4]), signed + " 00"):
        with pytest.raises(ValueError):
            pqauth.parse_card(bad, genesis)
    # a file of cards
    text = f"# les validateurs\n\n{signed}\n{pqauth.make_card(B, pin(2))}\n{short}\n"
    cards = pqauth.parse_cards(text, genesis)
    assert [(c.node_key, c.signer is not None) for c in cards] == [(A, True), (B, False)]
    with pytest.raises(ValueError, match="ligne 2 : deux empreintes"):
        pqauth.parse_cards(short + "\n" + pqauth.make_card(A, pin(9)), genesis)
    with pytest.raises(ValueError, match="ligne 3"):
        pqauth.parse_cards(short + "\n\nn'importe quoi", genesis)


@pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() != 0, reason="il faut être root pour quitter root")
def test_the_command_gives_up_root_for_the_owner_of_the_folder(tmp_path):
    """Correction B, least privilege: launched as root on a folder that belongs to the
    node's user, the command becomes that user for good."""
    import subprocess
    import sys
    home = tmp_path / "noeud"
    home.mkdir()
    os.chown(home, 12_345, 12_346)
    os.chmod(tmp_path, 0o755)
    # root starts with other groups of its own (as on a real server: adm, sudo, docker…):
    # none of them may be left once the command has become the node's user
    code = ("import os, sys; sys.path.insert(0, sys.argv[2]); from regam import pqauth\n"
            "os.setgroups([4242, 4243]); assert sorted(os.getgroups()) == [4242, 4243]\n"
            "print(pqauth.drop_privileges(sys.argv[1]), os.getuid(), os.geteuid(), os.getgid(), os.getgroups())\n"
            "try:\n    os.setuid(0); print('root again')\nexcept OSError:\n    print('for good')\n")
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    run = lambda folder: subprocess.run([sys.executable, "-c", code, str(folder), root], capture_output=True,
                                        text=True, timeout=60)
    out = run(home)
    assert out.stdout.split("\n")[:2] == ["True 12345 12345 12346 []", "for good"], out.stdout + out.stderr
    # a folder of root's: nothing to give up ...
    mine = tmp_path / "a-root"
    mine.mkdir(mode=0o700)
    assert run(mine).stdout.startswith("False 0 0 0 [4242, 4243]")    # (and nothing was touched)
    # ... unless others may write in it, or it is not a folder: refused
    os.chmod(mine, 0o777)
    assert "FileError" in run(mine).stderr and "chmod 700" in run(mine).stderr
    os.symlink(str(home), tmp_path / "lien")
    assert "FileError" in run(tmp_path / "lien").stderr


# ------------------------------------------------------------------------- real nodes

class Log(list):
    def __call__(self, line):
        self.append(line)

    def said(self, *words):
        return [line for line in self if all(w in line for w in words)]


async def start(genesis, key=None, home=None, peers=(), **options):
    """A node; `peers`: nodes to dial, pinned to their node key as an operator's
    configuration does."""
    log = options.pop("log", None) or Log()
    svc = NodeService(genesis, key, home=str(home) if home else None, timing=FAST, log=log, **options)
    svc.said = log
    await svc.start()
    for other in peers:
        svc.p2p.add_peer("127.0.0.1", other.p2p.port, other.node_id)
    return svc


async def stop(*nodes):
    for n in nodes:
        await n.stop()


def link(a, b):
    """The live connections of `a` to `b`."""
    return a.p2p.peers.get(b.node_id, [])


def test_two_nodes_prove_both_keys_and_remember_them(tmp_path):
    async def scenario():
        genesis, _, _ = make_genesis()
        a = await start(genesis, home=tmp_path / "a")
        b = await start(genesis, home=tmp_path / "b", peers=[a])
        try:
            await wait_until(lambda: link(a, b) and link(b, a))
            assert a.pq_id != b.pq_id and len(a.pq_id) == 32
            assert link(b, a)[0].pq_id == a.pq_id and link(a, b)[0].pq_id == b.pq_id
            assert a.p2p.pq_peer_count() == b.p2p.pq_peer_count() == 1
            # B chose to reach A: it remembers A's key. A did not choose B: a stranger that
            # connects once is checked, not remembered.
            assert b.p2p.pq_pins.get(a.node_id) == a.pq_id and b.said.said("clé post-quantique retenue")
            assert a.p2p.pq_pins.get(b.node_id) is None
            assert on_disk(tmp_path / "b" / "pq_pins.json") == ({}, {a.node_id: a.pq_id})
            # ... until A is told about B
            a.p2p.add_peer("127.0.0.1", b.p2p.port, b.node_id)
            await wait_until(lambda: a.p2p.pq_pins.get(b.node_id) == b.pq_id)
            # the keys are kept: after a restart B is the same node and knows A already
            b_id, b_pq, port = b.node_id, b.pq_id, a.p2p.port
            await b.stop()
            b = await start(genesis, home=tmp_path / "b", peers=[a], pq_auth=PINNED)
            assert (b.node_id, b.pq_id) == (b_id, b_pq) and b.p2p.pq_pins.get(a.node_id) == a.pq_id
            await wait_until(lambda: link(b, a) and link(a, b))
            assert a.p2p.port == port and not b.said.said("retenue")      # nothing new to learn
        finally:
            await stop(a, b)

    asyncio.run(scenario())


def test_nodes_of_the_version_before_and_new_ones_make_blocks_together():
    """Two validators that send no proof and ignore the one they receive (what a node
    of the version before does), and two that prove their key: one network."""
    async def scenario():
        genesis, vkeys, _ = make_genesis(4)
        nodes = []
        try:
            for i, key in enumerate(vkeys):
                nodes.append(await start(genesis, key, peers=nodes, pq=i >= 2))
            old, new = nodes[:2], nodes[2:]
            await wait_until(lambda: min(heights(nodes)) >= 12 and all(n.p2p.peer_count() == 3 for n in nodes))
            assert all(n.pq_id is None and n.p2p.pq_peer_count() == 0 for n in old)
            assert all(n.p2p.pq_peer_count() == 1 for n in new)
            assert link(new[1], new[0])[0].pq_id == new[0].pq_id and link(new[0], old[0])[0].pq_id is None
            # a new node remembers nothing about a node that proved nothing
            assert all(n.p2p.pq_pins.get(o.node_id) is None for n in new for o in old)
        finally:
            await stop(*nodes)

    asyncio.run(scenario())


def with_node_key_of(victim_home, home):
    """A folder for a node that holds the victim's X25519 node key: what a quantum
    computer gives an attacker. Never its ML-DSA key."""
    os.makedirs(home)
    shutil.copy(os.path.join(victim_home, "node_key.json"), os.path.join(home, "node_key.json"))
    assert not os.path.exists(os.path.join(home, "node_pq_key.json"))
    return str(home)


@pytest.mark.parametrize("mode", [LEARN, PINNED, REQUIRED])
def test_the_x25519_key_of_a_node_is_not_enough_to_pose_as_it(tmp_path, mode):
    """A knows V: it reached it once and remembers its ML-DSA key. V goes away and an
    attacker answers at V's address with V's X25519 node key.

    - A in `pinned` or `required`: refused, with an ML-DSA key of its own as with no
      proof at all.
    - A in `learn`: accepted both ways, with a warning in the log. `learn` protects
      nothing (the attacker has only to send no proof) and refuses nobody; what A
      remembers of V does not move."""
    async def scenario():
        genesis, _, _ = make_genesis()
        v = await start(genesis, home=tmp_path / "v")
        a = await start(genesis, home=tmp_path / "a", peers=[v], pq_auth=mode)
        attackers = []
        try:
            await wait_until(lambda: link(a, v))
            assert a.p2p.pq_pins.get(v.node_id) == v.pq_id
            port, v_id = v.p2p.port, v.node_id
            await v.stop()
            await wait_until(lambda: not link(a, v))

            # the attacker, with an ML-DSA key of its own, where V was
            home = with_node_key_of(tmp_path / "v", tmp_path / "attacker1")
            x = await start(genesis, home=home, p2p_port=port)
            attackers.append(x)
            assert x.node_id == v_id and x.pq_id != v.pq_id
            if mode == LEARN:
                await wait_until(lambda: a.p2p.peer_count() == 1)
                assert a.said.said("ATTENTION", "une autre clé post-quantique", "Accepté : pq_auth vaut learn")
                assert not a.said.said("refusé :") and link(a, x)[0].pq_id == x.pq_id
            else:
                await wait_until(lambda: a.said.said("refusé", "une autre clé post-quantique"))
                await asyncio.sleep(0.5)
                assert a.p2p.peer_count() == 0 and x.p2p.peer_count() == 0
                # ... and when it is the attacker that calls A
                x.p2p.add_peer("127.0.0.1", a.p2p.port, a.node_id)
                await asyncio.sleep(0.8)
                assert a.p2p.peer_count() == 0 and x.p2p.peer_count() == 0
            assert a.p2p.pq_pins.get(v_id) == v.pq_id               # what A remembers did not move
            assert pqauth.decode_pins(open(tmp_path / "a" / "pq_pins.json", "rb").read()) == ({}, {v_id: v.pq_id})
            await x.stop()
            await wait_until(lambda: a.p2p.peer_count() == 0)

            # the attacker, with no proof at all
            home = with_node_key_of(tmp_path / "v", tmp_path / "attacker2")
            y = await start(genesis, home=home, p2p_port=port, pq=False)
            attackers.append(y)
            assert y.node_id == v_id
            if mode == LEARN:
                await wait_until(lambda: a.p2p.peer_count() == 1)
                assert link(a, y)[0].pq_id is None and a.p2p.pq_peer_count() == 0
                assert a.said.said("attention", "ne prouve plus")
            else:
                await wait_until(lambda: a.said.said("refusé", mode))
                await asyncio.sleep(0.5)
                assert a.p2p.peer_count() == 0 and y.p2p.peer_count() == 0
        finally:
            await stop(a, *attackers)

    asyncio.run(scenario())


def test_required_refuses_every_node_without_a_proof_and_learn_does_not_mind():
    async def scenario():
        genesis, _, _ = make_genesis()
        strict = await start(genesis, pq_auth=REQUIRED)
        open_ = await start(genesis)
        old = await start(genesis, pq=False, peers=[strict, open_])
        new = await start(genesis, peers=[strict])
        try:
            await wait_until(lambda: link(strict, new) and link(open_, old))
            await wait_until(lambda: strict.said.said("refusé", "required"))
            await asyncio.sleep(0.4)
            assert list(strict.p2p.peers) == [new.node_id] and list(old.p2p.peers) == [open_.node_id]
            # the strict node calling the old one: refused as well
            strict.p2p.add_peer("127.0.0.1", old.p2p.port, old.node_id)
            await asyncio.sleep(0.6)
            assert list(strict.p2p.peers) == [new.node_id]
        finally:
            await stop(strict, open_, old, new)
        # a node that has no post-quantum key cannot ask the others for theirs
        with pytest.raises(ValueError, match="without a post-quantum key"):
            NodeService(genesis, None, timing=FAST, pq=False, pq_auth=PINNED)
        with pytest.raises(ValueError, match="pq_auth"):
            NodeService(genesis, None, timing=FAST, pq_auth="strict")

    asyncio.run(scenario())


class Liar:
    """An ML-DSA key that shows one public key and signs with another."""

    def __init__(self):
        self._shown, self._other = KeyPair.generate(), KeyPair.generate()
        self.public = self._shown.public

    def sign(self, message):
        return self._other.sign(message)


def test_a_wrong_proof_fails_the_handshake_in_every_mode():
    """Not "no proof": a peer that sends a proof that does not verify is dropped, even by
    a node in `learn`, in both directions."""
    async def scenario():
        genesis, _, _ = make_genesis()
        target = await start(genesis)
        liar = await start(genesis)
        liar.p2p.pq_key = Liar()
        honest = await start(genesis, peers=[target])
        try:
            liar.p2p.add_peer("127.0.0.1", target.p2p.port, target.node_id)
            target.p2p.add_peer("127.0.0.1", liar.p2p.port, liar.node_id)
            await wait_until(lambda: link(target, honest))
            await asyncio.sleep(1.0)
            assert list(target.p2p.peers) == [honest.node_id] and liar.p2p.peer_count() == 0
            assert target.p2p.pq_pins.get(liar.node_id) is None
        finally:
            await stop(target, liar, honest)

    asyncio.run(scenario())


def test_what_the_operator_fixes_counts_for_a_running_node(tmp_path):
    """A runs in `pinned` and is never restarted. The operator's command (here: what it
    does to the file) changes what A decides at the very next connection."""
    async def scenario():
        genesis, _, _ = make_genesis()
        v = await start(genesis, home=tmp_path / "v")
        a = await start(genesis, home=tmp_path / "a", peers=[v], pq_auth=PINNED)
        command = Pins(str(tmp_path / "a" / "pq_pins.json"), wait=5.0)
        others = []
        try:
            await wait_until(lambda: link(a, v))
            port, v_id, old_key = v.p2p.port, v.node_id, v.pq_id
            assert a.p2p.pq_pins.origin(v_id) == "learned"
            # V changes its key (a rotation, or a key that was lost): refused
            await v.stop()
            os.remove(tmp_path / "v" / "node_pq_key.json")
            v = await start(genesis, home=tmp_path / "v", p2p_port=port)
            assert v.node_id == v_id and v.pq_id != old_key
            await wait_until(lambda: a.said.said("refusé", "une autre clé post-quantique"))
            assert not link(a, v)
            # the operator fixes the new fingerprint, from V's card: A lets it in, nothing restarted
            with pytest.raises(pqauth.RotationNeeded):
                command.fix({v_id: v.pq_id})
            assert command.fix({v_id: v.pq_id}, rotation=True) == [v_id]
            await wait_until(lambda: link(a, v), timeout=20)
            assert a.p2p.pq_pins.origin(v_id) == "fixed" and link(a, v)[0].pq_id == v.pq_id

            # W was never seen by A, but the operator fixed its fingerprint first: no trust
            # on first use. Someone else answers at W's address with W's node key: refused.
            w_home = tmp_path / "w"
            w = await start(genesis, home=w_home)
            w_id, w_pq, w_port = w.node_id, w.pq_id, w.p2p.port
            await w.stop()
            assert command.fix({w_id: w_pq}) == [w_id]
            x = await start(genesis, home=with_node_key_of(w_home, tmp_path / "x"), p2p_port=w_port)
            others.append(x)
            assert x.node_id == w_id and x.pq_id != w_pq
            a.p2p.add_peer("127.0.0.1", w_port, w_id)
            await wait_until(lambda: len(a.said.said("refusé", "une autre clé post-quantique")) >= 2)
            assert w_id not in a.p2p.peers and a.p2p.pq_pins.get(w_id) == w_pq
            await x.stop()
            w = await start(genesis, home=w_home, p2p_port=w_port)
            others.append(w)
            await wait_until(lambda: w_id in a.p2p.peers, timeout=20)

            # V put back on a version without the proof: refused by A (pinned) ...
            await v.stop()
            v = await start(genesis, home=tmp_path / "v", p2p_port=port, pq=False)
            await wait_until(lambda: a.said.said("refusé", "ne prouve plus"))
            assert not link(a, v)
            # ... until the operator makes A forget it
            assert command.forget(v_id) == "fixed"
            await wait_until(lambda: link(a, v), timeout=20)
            assert link(a, v)[0].pq_id is None and a.p2p.pq_pins.get(v_id) is None
        finally:
            await stop(a, v, *others)

    asyncio.run(scenario())


def test_strangers_cannot_take_the_place_of_a_configured_peer(tmp_path, monkeypatch):
    """Correction A on real nodes. A reaches more strangers than it may remember; the peer
    of its configuration, updated last, is remembered all the same."""
    monkeypatch.setattr(pqauth, "MAX_LEARNED", 2)

    async def scenario():
        genesis, _, _ = make_genesis()
        strangers = [await start(genesis) for _ in range(3)]
        late = await start(genesis, pq=False)                 # the configured peer, not updated yet
        a = await start(genesis, home=tmp_path / "a", peers=[late])
        try:
            for s in strangers:                               # reached once, as a discovered address is
                asyncio.ensure_future(a.p2p._dial_once("127.0.0.1", s.p2p.port, s.node_id))
            await wait_until(lambda: all(link(a, s) for s in strangers) and link(a, late))
            kept = [s for s in strangers if a.p2p.pq_pins.get(s.node_id) is not None]
            assert len(kept) == 2 and a.said.said("la liste des pairs ordinaires est pleine")
            assert all(link(a, s)[0].pq_id == s.pq_id for s in strangers)      # checked all the same
            # the configured peer is updated: its key is remembered, list full or not
            port, late_id = late.p2p.port, late.node_id
            await late.stop()
            late2 = NodeService(genesis, None, timing=FAST, p2p_port=port)
            late2.p2p.static_key = late.p2p.static_key        # the same node, now with the proof
            late2.p2p.node_id = late_id
            await late2.start()
            strangers.append(late2)
            await wait_until(lambda: a.p2p.pq_pins.get(late_id) == late2.pq_id, timeout=20)
            fixed, learned = on_disk(tmp_path / "a" / "pq_pins.json")
            assert fixed == {} and len(learned) == 3 and learned[late_id] == late2.pq_id
        finally:
            await stop(a, late, *strangers)

    asyncio.run(scenario())


def test_the_log_cannot_be_filled_with_lines_about_peers():
    """However many node keys come back, the lines about their post-quantum keys are
    bounded: thirty in a row, then one every two seconds, and the rest is counted."""
    async def scenario():
        genesis, _, _ = make_genesis()
        node = await start(genesis)
        try:
            del node.said[:]
            for i in range(500):
                node.p2p._say(i.to_bytes(32, "big"), "aucune", "refusé : il ne prouve aucune clé post-quantique")
            assert len(node.said) == 30 and node.p2p._unsaid == 470
            node.p2p._say(bytes(32), "aucune", "encore")           # the same peer, the same thing: once
            node.p2p._say_rate.tokens = 1.0
            node.p2p._say(bytes([9]) * 32, "autre", "refusé : il prouve une autre clé")
            assert len(node.said) == 32 and "470 ligne(s) non écrite(s)" in node.said[30]
        finally:
            await stop(node)

    asyncio.run(scenario())
