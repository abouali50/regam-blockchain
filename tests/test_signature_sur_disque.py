"""The disk refuses to keep what a validator signs: then nothing leaves the validator.

A vote or a proposal is recorded on disk before it leaves, so that a restart cannot
make the validator sign something else for the same step. These tests take the disk
away (the folder of the signing files is not there) and give it back.

Before the correction of 14 December 2026, the first request failed with an error and
the second one handed the vote over, though nothing was on disk.
"""
import asyncio
import json
import os

from regam.block import NIL, PRECOMMIT, PREVOTE, PROPOSAL
from regam.service import NodeService

from test_network import FAST, heights, make_genesis, wait_until
from test_restart import NOW, ROUNDS, Rig


def take_the_disk_away(rig, tmp_path, i=0):
    """The signing files of validator `i` now belong to a folder that does not exist."""
    folder = tmp_path / "disque-absent"
    rig.paths[i] = str(folder / f"sign{i}.json")
    rig.nodes[i].sign_state_path = rig.paths[i]
    return folder


def round_of(rig, node, mine, start=0):
    """The first round from `start` that `node` proposes (or does not)."""
    return next(r for r in range(start, start + 400) if (rig.proposer(r) is node) == mine)


def on_disk(path):
    with open(path) as f:
        return {(h, r, k): v for h, r, k, v in json.load(f)["signed"]}


def test_no_vote_leaves_while_the_disk_refuses(tmp_path):
    rig = Rig(tmp_path)
    node = rig.nodes[0]
    folder = take_the_disk_away(rig, tmp_path)
    r = round_of(rig, node, mine=False)
    assert node.sign_nil(r, PREVOTE) is None
    assert node.sign_nil(r, PREVOTE) is None           # asked again: the vote used to leave here
    assert node.storage_error and not os.path.exists(rig.paths[0])
    proposal = rig.proposer(r).propose(r, NOW)
    assert node.on_proposal(proposal, NOW) is None     # nor a vote for a block that comes meanwhile
    assert not folder.exists()

    folder.mkdir()                                     # the disk is back
    vote = node.on_proposal(proposal, NOW)
    # its first answer for that step stands; it is written, then given
    assert vote is not None and vote.block_hash == NIL and node.storage_error is None
    assert on_disk(rig.paths[0]) == {(1, r, PREVOTE): NIL.hex()}
    rig.restart(0)                                     # a restart finds it and can sign nothing else there
    again = rig.nodes[0].on_proposal(proposal, NOW)
    assert (again.height, again.round, again.kind, again.block_hash) == (1, r, PREVOTE, NIL)


def test_no_proposal_leaves_while_the_disk_refuses(tmp_path):
    rig = Rig(tmp_path)
    node = rig.nodes[0]
    folder = take_the_disk_away(rig, tmp_path)
    k = round_of(rig, node, mine=True)
    assert node.propose(k, NOW) is None
    assert node.propose(k, NOW) is None                # asked again: nothing either
    assert node.storage_error and not folder.exists()

    folder.mkdir()
    # the block of that round was never recorded: the round is lost, the next one is not
    assert node.propose(k, NOW) is None
    later = round_of(rig, node, mine=True, start=k + 1)
    proposal = node.propose(later, NOW)
    assert proposal is not None and node.check_proposal(proposal) and node.storage_error is None
    assert on_disk(rig.paths[0])[(1, later, PROPOSAL)] == proposal.block.hash.hex()
    # everybody votes it, the block is final
    prevotes = [n.on_proposal(proposal, NOW) for n in rig.nodes]
    assert all(v.block_hash == proposal.block.hash for v in prevotes)


def test_no_commitment_leaves_while_the_block_cannot_be_kept(tmp_path):
    rig = Rig(tmp_path)
    node, others = rig.nodes[0], rig.nodes[1:]
    folder = take_the_disk_away(rig, tmp_path)
    r = round_of(rig, node, mine=False)
    proposal = rig.proposer(r).propose(r, NOW)
    block = proposal.block
    polka = [n.on_proposal(proposal, NOW) for n in others]         # a quorum without it
    assert node.on_polka(block, r, polka) is None
    assert node.on_polka(block, r, polka) is None
    assert node.sign_nil(r, PRECOMMIT) is None                      # its timer runs out: nothing either
    assert node.storage_error and not folder.exists()

    folder.mkdir()
    vote = node.on_polka(block, r, polka)
    # its first commitment for that round was for no block: it stands. The lock is kept all the same.
    assert vote.block_hash == NIL and node.locked_hash == block.hash
    assert os.path.exists(rig.paths[0]) and os.path.exists(rig.paths[0] + ".block")
    rig.restart(0)
    back = rig.nodes[0]
    assert back.locked_hash == block.hash and back.valid_block.hash == block.hash
    assert back.sign_nil(r, PRECOMMIT).block_hash == NIL


def test_only_the_block_cannot_be_kept(tmp_path):
    # the signing state can be written, the block it would attach to cannot: no commitment
    rig = Rig(tmp_path)
    node, others = rig.nodes[0], rig.nodes[1:]
    r = round_of(rig, node, mine=False)
    proposal = rig.proposer(r).propose(r, NOW)
    block = proposal.block
    polka = [n.on_proposal(proposal, NOW) for n in rig.nodes]
    in_the_way = rig.paths[0] + ".block"
    os.makedirs(os.path.join(in_the_way, "plein"))      # a folder sits where the file must go
    assert node.on_polka(block, r, polka) is None
    assert node.storage_error and (1, r, PRECOMMIT) not in on_disk(rig.paths[0])

    os.rmdir(os.path.join(in_the_way, "plein"))
    os.rmdir(in_the_way)
    vote = node.on_polka(block, r, polka)
    assert vote.block_hash == block.hash and node.storage_error is None
    assert on_disk(rig.paths[0])[(1, r, PRECOMMIT)] == block.hash.hex() and os.path.isfile(in_the_way)
    for n in others:
        n.on_polka(block, r, polka)


def test_a_block_proposed_again_does_not_leave_either(tmp_path):
    # attached to a block while the disk worked; the disk goes; its turn to propose comes
    rig = Rig(tmp_path)
    node = rig.nodes[0]
    r = round_of(rig, node, mine=False)
    first = rig.proposer(r).propose(r, NOW)
    polka = [n.on_proposal(first, NOW) for n in rig.nodes]
    for n in rig.nodes:
        n.on_polka(first.block, r, polka)               # everybody attached; the commitments are lost
    folder = take_the_disk_away(rig, tmp_path)
    k = round_of(rig, node, mine=True, start=r + 1)
    assert node.propose(k, NOW) is None
    assert node.propose(k, NOW) is None                 # asked again: it used to leave here
    assert not folder.exists()

    folder.mkdir()
    again = node.propose(k, NOW)                        # the same block: this time it is recorded, then given
    assert again.block.hash == first.block.hash and again.pol_round == r and node.check_proposal(again)
    assert on_disk(rig.paths[0])[(1, k, PROPOSAL)] == first.block.hash.hex()


def test_the_network_goes_on_without_it_and_takes_it_back(tmp_path):
    rig = Rig(tmp_path)
    net = rig.net()
    node = rig.nodes[0]
    folder = take_the_disk_away(rig, tmp_path)
    for height in (1, 2, 3):
        block, commit = net.step(now_ms=NOW + 2000 * height, max_rounds=ROUNDS)
        assert node.address not in {v.validator for v in commit.votes}
        assert block.header.proposer != node.address
        assert [n.chain.height for n in rig.nodes] == [height] * 4        # it follows all the same
    assert not folder.exists() and node.storage_error

    folder.mkdir()
    block, commit = net.step(now_ms=NOW + 8000, max_rounds=ROUNDS)
    assert node.address in {v.validator for v in commit.votes} and node.storage_error is None
    assert all(h == 4 for (h, _, _) in on_disk(rig.paths[0]))


def test_a_validator_whose_disk_refuses_stays_connected_and_says_so(tmp_path):
    async def scenario():
        genesis, vkeys, _ = make_genesis()
        services, lines = [], []
        for i, key in enumerate(vkeys):
            home = tmp_path / f"node{i}"
            home.mkdir()
            svc = NodeService(genesis, key, home=str(home), timing=FAST,
                              log=lines.append if i == 0 else None)
            services.append(svc)
        sick = services[0]
        folder = tmp_path / "node0" / "disque-absent"
        path = str(folder / "sign_state.json")
        sick.node.sign_state_path = path
        try:
            for i, svc in enumerate(services):
                await svc.start()
                for other in services[:i]:
                    svc.p2p.add_peer("127.0.0.1", other.p2p.port)
            await wait_until(lambda: min(heights(services)) >= 4, timeout=60)
            alerts = [line for line in lines if line.startswith("ALERTE")]
            assert len(alerts) == 1 and "ne signe plus rien" in alerts[0], lines
            assert sick.p2p.peer_count() == 3                      # it dropped nobody, nobody dropped it
            assert not folder.exists() and sick.node.storage_error

            folder.mkdir()                                         # the disk is back
            address = sick.node.address
            await wait_until(lambda: any(address in s.node.chain.tip_votes for s in services[1:]), timeout=60)
            await wait_until(lambda: any("de nouveau" in line for line in lines), timeout=10)
            assert os.path.exists(path) and sick.node.storage_error is None
            assert sum(line.startswith("ALERTE") for line in lines) == 1
        finally:
            for svc in services:
                await svc.stop()

    asyncio.run(scenario())
