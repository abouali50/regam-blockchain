"""Real nodes talking over TCP on localhost: P2P, consensus timeouts, sync, RPC, mining."""
import asyncio
import json
import urllib.error
import urllib.request
from dataclasses import replace

from regam import UNIT, Genesis, KeyPair, Params, format_address, stake, transfer
from regam.block import Block, Commit
from regam.driver import Timing
from regam.service import NodeService

# Fast blocks and short epochs; the puzzle is kept trivial.
P = Params(block_time_ms=50, epoch_blocks=20, committee_min=4, puzzle_log_n=4, puzzle_r=1,
           puzzle_bits=2)
FEE = P.base_fee * P.max_fee_multiplier
FAST = Timing(block_interval=0.05, propose=0.4, prevote=0.2, precommit=0.2, gossip=0.2)


def make_genesis(n_validators=4, params=P):
    vkeys = [KeyPair.generate() for _ in range(n_validators)]
    users = [KeyPair.generate() for _ in range(2)]
    balances = {u.address: 5_000 * UNIT for u in users}
    balances.update({k.address: UNIT for k in vkeys})        # to pay the ticket fees
    genesis = Genesis(params, 1_700_000_000_000, balances,
                      [(k.public, 10 * params.min_deposit) for k in vkeys])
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
            tx = transfer(alice, bob.address, 10 * UNIT, 0, FEE, P.chain_id)
            status, out = await http(observer.rpc.port, "/tx", {"tx": tx.encode().hex()})
            assert status == 200 and out["hash"] == tx.hash.hex()
            await wait_until(lambda: all(
                s.node.chain.state.committed(bob.address).balance == 5_010 * UNIT for s in nodes))
            assert same_chain(nodes)

            port = nodes[0].rpc.port
            status, st = await http(port, "/status")
            assert status == 200 and st["validators"] == 4 and st["peers"] == 4
            assert st["genesis_hash"] == nodes[0].node.chain.genesis_hash.hex()
            status, acc = await http(port, f"/account/{format_address(alice.address)}")
            assert acc["nonce"] == 1 and acc["pending_nonce"] == 1
            assert int(acc["balance"]) == 4_990 * UNIT - P.base_fee     # the fixed fee was charged
            assert acc["deposit"] == "0" and acc["locked"] == "0" and not acc["in_committee"]
            assert int(st["burned"]) >= P.base_fee // 2 and int(st["minted"]) > 0
            assert st["block_reward"] == str(P.initial_block_reward) and st["epoch_blocks"] == 20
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
            assert back.node.chain.state.committed(bob.address).balance == 5_001 * UNIT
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


def test_nodes_mine_every_epoch_and_a_new_validator_joins():
    async def scenario():
        genesis, vkeys, (alice, bob) = make_genesis()
        newcomer = KeyPair.generate()
        nodes = await launch(genesis, vkeys + [newcomer, None])   # 4 validators, 1 future one, 1 observer
        new_node, observer = nodes[4], nodes[5]
        chain = nodes[0].node.chain
        try:
            # every validator node solves its puzzle and gets its ticket in, epoch after epoch
            await wait_until(lambda: chain.height >= 2 * P.epoch_blocks + 2, timeout=40)
            st = chain.state
            assert all(st.committed(k.address).ticket_epoch >= 1 for k in vkeys)
            minted = st.committed_scalars()["minted"]
            assert minted == chain.height * P.initial_block_reward
            assert len(chain.validators) == 4 and not new_node.node.is_validator
            # the miners' half of the rewards was paid out to the ticket holders
            earned = sum(st.committed(k.address).balance for k in vkeys)
            assert earned > 4 * UNIT + P.epoch_blocks * P.initial_block_reward
            status, info = await http(nodes[0].rpc.port, f"/mining/{format_address(newcomer.address)}")
            assert status == 200 and not info["can_mine"] and "deposit" in info["reason"]
            assert info["puzzle"] == {"version": 2, "algorithm": "equihash", "c": 6, "k": 5}

            # the newcomer receives coins, locks a deposit, and its node starts mining as a candidate
            nodes[0].submit_tx(transfer(alice, newcomer.address, 3_000 * UNIT, 0, FEE, P.chain_id))
            await wait_until(lambda: new_node.node.chain.state.committed(
                newcomer.address).balance == 3_000 * UNIT)
            new_node.submit_tx(stake(newcomer, 2 * P.min_deposit, 0, FEE, P.chain_id))
            await wait_until(lambda: newcomer.address in chain.validators, timeout=40)
            assert len(chain.validators) == 5 and new_node.node.is_validator
            status, acc = await http(observer.rpc.port, f"/account/{format_address(newcomer.address)}")
            assert acc["in_committee"] and acc["deposit"] == str(2 * P.min_deposit)

            # and it really votes: its signature shows up in finality certificates. The four
            # founders hold enough votes to finalize without waiting for its two, so the
            # certificate to look at is the one its own node assembled.
            def signs():
                own = new_node.node.chain
                raw = own.store.get(own.height)[1]
                return newcomer.address in {v.validator for v in Commit.decode(raw).votes}

            await wait_until(signs, timeout=30)
            assert same_chain(nodes)
            assert all(s.node.chain.state.check_supply() for s in nodes)
            status, stt = await http(nodes[0].rpc.port, "/status")
            assert stt["validators"] == 5 and stt["epoch"] >= 2
        finally:
            for s in nodes:
                await s.stop()

    asyncio.run(scenario())


def test_late_votes_are_recorded_and_a_silent_validator_is_put_aside(tmp_path):
    async def scenario():
        params = replace(P, max_missed_votes=8, exclusion_epochs=2)
        genesis, vkeys, _ = make_genesis(params=params)
        homes = [str(tmp_path / f"node{i}") for i in range(4)]
        nodes = await launch(genesis, vkeys, homes)
        chain, silent = nodes[0].node.chain, vkeys[3].address
        port = nodes[0].rpc.port
        try:
            # Three votes out of four finalize a block, and the fourth often arrives just
            # after: the next block carries it all the same, so that nobody is counted
            # absent for being a little slow.
            await wait_until(lambda: min(heights(nodes)) >= 14)
            carried = [len(Block.decode(chain.store.get(h)[0]).votes) for h in range(2, 14)]
            assert carried.count(4) >= len(carried) // 2, carried
            assert all(chain.state.committed(k.address).strikes == 0 for k in vkeys)
            status, blk = await http(port, "/block/5")
            assert (await http(port, "/h/5"))[1] == blk
            assert len(blk["signers"]) == len(Block.decode(chain.store.get(6)[0]).votes)

            # one validator stops: after 8 blocks without its vote it is put aside, at once
            # and without a fine, and the three others carry on
            await nodes[3].stop()
            alive = nodes[:3]
            await wait_until(lambda: silent not in chain.validators, timeout=40)
            account = chain.state.committed(silent)
            assert account.strikes == 1 and account.stake == 10 * params.min_deposit
            assert not account.jailed and len(chain.validators) == 3
            status, st = await http(port, "/status")
            assert (st["validators"], st["votes"], st["excluded"]) == (3, 30, 1)
            status, acc = await http(port, f"/account/{format_address(silent)}")
            assert acc["excluded_until_epoch"] == account.barred_until and acc["exclusions"] == 1
            assert not acc["in_committee"]
            status, vals = await http(port, "/validators")
            assert [e["address"] for e in vals["excluded"]] == [format_address(silent)]
            mark = max(heights(alive))
            await wait_until(lambda: min(heights(alive)) >= mark + 5)

            # back online, it catches up, mines its ticket, and sits again once its time is up
            [back] = await launch(genesis, [vkeys[3]], [homes[3]], connect_to=alive)
            nodes[3] = back
            await wait_until(lambda: silent in chain.validators, timeout=60)
            assert chain.state.committed_scalars()["epoch"] >= account.barred_until
            assert len(chain.validators) == 4

            def signs():
                votes = Block.decode(chain.store.get(chain.height)[0]).votes
                return silent in {v.validator for v in votes}

            await wait_until(signs, timeout=30)
            assert same_chain(nodes)
            assert all(s.node.chain.state.check_supply() for s in nodes)
        finally:
            for s in nodes:
                await s.stop()

    asyncio.run(scenario())
