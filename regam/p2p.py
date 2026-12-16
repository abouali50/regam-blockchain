"""Peer-to-peer transport: the REGAM wire protocol.

Layers, bottom to top:
  1. TCP.
  2. Noise XX handshake (noise.py): both nodes prove their node key and derive
     one-time session keys. The chain's genesis hash is bound into the handshake,
     so nodes of another network cannot even complete it. Each node also proves a
     post-quantum key (ML-DSA-65) bound to its node key (pqauth.py): to pose as a
     node, both proofs must be forged.
  3. Encrypted records (ChaCha20-Poly1305, at most 64 KiB each).
  4. Frames inside the record stream: 4-byte length, 1-byte type, payload.

Who may connect:
  - a dialled peer can be pinned to its node key ("key@host:port"): a server that
    answers with another key is dropped, which defeats man-in-the-middle attacks;
  - a peer may prove a post-quantum key (pqauth.py). An invalid proof fails the
    handshake in every mode. What happens to a peer that proves none (a node of an
    older version), or proves another key than the one kept for its node key, is the
    node's mode: `learn` accepts both, with a line in the log, and refuses nobody;
    `pinned` refuses both when a fingerprint is kept for that node key (nothing kept:
    accepted); `required` refuses a peer without proof, and one with another key;
  - `allowed` (optional) restricts every connection to a list of node keys;
  - an address that floods, sends invalid messages or stalls handshakes is banned
    for a while (guard.py). Addresses of configured peers and loopback are never banned.

Peer discovery (version 0.9): nodes exchange addresses with GET_PEERS / PEERS.
Every address is learned together with the node key that must answer there, so a
false address costs the liar nothing but costs the victim only one failed dial.
A node keeps dialling learned addresses until it has `target_peers` peers, and
saves its address book in `peers.json` so it finds the network again after a restart.

Encryption protects the link. It is not what protects the ledger: every
transaction, vote and block is still verified by signature on arrival.
"""
from __future__ import annotations

import asyncio
import ipaddress
import socket
import json
import os
import random
import re
import time

from .codec import CodecError, Reader, Writer
from .guard import (FAULT_BAD_HANDSHAKE, FAULT_BAD_MESSAGE, FAULT_FLOOD, Guard, TokenBucket,
                    is_loopback)
from . import pqauth
from .noise import TAG_LEN, MAX_MESSAGE, NoiseXX, public_bytes

(MSG_HELLO, MSG_STATUS, MSG_TX, MSG_PROPOSAL, MSG_VOTE, MSG_GET_BLOCKS, MSG_BLOCKS,
 MSG_GET_PEERS, MSG_PEERS) = range(1, 10)
MAX_FRAME = 32 * 1024 * 1024
RECORD = MAX_MESSAGE - TAG_LEN     # plaintext bytes per encrypted record
HANDSHAKE_TIMEOUT = 5.0
FRAME_TIMEOUT = 60.0               # a message that has started must be complete by then
_ERRORS = (asyncio.IncompleteReadError, asyncio.TimeoutError, ConnectionError, OSError, ValueError)

# Per-connection limits. Generous for an honest node (a full block every 2 seconds,
# a committee of 201 voting, catching up 8 MiB at a time), fatal for a flood.
MSG_RATE, MSG_BURST = 3_000, 12_000           # messages per second
BYTE_RATE, BYTE_BURST = 8 << 20, 80 << 20     # bytes per second
CONN_RATE, CONN_BURST = 2, 10                 # new connections per second from one address
# New connections per second from all the addresses that are neither this machine nor a
# configured peer. A node answers a caller's handshake before it knows who calls (two
# key exchanges and, since the post-quantum proof, a signature: 2 to 3 ms of computing).
# One address is held to CONN_RATE; this holds a thousand of them together.
INBOUND_RATE, INBOUND_BURST = 50, 100
MAX_PER_IP = 8                                # live connections from one address

# Peer discovery
MAX_BOOK = 1_000                  # addresses kept
PEERS_PER_REPLY = 32
MAX_PEERS_IN = 64                 # addresses read from one PEERS message
GET_PEERS_EVERY = 60.0            # seconds between two address requests to the network
ANSWER_EVERY = 10.0               # a peer gets at most one answer per this many seconds
FORGET_AFTER = 7 * 86_400         # an address not confirmed for a week is dropped
_HOSTNAME = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9.-]{0,251}[A-Za-z0-9])?$")


class PeerFlood(ValueError):
    """A peer sent more than its quota."""


class Peer:
    def __init__(self, reader, writer, outbound: bool) -> None:
        self.reader = reader
        self.writer = writer
        self.outbound = outbound
        self.node_id: bytes | None = None    # the peer's node public key, once proven
        self.pq_id: bytes | None = None      # the fingerprint of its post-quantum key, if it proved one
        self.height = 0
        self.closed = False
        self._tx = None
        self._rx = None
        self._buf = bytearray()
        try:
            self.ip = str(writer.get_extra_info("peername")[0])
        except Exception:
            self.ip = "?"
        self.msgs = TokenBucket(MSG_RATE, MSG_BURST)
        self.bytes = TokenBucket(BYTE_RATE, BYTE_BURST)
        self.answered_at = -ANSWER_EVERY

    # ------------------------------------------------------------- raw (handshake)
    def write_raw(self, message: bytes) -> None:
        self.writer.write(len(message).to_bytes(2, "big") + message)

    async def read_raw(self) -> bytes:
        # A quiet peer may wait as long as it likes before a record; once the first
        # byte of one has come, the rest (length and body) must follow within
        # FRAME_TIMEOUT: a peer cannot hold the connection with half a record.
        first = await self.reader.readexactly(1)
        return await asyncio.wait_for(self._rest_of_record(first), FRAME_TIMEOUT)

    async def _rest_of_record(self, first: bytes) -> bytes:
        size = int.from_bytes(first + await self.reader.readexactly(1), "big")
        return await self.reader.readexactly(size)

    # ------------------------------------------------------------------ encrypted
    def send(self, mtype: int, payload: bytes) -> None:
        if self.closed or self._tx is None:
            return
        try:
            if self.writer.transport.get_write_buffer_size() > 2 * MAX_FRAME:
                self.close()   # peer is not reading: do not let it eat our memory
                return
            frame = (len(payload) + 1).to_bytes(4, "big") + bytes([mtype]) + payload
            out = []
            for i in range(0, len(frame), RECORD):
                record = self._tx.encrypt(b"", frame[i:i + RECORD])
                out.append(len(record).to_bytes(2, "big"))
                out.append(record)
            self.writer.write(b"".join(out))
        except Exception:
            self.close()

    async def _fill(self) -> None:
        record = await self.read_raw()
        # Counted as it arrives, before it is decrypted and kept: a peer cannot make
        # the node work or hold memory beyond its quota (security review, point 8).
        if self._rx is not None and not self.bytes.take(len(record) + 2):
            raise PeerFlood("too many bytes")
        self._buf += self._rx.decrypt(b"", record)

    async def read(self) -> tuple[int, bytes]:
        while len(self._buf) < 4:
            await self._fill()
        size = int.from_bytes(self._buf[:4], "big")
        if not 1 <= size <= MAX_FRAME:
            raise ValueError("bad frame size")
        if len(self._buf) < 4 + size:
            await asyncio.wait_for(self._fill_to(4 + size), FRAME_TIMEOUT)
        return self._take(size)

    async def _fill_to(self, n: int) -> None:
        while len(self._buf) < n:
            await self._fill()

    def _take(self, size: int) -> tuple[int, bytes]:
        data = bytes(self._buf[4:4 + size])
        del self._buf[:4 + size]
        return data[0], data[1:]

    def close(self) -> None:
        if not self.closed:
            self.closed = True
            try:
                self.writer.close()
            except Exception:
                pass


def valid_host(host: str) -> bool:
    if not host or len(host) > 253:
        return False
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return bool(_HOSTNAME.match(host))


def _local_only(host: str) -> bool:
    """An address that only means something inside one machine or one private network."""
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return host.lower() == "localhost"
    return (ip.is_loopback or ip.is_private or ip.is_link_local or ip.is_unspecified
            or ip.is_multicast or ip.is_reserved)


async def _public_address(host: str, port: int) -> str | None:
    """The numeric address to dial for `host`, or None unless every address it
    gives is a public unicast address of the Internet."""
    try:
        ipaddress.ip_address(host)
        return host if _global(host) else None
    except ValueError:
        pass
    infos = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    addrs = sorted({info[4][0] for info in infos})
    if not addrs or not all(_global(a) for a in addrs):
        return None
    return addrs[0]


def _global(addr: str) -> bool:
    """A public unicast address of the Internet: not private, not shared by an
    operator (100.64/10), not documentation, loopback, link-local or multicast."""
    try:
        ip = ipaddress.ip_address(addr.split("%")[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip.is_global and not ip.is_multicast


def encode_peers(entries) -> bytes:
    """entries: (node key, host, port)."""
    entries = list(entries)
    w = Writer().u32(len(entries))
    for node_id, host, port in entries:
        w.raw(node_id).var(host.encode()).u32(port)
    return w.done()


def decode_peers(payload: bytes) -> list[tuple[bytes, str, int]]:
    r = Reader(payload)
    n = r.u32()
    if n > MAX_PEERS_IN:
        raise CodecError("too many addresses")
    out = []
    for _ in range(n):
        node_id, host, port = r.raw(32), r.var(253).decode("ascii"), r.u32()
        out.append((node_id, host, port))
    r.end()
    return out


class P2P:
    def __init__(self, service, host: str, port: int, static_key, prologue: bytes,
                 allowed=None, max_conns: int = 64, redial: float = 1.0,
                 public_addr: tuple[str, int] | None = None, book_path: str | None = None,
                 target_peers: int = 8, discover: bool = True, discover_every: float = 5.0,
                 guard: Guard | None = None, pq_key=None, pq_mode: str = pqauth.LEARN,
                 pq_pins: pqauth.Pins | None = None, log=None) -> None:
        if pq_mode not in pqauth.MODES:
            raise ValueError(f"pq_auth: {pq_mode!r} is not one of {', '.join(pqauth.MODES)}")
        if pq_key is None and pq_mode != pqauth.LEARN:
            raise ValueError("a node without a post-quantum key cannot ask its peers for theirs")
        self.service = service
        self.host = host
        self.port = port
        self.static_key = static_key
        self.node_id = public_bytes(static_key)
        # The node's ML-DSA key (pqauth.py). None: the node behaves as one of a version
        # that did not have it (it sends no proof and reads none); kept for the tests
        # that put old and new nodes on one network.
        self.pq_key = pq_key
        self.pq_id = pqauth.fingerprint(pq_key.public) if pq_key is not None else None
        self.pq_mode = pq_mode
        self.pq_pins = pq_pins if pq_pins is not None else pqauth.Pins()
        # Configured and allowed peers are always remembered: the limit on learned pins
        # is for the others (pqauth.Pins.priority).
        self.pq_pins.priority.update(allowed or ())
        self.log = log
        self._said: dict[tuple, float] = {}        # (node key, what) -> when it was last logged
        # At most a line every two seconds about peers' post-quantum keys, thirty in a
        # row: someone who comes back under a thousand node keys cannot fill the log.
        self._say_rate = TokenBucket(0.5, 30)
        self._unsaid = 0
        self._inbound = TokenBucket(INBOUND_RATE, INBOUND_BURST)
        self.prologue = prologue
        self.allowed = set(allowed) if allowed else None
        self.max_conns = max_conns
        self.redial = redial
        self.public_addr = public_addr          # where other nodes can reach us, if anywhere
        self.book_path = book_path
        self.target_peers = target_peers
        self.discover = discover
        self.discover_every = discover_every
        self.guard = guard or Guard()
        self.peers: dict[bytes, list[Peer]] = {}   # node key -> live connections
        self.book: dict[bytes, dict] = {}          # node key -> {"host", "port", "seen", "fails", "next"}
        self._pinned: set[bytes] = set()           # configured peers: dialled for ever
        self._dialing: set[bytes] = set()
        self._conns: set[Peer] = set()
        self._tasks: set[asyncio.Task] = set()
        self._server = None
        self._asked_at = 0.0
        self._saved_at = 0.0
        self._load_book()

    # ------------------------------------------------------------------ lifecycle
    async def start(self) -> None:
        self._server = await asyncio.start_server(self._accept, self.host, self.port)
        self.port = self._server.sockets[0].getsockname()[1]
        if self.discover:
            self._spawn(self._discover_loop())

    async def stop(self) -> None:
        self.save_book()
        for task in self._tasks:
            task.cancel()
        for peer in list(self._conns):
            peer.close()
        if self._server is not None:
            self._server.close()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        await asyncio.sleep(0)

    def _spawn(self, coro) -> None:
        task = asyncio.get_running_loop().create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def add_peer(self, host: str, port: int, node_key: bytes | None = None) -> None:
        """A configured peer: dialled again and again, never banned."""
        self.guard.trusted.add(host)
        if node_key is not None:
            self._pinned.add(node_key)
            self.pq_pins.priority.add(node_key)
            if valid_host(host) and node_key not in self.book:   # shared with the network
                self.book[node_key] = {"host": host, "port": port, "seen": time.time(),
                                       "fails": 0, "next": 0.0}
        self._spawn(self._dial_loop(host, port, node_key))

    def peer_count(self) -> int:
        return len(self.peers)

    def pq_peer_count(self) -> int:
        """Peers whose every live connection proved a post-quantum key."""
        return sum(1 for conns in self.peers.values() if all(c.pq_id is not None for c in conns))

    def broadcast(self, mtype: int, payload: bytes, exclude: Peer | None = None) -> None:
        skip = exclude.node_id if exclude is not None else None
        for node_id, conns in self.peers.items():
            if node_id != skip:
                conns[0].send(mtype, payload)

    # ---------------------------------------------------------------- connections
    async def _accept(self, reader, writer) -> None:
        peer = Peer(reader, writer, False)
        same_ip = sum(1 for c in self._conns if c.ip == peer.ip)
        if (len(self._conns) >= self.max_conns or self.guard.is_banned(peer.ip)
                or not self.guard.allow(peer.ip, "conn", CONN_RATE, CONN_BURST)
                or (same_ip >= MAX_PER_IP and not self.guard.exempt(peer.ip))
                or not (self.guard.exempt(peer.ip) or self._inbound.take())):
            writer.close()
            return
        await self._run(peer, None)

    async def _dial_loop(self, host: str, port: int, node_key: bytes | None) -> None:
        while True:
            await self._dial_once(host, port, node_key)
            await asyncio.sleep(self.redial)

    async def _dial_once(self, host: str, port: int, node_key: bytes | None,
                         public_only: bool = False) -> bool:
        """One connection attempt; returns once it is closed. True if it got through.

        `public_only`: the address was learned from another node, not configured by
        the operator. A name is then resolved here, every address it gives must be
        public, and the connection goes to the checked number, never to a second
        resolution (security review, point 9)."""
        try:
            if public_only:
                host = await asyncio.wait_for(_public_address(host, port), HANDSHAKE_TIMEOUT)
                if host is None:
                    return False
            reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port),
                                                    HANDSHAKE_TIMEOUT)
        except (OSError, asyncio.TimeoutError, ValueError):
            return False
        return await self._run(Peer(reader, writer, True), node_key)

    async def _handshake(self, peer: Peer, expected: bytes | None) -> bool:
        hs = NoiseXX(peer.outbound, self.static_key, self.prologue)
        proof = b""
        if self.pq_key is not None:      # signed over this very handshake, when the message is written
            proof = lambda transcript: pqauth.make_proof(self.pq_key, peer.outbound, transcript, self.node_id)
        # `theirs`: what the peer sent with its node key. The handshake is always played
        # to its end, as before: a peer that is then not admitted sees a connection that
        # closes, not a handshake cut short (which the other side would count as a fault).
        if peer.outbound:
            peer.write_raw(hs.write())
            theirs = hs.read(await peer.read_raw())
            peer.write_raw(hs.write(proof))
        else:
            hs.read(await peer.read_raw())
            peer.write_raw(hs.write(proof))
            theirs = hs.read(await peer.read_raw())
        if not self._admit(peer, hs.remote_static, expected, theirs, hs.payload_hash):
            return False
        peer.node_id, peer._tx, peer._rx = hs.remote_static, hs.send_cipher, hs.recv_cipher
        return True

    def _admit(self, peer: Peer, remote: bytes, expected: bytes | None, payload: bytes,
               transcript: bytes) -> bool:
        """May the node that proved the node key `remote` be a peer? `payload`: what it
        sent with that key (its post-quantum proof, or nothing); `transcript`: what a
        proof must have signed."""
        if remote == self.node_id:
            return False                                    # connected to ourselves
        if expected is not None and remote != expected:
            return False                                    # not the node we meant to reach
        if self.allowed is not None and remote not in self.allowed:
            return False                                    # not on the allow-list
        if self.pq_key is None:
            return True                                     # as a node of an older version
        # A payload that is not a valid proof raises (pqauth.ProofError): a failed handshake.
        public = pqauth.check_proof(payload, not peer.outbound, transcript, remote)
        found = pqauth.fingerprint(public) if public is not None else None
        self.pq_pins.refresh()                              # what the operator fixed or removed counts now
        pinned = self.pq_pins.get(remote)
        verdict = pqauth.decide(self.pq_mode, pinned, found)
        if verdict == pqauth.ACCEPT and found is not None and pinned is None and self._remembers(peer, remote):
            if self.pq_pins.learn(remote, found):
                self._say(remote, "retenue", f"clé post-quantique retenue (empreinte {found.hex()})")
            else:
                # Not learned: the operator fixed one at this very moment (then it decides),
                # or the list of ordinary peers is full (then the peer is simply not remembered).
                pinned = self.pq_pins.get(remote)
                verdict = pqauth.decide(self.pq_mode, pinned, found)
                if pinned is None:
                    self._say(remote, "pleine", "sa clé post-quantique n'est pas retenue : la liste des pairs "
                              f"ordinaires est pleine ({pqauth.MAX_LEARNED})")
        if verdict == pqauth.REFUSE_OTHER_KEY:
            self._say(remote, "autre", f"refusé : il prouve une autre clé post-quantique ({found.hex()[:16]}…) "
                      f"que celle retenue pour lui ({pinned.hex()[:16]}…)")
        elif verdict == pqauth.ACCEPT_OTHER_KEY:
            self._say(remote, "autre", f"ATTENTION : il prouve une autre clé post-quantique ({found.hex()[:16]}…) "
                      f"que celle retenue pour lui ({pinned.hex()[:16]}…). Accepté : pq_auth vaut learn, qui ne "
                      "refuse personne ; en pinned il serait refusé. S'il a changé de clé : regam pq --fixer "
                      "avec sa nouvelle fiche et --rotation")
        elif verdict == pqauth.REFUSE_NO_PROOF:
            self._say(remote, "aucune", "refusé : il ne prouve aucune clé post-quantique (pq_auth : required)")
        elif verdict == pqauth.REFUSE_WITHDRAWN:
            self._say(remote, "retirée", "refusé : il ne prouve plus la clé post-quantique qu'il "
                      "prouvait avant (pq_auth : pinned)")
        elif verdict == pqauth.ACCEPT_WARN:
            self._say(remote, "retirée", "attention : il ne prouve plus la clé post-quantique qu'il "
                      "prouvait avant (une version plus ancienne ?). Accepté : pq_auth vaut learn")
        if verdict not in pqauth.ACCEPTED:
            return False
        peer.pq_id = found
        return True

    def _remembers(self, peer: Peer, remote: bytes) -> bool:
        """Is the post-quantum key of this peer one to remember? Yes for the nodes this
        one chose to reach or was told to accept: a stranger that connects once is
        checked, not remembered."""
        return (peer.outbound or remote in self._pinned or remote in self.book
                or (self.allowed is not None and remote in self.allowed))

    def _say(self, node_key: bytes, what: str, text: str) -> None:
        """One line in the node's log about a peer: at most once every ten minutes for the
        same peer and the same thing, and never faster than `_say_rate` in all."""
        now = time.monotonic()
        if self.log is None or now - self._said.get((node_key, what), -600.0) < 600.0:
            return
        if len(self._said) > 4_096:
            self._said.clear()
        self._said[(node_key, what)] = now
        if not self._say_rate.take():
            self._unsaid += 1
            return
        if self._unsaid:
            self.log(f"clés post-quantiques des pairs : {self._unsaid} ligne(s) non écrite(s) (trop à la fois)")
            self._unsaid = 0
        self.log(f"pair {node_key.hex()[:16]}… : {text}")

    async def _run(self, peer: Peer, expected: bytes | None) -> bool:
        self._conns.add(peer)
        registered = False
        try:
            try:
                ok = await asyncio.wait_for(self._handshake(peer, expected), HANDSHAKE_TIMEOUT)
            except _ERRORS:
                if not peer.outbound:      # garbage or a stalled handshake
                    self.guard.fault(peer.ip, FAULT_BAD_HANDSHAKE, "poignée de main ratée")
                return False
            if not ok:
                return False
            peer.send(MSG_HELLO, self.service.hello_payload())
            mtype, payload = await asyncio.wait_for(peer.read(), HANDSHAKE_TIMEOUT)
            if mtype != MSG_HELLO or not self.service.check_hello(peer, payload):
                return False
            self.peers.setdefault(peer.node_id, []).append(peer)
            registered = True
            self._confirm(peer)
            self.service.on_peer(peer)
            if self.discover:
                peer.send(MSG_GET_PEERS, b"")
            while True:
                try:
                    mtype, payload = await peer.read()
                except PeerFlood:
                    self.guard.fault(peer.ip, FAULT_FLOOD, "trop d'octets")
                    return True
                if not peer.msgs.take():
                    self.guard.fault(peer.ip, FAULT_FLOOD, "trop de messages")
                    return True
                try:
                    if mtype == MSG_GET_PEERS:
                        self._answer_peers(peer)
                    elif mtype == MSG_PEERS:
                        self._learn(peer, payload)
                    else:
                        self.service.on_message(peer, mtype, payload)
                except (ValueError, UnicodeError) as e:
                    self.guard.fault(peer.ip, FAULT_BAD_MESSAGE, str(e)[:80])
                    return True
        except _ERRORS:
            pass
        finally:
            peer.close()
            self._conns.discard(peer)
            if registered:
                conns = self.peers.get(peer.node_id, [])
                if peer in conns:
                    conns.remove(peer)
                if not conns:
                    self.peers.pop(peer.node_id, None)
        return registered

    # ------------------------------------------------------------- peer discovery
    def _confirm(self, peer: Peer) -> None:
        """A dialled address answered with the right key: it is known good."""
        entry = self.book.get(peer.node_id)
        if entry is not None and peer.outbound:
            entry.update(seen=time.time(), fails=0, next=0.0)

    def _answer_peers(self, peer: Peer) -> None:
        now = time.monotonic()
        if now - peer.answered_at < ANSWER_EVERY:
            return                                  # asked too often: ignored, not punished
        peer.answered_at = now
        horizon = time.time() - FORGET_AFTER
        local_asker = _local_only(peer.ip)
        entries = [(k, e["host"], e["port"]) for k, e in self.book.items()
                   if k != peer.node_id and e["seen"] > horizon and e["fails"] < 3
                   and (local_asker or not _local_only(e["host"]))]
        random.shuffle(entries)
        entries = entries[:PEERS_PER_REPLY - 1]
        if self.public_addr is not None:
            entries.insert(0, (self.node_id, self.public_addr[0], self.public_addr[1]))
        peer.send(MSG_PEERS, encode_peers(entries))

    def _learn(self, peer: Peer, payload: bytes) -> int:
        """Addresses sent by a peer. Returns how many were new."""
        new = 0
        local_sender = _local_only(peer.ip)
        for node_id, host, port in decode_peers(payload):
            if node_id == self.node_id or not 1 <= port <= 65535 or not valid_host(host):
                continue
            if _local_only(host) and not local_sender:
                continue        # a stranger pointing us at our own machine or private network
            entry = self.book.get(node_id)
            if entry is None:
                if len(self.book) >= MAX_BOOK:
                    oldest = min(self.book, key=lambda k: self.book[k]["seen"])
                    del self.book[oldest]
                self.book[node_id] = {"host": host, "port": port, "seen": time.time(),
                                      "fails": 0, "next": 0.0}
                new += 1
            elif node_id == peer.node_id or entry["fails"] >= 3:
                # the node announcing itself, or an address that kept failing: take the new one
                entry.update(host=host, port=port)
        return new

    async def _discover_loop(self) -> None:
        while True:
            await asyncio.sleep(self.discover_every)
            try:
                self._discover_step()
            except Exception:
                pass

    def _discover_step(self) -> None:
        now = time.monotonic()
        if self.peers and now - self._asked_at > GET_PEERS_EVERY:
            self._asked_at = now
            conns = random.choice(list(self.peers.values()))
            conns[0].send(MSG_GET_PEERS, b"")
        if now - self._saved_at > 60:
            self.save_book()
        missing = self.target_peers - len(self.peers)
        if missing <= 0:
            return
        horizon = time.time() - FORGET_AFTER
        for k in [k for k, e in self.book.items() if e["seen"] < horizon]:
            del self.book[k]
        candidates = [k for k, e in self.book.items()
                      if k not in self.peers and k not in self._dialing and k not in self._pinned
                      and e["next"] <= now and not self.guard.is_banned(e["host"])
                      and (self.allowed is None or k in self.allowed)]
        random.shuffle(candidates)
        for node_id in candidates[:missing]:
            self._dialing.add(node_id)
            self._spawn(self._dial_learned(node_id))

    async def _dial_learned(self, node_id: bytes) -> None:
        entry = self.book.get(node_id)
        try:
            if entry is None:
                return
            public_only = not _local_only(entry["host"])   # a local one came from a local node
            if not await self._dial_once(entry["host"], entry["port"], node_id, public_only):
                entry["fails"] += 1
                # back off: 30 s, 1 min, 2 min … up to an hour
                entry["next"] = time.monotonic() + min(3600.0, 30.0 * 2 ** (entry["fails"] - 1))
        finally:
            self._dialing.discard(node_id)

    def _load_book(self) -> None:
        if not self.book_path or not os.path.exists(self.book_path):
            return
        try:
            with open(self.book_path) as f:
                data = json.load(f)
            for key, e in data.items():
                node_id = bytes.fromhex(key)
                if len(node_id) == 32 and valid_host(e["host"]) and 1 <= int(e["port"]) <= 65535:
                    self.book[node_id] = {"host": e["host"], "port": int(e["port"]),
                                          "seen": float(e.get("seen", 0)), "fails": 0, "next": 0.0}
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            self.book = {}     # a damaged file only costs the learned addresses

    def save_book(self) -> None:
        self._saved_at = time.monotonic()
        if not self.book_path:
            return
        data = {k.hex(): {"host": e["host"], "port": e["port"], "seen": round(e["seen"])}
                for k, e in self.book.items()}
        tmp = self.book_path + ".tmp"
        try:
            with open(tmp, "w") as f:
                json.dump(data, f, indent=1)
            os.replace(tmp, self.book_path)
        except OSError:
            pass
