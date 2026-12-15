"""The switch of a running network to mining version 2 (rule POLW2) at a chosen block:
what the mainnet does at the block written in regam/upgrades.py.

The other tests of this rule (tests/test_polw2.py) run it on a network that mines in
version 2 from its first block, as the Paris test network does. Here the network runs
under the rules of the mainnet of today, with tickets of the first form, and switches at
the first block of an epoch while it runs:

- the validators keep their seats through the switch, block after block, and the forms
  of the tickets are the first one before the block and the second one from it;
- the miner software of this version mines on both sides of the block, and the miner
  software people run today (the release of 8 December 2026) is refused after it;
- the five validators are updated one by one while the chain runs, as the operator does
  before the block, and the network then switches by itself;
- a validator that was not updated stops at the block before the switch and the others go
  on without it; it is put aside as a member that stopped voting is (no fine); updated
  late, it comes back and sits again, without a second vote for any step;
- with two validators of five not updated, the chain stops at the block before the
  switch, and starts again by itself as soon as one of them is updated.

Author: Aziz Mernissi."""
import asyncio
import dataclasses
import json
import os
import subprocess
import sys

import pytest

from regam import Node, format_address, polw, stake, upgrades
from regam import beacon
from regam.block import Block, Commit
from regam.driver import Timing
from regam.mempool import MempoolError
from regam.service import NodeService
from regam.transaction import TICKET, ticket, ticket_len
from regam.upgrades import MANDATE_LOCK, POLW2, TOKENS
from test_network import FAST, FEE, P, heights, make_genesis, same_chain, wait_until

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# A number of its own: never the number of a real network (docs/NUMERO-DE-RESEAU.md).
PARAMS = dataclasses.replace(P, chain_id=1_931_337_002)
EB = PARAMS.epoch_blocks
SWITCH_EPOCH = 4
H = SWITCH_EPOCH * EB + 1                    # the first block of an epoch, as on the mainnet
# Slow enough for a miner started from the command line to finish within its epoch.
SLOW = Timing(block_interval=0.25, propose=0.8, prevote=0.4, precommit=0.4, gossip=0.4)
OLD_MINER = "mineur-v0.9.0"                  # the release people mine with on 15 December 2026
# On the mainnet an epoch (1 800 blocks) is longer than the blocks a member may miss in a
# row (300): a validator that stops voting is put aside within the epoch, for a time.
# The same proportions here, with short numbers.
ABSENT = dataclasses.replace(PARAMS, chain_id=1_931_337_003, max_missed_votes=6, exclusion_epochs=2,
                             exclusion_epochs_max=8)


class network:
    """A test network listed the way the mainnet is: the rules it has today from its
    first block, and POLW2 at the chosen height (None: not scheduled, as before)."""

    def __init__(self, genesis, switch=H):
        self.name, self.switch = Node(genesis).chain.genesis_hash.hex(), switch

    def rules(self, switch):
        listed = {MANDATE_LOCK: 0, TOKENS: 0}
        if switch is not None:
            listed[POLW2] = switch
        upgrades.ACTIVATIONS[self.name] = listed

    def __enter__(self):
        self.rules(self.switch)
        return self

    def __exit__(self, *_):
        upgrades.ACTIVATIONS.pop(self.name, None)


async def start(genesis, key, others, home=None, timing=FAST):
    """A node takes the rules of its network when it is made: what is listed then."""
    svc = NodeService(genesis, key, home=home, timing=timing)
    await svc.start()
    for other in others:
        svc.p2p.add_peer("127.0.0.1", other.p2p.port)
    return svc


async def stop(nodes):
    for n in nodes:
        await n.stop()


def write_key(path, kp):
    with open(path, "w") as f:
        json.dump({"address": format_address(kp.address), "public_key": kp.public.hex(),
                   "private_key": kp.seed().hex()}, f)


def blocks(node, since=1, until=None):
    chain = node.node.chain
    for height in range(since, (until or chain.height) + 1):
        raw_block, raw_commit = chain.store.get(height)
        yield Block.decode(raw_block), Commit.decode(raw_commit)


def epoch_of(height):
    return (height - 1) // EB


def no_double_vote(nodes, keys, deposit=10 * PARAMS.min_deposit):
    """No block carries the proof of two votes for one step, and every deposit is whole."""
    for n in nodes:
        for block, _ in blocks(n):
            assert not block.evidence, f"preuve de double vote au bloc {block.header.height}"
        for key in keys:
            account = n.node.chain.state.committed(key.address)
            assert not account.jailed and account.stake == deposit


async def miner(rpc, key_file, code=ROOT):
    """`regam mineur --une-fois` as a miner runs it, with the code in `code`."""
    proc = await asyncio.create_subprocess_exec(
        sys.executable, "-m", "regam", "mineur", "--rpc", rpc, "--key", str(key_file), "--une-fois",
        cwd=code, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
        env=dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONPATH=""))
    out, _ = await asyncio.wait_for(proc.communicate(), 90)
    return proc.returncode, out.decode("utf-8", "replace")


async def early_in_an_epoch(chain, epoch=None):
    """Wait for the first blocks of an epoch (of `epoch` or later, when given)."""
    await wait_until(lambda: 1 <= (chain.height % EB) <= 4 and (epoch is None or epoch_of(chain.height + 1) >= epoch),
                     timeout=90)
    return epoch_of(chain.height + 1)


def test_a_running_network_switches_to_version_2_at_the_chosen_block(tmp_path):
    """Five validators with ten votes each, as on the mainnet, and a miner that is no
    validator. The network runs four epochs with tickets of the first form, switches at
    the first block of the fifth, and runs three more."""
    async def scenario():
        genesis, vkeys, (alice, bob) = make_genesis(5, PARAMS)
        with network(genesis):
            nodes = []
            try:
                for key in vkeys:
                    nodes.append(await start(genesis, key, nodes, timing=SLOW))
                chain = nodes[0].node.chain
                rpc = f"http://127.0.0.1:{nodes[1].rpc.port}"
                assert chain.state.activations[POLW2] == H and chain.puzzle_version() == 1

                key_file = tmp_path / "mineur.json"
                write_key(key_file, alice)
                for user in (alice, bob):
                    nodes[0].submit_tx(stake(user, PARAMS.min_deposit, 0, FEE, PARAMS.chain_id))
                await wait_until(lambda: all(chain.state.committed(u.address).stake == PARAMS.min_deposit
                                             for u in (alice, bob)))

                # a ticket of the second form is refused before the block, whoever sends it
                epoch, seed = chain.mining_info()
                assert epoch < SWITCH_EPOCH
                early = ticket(bob, epoch, polw.make_proof(PARAMS, 2, seed, bob, epoch, None), 1, FEE,
                               PARAMS.chain_id)
                assert len(early.payload) == ticket_len(PARAMS, True)
                with pytest.raises(MempoolError, match="malformed"):
                    nodes[0].submit_tx(early)

                # the miner software of this version, before the switch: a ticket of the first form
                before = await early_in_an_epoch(chain)
                assert before < SWITCH_EPOCH
                code, out = await miner(rpc, key_file)
                assert code == 0 and "ticket envoyé" in out, out
                await wait_until(lambda: chain.state.committed(alice.address).ticket_epoch == before)

                # the switch: no stop, and the five validators sit in every epoch around it
                seats = {}

                def passed(epoch):
                    """True once the first block of `epoch` is final; notes who sits then."""
                    if chain.height < epoch * EB + 1:
                        return False
                    seats.setdefault(epoch, set(chain.validators))
                    return True

                for epoch in range(SWITCH_EPOCH - 1, SWITCH_EPOCH + 3):
                    await wait_until(lambda: passed(epoch), timeout=90)
                everyone = {k.address for k in vkeys}
                assert all(seats[e] == everyone for e in seats), seats
                assert chain.puzzle_version() == 2

                # the same miner software after the switch: a ticket of the second form
                after = await early_in_an_epoch(chain, SWITCH_EPOCH)
                code, out = await miner(rpc, key_file)
                assert code == 0 and "ticket envoyé" in out, out
                await wait_until(lambda: chain.state.committed(alice.address).ticket_epoch == after)

                # a ticket of the first form is refused from the block on
                epoch, seed = chain.mining_info()
                late = ticket(bob, epoch, polw.make_proof(PARAMS, 1, seed, bob, epoch, None),
                              chain.state.committed(bob.address).nonce, FEE, PARAMS.chain_id)
                assert len(late.payload) == ticket_len(PARAMS, False)
                with pytest.raises(MempoolError, match="malformed"):
                    nodes[0].submit_tx(late)

                await wait_until(lambda: min(heights(nodes)) >= (SWITCH_EPOCH + 3) * EB + 2, timeout=90)
                # in the blocks: the first form before the block, the second one from it, never mixed
                first = second = 0
                for block, _ in blocks(nodes[2]):
                    for tx in block.txs:
                        if tx.kind == TICKET:
                            new = block.header.height >= H
                            assert len(tx.payload) == ticket_len(PARAMS, new), block.header.height
                            first, second = first + (not new), second + new
                assert first >= 10 and second >= 10
                # every validator mined in each epoch after the switch, and the miner too
                state = chain.state
                assert all(state.committed(k.address).ticket_epoch >= SWITCH_EPOCH + 2 for k in vkeys)
                assert state.record(beacon.BEACON_KEY) is not None
                assert all(state.record(beacon.onion_key(k.address)) is not None for k in vkeys + [alice])
                assert same_chain(nodes) and all(n.node.chain.state.check_supply() for n in nodes)
                no_double_vote(nodes, vkeys)
            finally:
                await stop(nodes)

    asyncio.run(scenario())


def test_the_five_validators_are_updated_one_by_one_before_the_block(tmp_path):
    """What the operator does before the block: the five validators run the version that
    does not know the switch; each is stopped and started again with the version that
    knows it, one at a time, while the chain runs. The chain never stops; then the network
    reaches the block and switches, and the five sit and mine in version 2."""
    async def scenario():
        genesis, vkeys, _ = make_genesis(5, PARAMS)
        homes = [str(tmp_path / f"node{i}") for i in range(5)]
        switch = 12 * EB + 1                                  # far enough for five updates
        net = network(genesis, switch)
        nodes = []
        try:
            net.rules(None)
            for i, key in enumerate(vkeys):
                nodes.append(await start(genesis, key, nodes, homes[i]))
            assert all(n.node.chain.state.activations[POLW2] == upgrades.NEVER for n in nodes)
            await wait_until(lambda: min(heights(nodes)) >= EB + 2)
            net.rules(switch)                                 # the new version lists the block
            for i in range(5):
                others = nodes[:i] + nodes[i + 1:]
                await nodes[i].stop()
                left = max(heights(others))
                await wait_until(lambda: min(heights(others)) >= left + 3)       # four go on without it
                nodes[i] = await start(genesis, vkeys[i], others, homes[i])
                assert nodes[i].node.chain.state.activations[POLW2] == switch
                await wait_until(lambda: nodes[i].node.chain.height >= max(heights(others)) - 1, timeout=60)
                mark = max(heights(nodes)) + 2

                def signs_again():
                    chain = others[0].node.chain
                    return chain.height >= mark and any(
                        vkeys[i].address in {v.validator for v in commit.votes}
                        for _, commit in blocks(others[0], since=mark))

                await wait_until(signs_again, timeout=60)     # it follows and votes before the next one
            chain = nodes[0].node.chain
            assert chain.height < switch - EB, "cette machine est trop lente pour cet essai : cinq mises à jour avant le bloc"
            assert chain.puzzle_version() == 1

            await wait_until(lambda: min(heights(nodes)) >= switch + 2 * EB + 2, timeout=120)
            everyone = {k.address for k in vkeys}
            assert chain.puzzle_version() == 2 and set(chain.validators) == everyone
            assert all(chain.state.committed(k.address).ticket_epoch >= epoch_of(switch) + 1 for k in vkeys)
            for block, _ in blocks(nodes[2]):
                for tx in block.txs:
                    if tx.kind == TICKET:
                        assert len(tx.payload) == ticket_len(PARAMS, block.header.height >= switch)
            assert same_chain(nodes) and all(n.node.chain.state.check_supply() for n in nodes)
            no_double_vote(nodes, vkeys)
        finally:
            upgrades.ACTIVATIONS.pop(net.name, None)
            await stop(nodes)

    asyncio.run(scenario())


def old_miner_code(tmp_path):
    """The code of the miner release people run today, taken from its tag."""
    folder = tmp_path / "ancien-mineur"
    folder.mkdir()
    archive = subprocess.run(["git", "-C", ROOT, "archive", OLD_MINER, "regam"], capture_output=True)
    if archive.returncode != 0:
        pytest.skip(f"étiquette {OLD_MINER} absente de ce dépôt (git fetch origin tag {OLD_MINER})")
    subprocess.run(["tar", "-x", "-C", str(folder)], input=archive.stdout, check=True)
    return str(folder)


def test_the_miner_people_run_today_is_refused_after_the_switch(tmp_path):
    """The miner released on 8 December 2026 (mineur-v0.9.0), run as it is against the
    network: it mines before the switch; after it, it stops with an error (it does not
    know the puzzle the node describes) and sends nothing. Its owner keeps its coins and
    its deposit; it only stops earning until it takes the new release."""
    old = old_miner_code(tmp_path)

    async def scenario():
        genesis, vkeys, (alice, _) = make_genesis(5, PARAMS)
        with network(genesis):
            nodes = []
            try:
                for key in vkeys:
                    nodes.append(await start(genesis, key, nodes, timing=SLOW))
                chain = nodes[0].node.chain
                rpc = f"http://127.0.0.1:{nodes[1].rpc.port}"
                key_file = tmp_path / "mineur.json"
                write_key(key_file, alice)
                nodes[0].submit_tx(stake(alice, PARAMS.min_deposit, 0, FEE, PARAMS.chain_id))
                await wait_until(lambda: chain.state.committed(alice.address).stake == PARAMS.min_deposit)
                before = await early_in_an_epoch(chain)
                assert before < SWITCH_EPOCH
                code, out = await miner(rpc, key_file, old)
                assert code == 0 and "ticket envoyé" in out, out
                await wait_until(lambda: chain.state.committed(alice.address).ticket_epoch == before)

                after = await early_in_an_epoch(chain, SWITCH_EPOCH)
                code, out = await miner(rpc, key_file, old)
                scenario.said = out
                assert code != 0 and "ticket envoyé" not in out, out
                await wait_until(lambda: epoch_of(chain.height + 1) > after, timeout=90)
                account = chain.state.committed(alice.address)
                assert account.ticket_epoch == before                    # no ticket since the switch
                assert account.stake == PARAMS.min_deposit and not account.jailed
                no_double_vote(nodes, vkeys)
            finally:
                await stop(nodes)

    asyncio.run(scenario())
    print(scenario.said)


async def five(genesis, vkeys, net, homes, late):
    """Five validators; those whose index is in `late` are made before the switch is
    listed: they run the version that does not know it."""
    net.rules(None)
    nodes = {}
    for i in late:
        nodes[i] = await start(genesis, vkeys[i], nodes.values(), homes[i])
    net.rules(net.switch)
    for i in range(5):
        if i not in late:
            nodes[i] = await start(genesis, vkeys[i], nodes.values(), homes[i])
    for i in late:
        assert nodes[i].node.chain.state.activations[POLW2] == upgrades.NEVER
    return [nodes[i] for i in range(5)]


def test_a_validator_that_was_not_updated_stops_before_the_switch_and_comes_back(tmp_path):
    """Four validators of five run the version that knows the block, one does not. The
    four hold 40 votes of 50: the chain goes on. The fifth stays at the block before the
    switch; after the blocks a member may miss, it is put aside for a time, with no fine,
    exactly as a validator whose server is off. Updated afterwards, it comes back, follows,
    mines its ticket of the second form and sits again when its time aside is over. No
    block carries a proof against it and its deposit is whole."""
    async def scenario():
        genesis, vkeys, _ = make_genesis(5, ABSENT)
        homes = [str(tmp_path / f"node{i}") for i in range(5)]
        net = network(genesis)
        nodes = []
        try:
            nodes = await five(genesis, vkeys, net, homes, late={4})
            updated, behind = nodes[:4], nodes[4]
            chain, me = updated[0].node.chain, vkeys[4].address
            await wait_until(lambda: chain.state.committed(me).strikes == 1, timeout=90)
            account = chain.state.committed(me)
            back_at = account.barred_until                     # the first epoch it may sit again
            assert back_at == SWITCH_EPOCH + ABSENT.exclusion_epochs and me not in chain.validators
            assert not account.jailed and account.stake == 10 * ABSENT.min_deposit
            assert behind.node.chain.height == H - 1
            for block, commit in blocks(updated[0], since=H):
                assert block.header.proposer != me and me not in {v.validator for v in commit.votes}

            # updated after the block: the same key, the same folder, the version that knows the switch
            await behind.stop()
            back = await start(genesis, vkeys[4], updated, homes[4])
            nodes[4] = back
            assert back.node.chain.state.activations[POLW2] == H
            await wait_until(lambda: back.node.chain.height >= max(heights(updated)) - 1, timeout=60)

            def sits_and_signs():
                if me not in chain.validators:
                    return False
                last = Commit.decode(chain.store.get(chain.height)[1])
                return me in {v.validator for v in last.votes}

            await wait_until(sits_and_signs, timeout=90)
            # not one vote of it between the switch and the end of its time aside
            first = None
            for block, commit in blocks(updated[0], since=H):
                if me in {v.validator for v in commit.votes}:
                    first = block.header.height
                    break
            assert first is not None and epoch_of(first) >= back_at, (first, back_at)
            await wait_until(lambda: same_chain(nodes), timeout=30)
            no_double_vote(nodes, vkeys, deposit=10 * ABSENT.min_deposit)
        finally:
            upgrades.ACTIVATIONS.pop(net.name, None)
            await stop(nodes)

    asyncio.run(scenario())


def test_two_validators_not_updated_stop_the_chain_until_one_of_them_is(tmp_path):
    """Three validators of five know the block: 30 votes of 50 are not a quorum. The
    chain stops at the block before the switch, for everyone. One of the two is updated:
    40 votes, and the chain starts again by itself, from that very block."""
    async def scenario():
        genesis, vkeys, _ = make_genesis(5, PARAMS)
        homes = [str(tmp_path / f"node{i}") for i in range(5)]
        net = network(genesis)
        nodes = []
        try:
            nodes = await five(genesis, vkeys, net, homes, late={3, 4})
            await wait_until(lambda: min(heights(nodes)) >= H - 1, timeout=90)
            await asyncio.sleep(3.0)                          # many rounds: no block
            assert heights(nodes) == [H - 1] * 5

            await nodes[3].stop()
            nodes[3] = await start(genesis, vkeys[3], nodes[:3], homes[3])
            ready = nodes[:4]
            await wait_until(lambda: min(heights(ready)) >= H + 5, timeout=90)
            assert nodes[4].node.chain.height == H - 1        # the one still not updated
            assert same_chain(ready)
            no_double_vote(ready, vkeys)
        finally:
            upgrades.ACTIVATIONS.pop(net.name, None)
            await stop(nodes)

    asyncio.run(scenario())
