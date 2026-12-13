"""Restart of a stopped chain (upgrades.RECOVERIES, docs/RELANCE.md).

Half of the committee goes silent for good: no block is final any more, and the
chain cannot start again by itself. The operators list the gone members with the
stuck height; every node running that version puts them aside at that height,
without a fine, and the others finalize blocks again. Author: Aziz Mernissi
"""
import pytest

from regam import Blockchain
from regam.network import NoQuorum
from regam.upgrades import ACTIVATIONS, RECOVERIES, recoveries

from test_exclusion import P, make_net, steps

MAINNET = "0568fed9d5d2378f056064cd9a5ba1a59536f775bf0b273016557c9d8ff16bcd"


def _restart(nodes, height, gone, epochs=5):
    """Every node gets the version that lists the restart, as after an update."""
    for n in nodes:
        n.chain.recoveries = {height: tuple((g.address, epochs) for g in gone)}
        n.chain._refresh_validators()


def test_a_chain_stopped_by_half_of_its_committee_starts_again():
    net, keys, genesis = make_net()
    steps(net, 3)
    gone = set(net.nodes[2:])
    with pytest.raises(NoQuorum):
        net.step(offline=gone, max_rounds=12)                 # two of four: stopped for good
    stuck = net.nodes[0].chain.height + 1
    deposits = {g.address: net.nodes[0].chain.state.get(g.address).stake for g in gone}
    alive = [n for n in net.nodes if n not in gone]
    _restart(alive, stuck, gone)
    for n in alive:
        assert set(n.chain.validators) == {a.address for a in alive}
        assert n.chain.recovered_at == stuck
    block = steps(net, 5, offline=gone)                      # final blocks again
    assert block.header.height == stuck + 4
    a, b = (n.chain for n in alive)
    assert a.state.root() == b.state.root() and a.tip_hash == b.tip_hash
    for g in gone:                                           # put aside, not fined
        acc = a.state.get(g.address)
        assert acc.stake == deposits[g.address] and not acc.jailed
        assert acc.barred_until >= a.state.epoch + 1

    # a node that runs the same version replays the chain to the same state...
    fresh = Blockchain(genesis)
    fresh.recoveries = dict(a.recoveries)
    for h in range(1, a.height + 1):
        from regam.block import Block, Commit
        raw, cert = a.store.get(h)
        fresh.commit_block(Block.decode(raw), Commit.decode(cert), persist=False)
    assert fresh.state.root() == a.state.root()
    # ...and one that does not cannot accept the block voted by half the committee
    old = Blockchain(genesis)
    with pytest.raises(Exception):
        for h in range(1, a.height + 1):
            raw, cert = a.store.get(h)
            old.commit_block(Block.decode(raw), Commit.decode(cert), persist=False)
    assert old.height == stuck - 1


def test_applying_the_restart_twice_changes_nothing_and_never_empties_the_committee():
    net, keys, genesis = make_net()
    steps(net, 2)
    chain = net.nodes[0].chain
    root = chain.state.root()
    chain.recoveries = {chain.height + 1: tuple((n.address, 3) for n in net.nodes)}
    chain._refresh_validators()                       # everyone listed: nothing is done
    assert chain.state.root() == root and len(chain.validators) == 4
    chain.recoveries = {chain.height + 1: ((net.nodes[3].address, 3),)}
    chain._refresh_validators()
    once = chain.state.root()
    chain._refresh_validators()
    assert chain.state.root() == once and len(chain.validators) == 3


def test_no_network_has_a_restart_and_the_list_is_checked():
    assert RECOVERIES == {} and recoveries(bytes.fromhex(MAINNET)) == {}
    assert MAINNET in ACTIVATIONS
    bad = {"00" * 32: ((1, (("ab" * 32, 2),)),)}
    try:
        RECOVERIES.update(bad)
        with pytest.raises(ValueError):
            recoveries(bytes(32))
    finally:
        RECOVERIES.clear()
