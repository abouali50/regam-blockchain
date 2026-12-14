"""The disk refuses to keep what a validator signs: then nothing leaves the validator.

A vote or a proposal is recorded on disk before it leaves, so that a restart cannot
make the validator sign something else for the same step. These tests take the disk
away (the folder of the signing files is not there) and give it back.

Before the correction of 14 December 2026, the first request failed with an error and
the second one handed the vote over, though nothing was on disk.

A second correction, the same day: when the disk came back, nobody asked the validator
again for the vote of the step it was in. A round that needed that vote waited for it
forever, until the node was restarted. Now the round driver asks again at every period
(`ConsensusDriver.retry`), for what the validator had decided and nothing else.
"""
import asyncio
import json
import os

from regam import Node
from regam.block import NIL, PRECOMMIT, PREVOTE, PROPOSAL, Vote
from regam.codec import Reader
from regam.driver import S_PRECOMMIT, S_PREVOTE, S_PROPOSE, ConsensusDriver, Timing
from regam.p2p import MSG_PROPOSAL, MSG_VOTE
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


# ------------------------------------------------------------ the vote that is owed
def test_what_a_validator_owes_is_what_it_decided_and_nothing_else(tmp_path):
    rig = Rig(tmp_path)
    node = rig.nodes[0]
    r = round_of(rig, node, mine=False)
    assert node.owed(r, PREVOTE) is None and not node.signed            # it decided nothing: asking decides nothing
    folder = take_the_disk_away(rig, tmp_path)
    proposal = rig.proposer(r).propose(r, NOW)
    assert node.on_proposal(proposal, NOW) is None                      # decided for the block; the disk refuses
    assert node.owed(r, PREVOTE) is None and node.storage_error         # still refused: still nothing
    assert node.owed(r, PRECOMMIT) is None and (1, r, PRECOMMIT) not in node.signed
    assert not folder.exists()

    folder.mkdir()                                                      # the disk is back
    vote = node.owed(r, PREVOTE)
    # the vote it had decided, for the block, written first
    assert (vote.height, vote.round, vote.kind, vote.block_hash) == (1, r, PREVOTE, proposal.block.hash)
    assert on_disk(rig.paths[0]) == {(1, r, PREVOTE): proposal.block.hash.hex()} and node.storage_error is None
    assert node.owed(r, PREVOTE) == vote                                # asked again: the very same vote
    assert node.owed(r, PRECOMMIT) is None and node.owed(r + 1, PREVOTE) is None
    assert set(node.signed) == {(1, r, PREVOTE)}
    assert Rig.boot(rig, 0).owed(r, PREVOTE).block_hash == proposal.block.hash   # and after a restart


SLOW = Timing(block_interval=1.0, propose=2.0, prevote=1.0, precommit=1.0, gossip=1.0)


class Stage:
    """One validator of a rig behind a real round driver. Its delays never ring by
    themselves here (the test never lets the clock run): the test rings them, and plays
    the three other validators by hand."""

    def __init__(self, rig, tmp_path):
        self.rig, self.tmp_path = rig, tmp_path
        self.i = next(i for i, n in enumerate(rig.nodes) if n is not rig.proposer(0))
        self.node = rig.nodes[self.i]
        self.others = [n for n in rig.nodes if n is not self.node]
        self.sent = []
        self.driver = ConsensusDriver(self.node, lambda mtype, payload: self.sent.append((mtype, payload)), SLOW)
        self.driver.start()

    def votes(self):
        """(round, kind, block hash) of every vote the driver sent, in order."""
        out = []
        for mtype, payload in self.sent:
            if mtype == MSG_VOTE:
                vote = Vote.read(Reader(payload))
                assert vote.validator == self.node.address
                out.append((vote.round, vote.kind, vote.block_hash))
        return out

    def disk_away(self):
        self.folder = take_the_disk_away(self.rig, self.tmp_path, self.i)

    def disk_back(self):
        self.folder.mkdir()

    def path(self):
        return self.rig.paths[self.i]


def staged(scene):
    """Run `scene(stage)` inside a loop that never turns: no delay rings by itself."""
    def test(tmp_path):
        async def run():
            scene(Stage(Rig(tmp_path), tmp_path), tmp_path)
        asyncio.run(run())
    test.__name__, test.__doc__ = scene.__name__, scene.__doc__
    return test


@staged
def test_the_vote_for_a_block_leaves_when_the_disk_is_back(stage, tmp_path):
    d, node = stage.driver, stage.node
    stage.disk_away()
    proposal = stage.rig.proposer(0).propose(0, NOW)
    assert d.on_proposal(proposal) and d.step == S_PREVOTE          # it decided; nothing left
    assert stage.votes() == [] and node.storage_error
    d.retry()
    d.retry()
    assert stage.votes() == [] and not stage.folder.exists()        # the disk still refuses

    stage.disk_back()
    d.retry()
    assert stage.votes() == [(0, PREVOTE, proposal.block.hash)]     # the vote it had decided
    assert on_disk(stage.path())[(1, 0, PREVOTE)] == proposal.block.hash.hex()
    d.retry()
    d.retry()
    assert len(stage.votes()) == 1                                  # given once
    # the round goes on as if nothing had happened: quorum, lock, commitment, final block
    for other in stage.others:
        assert d.on_vote(other.on_proposal(proposal, NOW))
    assert stage.votes()[-1] == (0, PRECOMMIT, proposal.block.hash) and d.step == S_PRECOMMIT
    polka = list(d.prevotes[0].values())
    for other in stage.others[:2]:
        d.on_vote(other.on_polka(proposal.block, 0, polka))
    assert node.chain.height == 1 and d.height == 2


@staged
def test_the_vote_for_no_block_leaves_when_the_disk_is_back(stage, tmp_path):
    d = stage.driver
    stage.disk_away()
    d._timeout_propose(1, 0)                                        # no proposal came
    assert d.step == S_PREVOTE and stage.votes() == []
    stage.disk_back()
    d.retry()
    assert stage.votes() == [(0, PREVOTE, NIL)]
    # the others voted for no block too: a quorum, and its commitment for no block
    for other in stage.others[:2]:
        d.on_vote(other.sign_nil(0, PREVOTE))
    assert stage.votes() == [(0, PREVOTE, NIL), (0, PRECOMMIT, NIL)] and d.step == S_PRECOMMIT


@staged
def test_the_commitment_for_no_block_leaves_when_the_disk_is_back(stage, tmp_path):
    d = stage.driver
    d._timeout_propose(1, 0)
    assert stage.votes() == [(0, PREVOTE, NIL)]
    stage.disk_away()
    for other in stage.others[:2]:
        d.on_vote(other.sign_nil(0, PREVOTE))                       # the quorum comes while the disk refuses
    assert d.step == S_PRECOMMIT and len(stage.votes()) == 1
    d.retry()
    assert len(stage.votes()) == 1
    stage.disk_back()
    d.retry()
    assert stage.votes() == [(0, PREVOTE, NIL), (0, PRECOMMIT, NIL)]
    d.retry()
    assert len(stage.votes()) == 2


@staged
def test_the_commitment_for_a_block_leaves_when_the_block_can_be_kept(stage, tmp_path):
    """The signing state can be written, the block the validator attaches to cannot:
    its vote left, its commitment did not. It is asked again for the lock itself."""
    d, node = stage.driver, stage.node
    proposal = stage.rig.proposer(0).propose(0, NOW)
    assert d.on_proposal(proposal) and stage.votes() == [(0, PREVOTE, proposal.block.hash)]
    in_the_way = stage.path() + ".block"
    os.makedirs(os.path.join(in_the_way, "plein"))                  # a folder sits where the block must go
    for other in stage.others:
        d.on_vote(other.on_proposal(proposal, NOW))
    assert d.step == S_PRECOMMIT and len(stage.votes()) == 1 and node.storage_error
    assert (1, 0, PRECOMMIT) not in node.signed                     # it decided no commitment yet
    assert d._polka is not None                                     # the driver keeps what to ask again
    d.retry()
    assert len(stage.votes()) == 1 and d._polka is not None

    os.rmdir(os.path.join(in_the_way, "plein"))
    os.rmdir(in_the_way)
    d.retry()
    assert stage.votes()[-1] == (0, PRECOMMIT, proposal.block.hash) and len(stage.votes()) == 2
    assert os.path.isfile(in_the_way) and on_disk(stage.path())[(1, 0, PRECOMMIT)] == proposal.block.hash.hex()
    assert node.locked_hash == proposal.block.hash and d._polka is None
    d.retry()
    assert len(stage.votes()) == 2
    polka = list(d.prevotes[0].values())
    for other in stage.others[:2]:
        d.on_vote(other.on_polka(proposal.block, 0, polka))
    assert node.chain.height == 1


@staged
def test_what_was_owed_in_a_round_is_not_given_in_the_next(stage, tmp_path):
    d, node = stage.driver, stage.node
    stage.disk_away()
    proposal = stage.rig.proposer(0).propose(0, NOW)
    assert d.on_proposal(proposal) and stage.votes() == []
    # the others give up on that round; two of them are already in the next one
    for other in stage.others[:2]:
        d.on_vote(other.sign_nil(1, PREVOTE))
    assert d.round == 1 and d.step == S_PROPOSE
    stage.disk_back()
    d.retry()
    assert stage.votes() == []                                      # nothing is asked for the round it left
    d._timeout_propose(1, 1)
    # the new round is voted as usual (with the two votes already there: a quorum for no block)
    assert stage.votes() == [(1, PREVOTE, NIL), (1, PRECOMMIT, NIL)]
    assert node.signed[(1, 0, PREVOTE)] == proposal.block.hash      # what it decided then still binds it
    assert node.owed(0, PREVOTE).block_hash == proposal.block.hash


@staged
def test_a_lock_that_was_owed_in_a_round_is_not_asked_for_in_the_next(stage, tmp_path):
    d, node = stage.driver, stage.node
    proposal = stage.rig.proposer(0).propose(0, NOW)
    assert d.on_proposal(proposal)
    in_the_way = stage.path() + ".block"
    os.makedirs(os.path.join(in_the_way, "plein"))
    for other in stage.others:
        d.on_vote(other.on_proposal(proposal, NOW))
    assert d.step == S_PRECOMMIT and d._polka is not None and len(stage.votes()) == 1
    for other in stage.others[:2]:
        d.on_vote(other.sign_nil(1, PREVOTE))                       # the others are in the next round
    assert d.round == 1 and d._polka is None                        # the round is left: nothing is kept to ask
    os.rmdir(os.path.join(in_the_way, "plein"))
    os.rmdir(in_the_way)
    d.retry()
    assert len(stage.votes()) == 1 and (1, 0, PRECOMMIT) not in node.signed
    assert node.locked_hash == proposal.block.hash and node.locked_round == 0   # it stays attached to that block


@staged
def test_asking_again_never_makes_a_vote(stage, tmp_path):
    d, node = stage.driver, stage.node
    d.retry()
    assert d.step == S_PROPOSE and stage.votes() == [] and not node.signed   # nothing asked before its turn to vote
    proposal = stage.rig.proposer(0).propose(0, NOW)
    assert d.on_proposal(proposal)
    assert stage.votes() == [(0, PREVOTE, proposal.block.hash)]
    for _ in range(3):
        d.retry()
    assert len(stage.votes()) == 1 and set(node.signed) == {(1, 0, PREVOTE)}  # its vote left: nothing more
    assert not [m for m, _ in stage.sent if m == MSG_PROPOSAL]
    # a node without a key owes nothing
    for other in stage.others:
        d.on_vote(other.on_proposal(proposal, NOW))
    assert stage.votes()[-1] == (0, PRECOMMIT, proposal.block.hash) and d._polka is None
    for _ in range(3):
        d.retry()
    assert len(stage.votes()) == 2                                  # its commitment left: nothing more
    # a node without a key owes nothing, whatever it sees
    heard = []
    follower = ConsensusDriver(Node(stage.rig.genesis), lambda *message: heard.append(message), SLOW)
    follower.start()
    assert follower.on_proposal(proposal)
    for other in stage.others:
        follower.on_vote(other.on_proposal(proposal, NOW))
    assert follower.step == S_PRECOMMIT and follower._polka is None
    follower.retry()
    assert heard == []


@staged
def test_a_vote_given_before_a_restart_is_not_sent_before_its_step(stage, tmp_path):
    # It voted, then stopped. Back at the same round, its driver has not reached the vote yet:
    # nothing is "owed". When the step comes, the vote it gives is the one it gave.
    node = stage.node
    proposal = stage.rig.proposer(0).propose(0, NOW)
    assert node.on_proposal(proposal, NOW).block_hash == proposal.block.hash
    stage.rig.restart(stage.i)
    heard = []
    d = ConsensusDriver(stage.rig.nodes[stage.i], lambda *message: heard.append(message), SLOW)
    d.start()
    d.retry()
    assert d.step == S_PROPOSE and heard == []
    d._timeout_propose(1, 0)                                        # no proposal this time
    assert [Vote.read(Reader(payload)).block_hash for _, payload in heard] == [proposal.block.hash]


def test_a_chain_that_needs_its_vote_starts_again_when_the_disk_is_back(tmp_path):
    """Four seats, three validators awake: every vote is needed. The disk of one refuses
    for a while. The chain waits, and starts again by itself when the disk is back: before
    this correction it waited until that node was restarted."""
    async def scenario(only_the_block):
        genesis, vkeys, _ = make_genesis()
        services = []
        for i, key in enumerate(vkeys[:3]):
            home = tmp_path / f"{only_the_block}-node{i}"
            home.mkdir()
            services.append(NodeService(genesis, key, home=str(home), timing=FAST))
        sick = services[0]
        good = sick.node.sign_state_path
        try:
            for i, svc in enumerate(services):
                await svc.start()
                for other in services[:i]:
                    svc.p2p.add_peer("127.0.0.1", other.p2p.port)
            await wait_until(lambda: min(heights(services)) >= 8, timeout=60)
            if only_the_block:
                os.mkdir(good + ".block.tmp")     # a folder sits where the block it attaches to is written
            else:
                sick.node.sign_state_path = str(tmp_path / "disque-absent" / "sign_state.json")
            await wait_until(lambda: sick.node.storage_error is not None, timeout=20)
            await asyncio.sleep(1.0)
            stopped = max(heights(services))
            await asyncio.sleep(1.0)
            assert max(heights(services)) == stopped, "un bloc est final sans la voix qui manquait"
            if only_the_block:
                os.rmdir(good + ".block.tmp")
            else:
                sick.node.sign_state_path = good
            await wait_until(lambda: min(heights(services)) >= stopped + 10, timeout=30)
            assert sick.node.storage_error is None
            for svc in services:                                    # and nobody saw it sign twice
                assert sick.node.address not in svc.node.evidence
        finally:
            for svc in services:
                await svc.stop()

    asyncio.run(scenario(False))
    asyncio.run(scenario(True))
