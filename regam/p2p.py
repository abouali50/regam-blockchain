"""Peer-to-peer transport: the REGAM wire protocol.

Layers, bottom to top:
  1. TCP.
  2. Noise XX handshake (noise.py): both nodes prove their node key and derive
     one-time session keys. The chain's genesis hash is bound into the handshake,
     so nodes of another network cannot even complete it.
  3. Encrypted records (ChaCha20-Poly1305, at most 64 KiB each).
  4. Frames inside the record stream: 4-byte length, 1-byte type, payload.

Who may connect:
  - a dialled peer can be pinned to its node key ("key@host:port"): a server that
    answers with another key is dropped, which defeats man-in-the-middle attacks;
  - `allowed` (optional) restricts every connection to a list of node keys.

Encryption protects the link. It is not what protects the ledger: every
transaction, vote and block is still verified by signature on arrival.
"""
from __future__ import annotations

import asyncio

from .noise import TAG_LEN, MAX_MESSAGE, NoiseXX, public_bytes

MSG_HELLO, MSG_STATUS, MSG_TX, MSG_PROPOSAL, MSG_VOTE, MSG_GET_BLOCKS, MSG_BLOCKS = range(1, 8)
MAX_FRAME = 32 * 1024 * 1024
RECORD = MAX_MESSAGE - TAG_LEN     # plaintext bytes per encrypted record
HANDSHAKE_TIMEOUT = 5.0
_ERRORS = (asyncio.IncompleteReadError, asyncio.TimeoutError, ConnectionError, OSError, ValueError)


class Peer:
    def __init__(self, reader, writer, outbound: bool) -> None:
        self.reader = reader
        self.writer = writer
        self.outbound = outbound
        self.node_id: bytes | None = None    # the peer's node public key, once proven
        self.height = 0
        self.closed = False
        self._tx = None
        self._rx = None
        self._buf = bytearray()

    # ------------------------------------------------------------- raw (handshake)
    def write_raw(self, message: bytes) -> None:
        self.writer.write(len(message).to_bytes(2, "big") + message)

    async def read_raw(self) -> bytes:
        size = int.from_bytes(await self.reader.readexactly(2), "big")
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
        self._buf += self._rx.decrypt(b"", await self.read_raw())

    async def read(self) -> tuple[int, bytes]:
        while len(self._buf) < 4:
            await self._fill()
        size = int.from_bytes(self._buf[:4], "big")
        if not 1 <= size <= MAX_FRAME:
            raise ValueError("bad frame size")
        while len(self._buf) < 4 + size:
            await self._fill()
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


class P2P:
    def __init__(self, service, host: str, port: int, static_key, prologue: bytes,
                 allowed=None, max_conns: int = 64, redial: float = 1.0) -> None:
        self.service = service
        self.host = host
        self.port = port
        self.static_key = static_key
        self.node_id = public_bytes(static_key)
        self.prologue = prologue
        self.allowed = set(allowed) if allowed else None
        self.max_conns = max_conns
        self.redial = redial
        self.peers: dict[bytes, list[Peer]] = {}   # node key -> live connections
        self._conns: set[Peer] = set()
        self._tasks: set[asyncio.Task] = set()
        self._server = None

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._accept, self.host, self.port)
        self.port = self._server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        for task in self._tasks:
            task.cancel()
        for peer in list(self._conns):
            peer.close()
        if self._server is not None:
            self._server.close()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        await asyncio.sleep(0)

    def add_peer(self, host: str, port: int, node_key: bytes | None = None) -> None:
        task = asyncio.get_running_loop().create_task(self._dial_loop(host, port, node_key))
        self._tasks.add(task)

    def peer_count(self) -> int:
        return len(self.peers)

    def broadcast(self, mtype: int, payload: bytes, exclude: Peer | None = None) -> None:
        skip = exclude.node_id if exclude is not None else None
        for node_id, conns in self.peers.items():
            if node_id != skip:
                conns[0].send(mtype, payload)

    async def _accept(self, reader, writer) -> None:
        if len(self._conns) >= self.max_conns:
            writer.close()
            return
        await self._run(Peer(reader, writer, False), None)

    async def _dial_loop(self, host: str, port: int, node_key: bytes | None) -> None:
        while True:
            try:
                reader, writer = await asyncio.open_connection(host, port)
            except OSError:
                pass
            else:
                await self._run(Peer(reader, writer, True), node_key)
            await asyncio.sleep(self.redial)

    async def _handshake(self, peer: Peer, expected: bytes | None) -> bool:
        hs = NoiseXX(peer.outbound, self.static_key, self.prologue)
        if peer.outbound:
            peer.write_raw(hs.write())
            hs.read(await peer.read_raw())
            peer.write_raw(hs.write())
        else:
            hs.read(await peer.read_raw())
            peer.write_raw(hs.write())
            hs.read(await peer.read_raw())
        remote = hs.remote_static
        if remote == self.node_id:
            return False                                    # connected to ourselves
        if expected is not None and remote != expected:
            return False                                    # not the node we meant to reach
        if self.allowed is not None and remote not in self.allowed:
            return False                                    # not on the allow-list
        peer.node_id, peer._tx, peer._rx = remote, hs.send_cipher, hs.recv_cipher
        return True

    async def _run(self, peer: Peer, expected: bytes | None) -> None:
        self._conns.add(peer)
        registered = False
        try:
            if not await asyncio.wait_for(self._handshake(peer, expected), HANDSHAKE_TIMEOUT):
                return
            peer.send(MSG_HELLO, self.service.hello_payload())
            mtype, payload = await asyncio.wait_for(peer.read(), HANDSHAKE_TIMEOUT)
            if mtype != MSG_HELLO or not self.service.check_hello(peer, payload):
                return
            self.peers.setdefault(peer.node_id, []).append(peer)
            registered = True
            self.service.on_peer(peer)
            while True:
                mtype, payload = await peer.read()
                self.service.on_message(peer, mtype, payload)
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
