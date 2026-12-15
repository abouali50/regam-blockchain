"""Light mining, version 2 (rule POLW2): the Equihash puzzle and the random beacon
that draws the committee (polw.py, beacon.py). Author: Aziz Mernissi."""
import time

import pytest

from regam import UNIT, KeyPair, LocalNetwork, Params, beacon, polw, stake, ticket
from regam.config import epoch_of, is_epoch_start
from regam.crypto import h
from regam.state import State, apply_tx, draw_committee
from regam.transaction import TxError, ticket_len
from regam.upgrades import (CALL_TOKENS, CONTRACT_RECEIPTS, CONTRACTS, MANDATE_LOCK, NEVER, POLW2,
                            POLW2_BLOCK_TICKETS, TOKENS, activation_heights)

P = Params(epoch_blocks=5, committee_min=4, max_block_txs=100, puzzle_log_n=4, puzzle_r=1,
           puzzle_bits=2)
CID = P.chain_id
FEE = P.base_fee * P.max_fee_multiplier
MAINNET = bytes.fromhex("0568fed9d5d2378f056064cd9a5ba1a59536f775bf0b273016557c9d8ff16bcd")


# ---------------------------------------------------------------- the puzzle
def test_equihash_mainnet_size_solves_in_seconds_and_checks_in_microseconds():
    p = Params()                                      # the mainnet genesis: c = 16, n = 96
    assert polw.eq_c(p) == 16 and polw.solution_len(p) == 68 and polw.proof_len(p) == 76
    seed, addr = h(b"regam/test", b"seed"), KeyPair.generate().address
    started = time.perf_counter()
    proof = polw.solve2(p, seed, addr)
    solve_s = time.perf_counter() - started
    started = time.perf_counter()
    for _ in range(200):
        assert polw.verify2(p, seed, addr, proof)
    check_s = (time.perf_counter() - started) / 200
    assert check_s < 0.002 and check_s * 1000 < solve_s      # a thousand times cheaper at least
    # tied to the identity and to the epoch
    assert not polw.verify2(p, seed, KeyPair.generate().address, proof)
    assert not polw.verify2(p, h(b"regam/test", b"other"), addr, proof)


def test_equihash_refuses_every_forgery():
    c = polw.eq_c(P)
    seed, addr = h(b"regam/test", b"s"), KeyPair.generate().address
    proof = polw.solve2(P, seed, addr)
    assert polw.verify2(P, seed, addr, proof)
    nonce, sol = proof[:8], proof[8:]
    header = polw.eq_header(seed, addr, nonce)
    indices = polw.unpack(c, sol)
    assert polw.eq_verify(c, header, indices) and polw.pack(c, indices) == sol
    swapped = indices[16:] + indices[:16]               # the same set in another order
    assert not polw.eq_verify(c, header, swapped)
    repeated = indices[:1] * 2 + indices[2:]
    assert not polw.eq_verify(c, header, repeated)
    assert not polw.eq_verify(c, header, indices[:-1] + [(indices[-1] + 1) % (1 << (c + 1))])
    assert not polw.verify2(P, seed, addr, proof[:-1])
    assert not polw.verify2(P, seed, addr, bytes(8) + sol)         # another instance
    for i in range(len(proof)):                        # any flipped bit is caught
        bad = bytearray(proof)
        bad[i] ^= 0x10
        assert not polw.verify2(P, seed, addr, bytes(bad))


# ---------------------------------------------------------------- the beacon
def test_hash_onion_reveals_one_value_per_epoch():
    seed = bytes(range(32))
    part = beacon.part(seed, None, 7)                   # no chain yet: an anchor
    assert part[0] == beacon.ANCHOR and part[1:] == beacon.anchor_value(seed, 7)
    onion = (7, 7, part[1:])
    for epoch in (8, 9, 12):                            # every value leads back to the last one
        part = beacon.part(seed, onion, epoch)
        assert part[0] == beacon.REVEAL
        beacon.check(onion, epoch, part[0], part[1:])
        with pytest.raises(beacon.BeaconError):         # no other value fits
            beacon.check(onion, epoch, beacon.REVEAL, h(b"regam/test", part[1:]))
        onion = (7, epoch, part[1:])
    with pytest.raises(beacon.BeaconError):              # the same epoch twice
        beacon.check(onion, 12, beacon.REVEAL, part[1:])
    late = 12 + beacon.MAX_GAP + 1                      # too long without a reveal: anchor again
    assert not beacon.can_reveal(onion, late) and beacon.part(seed, onion, late)[0] == beacon.ANCHOR
    worn = (0, beacon.ONION_LENGTH - 1, bytes(32))      # a chain used up: anchor again
    assert not beacon.can_reveal(worn, beacon.ONION_LENGTH)
    # a new chain for every anchor: what was shown before says nothing of it
    assert beacon.anchor_value(seed, 7) != beacon.anchor_value(seed, 8)


def _miner_state(*miners, rule=True):
    st = State(P)
    if not rule:
        st.activations = {POLW2: NEVER}
    for kp in miners:
        st.mut(kp.address).balance = 5_000 * UNIT
        st.total_supply += 5_000 * UNIT
    return st


def _ticket2(kp, st, epoch, nonce, seed, candidate=False, part=None):
    proof = polw.solve2(P, seed, kp.address)
    if part is None:
        part = beacon.part(kp.seed(), beacon.read_onion(st.record(beacon.onion_key(kp.address))),
                           epoch)
    return ticket(kp, epoch, proof + part, nonce, FEE, CID, candidate=candidate)


def test_tickets_carry_the_beacon_and_the_draw_uses_it():
    a, b = KeyPair.generate(), KeyPair.generate()
    st = _miner_state(a, b)
    base = P.base_fee
    seed0 = h(b"regam/test", b"block 0")
    st.begin_block(1, seed0)
    for kp in (a, b):
        apply_tx(st, stake(kp, P.min_deposit, 0, FEE, CID), base, 1)
    # the first ticket anchors the chain: nothing goes into the beacon yet
    apply_tx(st, _ticket2(a, st, 0, 1, seed0), base, 1)
    assert beacon.read_onion(st.record(beacon.onion_key(a.address)))[:2] == (0, 0)
    assert beacon.read_beacon(st.record(beacon.BEACON_KEY)) == (beacon.ZERO, beacon.ZERO)
    st.end_block(b.address, 0, 1)
    # epoch 1: a reveals, b anchors; only a's value is folded in
    seed1 = h(b"regam/test", b"block 5")
    st.begin_block(P.epoch_blocks + 1, seed1)
    rolled = beacon.read_beacon(st.record(beacon.BEACON_KEY))[0]
    assert rolled == beacon.roll(beacon.ZERO, 0, beacon.ZERO)       # never a block hash
    t = _ticket2(a, st, 1, 2, seed1)
    apply_tx(st, t, base, P.epoch_blocks + 1)
    value = t.ticket_proof[-32:]
    apply_tx(st, _ticket2(b, st, 1, 1, seed1), base, P.epoch_blocks + 1)
    mix = beacon.read_beacon(st.record(beacon.BEACON_KEY))[1]
    assert mix == beacon.contribution(a.address, 1, value)
    st.end_block(b.address, 0, P.epoch_blocks + 1)
    st.begin_block(2 * P.epoch_blocks + 1, h(b"regam/test", b"any block"))
    expected = beacon.roll(rolled, 1, mix)
    assert beacon.read_beacon(st.record(beacon.BEACON_KEY)) == (expected, beacon.ZERO)


def test_the_proposer_cannot_steer_the_draw_any_more():
    """Before POLW2 the hash of the last block of an epoch draws the next committee:
    a proposer that tries other block contents changes the draw. With the beacon,
    the same tickets give the same draw whatever the blocks were."""
    params = Params(committee_min=2, committee_max=3)
    cands = {KeyPair.generate().address: 5 * params.min_deposit for _ in range(6)}
    draws = {draw_committee(cands, h(b"regam/test", bytes([i])), params) for i in range(20)}
    assert len(draws) > 1                                   # the seed decides the draw
    seeds = set()
    for last_block in (b"one content", b"another content"):
        st = State(P)
        st.begin_block(1, h(b"regam/test", b"genesis"))
        st.end_block(KeyPair.generate().address, 0, 1)
        st.begin_block(P.epoch_blocks + 1, h(b"regam/test", last_block))
        seeds.add(beacon.read_beacon(st.record(beacon.BEACON_KEY))[0])
    assert len(seeds) == 1


def test_wrong_tickets_are_refused():
    a = KeyPair.generate()
    st = _miner_state(a)
    base = P.base_fee
    seed = h(b"regam/test", b"seed")
    st.begin_block(1, seed)
    apply_tx(st, stake(a, P.min_deposit, 0, FEE, CID), base, 1)
    with pytest.raises(TxError, match="no chain to reveal"):        # a reveal before any anchor
        apply_tx(st, _ticket2(a, st, 0, 1, seed, part=bytes([beacon.REVEAL]) + bytes(32)), base, 1)
    with pytest.raises(TxError, match="puzzle"):                      # someone else's solution
        other = polw.solve2(P, seed, KeyPair.generate().address)
        apply_tx(st, ticket(a, 0, other + beacon.part(a.seed(), None, 0), 1, FEE, CID), base, 1)
    v1 = ticket(a, 0, polw.solve(P, seed, a.public), 1, FEE, CID)
    with pytest.raises(TxError, match="malformed"):                    # the old form, after the rule
        v1.check_static(P, polw2=True)
    v1.check_static(P, polw2=False)
    v2 = _ticket2(a, st, 0, 1, seed)
    assert len(v2.payload) == ticket_len(P, True)
    with pytest.raises(TxError, match="malformed"):                    # the new form, before it
        v2.check_static(P, polw2=False)
    v2.check_static(P, polw2=True)
    apply_tx(st, v2, base, 1)
    st.end_block(a.address, 0, 1)
    seed1 = h(b"regam/test", b"seed1")
    st.begin_block(P.epoch_blocks + 1, seed1)
    fake = _ticket2(a, st, 1, 2, seed1, part=bytes([beacon.REVEAL]) + h(b"regam/test", b"x"))
    with pytest.raises(TxError, match="does not follow"):
        apply_tx(st, fake, base, P.epoch_blocks + 1)


def test_before_the_rule_nothing_changes():
    a = KeyPair.generate()
    st = _miner_state(a, rule=False)
    seed = h(b"regam/test", b"seed")
    st.begin_block(1, seed)
    apply_tx(st, stake(a, P.min_deposit, 0, FEE, CID), P.base_fee, 1)
    apply_tx(st, ticket(a, 0, polw.solve(P, seed, a.public), 1, FEE, CID), P.base_fee, 1)
    st.end_block(a.address, 0, 1)
    st.begin_block(P.epoch_blocks + 1, h(b"regam/test", b"next"))
    assert st.record(beacon.BEACON_KEY) is None and st.record(beacon.onion_key(a.address)) is None


def test_the_mainnet_switches_at_the_first_block_of_epoch_291():
    """Decided on 15 December 2026. The block opens an epoch: the committee drawn there
    already follows the rule (the switch itself: tests/test_bascule_polw2.py)."""
    mainnet = Params()
    switch = activation_heights(MAINNET)[POLW2]
    assert switch == 523_801
    assert is_epoch_start(mainnet, switch) and epoch_of(mainnet, switch) == 291
    # the rules the mainnet already has started before it; the others are still not scheduled
    heights = activation_heights(MAINNET)
    assert heights[MANDATE_LOCK] < heights[TOKENS] < switch
    assert all(heights[rule] == NEVER for rule in (CONTRACTS, CONTRACT_RECEIPTS, CALL_TOKENS))
    assert activation_heights(h(b"regam/test", b"a new network"))[POLW2] == 0


# ---------------------------------------------------------------- a whole network
def test_a_network_mines_version_2_tickets_and_builds_the_beacon():
    users = [KeyPair.generate() for _ in range(3)]
    net, vkeys, genesis = LocalNetwork.create([10 * P.min_deposit] * 4,
                                              {k.address: 5_000 * UNIT for k in users}, P,
                                              liquid=10 * UNIT)
    chain = net.nodes[0].chain
    assert chain.puzzle_version() == 2 and chain.ticket_cap(1) == POLW2_BLOCK_TICKETS
    for i, kp in enumerate(users):
        net.submit(stake(kp, P.min_deposit, 0, FEE, CID))
    net.step()
    seen = []
    for _ in range(3 * P.epoch_blocks):
        net.mine(extra_keys=users)
        net.step()
        seen.append(beacon.read_beacon(chain.state.record(beacon.BEACON_KEY))[0])
    # every identity mined in each epoch, anchoring then revealing
    for kp in users + vkeys:
        onion = chain.onion_of(kp.address)
        assert onion is not None and onion[1] == epoch_of(P, chain.height)
        assert onion[1] > onion[0]                         # it has revealed since its anchor
    assert len(set(seen)) >= 3                             # the beacon moved at each epoch
    # all nodes agree
    assert len({n.chain.state.root() for n in net.nodes}) == 1
