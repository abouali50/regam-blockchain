"""The network stays available while a node is busy with the post-quantum proof.

A node answers a caller's handshake before it knows who calls: two key exchanges and,
with the proof, a signature (2 to 3 ms of computing for each caller; the measures are in
tests/mesure_pq.py). These tests:

- a validator of a real network of five (real processes) under a rain of handshakes of
  strangers, with proofs, without, with false ones: the blocks keep their pace, the five
  still sit, its memory does not grow, its log does not fill;
- the faults a node counts: none for a peer refused over its post-quantum key (it did
  nothing wrong on the wire), one for a proof that is false;
- new connections from unknown addresses are held to a rate in all, whatever the number
  of addresses; this machine and the configured peers are never held.

Author: Aziz Mernissi."""
import asyncio
import json
import os

import pytest

import mesure_pq
from regam import KeyPair, noise, p2p, pqauth
from regam.chain import Genesis
from regam.guard import FAULT_BAD_HANDSHAKE, Guard
from regam.noise import NoiseXX
from regam.p2p import Peer
from regam.service import NodeService
from test_bascule_pq import ROOT, VALIDATORS, Network, old_code
from test_cli import procs                                              # noqa: F401 (fixture)
from test_network import FAST, make_genesis, wait_until


def test_blocks_keep_their_pace_while_a_validator_is_called_by_strangers(tmp_path, procs):  # noqa: F811
    net = Network(tmp_path, procs, old_code(tmp_path))
    for i in range(VALIDATORS):
        net.start(i, ROOT)
    net.together()
    net.advance(range(VALIDATORS), 15)
    genesis = Genesis.from_json(open(os.path.join(net.dir, "genesis.json")).read())
    prologue = b"regam/p2p/1" + genesis.header(genesis.build_state(0)).hash
    target, port, seconds, rate = 2, net.base + 4, 8, 40
    calm = mesure_pq.watch(net, target, seconds)
    assert calm["blocs_par_s"] > 2.5, calm
    accepted = "acceptée (HELLO reçu)"          # the node's first encrypted message arrived and reads
    for kind, outcome in (("preuve", accepted), ("sans", accepted), ("fausse", "refusée")):
        wet = mesure_pq.watch(net, target, seconds, mesure_pq.rain(port, prologue, kind, seconds, rate))
        # every caller was answered, and each was told what the node thinks of it: nothing
        # else happened (no caller left without an answer, none counted as accepted on silence)
        assert set(wet["pluie"]) == {outcome}, (kind, wet["pluie"])
        assert wet["pluie"][outcome] >= 0.9 * seconds * rate, (kind, wet["pluie"])
        # the blocks kept their pace, and nothing waited
        assert wet["blocs_par_s"] >= 0.8 * calm["blocs_par_s"], (kind, calm, wet)
        assert wet["attente_max_ms"] < 2_000, (kind, wet)
        # the node did not grow, and wrote nothing for callers it has no reason to name
        assert wet["memoire_ko"] < calm["memoire_ko"] + 30_000, (kind, calm, wet)
        assert wet["lignes"] <= 5, (kind, wet)
    net.advance(range(VALIDATORS), 5)
    net.same_chain()
    assert json.loads(open(os.path.join(net.homes[target], "config.json")).read()).get("pq_auth") is None
    assert net.pins(target)[1].keys() == {net.node_ids[j] for j in range(VALIDATORS) if j != target}   # no stranger kept


def counted(node):
    """Every fault `node` counts from now on: (weight, reason)."""
    noted, fault = [], node.p2p.guard.fault

    def note(ip, weight, reason="", fault=fault):
        noted.append((weight, reason))
        return fault(ip, weight, reason)
    node.p2p.guard.fault = note
    return noted


async def call(node, pq=None, payload=None):
    """A caller made by hand. `pq`: the ML-DSA key it proves; `payload`: what it sends
    in place of a proof. Returns True if the node kept the connection."""
    reader, writer = await asyncio.open_connection("127.0.0.1", node.p2p.port)
    peer, key = Peer(reader, writer, True), noise.generate_key()
    try:
        hs = NoiseXX(True, key, node.p2p.prologue)
        peer.write_raw(hs.write())
        hs.read(await asyncio.wait_for(peer.read_raw(), 5))
        if payload is None and pq is not None:
            payload = lambda t: pqauth.make_proof(pq, True, t, noise.public_bytes(key))
        peer.write_raw(hs.write(payload or b""))
        try:
            await asyncio.wait_for(peer.read_raw(), 1)
            return True
        except (asyncio.IncompleteReadError, ConnectionError):
            return False
    finally:
        writer.close()


def test_a_peer_refused_over_its_key_is_not_at_fault_and_a_false_proof_is():
    async def scenario():
        genesis, _, _ = make_genesis()
        strict = NodeService(genesis, None, timing=FAST, pq_auth=pqauth.REQUIRED, guard=Guard(exempt_loopback=False))
        open_ = NodeService(genesis, None, timing=FAST, guard=Guard(exempt_loopback=False))
        await strict.start(), await open_.start()
        try:
            faults = {name: counted(node) for name, node in (("strict", strict), ("open", open_))}
            key = KeyPair.generate()
            # accepted, or refused for what it is: no fault either way
            assert await call(open_, pq=key) and await call(open_) and await call(strict, pq=key)
            assert not await call(strict)                                   # no proof, `required`
            assert faults == {"strict": [], "open": []}
            # a proof that is not one: the handshake fails, and that is a fault
            for node, name in ((open_, "open"), (strict, "strict")):
                assert not await call(node, payload=bytes([1]) + os.urandom(pqauth.PROOF_LEN - 1))
                assert not await call(node, payload=b"\x01")
                await wait_until(lambda: len(faults[name]) == 2)
                assert {weight for weight, _ in faults[name]} == {FAULT_BAD_HANDSHAKE}
        finally:
            await strict.stop(), await open_.stop()

    asyncio.run(scenario())


def test_new_connections_of_unknown_addresses_are_held_to_a_rate_in_all(monkeypatch):
    """The limit is on all unknown addresses together. One address alone is already held
    to two connections a second; lifted here, to see the limit in all by itself."""
    monkeypatch.setattr(p2p, "CONN_RATE", 10_000)
    monkeypatch.setattr(p2p, "CONN_BURST", 10_000)
    monkeypatch.setattr(p2p, "MAX_PER_IP", 10_000)
    monkeypatch.setattr(p2p, "INBOUND_RATE", 0.001)
    monkeypatch.setattr(p2p, "INBOUND_BURST", 6)

    async def answered(node):
        """Does the node answer the first message of a caller?"""
        reader, writer = await asyncio.open_connection("127.0.0.1", node.p2p.port)
        peer = Peer(reader, writer, True)
        try:
            peer.write_raw(NoiseXX(True, noise.generate_key(), node.p2p.prologue).write())
            await asyncio.wait_for(peer.read_raw(), 3)
            return True
        except (asyncio.IncompleteReadError, ConnectionError, asyncio.TimeoutError):
            return False
        finally:
            writer.close()

    async def scenario():
        genesis, _, _ = make_genesis()
        node = NodeService(genesis, None, timing=FAST, guard=Guard(exempt_loopback=False))
        await node.start()
        try:
            signed = []
            make = pqauth.make_proof
            monkeypatch.setattr(pqauth, "make_proof", lambda *args: signed.append(1) or make(*args))
            first = [await answered(node) for _ in range(20)]
            # six were answered; for the fourteen others the node computed nothing at all
            assert first == [True] * 6 + [False] * 14 and len(signed) == 6
            # a configured peer's address is never held (here: this machine's own address)
            node.p2p.guard.trusted.add("127.0.0.1")
            assert all([await answered(node) for _ in range(20)]) and len(signed) == 26
        finally:
            await node.stop()

    asyncio.run(scenario())


def test_the_real_limits():
    assert (p2p.INBOUND_RATE, p2p.INBOUND_BURST, p2p.CONN_RATE, p2p.CONN_BURST, p2p.MAX_PER_IP) == (50, 100, 2, 10, 8)
    assert pqauth.MAX_LEARNED == 4_096
