"""The encrypted transport: Noise XX handshake and what the P2P layer enforces."""
import asyncio

import pytest

from regam import noise
from regam.noise import NoiseError, NoiseXX
from test_network import heights, launch, make_genesis, wait_until
from regam.service import NodeService
from test_network import FAST


def handshake(prologue_a=b"p", prologue_b=b"p"):
    a_key, b_key = noise.generate_key(), noise.generate_key()
    a, b = NoiseXX(True, a_key, prologue_a), NoiseXX(False, b_key, prologue_b)
    b.read(a.write())
    a.read(b.write())
    b.read(a.write())
    return a, b, a_key, b_key


def test_handshake_authenticates_both_sides_and_encrypts():
    a, b, a_key, b_key = handshake()
    assert a.complete and b.complete and a.handshake_hash == b.handshake_hash
    assert a.remote_static == noise.public_bytes(b_key)
    assert b.remote_static == noise.public_bytes(a_key)
    secret = b"transfer 100 REGAM"
    record = a.send_cipher.encrypt(b"", secret)
    assert secret not in record and len(record) == len(secret) + 16
    assert b.recv_cipher.decrypt(b"", record) == secret
    assert a.recv_cipher.decrypt(b"", b.send_cipher.encrypt(b"", b"pong")) == b"pong"


def test_tampering_replay_and_reordering_are_rejected():
    a, b, _, _ = handshake()
    a.send_cipher.encrypt(b"", b"one")
    second = a.send_cipher.encrypt(b"", b"two")
    with pytest.raises(NoiseError):                       # out of order
        b.recv_cipher.decrypt(b"", second)
    a, b, _, _ = handshake()
    record = bytearray(a.send_cipher.encrypt(b"", b"pay bob"))
    record[0] ^= 1
    with pytest.raises(NoiseError):                       # one flipped bit
        b.recv_cipher.decrypt(b"", bytes(record))
    a, b, _, _ = handshake()
    record = a.send_cipher.encrypt(b"", b"pay bob")
    assert b.recv_cipher.decrypt(b"", record) == b"pay bob"
    with pytest.raises(NoiseError):                       # replay of a valid record
        b.recv_cipher.decrypt(b"", record)


def test_handshake_fails_across_networks_and_on_garbage():
    with pytest.raises(NoiseError):                       # different genesis in the prologue
        handshake(b"network-A", b"network-B")
    b = NoiseXX(False, noise.generate_key())
    with pytest.raises(NoiseError):
        b.read(b"short")
    with pytest.raises(NoiseError):                       # responder cannot speak first
        NoiseXX(False, noise.generate_key()).write()
    with pytest.raises(NoiseError):                       # all-zero (low-order) public key
        a = NoiseXX(True, noise.generate_key())
        a.write()
        a.read(bytes(96))


def test_handshake_is_hybrid_post_quantum():
    """The session keys also depend on an ML-KEM-768 exchange: its public key goes in
    the first message, its ciphertext (encrypted) in the second, and changing a
    single byte of that ciphertext makes the handshake fail."""
    a, b = NoiseXX(True, noise.generate_key(), b"p"), NoiseXX(False, noise.generate_key(), b"p")
    m1 = a.write()
    assert len(m1) == noise.DH_LEN + noise.KEM_PUB_LEN + 0    # e, e1 (no key yet), no payload
    b.read(m1)
    m2 = bytearray(b.write())
    assert len(m2) == noise.DH_LEN + (noise.KEM_CT_LEN + 16) + (noise.DH_LEN + 16) + 16
    m2[noise.DH_LEN + 100] ^= 1                                # inside the ML-KEM ciphertext
    with pytest.raises(NoiseError):
        a.read(bytes(m2))
    # the hybrid and the classic handshakes never agree on keys
    a, b = NoiseXX(True, noise.generate_key(), b"p"), NoiseXX(False, noise.generate_key(), b"p",
                                                               hybrid=False)
    with pytest.raises(NoiseError):
        b.read(a.write())
        a.read(b.write())


def test_interoperates_with_reference_implementation():
    """Cross-check the Noise machinery (classic XX pattern) against the independent
    `noiseprotocol` package; the hybrid pattern reuses the very same code."""
    """Cross-check against the independent `noiseprotocol` package."""
    pytest.importorskip("noise.connection")
    from noise.connection import Keypair, NoiseConnection
    for we_initiate in (True, False):
        our_key, their_key = noise.generate_key(), noise.generate_key()
        ours = NoiseXX(we_initiate, our_key, b"regam-test", hybrid=False)
        theirs = NoiseConnection.from_name(noise.CLASSIC_NAME)
        theirs.set_prologue(b"regam-test")
        theirs.set_keypair_from_private_bytes(Keypair.STATIC, noise.key_to_bytes(their_key))
        if we_initiate:
            theirs.set_as_responder()
            theirs.start_handshake()
            theirs.read_message(ours.write())
            ours.read(bytes(theirs.write_message()))
            theirs.read_message(ours.write())
        else:
            theirs.set_as_initiator()
            theirs.start_handshake()
            ours.read(bytes(theirs.write_message()))
            theirs.read_message(ours.write())
            ours.read(bytes(theirs.write_message()))
        assert ours.complete and theirs.handshake_finished
        assert ours.remote_static == noise.public_bytes(their_key)
        assert bytes(theirs.get_handshake_hash()) == ours.handshake_hash
        for i in range(3):
            msg = b"block %d" % i
            assert bytes(theirs.decrypt(ours.send_cipher.encrypt(b"", msg))) == msg
            assert ours.recv_cipher.decrypt(b"", bytes(theirs.encrypt(msg))) == msg


def test_pinning_allow_list_and_plaintext_clients():
    async def scenario():
        genesis, vkeys, _ = make_genesis()
        nodes = await launch(genesis, vkeys[:3])
        extra = []
        try:
            await wait_until(lambda: min(heights(nodes)) >= 2)
            target = nodes[0]
            # 1. pinned to the wrong node key: connection refused (anti man-in-the-middle)
            wrong = NodeService(genesis, None, timing=FAST)
            await wrong.start()
            extra.append(wrong)
            wrong.p2p.add_peer("127.0.0.1", target.p2p.port, noise.public_bytes(noise.generate_key()))
            # 2. pinned to the right key: accepted
            right = NodeService(genesis, None, timing=FAST)
            await right.start()
            extra.append(right)
            right.p2p.add_peer("127.0.0.1", target.p2p.port, target.node_id)
            await wait_until(lambda: right.p2p.peer_count() == 1 and right.node.chain.height >= 2)
            assert wrong.p2p.peer_count() == 0 and wrong.node.chain.height == 0
            # 3. allow-list: a node that only accepts one key refuses everyone else
            closed = NodeService(genesis, None, timing=FAST, allowed_peers=[right.node_id])
            await closed.start()
            extra.append(closed)
            wrong.p2p.add_peer("127.0.0.1", closed.p2p.port)
            right.p2p.add_peer("127.0.0.1", closed.p2p.port)
            await wait_until(lambda: closed.p2p.peer_count() == 1)
            await asyncio.sleep(0.4)
            assert list(closed.p2p.peers) == [right.node_id]
            # 4. a client that does not speak the protocol gets nothing and is dropped
            before = target.p2p.peer_count()
            reader, writer = await asyncio.open_connection("127.0.0.1", target.p2p.port)
            writer.write(b"\x00\x40" + b"GET / HTTP/1.1\r\n".ljust(64, b"x"))
            assert await asyncio.wait_for(reader.read(1000), 6) == b""   # dropped at once
            writer.close()
            assert target.p2p.peer_count() == before
            mark = max(heights(nodes))
            await wait_until(lambda: min(heights(nodes)) >= mark + 2)   # chain unaffected
        finally:
            for s in nodes + extra:
                await s.stop()

    asyncio.run(scenario())


def test_nothing_readable_on_the_wire():
    """Relay a node's connection through a recording proxy: the bytes an
    eavesdropper captures contain neither the transaction nor its memo."""
    from regam import UNIT, Params, transfer

    async def scenario():
        genesis, vkeys, (alice, bob) = make_genesis()
        nodes = await launch(genesis, vkeys[:3])
        target = nodes[0]
        captured = bytearray()

        async def pipe(reader, writer):
            try:
                while data := await reader.read(65536):
                    captured.extend(data)
                    writer.write(data)
            except (ConnectionError, OSError):
                pass
            finally:
                writer.close()

        async def relay(reader, writer):
            up_reader, up_writer = await asyncio.open_connection("127.0.0.1", target.p2p.port)
            await asyncio.gather(pipe(reader, up_writer), pipe(up_reader, writer))

        proxy = await asyncio.start_server(relay, "127.0.0.1", 0)
        client = NodeService(genesis, None, timing=FAST)
        await client.start()
        try:
            client.p2p.add_peer("127.0.0.1", proxy.sockets[0].getsockname()[1], target.node_id)
            await wait_until(lambda: client.p2p.peer_count() == 1)
            memo = b"SECRET-MEMO-REGAM-0123456789"
            p = Params()
            tx = transfer(alice, bob.address, 3 * UNIT, 0, 10 * p.base_fee, p.chain_id, payload=memo)
            client.submit_tx(tx)      # reaches the validators only through the proxy
            await wait_until(lambda: target.node.chain.state.committed(bob.address).balance
                             == 5_003 * UNIT)
            await wait_until(lambda: client.node.chain.state.committed(bob.address).balance
                             == 5_003 * UNIT)
            assert len(captured) > 1000
            for secret in (memo, tx.signature, tx.sender_pub, bob.address, tx.hash,
                           genesis.params.chain_id.to_bytes(4, "big") + genesis.header(
                               genesis.build_state()).hash):
                assert secret not in captured
        finally:
            proxy.close()
            for s in nodes + [client]:
                await s.stop()

    asyncio.run(scenario())
