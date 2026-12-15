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


def test_the_key_file_and_the_pins(tmp_path):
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

    a, b, c = bytes([1]) * 32, bytes([2]) * 32, bytes([255]) * 32
    pin = lambda n: bytes([n]) * 32
    file = str(tmp_path / "pq_pins.json")
    pins = Pins(file, fixed={a: pin(10)})
    assert pins.get(a) == pin(10) and pins.get(b) is None
    assert pins.learn(b, pin(20)) and not pins.learn(b, pin(21)) and not pins.learn(a, pin(11))
    assert pins.get(b) == pin(20)
    again = Pins(file)                                   # the learned ones are on the disk, not the fixed
    assert again.get(b) == pin(20) and again.get(a) is None
    assert Pins(file, fixed={b: pin(99)}).get(b) == pin(99)      # what the operator wrote wins
    # a damaged file is not an empty file
    open(file, "w").write("{not json")
    with pytest.raises(ValueError, match="illisible"):
        Pins(file)
    with pytest.raises(ValueError):
        Pins(None, fixed={a: b"short"})
    assert pqauth.parse_pins({a.hex(): pin(5).hex()}) == {a: pin(5)} and pqauth.parse_pins(None) == {}
    for bad in ({"zz": pin(5).hex()}, {a.hex(): "00"}, {a.hex()[:10]: pin(5).hex()}):
        with pytest.raises(ValueError, match="pq_pins"):
            pqauth.parse_pins(bad)
    # full: a new node key is simply not remembered
    small = Pins()
    small.learned = {bytes([i // 256, i % 256]) * 16: pin(1) for i in range(pqauth.MAX_LEARNED)}
    assert not small.learn(c, pin(3)) and small.get(c) is None


def test_a_pin_the_operator_removed_stays_removed(tmp_path):
    """`regam pq --oublier` on a server whose node is running: the file is what counts.
    The running node does not write the pin back with the next one it learns, and it
    drops it when that node key shows another key."""
    a, b, c = bytes([1]) * 32, bytes([2]) * 32, bytes([3]) * 32
    pin = lambda n: bytes([n]) * 32
    file = str(tmp_path / "pq_pins.json")
    on_disk = lambda: {bytes.fromhex(k): bytes.fromhex(v) for k, v in json.load(open(file)).items()}
    node = Pins(file)                                       # the running node
    assert node.learn(a, pin(10)) and node.learn(b, pin(20))
    command = Pins(file)                                    # the operator's command
    assert command.forget(a) and not command.forget(a) and not command.forget(c)
    assert on_disk() == {b: pin(20)}
    # the node still has it in memory, and learns another pin: `a` is not written back
    assert node.get(a) == pin(10) and node.learn(c, pin(30))
    assert on_disk() == {b: pin(20), c: pin(30)}
    # `a` comes with another key: the node looks at the file before refusing
    assert node.refresh(a) is None and node.learn(a, pin(11)) and on_disk()[a] == pin(11)
    # a look at the file never drops what is still in it, nor what the operator fixed
    assert node.refresh(b) == pin(20) and node.refresh(bytes(32)) is None
    fixed = Pins(file, fixed={b: pin(99)})
    assert fixed.refresh(b) == pin(99) and not fixed.forget(bytes(32))
    # a file that cannot be read drops nothing
    open(file, "w").write("{")
    assert node.refresh(b) == pin(20) and node.get(c) == pin(30)
    # ... and the next pin learned puts back what the node knows
    assert node.learn(bytes([4]) * 32, pin(40))
    assert on_disk() == {a: pin(11), b: pin(20), c: pin(30), bytes([4]) * 32: pin(40)}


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
            assert json.load(open(tmp_path / "b" / "pq_pins.json")) == {a.node_id.hex(): a.pq_id.hex()}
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

    - With an ML-DSA key of its own: refused, whatever the mode.
    - With no proof at all, as a node of the version before: refused when A is in
      `pinned` or `required`; accepted, with a warning in the log, when A is in `learn`."""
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
            await wait_until(lambda: a.said.said("refusé", "une autre clé post-quantique"))
            await asyncio.sleep(0.5)
            assert a.p2p.peer_count() == 0 and x.p2p.peer_count() == 0
            # ... and when it is the attacker that calls A
            x.p2p.add_peer("127.0.0.1", a.p2p.port, a.node_id)
            await asyncio.sleep(0.8)
            assert a.p2p.peer_count() == 0 and x.p2p.peer_count() == 0
            assert a.p2p.pq_pins.get(v_id) == v.pq_id               # what A remembers did not move
            await x.stop()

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
