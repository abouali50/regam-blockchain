"""Shards: several chains sharing one currency.

A transfer to an account of another shard is debited on the sender's shard, then
credited on the recipient's shard from a numbered receipt with a proof. These
tests check that no coin is created, lost or credited twice on the way, and that
nothing signed for one shard is valid on another.
"""
import base64
import json
import os
import random
import subprocess
import sys
import zlib
from dataclasses import replace

import pytest

from regam import (UNIT, BlockError, Genesis, GenesisFormatError, KeyPair, Params, TxError,
                   shard_of, stake, transfer)
from regam.block import NIL, PRECOMMIT, PREVOTE, Block, Commit, Evidence, Vote
from regam.codec import Reader
from regam.config import CHAIN_FORMAT, block_reward
from regam.consensus import ConsensusError, is_equivocation, make_vote, tally
from regam.crypto import EMPTY_ROOT, h
from regam.executor import apply_waves, schedule_waves
from regam.mempool import MempoolError
from regam.multishard import Beacon, ShardedNetwork, keys_on_shard, run_load
from regam.service import NodeService
from regam.shard import Inbound, Receipt, prove_all, receipt_root
from regam.state import apply_tx

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
P = Params(committee_min=3, epoch_blocks=12, puzzle_log_n=10, puzzle_bits=3)
FEE = P.base_fee * P.max_fee_multiplier
CID = P.chain_id


def network(shards=3, funded=(), params=P, validators=3, liquid=0):
    return ShardedNetwork.create(shards, validators, {k.address: 1_000 * UNIT for k in funded},
                                 params, liquid=liquid)


def on(shard, shards=3, count=1):
    keys = keys_on_shard(shard, count, shards)
    return keys[0] if count == 1 else keys


def all_true(audit):
    return all(audit[k] for k in ("supply_conserved", "receipts_exact", "shards_balanced",
                                  "nodes_agree"))


def forged_block(chain, inbound):
    """A block of `chain`'s next height that carries `inbound`, with consistent roots,
    as a dishonest proposer would build it."""
    honest = chain.build_block([], [], sorted(chain.validators)[0], 0)
    chain.drop_pending()
    header = replace(honest.header, inbound_root=Block.inbound_root(inbound))
    return replace(honest, header=header, inbound=tuple(inbound))


# ------------------------------------------------------------------ building blocks

def test_every_address_has_exactly_one_home_shard():
    addresses = [h(b"regam/test", i.to_bytes(4, "big"))[:20] for i in range(4_000)]
    assert all(shard_of(a, 1) == 0 for a in addresses)            # a single chain: one shard
    counts = [0] * 4
    for a in addresses:
        assert shard_of(a, 4) == shard_of(a, 4)                   # always the same answer
        counts[shard_of(a, 4)] += 1
    assert min(counts) > 850 and max(counts) < 1150               # accounts spread evenly


def test_receipt_proof_holds_only_for_the_real_receipt():
    a, b = KeyPair.generate().address, KeyPair.generate().address
    receipts = [Receipt(0, 1, seq, a, b, (seq + 1) * UNIT) for seq in range(7)]
    root = receipt_root(receipts)
    proven = prove_all(receipts, 42)
    assert len(proven) == 7 and all(p.source_height == 42 and p.verify(root) for p in proven)
    again = Inbound.decode(proven[3].encode())
    assert again == proven[3] and again.verify(root)
    for change in ({"amount": 5 * UNIT}, {"seq": 9}, {"recipient": a}, {"dest": 2}, {"source": 2}):
        forged = Inbound(replace(proven[3].receipt, **change), 42, proven[3].proof)
        assert not forged.verify(root)
    assert not proven[3].verify(receipt_root(receipts[:6]))        # another block's root
    assert receipt_root([]) == EMPTY_ROOT and prove_all([], 1) == []
    with pytest.raises(ValueError):
        Inbound.decode(proven[3].encode() + b"\x00")


def test_blocks_and_votes_keep_their_shard_through_encoding():
    alice, bob = on(0), on(2)
    net = network(funded=[alice])
    net.submit(transfer(alice, bob.address, 5 * UNIT, 0, FEE, CID))
    net.step()
    block, commit = net.step()[2]
    assert block.header.shard_id == 2 and len(block.inbound) == 1
    again = Block.decode(block.encode())
    assert again.hash == block.hash and again.inbound == block.inbound
    vote = commit.votes[0]
    assert vote.shard_id == 2
    assert Vote.read(Reader(vote.encode())) == vote


# ------------------------------------------------------------------------- genesis

def test_one_genesis_gives_each_shard_its_own_accounts():
    alice, bob = on(0), on(2)
    net = network(funded=[alice, bob])
    chains = [net.chain(s) for s in range(3)]
    assert len({c.genesis_hash for c in chains}) == 3              # three distinct chains
    assert [c.shard_id for c in chains] == [0, 1, 2]
    assert chains[0].state.get(alice.address).balance == 1_000 * UNIT
    assert chains[1].state.get(alice.address).balance == 0         # she only exists at home
    assert chains[2].state.get(bob.address).balance == 1_000 * UNIT
    for s, chain in enumerate(chains):
        assert len(chain.validators) == 3
        assert all(shard_of(v, 3) == s for v in chain.validators)
    founded = 2_000 * UNIT + 9 * P.min_deposit
    assert sum(c.state.total_supply for c in chains) == founded == net.audit()["founded"]
    again = Genesis.from_json(net.genesis.to_json())
    assert again.params.shard_count == 3
    for s, chain in enumerate(chains):
        assert again.header(again.build_state(s)).hash == chain.genesis_hash
    with pytest.raises(ValueError):
        net.genesis.build_state(3)                                 # no such shard
    for bad in ({"shard_count": 0}, {"shard_count": 5_000}, {"max_block_inbound": 0}):
        with pytest.raises(ValueError):
            Genesis(replace(net.params, **bad), 0, {}, net.genesis.validators).build_state(0)
    # the cap on the genesis distribution covers the whole network, not one shard
    rich = {k.address: 150_000_000 * UNIT for k in (on(0), on(1), on(2))}
    with pytest.raises(ValueError, match="mining reserve"):
        Genesis(net.params, 0, rich, net.genesis.validators).build_state(0)


def test_genesis_from_another_version_is_refused_clearly():
    net = network(shards=2)
    data = json.loads(net.genesis.to_json())
    assert data["format"] == CHAIN_FORMAT
    del data["format"]                                             # as written by version 0.5
    with pytest.raises(GenesisFormatError, match="another version") as older:
        Genesis.from_json(json.dumps(data))
    data["format"] = CHAIN_FORMAT + 1
    with pytest.raises(GenesisFormatError) as newer:
        Genesis.from_json(json.dumps(data))
    assert not older.value.newer and newer.value.newer             # which side must update


# ------------------------------------------------------------ transfers between shards

def test_transfer_between_shards_is_debited_then_credited_once():
    alice, bob = on(0), on(2)
    net = network(funded=[alice])
    net.submit(transfer(alice, bob.address, 100 * UNIT, 0, FEE, CID))
    results = net.step()
    source = results[0][0]
    assert source.header.receipt_root != EMPTY_ROOT and len(source.txs) == 1
    assert results[2][0].header.receipt_root == EMPTY_ROOT
    assert net.account(alice.address).balance == 900 * UNIT - P.base_fee
    assert net.account(bob.address).balance == 0                   # not there yet
    assert net.in_flight() == 100 * UNIT
    st0 = net.chain(0).state
    assert st0.exported == 100 * UNIT and st0.outbox == (0, 0, 1)
    kept = [n.chain.outgoing for n in net.shards[0].nodes]         # proposer and voters alike
    assert kept[0] == kept[1] == kept[2] and list(kept[0]) == [source.header.height]
    assert all_true(net.audit())                                   # counted while on its way

    results = net.step()
    dest = results[2][0]
    assert len(dest.inbound) == 1 and dest.header.inbound_root != EMPTY_ROOT
    assert dest.inbound[0].receipt == Receipt(0, 2, 0, alice.address, bob.address, 100 * UNIT)
    assert net.account(bob.address).balance == 100 * UNIT
    st2 = net.chain(2).state
    assert st2.imported == 100 * UNIT and st2.inbox == (1, 0, 0) and net.in_flight() == 0
    for _ in range(3):                                             # nothing more ever arrives
        net.step()
    assert net.account(bob.address).balance == 100 * UNIT
    assert net.account(alice.address).balance == 900 * UNIT - P.base_fee
    assert all_true(net.audit())
    # bob can spend what he received, back to alice's shard
    net.submit(transfer(bob, alice.address, 40 * UNIT, 0, FEE, CID))
    assert net.settle() == 2
    assert net.account(alice.address).balance == 940 * UNIT - P.base_fee
    assert net.account(bob.address).balance == 60 * UNIT - P.base_fee
    assert all_true(net.audit())


def test_a_receipt_is_never_credited_twice():
    alice, bob = on(0), on(1)
    net = network(funded=[alice])
    net.submit(transfer(alice, bob.address, 100 * UNIT, 0, FEE, CID))
    height = net.step()[0][0].header.height
    proven = net.chain(0).outgoing_receipts(height)[0]
    net.step()
    assert net.account(bob.address).balance == 100 * UNIT
    for node in net.shards[1].nodes:
        assert node.submit_inbound(proven) is False                # known, already credited
    assert net.shards[1].nodes[0]._select_inbound() == []
    # a dishonest proposer puts it in a block anyway: every validator refuses the block
    chain = net.shards[1].nodes[1].chain
    block = forged_block(net.shards[1].nodes[0].chain, [proven])
    with pytest.raises(BlockError, match="out of order"):
        chain.execute_pending(block)
    # an honest proposer handed the same receipt simply leaves it out
    honest = net.shards[1].nodes[0].chain
    assert honest.build_block([], [], sorted(honest.validators)[0], 0, [proven]).inbound == ()
    honest.drop_pending()
    net.step()
    assert net.account(bob.address).balance == 100 * UNIT and all_true(net.audit())


def test_forged_receipts_are_refused():
    alice, bob, carol = on(0), on(1), on(2)
    net = network(funded=[alice])
    net.submit(transfer(alice, bob.address, 100 * UNIT, 0, FEE, CID))
    height = net.step_shard(0)[0].header.height                    # final, but not relayed
    proven = net.chain(0).outgoing_receipts(height)[0]
    node, chain = net.shards[1].nodes[0], net.shards[1].nodes[1].chain
    richer = Inbound(replace(proven.receipt, amount=1_000_000 * UNIT), height, proven.proof)
    renumbered = Inbound(replace(proven.receipt, seq=1), height, proven.proof)
    for bad in (richer, renumbered):
        with pytest.raises(BlockError, match="not in its source block"):
            node.submit_inbound(bad)
        with pytest.raises(BlockError, match="not in its source block"):
            chain.execute_pending(forged_block(node.chain, [bad]))
    # a block the beacon does not know as final proves nothing
    unknown = Inbound(proven.receipt, height + 50, proven.proof)
    with pytest.raises(BlockError, match="not known to be final"):
        node.submit_inbound(unknown)
    # a receipt for shard 2 cannot be cashed on shard 3, nor one "from" the shard itself
    with pytest.raises(BlockError, match="another shard"):
        net.shards[2].nodes[0].submit_inbound(proven)
    own = Inbound(Receipt(1, 1, 0, alice.address, bob.address, UNIT), height, ())
    with pytest.raises(BlockError, match="another shard"):
        node.submit_inbound(own)
    # a real proof, but the recipient was swapped for an account of the right shard
    stolen = Inbound(replace(proven.receipt, recipient=on(1).address), height, proven.proof)
    with pytest.raises(BlockError, match="not in its source block"):
        node.submit_inbound(stolen)
    # without any view of the other shards, nothing coming from them is accepted
    blind = type(chain)(net.genesis, shard_id=1)
    with pytest.raises(BlockError, match="not known to be final"):
        blind.check_inbound(proven)
    assert net.account(bob.address).balance == 0 and net.account(carol.address).balance == 0
    net.deliver([proven])                                          # the real one goes through
    net.step()
    assert net.account(bob.address).balance == 100 * UNIT and all_true(net.audit())


def test_receipts_are_credited_in_the_order_they_were_sent():
    alice, bob = on(0, 2), on(1, 2)
    net = network(shards=2, funded=[alice])
    for nonce in range(3):
        net.submit(transfer(alice, bob.address, (nonce + 1) * UNIT, nonce, FEE, CID))
    height = net.step_shard(0)[0].header.height
    proven = net.chain(0).outgoing_receipts(height)
    assert [p.receipt.seq for p in proven] == [0, 1, 2]
    net.deliver(proven[1:])                                        # number 0 is held back
    node = net.shards[1].nodes[0]
    assert node._select_inbound() == []
    assert net.step_shard(1)[0].inbound == ()
    assert net.account(bob.address).balance == 0
    with pytest.raises(BlockError, match="out of order"):          # forcing it: block refused
        net.shards[1].nodes[1].chain.execute_pending(forged_block(node.chain, proven[1:]))
    state = net.chain(1).state
    with pytest.raises(TxError, match="out of order"):
        state.credit_receipt(proven[1].receipt)
    net.deliver(proven[:1])
    block = net.step_shard(1)[0]
    assert [i.receipt.seq for i in block.inbound] == [0, 1, 2]
    assert net.account(bob.address).balance == 6 * UNIT and all_true(net.audit())


def test_receipts_beyond_a_block_s_room_wait_for_the_next_blocks():
    params = replace(P, max_block_inbound=5)
    senders, bob = on(0, 2, 12), on(1, 2)
    net = network(shards=2, funded=senders, params=params)
    for i, kp in enumerate(senders):
        net.submit(transfer(kp, bob.address, (i + 1) * UNIT, 0, FEE, CID))
    net.step()
    assert net.in_flight() == 78 * UNIT
    seen = []
    for expected in (5, 5, 2):
        block = net.step()[1][0]
        assert len(block.inbound) == expected
        seen += [i.receipt.seq for i in block.inbound]
        assert all_true(net.audit())
    assert seen == list(range(12))
    assert net.account(bob.address).balance == 78 * UNIT and net.in_flight() == 0
    # a block with more receipts than allowed is refused
    net.submit(transfer(senders[0], bob.address, UNIT, 1, FEE, CID))
    height = net.step_shard(0)[0].header.height
    one = net.chain(0).outgoing_receipts(height)[0]
    block = forged_block(net.shards[1].nodes[0].chain, [one] * 6)
    with pytest.raises(BlockError, match="too many receipts"):
        net.shards[1].nodes[1].chain.execute_pending(block)


def test_every_source_shard_gets_room_in_a_block():
    params = replace(P, max_block_inbound=4)
    a, b, target = on(0, 3, 6), on(1, 3, 2), on(2)
    net = network(funded=a + b, params=params)
    for kp in a + b:
        net.submit(transfer(kp, target.address, UNIT, 0, FEE, CID))
    net.step()
    block = net.step()[2][0]                    # 6 wait from shard 1, 2 from shard 2: room for 4
    assert sorted(i.receipt.source for i in block.inbound) == [0, 0, 1, 1]
    assert net.settle() >= 1
    assert net.account(target.address).balance == 8 * UNIT and all_true(net.audit())


def test_a_block_that_is_not_committed_leaves_no_receipt_behind():
    alice, bob = on(0, 2), on(1, 2)
    net = network(shards=2, funded=[alice])
    node = net.shards[0].nodes[0]
    chain, state = node.chain, node.chain.state
    root = state.root()
    node.submit_tx(transfer(alice, bob.address, 100 * UNIT, 0, FEE, CID))
    block = chain.build_block(node.mempool.select(chain.next_base_fee(), 100), [],
                              sorted(chain.validators)[0], 0)
    assert block.header.receipt_root != EMPTY_ROOT
    assert state.exported == 100 * UNIT and state.outbox == (0, 1) and len(state.receipts) == 1
    scalars = state.committed_scalars()                            # what is final is untouched
    assert scalars["exported"] == 0 and scalars["outbox"] == (0, 0)
    chain.drop_pending()
    assert state.exported == 0 and state.outbox == (0, 0) and state.receipts == []
    assert state.root() == root and chain.outgoing == {} and state.check_supply()
    # a block whose header lies about its receipts is refused
    block = chain.build_block(node.mempool.select(chain.next_base_fee(), 100), [],
                              sorted(chain.validators)[0], 0)
    chain.drop_pending()
    liar = replace(block, header=replace(block.header, receipt_root=EMPTY_ROOT))
    with pytest.raises(BlockError, match="receipt root"):
        net.shards[0].nodes[1].chain.execute_pending(liar)


# --------------------------------------------------- nothing crosses a shard by replay

def test_an_account_is_only_debited_on_its_own_shard():
    alice, bob = on(0), on(1)
    net = network(funded=[alice])
    tx = transfer(alice, bob.address, 10 * UNIT, 0, FEE, CID)
    for s in (1, 2):
        node = net.shards[s].nodes[0]
        with pytest.raises(MempoolError, match="another shard"):
            node.submit_tx(tx)
        with pytest.raises(TxError, match="another shard"):
            apply_tx(node.chain.state, tx, P.base_fee, 1)
        assert node.submit_many([tx]) == 0
    assert net.submit(tx) == 3                                     # its home shard takes it
    net.settle()
    # replaying the finalized transaction anywhere changes nothing
    for s in range(3):
        with pytest.raises(MempoolError):
            net.shards[s].nodes[0].submit_tx(tx)
    assert net.account(bob.address).balance == 10 * UNIT and all_true(net.audit())


def test_a_block_or_vote_of_one_shard_is_worthless_on_another():
    net = network(shards=2)
    (block0, commit0), (block1, _) = net.step()
    other = net.shards[1].nodes[0]
    fresh = type(other.chain)(net.genesis, shard_id=1, cross=net.beacon)
    with pytest.raises(BlockError):                                # shard 1's block on shard 2
        fresh.commit_block(block0, commit0)
    relabelled = replace(block0, header=replace(block0.header, shard_id=1))
    with pytest.raises(BlockError):
        fresh.commit_block(relabelled, commit0)
    assert not other.observe_vote(commit0.votes[0])
    # a block built on shard 2 but labelled "shard 1" is refused by shard 2's validators
    honest = other.chain.build_block([], [], sorted(other.chain.validators)[0], 0)
    other.chain.drop_pending()
    mislabelled = replace(honest, header=replace(honest.header, shard_id=0))
    net.shards[1].nodes[1].chain.execute_pending(honest)           # the honest one is fine
    with pytest.raises(BlockError, match="wrong chain"):
        net.shards[1].nodes[1].chain.execute_pending(mislabelled)

    # the same validator key sitting on two shards: its votes are not interchangeable
    kp = KeyPair.generate()
    validators, pubkeys = {kp.address: 1}, {kp.address: kp.public}
    nil0 = make_vote(kp, CID, 0, 7, 0, PREVOTE, NIL)
    assert tally([nil0], CID, 0, 7, 0, PREVOTE, NIL, validators, pubkeys) == 1
    assert tally([nil0], CID, 1, 7, 0, PREVOTE, NIL, validators, pubkeys) == 0
    moved = replace(nil0, shard_id=1)                              # signature no longer matches
    assert tally([moved], CID, 1, 7, 0, PREVOTE, NIL, validators, pubkeys) == 0
    # voting for different blocks on two shards at the same height is not a double vote
    a = make_vote(kp, CID, 0, 7, 0, PRECOMMIT, h(b"regam/test", b"A"))
    b = make_vote(kp, CID, 1, 7, 0, PRECOMMIT, h(b"regam/test", b"B"))
    assert not is_equivocation(Evidence(a, b))
    assert is_equivocation(Evidence(a, make_vote(kp, CID, 0, 7, 0, PRECOMMIT,
                                                 h(b"regam/test", b"B"))))


def test_double_vote_is_punished_on_the_shard_where_it_happened():
    net = network(shards=2)
    net.step()
    cheater = net.keys[1][0]
    height = net.chain(1).height + 1
    votes = [make_vote(cheater, CID, 1, height, 0, PREVOTE, h(b"regam/test", x))
             for x in (b"A", b"B")]
    for vote in votes:
        net.shards[1].broadcast_vote(vote)
        net.shards[0].broadcast_vote(vote)                         # shard 1 ignores them
    assert all(not n.evidence for n in net.shards[0].nodes)
    net.step()
    net.step()
    acc = net.account(cheater.address)
    assert acc.jailed and acc.stake == 0
    assert len(net.chain(1).validators) == 2 and len(net.chain(0).validators) == 3
    assert all_true(net.audit())                                   # the burn is accounted for


def test_the_beacon_only_records_blocks_with_a_finality_certificate():
    net = network(shards=2)
    chain = net.chain(0)
    validators, pubkeys = dict(chain.validators), dict(chain.pubkeys)
    block, commit = net.shards[0].step()
    beacon = Beacon()
    weak = Commit(commit.height, commit.round, commit.block_hash, commit.votes[:2])
    with pytest.raises(ConsensusError):                            # 2 seats of 3: no quorum
        beacon.record(block.header, weak, validators, pubkeys)
    with pytest.raises(ConsensusError):                            # certificate of another block
        beacon.record(replace(block.header, receipt_root=h(b"x")), commit, validators, pubkeys)
    assert beacon.receipt_root(0, 1) is None
    beacon.record(block.header, commit, validators, pubkeys)
    assert beacon.receipt_root(0, 1) == block.header.receipt_root
    assert beacon.receipt_root(1, 1) is None


# ---------------------------------------------------------------- the money as a whole

def test_no_coin_is_created_or_lost_across_shards():
    rng = random.Random(7)
    users = [kp for s in range(3) for kp in on(s, 3, 5)]
    net = network(funded=users)
    founded = net.audit()["founded"]
    nonces = {kp.address: 0 for kp in users}
    sent = 0
    for _ in range(8):
        for kp in rng.sample(users, 9):
            to = rng.choice([u for u in users if u is not kp]).address
            amount = rng.randrange(1, 20) * UNIT
            net.submit(transfer(kp, to, amount, nonces[kp.address], FEE, CID))
            nonces[kp.address] += 1
            sent += 1
        net.step()
        audit = net.audit()
        assert all_true(audit)                                     # also with receipts on the way
    assert net.audit()["in_flight"] > 0                            # the last ones still travel
    net.settle()
    audit = net.audit()
    assert all_true(audit) and audit["in_flight"] == 0
    assert audit["burned"] == sent * P.base_fee // 2
    held = sum(net.account(kp.address).balance for kp in users)
    fees = sent * P.base_fee
    assert held == 15 * 1_000 * UNIT - fees                        # users only lost the fees
    assert audit["supply"] == founded + audit["minted"] - audit["burned"]


def test_rewards_follow_one_schedule_whatever_the_number_of_shards():
    single = Params()
    for n in (1, 2, 3, 4, 7, 64):
        params = replace(single, shard_count=n)
        for height in (1, single.halving_blocks, single.halving_blocks + 1,
                       5 * single.halving_blocks + 1):
            whole = block_reward(single, height, 0)
            parts = n * block_reward(params, height, 0)
            assert whole - n < parts <= whole                      # never more than one chain
        cap = single.mining_reserve // n
        assert block_reward(params, 1, cap - 5) == 5 and block_reward(params, 1, cap) == 0
        assert n * cap <= single.mining_reserve
    net = network(shards=4, validators=3)
    for _ in range(5):
        net.step()
    assert net.audit()["minted"] == 5 * 4 * (P.initial_block_reward // 4)


def test_each_shard_runs_its_own_mining_and_committee():
    miner = on(1, 2)
    net = ShardedNetwork.create(2, 3, {miner.address: 2_000 * UNIT}, P, liquid=10 * UNIT)
    net.submit(stake(miner, P.min_deposit, 0, FEE, CID))
    net.step()
    assert net.shards[0].mine() == 3 and net.shards[1].mine([miner]) == 4
    while net.chain(0).mining_info()[0] == 0:
        net.step()
    before = net.account(miner.address).balance
    net.step()                                                     # first block of epoch 1
    for s in range(2):
        chain = net.chain(s)
        assert len(chain.validators) == 3
        assert all(shard_of(v, 2) == s for v in chain.validators)
    assert net.account(miner.address).balance > before             # her share of shard 2's pool
    assert miner.address not in net.chain(1).validators            # a light miner holds no seat
    # a ticket is a transaction: it only counts on the miner's own shard
    assert net.chain(0).state.get(miner.address).ticket_epoch == -1
    assert all_true(net.audit())


def test_transfers_to_one_shard_are_numbered_one_after_another():
    senders, far, near = on(0, 3, 4), on(1, 3, 2) + on(2, 3, 2), on(0, 3, 4)
    net = network(funded=senders)
    to_shard_2 = [transfer(senders[i], far[i].address, UNIT, 0, FEE, CID) for i in range(2)]
    to_shard_3 = [transfer(senders[i + 2], far[i + 2].address, UNIT, 0, FEE, CID)
                  for i in range(2)]
    local = [transfer(senders[i], near[i].address, UNIT, 1, FEE, CID) for i in range(4)]
    waves = schedule_waves(to_shard_2 + to_shard_3, 3, 0)
    assert [len(w) for w in waves] == [2, 2]      # the two destinations run side by side
    for wave in waves:
        assert {shard_of(tx.to, 3) for tx in wave} == {1, 2}
    assert len(schedule_waves(to_shard_2 + to_shard_3)) == 1       # one shard: no receipts
    # the schedule gives exactly the result of running the block in order
    node_a, node_b = net.shards[0].nodes[0], net.shards[0].nodes[1]
    txs = to_shard_2 + to_shard_3 + local
    for node, run in ((node_a, apply_waves), (node_b, None)):
        st = node.chain.state
        st.snapshot()
        st.begin_block(1, node.chain.tip_hash)
        if run:
            run(st, txs, P.base_fee, 1)
        else:
            for tx in txs:
                apply_tx(st, tx, P.base_fee, 1)
    a, b = node_a.chain.state, node_b.chain.state
    assert a.outbox == b.outbox == (0, 2, 2) and a.exported == b.exported == 4 * UNIT
    assert sorted(r.encode() for r in a.receipts) == sorted(r.encode() for r in b.receipts)
    for st in (a, b):
        st.revert()


# ------------------------------------------------------------ simulator and command line

def test_load_run_adds_up():
    res = run_load(3, 3, 600, 40, 150)
    assert res["txs"] == 600 == sum(r["txs"] for r in res["rows"])
    assert res["cross"] == sum(r["outgoing"] for r in res["rows"]) > 150
    assert sum(r["credited"] for r in res["rows"]) == res["cross"]
    assert all_true(res["audit"]) and res["audit"]["in_flight"] == 0
    assert 1 <= res["delay_mean"] <= res["delay_max"]
    assert res["tps_sum"] > 0 and all(r["blocks"] >= 2 for r in res["rows"])
    alone = run_load(1, 3, 200, 40, 150)                           # one shard: nothing crosses
    assert alone["cross"] == 0 and all_true(alone["audit"])


def test_a_real_node_refuses_a_chain_with_several_shards(tmp_path):
    net = network(shards=2)
    with pytest.raises(ValueError, match="simulator"):
        NodeService(net.genesis)
    home = tmp_path / "node"
    home.mkdir()
    (home / "genesis.json").write_text(net.genesis.to_json())
    (home / "config.json").write_text(json.dumps({"p2p_port": 0, "rpc_port": 0}))
    out = subprocess.run([sys.executable, "-m", "regam", "node", "--home", str(home)], cwd=ROOT,
                         capture_output=True, text=True, timeout=60)
    assert out.returncode != 0 and "simulateur" in out.stderr and "Traceback" not in out.stderr


def test_command_line_explains_a_chain_from_another_version(tmp_path):
    old = json.loads(network(shards=2).genesis.to_json())
    del old["format"]
    old["params"]["shard_count"] = 1
    home = tmp_path / "node"
    home.mkdir()
    (home / "genesis.json").write_text(json.dumps(old))
    (home / "config.json").write_text(json.dumps({"p2p_port": 0, "rpc_port": 0}))

    def run(*args):
        return subprocess.run([sys.executable, "-m", "regam", *args], cwd=ROOT,
                              capture_output=True, text=True, timeout=60)

    def invitation(genesis):
        blob = json.dumps({"genesis": json.dumps(genesis),
                           "peers": ["00" * 32 + "@1.2.3.4:26600"]})
        return base64.urlsafe_b64encode(zlib.compress(blob.encode(), 9)).decode()

    out = run("node", "--home", str(home))
    assert out.returncode != 0 and "ancienne version" in out.stderr
    assert "Traceback" not in out.stderr
    joined = tmp_path / "joined"
    out = run("join", "--home", str(joined), "--token", invitation(old))
    assert out.returncode != 0 and "ancienne version" in out.stderr
    assert "serveur du réseau" in out.stderr and not joined.exists()   # nothing was created
    out = run("join", "--home", str(joined), "--token", invitation(dict(old, format=99)))
    assert out.returncode != 0 and "plus récente" in out.stderr and "git pull" in out.stderr
    assert not joined.exists()
    out = run("join", "--home", str(joined), "--token", invitation(old)[:40])
    assert out.returncode != 0 and "illisible" in out.stderr
    out = run("join", "--home", str(joined), "--token",
              invitation(dict(old, format=CHAIN_FORMAT)))
    assert out.returncode == 0 and (joined / "genesis.json").exists()


def test_shards_command_runs_and_reports_its_checks():
    out = subprocess.run([sys.executable, "-m", "regam", "shards", "--shards", "3",
                          "--validators", "3", "--txs", "300", "--cross", "50"], cwd=ROOT,
                         capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stdout + out.stderr
    checks = out.stdout.split("4) Vérifications")[1]
    assert checks.count(": oui") == 4 and ": non" not in checks
    assert "refusé (déjà crédité" in out.stdout and "refusé (il ne figure" in out.stdout
    assert "refusée (le compte de l'expéditeur vit sur un autre shard)" in out.stdout
    assert "acceptée" not in out.stdout and "accepté\n" not in out.stdout
    out = subprocess.run([sys.executable, "-m", "regam", "shards", "--shards", "1"], cwd=ROOT,
                         capture_output=True, text=True, timeout=60)
    assert out.returncode != 0 and "au moins 2 shards" in out.stderr
