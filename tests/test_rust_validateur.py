"""A Rust node that votes (rust/regam-noeud, v1 step 5c, second stage) with Python
validators, on a network that never leaves this machine: it proposes blocks the Python
validators accept, its votes make blocks final, it comes back from a kill without
signing twice, and it refuses to sign where it must not. Skipped where cargo is missing.
Author: Aziz Mernissi."""
import asyncio
import dataclasses
import gc
import json
import os
import shutil
import signal
import subprocess

import pytest

from regam import UNIT, KeyPair, Node, format_address, noise, stake, transfer
from regam.block import NIL, PRECOMMIT, PREVOTE, Block, Commit, Vote
from regam.codec import Writer
from regam.consensus import make_vote, select_proposer
from regam.noise import NoiseXX
from regam.p2p import MSG_BLOCKS, MSG_GET_BLOCKS, MSG_GET_PEERS, MSG_HELLO, MSG_PEERS, MSG_VOTE, Peer
from regam.service import NodeService
from regam import upgrades
from regam.transaction import TICKET, ticket_len
from regam.upgrades import NETWORK_NUMBERS, NEVER
from test_network import FAST, FEE, P, heights, launch, make_genesis, wait_until

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RUST = os.path.join(ROOT, "rust")
cargo = shutil.which("cargo")
pytestmark = pytest.mark.skipif(cargo is None, reason="cargo absent")

# A number of its own: never the number of a real network (docs/NUMERO-DE-RESEAU.md).
PARAMS = dataclasses.replace(P, chain_id=1_931_337_001)
DELAYS = "0.05,0.4,0.2,0.2,0.2"            # the delays of test_network.FAST


@pytest.fixture(scope="module")
def noeud():
    """The Rust node, built once."""
    done = subprocess.run([cargo, "build", "--release", "--quiet", "-p", "regam-noeud"], cwd=RUST,
                          capture_output=True, text=True, timeout=900)
    assert done.returncode == 0, done.stderr
    return os.path.join(RUST, "target", "release", "regam-noeud")


class Rust:
    """A Rust node running, and what it says line by line."""

    def __init__(self, proc):
        self.proc, self.lines = proc, []
        self.reading = asyncio.ensure_future(self._read())

    async def _read(self):
        async for raw in self.proc.stdout:
            self.lines.append(raw.decode().rstrip("\n"))

    def said(self, start):
        return [line for line in self.lines if line.startswith(start)]

    def value(self, word):
        """What follows the first line that starts with `word`."""
        return self.said(word + " ")[0].split(" ", 1)[1]

    async def until(self, start, timeout=30.0):
        loop = asyncio.get_running_loop()
        end = loop.time() + timeout
        while not self.said(start):
            assert self.proc.returncode is None, "\n".join(self.lines[-30:])
            assert loop.time() < end, f"« {start} » jamais dit :\n" + "\n".join(self.lines[-30:])
            await asyncio.sleep(0.02)
        return self.said(start)[0]

    async def until_has(self, text, timeout=30.0):
        loop = asyncio.get_running_loop()
        end = loop.time() + timeout
        while not any(text in line for line in self.lines):
            assert loop.time() < end, f"« {text} » jamais dit :\n" + "\n".join(self.lines[-30:])
            await asyncio.sleep(0.02)

    async def kill(self):
        if self.proc.returncode is None:
            self.proc.kill()
        await self.proc.wait()
        await self.reading

    async def end(self, timeout=60.0):
        await asyncio.wait_for(self.proc.wait(), timeout)
        await self.reading
        return self.proc.returncode


def write_key(path, kp):
    with open(path, "w") as f:
        json.dump({"address": format_address(kp.address), "public_key": kp.public.hex(),
                   "private_key": kp.seed().hex()}, f)


async def start_rust(noeud, tmp, genesis, key, peers, *extra, name="rust", duration=40):
    """Start a Rust node on `genesis`; `key`: the validator key it votes with, or None."""
    tmp = str(tmp)
    with open(os.path.join(tmp, f"{name}-genesis.json"), "w") as f:      # each node reads its own copy
        f.write(genesis.to_json())
    args = [noeud, "valide", os.path.join(tmp, f"{name}-genesis.json"), "--delais", DELAYS, "--duree", str(duration)]
    if key is not None:
        write_key(os.path.join(tmp, f"{name}-cle.json"), key)
        args += ["--cle", os.path.join(tmp, f"{name}-cle.json"), "--dossier", os.path.join(tmp, name)]
    for peer in peers:
        args += ["--pair", peer if isinstance(peer, str) else f"127.0.0.1:{peer.p2p.port}@{peer.node_id.hex()}"]
    proc = await asyncio.create_subprocess_exec(*args, *map(str, extra), stdout=asyncio.subprocess.PIPE,
                                                stderr=asyncio.subprocess.STDOUT)
    return Rust(proc)


def refuses(noeud, tmp, genesis, *args):
    """What the node says when it refuses to start: nothing may have been signed."""
    tmp = str(tmp)
    with open(os.path.join(tmp, "genesis.json"), "w") as f:
        f.write(genesis.to_json())
    done = subprocess.run([noeud, "valide", os.path.join(tmp, "genesis.json"), *map(str, args)],
                          capture_output=True, text=True, timeout=60)
    assert done.returncode == 1 and "ÉCHEC" in done.stdout, done.stdout + done.stderr
    return done.stdout


async def launch_watched(genesis, keys):
    """Python validators that note every fault they find in what a peer sends them
    (a message that does not decode or does not verify, a flood, a failed handshake)."""
    nodes = await launch(genesis, keys)
    for n in nodes:
        watch(n)
    return nodes


def watch(n):
    """Note every fault this Python node finds in what a peer sends it."""
    n.faults = []
    fault = n.p2p.guard.fault

    def noted(ip, weight, reason="", fault=fault, faults=n.faults):
        faults.append(reason)
        return fault(ip, weight, reason)
    n.p2p.guard.fault = noted
    return n


def epoch_of_height(height):
    return (height - 1) // PARAMS.epoch_blocks


def certificates(node, since=1):
    """(block, its finality certificate) of every block this Python node holds."""
    chain = node.node.chain
    for height in range(since, chain.height + 1):
        raw_block, raw_commit = chain.store.get(height)
        yield Block.decode(raw_block), Commit.decode(raw_commit)


def late_votes(chain, height):
    """The votes for block `height` that came after it was final: carried by the next
    block, or, for the last block, held by the chain until the next one."""
    if height < chain.height:
        return list(Block.decode(chain.store.get(height + 1)[0]).votes)
    return list(chain.tip_votes.values())


def never_signed_twice(nodes, key, deposit=10 * PARAMS.min_deposit):
    """No Python node holds two different votes of this validator for one step, its
    deposit is whole, and it was not put aside for it."""
    for n in nodes:
        assert not n.faults, f"un nœud Python a trouvé une faute chez un pair : {n.faults}"
        assert key.address not in n.node.evidence, "deux votes différents pour la même étape"
        account = n.node.chain.state.committed(key.address)
        assert not account.jailed and account.stake == deposit
        for block, _ in certificates(n):
            for e in block.evidence:
                who = "le validateur Rust" if e.vote_a.validator == key.address else e.vote_a.validator.hex()[:12]
                raise AssertionError(f"preuve de double vote au bloc {block.header.height} contre {who} : "
                                     f"{(e.vote_a.height, e.vote_a.round, e.vote_a.kind, e.vote_a.block_hash.hex()[:8])} "
                                     f"et {(e.vote_b.height, e.vote_b.round, e.vote_b.kind, e.vote_b.block_hash.hex()[:8])}")


async def stop_all(nodes, *rust):
    for r in rust:
        await r.kill()
    await asyncio.sleep(0.05)               # the Python nodes see the connections of the killed nodes end
    for n in nodes:
        await n.stop()
    gc.collect()                            # what is left of the connections goes while the loop still runs
    await asyncio.sleep(0)


async def call(port, chain, height=0):
    """A peer made by hand that calls a Rust node: the handshake, then HELLO both ways."""
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    peer, key = Peer(reader, writer, True), noise.generate_key()
    hs = NoiseXX(True, key, b"regam/p2p/1" + chain.genesis_hash)
    peer.write_raw(hs.write())
    hs.read(await peer.read_raw())
    peer.write_raw(hs.write())
    peer._tx, peer._rx = hs.send_cipher, hs.recv_cipher
    peer.send(MSG_HELLO, Writer().u32(chain.params.chain_id).raw(chain.genesis_hash).u64(height).done())
    assert (await asyncio.wait_for(peer.read(), 10))[0] == MSG_HELLO
    return peer


async def cut_off(peer):
    """True once the Rust node has hung up on this peer."""
    try:
        while True:
            await asyncio.wait_for(peer.read(), 10)
    except (asyncio.IncompleteReadError, ConnectionError):
        peer.close()
        return True


def test_a_rust_validator_proposes_and_votes_with_python_validators(noeud, tmp_path):
    """Three Python validators and a Rust one. The Rust node catches up, then takes its
    seat: it proposes blocks the others make final, its votes are in the certificates, it
    mines its ticket at every epoch, and all four hold the same chain."""
    async def scenario():
        genesis, vkeys, users = make_genesis(4, PARAMS)
        nodes = await launch_watched(genesis, vkeys[:3])
        rust = None
        try:
            await wait_until(lambda: min(heights(nodes)) >= 8)        # it will have blocks to catch up
            rust = await start_rust(noeud, tmp_path, genesis, vkeys[3], nodes, "--blocs", 130, duration=60)
            sent = 0
            while rust.proc.returncode is None:                         # traffic while it votes
                nodes[sent % 3].submit_tx(transfer(users[0], users[1].address, UNIT, sent, FEE, PARAMS.chain_id))
                sent += 1
                await asyncio.sleep(0.1)
            assert await rust.end() == 0 and rust.said("RÉUSSI"), "\n".join(rust.lines[-30:])
            assert rust.value("validateur") == vkeys[3].address.hex() and rust.value("vote_actif") == "oui"
            assert rust.value("numero") == str(PARAMS.chain_id) and rust.value("ecartes") == "0"
            # a signature met again (a vote in its round, then in the certificate, then in the next
            # block) is checked once: more than a third of those it was given were known already
            asked, known = (int(rust.value("signatures").split()[i]) for i in (0, 2))
            assert asked > 1000 and 3 * known > asked, rust.value("signatures")
            started = int(rust.said("vote actif")[0].split()[-1])
            assert started >= 9 and int(rust.value("rattrapes")) >= started - 1
            # the same chain as the Python validators, block for block
            height, tip = rust.value("pointe").split()
            height = int(height)
            await wait_until(lambda: min(heights(nodes)) >= height)
            for n in nodes:
                block = Block.decode(n.node.chain.store.get(height)[0])
                assert block.hash.hex() == tip and block.header.state_root.hex() == rust.value("racine_etat")
            mine = in_certificate = late = 0
            carried = False
            for block, commit in certificates(nodes[0], since=started):
                if block.header.height > height:
                    break
                mine += block.header.proposer == vkeys[3].address
                # its commitment in the certificate kept with the block, or, when it came
                # after the first ones that made the block final, among the votes the next
                # block carries: either way it voted for this block (review of 17 December)
                if any(v.validator == vkeys[3].address for v in commit.votes):
                    in_certificate += 1
                elif any(v.validator == vkeys[3].address
                         for v in late_votes(nodes[0].node.chain, block.header.height)):
                    late += 1
                carried = carried or (block.header.proposer == vkeys[3].address and len(block.txs) > 0)
            signed = in_certificate + late
            # blocks the Rust node proposed were made final by the Python validators ...
            assert mine >= int(rust.value("finals").split()[2]) >= 15
            assert carried, "aucun bloc proposé par Rust ne portait de transaction"
            # ... and it voted for at least 60 of the blocks the Python validators keep, its
            # commitment in their certificate or carried by the next block (same threshold
            # as before the late votes were counted; how many of each is shown on failure)
            assert signed >= 60, (in_certificate, late)
            # it mined its ticket for the epochs it sat through, and still has its seat
            chain = nodes[0].node.chain
            assert int(rust.value("tickets")) >= 4 and vkeys[3].address in chain.validators
            assert chain.state.committed(vkeys[3].address).ticket_epoch >= chain.mining_info()[0] - 1
            never_signed_twice(nodes, vkeys[3])
        finally:
            await stop_all(nodes, *([rust] if rust else []))

    asyncio.run(scenario())


def test_a_rust_validator_under_the_rules_of_the_mainnet_today(noeud, tmp_path):
    """The same seat on a test network that has the rules the mainnet has today: no
    contracts, and the first version of the mining ticket. The Rust validator mines that
    ticket too, proposes and votes."""
    async def scenario():
        genesis, vkeys, _ = make_genesis(4, PARAMS)
        name = Node(genesis).chain.genesis_hash.hex()
        upgrades.ACTIVATIONS[name] = {upgrades.MANDATE_LOCK: 0, upgrades.TOKENS: 0}      # the others: never
        rules = {rule: NEVER for rule in ("contracts", "contract_receipts", "polw2", "call_tokens", "deposit_shares")}
        with open(tmp_path / "regles.json", "w") as f:
            json.dump(rules, f)
        nodes, rust = [], None
        try:
            nodes = await launch_watched(genesis, vkeys[:3])
            assert nodes[0].node.chain.puzzle_version() == 1
            rust = await start_rust(noeud, tmp_path, genesis, vkeys[3], nodes, "--regles", tmp_path / "regles.json",
                                    "--blocs", 90, duration=60)
            assert await rust.end() == 0 and rust.said("RÉUSSI"), "\n".join(rust.lines[-30:])
            chain = nodes[0].node.chain
            assert chain.puzzle_version() == 1 and int(rust.value("tickets")) >= 2
            assert chain.state.committed(vkeys[3].address).ticket_epoch >= chain.mining_info()[0] - 1
            height, tip = rust.value("pointe").split()
            await wait_until(lambda: min(heights(nodes)) >= int(height))
            assert Block.decode(chain.store.get(int(height))[0]).hash.hex() == tip
            assert int(rust.value("finals").split()[2]) >= 10        # blocks it proposed, made final
            never_signed_twice(nodes, vkeys[3])
        finally:
            upgrades.ACTIVATIONS.pop(name, None)
            await stop_all(nodes, *([rust] if rust else []))

    asyncio.run(scenario())


def test_a_rust_validator_goes_through_the_switch_to_mining_version_2(noeud, tmp_path):
    """What the mainnet does at the block written in regam/upgrades.py, with a Rust
    validator in the committee: three Python validators and a Rust one run under the rules
    the mainnet has today, and the network switches to mining version 2 at the first block
    of an epoch, while it runs. The Rust validator mines tickets of the first form before
    that block and of the second form from it, proposes and votes on both sides, and holds
    the same chain. (tests/test_bascule_polw2.py: the same switch with Python validators.)"""
    async def scenario():
        genesis, vkeys, _ = make_genesis(4, PARAMS)
        name = Node(genesis).chain.genesis_hash.hex()
        switch = 4 * PARAMS.epoch_blocks + 1
        upgrades.ACTIVATIONS[name] = {upgrades.MANDATE_LOCK: 0, upgrades.TOKENS: 0, upgrades.POLW2: switch}
        rules = {"contracts": NEVER, "contract_receipts": NEVER, "call_tokens": NEVER, "deposit_shares": NEVER,
                 "polw2": switch}
        with open(tmp_path / "regles.json", "w") as f:
            json.dump(rules, f)
        nodes, rust = [], None
        try:
            nodes = await launch_watched(genesis, vkeys[:3])
            chain = nodes[0].node.chain
            assert chain.puzzle_version() == 1 and chain.state.activations[upgrades.POLW2] == switch
            rust = await start_rust(noeud, tmp_path, genesis, vkeys[3], nodes, "--regles", tmp_path / "regles.json",
                                    "--blocs", switch + 3 * PARAMS.epoch_blocks, duration=90)
            assert await rust.end() == 0 and rust.said("RÉUSSI"), "\n".join(rust.lines[-30:])
            started = int(rust.said("vote actif")[0].split()[-1])
            assert started < switch - PARAMS.epoch_blocks, "le nœud Rust a pris son siège trop tard pour cet essai"
            height, tip = rust.value("pointe").split()
            height = int(height)
            assert height >= switch + 2 * PARAMS.epoch_blocks and chain.puzzle_version() == 2
            await wait_until(lambda: min(heights(nodes)) >= height)
            for n in nodes:
                block = Block.decode(n.node.chain.store.get(height)[0])
                assert block.hash.hex() == tip and block.header.state_root.hex() == rust.value("racine_etat")
            me = vkeys[3]
            tickets, proposed, signed = [0, 0], [0, 0], [0, 0]            # before the switch, from it
            for block, commit in certificates(nodes[0], since=started):
                if block.header.height > height:
                    break
                new = block.header.height >= switch
                for tx in block.txs:
                    if tx.kind == TICKET:
                        assert len(tx.payload) == ticket_len(PARAMS, new), block.header.height
                        tickets[new] += tx.sender_pub == me.public
                proposed[new] += block.header.proposer == me.address
                signed[new] += any(v.validator == me.address
                                   for v in [*commit.votes, *late_votes(chain, block.header.height)])
            assert tickets[0] >= 2 and tickets[1] >= 2, tickets
            assert min(proposed) >= 5 and min(signed) >= 30, (proposed, signed)
            # the block of the switch itself and the one before bear its commitment: in their
            # certificate, or, when it came fourth of four, among the votes the next block carries
            for h in (switch - 1, switch):
                commit = Commit.decode(chain.store.get(h)[1])
                assert commit.height == h and me.address in {
                    v.validator for v in [*commit.votes, *late_votes(chain, h)]}, h
            assert me.address in chain.validators and rust.value("ecartes") == "0"
            assert chain.state.committed(me.address).ticket_epoch >= chain.mining_info()[0] - 1
            never_signed_twice(nodes, me)
        finally:
            upgrades.ACTIVATIONS.pop(name, None)
            await stop_all(nodes, *([rust] if rust else []))

    asyncio.run(scenario())


def test_a_rust_validator_and_python_validators_prove_their_post_quantum_keys(noeud, tmp_path):
    """Three Python validators that REQUIRE the post-quantum proof of every peer
    (regam/pqauth.py), and a Rust validator that requires it too: each side checks the
    proof made by the other implementation, the Rust node remembers the keys of the
    nodes it calls, in the file a Python node writes, and votes as before.

    Then what each side does with a node that proves nothing: the Rust node refuses a
    Python node of the version before and goes on with the others; the Python nodes
    refuse a Rust node told to prove nothing."""
    async def scenario():
        genesis, vkeys, _ = make_genesis(4, PARAMS)
        nodes, rusts = [], []
        try:
            for key in vkeys[:3]:
                svc = watch(NodeService(genesis, key, timing=FAST, pq_auth="required", log=[].append))
                svc.said = svc.p2p.log.__self__
                await svc.start()
                for other in nodes:
                    svc.p2p.add_peer("127.0.0.1", other.p2p.port, other.node_id)
                nodes.append(svc)
            # a fourth Python node, of the version before: it follows, it proves nothing
            old = NodeService(genesis, None, timing=FAST, pq=False)
            await old.start()

            rust = await start_rust(noeud, tmp_path, genesis, vkeys[3], nodes + [old], "--pq", "required",
                                    "--blocs", 40, duration=60)
            rusts.append(rust)
            assert await rust.end() == 0 and rust.said("RÉUSSI"), "\n".join(rust.lines[-30:])
            mine, mode = rust.value("cle_pq").split(" mode ")
            assert mode == "required" and len(bytes.fromhex(mine)) == 32
            rust_id = bytes.fromhex(rust.value("noeud"))
            # what the Rust node says of each Python validator is the key that validator has,
            # and it kept them where a Python node keeps them
            proven = {line.split()[-1] for line in rust.said("pair ") if "cle post-quantique prouvee" in line}
            assert proven == {n.pq_id.hex() for n in nodes}
            kept = json.load(open(tmp_path / "rust" / "pq_pins.json"))
            assert kept == {"version": 2, "fixed": {}, "learned": {n.node_id.hex(): n.pq_id.hex() for n in nodes}}
            # the Python node of the version before: refused by the Rust node, by name
            assert [line for line in rust.lines if f"127.0.0.1:{old.p2p.port}" in line and "refusé" in line
                    and "ne prouve aucune clé post-quantique" in line]
            assert not [line for line in rust.lines if f"127.0.0.1:{old.p2p.port} cle" in line]
            # it voted and proposed with the three others, which checked its proof
            height = int(rust.value("pointe").split()[0])
            assert height >= 40 and int(rust.value("propositions")) >= 5 and rust.value("ecartes") == "0"
            never_signed_twice(nodes, vkeys[3])

            # the same folder again: the same node, the same post-quantum key
            again = await start_rust(noeud, tmp_path, genesis, vkeys[3], nodes, "--pq", "required", "--blocs", 5,
                                     duration=60)
            rusts.append(again)
            await again.until("vote actif")
            assert again.value("cle_pq") == rust.value("cle_pq") and again.value("noeud") == rust.value("noeud")
            await wait_until(lambda: all(n.p2p.peers.get(rust_id) for n in nodes))
            assert all(n.p2p.peers[rust_id][0].pq_id.hex() == mine for n in nodes)
            assert await again.end() == 0

            # a Rust node told to prove nothing: the Python validators refuse it
            mute = await start_rust(noeud, tmp_path, genesis, None, nodes, "--pq", "non", name="muet", duration=4)
            rusts.append(mute)
            await mute.end()
            assert mute.value("cle_pq") == "aucune" and not mute.said("pair ")
            assert all([line for line in n.said if "refusé" in line and "required" in line] for n in nodes)
            await old.stop()
        finally:
            await stop_all(nodes, *rusts)

    asyncio.run(scenario())


def test_blocks_are_final_only_with_the_vote_of_the_rust_validator(noeud, tmp_path):
    """Four seats, two Python validators awake: no block without a third vote. The Rust
    validator is that third: the chain moves when it is there, stops when it is killed, and
    moves again when it comes back with its signing file. It never signs two votes for one
    step, even for the block it was voting when it was killed."""
    async def scenario():
        genesis, vkeys, _ = make_genesis(4, PARAMS)
        nodes = await launch_watched(genesis, vkeys[:2])
        rust = again = None
        try:
            await asyncio.sleep(1.5)
            assert max(heights(nodes)) == 0, "deux validateurs sur quatre ne suffisent pas"
            rust = await start_rust(noeud, tmp_path, genesis, vkeys[3], nodes)
            await wait_until(lambda: min(heights(nodes)) >= 40, timeout=40)
            # every certificate bears the commitment of the Rust validator: it could not be final without
            for block, commit in certificates(nodes[0]):
                assert vkeys[3].address in {v.validator for v in commit.votes}, block.header.height
            await rust.kill()                                       # in the middle of a block
            await asyncio.sleep(0.6)
            stopped = max(heights(nodes))
            await asyncio.sleep(1.5)
            assert max(heights(nodes)) == stopped, "la chaîne avance sans le validateur Rust"
            with open(os.path.join(str(tmp_path), "rust", "sign_state.json")) as f:
                state = json.load(f)
            # what it signed for the block in progress is on disk
            assert state["signed"] and max(entry[0] for entry in state["signed"]) >= stopped
            again = await start_rust(noeud, tmp_path, genesis, vkeys[3], nodes, "--blocs", 40)
            # it takes its seat again at the very block it left, with what it had signed there
            assert int((await again.until("vote actif")).split()[-1]) == stopped + 1
            assert await again.end() == 0, "\n".join(again.lines[-30:])
            assert min(heights(nodes)) >= stopped + 40 - 1
            never_signed_twice(nodes, vkeys[3])
        finally:
            await stop_all(nodes, *[r for r in (rust, again) if r])

    asyncio.run(scenario())


def test_the_rust_validator_keeps_to_what_its_signing_file_says(noeud, tmp_path):
    """Its signing file says that for the block in progress, at the first round, it voted
    for no block. It comes back: a block is proposed at that round by a Python validator,
    and a validator without memory would vote for it. This one gives its first vote again,
    for no block: the round fails, and the block is final at a later round."""
    async def scenario():
        while True:                                  # a genesis whose first block is proposed by an awake Python validator
            genesis, vkeys, _ = make_genesis(4, PARAMS)
            nodes = await launch_watched(genesis, vkeys[:2])
            chain = nodes[0].node.chain
            if select_proposer(chain.validators, chain.tip_hash, 1, 0) in (vkeys[0].address, vkeys[1].address):
                break
            await stop_all(nodes)
        rust = None
        try:
            folder = os.path.join(str(tmp_path), "rust")
            os.makedirs(folder)
            with open(os.path.join(folder, "sign_state.json"), "w") as f:
                json.dump({"height": 1, "locked_hash": None, "locked_round": -1,
                           "signed": [[1, 0, PREVOTE, NIL.hex()]]}, f)
            await asyncio.sleep(1.0)
            assert max(heights(nodes)) == 0                              # two of four: they wait for a third vote
            rust = await start_rust(noeud, tmp_path, genesis, vkeys[3], nodes, "--blocs", 10)
            assert (await rust.until("vote actif")).endswith("bloc 1")
            assert await rust.end() == 0, "\n".join(rust.lines[-30:])
            block, commit = next(certificates(nodes[0]))
            assert block.header.height == 1 and commit.round >= 1, "il a voté au tour 0 autre chose que son premier vote"
            assert vkeys[3].address in {v.validator for v in commit.votes}
            never_signed_twice(nodes, vkeys[3])
        finally:
            await stop_all(nodes, *([rust] if rust else []))

    asyncio.run(scenario())


def test_the_rust_validator_does_not_sign_behind_its_signing_file(noeud, tmp_path):
    """Its signing file says it signed further than the chain it sees: it follows, and
    signs nothing. A signing file that cannot be read stops it before it signs."""
    async def scenario():
        genesis, vkeys, _ = make_genesis(4, PARAMS)
        nodes = await launch_watched(genesis, vkeys[:3])
        rust = None
        try:
            await wait_until(lambda: min(heights(nodes)) >= 5)
            folder = os.path.join(str(tmp_path), "rust")
            os.makedirs(folder)
            with open(os.path.join(folder, "sign_state.json"), "w") as f:
                json.dump({"height": 100_000, "locked_hash": None, "locked_round": -1,
                           "signed": [[100_000, 0, PREVOTE, "ab" * 32]]}, f)
            rust = await start_rust(noeud, tmp_path, genesis, vkeys[3], nodes, duration=5)
            assert await rust.end() == 0, "\n".join(rust.lines[-30:])
            assert rust.said("le fichier de signature va jusqu'au bloc 100000")
            assert rust.value("vote_actif") == "non" and rust.value("votes") == "0" and rust.value("propositions") == "0"
            # it followed: further than what it caught up, and on the chain of the Python validators
            height, tip = rust.value("pointe").split()
            assert int(height) > int(rust.value("rattrapes")) and int(rust.value("finals").split()[0]) >= 1
            assert Block.decode(nodes[0].node.chain.store.get(int(height))[0]).hash.hex() == tip
            assert not rust.said("vote actif") and rust.value("tickets") == "0"
            for block, commit in certificates(nodes[0]):
                assert block.header.proposer != vkeys[3].address
                assert vkeys[3].address not in {v.validator for v in commit.votes}
            with open(os.path.join(folder, "sign_state.json")) as f:
                assert json.load(f)["height"] == 100_000                  # the file was left as it was
            # the file spoiled: the node stops, and has signed nothing
            with open(os.path.join(folder, "sign_state.json"), "w") as f:
                f.write("{ ceci n'est pas un état de signature")
            rust = await start_rust(noeud, tmp_path, genesis, vkeys[3], nodes, duration=20)
            assert await rust.end() == 1 and rust.said("ÉCHEC"), "\n".join(rust.lines[-30:])
            assert not rust.said("vote actif") and not rust.said("bloc ")
            never_signed_twice(nodes, vkeys[3])
        finally:
            await stop_all(nodes, *([rust] if rust else []))

    asyncio.run(scenario())


def test_the_rust_node_refuses_to_vote_where_it_must_not(noeud, tmp_path):
    """Never on a network that carries the number of a real one (the mainnet), never
    with a peer that is not on this machine, never without a place to write what it signs."""
    genesis, vkeys, _ = make_genesis(4, PARAMS)
    write_key(tmp_path / "cle.json", vkeys[3])
    key = ("--cle", tmp_path / "cle.json", "--dossier", tmp_path / "rust")
    local = ("--pair", "127.0.0.1:9")
    assert NETWORK_NUMBERS and 7342 in NETWORK_NUMBERS.values()
    for number in NETWORK_NUMBERS.values():                           # every listed network, the mainnet first
        real, _, _ = make_genesis(4, dataclasses.replace(P, chain_id=number))
        said = refuses(noeud, tmp_path, real, *key, *local)
        assert f"numéro {number} d'un réseau réel" in said
    assert not os.path.exists(tmp_path / "rust" / "sign_state.json")
    # a peer elsewhere: an address on another machine, a name that is not this machine
    for elsewhere in ("192.0.2.7:7000", "8.8.8.8:7000", "[2001:db8::1]:7000"):
        assert "ne parle qu'à des nœuds de cette machine" in refuses(noeud, tmp_path, genesis, *key, "--pair", elsewhere)
    assert "ne parle qu'à des nœuds de cette machine" in refuses(noeud, tmp_path, genesis, *key, *local,
                                                                 "--ecoute", "0.0.0.0:0")
    # a key and nowhere to write what it signs
    assert "--cle exige --dossier" in refuses(noeud, tmp_path, genesis, "--cle", tmp_path / "cle.json", *local)
    assert "aucun pair" in refuses(noeud, tmp_path, genesis, *key)
    assert not os.path.exists(tmp_path / "rust" / "sign_state.json")


def test_two_rust_validators_and_two_python_validators(noeud, tmp_path):
    """Two Rust nodes and two Python nodes share the four seats; a Python node calls a
    Rust node, a Rust node calls the other. One Python validator stops: the two Rust
    validators and the last Python one go on making blocks."""
    async def scenario():
        genesis, vkeys, _ = make_genesis(4, PARAMS)
        nodes = await launch_watched(genesis, vkeys[:2])
        a = b = None
        try:
            a = await start_rust(noeud, tmp_path, genesis, vkeys[2], [nodes[0]], "--ecoute", "127.0.0.1:0", name="a")
            listening = await a.until("ecoute ")
            port = int(listening.rsplit(":", 1)[1])
            nodes[1].p2p.add_peer("127.0.0.1", port)                   # Python calls the Rust node
            b = await start_rust(noeud, tmp_path, genesis, vkeys[3], [nodes[1], f"127.0.0.1:{port}"], name="b")
            await a.until("vote actif")
            await b.until("vote actif")
            await wait_until(lambda: min(heights(nodes)) >= 40, timeout=40)
            await nodes[1].stop()                                    # three validators left, two of them Rust
            await asyncio.sleep(0.3)
            before = nodes[0].node.chain.height
            await wait_until(lambda: nodes[0].node.chain.height >= before + 40, timeout=40)
            both = 0
            for block, commit in certificates(nodes[0], since=before + 2):
                voters = {v.validator for v in commit.votes}
                assert vkeys[2].address in voters and vkeys[3].address in voters, block.header.height
                both += 1
            assert both >= 30
            proposers = {block.header.proposer for block, _ in certificates(nodes[0])}
            assert {k.address for k in vkeys} <= proposers           # each of the four proposed blocks
            # a Python node that knows a Rust node only: it gets the whole chain from it, then follows
            late = NodeService(genesis, None, timing=FAST)
            await late.start()
            late.p2p.add_peer("127.0.0.1", port)
            try:
                await wait_until(lambda: late.node.chain.height >= nodes[0].node.chain.height - 3, timeout=40)
                reached = late.node.chain.height
                await wait_until(lambda: late.node.chain.height >= reached + 20, timeout=40)
                assert late.node.chain.store.get(reached)[0] == nodes[0].node.chain.store.get(reached)[0]
            finally:
                await late.stop()
            never_signed_twice(nodes[:1], vkeys[2])
            never_signed_twice(nodes[:1], vkeys[3])
        finally:
            for r in (a, b):
                if r:
                    await r.kill()
            await nodes[0].stop()

    asyncio.run(scenario())


def test_a_rust_node_without_a_key_follows_and_never_signs(noeud, tmp_path):
    """No key: the node follows the chain through several peers and passes on what it
    verified, but signs nothing. And a validator that does not mine its ticket loses its
    seat at the next epochs, keeps following, and signs nothing more."""
    async def scenario():
        params = dataclasses.replace(PARAMS, committee_min=3)
        genesis, vkeys, _ = make_genesis(4, params)
        nodes = await launch_watched(genesis, vkeys[:3])
        follower = idle = None
        try:
            follower = await start_rust(noeud, tmp_path, genesis, None, nodes, duration=4, name="suiveur")
            idle = await start_rust(noeud, tmp_path, genesis, vkeys[3], nodes, "--minage", "non", duration=9, name="oisif")
            assert await follower.end() == 0, "\n".join(follower.lines[-30:])
            assert follower.said("suiveur") and follower.value("vote_actif") == "non"
            assert follower.value("votes") == "0" and follower.value("propositions") == "0"
            assert int(follower.value("pointe").split()[0]) >= 30
            assert await idle.end() == 0, "\n".join(idle.lines[-30:])
            chain = nodes[0].node.chain
            assert idle.value("tickets") == "0" and vkeys[3].address not in chain.validators
            assert idle.value("validateurs") == "3" and int(idle.value("pointe").split()[0]) >= 100
            # once out of the committee it signed nothing: the last certificates do not bear its name
            last = [commit for _, commit in certificates(nodes[0])][-20:]
            assert all(vkeys[3].address not in {v.validator for v in commit.votes} for commit in last)
            never_signed_twice(nodes, vkeys[3])
        finally:
            await stop_all(nodes, *[r for r in (follower, idle) if r])

    asyncio.run(scenario())


def test_the_rust_node_cuts_off_a_peer_that_forges_a_vote(noeud, tmp_path):
    """A peer sends votes: one that is merely useless is left alone; one that bears the
    name of a validator under a signature that is not its own gets the peer cut off."""
    async def scenario():
        genesis, vkeys, _ = make_genesis(4, PARAMS)
        nodes = await launch_watched(genesis, vkeys[:3])
        rust = None
        try:
            rust = await start_rust(noeud, tmp_path, genesis, vkeys[3], nodes, "--ecoute", "127.0.0.1:0")
            port = int((await rust.until("ecoute ")).rsplit(":", 1)[1])
            await rust.until("vote actif")
            await wait_until(lambda: min(heights(nodes)) >= 12)
            chain = nodes[0].node.chain
            peer = await call(port, chain)

            async def alive():
                peer.send(MSG_GET_PEERS, b"")
                while True:
                    mtype, _ = await asyncio.wait_for(peer.read(), 10)
                    if mtype == MSG_PEERS:
                        return True
            # useless votes, honestly signed (none for a step its author voted): a round far away,
            # a block long gone, a stranger
            far = make_vote(vkeys[0], PARAMS.chain_id, 0, chain.height + 1, 500, PREVOTE, NIL)
            old = make_vote(vkeys[0], PARAMS.chain_id, 0, 1, 7, PRECOMMIT, NIL)
            stranger = make_vote(KeyPair.generate(), PARAMS.chain_id, 0, chain.height + 1, 0, PREVOTE, NIL)
            for vote in (far, old, stranger):
                peer.send(MSG_VOTE, vote.encode())
            assert await alive()
            # the name of a validator, the signature of another key
            good = make_vote(vkeys[1], PARAMS.chain_id, 0, chain.height + 1, 0, PREVOTE, NIL)
            forged = Vote(good.chain_id, good.shard_id, good.height, good.round, good.kind, good.block_hash,
                          vkeys[0].address, good.signature)
            peer.send(MSG_VOTE, forged.encode())
            assert await cut_off(peer)
            await rust.until_has("écarté (signature de vote fausse)")
            before = min(heights(nodes))
            await wait_until(lambda: min(heights(nodes)) >= before + 10)  # and the node goes on
            assert rust.proc.returncode is None
            never_signed_twice(nodes, vkeys[3])
        finally:
            await stop_all(nodes, *([rust] if rust else []))

    asyncio.run(scenario())


@pytest.mark.parametrize("refused", ["sign_state.json.tmp", "sign_state.json.block.tmp"])
def test_a_chain_that_needs_the_rust_vote_starts_again_when_its_disk_is_back(noeud, tmp_path, refused):
    """Four seats, two Python validators and the Rust one: every vote is needed. The disk
    of the Rust validator refuses what it signs (its signing state, or only the block it
    attaches to): the chain waits. The disk comes back: the Rust validator gives the vote
    it owed, and the chain starts again without anyone restarting it."""
    async def scenario():
        genesis, vkeys, _ = make_genesis(4, PARAMS)
        nodes = await launch_watched(genesis, vkeys[:2])
        rust = None
        try:
            rust = await start_rust(noeud, tmp_path, genesis, vkeys[3], nodes)
            await wait_until(lambda: min(heights(nodes)) >= 20, timeout=40)
            blocker = os.path.join(str(tmp_path), "rust", refused)
            os.mkdir(blocker)                # a folder sits where the file is written before it takes its place
            await rust.until("ALERTE : l'état de signature ne s'écrit pas sur le disque")
            await asyncio.sleep(0.6)
            stopped = max(heights(nodes))
            await asyncio.sleep(1.5)
            assert max(heights(nodes)) == stopped, "un bloc est final sans que le vote ait pu être écrit"
            os.rmdir(blocker)
            await wait_until(lambda: min(heights(nodes)) >= stopped + 20, timeout=40)
            await rust.until("l'état de signature s'écrit de nouveau")
            assert rust.proc.returncode is None and len(rust.said("vote actif")) == 1     # never restarted
            for block, commit in certificates(nodes[0], since=stopped + 2):
                assert vkeys[3].address in {v.validator for v in commit.votes}, block.header.height
            never_signed_twice(nodes, vkeys[3])
        finally:
            await stop_all(nodes, *([rust] if rust else []))

    asyncio.run(scenario())


def test_the_rust_node_takes_no_block_without_its_certificate(noeud, tmp_path):
    """A Rust node behind asks a peer for blocks. A block whose certificate lacks votes is
    refused and that peer is cut off; the same blocks with their certificates are taken."""
    async def scenario():
        genesis, vkeys, _ = make_genesis(4, PARAMS)
        nodes = await launch_watched(genesis, vkeys)
        rust = None
        try:
            await wait_until(lambda: min(heights(nodes)) >= 6)
            await stop_all(nodes)                                    # the chain is written: nobody is needed any more
            chain = nodes[0].node.chain
            pairs = [(Block.decode(b), Commit.decode(c)) for b, c in (chain.store.get(h) for h in range(1, 7))]

            def blocks(some):
                body = Writer().u32(len(some))
                for block, commit in some:
                    body.var(block.encode()).var(commit.encode())
                return body.done()

            rust = await start_rust(noeud, tmp_path, genesis, None, [], "--ecoute", "127.0.0.1:0", duration=30)
            port = int((await rust.until("ecoute ")).rsplit(":", 1)[1])

            async def asked(peer):
                while True:
                    mtype, _ = await asyncio.wait_for(peer.read(), 10)
                    if mtype == MSG_GET_BLOCKS:
                        return
            # the first block with a certificate of two votes: not more than two thirds
            liar = await call(port, chain, height=6)
            await asked(liar)
            block, commit = pairs[0]
            thin = Commit(commit.height, commit.round, commit.block_hash, commit.votes[:2])
            liar.send(MSG_BLOCKS, blocks([(block, thin)] + pairs[1:]))
            assert await cut_off(liar)
            await rust.until_has("écarté (bloc 1 refusé")
            assert not rust.said("rattrapage")
            # the same blocks, each with its whole certificate
            honest = await call(port, chain, height=6)
            await asked(honest)
            honest.send(MSG_BLOCKS, blocks(pairs))
            assert (await rust.until("rattrapage jusqu'au bloc 6")).endswith("(+6)")
            honest.close()
            await rust.kill()
        finally:
            if rust:
                await rust.kill()

    asyncio.run(scenario())


def test_the_rust_validator_signs_nothing_while_its_disk_refuses(noeud, tmp_path):
    """The file where it writes what it signs cannot be written: it says so, signs
    nothing, and the three Python validators go on without it. The disk comes back: it
    signs again from the next block."""
    async def scenario():
        genesis, vkeys, _ = make_genesis(4, PARAMS)
        nodes = await launch_watched(genesis, vkeys[:3])
        rust = None
        me = vkeys[3].address
        try:
            rust = await start_rust(noeud, tmp_path, genesis, vkeys[3], nodes)
            await rust.until("vote actif")
            await wait_until(lambda: min(heights(nodes)) >= 20, timeout=40)
            # a folder sits where the file is written before it takes its place
            blocker = os.path.join(str(tmp_path), "rust", "sign_state.json.tmp")
            os.mkdir(blocker)
            await rust.until("ALERTE : l'état de signature ne s'écrit pas sur le disque")
            refused = min(heights(nodes)) + 2
            await wait_until(lambda: min(heights(nodes)) >= refused + 12, timeout=40)
            for block, commit in certificates(nodes[0], since=refused):
                if block.header.height > refused + 10:
                    break
                assert block.header.proposer != me, "un bloc proposé sans avoir pu être écrit"
                assert me not in {v.validator for v in commit.votes}, "un vote parti sans avoir pu être écrit"
            os.rmdir(blocker)
            await rust.until("l'état de signature s'écrit de nouveau")
            back = min(heights(nodes)) + 2
            await wait_until(lambda: min(heights(nodes)) >= back + 20, timeout=40)
            signed = sum(me in {v.validator for v in commit.votes} for _, commit in certificates(nodes[0], since=back))
            assert signed >= 10, "le validateur Rust ne signe pas après le retour du disque"
            assert len(rust.said("ALERTE")) == 1
            never_signed_twice(nodes, vkeys[3])
        finally:
            await stop_all(nodes, *([rust] if rust else []))

    asyncio.run(scenario())


def test_a_rust_validator_enters_the_committee_by_its_deposit_and_its_ticket(noeud, tmp_path):
    """What the Paris testnet will ask of it (third stage of step 5c), on this machine
    first: the Rust node holds a key that has no seat in the genesis. It follows and
    signs nothing that counts; it mines no ticket while it has no deposit; once coins
    are sent to it and a deposit is locked, it mines its ticket as a candidate, is drawn
    into the committee at the next epoch, proposes blocks the four Python validators
    make final, has its commitments in their certificates, and keeps its seat at the
    epoch after. A kill in the middle and it comes back with its signing file, to the
    same seat, without a second vote for any step."""
    async def scenario():
        genesis, vkeys, (alice, _) = make_genesis(4, PARAMS)
        newcomer = KeyPair.generate()
        me, deposit = newcomer.address, 2 * PARAMS.min_deposit
        nodes = await launch_watched(genesis, vkeys)
        chain = nodes[0].node.chain
        rust = again = None
        try:
            await wait_until(lambda: min(heights(nodes)) >= 8)
            rust = await start_rust(noeud, tmp_path, genesis, newcomer, nodes, duration=120)
            await rust.until("vote actif")
            # no deposit: no ticket, no seat, and the chain goes on without it
            await wait_until(lambda: chain.height >= PARAMS.epoch_blocks + 4, timeout=40)
            assert me not in chain.validators and len(chain.validators) == 4
            assert not rust.said("ticket de minage") and not rust.said("ALERTE")
            for block, commit in certificates(nodes[0]):
                assert block.header.proposer != me and me not in {v.validator for v in commit.votes}

            # coins, then a deposit, both through Python nodes: the Rust node only follows them
            nodes[0].submit_tx(transfer(alice, me, 3_000 * UNIT, 0, FEE, PARAMS.chain_id))
            await wait_until(lambda: chain.state.committed(me).balance == 3_000 * UNIT)
            nodes[1].submit_tx(stake(newcomer, deposit, 0, FEE, PARAMS.chain_id))
            await rust.until("ticket de minage résolu", timeout=40)
            await wait_until(lambda: me in chain.validators, timeout=40)
            entered = chain.height
            assert len(chain.validators) == 5

            def seat(since):
                """Blocks it proposed, and certificates that hold its commitment, in what
                the Python validators keep from this block on."""
                mine = signed = 0
                for n in nodes:
                    for block, commit in certificates(n, since=since):
                        mine += block.header.proposer == me
                        signed += me in {v.validator for v in commit.votes}
                return mine // len(nodes), signed

            await wait_until(lambda: min(seat(entered)) >= 3, timeout=60)

            # killed where it sits, it comes back to the same seat with its signing file
            await rust.kill()
            killed = chain.height
            await wait_until(lambda: chain.height >= killed + 5, timeout=40)    # the four go on without it
            again = await start_rust(noeud, tmp_path, genesis, newcomer, nodes, duration=120)
            await again.until("vote actif")
            back = int(again.said("vote actif")[0].split()[-1])
            assert back > killed
            await wait_until(lambda: min(seat(back)) >= 3, timeout=60)

            # and at the epoch after the one it entered, it still sits: it mined again
            await wait_until(lambda: chain.mining_info()[0] >= epoch_of_height(entered) + 2, timeout=60)
            assert me in chain.validators and len(chain.validators) == 5
            assert chain.state.committed(me).ticket_epoch >= chain.mining_info()[0] - 1
            assert rust.said("ticket de minage résolu") or again.said("ticket de minage résolu")
            assert not again.said("ALERTE") and not again.said("ÉCHEC")
            never_signed_twice(nodes, newcomer, deposit)
        finally:
            await stop_all(nodes, *[r for r in (rust, again) if r])

    asyncio.run(scenario())


def test_the_rust_node_waits_as_long_as_a_python_node_started_on_the_same_network(noeud, tmp_path):
    """Without --delais, the delays of `regam node` (regam/__main__.py): the pause between
    two blocks is the block time of the network, and a proposal is waited for twice that
    long, two seconds at least. A Rust validator that sits with Python validators on a
    server gives up on a proposal when they do, not before."""
    with open(os.path.join(ROOT, "regam", "__main__.py"), encoding="utf-8") as f:
        assert "timing = Timing(block_interval=block_time, propose=max(2.0, 2 * block_time))" in f.read()

    def delays(block_time_ms, *extra):
        params = dataclasses.replace(PARAMS, block_time_ms=block_time_ms)
        genesis, _, _ = make_genesis(4, params)
        path = os.path.join(str(tmp_path), f"genesis-{block_time_ms}.json")
        with open(path, "w") as f:
            f.write(genesis.to_json())
        done = subprocess.run([noeud, "valide", path, "--pair", "127.0.0.1:1", "--duree", "1", *extra],
                              capture_output=True, text=True, timeout=60)
        return [line for line in done.stdout.splitlines() if line.startswith("delais ")]

    assert delays(2000) == ["delais 2,4,1,1,1"]                  # the mainnet, the Paris testnet
    assert delays(500) == ["delais 0.5,2,1,1,1"]
    assert delays(50, "--delais", DELAYS) == ["delais 0.05,0.4,0.2,0.2,0.2"]


def test_one_node_per_folder_and_a_clean_stop_without_a_time_limit(noeud, tmp_path):
    """As a service (step 6): --duree 0, no end of its own. A second node on the same folder,
    so with the same key, refuses to start before it reads anything. SIGTERM (systemctl
    stop) and SIGINT (Ctrl+C) end it cleanly; it comes back on its folder, its lock gone
    with the program, and never signs twice."""
    async def scenario():
        genesis, vkeys, _ = make_genesis(4, PARAMS)
        nodes = await launch_watched(genesis, vkeys[:3])
        rusts = []
        folder, key = os.path.join(str(tmp_path), "rust"), os.path.join(str(tmp_path), "rust-cle.json")

        def in_certificates():
            return sum(vkeys[3].address in {v.validator for v in c.votes} for _, c in certificates(nodes[0]))
        try:
            rust = await start_rust(noeud, tmp_path, genesis, vkeys[3], nodes, duration=0)
            rusts.append(rust)
            await rust.until("vote actif")
            await wait_until(lambda: in_certificates() >= 5)
            # the same folder, the same key: refused before the node key, the signing file, a peer
            peer = f"127.0.0.1:{nodes[0].p2p.port}@{nodes[0].node_id.hex()}"
            said = refuses(noeud, tmp_path, genesis, "--pair", peer, "--cle", key, "--dossier", folder,
                           "--duree", 5)
            assert "est déjà tenu par un autre nœud en marche" in said and "Rien n'a été signé" in said, said
            assert "noeud " not in said and "vote actif" not in said, said
            assert rust.proc.returncode is None                    # the first one goes on
            # with no time limit it is still there; SIGTERM: it finishes the step, says where it stops
            rust.proc.send_signal(signal.SIGTERM)
            assert await rust.end(timeout=20) == 0, "\n".join(rust.lines[-30:])
            assert rust.said("arrêt demandé : le nœud s'arrête proprement") and rust.said("RÉUSSI")
            assert rust.value("vote_actif") == "oui" and int(rust.value("finals").split()[0]) >= 5
            # back on the same folder: the lock went with the program
            before = in_certificates()
            again = await start_rust(noeud, tmp_path, genesis, vkeys[3], nodes, duration=0)
            rusts.append(again)
            await again.until("vote actif")
            await wait_until(lambda: in_certificates() >= before + 5)
            again.proc.send_signal(signal.SIGINT)
            assert await again.end(timeout=20) == 0 and again.said("arrêt demandé : le nœud s'arrête proprement")
            # killed, the lock goes too: nothing is left behind for the next start
            third = await start_rust(noeud, tmp_path, genesis, vkeys[3], nodes, duration=0)
            rusts.append(third)
            await third.until("vote actif")
            await third.kill()
            fourth = await start_rust(noeud, tmp_path, genesis, vkeys[3], nodes, duration=0)
            rusts.append(fourth)
            await fourth.until("vote actif")
            never_signed_twice(nodes, vkeys[3])
        finally:
            await stop_all(nodes, *rusts)

    asyncio.run(scenario())
