"""The miners' pool shared by deposit (rule DEPOSIT_SHARES, regam/upgrades.py).

With one equal share per ticket, a person who splits a deposit between five addresses
takes five shares. With one share per `min_deposit` locked, five addresses of one
deposit earn exactly what one address of five deposits earns. These tests check the
division itself, that splitting brings nothing, the deposit counted (the one locked
when the epoch is paid), the switch at a height, that a network listed without the
rule keeps its equal shares, and the height chosen for the mainnet (block 682 201).
Author: Aziz Mernissi."""
import pytest

from regam import UNIT, KeyPair, stake, unstake
from regam.state import State
from regam.upgrades import ACTIVATIONS, DEPOSIT_SHARES, NEVER, POLW2, RULES, activation_heights
from test_regam import CID, FEE, P, REWARD, make_net, run_to_epoch

MAINNET = "0568fed9d5d2378f056064cd9a5ba1a59536f775bf0b273016557c9d8ff16bcd"
D = P.min_deposit
EB = P.epoch_blocks
SEED = bytes(32)


def with_rule(net, height):
    """The same network, with the rule from `height` on every node (NEVER: not scheduled)."""
    for node in net.nodes:
        node.chain.state.activations = dict(node.chain.state.activations, **{DEPOSIT_SHARES: height})
    return net


def a_state(deposits, pool, rule=0):
    """A state with one account per deposit, each with a ticket for the epoch that ends."""
    st = State(P)
    st.activations = {DEPOSIT_SHARES: rule}
    keys = [KeyPair.generate() for _ in deposits]
    for kp, deposit in zip(keys, deposits):
        st.mut(kp.address).stake = deposit
        st.total_supply += deposit
    st.tickets = tuple(kp.address for kp in keys)
    st.ticket_pool = pool
    st.total_supply += pool
    return st, keys


def gains(st, keys, epoch_start=EB + 1):
    """What each account receives when the epoch is paid."""
    before = [st.get(kp.address).balance for kp in keys]
    st._close_epoch(SEED, epoch_start)
    assert st.check_supply()
    return [st.get(kp.address).balance - b for kp, b in zip(keys, before)]


# ------------------------------------------------------------------ the division

def test_one_share_per_deposit_locked():
    pool = 1_000_003
    st, keys = a_state([D, 3 * D, 10 * D], pool)
    unit = pool // 14
    assert gains(st, keys) == [unit, 3 * unit, 10 * unit]
    assert st.ticket_pool == pool - 14 * unit == pool % 14       # the remainder stays for the next epoch
    assert st.get(keys[0].address).stake == D                   # the deposits are not touched


def test_five_addresses_of_one_deposit_earn_what_one_address_of_five_earns():
    """The case seen on the mainnet on 15 December 2026: splitting brings nothing."""
    pool = 8_561 * UNIT
    whole = gains(*a_state([5 * D, 2 * D, D], pool))
    parts = gains(*a_state([D, D, D, D, D, 2 * D, D], pool))
    assert whole[0] == sum(parts[:5]) == 5 * (pool // 8) and whole[1:] == parts[5:]
    # under the equal shares it replaces, the same five addresses took five shares of seven
    equal = gains(*a_state([D, D, D, D, D, 2 * D, D], pool, rule=NEVER))
    assert sum(equal[:5]) == 5 * (pool // 7) > whole[0]


def test_only_whole_deposits_count_and_there_is_no_cap():
    pool = 5_000_000 * UNIT
    st, keys = a_state([D, 2 * D - 1, 2 * D, 1_000 * D], pool)
    unit = pool // (1 + 1 + 2 + 1_000)
    # 1 999 locked is one share; and a thousand deposits are a thousand shares, not the
    # hundred votes a committee member is capped at: a cap is what splitting gets round
    assert gains(st, keys) == [unit, unit, 2 * unit, 1_000 * unit]


def test_a_ticket_without_a_deposit_left_has_no_share():
    pool = 900 * UNIT
    st, keys = a_state([D, D - 1, 0, 2 * D], pool)
    unit = pool // 3
    assert gains(st, keys) == [unit, 0, 0, 2 * unit]
    assert st.ticket_pool == 0


def test_a_deposit_on_its_way_out_does_not_count():
    """What is being withdrawn is no longer locked for the network: only the deposit
    that stays counts, whatever is still waiting for its release."""
    pool = 900 * UNIT
    st, keys = a_state([D, 2 * D], pool)
    leaving = st.mut(keys[0].address)
    leaving.unbonding = ((3 * D, 10 * EB),)                  # three deposits asked back, not yet released
    st.total_supply += 3 * D
    assert gains(st, keys) == [pool // 3, 2 * (pool // 3)]


def test_nobody_is_paid_when_no_deposit_is_left_or_the_pool_is_too_small():
    st, keys = a_state([D - 1, 0], 500 * UNIT)
    assert gains(st, keys) == [0, 0] and st.ticket_pool == 500 * UNIT     # it waits for the next epoch
    st, keys = a_state([40 * D, 60 * D], 99)                             # less than one unit per share
    assert gains(st, keys) == [0, 0] and st.ticket_pool == 99
    st, keys = a_state([40 * D, 60 * D], 100)
    assert gains(st, keys) == [40, 60] and st.ticket_pool == 0
    st, keys = a_state([], 500 * UNIT)
    assert gains(st, keys) == [] and st.ticket_pool == 500 * UNIT


def test_the_rule_starts_at_its_height():
    pool = 1_200 * UNIT
    for epoch_start, by_deposit in ((EB + 1, False), (2 * EB + 1, False), (3 * EB + 1, True), (4 * EB + 1, True)):
        st, keys = a_state([D, 3 * D], pool, rule=3 * EB + 1)
        assert gains(st, keys, epoch_start) == ([pool // 4, 3 * (pool // 4)] if by_deposit else [pool // 2] * 2)


# ------------------------------------------------------------------ on a network

def test_the_pool_of_an_epoch_is_shared_by_deposit_on_a_new_network():
    """A new chain has every rule from its first block: four validators of ten deposits,
    a light miner of one deposit and one of three and a half."""
    net, vkeys, (carol, dave, _), _ = make_net()
    chain = net.nodes[0].chain
    st = chain.state
    assert st.rule(DEPOSIT_SHARES, 1)
    net.submit(stake(carol, D, 0, FEE, CID))
    net.submit(stake(dave, 3 * D + D // 2, 0, FEE, CID))
    net.step()
    assert net.mine([carol, dave]) == 6                        # 4 nodes + 2 light miners
    net.step()
    assert net.mine([carol, dave]) == 0                        # still one ticket per identity and per epoch
    run_to_epoch(net, 1)
    pool = st.ticket_pool
    assert pool == EB * (REWARD // 2)
    before = {kp.address: st.get(kp.address).balance for kp in (carol, dave, *vkeys)}
    net.step()                                                 # the first block of epoch 1 pays epoch 0
    unit = pool // (4 * 10 + 1 + 3)
    assert st.get(carol.address).balance == before[carol.address] + unit
    assert st.get(dave.address).balance == before[dave.address] + 3 * unit
    # the validators: ten shares each, and the proposer's half of this block for one of them
    assert sum(st.get(k.address).balance - before[k.address] for k in vkeys) == 40 * unit + REWARD - REWARD // 2
    assert st.ticket_pool == pool - 44 * unit + REWARD // 2
    assert st.tickets == () and st.check_supply()
    assert len({n.chain.state.root() for n in net.nodes}) == 1


def test_the_deposit_counted_is_the_one_locked_when_the_epoch_is_paid():
    """A deposit raised after the ticket counts whole; one withdrawn after the ticket
    counts for nothing: what is paid is the capital that is still locked."""
    net, vkeys, (carol, dave, erin), _ = make_net()
    st = net.nodes[0].chain.state
    for kp in (carol, dave, erin):
        net.submit(stake(kp, D, 0, FEE, CID))
    net.step()
    assert net.mine([carol, dave, erin]) == 7
    net.step()
    net.step()
    net.submit(stake(dave, 2 * D, 2, FEE, CID))                # three deposits now
    net.submit(unstake(erin, D, 2, FEE, CID))                  # none left: it comes back after the epoch is paid
    net.step()
    assert st.get(dave.address).stake == 3 * D and st.get(erin.address).stake == 0
    assert st.get(erin.address).unbonding and st.get(erin.address).unbonding[0][1] > EB + 1
    run_to_epoch(net, 1)
    pool = st.ticket_pool
    before = {kp.address: st.get(kp.address).total() for kp in (carol, dave, erin)}
    net.step()
    unit = pool // (40 + 1 + 3)
    assert st.get(carol.address).total() == before[carol.address] + unit
    assert st.get(dave.address).total() == before[dave.address] + 3 * unit
    assert st.get(erin.address).total() == before[erin.address]      # her deposit comes back, with no share
    assert st.check_supply() and len({n.chain.state.root() for n in net.nodes}) == 1


def test_the_mainnet_shares_its_pool_by_deposit_from_block_682201():
    """Decided by Aziz Mernissi on 16 December 2026: the first block of epoch 379, after
    the switch to mining version 2. Before it, every block of the mainnet was paid by
    ticket, and replays the same."""
    assert DEPOSIT_SHARES in RULES and ACTIVATIONS[MAINNET][DEPOSIT_SHARES] == 682_201
    height = activation_heights(bytes.fromhex(MAINNET))[DEPOSIT_SHARES]
    assert height == 682_201 and (height - 1) % 1800 == 0 and (height - 1) // 1800 == 379
    assert height > ACTIVATIONS[MAINNET][POLW2]


def test_a_network_listed_without_the_rule_keeps_its_equal_shares():
    """A network whose table does not schedule the rule (the mainnet before block
    682 201): nothing changes, one equal share per ticket."""
    net, vkeys, (carol, dave, _), _ = make_net()
    with_rule(net, NEVER)
    st = net.nodes[0].chain.state
    net.submit(stake(carol, D, 0, FEE, CID))
    net.submit(stake(dave, 3 * D, 0, FEE, CID))
    net.step()
    assert net.mine([carol, dave]) == 6
    run_to_epoch(net, 1)
    pool = st.ticket_pool
    before = {kp.address: st.get(kp.address).balance for kp in (carol, dave)}
    net.step()
    share = pool // 6                                          # one equal share per ticket, as before
    assert st.get(carol.address).balance == before[carol.address] + share
    assert st.get(dave.address).balance == before[dave.address] + share
    assert st.ticket_pool == pool - 6 * share + REWARD // 2 and st.check_supply()
    assert len({n.chain.state.root() for n in net.nodes}) == 1


def test_the_switch_at_a_height_on_a_running_network():
    """Scheduled at the first block of epoch 2: the pool of epoch 0, paid before that
    block, goes by equal shares; the pool of epoch 1, paid at that block, goes by deposit."""
    net, vkeys, (carol, dave, _), _ = make_net()
    with_rule(net, 2 * EB + 1)
    st = net.nodes[0].chain.state
    net.submit(stake(carol, D, 0, FEE, CID))
    net.submit(stake(dave, 3 * D, 0, FEE, CID))
    net.step()
    paid = []
    for epoch in (0, 1):
        assert net.mine([carol, dave]) == 6
        run_to_epoch(net, epoch + 1)
        pool = st.ticket_pool
        before = {kp.address: st.get(kp.address).balance for kp in (carol, dave)}
        net.step()
        paid.append((pool, st.get(carol.address).balance - before[carol.address],
                     st.get(dave.address).balance - before[dave.address]))
    (pool0, carol0, dave0), (pool1, carol1, dave1) = paid
    assert carol0 == dave0 == pool0 // 6                       # before the height: per ticket
    assert carol1 == pool1 // 44 and dave1 == 3 * carol1       # from the height: per deposit
    assert st.check_supply() and len({n.chain.state.root() for n in net.nodes}) == 1


def test_status_says_the_rule_of_the_next_block_and_the_block_to_come():
    """Review of 0.9.3.1, point 6: /status answers for the next block. Two blocks before the
    height: not yet, and the height to come; one block before: the next block applies it;
    from the height on: in force, no height to come."""
    from regam.rpc import RpcServer
    net, _, _, _ = make_net()
    height = net.nodes[0].chain.height + 3
    with_rule(net, height)

    class _P2P:
        book = {}

        def peer_count(self):
            return 0

    class _Service:
        node = net.nodes[0]
        p2p = _P2P()
    server = RpcServer(_Service(), "127.0.0.1", 0)
    seen = {}
    while net.nodes[0].chain.height < height + 1:
        st = server._route("GET", "/status", b"")[1]
        seen[st["height"]] = (st["deposit_shares"], st["deposit_shares_from"])
        net.step()
    assert seen[height - 2] == (False, height)
    assert seen[height - 1] == (True, None)
    assert seen[height] == (True, None)
    # a network that does not schedule it: never, and no height announced
    with_rule(net, NEVER)
    st = server._route("GET", "/status", b"")[1]
    assert st["deposit_shares"] is False and st["deposit_shares_from"] is None
    assert st["version"] == regam_version()


def regam_version():
    import regam
    return regam.__version__


# ------------------------------------------------------------- sanctioned accounts
# Review of 0.9.3.1, point 5 (17 December 2026): no rule changed, the behaviour written down.

def test_a_double_voter_has_no_deposit_left_so_no_share_and_cannot_mine_again():
    """A double vote confiscates the whole deposit (slash_bps 10 000, locked and on its way
    out) and bars the identity: a ticket it sent earlier in the epoch has no deposit
    behind it when the epoch is paid, so no share by deposit; under the equal shares (the
    mainnet before block 682 201) that same ticket still took one share."""
    assert P.slash_bps == 10_000
    pool = 900 * UNIT
    st, keys = a_state([D, 2 * D, 5 * D], pool)
    st.mut(keys[2].address).unbonding = ((D, 10 * EB),)
    st.total_supply += D
    burnt = st.slash(keys[2].address)
    assert burnt == 6 * D and st.get(keys[2].address).jailed and st.get(keys[2].address).stake == 0
    assert gains(st, keys) == [pool // 3, 2 * (pool // 3), 0]
    st, keys = a_state([D, 2 * D, 5 * D], pool, rule=NEVER)
    st.slash(keys[2].address)
    assert gains(st, keys) == [pool // 3] * 3                    # the equal shares: one share each
    # and once barred, the chain takes no ticket from it, even with a deposit made again
    from regam.state import apply_tx
    from regam.transaction import ticket
    from regam.transaction import TxError
    barred = keys[2]
    st.mut(barred.address).pubkey = barred.public
    st.mut(barred.address).balance = 10 * D
    st.mut(barred.address).stake = 2 * D
    st.total_supply += 12 * D
    with pytest.raises(TxError, match="mining requires the minimum deposit"):
        apply_tx(st, ticket(barred, 0, bytes(8), 0, FEE, CID), FEE, 1)


def test_with_a_partial_confiscation_a_barred_identity_would_keep_its_remaining_shares():
    """A smaller slash_bps than the program's 10 000 (the whole deposit), written down so
    that a network with one knows it: the deposit left counts, as for anyone. The value in
    the official genesis of the mainnet is read with deploy/lire-genese.py before an
    installation (docs/PARTS-SELON-DEPOT.md)."""
    from dataclasses import replace
    params = replace(P, slash_bps=5_000)
    st = State(params)
    st.activations = {DEPOSIT_SHARES: 0}
    keys = [KeyPair.generate() for _ in range(2)]
    for kp, deposit in zip(keys, (2 * D, 4 * D)):
        st.mut(kp.address).stake = deposit
        st.total_supply += deposit
    st.tickets, st.ticket_pool = tuple(kp.address for kp in keys), 600 * UNIT
    st.total_supply += 600 * UNIT
    st.slash(keys[1].address)
    before = [st.get(kp.address).balance for kp in keys]
    st._close_epoch(SEED, EB + 1)
    # 4 deposits, half confiscated: 2 left, as many shares as the identity never barred
    assert st.get(keys[1].address).stake == 2 * D and st.get(keys[1].address).jailed
    assert [st.get(kp.address).balance - b for kp, b in zip(keys, before)] == [300 * UNIT, 300 * UNIT]


def test_a_barred_identity_that_deposits_again_is_paid_on_its_earlier_ticket():
    """What the code does today (final review of 0.9.3.1, point D8). The chain refuses a new
    ticket from a barred identity, but not a new deposit: a STAKE transaction is not
    refused for a barred account. A ticket recorded before the sanction, in the same
    epoch, then has a deposit behind it again when the epoch is paid, and is paid by
    deposit like anyone else's. No rule was changed: excluding barred accounts from the
    payment would be a new consensus rule, to be decided separately."""
    from regam.state import apply_tx
    pool = 900 * UNIT
    st, keys = a_state([D, 2 * D, 5 * D], pool)
    barred = keys[2]
    st.slash(barred.address)
    acc = st.get(barred.address)
    assert acc.jailed and acc.stake == 0
    # a new deposit of 3 D, sent after the sanction and before the end of the epoch
    st.mut(barred.address).balance = 3 * D + FEE
    st.total_supply += 3 * D + FEE
    part = apply_tx(st, stake(barred, 3 * D, acc.nonce, FEE, CID), FEE, 1)
    st.mut(KeyPair.generate().address).balance += part           # the block's proposer
    acc = st.get(barred.address)
    assert acc.jailed and acc.stake == 3 * D                    # accepted while barred
    # 6 deposits behind the 3 tickets: 1, 2 and 3 shares of 150 RGC
    assert gains(st, keys) == [pool // 6, 2 * (pool // 6), 3 * (pool // 6)]
    # without the new deposit, the same ticket receives nothing
    st, keys = a_state([D, 2 * D, 5 * D], pool)
    st.slash(keys[2].address)
    assert gains(st, keys) == [pool // 3, 2 * (pool // 3), 0]


def test_at_the_epoch_boundary_a_new_deposit_counts_only_before_the_payment_block():
    """Second review of R2 (17 December 2026, point D8, « depot_local.py »), on five
    validators in memory with epochs of five blocks: a validator votes twice (proved in
    block 3); its ticket of the epoch was recorded before. No new deposit: its ticket gets
    nothing. A new deposit of 3 tranches before the payment block: paid by it, 3 shares
    of 43 (40 for the four others). The same deposit in the payment block itself: nothing,
    the epoch is closed before the transactions of that block. The state roots of the five
    agree, the supply is kept. The rules are not changed."""
    from test_regam import LocalNetwork, PREVOTE, h, make_vote
    D_ = P.min_deposit
    for mode in ("none", "before", "boundary"):
        net, vkeys, _ = LocalNetwork.create([10 * D_] * 5, {}, P, liquid=4 * D_)
        chain = net.nodes[0].chain
        st = chain.state
        barred = vkeys[2]
        net.step()
        assert net.mine() == 5
        for label in (b"x", b"y"):                       # two votes for one step: a proof
            net.broadcast_vote(make_vote(barred, CID, 0, 2, 0, PREVOTE, h(b"regam/test", label)))
        net.step()
        assert barred.address in st.tickets
        block, _ = net.step()
        assert len(block.evidence) == 1 and st.get(barred.address).jailed and st.get(barred.address).stake == 0
        if mode == "before":
            assert net.submit(stake(barred, 3 * D_, st.get(barred.address).nonce, FEE, CID)) == 5
        net.step()
        net.step()
        assert chain.height == 5 and len(st.tickets) == 5
        before, pool = st.get(barred.address).balance, st.ticket_pool
        if mode == "boundary":
            assert net.submit(stake(barred, 3 * D_, st.get(barred.address).nonce, FEE, CID)) == 5
        block, _ = net.step()                            # block 6: the epoch is paid
        acc = st.get(barred.address)
        gains = acc.balance - before + (3 * D_ + block.header.base_fee if mode == "boundary" else 0)
        assert gains == (3 * (pool // 43) if mode == "before" else 0), mode
        assert len({n.chain.state.root() for n in net.nodes}) == 1 and st.check_supply()
        assert acc.jailed and barred.address not in chain.validators
        assert acc.stake == (0 if mode == "none" else 3 * D_)
