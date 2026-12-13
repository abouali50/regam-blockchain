"""The Rust node (rust/regam-noeud, v1 step 5a) on a real connection with Python nodes:
the hybrid handshake both ways, then an observer that follows a live Python network
and checks every block itself. Skipped where cargo is missing. Author: Aziz Mernissi."""
import asyncio
import os
import random
import shutil
import subprocess
import sys

import pytest

from regam import UNIT, KeyPair, LocalNetwork, Params, checkpoint, noise, transfer
from regam.block import Block, Commit
from regam.codec import Reader, Writer
from regam.noise import NoiseXX
from regam.p2p import MSG_BLOCKS, MSG_GET_BLOCKS, MSG_HELLO, MSG_STATUS, RECORD, Peer
from test_network import FEE, P, heights, launch, make_genesis, wait_until

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RUST = os.path.join(ROOT, "rust")
cargo = shutil.which("cargo")
pytestmark = pytest.mark.skipif(cargo is None, reason="cargo absent")


@pytest.fixture(scope="module")
def noeud():
    """The Rust node, built once."""
    done = subprocess.run([cargo, "build", "--release", "--quiet", "-p", "regam-noeud"], cwd=RUST,
                          capture_output=True, text=True, timeout=900)
    assert done.returncode == 0, done.stderr
    return os.path.join(RUST, "target", "release", "regam-noeud")


def test_the_rust_transport_gives_the_same_bytes_as_python(tmp_path):
    # the set kept in the repository, then one nobody has seen before
    done = subprocess.run([cargo, "test", "--release", "--quiet", "-p", "regam-noeud"], cwd=RUST,
                          capture_output=True, text=True, timeout=900)
    assert done.returncode == 0, done.stdout + done.stderr
    fresh = str(tmp_path / "reseau.json")
    made = subprocess.run([sys.executable, os.path.join(RUST, "vecteurs_reseau.py"), "--sortie", fresh,
                           "--graine", str(random.randrange(1 << 30))], capture_output=True, text=True)
    assert made.returncode == 0, made.stderr
    done = subprocess.run([cargo, "test", "--release", "--quiet", "-p", "regam-noeud"], cwd=RUST,
                          env={**os.environ, "REGAM_VECTEURS_RESEAU": fresh}, capture_output=True,
                          text=True, timeout=900)
    assert done.returncode == 0, done.stdout + done.stderr


def said(done):
    """The lines an observer printed, by their first word."""
    out = done.stdout if isinstance(done.stdout, str) else done.stdout.decode()
    return dict(line.split(" ", 1) for line in out.splitlines() if " " in line and not line.startswith(" "))


async def observe(noeud, *args, timeout=120):
    return await asyncio.to_thread(subprocess.run, [noeud, "observe", *map(str, args)],
                                   capture_output=True, text=True, timeout=timeout)


def test_python_dials_a_rust_node(noeud):
    """Python starts the hybrid handshake, Rust answers it; then messages of every size."""
    prologue = b"regam/p2p/1" + bytes(range(32))

    async def scenario():
        rust = await asyncio.create_subprocess_exec(noeud, "essai-reponse", prologue.hex(),
                                                    stdout=asyncio.subprocess.PIPE)
        try:
            port = int((await rust.stdout.readline()).split()[1])
            rust_key = bytes.fromhex((await rust.stdout.readline()).split()[1].decode())
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            peer, key = Peer(reader, writer, True), noise.generate_key()
            hs = NoiseXX(True, key, prologue)
            peer.write_raw(hs.write())
            hs.read(await peer.read_raw())
            peer.write_raw(hs.write())
            assert hs.complete and hs.remote_static == rust_key
            peer._tx, peer._rx = hs.send_cipher, hs.recv_cipher
            # Rust saw the key Python proved
            assert bytes.fromhex((await rust.stdout.readline()).split()[1].decode()) == noise.public_bytes(key)
            for size in (0, 1, 44, RECORD - 5, RECORD - 4, 4 * RECORD + 9):
                payload = random.randbytes(size)
                peer.send(MSG_STATUS, payload)
                assert await asyncio.wait_for(peer.read(), 10) == (MSG_STATUS + 1, payload)
            peer.close()
            assert await asyncio.wait_for(rust.wait(), 15) == 0
        finally:
            if rust.returncode is None:
                rust.kill()

    asyncio.run(scenario())


def test_a_rust_observer_follows_a_python_network(noeud, tmp_path):
    """Four Python validators make blocks; a Rust node connects to one of them, catches
    up from the genesis, then receives every new block and checks it."""
    async def scenario():
        genesis, vkeys, users = make_genesis()
        (tmp_path / "genesis.json").write_text(genesis.to_json())
        nodes = await launch(genesis, vkeys)
        try:
            await wait_until(lambda: min(heights(nodes)) >= 25)     # past the first epoch
            port = nodes[0].p2p.port
            watching = asyncio.ensure_future(
                observe(noeud, tmp_path / "genesis.json", f"127.0.0.1:{port}", "--blocs", 30, "--duree", 60,
                        "--pair", nodes[0].node_id.hex()))
            sent = 0
            while not watching.done():                              # traffic while Rust watches
                nodes[sent % 4].submit_tx(transfer(users[0], users[1].address, UNIT, sent, FEE, P.chain_id))
                sent += 1
                await asyncio.sleep(0.1)
            done = watching.result()
            lines = said(done)
            assert done.returncode == 0 and "RÉUSSI" in lines, done.stdout + done.stderr
            height, tip = lines["pointe"].split()
            height = int(height)
            chain = nodes[0].node.chain
            block = Block.decode(chain.store.get(height)[0])
            assert tip == block.hash.hex() and lines["racine_etat"] == block.header.state_root.hex()
            assert lines["depart"].startswith("0 ") and int(lines["blocs"]) == height
            assert int(lines["en_direct"]) >= 30 and height >= 55
            assert lines["genese"] == chain.genesis_hash.hex()
            assert lines["pair"].split()[2] == nodes[0].node_id.hex()
            # the live blocks carried the transfers: Rust executed them, same state root
            live = [ln for ln in done.stdout.splitlines() if ln.startswith("bloc ") and "en direct" in ln]
            assert len(live) >= 30 and any("tx=0" not in ln for ln in live)
            assert nodes[0].p2p.peer_count() == 3                   # the observer is gone, nobody was dropped
            # the fingerprint of a block as the server script asks for it
            done = await asyncio.to_thread(subprocess.run, [noeud, "empreinte"], capture_output=True,
                                           input=chain.store.get(height)[0])
            assert done.stdout.decode().strip() == lines["pointe"]

            # the same node, wrong key expected: Rust refuses to talk to it
            done = await observe(noeud, tmp_path / "genesis.json", f"127.0.0.1:{port}", "--pair", "11" * 32)
            assert done.returncode == 1 and "autre clé de nœud" in said(done)["ÉCHEC"]

            # another network (another genesis): the handshake itself fails
            other, _, _ = make_genesis()
            (tmp_path / "autre.json").write_text(other.to_json())
            done = await observe(noeud, tmp_path / "autre.json", f"127.0.0.1:{port}", "--duree", 5)
            assert done.returncode == 1 and "poignée de main refusée" in said(done)["ÉCHEC"]
            await asyncio.sleep(0.3)
            assert nodes[0].p2p.peer_count() == 3 and min(heights(nodes)) > height   # the network goes on
        finally:
            for s in nodes:
                await s.stop()

    asyncio.run(scenario())


def test_a_rust_observer_starts_from_a_picture_of_the_state(noeud, tmp_path):
    """As on the mainnet: no replay from the genesis. Rust takes the picture of a node
    (reprise.ckpt), asks the peer for the block of that picture, checks one against the
    other, then follows."""
    async def scenario():
        genesis, vkeys, users = make_genesis()
        (tmp_path / "genesis.json").write_text(genesis.to_json())
        nodes = await launch(genesis, vkeys)
        try:
            for i in range(6):
                nodes[0].submit_tx(transfer(users[0], users[1].address, UNIT, i, FEE, P.chain_id))
            await wait_until(lambda: min(heights(nodes)) >= 45)
            chain = nodes[1].node.chain
            at = chain.height
            (tmp_path / "reprise.ckpt").write_bytes(checkpoint.encode(chain))
            await wait_until(lambda: min(heights(nodes)) >= at + 10)
            done = await observe(noeud, tmp_path / "genesis.json", f"127.0.0.1:{nodes[2].p2p.port}",
                                 "--reprise", tmp_path / "reprise.ckpt", "--blocs", 25, "--duree", 60)
            lines = said(done)
            assert done.returncode == 0 and "RÉUSSI" in lines, done.stdout + done.stderr
            assert lines["depart"].startswith(f"{at} ")
            height, tip = lines["pointe"].split()
            block = Block.decode(nodes[2].node.chain.store.get(int(height))[0])
            assert tip == block.hash.hex() and lines["racine_etat"] == block.header.state_root.hex()
            assert int(lines["blocs"]) == int(height) - at and int(lines["en_direct"]) >= 25

            # a picture that is not of this chain (one byte of an account changed): refused
            raw = bytearray((tmp_path / "reprise.ckpt").read_bytes())
            raw[len(raw) // 2] ^= 1
            (tmp_path / "fausse.ckpt").write_bytes(bytes(raw))
            done = await observe(noeud, tmp_path / "genesis.json", f"127.0.0.1:{nodes[2].p2p.port}",
                                 "--reprise", tmp_path / "fausse.ckpt", "--duree", 5)
            assert done.returncode == 1 and "ÉCHEC" in said(done), done.stdout
        finally:
            for s in nodes:
                await s.stop()

    asyncio.run(scenario())


def test_a_rust_observer_stops_at_the_first_block_it_cannot_verify(noeud, tmp_path):
    """A peer that speaks the protocol perfectly but hands over a block whose finality
    certificate has a single vote: Rust takes the blocks before it and stops there."""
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
            (tmp_path / "reprise.ckpt").write_bytes(checkpoint.encode(chain))    # the state at block 7
    (tmp_path / "genesis.json").write_text(genesis.to_json())
    prologue = b"regam/p2p/1" + chain.genesis_hash

    def one_vote(raw):
        c = Commit.decode(raw)
        return Commit(c.height, c.round, c.block_hash, c.votes[:1]).encode()

    async def scenario(bad_height=None, *options, chain_id=p.chain_id, back=0, give=True, said_height=0,
                       first=MSG_HELLO):
        asked = []

        async def serve(reader, writer):
            peer = Peer(reader, writer, False)
            hs = NoiseXX(False, noise.generate_key(), prologue)
            hs.read(await peer.read_raw())
            peer.write_raw(hs.write())
            hs.read(await peer.read_raw())
            peer._tx, peer._rx = hs.send_cipher, hs.recv_cipher
            peer.send(first, Writer().u32(chain_id).raw(chain.genesis_hash).u64(12).done())
            try:
                while True:
                    mtype, payload = await peer.read()
                    if mtype == MSG_HELLO:
                        r = Reader(payload)
                        assert (r.u32(), r.raw(32), r.u64()) == (p.chain_id, chain.genesis_hash, said_height)
                    elif mtype == MSG_GET_BLOCKS:
                        r = Reader(payload)
                        start, count = r.u64(), r.u32()
                        asked.append((start, count))
                        body, n = Writer(), 0
                        # `back`: a peer that repeats blocks the asker already has
                        for height in range(max(1, start - back), min(start + count, 13) if give else 0):
                            block, commit = chain.store.get(height)
                            body.var(block).var(one_vote(commit) if height == bad_height else commit)
                            n += 1
                        peer.send(MSG_BLOCKS, Writer().u32(n).raw(body.done()).done())
            except (asyncio.IncompleteReadError, ConnectionError):
                pass

        server = await asyncio.start_server(serve, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        try:
            done = await observe(noeud, tmp_path / "genesis.json", f"127.0.0.1:{port}", "--duree", 4, *options)
        finally:
            server.close()
        return done, said(done), asked

    done, lines, asked = asyncio.run(scenario(9))
    assert done.returncode == 1, done.stdout
    assert lines["ÉCHEC"] == ": le bloc 9 reçu du pair est refusé : commit lacks a 2/3 stake quorum"
    assert lines["pointe"] == f"8 {Block.decode(chain.store.get(8)[0]).hash.hex()}"   # nothing after block 8
    assert asked == [(1, 50)]
    # the same peer when it is honest: the twelve blocks, the same tip and state root
    done, lines, asked = asyncio.run(scenario())
    assert done.returncode == 0 and "RÉUSSI" in lines, done.stdout
    assert lines["pointe"] == f"12 {chain.tip_hash.hex()}" and lines["racine_etat"] == chain.tip.state_root.hex()
    assert asked == [(1, 50)] and lines["en_direct"] == "0"
    # a peer that also repeats blocks Rust already has: they are skipped, not refused
    done, lines, asked = asyncio.run(scenario(None, "--reprise", tmp_path / "reprise.ckpt", back=3, said_height=7))
    assert done.returncode == 0 and lines["pointe"] == f"12 {chain.tip_hash.hex()}", done.stdout
    assert lines["depart"].startswith("7 ") and lines["blocs"] == "5" and asked == [(7, 1), (8, 50)]
    # the block of the picture comes with a certificate of a single vote: the picture is not taken
    done, lines, asked = asyncio.run(scenario(7, "--reprise", tmp_path / "reprise.ckpt", said_height=7))
    assert done.returncode == 1 and "ÉCHEC" in lines and "pointe" not in lines, done.stdout
    assert asked == [(7, 1)]
    # a peer of this network by its handshake, of another by its HELLO: Rust leaves at once
    done, lines, asked = asyncio.run(scenario(chain_id=p.chain_id + 1))
    assert done.returncode == 1 and lines["ÉCHEC"] == ": le pair est sur un autre réseau" and asked == []
    # a peer whose first message is not HELLO (even with the content of one)
    done, lines, asked = asyncio.run(scenario(first=MSG_STATUS))
    assert done.returncode == 1 and "le premier message n'est pas HELLO" in lines["ÉCHEC"] and asked == []
    # a peer that says it has blocks and gives none: Rust asks again, without hammering it
    done, lines, asked = asyncio.run(scenario(give=False))
    assert done.returncode == 1 and lines["ÉCHEC"] == ": aucun bloc reçu du pair pendant l'observation"
    assert asked == [(1, 50)] * len(asked) and 1 <= len(asked) <= 3
