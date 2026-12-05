"""Security review of December 2026: one test per attack, kept so it never comes back.

Each test plays the attacker. A test that fails means the attack works again.
"""
import asyncio

from regam import UNIT, Genesis, KeyPair, transfer
from regam.block import PREVOTE, Vote
from regam.chain import BlockError, Blockchain
from regam.consensus import make_vote
from regam.crypto import SIG_LEN
from regam.guard import Guard
from regam.p2p import MSG_TX, MSG_VOTE
from regam.service import NodeService
from regam.transaction import Transaction

from test_network import FAST, P, make_genesis, wait_until

FEE = P.base_fee * P.max_fee_multiplier


def forged_copy(tx: Transaction) -> Transaction:
    """Same content, same tx id, but a signature its sender never made."""
    bad = bytes(SIG_LEN)
    return Transaction(tx.chain_id, tx.kind, tx.sender_pub, tx.nonce, tx.to, tx.amount, tx.fee,
                       tx.payload_type, tx.payload, bad)


def test_block_with_a_forged_signature_is_refused_even_if_the_tx_is_known():
    """Attack: a proposer copies a transaction every node has already verified, swaps
    its signature for garbage and puts it in a block. Before the fix, nodes that had
    the transaction in their signature cache accepted the block, and every node that
    later replayed the chain from disk rejected it: the chain could not restart."""
    genesis, vkeys, (alice, bob) = make_genesis()
    honest = Blockchain(genesis)
    attacker = Blockchain(genesis)
    good = transfer(alice, bob.address, 5 * UNIT, 0, FEE, P.chain_id)
    assert honest.verify_tx_sig(good)               # the honest node knows the real tx
    bad = forged_copy(good)
    assert bad.hash == good.hash and not bad.verify_signature()
    block = attacker.build_block([bad], [], vkeys[0].address,
                                 genesis.timestamp_ms + P.block_time_ms)
    assert block.txs == (bad,)
    try:
        honest.execute_pending(block)
        assert False, "a block with a forged signature was accepted"
    except BlockError as e:
        assert "signature" in str(e)
    # the real transaction in the same place is of course accepted
    honest.drop_pending()
    real = Blockchain(genesis).build_block([good], [], vkeys[0].address,
                                          genesis.timestamp_ms + P.block_time_ms)
    honest.execute_pending(real)


def _pair(genesis, vkeys, guard):
    target = NodeService(genesis, vkeys[0], timing=FAST, guard=guard, discover=False)
    peer = NodeService(genesis, None, timing=FAST, discover=False)
    return target, peer


def test_peer_sending_forged_transactions_is_cut_off():
    """Attack: flood a node with transactions whose signatures are garbage, so that
    it spends its CPU on post-quantum verifications. An honest node relays only
    what it verified, so one forged signature is enough to cut the peer off."""
    async def scenario():
        genesis, vkeys, (alice, bob) = make_genesis()
        guard = Guard(exempt_loopback=False)
        target, peer = _pair(genesis, vkeys, guard)
        await target.start()
        await peer.start()
        try:
            peer.p2p.add_peer("127.0.0.1", target.p2p.port)
            await wait_until(lambda: peer.p2p.peer_count() == 1)
            good = transfer(alice, bob.address, UNIT, 0, FEE, P.chain_id)
            next(iter(peer.p2p.peers.values()))[0].send(MSG_TX, forged_copy(good).encode())
            await wait_until(lambda: target.p2p.peer_count() == 0)
            assert guard._score.get("127.0.0.1", (0,))[0] > 0
            assert len(target.node.mempool) == 0
        finally:
            await peer.stop()
            await target.stop()

    asyncio.run(scenario())


def test_peer_sending_a_forged_vote_is_cut_off_but_late_votes_are_not():
    async def scenario():
        genesis, vkeys, _ = make_genesis()
        guard = Guard(exempt_loopback=False)
        target, peer = _pair(genesis, vkeys, guard)
        await target.start()
        await peer.start()
        try:
            peer.p2p.add_peer("127.0.0.1", target.p2p.port)
            await wait_until(lambda: peer.p2p.peer_count() == 1)
            conn = next(iter(peer.p2p.peers.values()))[0]
            # a genuine vote of another validator for a past height: ignored, not punished
            late = make_vote(vkeys[1], P.chain_id, 0, 1, 7, PREVOTE, bytes(32))
            conn.send(MSG_VOTE, late.encode())
            await asyncio.sleep(0.4)
            assert peer.p2p.peer_count() == 1
            # the same vote with a forged signature: cut off
            forged = Vote(late.chain_id, late.shard_id, late.height, late.round + 1, late.kind,
                          late.block_hash, late.validator, bytes(SIG_LEN))
            conn.send(MSG_VOTE, forged.encode())
            await wait_until(lambda: target.p2p.peer_count() == 0)
        finally:
            await peer.stop()
            await target.stop()

    asyncio.run(scenario())


def test_chain_replays_from_disk_after_many_blocks(tmp_path):
    """The property the first attack broke: whatever was accepted can be replayed."""
    from regam.network import LocalNetwork
    from regam.storage import SqliteStore
    net, keys, genesis = LocalNetwork.create([10 * P.min_deposit] * 4,
                                             {KeyPair.generate().address: UNIT}, P, liquid=UNIT)
    node = net.nodes[0]
    store_path = str(tmp_path / "chain.db")
    store = SqliteStore(store_path)
    for _ in range(5):
        block, commit = net.step()
        store.append(block.header.height, block.encode(), commit.encode())
    store.close()
    again = Blockchain(genesis, SqliteStore(store_path))
    assert again.height == 5 and again.tip_hash == node.chain.tip_hash
    again.store.close()
