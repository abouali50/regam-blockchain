"""HTTP JSON API of a node. Bound to 127.0.0.1 unless configured otherwise.

  GET  /                       live status page (HTML)
  GET  /status                 chain and node summary
  GET  /account/<address>      balance, nonce, stake
  GET  /validators             active validator set
  GET  /block/<height>         block header, transaction ids, finality signatures
  POST /tx  {"tx": "<hex>"}    submit a signed transaction

Amounts are strings in the smallest unit, so JavaScript clients lose no precision.

A node whose API is opened to the Internet should run with `allow_tx=False`: it
then only answers read requests.
"""
from __future__ import annotations

import asyncio
import json

from .block import Block, Commit
from .crypto import format_address, parse_address
from .mempool import MempoolError
from .transaction import Transaction, TxError
from .webpage import STATUS_PAGE

MAX_BODY = 1 << 20
MAX_CONNECTIONS = 200
_REASONS = {200: "OK", 400: "Bad Request", 403: "Forbidden", 404: "Not Found"}


class RpcServer:
    def __init__(self, service, host: str, port: int, allow_tx: bool = True) -> None:
        self.service = service
        self.host = host
        self.port = port
        self.allow_tx = allow_tx
        self._server = None
        self._open = 0

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._handle, self.host, self.port)
        self.port = self._server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()

    async def _handle(self, reader, writer) -> None:
        if self._open >= MAX_CONNECTIONS:
            writer.close()
            return
        self._open += 1
        try:
            await self._serve(reader, writer)
        finally:
            self._open -= 1

    async def _serve(self, reader, writer) -> None:
        ctype = "application/json"
        try:
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 5)
            lines = head.decode("latin-1").split("\r\n")
            method, path, _ = lines[0].split(" ", 2)
            length = 0
            for line in lines[1:]:
                name, _, value = line.partition(":")
                if name.strip().lower() == "content-length":
                    length = int(value.strip())
            if not 0 <= length <= MAX_BODY:
                raise ValueError("body too large")
            body = await asyncio.wait_for(reader.readexactly(length), 5) if length else b""
            path = path.split("?")[0]
            if method == "GET" and path == "/":
                status, result, ctype = 200, STATUS_PAGE, "text/html; charset=utf-8"
            else:
                status, result = self._route(method, path, body)
        except (ValueError, KeyError, IndexError, TxError, asyncio.IncompleteReadError,
                asyncio.LimitOverrunError, asyncio.TimeoutError, UnicodeError) as e:
            status, result = 400, {"error": str(e) or "bad request"}
        except MempoolError as e:
            status, result = 400, {"error": str(e)}
        try:
            payload = (result if isinstance(result, str) else json.dumps(result)).encode()
            writer.write(f"HTTP/1.1 {status} {_REASONS[status]}\r\nContent-Type: {ctype}\r\n"
                         f"Content-Length: {len(payload)}\r\nX-Content-Type-Options: nosniff\r\n"
                         f"Connection: close\r\n\r\n".encode() + payload)
            await writer.drain()
        except (ConnectionError, OSError):
            pass
        finally:
            writer.close()

    def _route(self, method: str, path: str, body: bytes):
        node = self.service.node
        chain = node.chain
        parts = [p for p in path.split("/") if p]
        if method == "GET" and parts == ["status"]:
            return 200, {
                "chain_id": chain.params.chain_id,
                "genesis_hash": chain.genesis_hash.hex(),
                "height": chain.height,
                "tip_hash": chain.tip_hash.hex(),
                "state_root": chain.tip.state_root.hex(),
                "base_fee": str(chain.next_base_fee()),
                "validators": len(chain.validators),
                "is_validator": node.is_validator,
                "peers": self.service.p2p.peer_count(),
                "mempool": len(node.mempool),
                "total_supply": str(chain.state.total_supply),
                "burned": str(chain.state.burned),
            }
        if method == "GET" and len(parts) == 2 and parts[0] == "account":
            addr = parse_address(parts[1])
            acc = chain.state.committed(addr)
            pending = acc.nonce
            queue = node.mempool.by_sender.get(addr, {})
            while pending in queue:
                pending += 1
            return 200, {
                "address": parts[1], "balance": str(acc.balance), "nonce": acc.nonce,
                "pending_nonce": pending, "stake": str(acc.stake), "jailed": acc.jailed,
                "unbonding": [{"amount": str(a), "release_height": r} for a, r in acc.unbonding],
            }
        if method == "GET" and parts == ["validators"]:
            return 200, {"validators": [
                {"address": format_address(a), "stake": str(s)}
                for a, s in sorted(chain.validators.items(), key=lambda kv: -kv[1])]}
        if method == "GET" and len(parts) == 2 and parts[0] == "block":
            height = int(parts[1])
            if not 1 <= height <= chain.height:
                return 404, {"error": "no such block"}
            raw_block, raw_commit = chain.store.get(height)
            block, commit = Block.decode(raw_block), Commit.decode(raw_commit)
            hdr = block.header
            return 200, {
                "height": hdr.height, "hash": block.hash.hex(),
                "parent_hash": hdr.parent_hash.hex(), "state_root": hdr.state_root.hex(),
                "timestamp_ms": hdr.timestamp_ms, "proposer": format_address(hdr.proposer),
                "base_fee": str(hdr.base_fee),
                "txs": [{"hash": tx.hash.hex(), "kind": tx.kind,
                         "from": format_address(tx.sender), "to": format_address(tx.to),
                         "amount": str(tx.amount), "nonce": tx.nonce} for tx in block.txs],
                "evidence": len(block.evidence),
                "commit_round": commit.round,
                "signers": [format_address(v.validator) for v in commit.votes],
            }
        if method == "POST" and parts == ["tx"]:
            if not self.allow_tx:
                return 403, {"error": "this node is read-only; submit transactions to another node"}
            tx = Transaction.decode(bytes.fromhex(json.loads(body)["tx"]))
            self.service.submit_tx(tx)
            return 200, {"hash": tx.hash.hex()}
        return 404, {"error": "unknown route"}
