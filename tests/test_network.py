"""Real nodes talking over TCP on localhost: P2P, consensus timeouts, sync, RPC."""
import asyncio
import json
import urllib.error
import urllib.request

from regam import UNIT, Genesis, KeyPair, Params, format_address, transfer
from regam.driver import Timing
from regam.service import NodeService

P = Params()
FEE = 10 * P.min_base_fee
FAST = Timing(block_interval=0.05, propose=0.4, prevote=0.2, precommit=0.2, gossip=0.2)


def make_genesis(n_validators=4):
    vkeys = [KeyPair.generate() for _ in range(n_validators)]
    users = [KeyPair.generate() for _ in range(2)]
    genesis = Genesis(P, 1_700_000_000_000, {u.address: 1_000 * UNIT for u in users},
                      [(k.public, P.min_validator_stake) for k in vkeys])
    return genesis, vkeys, users


async def launch(genesis, keys, homes=None, connect_to=()):
    services = list(connect_to)
    started = []
    for i, key in enumerate(keys):
        svc = NodeService(genesis, key, home=homes[i] if homes else None, timing=FAST)
        await svc.start()
        for other in services:
            svc.p2p.add_peer("127.0.0.1", other.p2p.port)
        services.append(svc)
        started.append(svc)
    return started


async def wait_until(cond, timeout=20.0):
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while not cond():
        assert loop.time() < end, "timed out waiting for the network"
        await asyncio.sleep(0.02)


def _http(port, path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data)
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


async def http(port, path, body=None):
    return await asyncio.to_thread(_http, port, path, body)


def heights(services):
    return [s.node.chain.height for s in services]


def same_chain(services):
    low = min(heights(services))
    return low >= 1 and len({s.node.chain.store.get(low)[0] for s in services}) == 1


def test_testnet_end_to_end_with_rpc():
    async def scenario():
        genesis, vkeys, (alice, bob) = make_genesis()
        nodes = await launch(genesis, vkeys + [None])     # 4 validators + 1 observer
        observer = nodes[-1]
        try:
            await wait_until(lambda: min(heights(nodes)) >= 2)
            # submit through the observer: the tx must be gossiped to a proposer
            tx = transfer(alice, bob.address, 10 * UNIT, 0, FEE, P.chain_id, tip=5)
            status, out = await http(observer.rpc.port, "/tx", {"tx": tx.encode().hex()})
            assert status == 200 and out["hash"] == tx.hash.hex()
            await wait_until(lambda: all(
                s.node.chain.state.committed(bob.address).balance == 1_010 * UNIT for s in nodes))
            assert same_chain(nodes)

            port = nodes[0].rpc.port
            status, st = await http(port, "/status")
            assert status == 200 and st["validators"] == 4 and st["peers"] == 4
            assert st["genesis_hash"] == nodes[0].node.chain.genesis_hash.hex()
            status, acc = await http(port, f"/account/{format_address(alice.address)}")
            assert acc["nonce"] == 1 and acc["pending_nonce"] == 1
            assert int(acc["balance"]) < 990 * UNIT
            status, blk = await http(port, "/block/1")
            assert status == 200 and len(blk["signers"]) >= 3
            status, vals = await http(port, "/validators")
            assert len(vals["validators"]) == 4
            # refused requests
            assert (await http(port, "/tx", {"tx": tx.encode().hex()}))[0] == 400    # replay
            assert (await http(port, "/tx", {"tx": "zz"}))[0] == 400
            assert (await http(port, "/account/RGnope"))[0] == 400
            assert (await http(port, "/block/999999"))[0] == 404
            assert (await http(port, "/nothing"))[0] == 404
        finally:
            for s in nodes:
                await s.stop()

    asyncio.run(scenario())


def test_crash_restart_and_resync(tmp_path):
    async def scenario():
        genesis, vkeys, (alice, bob) = make_genesis()
        homes = [str(tmp_path / f"node{i}") for i in range(4)]
        nodes = await launch(genesis, vkeys, homes)
        try:
            await wait_until(lambda: min(heights(nodes)) >= 2)
            # one validator crashes: 3 of 4 keep finalising blocks
            await nodes[3].stop()
            alive = nodes[:3]
            mark = max(heights(alive))
            alive[0].submit_tx(transfer(alice, bob.address, UNIT, 0, FEE, P.chain_id))
            await wait_until(lambda: min(heights(alive)) >= mark + 4)
            # it restarts from its database, catches up and signs blocks again
            stale = nodes[3].node.chain.height
            [back] = await launch(genesis, [vkeys[3]], [homes[3]], connect_to=alive)
            nodes[3] = back
            assert back.node.chain.height >= min(stale, 2)          # replayed from disk
            await wait_until(lambda: back.node.chain.height >= max(heights(alive)) - 1)
            target = max(heights(nodes)) + 3

            def signs_again():
                chain = alive[0].node.chain
                if chain.height < target:
                    return False
                from regam.block import Commit
                commit = Commit.decode(chain.store.get(chain.height)[1])
                return any(v.validator == vkeys[3].address for v in commit.votes) or \
                    any(vkeys[3].address == v.validator
                        for hgt in range(target, chain.height + 1)
                        for v in Commit.decode(chain.store.get(hgt)[1]).votes)

            await wait_until(signs_again)
            assert same_chain(nodes)
            assert back.node.chain.state.committed(bob.address).balance == 1_001 * UNIT
        finally:
            for s in nodes:
                await s.stop()

    asyncio.run(scenario())


def test_halts_without_quorum_then_recovers(tmp_path):
    async def scenario():
        genesis, vkeys, _ = make_genesis()
        homes = [str(tmp_path / f"node{i}") for i in range(4)]
        nodes = await launch(genesis, vkeys, homes)
        try:
            await wait_until(lambda: min(heights(nodes)) >= 2)
            await nodes[2].stop()
            await nodes[3].stop()
            alive = nodes[:2]
            await asyncio.sleep(0.5)
            frozen = heights(alive)
            await asyncio.sleep(1.5)                 # half the stake is gone: no new block
            assert heights(alive) == frozen
            nodes[2:] = await launch(genesis, vkeys[2:], homes[2:], connect_to=alive)
            await wait_until(lambda: min(heights(nodes)) >= max(frozen) + 3)
            assert same_chain(nodes)
        finally:
            for s in nodes:
                await s.stop()

    asyncio.run(scenario())


def test_new_node_syncs_from_genesis_and_foreign_network_is_refused():
    async def scenario():
        genesis, vkeys, _ = make_genesis()
        nodes = await launch(genesis, vkeys)
        other_genesis, other_keys, _ = make_genesis()
        try:
            await wait_until(lambda: min(heights(nodes)) >= 6)
            [late] = await launch(genesis, [None], connect_to=nodes)
            nodes.append(late)
            await wait_until(lambda: late.node.chain.height >= max(heights(nodes[:4])) - 1)
            assert same_chain(nodes)
            [stranger] = await launch(other_genesis, other_keys[:1], connect_to=nodes[:1])
            nodes.append(stranger)
            await asyncio.sleep(0.6)
            assert stranger.p2p.peer_count() == 0 and stranger.node.chain.height == 0
            assert nodes[0].p2p.peer_count() == 4
        finally:
            for s in nodes:
                await s.stop()

    asyncio.run(scenario())
