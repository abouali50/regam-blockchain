import random

import pytest

from regam import UNIT, Blockchain, KeyPair, LocalNetwork, NoQuorum, Node, Params
from regam import format_address, parse_address, stake, transfer, unstake
from regam.block import PRECOMMIT, PREVOTE, Block, Commit, Header
from regam.chain import BlockError, next_base_fee
from regam.consensus import make_vote, quorum, select_proposer
from regam.crypto import h, merkle_proof, merkle_root, verify, verify_merkle_proof
from regam.executor import apply_waves, schedule_waves, touched
from regam.mempool import MempoolError
from regam.state import State, apply_tx, verify_account_proof
from regam.storage import SqliteStore
from regam.transaction import Transaction, TxError

P = Params(unbonding_blocks=3, max_block_txs=100)
CID = P.chain_id
FEE = 10 * P.min_base_fee
STAKE = P.min_validator_stake


def make_net(n=4, users=3, params=P, observers=0, funds=1_000 * UNIT):
    keys = [KeyPair.generate() for _ in range(users)]
    net, vkeys, genesis = LocalNetwork.create(
        [STAKE] * n, {k.address: funds for k in keys}, params, observers)
    return net, vkeys, keys, genesis


def bal(net, kp, i=0):
    return net.nodes[i].chain.state.get(kp.address).balance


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
    tx = transfer(kp, other.address, 5 * UNIT, 0, FEE, CID, tip=7, data=b"memo")
    copy = Transaction.decode(tx.encode())
    assert copy.hash == tx.hash and copy.verify_signature()
    copy.amount += 1
    copy._hash = None
    assert not copy.verify_signature()
    with pytest.raises(TxError):
        Transaction.decode(tx.encode()[:-3])
    with pytest.raises(TxError):
        Transaction(CID, 1, kp.public, 0, other.address, 0, FEE, signature=tx.signature).check_static(P)


def test_state_rules_and_supply():
    a, b = KeyPair.generate(), KeyPair.generate()
    st = State(P)
    st.mut(a.address).balance = 100 * UNIT
    st.total_supply = 100 * UNIT
    base = P.min_base_fee
    tx = transfer(a, b.address, 10 * UNIT, 0, FEE, CID, tip=5)
    assert apply_tx(st, tx, base, 1) == 5
    st.mut(b.address).balance += 5   # the tip, normally credited at end of block
    assert st.get(b.address).balance == 10 * UNIT + 5
    assert st.burned == base and st.check_supply()
    with pytest.raises(TxError, match="nonce"):          # replay
        apply_tx(st, tx, base, 1)
    with pytest.raises(TxError, match="chain"):          # cross-chain replay
        apply_tx(st, transfer(a, b.address, 1, 1, FEE, CID + 1), base, 1)
    with pytest.raises(TxError, match="insufficient"):
        apply_tx(st, transfer(a, b.address, 1_000 * UNIT, 1, FEE, CID), base, 1)
    with pytest.raises(TxError, match="base fee"):
        apply_tx(st, transfer(a, b.address, 1, 1, base - 1, CID), base, 1)


def test_snapshot_revert_restores_root():
    a, b = KeyPair.generate(), KeyPair.generate()
    st = State(P)
    st.mut(a.address).balance = 100 * UNIT
    st.total_supply = 100 * UNIT
    root = st.root()
    st.snapshot()
    apply_tx(st, transfer(a, b.address, UNIT, 0, FEE, CID), P.min_base_fee, 1)
    apply_tx(st, stake(a, 20 * UNIT, 1, FEE, CID), P.min_base_fee, 1)
    apply_tx(st, unstake(a, 5 * UNIT, 2, FEE, CID), P.min_base_fee, 1)
    assert st.root() != root
    assert st.committed(a.address).nonce == 0
    st.revert()
    assert st.root() == root and st.check_supply() and not st.queue
    assert b.address not in st.accounts


def test_account_proof_for_light_clients():
    a, b = KeyPair.generate(), KeyPair.generate()
    st = State(P)
    st.mut(a.address).balance = 7
    st.total_supply = 7
    root = st.root()
    proof = st.prove(a.address)
    assert verify_account_proof(root, a.address, proof)
    assert verify_account_proof(root, b.address, st.prove(b.address))   # proof of absence
    forged = dict(proof, account=st.get(a.address).encode()[:-1] + b"\x01")
    assert not verify_account_proof(root, a.address, forged)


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
        st = State(P)
        for u in users:
            st.mut(u.address).balance = 10 * UNIT
        st.total_supply = 10 * UNIT * len(users)
        return st

    seq, par = fresh(), fresh()
    for tx in txs:
        apply_tx(seq, tx, P.min_base_fee, 1)
    apply_waves(par, txs, P.min_base_fee, 1)
    assert seq.root() == par.root()
    for wave in schedule_waves(txs):       # no account appears twice inside a wave
        keys = [k for tx in wave for k in set(touched(tx))]
        assert len(keys) == len(set(keys))


# ------------------------------------------------------------------------- consensus

def test_block_is_final_on_all_nodes():
    net, _, (alice, bob, _), _ = make_net(observers=1)
    net.submit(transfer(alice, bob.address, 10 * UNIT, 0, FEE, CID, tip=100))
    block, commit = net.step()
    assert len(block.txs) == 1 and len(commit.votes) == 4
    assert len({n.chain.state.root() for n in net.nodes}) == 1
    assert bal(net, bob, 4) == 1_010 * UNIT
    assert all(n.chain.state.check_supply() for n in net.nodes)
    assert len(net.nodes[0].mempool) == 0
    # base fee burned, block reward minted
    st = net.nodes[0].chain.state
    assert st.burned == P.min_base_fee
    assert st.get(block.header.proposer).balance == P.block_reward + 100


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
        make_vote(outsider, CID, 1, 0, PRECOMMIT, block.hash) for _ in range(4)))
    with pytest.raises(BlockError, match="quorum"):
        fresh.commit_block(block, fake)
    # a block whose state root lies about the result is rejected by validators
    hdr = block.header
    bad_hdr = Header(hdr.chain_id, hdr.height, hdr.parent_hash, hdr.tx_root, hdr.evidence_root,
                     h(b"regam/test", b"lie"), hdr.timestamp_ms, hdr.proposer, hdr.base_fee,
                     hdr.tx_count)
    with pytest.raises(BlockError, match="state root"):
        fresh.execute_pending(Block(bad_hdr, block.txs))
    fresh.commit_block(block, commit)      # the genuine one is accepted
    assert fresh.state.root() == net.nodes[0].chain.state.root()


def test_double_sign_is_slashed_and_jailed():
    net, vkeys, _, _ = make_net()
    cheater = vkeys[2]
    net.step()
    height = net.nodes[0].chain.height + 1
    for label in (b"x", b"y"):
        net.broadcast_vote(make_vote(cheater, CID, height, 0, PREVOTE, h(b"regam/test", label)))
    net.step()
    block, _ = net.step()
    assert len(block.evidence) == 1
    st = net.nodes[0].chain.state
    acc = st.get(cheater.address)
    assert acc.jailed and acc.stake == STAKE - STAKE * P.slash_bps // 10_000
    assert cheater.address not in net.nodes[0].chain.validators
    assert st.check_supply()
    block, _ = net.step()                  # not slashed twice; 3 validators carry on
    assert not block.evidence and len(net.nodes[0].chain.validators) == 3


def test_honest_validator_never_double_signs():
    net, _, _, _ = make_net()
    node = net.nodes[0]
    first = node._sign(1, 0, PREVOTE, b"\x01" * 32)
    assert first is not None
    assert node._sign(1, 0, PREVOTE, b"\x02" * 32) is None


def test_proposer_selection_follows_stake():
    a, b = b"\x01" * 20, b"\x02" * 20
    validators = {a: 900, b: 100}
    picks = [select_proposer(validators, bytes(32), height, 0) for height in range(2000)]
    assert 0.85 < picks.count(a) / len(picks) < 0.95
    assert quorum(300) == 201 and quorum(4) == 3


def test_staking_lifecycle():
    net, _, (alice, _, _), _ = make_net(funds=3 * STAKE)
    net.submit(stake(alice, STAKE, 0, FEE, CID))
    net.step()
    chain = net.nodes[0].chain
    assert alice.address in chain.validators and len(chain.validators) == 5
    net.submit(unstake(alice, STAKE, 1, FEE, CID))
    net.step()
    assert alice.address not in chain.validators
    before = bal(net, alice)
    for _ in range(P.unbonding_blocks):
        net.step()
    assert bal(net, alice) == before + STAKE and not chain.state.get(alice.address).unbonding
    assert chain.state.check_supply()


def test_base_fee_reacts_to_load():
    params = Params(max_block_txs=4)
    net, _, users, _ = make_net(users=4, params=params)
    for u in users:
        net.submit(transfer(u, users[0].address, 1, 0, 100 * params.min_base_fee, params.chain_id))
    block, _ = net.step()
    assert block.header.tx_count == 4
    chain = net.nodes[0].chain
    assert chain.next_base_fee() > params.min_base_fee          # full block: fee rises
    net.step()
    net.step()
    assert chain.next_base_fee() == params.min_base_fee         # empty blocks: back to the floor
    assert next_base_fee(params, block.header) == params.min_base_fee * 9 // 8


# --------------------------------------------------------------------------- mempool

def test_mempool_rules():
    net, _, (alice, bob, carol), _ = make_net()
    node = net.nodes[0]
    tx = transfer(alice, bob.address, UNIT, 0, FEE, CID, tip=100)
    node.submit_tx(tx)
    with pytest.raises(MempoolError, match="known"):
        node.submit_tx(tx)
    with pytest.raises(MempoolError, match="10%"):       # replace-by-fee needs a real bump
        node.submit_tx(transfer(alice, carol.address, UNIT, 0, FEE, CID, tip=105))
    node.submit_tx(transfer(alice, carol.address, UNIT, 0, FEE, CID, tip=110))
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
    # ordering: highest tip first, nonces in order within a sender
    node.submit_tx(transfer(alice, bob.address, 1, 1, FEE, CID, tip=900))
    node.submit_tx(transfer(bob, alice.address, 1, 0, FEE, CID, tip=500))
    picked = node.mempool.select(P.min_base_fee, 10)
    assert [(t.sender, t.nonce) for t in picked] == [
        (bob.address, 0), (alice.address, 0), (alice.address, 1)]


def test_mempool_eviction_when_full():
    net, _, (alice, bob, carol), _ = make_net()
    pool = net.nodes[0].mempool
    pool.max_size = 2
    pool.add(transfer(alice, bob.address, 1, 0, FEE, CID, tip=10))
    pool.add(transfer(bob, alice.address, 1, 0, FEE, CID, tip=50))
    with pytest.raises(MempoolError, match="full"):
        pool.add(transfer(carol, alice.address, 1, 0, FEE, CID, tip=5))
    pool.add(transfer(carol, alice.address, 1, 0, FEE, CID, tip=99))
    assert len(pool) == 2 and alice.address not in pool.by_sender


# ----------------------------------------------------------------------- persistence

def test_restart_replays_and_reverifies_chain(tmp_path):
    keys = [KeyPair.generate() for _ in range(2)]
    net, vkeys, genesis = LocalNetwork.create([STAKE] * 4, {k.address: 100 * UNIT for k in keys}, P)
    path = str(tmp_path / "chain.db")
    disk = Node(genesis, name="disk", store=SqliteStore(path))
    net.nodes.append(disk)
    for nonce in range(3):
        net.submit(transfer(keys[0], keys[1].address, UNIT, nonce, FEE, CID))
        net.step()
    root = disk.chain.state.root()
    disk.chain.store.close()
    reopened = Blockchain(genesis, SqliteStore(path))
    assert reopened.height == 3 and reopened.state.root() == root
    reopened.store.close()
    # a corrupted database is detected instead of being trusted
    import sqlite3
    db = sqlite3.connect(path)
    blob = bytearray(db.execute("SELECT block FROM blocks WHERE height = 2").fetchone()[0])
    blob[-70] ^= 1
    db.execute("UPDATE blocks SET block = ? WHERE height = 2", (bytes(blob),))
    db.commit()
    db.close()
    with pytest.raises(Exception):
        Blockchain(genesis, SqliteStore(path))


def test_different_params_give_a_different_chain():
    k = KeyPair.generate()
    net1, _, g1 = LocalNetwork.create([STAKE], {k.address: 1}, P)
    g2 = type(g1)(Params(chain_id=P.chain_id, slash_bps=1), g1.timestamp_ms, g1.balances, g1.validators)
    assert Blockchain(g1).genesis_hash != Blockchain(g2).genesis_hash


def test_batch_admission_rejects_bad_signatures():
    users = [KeyPair.generate() for _ in range(60)]
    net, _, genesis = LocalNetwork.create([STAKE] * 4, {u.address: 10 * UNIT for u in users}, Params())
    txs = [transfer(u, users[0].address, 1, n, FEE, CID) for n in range(10) for u in users]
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
    from regam.crypto import EMPTY_ROOT
    hdr = Header(CID, chain.height + 1, chain.tip_hash, Block.tx_root([txs[5]]), EMPTY_ROOT,
                 bytes(32), chain.tip.timestamp_ms + 1, block.header.proposer,
                 chain.next_base_fee(), 1)
    with pytest.raises(BlockError, match="signature"):
        chain.execute_pending(Block(hdr, (txs[5],)))
