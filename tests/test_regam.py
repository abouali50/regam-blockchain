import random
import sqlite3
from dataclasses import replace

import pytest

from regam import (UNIT, Blockchain, Genesis, KeyPair, LocalNetwork, NoQuorum, Node, Params,
                   format_address, parse_address, polw, stake, ticket, transfer, unstake)
from regam.block import PRECOMMIT, PREVOTE, Block, Commit, Header
from regam.chain import BlockError, next_base_fee
from regam.config import YEAR_BLOCKS, block_reward, epoch_of, fee_burn, is_epoch_start
from regam.consensus import make_vote, quorum, select_proposer
from regam.crypto import (EMPTY_ROOT, ZERO_ADDR, h, merkle_proof, merkle_root, verify,
                          verify_merkle_proof)
from regam.executor import apply_waves, schedule_waves, touched
from regam.mempool import MempoolError
from regam.state import (Account, State, apply_tx, draw_committee, verify_account_proof,
                         votes_of)
from regam.storage import SqliteStore
from regam.transaction import HIDDEN, STAKE, TICKET, Transaction, TxError
from regam.upgrades import NEVER, POLW2

# Small numbers so that epochs, halvings and withdrawals fit in a few blocks.
P = Params(epoch_blocks=5, halving_blocks=20, committee_min=4, unbonding_blocks=3,
           max_block_txs=100, puzzle_log_n=4, puzzle_r=1, puzzle_bits=2)
CID = P.chain_id
FEE = P.base_fee * P.max_fee_multiplier       # what senders accept; the block fee is charged
DEPOSIT = 10 * P.min_deposit
REWARD = P.initial_block_reward


def make_net(n=4, users=3, params=P, observers=0, funds=5_000 * UNIT, liquid=10 * UNIT):
    keys = [KeyPair.generate() for _ in range(users)]
    net, vkeys, genesis = LocalNetwork.create(
        [DEPOSIT] * n, {k.address: funds for k in keys}, params, observers, liquid=liquid)
    return net, vkeys, keys, genesis


def bal(net, kp, i=0):
    return net.nodes[i].chain.state.get(kp.address).balance


def run_to_epoch(net, epoch, **kw):
    """Step until the next block belongs to `epoch`."""
    while max(n.chain.height for n in net.nodes) < epoch * net.nodes[0].chain.params.epoch_blocks:
        net.step(**kw)


def funded_state(*accounts, params=P, polw2=True):
    st = State(params)
    if not polw2:                   # the tickets of version 1 (tests/test_polw2.py: version 2)
        st.activations = {POLW2: NEVER}
    for kp, amount in accounts:
        st.mut(kp.address).balance = amount
        st.total_supply += amount
    return st


# ---------------------------------------------------------------------------- crypto

def test_signatures_and_addresses():
    kp = KeyPair.generate()
    sig = kp.sign(b"hello")
    assert verify(kp.public, b"hello", sig)
    assert not verify(kp.public, b"hellO", sig)
    assert not verify(KeyPair.generate().public, b"hello", sig)
    assert KeyPair.from_seed(kp.seed()).address == kp.address
    text = format_address(kp.address)
    assert parse_address(text) == kp.address
    typo = text[:-1] + ("0" if text[-1] != "0" else "1")
    with pytest.raises(ValueError):
        parse_address(typo)


def test_signatures_are_post_quantum_and_algorithm_tagged():
    """ML-DSA-65 (FIPS 204): no elliptic curve. Public keys carry an algorithm byte,
    so only accepted algorithms verify, and nothing of the wrong size passes."""
    from regam import crypto
    kp = KeyPair.generate()
    sig = kp.sign(b"pay")
    assert kp.public[0] == crypto.ALG_MLDSA65
    assert len(kp.public) == crypto.PUB_LEN == 1953 and len(sig) == crypto.SIG_LEN == 3309
    assert len(kp.address) == 32 and len(kp.seed()) == 32
    assert KeyPair.from_seed(kp.seed()).public == kp.public          # same seed, same key
    assert verify(kp.public, b"pay", sig)
    assert not verify(bytes([0x02]) + kp.public[1:], b"pay", sig)    # unknown algorithm
    assert not verify(kp.public, b"pay", sig[:64])                   # an Ed25519-sized signature
    assert not verify(kp.public[:33], b"pay", sig)                   # an Ed25519-sized key
    assert not verify(b"", b"pay", sig)
    forged = bytearray(sig)
    forged[1000] ^= 1
    assert not verify(kp.public, b"pay", bytes(forged))


def test_merkle_proofs():
    for n in (1, 2, 3, 5, 8, 13):
        leaves = [bytes([i]) * 4 for i in range(n)]
        root = merkle_root(leaves)
        for i, leaf in enumerate(leaves):
            proof = merkle_proof(leaves, i)
            assert verify_merkle_proof(leaf, proof, root)
            assert not verify_merkle_proof(b"other", proof, root)
    # no duplicate-last-leaf collision (the Bitcoin CVE-2012-2459 shape)
    assert merkle_root([b"a", b"b", b"c"]) != merkle_root([b"a", b"b", b"c", b"c"])


# ---------------------------------------------------------------------- transactions

def test_tx_roundtrip_and_tamper():
    kp, other = KeyPair.generate(), KeyPair.generate()
    tx = transfer(kp, other.address, 5 * UNIT, 0, FEE, CID, payload=b"\x01secret", payload_type=HIDDEN)
    copy = Transaction.decode(tx.encode())
    assert copy.hash == tx.hash and copy.verify_signature()
    assert copy.payload_type == HIDDEN and copy.payload == b"\x01secret"
    copy.check_static(P)                       # a hidden payload is carried without being read
    copy.amount += 1
    copy._hash = None
    assert not copy.verify_signature()
    with pytest.raises(TxError):
        Transaction.decode(tx.encode()[:-3])

    def bad(**changes):
        fields = dict(chain_id=CID, kind=1, sender_pub=kp.public, nonce=0, to=other.address,
                      amount=UNIT, fee=FEE, signature=tx.signature)
        fields.update(changes)
        with pytest.raises(TxError):
            Transaction(**fields).check_static(P)

    bad(amount=0)
    bad(amount=P.max_supply + 1)
    bad(fee=0)
    bad(to=ZERO_ADDR)
    bad(payload_type=7)
    bad(payload=b"x" * (P.max_tx_payload + 1))
    bad(kind=9)
    bad(kind=STAKE)                            # a deposit takes no recipient
    bad(kind=STAKE, to=ZERO_ADDR, payload=b"x")
    bad(kind=TICKET, to=ZERO_ADDR, amount=0, payload=b"short")
    bad(kind=TICKET, to=ZERO_ADDR, amount=5, payload=bytes(17))
    ticket(kp, 3, bytes(8), 0, FEE, CID, candidate=True).check_static(P)


# --------------------------------------------------------- money (white paper, ch. 6)

def test_emission_matches_the_white_paper():
    p = Params()
    halving = p.halving_blocks
    assert halving == 31_536_000 == 2 * YEAR_BLOCKS          # 2 years of 2-second blocks
    assert block_reward(p, 1, 0) == 9_512_937_595            # 9.5129 REGAM
    table = [9.5129, 4.7565, 2.3782, 1.1891, 0.5946]
    for era, expected in enumerate(table):
        first, last = era * halving + 1, (era + 1) * halving
        assert block_reward(p, first, 0) == block_reward(p, last, 0)
        assert abs(block_reward(p, first, 0) / UNIT - expected) < 1e-4
    emitted = [(p.initial_block_reward >> era) * halving for era in range(64)]
    assert abs(emitted[0] / UNIT - 300e6) < 1                # 300 million in the first 2 years
    assert abs(sum(emitted[:5]) / UNIT - 581.25e6) < 1       # 581.25 million after 10 years
    assert sum(emitted) < p.mining_reserve == 600_000_000 * UNIT
    assert block_reward(p, 64 * halving + 1, 0) == 0
    # the reserve is a hard limit whatever the schedule says
    assert block_reward(p, 1, p.mining_reserve - 7) == 7
    assert block_reward(p, 1, p.mining_reserve) == 0
    assert p.max_supply - p.mining_reserve == 400_000_000 * UNIT


def test_reward_is_split_between_proposer_and_miners():
    proposer = KeyPair.generate()
    st = State(P)
    st.end_block(proposer.address, 0, 1)
    assert st.get(proposer.address).balance == REWARD - REWARD // 2
    assert st.ticket_pool == REWARD // 2
    assert st.minted == st.total_supply == REWARD and st.check_supply()
    # after the halving height the reward is halved
    st2 = State(P)
    st2.end_block(proposer.address, 0, P.halving_blocks + 1)
    assert st2.minted == REWARD >> 1


def test_fee_is_fixed_half_burned_until_year_10():
    a, b = KeyPair.generate(), KeyPair.generate()
    st = funded_state((a, 100 * UNIT))
    base = P.base_fee
    assert base == 100_000                                   # 0.0001 REGAM
    tx = transfer(a, b.address, 10 * UNIT, 0, FEE, CID)
    to_proposer = apply_tx(st, tx, base, 1)
    assert to_proposer == base // 2 and st.burned == base // 2
    assert st.get(a.address).balance == 90 * UNIT - base     # the fixed fee, not the maximum offered
    assert st.get(b.address).balance == 10 * UNIT
    st.mut(b.address).balance += to_proposer                 # normally credited at end of block
    assert st.check_supply()
    late = P.fee_burn_until + 1
    assert apply_tx(st, transfer(a, b.address, UNIT, 1, FEE, CID), base, late) == base
    assert st.burned == base // 2                            # nothing more is burned
    assert fee_burn(P, P.fee_burn_until, 1000) == 500 and fee_burn(P, late, 1000) == 0
    assert Params().fee_burn_until == 10 * YEAR_BLOCKS


def test_congestion_surcharge_is_capped_at_ten_times():
    params = Params(max_block_txs=4)

    def header(base_fee, tx_count):
        return Header(CID, 0, 1, bytes(32), EMPTY_ROOT, EMPTY_ROOT, EMPTY_ROOT, EMPTY_ROOT,
                      EMPTY_ROOT, EMPTY_ROOT, bytes(32), 0, ZERO_ADDR, base_fee, tx_count)

    assert next_base_fee(params, header(params.base_fee, 0)) == params.base_fee   # never below
    assert next_base_fee(params, header(params.base_fee, 2)) == params.base_fee   # half full
    fee = params.base_fee
    for _ in range(200):                                     # full blocks, again and again
        nxt = next_base_fee(params, header(fee, 4))
        assert fee <= nxt <= fee * 9 // 8 + 1
        fee = nxt
    assert fee == params.base_fee * 10
    for _ in range(200):                                     # empty blocks: back to the fixed fee
        fee = next_base_fee(params, header(fee, 0))
    assert fee == params.base_fee


def test_state_rules():
    a, b = KeyPair.generate(), KeyPair.generate()
    st = funded_state((a, 100 * UNIT))
    base = P.base_fee
    tx = transfer(a, b.address, 10 * UNIT, 0, FEE, CID)
    apply_tx(st, tx, base, 1)
    with pytest.raises(TxError, match="nonce"):              # replay
        apply_tx(st, tx, base, 1)
    with pytest.raises(TxError, match="chain"):              # cross-chain replay
        apply_tx(st, transfer(a, b.address, 1, 1, FEE, CID + 1), base, 1)
    with pytest.raises(TxError, match="insufficient"):
        apply_tx(st, transfer(a, b.address, 1_000 * UNIT, 1, FEE, CID), base, 1)
    with pytest.raises(TxError, match="fee below"):
        apply_tx(st, transfer(a, b.address, 1, 1, base - 1, CID), base, 1)
    root = st.root()
    with pytest.raises(TxError):                             # a failed tx changes nothing
        apply_tx(st, unstake(a, UNIT, 1, FEE, CID), base, 1)
    assert st.root() == root


def test_vesting_cliff_then_linear_release():
    team, other = KeyPair.generate(), KeyPair.generate()
    st = funded_state((team, 1_000 * UNIT))
    st.mut(team.address).vesting = (1_000 * UNIT, 100, 500)   # frozen until 100, free at 500
    acc = st.get(team.address)
    assert acc.locked(1) == acc.locked(99) == 1_000 * UNIT
    assert acc.locked(100) == 1_000 * UNIT and acc.locked(300) == 500 * UNIT
    assert acc.locked(500) == 0 == acc.locked(10_000)
    base = P.base_fee
    with pytest.raises(TxError, match="insufficient"):       # before the cliff nothing moves
        apply_tx(st, transfer(team, other.address, UNIT, 0, FEE, CID), base, 50)
    with pytest.raises(TxError, match="insufficient"):       # not even into a deposit
        apply_tx(st, stake(team, P.min_deposit, 0, FEE, CID), base, 50)
    with pytest.raises(TxError, match="insufficient"):       # half released: 500 at most
        apply_tx(st, transfer(team, other.address, 600 * UNIT, 0, FEE, CID), base, 300)
    apply_tx(st, transfer(team, other.address, 400 * UNIT, 0, FEE, CID), base, 300)
    assert st.get(other.address).balance == 400 * UNIT
    apply_tx(st, transfer(team, other.address, 599 * UNIT, 1, FEE, CID), base, 500)


def test_snapshot_revert_restores_everything():
    a, b = KeyPair.generate(), KeyPair.generate()
    st = funded_state((a, 20_000 * UNIT), polw2=False)
    st.begin_block(1, h(b"regam/test", b"genesis"))
    st.commit()
    root, scalars = st.root(), st._scalars()
    st.snapshot()
    base = P.base_fee
    apply_tx(st, transfer(a, b.address, UNIT, 0, FEE, CID), base, 1)
    apply_tx(st, stake(a, DEPOSIT, 1, FEE, CID), base, 1)
    apply_tx(st, unstake(a, P.min_deposit, 2, FEE, CID), base, 1)
    nonce = polw.solve(P, st.epoch_seed, a.public)
    apply_tx(st, ticket(a, 0, nonce, 3, FEE, CID, candidate=True), base, 1)
    st.end_block(b.address, 0, 1)
    assert st.root() != root and st.tickets == (a.address,) == st.candidates
    assert st.committed(a.address).nonce == 0
    assert st.committed_scalars()["tickets"] == ()
    st.revert()
    assert st.root() == root and st._scalars() == scalars and not st.queue
    assert st.check_supply() and b.address not in st.accounts


def test_account_proof_for_light_clients():
    a, b = KeyPair.generate(), KeyPair.generate()
    st = funded_state((a, 7))
    root = st.root()
    proof = st.prove(a.address)
    assert verify_account_proof(root, a.address, proof)
    assert verify_account_proof(root, b.address, st.prove(b.address))   # proof of absence
    forged = dict(proof, account=st.get(a.address).encode()[:-1] + b"\x09")
    assert not verify_account_proof(root, a.address, forged)
    meta = proof["meta"]
    assert not verify_account_proof(root, a.address,
                                    dict(proof, meta=meta[:-1] + bytes([meta[-1] ^ 1])))


def test_parallel_schedule_equals_sequential():
    rng = random.Random(7)
    users = [KeyPair.generate() for _ in range(12)]
    nonces = {u.address: 0 for u in users}
    txs = []
    for _ in range(150):
        u = rng.choice(users)
        txs.append(transfer(u, rng.choice(users).address, rng.randint(1, 50), nonces[u.address], FEE, CID))
        nonces[u.address] += 1

    def fresh():
        return funded_state(*((u, 10 * UNIT) for u in users))

    seq, par = fresh(), fresh()
    total = sum(apply_tx(seq, tx, P.base_fee, 1) for tx in txs)
    assert apply_waves(par, txs, P.base_fee, 1) == total
    assert seq.root() == par.root()
    for wave in schedule_waves(txs):       # no account appears twice inside a wave
        keys = [k for tx in wave for k in set(touched(tx))]
        assert len(keys) == len(set(keys))
    # two mining tickets never run side by side: both extend the epoch's ticket list
    t1 = ticket(users[0], 0, bytes(8), 0, FEE, CID)
    t2 = ticket(users[1], 0, bytes(8), 0, FEE, CID)
    assert len(schedule_waves([t1, t2])) == 2


def test_genesis_rules_and_json_roundtrip():
    fund, team, val = KeyPair.generate(), KeyPair.generate(), KeyPair.generate()
    outside_reserve = P.max_supply - P.mining_reserve        # 40 % of the supply
    g = Genesis(P, 1_700_000_000_000,
                {fund.address: outside_reserve - DEPOSIT - 5, team.address: 5},
                [(val.public, DEPOSIT)], {team.address: (10, 50)}, {team.address: "équipe"})
    st = g.build_state()
    assert st.total_supply == outside_reserve and st.check_supply()
    assert st.committee == (val.address,) and st.validator_set() == {val.address: votes_of(DEPOSIT, P)}
    assert st.get(team.address).vesting == (5, 10, 50)
    again = Genesis.from_json(g.to_json())
    assert Blockchain(again).genesis_hash == Blockchain(g).genesis_hash
    assert again.labels[team.address] == "équipe"
    # nothing may be pre-allocated out of the mining reserve
    with pytest.raises(ValueError, match="mining reserve"):
        Genesis(P, 0, {fund.address: outside_reserve}, [(val.public, DEPOSIT)]).build_state()
    with pytest.raises(ValueError, match="minimum deposit"):
        Genesis(P, 0, {}, [(val.public, P.min_deposit - 1)]).build_state()
    with pytest.raises(ValueError, match="twice"):
        Genesis(P, 0, {}, [(val.public, DEPOSIT), (val.public, DEPOSIT)]).build_state()
    # other parameters, other chain
    other = Genesis(Params(**{**P.__dict__, "slash_bps": 1}), g.timestamp_ms, g.balances,
                    g.validators, g.vesting, g.labels)
    assert Blockchain(other).genesis_hash != Blockchain(g).genesis_hash


# ----------------------------------------------------------------------- light mining

def test_puzzle_solve_and_verify():
    params = Params(puzzle_log_n=6, puzzle_r=2, puzzle_bits=4)
    kp, other = KeyPair.generate(), KeyPair.generate()
    seed = h(b"regam/test", b"epoch")
    nonce = polw.solve(params, seed, kp.public)
    assert polw.verify(params, seed, kp.public, nonce)
    assert polw.meets(params, polw.digest(params, seed, kp.public, nonce))
    wrong = sum(polw.verify(params, seed, other.public, n.to_bytes(8, "big")) for n in range(64))
    assert wrong < 20                                         # about 1 in 16 succeeds by chance
    assert not polw.verify(params, seed, kp.public, b"short")
    # the work is tied to the identity and to the epoch
    ok_elsewhere = [polw.verify(params, s, k, nonce)
                    for s, k in ((seed, other.public), (h(b"regam/test", b"next"), kp.public))]
    assert not all(ok_elsewhere)
    assert polw.solve(params, seed, kp.public, max_tries=0) is None


def test_ticket_rules():
    miner, poor = KeyPair.generate(), KeyPair.generate()
    st = funded_state((miner, 5_000 * UNIT), (poor, 5_000 * UNIT), polw2=False)
    seed = h(b"regam/test", b"seed")
    st.begin_block(1, seed)
    base = P.base_fee
    good = polw.solve(P, seed, miner.public)
    with pytest.raises(TxError, match="minimum deposit"):     # no deposit, no mining
        apply_tx(st, ticket(miner, 0, good, 0, FEE, CID), base, 1)
    apply_tx(st, stake(miner, P.min_deposit, 0, FEE, CID), base, 1)
    with pytest.raises(TxError, match="another epoch"):
        apply_tx(st, ticket(miner, 1, good, 1, FEE, CID), base, 1)
    bad = next(n.to_bytes(8, "big") for n in range(10_000)
               if not polw.verify(P, seed, miner.public, n.to_bytes(8, "big")))
    with pytest.raises(TxError, match="puzzle"):
        apply_tx(st, ticket(miner, 0, bad, 1, FEE, CID), base, 1)
    apply_tx(st, ticket(miner, 0, good, 1, FEE, CID), base, 1)
    assert st.tickets == (miner.address,) and st.candidates == ()
    with pytest.raises(TxError, match="already has a ticket"):   # one per identity and per epoch
        apply_tx(st, ticket(miner, 0, good, 2, FEE, CID), base, 1)
    # someone else's solution is useless
    apply_tx(st, stake(poor, P.min_deposit, 0, FEE, CID), base, 1)
    stolen = ticket(poor, 0, good, 1, FEE, CID)
    if not polw.verify(P, seed, poor.public, good):
        with pytest.raises(TxError, match="puzzle"):
            apply_tx(st, stolen, base, 1)
    # next epoch: a new seed, a new ticket
    st.end_block(poor.address, 0, 1)
    seed2 = h(b"regam/test", b"seed2")
    st.begin_block(P.epoch_blocks + 1, seed2)
    assert st.tickets == () and st.epoch_seed == seed2
    apply_tx(st, ticket(miner, 1, polw.solve(P, seed2, miner.public), 2, FEE, CID), base,
             P.epoch_blocks + 1)


def test_epoch_helpers():
    assert [epoch_of(P, hgt) for hgt in (1, 5, 6, 10, 11)] == [0, 0, 1, 1, 2]
    assert [is_epoch_start(P, hgt) for hgt in (1, 2, 5, 6, 11)] == [True, False, False, True, True]
    assert Params().epoch_blocks * Params().block_time_ms == 3_600_000    # one hour


def test_pool_is_shared_by_deposit_and_light_miners_do_not_sit():
    """A new chain shares the pool by deposit (rule DEPOSIT_SHARES, tests/test_parts_depot.py):
    ten shares for each validator of ten deposits, one for each light miner."""
    net, vkeys, (carol, dave, _), _ = make_net()
    chain = net.nodes[0].chain
    st = chain.state
    for kp in (carol, dave):
        net.submit(stake(kp, P.min_deposit, 0, FEE, CID))
    net.step()
    assert net.mine([carol, dave]) == 6                       # 4 nodes + 2 light miners
    net.step()
    assert len(st.tickets) == 6 and len(st.candidates) == 4
    assert net.mine([carol, dave]) == 0                       # one ticket per identity and per epoch
    before = {kp.address: st.get(kp.address).balance for kp in (carol, dave)}
    run_to_epoch(net, 1)
    pool = st.ticket_pool
    assert pool == P.epoch_blocks * (REWARD // 2)             # half of every reward of the epoch
    net.step()                                                # first block of epoch 1 pays epoch 0
    share = pool // (4 * 10 + 2)
    for kp in (carol, dave):
        assert st.get(kp.address).balance == before[kp.address] + share
    assert st.ticket_pool == pool - 42 * share + REWARD // 2  # remainder + the new block's half
    assert st.tickets == () and st.check_supply()
    # the committee is drawn among the miners that run a node; light miners only earn
    assert set(chain.validators) == {k.address for k in vkeys}
    assert len({n.chain.state.root() for n in net.nodes}) == 1


def test_pool_carries_over_and_committee_stays_when_nobody_mines():
    net, vkeys, _, _ = make_net()
    chain = net.nodes[0].chain
    committee = chain.state.committee
    run_to_epoch(net, 2)
    net.step()
    assert chain.state.committee == committee and len(chain.validators) == 4
    assert chain.state.ticket_pool == chain.height * (REWARD // 2)    # nothing was paid out
    assert chain.state.check_supply()


def test_new_validator_joins_the_committee_by_mining():
    net, vkeys, (owner, _, _), genesis = make_net()
    newcomer = KeyPair.generate()
    node = Node(genesis, newcomer, name="newcomer")
    net.add_node(node)
    chain = net.nodes[0].chain
    net.submit(transfer(owner, newcomer.address, 3_000 * UNIT, 0, FEE, CID))
    net.step()
    net.submit(stake(newcomer, 2 * P.min_deposit, 0, FEE, CID))
    net.step()
    assert newcomer.address not in chain.validators           # a deposit alone gives no seat
    assert net.mine() == 5                                    # its node mines as a candidate
    run_to_epoch(net, 1)
    net.step()
    assert newcomer.address in chain.validators and len(chain.validators) == 5
    assert node.is_validator
    # it now takes part in consensus: with 5 seats the quorum is 4
    block, commit = net.step(offline={net.nodes[0]})
    assert len(commit.votes) == 4 and newcomer.address in {v.validator for v in commit.votes}
    # a member that stops mining loses its seat at the next draw
    run_to_epoch(net, 2, offline={net.nodes[0]})
    assert net.mine(offline={net.nodes[0]}) == 4
    run_to_epoch(net, 3, offline={net.nodes[0]})
    net.step(offline={net.nodes[0]})
    assert net.nodes[0].address not in net.nodes[1].chain.validators
    assert len(net.nodes[1].chain.validators) == 4


def test_committee_votes_follow_the_deposit_and_the_draw_is_deterministic():
    params = Params(committee_max=10, max_lottery_entries=50)
    small = {bytes([1, i]) * 10: params.min_deposit for i in range(200)}
    big = {bytes([2, i]) * 10: 50 * params.min_deposit for i in range(10)}
    whale = {bytes([3, 0]) * 10: 5_000 * params.min_deposit}  # counts as 50 votes, not 5,000
    candidates = {**small, **big, **whale}
    wins = {"small": 0, "big": 0, "whale": 0}
    for i in range(300):
        seed = h(b"regam/test", i.to_bytes(4, "big"))
        members, votes = draw_committee(candidates, seed, params)
        assert (members, votes) == draw_committee(dict(reversed(candidates.items())), seed, params)
        assert sum(votes) == 10 and min(votes) >= 1 and list(members) == sorted(set(members))
        for addr, n in zip(members, votes):
            wins["small" if addr in small else "big" if addr in big else "whale"] += n
    # 200 votes for the small ones, 500 for the big ones, 50 for the whale: whether a deposit
    # is split between identities or not, the votes drawn follow the share of the deposits
    drawn = 300 * 10
    assert abs(wins["small"] / drawn - 200 / 750) < 0.03
    assert abs(wins["big"] / drawn - 500 / 750) < 0.03
    assert abs(wins["whale"] / drawn - 50 / 750) < 0.02       # the cap holds


def test_no_draw_while_every_candidate_can_sit():
    params = Params()
    few = {bytes([4, i]) * 10: (i + 1) * 30 * params.min_deposit for i in range(10)}
    members, votes = draw_committee(few, bytes(32), params)
    # all sit, each with one vote per min_deposit locked, capped at 100 per identity
    assert members == tuple(sorted(few)) and votes == (30, 60, 90, 100, 100, 100, 100, 100, 100, 100)
    assert draw_committee(few, b"\x07" * 32, params) == (members, votes)      # no chance involved
    assert draw_committee({b"a" * 20: params.min_deposit - 1}, bytes(32), params) == ((), ())
    at_the_limit = {bytes([5, i]) * 10: params.min_deposit for i in range(201)}
    members, votes = draw_committee(at_the_limit, bytes(32), params)
    assert len(members) == 201 and set(votes) == {1}
    # one candidate more: 201 votes are drawn among all the votes
    crowd = {bytes([6, i // 256, i % 256, 0]) * 5: 3 * params.min_deposit for i in range(202)}
    members, votes = draw_committee(crowd, bytes(32), params)
    assert sum(votes) == 201 and len(members) < 202 and max(votes) <= 3


# ------------------------------------------------------------------------- consensus

def test_block_is_final_on_all_nodes():
    net, _, (alice, bob, _), _ = make_net(observers=1)
    net.submit(transfer(alice, bob.address, 10 * UNIT, 0, FEE, CID))
    block, commit = net.step()
    assert len(block.txs) == 1 and len(commit.votes) == 4
    assert block.header.base_fee == P.base_fee and block.header.ticket_root == EMPTY_ROOT
    assert len({n.chain.state.root() for n in net.nodes}) == 1
    assert bal(net, bob, 4) == 5_010 * UNIT
    assert bal(net, alice) == 4_990 * UNIT - P.base_fee
    assert all(n.chain.state.check_supply() for n in net.nodes)
    assert len(net.nodes[0].mempool) == 0
    st = net.nodes[0].chain.state
    assert st.burned == P.base_fee // 2 and st.ticket_pool == REWARD // 2
    proposer = st.get(block.header.proposer)
    assert proposer.balance == 10 * UNIT + (REWARD - REWARD // 2) + P.base_fee // 2


def test_liveness_with_one_of_four_offline_and_halt_with_two():
    net, _, (alice, bob, _), _ = make_net()
    down = {net.nodes[0]}
    net.submit(transfer(alice, bob.address, UNIT, 0, FEE, CID), offline=down)
    block, _ = net.step(offline=down)
    assert block.header.height == 1 and net.nodes[0].chain.height == 0
    with pytest.raises(NoQuorum):          # 2 of 4 offline: the chain stops, it never forks
        net.step(offline={net.nodes[0], net.nodes[1]})
    net.step()                             # everyone back: node 0 syncs, chain resumes
    assert {n.chain.height for n in net.nodes} == {2}
    assert len({n.chain.state.root() for n in net.nodes}) == 1


def test_lock_prevents_conflicting_block_after_lost_precommits():
    net, _, (alice, bob, _), _ = make_net()
    net.submit(transfer(alice, bob.address, UNIT, 0, FEE, CID))
    locked = {}
    original = Node.on_polka

    def spy(self, block, round_, prevotes):
        locked.setdefault("hash", block.hash)
        return original(self, block, round_, prevotes)

    Node.on_polka = spy
    try:
        block, commit = net.step(lose_precommits_in_rounds={0})
    finally:
        Node.on_polka = original
    assert commit.round >= 1 and block.hash == locked["hash"]


def test_forged_commit_and_tampered_block_rejected():
    net, vkeys, (alice, bob, _), genesis = make_net()
    net.submit(transfer(alice, bob.address, UNIT, 0, FEE, CID))
    block, commit = net.step()
    fresh = Blockchain(genesis)
    one = Commit(1, commit.round, block.hash, commit.votes[:1])
    with pytest.raises(BlockError, match="quorum"):
        fresh.commit_block(block, one)
    outsider = KeyPair.generate()
    fake = Commit(1, 0, block.hash, tuple(
        make_vote(outsider, CID, 0, 1, 0, PRECOMMIT, block.hash) for _ in range(4)))
    with pytest.raises(BlockError, match="quorum"):
        fresh.commit_block(block, fake)

    def with_header(**changes):
        return replace(block, header=replace(block.header, **changes))

    # a block whose state root lies about the result is rejected by validators
    with pytest.raises(BlockError, match="state root"):
        fresh.execute_pending(with_header(state_root=h(b"regam/test", b"lie")))
    with pytest.raises(BlockError, match="ticket root"):
        fresh.execute_pending(with_header(ticket_root=h(b"regam/test", b"lie")))
    with pytest.raises(BlockError, match="base fee"):
        fresh.execute_pending(with_header(base_fee=P.base_fee - 1))
    with pytest.raises(BlockError, match="committee"):
        fresh.execute_pending(with_header(proposer=outsider.address))
    fresh.commit_block(block, commit)      # the genuine one is accepted
    assert fresh.state.root() == net.nodes[0].chain.state.root()


def test_blocks_cannot_come_faster_than_the_block_time():
    """Rewards are paid per block, so the block time is a consensus rule."""
    net, _, _, genesis = make_net()
    block, commit = net.step()
    fresh = Blockchain(genesis)
    early = Block(replace(block.header,
                          timestamp_ms=genesis.timestamp_ms + P.block_time_ms - 1), ())
    with pytest.raises(BlockError, match="too early"):
        fresh.execute_pending(early)
    fresh.commit_block(block, commit)
    block2, _ = net.step()
    assert block2.header.timestamp_ms >= block.header.timestamp_ms + P.block_time_ms
    # a validator refuses a block dated in the future
    node = net.nodes[0]
    proposal = next(n for n in net.nodes if n.address == select_proposer(
        node.chain.validators, node.chain.tip_hash, node.chain.height + 1, 0)).propose(
            0, node.chain.tip.timestamp_ms + 3_600_000)
    voter = next(n for n in net.nodes if n.address != proposal.proposer)
    vote = voter.on_proposal(proposal, now_ms=node.chain.tip.timestamp_ms + P.block_time_ms)
    assert vote.block_hash == bytes(32)                      # prevote nil


def test_double_vote_confiscates_the_deposit():
    net, vkeys, _, _ = make_net()
    cheater = vkeys[2]
    net.step()
    height = net.nodes[0].chain.height + 1
    for label in (b"x", b"y"):
        net.broadcast_vote(make_vote(cheater, CID, 0, height, 0, PREVOTE,
                                     h(b"regam/test", label)))
    net.step()
    block, _ = net.step()
    assert len(block.evidence) == 1
    st = net.nodes[0].chain.state
    acc = st.get(cheater.address)
    assert acc.jailed and acc.stake == 0                     # the whole deposit is burned
    assert st.burned == DEPOSIT
    assert cheater.address not in net.nodes[0].chain.validators
    assert st.check_supply()
    block, _ = net.step()                  # not punished twice; 3 validators carry on
    assert not block.evidence and len(net.nodes[0].chain.validators) == 3
    # a barred identity can no longer mine
    assert net.mine() == 3


def test_honest_validator_never_double_signs():
    net, _, _, _ = make_net()
    node = net.nodes[0]
    first = node._sign(1, 0, PREVOTE, b"\x01" * 32)
    assert first is not None and first.block_hash == b"\x01" * 32
    # asked for another vote in the same step, it only ever repeats the first one
    assert node._sign(1, 0, PREVOTE, b"\x02" * 32) == first


def test_proposer_selection_and_quorum():
    a, b = b"\x01" * 20, b"\x02" * 20
    picks = [select_proposer({a: 900, b: 100}, bytes(32), height, 0) for height in range(2000)]
    assert 0.85 < picks.count(a) / len(picks) < 0.95
    seats = {bytes([i]) * 20: 1 for i in range(5)}           # one vote per seat
    picks = [select_proposer(seats, bytes(32), height, 0) for height in range(2000)]
    assert all(300 < picks.count(s) < 500 for s in seats)
    assert quorum(300) == 201 and quorum(4) == 3 and quorum(5) == 4 and quorum(101) == 68


def test_deposit_and_withdrawal_delay():
    net, _, (alice, _, _), _ = make_net(funds=3 * DEPOSIT)
    chain = net.nodes[0].chain
    net.submit(stake(alice, DEPOSIT, 0, FEE, CID))
    net.step()
    assert chain.state.get(alice.address).stake == DEPOSIT
    net.submit(unstake(alice, DEPOSIT, 1, FEE, CID))
    net.step()
    acc = chain.state.get(alice.address)
    assert acc.stake == 0 and acc.unbonding == ((DEPOSIT, chain.height + P.unbonding_blocks),)
    before = bal(net, alice)
    for _ in range(P.unbonding_blocks - 1):
        net.step()
        assert bal(net, alice) == before                     # still locked
    net.step()
    assert bal(net, alice) == before + DEPOSIT and not chain.state.get(alice.address).unbonding
    assert chain.state.check_supply()
    assert Params().unbonding_blocks * Params().block_time_ms == 21 * 24 * 3_600_000   # 21 days


# --------------------------------------------------------------------------- mempool

def test_mempool_rules():
    net, _, (alice, bob, carol), _ = make_net()
    node = net.nodes[0]
    tx = transfer(alice, bob.address, UNIT, 0, P.base_fee, CID)
    node.submit_tx(tx)
    with pytest.raises(MempoolError, match="known"):
        node.submit_tx(tx)
    with pytest.raises(MempoolError, match="already pending"):   # same nonce, same fee
        node.submit_tx(transfer(alice, carol.address, UNIT, 0, P.base_fee, CID))
    node.submit_tx(transfer(alice, carol.address, UNIT, 0, P.base_fee + 1, CID))
    assert len(node.mempool) == 1
    bad = transfer(alice, bob.address, UNIT, 1, FEE, CID)
    bad.amount = 2 * UNIT
    bad._hash = None
    with pytest.raises(MempoolError, match="signature"):
        node.submit_tx(bad)
    with pytest.raises(MempoolError, match="balance"):
        node.submit_tx(transfer(bob, alice.address, 10_000 * UNIT, 0, FEE, CID))
    with pytest.raises(MempoolError, match="far"):
        node.submit_tx(transfer(bob, alice.address, 1, 500, FEE, CID))
    with pytest.raises(MempoolError, match="fee below"):
        node.submit_tx(transfer(bob, alice.address, 1, 0, P.base_fee - 1, CID))
    with pytest.raises(MempoolError, match="deposit"):
        node.submit_tx(unstake(bob, UNIT, 0, FEE, CID))
    # first come, first served; nonces in order within a sender
    node.submit_tx(transfer(bob, alice.address, 1, 0, FEE, CID))
    node.submit_tx(transfer(alice, bob.address, 1, 1, FEE, CID))
    node.submit_tx(transfer(carol, bob.address, 1, 0, FEE, CID))
    picked = node.mempool.select(P.base_fee, 10)
    assert [(t.sender, t.nonce) for t in picked] == [
        (alice.address, 0), (bob.address, 0), (alice.address, 1), (carol.address, 0)]
    assert node.mempool.pending_nonce(alice.address) == 2
    assert [t.sender for t in node.mempool.select(P.base_fee, 2)] == [alice.address, bob.address]


def test_mempool_is_bounded():
    net, _, (alice, bob, carol), _ = make_net()
    pool = net.nodes[0].mempool
    pool.max_size = 2
    pool.add(transfer(alice, bob.address, 1, 0, FEE, CID))
    pool.add(transfer(bob, alice.address, 1, 0, FEE, CID))
    with pytest.raises(MempoolError, match="full"):
        pool.add(transfer(carol, alice.address, 1, 0, FEE, CID))
    assert len(pool) == 2


def version_1(net):
    """A network that has not taken the rule POLW2, like the mainnet today."""
    for n in net.nodes:
        n.chain.state.activations[POLW2] = NEVER


def test_mempool_ticket_rules_and_block_limit():
    params = Params(**{**P.__dict__, "max_block_tickets": 2})
    miners = [KeyPair.generate() for _ in range(5)]
    net, _, genesis = LocalNetwork.create(
        [DEPOSIT] * 4, {m.address: 5_000 * UNIT for m in miners}, params, liquid=10 * UNIT)
    version_1(net)                     # the scrypt puzzle and the genesis limit per block
    node, chain = net.nodes[0], net.nodes[0].chain
    for m in miners:
        net.submit(stake(m, params.min_deposit, 0, FEE, CID))
    net.step()
    epoch, seed = chain.mining_info()
    cheat = miners[0]
    bad = next(n.to_bytes(8, "big") for n in range(10_000)
               if not polw.verify(params, seed, cheat.public, n.to_bytes(8, "big")))
    with pytest.raises(MempoolError, match="puzzle"):
        node.submit_tx(ticket(cheat, epoch, bad, 1, FEE, CID))
    good = polw.solve(params, seed, cheat.public)
    with pytest.raises(MempoolError, match="invalid ticket was already sent"):
        node.submit_tx(ticket(cheat, epoch, good, 1, FEE, CID))   # one costly check per epoch
    with pytest.raises(MempoolError, match="another epoch"):
        node.submit_tx(ticket(miners[1], epoch + 1, bytes(8), 1, FEE, CID))
    assert net.mine(miners[1:]) == 8                           # 4 nodes + 4 light miners
    with pytest.raises(MempoolError, match="already has a ticket"):
        node.submit_tx(ticket(miners[1], epoch, polw.solve(params, seed, miners[1].public), 2, FEE, CID))
    counts = []
    while chain.state.committed_scalars()["tickets"].__len__() < 8 and len(counts) < 4:
        block, _ = net.step()
        counts.append(sum(tx.kind == TICKET for tx in block.txs))
        assert block.header.ticket_root != EMPTY_ROOT
    assert counts == [2, 2, 2, 2]                              # never more than the limit per block
    # a block carrying too many tickets is refused
    net2, _, _ = LocalNetwork.create([DEPOSIT] * 4, {}, params, liquid=10 * UNIT)
    version_1(net2)
    net2.mine()
    b1, _ = net2.step()
    assert sum(tx.kind == TICKET for tx in b1.txs) == 2
    # tickets left over when the epoch ends are dropped from the pool
    run_to_epoch(net2, 1)
    assert not net2.nodes[0].mempool.tickets


# ----------------------------------------------------------------------- persistence

def test_restart_replays_and_reverifies_chain(tmp_path):
    keys = [KeyPair.generate() for _ in range(2)]
    net, vkeys, genesis = LocalNetwork.create(
        [DEPOSIT] * 4, {k.address: 5_000 * UNIT for k in keys}, P, liquid=10 * UNIT)
    path = str(tmp_path / "chain.db")
    disk = Node(genesis, name="disk", store=SqliteStore(path))
    net.add_node(disk)
    net.submit(stake(keys[1], P.min_deposit, 0, FEE, CID))
    net.step()
    net.mine([keys[1]])
    for nonce in range(3):
        net.submit(transfer(keys[0], keys[1].address, UNIT, nonce, FEE, CID))
        net.step()
    run_to_epoch(net, 1)
    net.step()                             # an epoch boundary is part of the replay
    root, height = disk.chain.state.root(), disk.chain.height
    assert height == P.epoch_blocks + 1
    disk.chain.store.close()
    reopened = Blockchain(genesis, SqliteStore(path))
    assert reopened.height == height and reopened.state.root() == root
    assert reopened.state.check_supply()
    reopened.store.close()
    # a corrupted database is detected instead of being trusted
    db = sqlite3.connect(path)
    blob = bytearray(db.execute("SELECT block FROM blocks WHERE height = 3").fetchone()[0])
    blob[-70] ^= 1
    db.execute("UPDATE blocks SET block = ? WHERE height = 3", (bytes(blob),))
    db.commit()
    db.close()
    with pytest.raises(Exception):
        Blockchain(genesis, SqliteStore(path))


def test_batch_admission_rejects_bad_signatures():
    users = [KeyPair.generate() for _ in range(60)]
    params = Params(committee_min=4)
    net, _, genesis = LocalNetwork.create([params.min_deposit] * 4,
                                          {u.address: 10 * UNIT for u in users}, params)
    fee = params.base_fee * 10
    txs = [transfer(u, users[0].address, 1, n, fee, CID) for n in range(10) for u in users]
    txs[5].amount += 1          # break one signature inside the batch
    txs[5]._hash = None
    node = net.nodes[0]
    assert node.submit_many(txs) == len(txs) - 1
    # the sender of the bad tx has a nonce gap, so its 9 later txs wait
    net.submit_many(txs)
    block, _ = net.step()
    assert len(block.txs) == len(txs) - 10
    # a block carrying the bad transaction is refused by validators
    chain = net.nodes[1].chain
    votes = tuple(chain.tip_votes.values())
    hdr = Header(CID, 0, chain.height + 1, chain.tip_hash, Block.tx_root([txs[5]]), EMPTY_ROOT,
                 EMPTY_ROOT, EMPTY_ROOT, EMPTY_ROOT, Block.votes_root(votes), bytes(32),
                 chain.tip.timestamp_ms + params.block_time_ms,
                 block.header.proposer, chain.next_base_fee(), 1, rsvm_root=bytes(32))
    with pytest.raises(BlockError, match="signature"):
        chain.execute_pending(Block(hdr, (txs[5],), votes=votes))
