"""A committee member that stops voting is put aside, without a fine (white paper, chapter 10).

Every block carries the votes that finalized its parent, so the chain itself
records who voted. Missing too many blocks in a row costs the seat, not the deposit.
"""
from dataclasses import replace

import pytest

from regam import UNIT, Blockchain, KeyPair, LocalNetwork, Params
from regam.block import PRECOMMIT, Block, Commit
from regam.chain import BlockError
from regam.consensus import make_vote

P = Params(epoch_blocks=10, committee_min=3, max_missed_votes=4, exclusion_epochs=2,
           exclusion_epochs_max=6, max_block_txs=100, puzzle_log_n=4, puzzle_r=1, puzzle_bits=2)
DEPOSIT = 10 * P.min_deposit


def make_net(n=4, deposit=DEPOSIT, params=P):
    net, keys, genesis = LocalNetwork.create([deposit] * n, {}, params, liquid=10 * UNIT)
    return net, keys, genesis


def steps(net, count, offline=()):
    for _ in range(count):
        block, _ = net.step(offline=offline, max_rounds=40)
    return block


def missed(chain, address):
    state = chain.state
    return state.committee_missed[state.committee.index(address)]


def test_a_block_carries_the_votes_that_finalized_its_parent():
    net, keys, genesis = make_net()
    first, commit1 = net.step()
    second, commit2 = net.step()
    third, commit3 = net.step()
    assert first.votes == () and set(second.votes) == set(commit1.votes)
    assert {v.validator for v in second.votes} == {k.address for k in keys}
    assert second.header.votes_root == Block.votes_root(second.votes)
    assert Block.decode(second.encode()) == second

    fresh = Blockchain(genesis)

    def carrying(block, votes):
        return replace(block, votes=tuple(votes),
                       header=replace(block.header, votes_root=Block.votes_root(votes)))

    with pytest.raises(BlockError, match="first block"):
        fresh.execute_pending(carrying(first, second.votes[:1]))
    fresh.commit_block(first, commit1)
    with pytest.raises(BlockError, match="votes root"):
        fresh.execute_pending(replace(second, votes=second.votes[:3]))
    with pytest.raises(BlockError, match="finalized its parent"):
        fresh.execute_pending(carrying(second, second.votes[:2]))       # not a certificate
    with pytest.raises(BlockError, match="finalized its parent"):
        fresh.execute_pending(carrying(second, ()))
    with pytest.raises(BlockError, match="invalid vote"):
        fresh.execute_pending(carrying(second, second.votes + second.votes[:1]))   # one twice
    stranger = make_vote(KeyPair.generate(), P.chain_id, 0, 1, commit1.round, PRECOMMIT,
                         first.hash)
    with pytest.raises(BlockError, match="invalid vote"):
        fresh.execute_pending(carrying(second, second.votes[:3] + (stranger,)))
    by = {k.address: k for k in keys}
    signer = by[second.votes[0].validator]
    for wrong in (make_vote(signer, P.chain_id, 0, 1, commit1.round + 1, PRECOMMIT, first.hash),
                  make_vote(signer, P.chain_id, 0, 1, commit1.round, PRECOMMIT, second.hash),
                  replace(second.votes[0], signature=bytes(64))):
        with pytest.raises(BlockError, match="invalid vote"):
            fresh.execute_pending(carrying(second, (wrong,) + second.votes[1:]))
    fresh.commit_block(second, commit2)
    # leaving a voter out is not a forgery, but the block then records an absence:
    # it is another block, with another state, than the one that was voted
    with pytest.raises(BlockError, match="state root"):
        fresh.execute_pending(carrying(third, third.votes[:3]))
    fresh.commit_block(third, commit3)
    assert fresh.state.root() == net.nodes[0].chain.state.root()


def test_a_silent_member_leaves_the_committee_keeps_its_deposit_and_comes_back():
    net, keys, _ = make_net()
    chain, silent = net.nodes[0].chain, net.nodes[3]
    address, down = silent.address, {silent}
    assert net.mine(offline=down) == 3
    # it votes on none of the blocks; from block 3 on, each block records one more absence
    steps(net, 5, offline=down)
    assert address in chain.validators and missed(chain, address) == 3
    steps(net, 1, offline=down)
    assert address not in chain.validators and len(chain.validators) == 3
    account = chain.state.get(address)
    assert account.stake == DEPOSIT and not account.jailed          # no fine
    assert (account.strikes, account.barred_until) == (1, 2)        # out until epoch 2
    assert chain.state.excluded_votes == 10 and chain.state.check_supply()
    # the three others carry on, and form the committee of the next epoch
    steps(net, 5, offline=down)
    assert chain.height == 11 and len(chain.validators) == 3
    # back online, it mines its ticket but may not sit before epoch 2
    assert net.mine() == 4
    steps(net, 9)
    assert chain.height == 20 and address not in chain.validators
    steps(net, 1)
    assert address in chain.validators and len(chain.validators) == 4
    # a second time costs twice as long, a third time no more than the cap
    assert net.mine() == 4
    steps(net, 5, offline=down)
    account = chain.state.get(address)
    assert address not in chain.validators
    assert (account.strikes, account.barred_until) == (2, 2 + 4)
    state = chain.state
    state.snapshot()
    state.mut(address).barred_until = 0
    state.epoch, state.excluded_votes = 9, 0
    for height in range(3, 8):
        state.note_votes(92 + height, {k.address for k in keys[:3]})
    assert (state.get(address).strikes, state.get(address).barred_until) == (3, 9 + 6)
    state.revert()
    assert chain.state.get(address).strikes == 2


def test_absences_only_count_in_a_row():
    net, keys, _ = make_net()
    chain, silent = net.nodes[0].chain, net.nodes[3]
    address, down = silent.address, {silent}
    steps(net, 1)
    steps(net, 3, offline=down)       # blocks 2-4 without its vote
    steps(net, 1)                     # block 5 records the third absence
    assert missed(chain, address) == 3
    steps(net, 1)                     # block 6 records its vote on block 5: back to zero
    assert missed(chain, address) == 0
    steps(net, 3, offline=down)
    steps(net, 1)
    assert missed(chain, address) == 3 and address in chain.validators
    assert chain.state.get(address).strikes == 0


def test_a_late_vote_is_carried_by_the_next_block():
    net, keys, _ = make_net()
    steps(net, 2)
    chain = net.nodes[0].chain
    late = chain.tip_votes.pop(keys[3].address)        # as if it had not arrived in time
    without = chain.build_block([], [], keys[0].address, 0)
    chain.drop_pending()
    assert keys[3].address not in {v.validator for v in without.votes}
    assert not chain.add_tip_vote(replace(late, round=late.round + 1))
    assert not chain.add_tip_vote(replace(late, signature=bytes(64)))
    assert chain.add_tip_vote(late) and not chain.add_tip_vote(late)
    block = chain.build_block([], [], keys[0].address, 0)
    chain.drop_pending()
    assert {v.validator for v in block.votes} == {k.address for k in keys}
    net.nodes[1].chain.execute_pending(block)          # the others accept it
    net.nodes[1].chain.drop_pending()


def test_a_certificate_of_another_round_is_accepted():
    # two nodes may have finalized the same block in two different rounds: the votes a
    # block carries are checked for what they are, not against the local certificate
    net, keys, genesis = make_net()
    first, commit1 = net.step()
    second, commit2 = net.step()
    third, commit3 = net.step()
    later = tuple(make_vote(k, P.chain_id, 0, 1, commit1.round + 1, PRECOMMIT, first.hash)
                  for k in keys[:3])
    other = Blockchain(genesis)
    other.commit_block(first, Commit(1, commit1.round + 1, first.hash, later))
    assert other.tip_round == commit1.round + 1
    other.commit_block(second, commit2)          # carries the votes of the earlier round
    other.commit_block(third, commit3)
    assert other.state.root() == net.nodes[0].chain.state.root()
    # but the votes of one block are all of the same round
    mixed = (later[0],) + tuple(v for v in second.votes if v.validator != later[0].validator)
    fresh = Blockchain(genesis)
    fresh.commit_block(first, commit1)
    with pytest.raises(BlockError, match="invalid vote"):
        fresh.execute_pending(replace(second, votes=mixed, header=replace(
            second.header, votes_root=Block.votes_root(mixed))))


def test_never_more_than_a_third_of_the_votes_is_put_aside_in_an_epoch():
    params = replace(P, max_missed_votes=2)
    net, keys, _ = make_net(n=7, deposit=params.min_deposit, params=params)   # one vote each
    chain = net.nodes[0].chain
    first, second, third = net.nodes[4], net.nodes[5], net.nodes[6]
    steps(net, 4, offline={first, second})
    assert len(chain.validators) == 5 and chain.state.excluded_votes == 2
    # a third member falls silent: putting it aside too would remove 3 votes out of 7
    steps(net, 4, offline={first, second, third})
    assert third.address in chain.validators and chain.state.excluded_votes == 2
    assert chain.state.get(third.address).strikes == 0
