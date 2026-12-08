"""Version 0.9: rate limits, bans, peer discovery, API limits."""
import asyncio

import regam.p2p as p2p
import regam.rpc as rpc
from regam.guard import BAN_SCORE, FAULT_BAD_MESSAGE, Guard, TokenBucket
from regam.p2p import MSG_TX, decode_peers, encode_peers
from regam.service import NodeService

from test_network import FAST, http, launch, make_genesis, wait_until, heights


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def test_token_bucket_refills_at_its_rate():
    clock = Clock()
    b = TokenBucket(rate=2, burst=4, clock=clock)
    assert all(b.take() for _ in range(4)) and not b.take()
    clock.t += 1.0
    assert b.take() and b.take() and not b.take()


def test_guard_scores_fade_and_bans_double():
    clock = Clock()
    g = Guard(ban_seconds=60, max_ban_seconds=200, clock=clock)
    ip = "203.0.113.7"
    # three bad messages, spread over time, are forgotten: the score fades
    for _ in range(3):
        assert not g.fault(ip, FAULT_BAD_MESSAGE)
        clock.t += 60
    assert not g.is_banned(ip)
    # four in a row reach the threshold
    for i in range(BAN_SCORE // FAULT_BAD_MESSAGE):
        banned = g.fault(ip, FAULT_BAD_MESSAGE)
    assert banned and g.is_banned(ip)
    clock.t += 61
    assert not g.is_banned(ip)
    g.fault(ip, BAN_SCORE)                       # second ban: twice as long
    clock.t += 100
    assert g.is_banned(ip)
    clock.t += 21
    assert not g.is_banned(ip)
    g.fault(ip, BAN_SCORE)                       # third: capped at the ceiling
    assert 199 < g.banned()[ip] <= 200


def test_guard_never_bans_loopback_or_configured_peers():
    g = Guard(trusted={"198.51.100.1"})
    for ip in ("127.0.0.1", "::1", "198.51.100.1"):
        assert not g.fault(ip, 10 * BAN_SCORE) and not g.is_banned(ip)
        assert all(g.allow(ip, "x", 1, 1) for _ in range(5))


def test_peers_message_round_trip_and_limits():
    entries = [(bytes([i]) * 32, f"10.0.0.{i}", 26600 + i) for i in range(5)]
    assert decode_peers(encode_peers(entries)) == entries
    try:
        decode_peers(encode_peers([(b"\x01" * 32, "a", 1)] * 65))
        assert False, "too many addresses accepted"
    except ValueError:
        pass


def test_invalid_messages_get_an_address_banned():
    async def scenario():
        genesis, vkeys, _ = make_genesis()
        guard = Guard(exempt_loopback=False)
        target = NodeService(genesis, vkeys[0], timing=FAST, guard=guard, discover=False)
        await target.start()
        bad = NodeService(genesis, None, timing=FAST, discover=False)
        await bad.start()
        try:
            for _ in range(BAN_SCORE // FAULT_BAD_MESSAGE + 1):   # the score fades meanwhile
                bad.p2p.add_peer("127.0.0.1", target.p2p.port)
                await wait_until(lambda: bad.p2p.peer_count() == 1)
                next(iter(bad.p2p.peers.values()))[0].send(MSG_TX, b"\x00garbage")
                await wait_until(lambda: bad.p2p.peer_count() == 0)
                for t in list(bad.p2p._tasks):
                    t.cancel()
            assert guard.is_banned("127.0.0.1")
            bad.p2p.add_peer("127.0.0.1", target.p2p.port)
            await asyncio.sleep(0.5)
            assert bad.p2p.peer_count() == 0 and target.p2p.peer_count() == 0
        finally:
            await bad.stop()
            await target.stop()

    asyncio.run(scenario())


def test_flooding_peer_is_cut_off_and_banned(monkeypatch):
    monkeypatch.setattr(p2p, "MSG_RATE", 10)
    monkeypatch.setattr(p2p, "MSG_BURST", 40)

    async def scenario():
        genesis, vkeys, _ = make_genesis()
        guard = Guard(exempt_loopback=False)
        target = NodeService(genesis, vkeys[0], timing=FAST, guard=guard, discover=False)
        await target.start()
        flood = NodeService(genesis, None, timing=FAST, discover=False)
        await flood.start()
        try:
            flood.p2p.add_peer("127.0.0.1", target.p2p.port)
            await wait_until(lambda: flood.p2p.peer_count() == 1)
            peer = next(iter(flood.p2p.peers.values()))[0]
            for _ in range(200):
                peer.send(p2p.MSG_STATUS, (0).to_bytes(8, "big"))
            await wait_until(lambda: guard.is_banned("127.0.0.1"))
            await wait_until(lambda: target.p2p.peer_count() == 0)
        finally:
            await flood.stop()
            await target.stop()

    asyncio.run(scenario())


def test_nodes_discover_each_other_from_one_address():
    async def scenario():
        genesis, vkeys, _ = make_genesis()
        nodes = []
        for k in vkeys:
            svc = NodeService(genesis, k, timing=FAST, discover_every=0.2, p2p_port=0)
            await svc.start()
            svc.p2p.public_addr = ("127.0.0.1", svc.p2p.port)
            nodes.append(svc)
        first = nodes[0]
        for svc in nodes[1:]:                       # everyone knows only the first node
            svc.p2p.add_peer("127.0.0.1", first.p2p.port, first.node_id)
        newcomer = NodeService(genesis, None, timing=FAST, discover_every=0.2, target_peers=8)
        await newcomer.start()
        try:
            newcomer.p2p.add_peer("127.0.0.1", first.p2p.port, first.node_id)
            # the newcomer learns every validator from the first node and dials them
            await wait_until(lambda: newcomer.p2p.peer_count() == 4, timeout=30)
            # so do the validators among themselves: a full mesh from a single address
            await wait_until(lambda: all(n.p2p.peer_count() >= 4 for n in nodes), timeout=30)
            await wait_until(lambda: min(heights(nodes + [newcomer])) >= 3)
            # the first node goes away: the network keeps going without it
            await first.stop()
            nodes.remove(first)
            h = newcomer.node.chain.height
            await wait_until(lambda: newcomer.node.chain.height >= h + 3, timeout=30)
            status, body = await http(nodes[0].rpc.port, "/peers")
            assert status == 200 and body["known_addresses"] >= 3
        finally:
            for svc in nodes + [newcomer]:
                await svc.stop()

    asyncio.run(scenario())


def test_strangers_cannot_point_us_at_private_addresses():
    async def scenario():
        genesis, _, _ = make_genesis()
        svc = NodeService(genesis, None, timing=FAST, discover=False)

        class FakePeer:
            ip = "185.10.20.9"
            node_id = b"\x05" * 32

        entries = [(b"\x01" * 32, "127.0.0.1", 26600), (b"\x02" * 32, "10.0.0.2", 26600),
                   (b"\x03" * 32, "185.10.20.4", 26600), (b"\x04" * 32, "bad host!", 1),
                   (svc.p2p.node_id, "185.10.20.5", 26600)]
        assert svc.p2p._learn(FakePeer(), encode_peers(entries)) == 1
        assert list(svc.p2p.book) == [b"\x03" * 32]
        svc.node.chain.store.close()

    asyncio.run(scenario())


def test_address_book_survives_a_restart(tmp_path):
    async def scenario():
        genesis, vkeys, _ = make_genesis()
        home = str(tmp_path / "n")
        svc = NodeService(genesis, None, home=home, timing=FAST)
        await svc.start()
        svc.p2p.book[b"\x07" * 32] = {"host": "198.51.100.7", "port": 26600, "seen": 2e9,
                                      "fails": 0, "next": 0.0}
        await svc.stop()
        again = NodeService(genesis, None, home=home, timing=FAST)
        assert again.p2p.book[b"\x07" * 32]["host"] == "198.51.100.7"
        again.node.chain.store.close()

    asyncio.run(scenario())


def test_api_answers_429_beyond_its_rate(monkeypatch):
    monkeypatch.setattr(rpc, "READ_RATE", 1)
    monkeypatch.setattr(rpc, "READ_BURST", 5)

    async def scenario():
        genesis, vkeys, _ = make_genesis()
        svc = NodeService(genesis, vkeys[0], timing=FAST, guard=Guard(exempt_loopback=False))
        await svc.start()
        try:
            codes = [(await http(svc.rpc.port, "/status"))[0] for _ in range(8)]
            assert codes[:5] == [200] * 5 and 429 in codes[5:]
        finally:
            await svc.stop()

    asyncio.run(scenario())


def test_address_index_is_idempotent_and_newest_first(tmp_path):
    from regam.storage import MemoryStore, SqliteStore
    for store in (MemoryStore(), SqliteStore(str(tmp_path / "chain.db"))):
        a, b = b"\x01" * 32, b"\x02" * 32
        store.index(1, [(a, 0), (b, 0)])
        store.index(2, [(a, 0), (a, 1)])
        store.index(2, [(a, 5)])                 # a replay of a block already indexed
        assert store.history(a, 10, 100) == [(2, 1), (2, 0), (1, 0)]
        assert store.history(a, 2, 100) == [(2, 1), (2, 0)]
        assert store.history(a, 10, 2) == [(1, 0)]
        assert store.history(b, 10, 100) == [(1, 0)]
    reopened = SqliteStore(str(tmp_path / "chain.db"))
    reopened.index(2, [(a, 9)])                  # survives a restart: still indexed
    assert reopened.history(a, 10, 100) == [(2, 1), (2, 0), (1, 0)]
