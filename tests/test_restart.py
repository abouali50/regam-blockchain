"""Validators that stop and start again in the middle of a round.

What a validator signed is kept on disk, so after a restart it can never sign
something that contradicts it. These tests check the other half: a restart must
not leave the network stuck either, even when every validator restarts at once.
"""
import asyncio
import os

from regam import UNIT, Genesis, KeyPair, Node, Params, transfer
from regam.block import NIL, PRECOMMIT, PREVOTE, PROPOSAL
from regam.codec import Writer
from regam.consensus import select_proposer
from regam.network import LocalNetwork
from regam.storage import MemoryStore

from test_network import heights, launch, make_genesis, same_chain, wait_until

P = Params(committee_min=4, epoch_blocks=50, puzzle_log_n=10, puzzle_bits=3)
FEE = P.base_fee * P.max_fee_multiplier
NOW = 1_700_000_100_000
# After a restart the height ends when a validator that kept the locked block is drawn
# as proposer. Real nodes go on round after round; this in-process network gives up
# after `max_rounds`, so the tests give it enough rounds for that draw to come.
ROUNDS = 60


class Rig:
    """Four validators that keep their signing state on disk and can be 'restarted':
    a restart builds a new Node from what is on disk, with an empty memory."""

    def __init__(self, tmp_path, n=4):
        self.keys = [KeyPair.generate() for _ in range(n)]
        self.alice, self.bob = KeyPair.generate(), KeyPair.generate()
        self.genesis = Genesis(P, 1_700_000_000_000, {self.alice.address: 1_000 * UNIT},
                               [(k.public, 10 * P.min_deposit) for k in self.keys])
        self.stores = [MemoryStore() for _ in self.keys]        # stands for chain.db
        self.paths = [str(tmp_path / f"sign{i}.json") for i in range(n)]
        self.nodes = [self.boot(i) for i in range(n)]

    def boot(self, i):
        return Node(self.genesis, self.keys[i], self.stores[i], f"v{i}", self.paths[i])

    def restart(self, *which):
        for i in which or range(len(self.nodes)):
            self.nodes[i] = self.boot(i)

    def proposer(self, round_):
        chain = self.nodes[0].chain
        addr = select_proposer(chain.validators, chain.tip_hash, chain.height + 1, round_)
        return next(n for n in self.nodes if n.address == addr)

    def net(self):
        return LocalNetwork(list(self.nodes))


def distinct(votes):
    return {(v.height, v.round, v.kind, v.validator, v.block_hash) for v in votes if v}


def test_a_validator_repeats_its_vote_and_never_signs_another(tmp_path):
    rig = Rig(tmp_path)
    node = rig.nodes[0]
    a, b = b"\x01" * 32, b"\x02" * 32
    first = node._sign(1, 0, PREVOTE, a)
    for other in (b, NIL, a):
        assert node._sign(1, 0, PREVOTE, other) == first          # the very same vote again
    assert node._sign(1, 0, PRECOMMIT, b).block_hash == b         # another step: free
    assert node._sign(1, 1, PREVOTE, b).block_hash == b           # another round: free
    rig.restart(0)                                                # memory lost, disk kept
    node = rig.nodes[0]
    # ML-DSA signatures are randomized: after a restart the same vote is signed again,
    # with other signature bytes but the very same content (never a double vote)
    assert distinct([node._sign(1, 0, PREVOTE, b)]) == distinct([first])
    assert distinct([node.sign_nil(0, PREVOTE)]) == distinct([first])
    assert node._sign(1, 0, PRECOMMIT, NIL).block_hash == b
    assert node.sign_nil(2, PREVOTE).block_hash == NIL            # a round not voted yet


def test_a_restarted_proposer_does_not_propose_a_second_block(tmp_path):
    rig = Rig(tmp_path)
    who = rig.nodes.index(rig.proposer(0))
    first = rig.nodes[who].propose(0, NOW)
    assert first is not None and rig.nodes[who].signed[(1, 0, PROPOSAL)] == first.block.hash
    rig.restart(who)
    again = rig.nodes[who]
    again.submit_tx(transfer(rig.alice, rig.bob.address, UNIT, 0, FEE, P.chain_id))
    assert again.propose(0, NOW + 5_000) is None                  # its first block is gone
    # the height is not lost: the next rounds have other proposers, or the same one anew
    net = rig.net()
    net.submit(transfer(rig.alice, rig.bob.address, UNIT, 0, FEE, P.chain_id))
    block, commit = net.step(max_rounds=ROUNDS)
    assert commit.round >= 1 and len(block.txs) == 1
    assert all(n.chain.height == 1 for n in rig.nodes)


def run_round(rig, round_, precommits_reach=()):
    """One round by hand. Returns (proposal, prevotes, precommits)."""
    proposal = rig.proposer(round_).propose(round_, NOW)
    prevotes = [v for v in (n.on_proposal(proposal, NOW) for n in rig.nodes) if v]
    polka = [v for v in prevotes if v.block_hash == proposal.block.hash]
    precommits = [v for i, n in enumerate(rig.nodes) if i in precommits_reach
                  for v in [n.on_polka(proposal.block, round_, polka)] if v]
    return proposal, prevotes, precommits


def test_locked_validators_recover_their_block_after_a_restart(tmp_path):
    rig = Rig(tmp_path)
    rig.nodes[0].submit_tx(transfer(rig.alice, rig.bob.address, 7 * UNIT, 0, FEE, P.chain_id))
    for n in rig.nodes[1:]:
        n.submit_tx(transfer(rig.alice, rig.bob.address, 7 * UNIT, 0, FEE, P.chain_id))
    # round 0: everyone prevotes the block; three validators see the quorum of prevotes,
    # lock on the block and precommit it; then all four are stopped before any commit
    proposal, prevotes, precommits = run_round(rig, 0, precommits_reach=(0, 1, 2))
    locked = proposal.block
    assert len(prevotes) == 4 and len(precommits) == 3
    assert all(os.path.exists(p + ".block") for p in rig.paths[:3])
    rig.restart()
    for i, node in enumerate(rig.nodes):
        assert node.chain.height == 0
        if i < 3:                                                 # the lock and the block survived
            assert node.locked_hash == locked.hash and node.locked_round == 0
            assert node.valid_block is not None and node.valid_block.hash == locked.hash
        else:
            assert node.locked_hash is None and node.valid_block is None
    # the network finalises exactly the block that was locked, nothing else
    net = rig.net()
    block, commit = net.step(max_rounds=ROUNDS)
    assert block.hash == locked.hash and len(block.txs) == 1
    assert all(n.chain.height == 1 and n.chain.tip_hash == locked.hash for n in rig.nodes)
    assert all(not n.evidence for n in rig.nodes)                 # nobody contradicted itself
    assert rig.nodes[0].chain.state.get(rig.bob.address).balance == 7 * UNIT
    net.step()
    assert all(n.locked_hash is None for n in rig.nodes)          # the lock ends with the height


def test_votes_signed_before_a_restart_never_turn_into_a_double_vote(tmp_path):
    rig = Rig(tmp_path)
    proposal, prevotes, precommits = run_round(rig, 0, precommits_reach=(0, 1))
    before = distinct(prevotes + precommits)
    rig.restart()
    seen = set(before)
    net = rig.net()
    original = net.broadcast_vote

    def spy(vote, offline=()):
        seen.add((vote.height, vote.round, vote.kind, vote.validator, vote.block_hash))
        original(vote, offline)

    net.broadcast_vote = spy
    for _ in range(3):
        net.step(max_rounds=ROUNDS)
    slots = {}
    for height, round_, kind, validator, block_hash in seen:
        slots.setdefault((height, round_, kind, validator), set()).add(block_hash)
    assert all(len(hashes) == 1 for hashes in slots.values())     # one vote per step, ever
    assert all(not n.evidence for n in rig.nodes)
    assert all(not n.chain.state.get(k.address).jailed for n in rig.nodes for k in rig.keys)
    assert len({n.chain.tip_hash for n in rig.nodes}) == 1 and rig.nodes[0].chain.height == 3


def test_a_damaged_or_missing_block_file_keeps_the_validator_locked(tmp_path):
    rig = Rig(tmp_path)
    proposal, _, _ = run_round(rig, 0, precommits_reach=(0, 1, 2))
    with open(rig.paths[0] + ".block", "r+b") as f:                # one validator's file is damaged
        f.seek(40)
        f.write(b"\xff" * 16)
    os.remove(rig.paths[1] + ".block")                            # another one lost it
    rig.restart()
    for i in (0, 1):                                              # still locked: that is the safe side
        node = rig.nodes[i]
        assert node.locked_hash == proposal.block.hash and node.valid_block is None
    # they refuse any other block ...
    outsider = rig.nodes[3]
    other = Node(rig.genesis, outsider.kp, MemoryStore()).chain.build_block(
        [], [], outsider.address, NOW + 9_000)
    assert other.hash != proposal.block.hash
    # ... and the validator that kept its block proposes it again when its turn comes
    net = rig.net()
    block, _ = net.step(max_rounds=ROUNDS)
    assert block.hash == proposal.block.hash
    assert all(not n.evidence for n in rig.nodes)


def write_block_file(path, height, round_, block, votes):
    w = Writer().u64(height).u32(round_).var(block.encode()).u32(len(votes))
    for vote in votes:
        w.raw(vote.encode())
    with open(path + ".block", "wb") as f:
        f.write(w.done())


def test_a_block_file_that_does_not_match_the_lock_is_ignored(tmp_path):
    rig = Rig(tmp_path)
    proposal, prevotes, _ = run_round(rig, 0, precommits_reach=(0, 1, 2))
    locked = proposal.block
    polka = [v for v in prevotes if v.block_hash == locked.hash]
    other = Node(rig.genesis, rig.keys[3], MemoryStore()).chain.build_block(
        [], [], rig.keys[3].address, NOW + 9_000)
    assert other.hash != locked.hash
    write_block_file(rig.paths[0], 1, 0, other, polka)            # another block than the lock
    write_block_file(rig.paths[1], 1, 0, locked, polka[:2])       # too few votes to justify it
    rig.restart()
    for i in (0, 1):
        assert rig.nodes[i].locked_hash == locked.hash and rig.nodes[i].valid_block is None
    assert rig.nodes[2].valid_block.hash == locked.hash           # the intact one
    for bad in ((2, 0), (1, 1)):                                  # wrong height, wrong round
        write_block_file(rig.paths[2], bad[0], bad[1], locked, polka)
        rig.restart(2)
        assert rig.nodes[2].locked_hash == locked.hash and rig.nodes[2].valid_block is None
    write_block_file(rig.paths[2], 1, 0, locked, polka)
    rig.restart(2)
    block, _ = rig.net().step(max_rounds=ROUNDS)
    assert block.hash == locked.hash and all(not n.evidence for n in rig.nodes)


def test_whole_network_restarts_in_the_middle_of_a_round(tmp_path):
    """Two validators stop; the two left vote in a round that cannot end; then they
    stop too and everything starts again from disk. The chain must go on."""
    async def scenario():
        genesis, vkeys, _ = make_genesis()
        homes = [str(tmp_path / f"node{i}") for i in range(4)]
        nodes = await launch(genesis, vkeys, homes)
        try:
            await wait_until(lambda: min(heights(nodes)) >= 2)
            await nodes[0].stop()
            await nodes[1].stop()
            alive = nodes[2:]

            def both_voted():
                return all(any(h == s.node.chain.height + 1 and kind in (PREVOTE, PRECOMMIT)
                               for h, _, kind in s.node.signed) for s in alive)

            await wait_until(both_voted)
            frozen = max(heights(nodes))
            for s in alive:
                await s.stop()
            nodes[:] = await launch(genesis, vkeys, homes)
            await wait_until(lambda: min(heights(nodes)) >= frozen + 3, timeout=30)
            assert same_chain(nodes)
            for s in nodes:                                       # and nobody was punished for it
                assert not any(s.node.chain.state.committed(k.address).jailed for k in vkeys)
        finally:
            for s in nodes:
                await s.stop()

    asyncio.run(scenario())


def test_network_restarts_again_and_again(tmp_path):
    async def scenario():
        genesis, vkeys, _ = make_genesis()
        homes = [str(tmp_path / f"node{i}") for i in range(4)]
        nodes = await launch(genesis, vkeys, homes)
        try:
            for cycle in range(4):
                top = max(heights(nodes))
                await wait_until(lambda: min(heights(nodes)) >= top + 2, timeout=30)
                order = [(cycle + i) % 4 for i in range(4)]        # stop them one after another
                for i in order:
                    await nodes[i].stop()
                    await asyncio.sleep(0.15 * (cycle + 1))        # at different moments of a round
                nodes[:] = await launch(genesis, vkeys, homes)
            top = max(heights(nodes))
            await wait_until(lambda: min(heights(nodes)) >= top + 3, timeout=30)
            assert same_chain(nodes)
            assert not any(nodes[0].node.chain.state.committed(k.address).jailed for k in vkeys)
        finally:
            for s in nodes:
                await s.stop()

    asyncio.run(scenario())
