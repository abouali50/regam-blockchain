"""The Rust node (rust/regam-noeud, v1 step 5a) on a real connection with Python nodes:
the hybrid handshake both ways, then an observer that follows a live Python network
and checks every block itself. Skipped where cargo is missing. Author: Aziz Mernissi."""
import asyncio
import json
import os
import random
import shutil
import subprocess
import sys

import pytest

from regam import UNIT, KeyPair, LocalNetwork, Params, checkpoint, format_address, noise, pqauth, stake, transfer, unstake
from regam import nfts, tokens
from regam.block import Block, Commit
from regam.codec import Reader, Writer
from regam.noise import NoiseXX
from regam.driver import Timing
from regam.service import NodeService
from regam.p2p import MSG_BLOCKS, MSG_GET_BLOCKS, MSG_HELLO, MSG_STATUS, RECORD, Peer
from regam.rsvm.host import contract_address
from regam.rsvm.script import compile_script
from regam.transaction import (collection_create, contract_call_token, contract_deploy, nft_mint, nft_transfer,
                               token_create)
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


async def dial_rust(noeud, prologue, *mode, proof=True):
    """Python calls a Rust node that answers (`regam-noeud essai-reponse`), with or
    without its post-quantum proof. Returns the Rust process, the connection once the
    handshake is done, and what each side learned of the other."""
    rust = await asyncio.create_subprocess_exec(noeud, "essai-reponse", prologue.hex(), *mode,
                                                stdout=asyncio.subprocess.PIPE)
    port = int((await rust.stdout.readline()).split()[1])
    rust_key = bytes.fromhex((await rust.stdout.readline()).split()[1].decode())
    rust_pq = (await rust.stdout.readline()).split()[1].decode()
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    peer, key, pq_key = Peer(reader, writer, True), noise.generate_key(), KeyPair.generate()
    hs = NoiseXX(True, key, prologue)
    peer.write_raw(hs.write())
    theirs = hs.read(await peer.read_raw())
    proved = pqauth.check_proof(theirs, False, hs.payload_hash, hs.remote_static)
    mine = (lambda t: pqauth.make_proof(pq_key, True, t, noise.public_bytes(key))) if proof else b""
    peer.write_raw(hs.write(mine))
    assert hs.complete and hs.remote_static == rust_key
    peer._tx, peer._rx = hs.send_cipher, hs.recv_cipher
    return rust, peer, {"rust_pq": rust_pq, "proved": proved, "key": key, "pq_key": pq_key}


def test_python_dials_a_rust_node(noeud):
    """Python starts the hybrid handshake, Rust answers it, and each checks the
    post-quantum proof of the other; then messages of every size."""
    prologue = b"regam/p2p/1" + bytes(range(32))

    async def scenario():
        rust, peer, seen = await dial_rust(noeud, prologue)
        try:
            # the proof made by Rust verifies in Python, and it is the key Rust announced
            assert seen["proved"] is not None and pqauth.fingerprint(seen["proved"]).hex() == seen["rust_pq"]
            # Rust saw the node key Python proved, and the post-quantum key with it
            assert bytes.fromhex((await rust.stdout.readline()).split()[1].decode()) == noise.public_bytes(seen["key"])
            assert (await rust.stdout.readline()).split()[1].decode() == pqauth.fingerprint(seen["pq_key"].public).hex()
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


def test_python_and_rust_agree_on_a_peer_without_a_proof(noeud):
    """A node of the version before on either side, and a Rust node that requires the proof."""
    prologue = b"regam/p2p/1" + bytes(range(32))

    async def scenario():
        # Rust as a node of the version before: it proves nothing, and takes Python as it is
        rust, peer, seen = await dial_rust(noeud, prologue, "non")
        try:
            assert seen["rust_pq"] == "aucune" and seen["proved"] is None
            await rust.stdout.readline()
            assert (await rust.stdout.readline()).split()[1] == b"aucune"
            peer.send(MSG_STATUS, b"x")
            assert await asyncio.wait_for(peer.read(), 10) == (MSG_STATUS + 1, b"x")
            peer.close()
            assert await asyncio.wait_for(rust.wait(), 15) == 0
        finally:
            if rust.returncode is None:
                rust.kill()
        # Python as a node of the version before: Rust in `learn` takes it, in `required` refuses it
        for mode, accepted in (("learn", True), ("required", False)):
            rust, peer, seen = await dial_rust(noeud, prologue, mode, proof=False)
            try:
                assert seen["proved"] is not None
                if accepted:
                    await rust.stdout.readline()
                    assert (await rust.stdout.readline()).split()[1] == b"aucune"
                    peer.send(MSG_STATUS, b"y")
                    assert await asyncio.wait_for(peer.read(), 10) == (MSG_STATUS + 1, b"y")
                    peer.close()
                    assert await asyncio.wait_for(rust.wait(), 15) == 0
                else:
                    assert await asyncio.wait_for(rust.wait(), 15) != 0       # it said why and stopped
                    with pytest.raises((asyncio.IncompleteReadError, ConnectionError)):
                        await asyncio.wait_for(peer.read(), 10)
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


def _get(port, path, body=None):
    """One request: status, headers (but the length) and the body as it came."""
    import http.client
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    conn.request("POST" if body is not None else "GET", path, body=json.dumps(body) if body is not None else None)
    resp = conn.getresponse()
    raw = resp.read()
    headers = [(k, v) for k, v in resp.getheaders() if k.lower() != "content-length"]
    conn.close()
    return resp.status, headers, raw


def test_the_rust_node_answers_the_api_as_a_python_node_does(noeud, tmp_path):
    """The same questions to a Python node and to the Rust node that follows it: the
    same answers, byte for byte wherever the answer does not depend on the node itself.
    And a transaction given to the Rust node reaches the network and is included."""
    async def ask(port, path, body=None):
        return await asyncio.to_thread(_get, port, path, body)

    async def scenario():
        genesis, vkeys, users = make_genesis()
        (tmp_path / "genesis.json").write_text(genesis.to_json())
        nodes = await launch(genesis, vkeys)
        rust = None
        try:
            # a little life before the Rust node arrives: a deposit, a withdrawal in progress
            alice, bob = users
            nodes[0].submit_tx(stake(alice, 3 * P.min_deposit, 0, FEE, P.chain_id))
            nodes[1].submit_tx(transfer(bob, vkeys[0].address, 7 * UNIT, 0, FEE, P.chain_id))
            await wait_until(lambda: nodes[0].node.chain.state.committed(alice.address).nonce == 1)
            nodes[0].submit_tx(unstake(alice, P.min_deposit, 1, FEE, P.chain_id))
            # ... a token, a collection and a piece that changes hands, a contract, and a call
            # that brings tokens with it: every kind of line a block can show
            state = nodes[0].node.chain.state
            base = nodes[0].node.chain.next_base_fee()

            async def send(make, *args, then=(FEE, P.chain_id), **kw):
                nonce = nodes[0].node.mempool.pending_nonce(alice.address)
                nodes[0].submit_tx(make(alice, *args, nonce, *then, **kw))
                await wait_until(lambda: state.committed(alice.address).nonce == nonce + 1)
                return nonce
            tid = tokens.token_id(alice.address, await send(token_create, 5_000, 0, "ESSAI", "Jeton d'essai"))
            cid = nfts.collection_id(alice.address, await send(collection_create, "ART", "Collection"))
            await send(nft_mint, cid, alice.address, label="pièce")
            await send(nft_transfer, cid, 1, bob.address)
            counter = compile_script(open(os.path.join(ROOT, "docs", "exemples-rsvm", "compteur.rsc")).read())
            where = contract_address(alice.address, await send(contract_deploy, counter.runtime, init=counter.init,
                                                               then=(base * 2, P.chain_id, 600_000)))
            await send(contract_call_token, where, tid, 3, counter.call_data("increment"),
                       then=(base * 2, P.chain_id, 150_000))
            await wait_until(lambda: min(heights(nodes)) >= 25 and not len(nodes[0].node.mempool))
            rust = await asyncio.create_subprocess_exec(
                noeud, "observe", str(tmp_path / "genesis.json"), f"127.0.0.1:{nodes[0].p2p.port}",
                "--api", "127.0.0.1:0", "--tx", "oui", "--duree", "120", stdout=asyncio.subprocess.PIPE)
            while True:
                line = (await asyncio.wait_for(rust.stdout.readline(), 20)).decode()
                assert line, "the Rust node stopped before opening its API"
                if line.startswith("api "):
                    there = int(line.split()[1].rsplit(":", 1)[1])
                    break
            here = nodes[0].rpc.port
            chain = nodes[0].node.chain

            async def level():
                return json.loads((await ask(there, "/status"))[2])["height"] >= chain.height - 1
            for _ in range(200):
                if await level():
                    break
                await asyncio.sleep(0.05)
            assert await level()

            # a transaction given to the Rust node: its queue takes it, the peer receives it,
            # the validators include it
            n = json.loads((await ask(there, f"/account/{format_address(bob.address)}"))[2])["pending_nonce"]
            assert n == 1
            tx = transfer(bob, alice.address, 3 * UNIT, n, FEE, P.chain_id)
            status, _, raw = await ask(there, "/tx", {"tx": tx.encode().hex()})
            assert (status, json.loads(raw)) == (200, {"hash": tx.hash.hex()})
            await wait_until(lambda: chain.state.committed(bob.address).nonce == 2)
            # the same again: both nodes know it, or its nonce is used; both say so in the same words
            for _ in range(100):
                if json.loads((await ask(there, f"/account/{format_address(bob.address)}"))[2])["nonce"] == 2:
                    break
                await asyncio.sleep(0.05)
            again = [await ask(port, "/tx", {"tx": tx.encode().hex()}) for port in (here, there)]
            assert again[0] == again[1] and again[0][0] == 400 and json.loads(again[0][2]) == {"error": "nonce already used"}

            # the chain stops (two validators of four are not enough): both nodes rest on the same block
            await wait_until(lambda: not len(nodes[0].node.mempool))
            await nodes[3].stop()
            await nodes[2].stop()
            for _ in range(200):
                top = chain.height
                await asyncio.sleep(0.4)
                if chain.height == top and json.loads((await ask(there, "/status"))[2])["height"] == top:
                    break
            assert json.loads((await ask(there, "/status"))[2])["height"] == chain.height == top

            # one transaction given to each node while nothing moves: each hears the other's
            a = transfer(alice, bob.address, UNIT, chain.state.committed(alice.address).nonce, FEE, P.chain_id)
            b = transfer(bob, alice.address, UNIT, 2, FEE, P.chain_id)
            nodes[0].submit_tx(a)
            assert (await ask(there, "/tx", {"tx": b.encode().hex()}))[0] == 200
            bad = transfer(bob, alice.address, UNIT, 3, FEE, P.chain_id)
            bad.signature = bytes(len(bad.signature))
            # (a validator's ticket may wait too, if the chain stopped as an epoch began: both hold it)
            for _ in range(100):
                waiting = len(nodes[0].node.mempool)
                if waiting >= 2 and json.loads((await ask(there, "/status"))[2])["mempool"] == waiting:
                    break
                await asyncio.sleep(0.05)

            # ----- the same questions to both
            addresses = [format_address(k.address) for k in (alice, bob, *vkeys)] + [format_address(bytes(32))]
            same = [f"/account/{a}" for a in addresses] + [f"/mining/{a}" for a in addresses[:4]]
            same += ["/validators", "/account/RG00", "/account/" + addresses[0][:-1] + ("0" if addresses[0][-1] != "0" else "1"),
                     f"/block/{top + 5}", "/block/0", "/nothing", "/"[:0] + "/status/x"]
            for path in same:
                py, rs = await ask(here, path), await ask(there, path)
                assert py == rs, (path, py, rs)                      # status, headers and bytes
            assert json.loads((await ask(here, same[0]))[2])["unbonding"]         # not an empty comparison
            assert json.loads((await ask(here, same[0]))[2])["pending_nonce"] == a.nonce + 1

            own = {"is_validator", "peers", "known_addresses", "version"}   # what depends on the node itself
            py, rs = await ask(here, "/status"), await ask(there, "/status")
            py_status, rs_status = json.loads(py[2]), json.loads(rs[2])
            assert py[:2] == rs[:2] and list(py_status) == list(rs_status)
            assert {k: v for k, v in py_status.items() if k not in own} == {k: v for k, v in rs_status.items() if k not in own}
            assert rs_status["mempool"] == len(nodes[0].node.mempool) >= 2
            assert rs_status["is_validator"] is False and rs_status["peers"] == 1

            measured = {"exec_ms", "gas_used", "exec_source"}        # timings a node takes for itself
            kinds, tickets, late = set(), 0, 0
            for height in range(1, top + 1):                         # every block of the chain
                for word in ("block", "h", "bloc") if height > top - 3 else ("block",):
                    py, rs = await ask(here, f"/{word}/{height}"), await ask(there, f"/{word}/{height}")
                    py_block, rs_block = json.loads(py[2]), json.loads(rs[2])
                    assert py[:2] == rs[:2] and list(py_block) == list(rs_block), height
                    if height == top:                                # late votes for the tip reach validators only
                        assert set(rs_block.pop("signers")) <= set(py_block.pop("signers"))
                        assert set(rs_block.pop("counted_signers")) <= set(py_block.pop("counted_signers"))
                    assert {k: v for k, v in py_block.items() if k not in measured} == \
                           {k: v for k, v in rs_block.items() if k not in measured}, height
                    assert all(rs_block[k] is None for k in measured)
                kinds |= {tx["kind"] for tx in rs_block["txs"]}
                tickets += rs_block["tickets"]
                late += len(rs_block.get("signers", ())) == 4
            # not an empty comparison: transfers, deposits, withdrawals, tickets; blocks whose
            # fourth vote came late and is read from the block after
            assert kinds >= {1, 2, 3, 4, 5, 10, 11, 12, 15, 17} and tickets >= 4 and late >= 1

            # what is refused is refused in the same words
            for body in ({"tx": bad.encode().hex()}, {"tx": b.encode().hex()}, {"tx": "00"}):
                py, rs = await ask(here, "/tx", body), await ask(there, "/tx", body)
                assert py[0] == rs[0] == 400 and json.loads(rs[2])["error"], body
                if body["tx"] != "00":
                    assert py == rs, (py, rs)
            assert json.loads((await ask(there, "/tx", {"tx": bad.encode().hex()}))[2]) == {"error": "invalid signature"}
            # the routes this node does not have yet say so
            status, _, raw = await ask(there, f"/token/{'00' * 32}")
            assert status == 501 and json.loads(raw) == {"error": "not available on this node yet"}
            # the tool the server script uses asks its own series of questions: the same answers
            done = await asyncio.to_thread(subprocess.run, [
                sys.executable, os.path.join(ROOT, "deploy", "comparer-api-rust.py"), f"http://127.0.0.1:{here}",
                f"http://127.0.0.1:{there}"], capture_output=True, text=True, timeout=120)
            assert done.returncode == 0 and "les mêmes pour le nœud Python et le nœud Rust" in done.stdout, done.stdout
            peers = json.loads((await ask(there, "/peers"))[2])
            assert peers["connected"] == [nodes[0].node_id.hex()] and list(peers) == list(json.loads((await ask(here, "/peers"))[2]))
        finally:
            if rust is not None and rust.returncode is None:
                rust.kill()
                await rust.wait()
            for s in nodes[:2]:
                await s.stop()

    asyncio.run(scenario())


def test_the_api_comparer_tells_same_from_different():
    """deploy/comparer-api-rust.py, the tool of the server script, between two small
    servers that answer what they are told to: the same, one field apart, one block apart."""
    import http.server
    import threading
    address = format_address(bytes(range(32)))

    def answers(height=5, votes=10, held_from=1, old=False):
        block = {"height": 0, "proposer": address, "txs": [{"from": address, "to": address}], "exec_ms": None,
                 "rsvm_root": None, "signers": [address]}
        status = {"height": height, "polw2": False, "is_validator": False, "peers": 1, "known_addresses": 0}
        puzzle = {"version": 1, "log_n": 4}
        if old:                                  # an earlier version of the API: fewer fields, the same values
            del block["rsvm_root"], status["polw2"], puzzle["version"]
        out = {"/status": (200, status),
               "/validators": (200, {"validators": [{"address": address, "votes": votes}], "excluded": []}),
               f"/account/{address}": (200, {"address": address, "nonce": 3}),
               f"/mining/{address}": (200, {"epoch": 1, "puzzle": puzzle}),
               "/account/RG00": (400, {"error": "malformed address"})}
        for h in range(held_from, height + 1):
            out[f"/block/{h}"] = (200, {**block, "height": h})
        return out

    def server(table):
        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                status, body = table.get(self.path, (404, {"error": "no such block"}))
                raw = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, *args):
                pass
        httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        return httpd

    def compare(a, b):
        one, two = server(a), server(b)
        try:
            done = subprocess.run([sys.executable, os.path.join(ROOT, "deploy", "comparer-api-rust.py"),
                                   f"http://127.0.0.1:{one.server_port}", f"http://127.0.0.1:{two.server_port}"],
                                  capture_output=True, text=True, timeout=120)
        finally:
            one.shutdown()
            two.shutdown()
        return done.returncode, done.stdout

    code, said = compare(answers(), answers())
    assert code == 0 and "10 réponses comparées au bloc 5, les mêmes pour le nœud Python" in said, said
    # the node asked second holds only the last blocks, and its own fields differ: still the same
    mine = answers(held_from=3)
    mine["/status"] = (200, {**mine["/status"][1], "is_validator": True, "peers": 4, "known_addresses": 9})
    mine["/block/4"] = (200, {**mine["/block/4"][1], "exec_ms": 1.5})
    code, said = compare(answers(), mine)
    assert code == 0 and "8 réponses comparées au bloc 5, les mêmes pour le nœud Python" in said, said
    # the first node runs an earlier version of the API: the fields it lacks are named, and are
    # not differences as long as every value both give is the same
    code, said = compare(answers(old=True), answers())
    assert code == 0 and "les mêmes valeurs dans tous les champs que les deux nœuds donnent" in said, said
    assert "ne donne pas (son code est d'une version plus ancienne) : block.rsvm_root, mining.puzzle.version, " \
           "status.polw2" in said and "le nœud Rust ne donne pas" not in said, said
    code, said = compare(answers(), answers(old=True))                # the other way round: said too
    assert code == 0 and "champs que le nœud Rust ne donne pas : block.rsvm_root" in said, said
    code, said = compare(answers(old=True), answers(votes=11))        # one value of one answer, old API or not
    assert code == 1 and "1 valeurs différentes dans 10 réponses au bloc 5" in said, said
    assert "/validators : validators[].votes : Python 10, Rust 11" in said, said
    code, said = compare(answers(), answers(height=4))                # never on the same block
    assert code == 2 and "bloc stable" in said, said

    # Two fields of a block depend on the node that answers. The root of the receipts a node
    # worked out when it executed the block: a node started again has none for the blocks
    # before its restart. It is compared only when both give one.
    other = format_address(bytes(range(1, 33)))
    restarted, ran = answers(), answers()
    for h in (2, 3, 4):
        restarted[f"/block/{h}"] = (200, {**restarted[f"/block/{h}"][1], "receipts_root_rsvm": None})
        ran[f"/block/{h}"] = (200, {**ran[f"/block/{h}"][1], "receipts_root_rsvm": "ab" * 32})
    for a, b in ((restarted, ran), (ran, restarted)):
        code, said = compare(a, b)
        assert code == 0 and "10 réponses comparées au bloc 5, les mêmes pour le nœud Python" in said, said
    apart = {**ran, "/block/3": (200, {**ran["/block/3"][1], "receipts_root_rsvm": "cd" * 32})}
    code, said = compare(ran, apart)                                  # both give one, and not the same
    assert code == 1 and "1 valeurs différentes" in said and "/block/3 : receipts_root_rsvm" in said, said
    # The signers: each node keeps the certificate it made itself, so two nodes may note
    # other signers for one block. Said apart, with the blocks; not counted as a difference
    mine = {**answers(), "/block/2": (200, {**answers()["/block/2"][1], "signers": [address, other]}),
            "/block/4": (200, {**answers()["/block/4"][1], "signers": [other]})}
    code, said = compare(answers(), mine)
    assert code == 0 and "seuls diffèrent les signataires relevés pour 2 bloc(s) (2, 4)" in said, said
    assert "les mêmes pour le nœud Python et le nœud Rust" not in said and "valeurs différentes" not in said
    # ... and it hides no other difference in the same block
    mine["/block/4"] = (200, {**mine["/block/4"][1], "proposer": other})
    code, said = compare(answers(), mine)
    assert code == 1 and "/block/4 : proposer" in said and "signers" not in said, said


def test_the_rust_api_at_the_turn_of_an_epoch(noeud, tmp_path):
    """The last block of an epoch is final: the next block opens a new epoch, with a new
    puzzle seed (the hash of that last block) and no ticket yet for anyone. What a miner
    reads from the Rust node at that moment is what it reads from a Python node."""
    async def scenario():
        slow = Timing(block_interval=0.6, propose=1.0, prevote=0.5, precommit=0.5, gossip=0.2)
        genesis, vkeys, _ = make_genesis()
        (tmp_path / "genesis.json").write_text(genesis.to_json())
        nodes, rust = [], None
        for key in vkeys:
            svc = NodeService(genesis, key, timing=slow)
            await svc.start()
            for other in nodes:
                svc.p2p.add_peer("127.0.0.1", other.p2p.port)
            nodes.append(svc)
        try:
            rust = await asyncio.create_subprocess_exec(
                noeud, "observe", str(tmp_path / "genesis.json"), f"127.0.0.1:{nodes[0].p2p.port}",
                "--api", "127.0.0.1:0", "--duree", "120", stdout=asyncio.subprocess.PIPE)
            while True:
                line = (await asyncio.wait_for(rust.stdout.readline(), 20)).decode()
                assert line
                if line.startswith("api "):
                    there = int(line.split()[1].rsplit(":", 1)[1])
                    break
            here, chain = nodes[0].rpc.port, nodes[0].node.chain
            paths = [f"/{what}/{format_address(k.address)}" for k in vkeys for what in ("mining", "account")]
            for _ in range(3):                                     # up to three epochs to catch the moment
                await wait_until(lambda: chain.height and chain.height % P.epoch_blocks == 0, timeout=40)
                top = chain.height
                answers = []
                for path in paths:
                    # A validator solves its ticket of the new epoch within moments, and the
                    # Rust node hears it a moment after the Python node took it: a question
                    # that falls between the two is asked again.
                    for _ in range(4):
                        both = (await asyncio.to_thread(_get, here, path), await asyncio.to_thread(_get, there, path))
                        if both[0] == both[1]:
                            break
                        await asyncio.sleep(0.05)
                    answers.append(both)
                status = json.loads((await asyncio.to_thread(_get, there, "/status"))[2])
                if chain.height == top and status["height"] == top:
                    break
                await wait_until(lambda: chain.height % P.epoch_blocks, timeout=40)
            else:
                raise AssertionError("no question could be asked on the last block of an epoch")
            for path, (py, rs) in zip(paths, answers):
                assert py == rs, (path, py, rs)
            mining, account = json.loads(answers[0][1][2]), json.loads(answers[1][1][2])
            assert mining["seed"] == chain.tip_hash.hex() and mining["epoch"] == top // P.epoch_blocks
            # no ticket of the new epoch is in a block yet; the validator's own may already wait
            assert account["has_ticket"] is False
            assert mining["reason"] in ("", "this identity already has its ticket for the epoch")
            assert mining["can_mine"] is (mining["reason"] == "")
            assert chain.state.committed(vkeys[0].address).ticket_epoch == mining["epoch"] - 1   # it mined the epoch that ends
        finally:
            if rust is not None and rust.returncode is None:
                rust.kill()
                await rust.wait()
            for s in nodes:
                await s.stop()

    asyncio.run(scenario())


def test_the_rust_api_only_reads_unless_asked_otherwise(noeud, tmp_path):
    async def scenario():
        genesis, vkeys, users = make_genesis()
        (tmp_path / "genesis.json").write_text(genesis.to_json())
        nodes = await launch(genesis, vkeys)
        rust = None
        try:
            await wait_until(lambda: min(heights(nodes)) >= 3)
            rust = await asyncio.create_subprocess_exec(
                noeud, "observe", str(tmp_path / "genesis.json"), f"127.0.0.1:{nodes[0].p2p.port}",
                "--api", "127.0.0.1:0", "--duree", "30", stdout=asyncio.subprocess.PIPE)
            while True:
                line = (await asyncio.wait_for(rust.stdout.readline(), 20)).decode()
                assert line
                if line.startswith("api "):
                    assert "lecture seule" in line
                    there = int(line.split()[1].rsplit(":", 1)[1])
                    break
            tx = transfer(users[0], users[1].address, UNIT, 0, FEE, P.chain_id)
            status, _, raw = await asyncio.to_thread(_get, there, "/tx", {"tx": tx.encode().hex()})
            assert status == 403
            assert json.loads(raw) == {"error": "this node is read-only; submit transactions to another node"}
            await asyncio.sleep(0.5)
            assert nodes[0].node.chain.state.committed(users[0].address).nonce == 0 and not len(nodes[0].node.mempool)
            status, _, raw = await asyncio.to_thread(_get, there, "/status")
            assert status == 200 and json.loads(raw)["mempool"] == 0
        finally:
            if rust is not None and rust.returncode is None:
                rust.kill()
                await rust.wait()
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
