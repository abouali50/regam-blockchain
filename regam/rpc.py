"""HTTP JSON API of a node. Bound to 127.0.0.1 unless configured otherwise.

  GET  /                       live status page (HTML)
  GET  /status                 chain and node summary
  GET  /account/<address>      balance, nonce, stake
  GET  /distribution           the genesis funds and validators, and what each holds now
  GET  /validators             the committee of the current epoch, with the votes of each member
  GET  /invite                 the invitation another server needs to join (if one was saved)
  GET  /mining/<address>       the puzzle a light miner must solve this epoch
  GET  /history/<address>[/<h>] latest transactions of an address (before height h)
  GET  /assets/<address>        native tokens and unique pieces the address holds now
  GET  /portefeuille           the wallet page (keys made and kept in the browser)
  GET  /block/<height>         block header, transaction ids, finality signatures
  GET  /peers                  connected peers, known addresses, banned addresses (counts)
  GET  /contract/<address>              a smart contract: size and hash of its code, balance
  GET  /contract/<address>/code         its bytecode (hex)
  GET  /contract/<address>/storage/<k>  one 32-byte storage slot (k: 64 hex characters)
  GET  /receipt/<tx hash>               what a recent contract transaction did
  GET  /pools                           the page of a pool with a lock (HTML, read-only)
  GET  /pool/list[/<h>.<i>]             the pools with a lock deployed on this chain, latest
                                        first, 20 at a time ("next" gives the page after)
  GET  /pool/of/<address>[/<h>.<i>]     the same, for the pools that address created
  GET  /pool/<address>                  the sheet of a pool: recognised code or not, lock,
                                        liquidity, token, what its creators keep, signals
  GET  /pool/<address>/buy/<amount>     tokens the pool gives now for that much RGC
  GET  /pool/<address>/sell/<amount>    RGC the pool gives now for that many token units
                                        (both with the weight of the trade in the pool)
  GET  /robinet                the page of the tap of a test network (HTML; faucet.py)
  GET  /faucet                 the tap: what it gives, what is left today
  POST /faucet {"to": "RG…"}   a few test coins for that address, within the limits of the tap
                               (both only on a test network whose node holds a tap)
  POST /tx  {"tx": "<hex>"}    submit a signed transaction
  POST /contract/call {"to": "RG…", "data": "<hex>", "from": "RG…", "amount": "0", "gas": 2000000}
                               run a contract without a transaction (nothing is written);
                               "token" (id, hex) and "token_amount" (units) imagine tokens
                               joined to the call (rule CALL_TOKENS)

Each client address is rate limited (HTTP 429 beyond it). Behind a reverse proxy on
the same machine (Caddy), the client is the last address of X-Forwarded-For.

Amounts are strings in the smallest unit, so JavaScript clients lose no precision.

A node whose API is opened to the Internet either runs with `allow_tx=False` (it
then only answers read requests) or as a public gateway (`public=True`): it then
accepts signed transactions from anyone, with tighter limits, and a client that
sends forged signatures is banned. A gateway is an observer, never a validator,
so a flood on it does not slow the committee down.

Browsers may call the API from another site (CORS): it holds no cookie and no
secret, and a transaction is only ever accepted with its owner's signature.
"""
from __future__ import annotations

import asyncio
import json
import os

from .block import Block, Commit
from .config import block_reward, epoch_of
from .crypto import ZERO_ADDR, format_address, h, parse_address
from .distribution import distribution
from .faucet import LIMITS as FAUCET_LIMITS, FaucetRefused
from .faucet_page import FAUCET_HEADERS, FAUCET_PAGE
from .guard import Guard, is_loopback
from .mempool import MempoolError
from .shard import shard_of
from . import nfts, pools, tokens
from .upgrades import CALL_TOKENS, CONTRACT_RECEIPTS, CONTRACTS, DEPOSIT_SHARES, NEVER, POLW2, TOKENS
from . import rsvm
from .transaction import (CALL_NFT_HEAD, CALL_TOKEN_HEAD, COLLECTION_CREATE, CONTRACT_CALL_NFT,
                          CONTRACT_CALL_TOKEN, NFT_BURN, NFT_KINDS,
                          NFT_TRANSFER, TICKET, TOKEN_CREATE, TOKEN_KINDS, Transaction, TxError)
from .pool_page import POOL_HEADERS, POOL_PAGE
from .wallet_page import WALLET_HEADERS, wallet_page
from .webpage import STATUS_PAGE


def onion_json(onion) -> dict | None:
    """A miner's hash onion as the miners read it (beacon.py)."""
    if onion is None:
        return None
    return {"anchor_epoch": onion[0], "last_epoch": onion[1], "value": onion[2].hex()}

MAX_BODY = 1 << 20
MAX_CONNECTIONS = 200
_REASONS = {200: "OK", 400: "Bad Request", 403: "Forbidden", 404: "Not Found",
            429: "Too Many Requests"}
READ_RATE, READ_BURST = 20, 60      # requests per second and per client
TX_RATE, TX_BURST = 10, 50          # transactions per second and per client
# A public gateway: one transaction per second and per client, small bodies only.
PUBLIC_TX_RATE, PUBLIC_TX_BURST = 1, 5
# The tap of a test network (faucet.py): a few requests per minute and per client are
# enough for a person, whatever the answer.
FAUCET_RATE, FAUCET_BURST = 0.2, 6
HISTORY_PAGE = 50
# Gas of a read-only contract call (POST /contract/call): it runs in the node's own
# loop, so it stays short; a public gateway allows less. Counted at the transaction rate.
SIMULATE_GAS, PUBLIC_SIMULATE_GAS = 500_000, 150_000
ASSETS_PAGE = 100                     # tokens, and pieces, listed for one address
HISTORY_CACHE_BYTES = 32 << 20        # blocks kept decoded for the history pages, in bytes
WRITE_TIMEOUT = 10.0                  # a client that does not read its answer is dropped
UNKNOWN_CLIENT = "client-sans-adresse"
PUBLIC_MAX_BODY = 64 << 10            # a post-quantum transaction is about 11 KB in hex
FAULT_FORGED_TX = 34                  # three forged signatures and the client is banned
CORS = ("Access-Control-Allow-Origin: *\r\nAccess-Control-Allow-Methods: GET, POST, OPTIONS"
        "\r\nAccess-Control-Allow-Headers: Content-Type\r\nAccess-Control-Max-Age: 600\r\n")


def _token_of(tx: Transaction) -> str | None:
    """Id of the native token a transaction creates, moves, issues, destroys or
    closes (None: plain REGAM)."""
    if tx.kind == TOKEN_CREATE:
        return tokens.token_id(tx.sender, tx.nonce).hex()
    if tx.kind in TOKEN_KINDS:
        return tx.payload.hex()
    return None


def _joined_of(tx: Transaction) -> dict:
    """The native tokens a contract call brings with it (rule CALL_TOKENS): which token
    and how many units. Kept apart from "token" and "amount", which for such a call
    still mean what they mean for any call: no token, and the REGAM sent."""
    if tx.kind == CONTRACT_CALL_NFT and len(tx.payload) >= CALL_NFT_HEAD:
        # The unique piece a call brings with it (rule CONTRACT_NFTS).
        return {"joined_collection": tx.call_piece.hex(), "joined_piece": tx.call_piece_number}
    if tx.kind != CONTRACT_CALL_TOKEN or len(tx.payload) < CALL_TOKEN_HEAD:
        return {}
    return {"joined_token": tx.call_token.hex(), "joined_amount": str(tx.call_token_amount)}


def _collection_of(tx: Transaction) -> str | None:
    """Id of the collection a transaction creates, fills, closes, or whose piece it
    gives or destroys (None: not about a collection)."""
    if tx.kind == COLLECTION_CREATE:
        return nfts.collection_id(tx.sender, tx.nonce).hex()
    if tx.kind in NFT_KINDS:
        return tx.payload[:32].hex()
    return None


def _piece_of(tx: Transaction) -> int | None:
    """Number of the piece a transaction gives or destroys. A new piece takes its
    number when its block runs: ask the collection for it."""
    if tx.kind in (NFT_TRANSFER, NFT_BURN):
        return int.from_bytes(tx.payload[32:], "big")
    return None


def _collection_info(cid: bytes, c) -> dict:
    return {"id": cid.hex(), "symbol": c.symbol, "name": c.name, "pieces": c.live,
            "minted": c.minted, "open": c.open, "creator": format_address(c.creator),
            "created_height": c.created}


class _Limited(Exception):
    pass


class RpcServer:
    def __init__(self, service, host: str, port: int, allow_tx: bool = True,
                 guard: Guard | None = None, public: bool = False, faucet=None) -> None:
        self.service = service
        self.faucet = faucet                     # the tap of a test network, or None
        self.guard = guard or Guard()
        self.host = host
        self.port = port
        self.allow_tx = allow_tx or public
        self.public = public
        self._server = None
        self._open = 0
        self._blocks: dict[int, tuple] = {}      # height -> (decoded block, size in bytes)
        self._cached = 0
        self._sheets: tuple[int, dict] = (-1, {})   # pool sheets of the last final block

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
        extra = ""
        client = "?"
        try:
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 5)
            lines = head.decode("latin-1").split("\r\n")
            method, path, _ = lines[0].split(" ", 2)
            length = 0
            for line in lines[1:]:
                name, _, value = line.partition(":")
                if name.strip().lower() == "content-length":
                    length = int(value.strip())
            if not 0 <= length <= (PUBLIC_MAX_BODY if self.public else MAX_BODY):
                raise ValueError("body too large")
            path = path.split("?")[0]
            # Who is asking, and may they, before the body is read: a banned or
            # flooding client does not get to hold a connection (review, point 11).
            client = self._client(writer, lines, self.public)
            if self.guard.is_banned(client):
                raise _Limited()
            if method == "POST" and path == "/faucet":
                kind, rate, burst = "faucet", FAUCET_RATE, FAUCET_BURST
            elif method == "POST":
                kind, rate, burst = (("tx", PUBLIC_TX_RATE, PUBLIC_TX_BURST) if self.public
                                     else ("tx", TX_RATE, TX_BURST))
            else:
                kind, rate, burst = "read", READ_RATE, READ_BURST
            if not self.guard.allow(client, "rpc-" + kind, rate, burst):
                raise _Limited()
            body = await asyncio.wait_for(reader.readexactly(length), 5) if length else b""
            if method == "OPTIONS":           # CORS preflight of a browser wallet
                status, result = 200, {}
            elif method == "GET" and path == "/":
                status, result, ctype = 200, STATUS_PAGE, "text/html; charset=utf-8"
            elif method == "GET" and path.rstrip("/") == "/portefeuille":
                status, result, ctype = (200, wallet_page(self.service.node.chain.params.chain_id),
                                         "text/html; charset=utf-8")
                extra = WALLET_HEADERS
            elif method == "GET" and path.rstrip("/") == "/pools":
                status, result, ctype, extra = 200, POOL_PAGE, "text/html; charset=utf-8", POOL_HEADERS
            elif method == "GET" and path.rstrip("/") == "/robinet" and self.faucet is not None:
                status, result, ctype, extra = 200, FAUCET_PAGE, "text/html; charset=utf-8", FAUCET_HEADERS
            elif method in ("GET", "POST") and path == "/faucet":
                status, result = self._faucet(method, lines, client, body)
            else:
                status, result = self._route(method, path, body)
        except (ValueError, KeyError, IndexError, TxError, asyncio.IncompleteReadError,
                asyncio.LimitOverrunError, asyncio.TimeoutError, UnicodeError) as e:
            status, result = 400, {"error": str(e) or "bad request"}
        except MempoolError as e:
            status, result = 400, {"error": str(e)}
            if self.public and "signature" in str(e):
                self.guard.fault(client, FAULT_FORGED_TX, "forged transaction")
        except _Limited:
            status, result = 429, {"error": "too many requests, slow down"}
        try:
            payload = (result if isinstance(result, str) else json.dumps(result)).encode()
            writer.write(f"HTTP/1.1 {status} {_REASONS[status]}\r\nContent-Type: {ctype}\r\n"
                         f"Content-Length: {len(payload)}\r\nX-Content-Type-Options: nosniff\r\n{CORS}{extra}"
                         f"Connection: close\r\n\r\n".encode() + payload)
            await asyncio.wait_for(writer.drain(), WRITE_TIMEOUT)
        except (ConnectionError, OSError, asyncio.TimeoutError):
            pass
        finally:
            writer.close()

    @staticmethod
    def _same_site(lines) -> bool:
        """Was the request made by a page of this very site, or by no page at all? A
        browser names the page that asks (Origin) on every request to another site:
        a page elsewhere cannot make its visitors ask the tap for its own address."""
        origin = host = None
        for line in lines[1:]:
            name, _, value = line.partition(":")
            name = name.strip().lower()
            if name == "origin":
                origin = value.strip().lower()
            elif name == "host":
                host = value.strip().lower()
        if origin is None:
            return True                       # not a browser page: its address is counted
        return bool(host) and origin in ("https://" + host, "http://" + host)

    def _faucet(self, method: str, lines, client: str, body: bytes):
        """The tap of a test network (faucet.py). It does not exist on a node that was
        not given one, and a node of a real network is never given one."""
        tap = self.faucet
        if tap is None:
            return 404, {"error": "no faucet on this node"}
        if method == "GET":
            return 200, tap.status(self.service)
        if not self._same_site(lines):
            return 403, {"error": "the faucet only answers its own page", "reason": "origin", "retry_ms": 0}
        try:
            to = parse_address(str(json.loads(body)["to"]).strip())
        except (ValueError, KeyError, TypeError):
            return 400, {"error": "not a REGAM address", "reason": "format", "retry_ms": 0}
        try:
            tx = tap.give(self.service, to, client)
        except FaucetRefused as e:
            return (429 if e.reason in FAUCET_LIMITS else 403), {
                "error": "the faucet gives nothing: " + e.reason, "reason": e.reason, "retry_ms": e.retry_ms}
        return 200, {"hash": tx.hash.hex(), "to": format_address(to), "amount": str(tap.amount)}

    def _pool_sheet(self, chain, addr: bytes, where: tuple[int, int, int]):
        """A sheet costs a dozen read-only runs of the contract: one per pool and per
        final block is enough, whoever asks."""
        if self._sheets[0] != chain.height:
            self._sheets = (chain.height, {})
        cache = self._sheets[1]
        if addr not in cache:
            if len(cache) >= 256:
                cache.clear()
            cache[addr] = pools.sheet(chain.state, addr, *where)
        return cache[addr]

    @staticmethod
    def _client(writer, lines, public: bool = False) -> str:
        try:
            ip = str(writer.get_extra_info("peername")[0])
        except Exception:
            return "?"
        if is_loopback(ip):   # a local reverse proxy: the client is the address it saw
            for line in lines[1:]:
                name, _, value = line.partition(":")
                if name.strip().lower() == "x-forwarded-for" and value.strip():
                    return value.split(",")[-1].strip()
            if public:
                # A gateway is reached through its proxy, which always says who the
                # client is. A request without it shares one strict quota and is
                # never exempt, as a local address would be (review, point 11).
                return UNKNOWN_CLIENT
        return ip

    def _block(self, height: int) -> Block:
        """A final block, decoded once: blocks never change, so a busy history page
        does not decode the same large block for every visitor (review, point 11)."""
        cache = self._blocks
        hit = cache.get(height)
        if hit is not None:
            return hit[0]
        raw = self.service.node.chain.store.get(height)[0]
        block = Block.decode(raw)
        if len(raw) <= HISTORY_CACHE_BYTES:
            while cache and self._cached + len(raw) > HISTORY_CACHE_BYTES:
                self._cached -= cache.pop(next(iter(cache)))[1]   # the oldest goes first
            cache[height] = (block, len(raw))
            self._cached += len(raw)
        return block

    def _route(self, method: str, path: str, body: bytes):
        node = self.service.node
        chain = node.chain
        parts = [p for p in path.split("/") if p]
        p = chain.params
        scalars = chain.state.committed_scalars()
        epoch, seed = chain.mining_info()        # epoch of the next block
        if method == "GET" and parts == ["status"]:
            call_tokens = all(chain.state.rule(rule, chain.height + 1)
                              for rule in (CALL_TOKENS, CONTRACTS, TOKENS))
            contract_nfts = chain.state.nft_calls(chain.height + 1)
            import regam                    # at call time: the package is loaded by then
            return 200, {
                "chain_id": p.chain_id,
                # The version of the code this node runs: deploy/mise-a-jour.sh checks that
                # a restarted validator really runs the version it installed.
                "version": regam.__version__,
                # Do native tokens and collections exist in the next block? (upgrades.py)
                "tokens": chain.state.rule(TOKENS, chain.height + 1),
                # Do smart contracts (rsvm/) exist in the next block? (upgrades.py)
                "contracts": chain.state.rule(CONTRACTS, chain.height + 1),
                # Does the next header carry the root of its contract receipts? (v0.1)
                "contract_receipts": chain.state.rule(CONTRACT_RECEIPTS, chain.height + 1),
                # Mining version 2: Equihash puzzle and random beacon (polw.py, beacon.py).
                "polw2": chain.state.rule(POLW2, chain.height + 1),
                # May a contract call join native tokens in the next block? (upgrades.py)
                "call_tokens": call_tokens,
                # May a contract handle unique pieces in the next block? (upgrades.py)
                "contract_nfts": contract_nfts,
                # Is the miners' pool shared by deposit (one share per `min_deposit`
                # locked) rather than one equal share per ticket? (upgrades.py)
                "deposit_shares": chain.state.rule(DEPOSIT_SHARES, chain.height + 1),
                # The block from which this network shares the pool by deposit, while it
                # does not yet: the wallet page tells the miners in advance. None where
                # the rule is already in force or not scheduled.
                "deposit_shares_from": (chain.state.activations.get(DEPOSIT_SHARES, 0)
                                        if not chain.state.rule(DEPOSIT_SHARES, chain.height + 1)
                                        and chain.state.activations.get(DEPOSIT_SHARES, 0) < NEVER
                                        else None),
                # The gas schedule this node's machine applies to the next block
                # (rsvm/opcodes.py): 3 where the rule CONTRACT_NFTS applies, 2 where
                # only CALL_TOKENS does, 1 elsewhere.
                "gas_schedule": (rsvm.GAS_SCHEDULE_CONTRACT_NFTS if contract_nfts
                                 else rsvm.GAS_SCHEDULE_CALL_TOKENS if call_tokens
                                 else rsvm.GAS_SCHEDULE),
                "create_fee": chain.state.create_fee(chain.height + 1),
                "shard": chain.shard_id,
                "shards": p.shard_count,
                "genesis_hash": chain.genesis_hash.hex(),
                "height": chain.height,
                "tip_hash": chain.tip_hash.hex(),
                "state_root": chain.tip.state_root.hex(),
                "base_fee": str(chain.next_base_fee()),
                "validators": len(chain.validators),
                "votes": sum(chain.validators.values()),
                "excluded": sum(1 for a in scalars["committee"]
                                if chain.state.committed(a).barred_until > scalars["epoch"]),
                "is_validator": node.is_validator,
                "peers": self.service.p2p.peer_count(),
                "known_addresses": len(self.service.p2p.book),
                "mempool": len(node.mempool),
                "total_supply": str(scalars["total_supply"]),
                "burned": str(scalars["burned"]),
                "minted": str(scalars["minted"]),
                "block_reward": str(block_reward(p, chain.height + 1, scalars["minted"])),
                "ticket_pool": str(scalars["ticket_pool"]),
                "epoch": epoch_of(p, max(chain.height, 1)),
                "epoch_block": (max(chain.height, 1) - 1) % p.epoch_blocks + 1 if chain.height else 0,
                "epoch_blocks": p.epoch_blocks,
                "tickets": len(scalars["tickets"]),
                "candidates": len(scalars["candidates"]),
                "block_time_ms": p.block_time_ms,
                # A node that gives test coins (POST /faucet) says so, with one more line:
                # "faucet": true. A node without a tap answers exactly as before the tap
                # existed, so nothing changes on a real network, which never has one.
                **({"faucet": True} if self.faucet is not None else {}),
            }
        if method == "GET" and len(parts) == 2 and parts[0] == "account":
            addr = parse_address(parts[1])
            acc = chain.state.committed(addr)
            return 200, {
                "address": parts[1], "shard": shard_of(addr, p.shard_count),
                "balance": str(acc.balance), "nonce": acc.nonce,
                "pending_nonce": node.mempool.pending_nonce(addr),
                "spendable": str(acc.spendable(chain.height + 1)),
                "locked": str(acc.locked(chain.height + 1)),
                "deposit": str(acc.stake), "jailed": acc.jailed,
                "unbonding": [{"amount": str(a), "release_height": r} for a, r in acc.unbonding],
                "in_committee": addr in chain.validators,
                "votes": chain.validators.get(addr, 0),
                # put aside for not voting: no seat before this epoch (0: not put aside)
                "excluded_until_epoch": acc.barred_until if acc.barred_until > scalars["epoch"] else 0,
                "exclusions": acc.strikes,
                "has_ticket": acc.ticket_epoch == epoch and acc.ticket_epoch >= 0,
            }
        if method == "GET" and parts == ["distribution"]:
            # Who received what in the genesis, and where those coins are now.
            return 200, distribution(self.service.genesis, chain)
        if method == "GET" and len(parts) in (2, 3) and parts[0] == "token":
            # /token/<id>: a native token; /token/<id>/<address>: what that address holds.
            try:
                tid = bytes.fromhex(parts[1])
            except ValueError:
                tid = b""
            token = tokens.get_token(chain.state, tid, committed=True) if len(tid) == 32 else None
            if token is None:
                return 404, {"error": "no such token"}
            info = {"id": tid.hex(), "symbol": token.symbol, "name": token.name,
                    "decimals": token.decimals, "supply": str(token.supply), "open": token.open,
                    "creator": format_address(token.creator), "created_height": token.created}
            if len(parts) == 2:
                return 200, info
            holder = parse_address(parts[2])
            return 200, {"token": info, "address": parts[2],
                         "balance": str(tokens.balance_of(chain.state, tid, holder, committed=True))}
        if method == "GET" and len(parts) in (2, 3, 4) and parts[0] == "contract":
            addr = parse_address(parts[1])
            code = chain.state.committed_record(rsvm.code_key(addr))
            if code is None:
                return 404, {"error": "no contract at this address"}
            if len(parts) == 2:
                return 200, {"address": parts[1], "code_size": len(code),
                             "code_hash": h(b"regam/rsvm-hash", code).hex(),
                             "balance": str(chain.state.committed(addr).balance)}
            if parts[2] == "code" and len(parts) == 3:
                return 200, {"address": parts[1], "code": code.hex()}
            if parts[2] == "storage" and len(parts) == 4:
                try:
                    key = bytes.fromhex(parts[3])
                except ValueError:
                    key = b""
                if len(key) != 32:
                    return 400, {"error": "a storage key is 64 hex characters"}
                value = chain.state.committed_record(rsvm.storage_key(addr, key)) or bytes(32)
                return 200, {"address": parts[1], "key": key.hex(), "value": value.hex()}
            return 404, {"error": "unknown route"}
        if method == "GET" and ((len(parts) in (2, 3) and parts[:2] == ["pool", "list"])
                                or (len(parts) in (3, 4) and parts[:2] == ["pool", "of"])):
            # The pools deployed on this chain, latest first, one line each; with
            # /pool/of/<address>, only those that address created. The index of the
            # store says which contracts they are; what each is worth is read from the
            # state, like its sheet. "next" is the cursor of the page after.
            owner = parse_address(parts[2]) if parts[1] == "of" else None
            cursor = parts[3:] if parts[1] == "of" else parts[2:]
            before = None
            if cursor:
                h_, _, i_ = cursor[0].partition(".")
                before = (int(h_), int(i_))
            height = chain.height + 1
            where = (height, chain.tip.timestamp_ms + chain.params.block_time_ms,
                     epoch_of(chain.params, height))
            rows = chain.store.pools(pools.LIST_PAGE + 1, before, owner)
            lines = []
            for created, _, addr in rows[:pools.LIST_PAGE]:
                try:
                    full = self._pool_sheet(chain, addr, where)
                except pools.PoolError:
                    continue
                if full is not None and full["recognized"]:
                    lines.append(pools.summary(full, created))
            more = len(rows) > pools.LIST_PAGE
            return 200, {"pools": lines, "count": chain.store.pool_count(owner),
                         "next": f"{rows[pools.LIST_PAGE - 1][0]}.{rows[pools.LIST_PAGE - 1][1]}" if more else None,
                         "height": chain.height, "now_ms": where[1]}
        if method == "GET" and len(parts) in (2, 4) and parts[0] == "pool":
            # The sheet of a pool with a lock, or what it would give now for an amount.
            # Read, like any read-only call, in the block a transaction sent now would
            # run in: next height, earliest time that block may carry.
            addr = parse_address(parts[1])
            height = chain.height + 1
            where = (height, chain.tip.timestamp_ms + chain.params.block_time_ms,
                     epoch_of(chain.params, height))
            try:
                if len(parts) == 2:
                    found = self._pool_sheet(chain, addr, where)
                else:
                    found = pools.quote(chain.state, addr, parts[2], int(parts[3]), *where)
            except pools.PoolError as e:
                return 400, {"error": str(e)}
            if found is None:
                return 404, {"error": "no contract at this address"}
            return 200, found
        if method == "GET" and len(parts) == 2 and parts[0] == "receipt":
            try:
                found = chain.receipts_rsvm.get(bytes.fromhex(parts[1]))
            except ValueError:
                found = None
            if found is None:
                return 404, {"error": "no receipt for this transaction (unknown, or too old)"}
            height, receipt = found
            return 200, {"height": height, **receipt.to_json()}
        if method == "POST" and parts == ["contract", "call"]:
            # A read-only run against the latest state: nothing is written, no fee.
            # The call is imagined in the next block: its height, its epoch, and the
            # earliest time that block may carry (the chain's minimum block interval).
            req = json.loads(body)
            to = parse_address(req["to"])
            data = bytes.fromhex(req.get("data", "") or "")
            sender = parse_address(req["from"]) if req.get("from") else ZERO_ADDR
            amount = int(req.get("amount", 0) or 0)
            most = PUBLIC_SIMULATE_GAS if self.public else SIMULATE_GAS
            gas = min(int(req.get("gas", most) or most), most)
            if len(data) > rsvm.MAX_CALLDATA or amount < 0 or gas < 0:
                return 400, {"error": "bad call"}
            if chain.state.committed_record(rsvm.code_key(to)) is None:
                return 404, {"error": "no contract at this address"}
            height = chain.height + 1
            # Tokens imagined with the call: as the transaction CONTRACT_CALL_TOKEN
            # would join them, and only where its rule applies.
            token, token_amount = b"", 0
            if req.get("token"):
                token = bytes.fromhex(req["token"])
                token_amount = int(req.get("token_amount", 0) or 0)
                if len(token) != 32 or not 0 < token_amount < 1 << 64:
                    return 400, {"error": "bad call"}
                if not (chain.state.rule(CALL_TOKENS, height) and chain.state.rule(TOKENS, height)):
                    return 400, {"error": "this network does not join tokens to a call"}
            # A piece imagined with the call, as CONTRACT_CALL_NFT would join it.
            nft, nft_number = b"", 0
            if req.get("collection"):
                nft = bytes.fromhex(req["collection"])
                nft_number = int(req.get("piece", 0) or 0)
                if len(nft) != 32 or not 0 < nft_number < 1 << 64 or token:
                    return 400, {"error": "bad call"}
                if not chain.state.nft_calls(height):
                    return 400, {"error": "this network does not join a piece to a call"}
            timestamp_ms = chain.tip.timestamp_ms + chain.params.block_time_ms
            epoch = epoch_of(chain.params, height)
            result, logs = rsvm.simulate(chain.state, sender, to, data, amount, gas, height,
                                         timestamp_ms, epoch, token, token_amount, nft, nft_number)
            execution = gas - result.gas_left
            intrinsic = rsvm.intrinsic_gas(bytes(40) + data if token or nft else data, False,
                                           joins_tokens=bool(token), joins_piece=bool(nft))
            return 200, {
                "success": result.success, "output": result.output[:rsvm.MAX_OUTPUT].hex(),
                "output_size": len(result.output),
                "output_truncated": len(result.output) > rsvm.MAX_OUTPUT, "error": result.error,
                # What the machine used, what a transaction adds before the first
                # instruction, and the two together: the gas to allow for a real call.
                "gas_used": execution, "gas_intrinsic": intrinsic,
                "gas_total": execution + intrinsic, "gas_limit": gas,
                # The block the call was imagined in: the three values the machine saw
                # (HEIGHT, EPOCH, TIMESTAMP), read from the last final block.
                "context": {"height": height, "epoch": epoch, "timestamp_ms": timestamp_ms,
                            "committed_height": chain.height},
                "logs": [{"address": format_address(lg.address),
                          "topics": [t.hex() for t in lg.topics], "data": lg.data.hex()}
                         for lg in logs],
            }
        if method == "GET" and len(parts) == 2 and parts[0] == "assets":
            # What the address holds now. The index only says where to look (what it
            # ever received); balances and owners are read from the state.
            addr = parse_address(parts[1])
            st = chain.state
            held, pieces = [], []
            token_ids = chain.store.assets(addr, 0, ASSETS_PAGE + 1)
            piece_ids = chain.store.assets(addr, 1, ASSETS_PAGE + 1)
            for tid in token_ids[:ASSETS_PAGE]:
                token = tokens.get_token(st, tid, committed=True)
                balance = tokens.balance_of(st, tid, addr, committed=True)
                if token is not None and balance > 0:
                    held.append({"id": tid.hex(), "symbol": token.symbol, "name": token.name,
                                 "decimals": token.decimals, "open": token.open,
                                 "balance": str(balance)})
            names: dict[bytes, object] = {}
            for pid in piece_ids[:ASSETS_PAGE]:
                cid, number = pid[:32], int.from_bytes(pid[32:], "big")
                piece = nfts.get_piece(st, cid, number, committed=True)
                if piece is None or piece.owner != addr:
                    continue          # given away or destroyed since
                if cid not in names:
                    names[cid] = nfts.get_collection(st, cid, committed=True)
                c = names[cid]
                pieces.append({"collection": cid.hex(), "symbol": c.symbol if c else "",
                               "name": c.name if c else "", "number": number,
                               "label": piece.label, "digest": piece.digest.hex()})
            held.sort(key=lambda t: (t["symbol"], t["id"]))
            pieces.sort(key=lambda q: (q["symbol"], q["collection"], q["number"]))
            return 200, {"address": parts[1], "tokens": held, "pieces": pieces,
                         "more": len(token_ids) > ASSETS_PAGE or len(piece_ids) > ASSETS_PAGE}
        if method == "GET" and len(parts) in (2, 3) and parts[0] == "collection":
            # /collection/<id>: a collection; /collection/<id>/<number>: one of its pieces.
            try:
                cid = bytes.fromhex(parts[1])
                number = int(parts[2]) if len(parts) == 3 else 0
            except ValueError:
                cid, number = b"", 0
            c = nfts.get_collection(chain.state, cid, committed=True) if len(cid) == 32 else None
            if c is None:
                return 404, {"error": "no such collection"}
            info = _collection_info(cid, c)
            if len(parts) == 2:
                return 200, info
            piece = nfts.get_piece(chain.state, cid, number, committed=True) \
                if 0 < number <= c.minted else None
            if piece is None:
                return 404, {"error": "no such piece"}
            return 200, {"collection": info, "number": number,
                         "owner": format_address(piece.owner), "digest": piece.digest.hex(),
                         "label": piece.label}
        if method == "GET" and parts == ["validators"]:
            return 200, {"validators": [
                {"address": format_address(a), "deposit": str(chain.state.committed(a).stake),
                 "votes": chain.validators[a]}
                for a in sorted(chain.validators)],
                "excluded": [
                {"address": format_address(a),
                 "until_epoch": chain.state.committed(a).barred_until}
                for a in sorted(scalars["committee"])
                if chain.state.committed(a).barred_until > scalars["epoch"]]}
        if method == "GET" and parts == ["peers"]:
            p2p = self.service.p2p
            return 200, {
                "node_id": p2p.node_id.hex(),
                "public_address": (f"{p2p.public_addr[0]}:{p2p.public_addr[1]}"
                                   if p2p.public_addr else None),
                "connected": sorted(k.hex() for k in p2p.peers),
                "known_addresses": len(p2p.book),
                "target": p2p.target_peers,
                "banned": len(p2p.guard.banned()),
            }
        if method == "GET" and parts == ["invite"]:
            # Saved by "regam invite --save": genesis and peers, nothing secret. It lets
            # another server join with the address of this node alone.
            home = self.service.home
            path = os.path.join(home, "invitation.txt") if home else ""
            if not path or not os.path.exists(path):
                return 404, {"error": "no invitation saved on this node"}
            with open(path) as f:
                return 200, {"invitation": f.read().strip()}
        if method == "GET" and len(parts) == 2 and parts[0] == "mining":
            addr = parse_address(parts[1])
            acc = chain.state.committed(addr)
            if acc.jailed:
                reason = "identity barred after a double vote"
            elif acc.stake < p.min_deposit:
                reason = "a deposit of at least the minimum is required"
            elif acc.ticket_epoch == epoch or addr in node.mempool.tickets:
                reason = "this identity already has its ticket for the epoch"
            else:
                reason = ""
            return 200, {
                "chain_id": p.chain_id, "epoch": epoch, "seed": seed.hex(),
                "puzzle": chain.puzzle_info(),
                # The miner's hash onion (beacon.py), for a version 2 ticket.
                "onion": onion_json(chain.onion_of(addr)),
                "epoch_ends_at": (epoch + 1) * p.epoch_blocks, "height": chain.height,
                "can_mine": not reason, "reason": reason,
                "min_deposit": str(p.min_deposit), "deposit": str(acc.stake),
                "pending_nonce": node.mempool.pending_nonce(addr),
                "fee": str(p.base_fee * p.max_fee_multiplier),
            }
        # "/h/<height>" is the same as "/block/<height>", for the live page: some content
        # filters block every address that holds the word "block".
        if method == "GET" and parts and parts[0] == "history" and len(parts) in (2, 3):
            # /history/<address>[/<before height>]: the latest 50 transactions of an
            # address, newest first; "next" gives the height to ask for the page after.
            # The cursor is "<height>.<position>": a page may end in the middle of a
            # block, and the next one starts right after its last transaction (review,
            # point 16). A bare height (older pages) still means "below that block".
            addr = parse_address(parts[1])
            if len(parts) == 3:
                h_, _, i_ = parts[2].partition(".")
                before, before_idx = int(h_), (int(i_) if i_ else None)
            else:
                before, before_idx = chain.height + 1, None
            rows = chain.store.history(addr, HISTORY_PAGE, before, before_idx)
            out = []
            for height, idx in rows:
                b = self._block(height)
                tx = b.txs[idx]
                out.append({"height": height, "timestamp_ms": b.header.timestamp_ms,
                            "hash": tx.hash.hex(), "kind": tx.kind,
                            "from": format_address(tx.sender),
                            "to": format_address(tx.to) if tx.to != ZERO_ADDR else None,
                            "amount": str(tx.amount), "token": _token_of(tx), "collection": _collection_of(tx),
                         "piece": _piece_of(tx), **_joined_of(tx),
                            "outgoing": tx.sender == addr})
            return 200, {"address": parts[1], "txs": out,
                         "next": f"{rows[-1][0]}.{rows[-1][1]}" if len(rows) == HISTORY_PAGE
                         else None}
        if method == "GET" and len(parts) == 2 and parts[0] in ("block", "h", "bloc"):
            height = int(parts[1])
            if not 1 <= height <= chain.height:
                return 404, {"error": "no such block"}
            raw_block, raw_commit = chain.store.get(height)
            block, commit = Block.decode(raw_block), Commit.decode(raw_commit)
            hdr = block.header
            # Votes that came after the block was final are carried by the next block:
            # the chain's own record of who signed is the one to show.
            signers = {v.validator for v in commit.votes}
            # The votes for this block that the chain itself checked and counted: those
            # the next block carries (each one checked when that block was accepted; the
            # count of absences uses them), or, for the last block, those checked one by
            # one as they came. The certificate stored with the block may hold votes its
            # check left out: `signers` shows them too, `counted_signers` never does.
            # Read only: nothing here takes part in consensus (deploy/mise-a-jour.sh).
            if height < chain.height:
                counted = {v.validator for v in Block.decode(chain.store.get(height + 1)[0]).votes}
            else:
                counted = set(chain.tip_votes)
            signers |= counted
            return 200, {
                "height": hdr.height, "hash": block.hash.hex(),
                "parent_hash": hdr.parent_hash.hex(), "state_root": hdr.state_root.hex(),
                "timestamp_ms": hdr.timestamp_ms, "proposer": format_address(hdr.proposer),
                "base_fee": str(hdr.base_fee),
                "txs": [{"hash": tx.hash.hex(), "kind": tx.kind,
                         "from": format_address(tx.sender), "to": format_address(tx.to),
                         "amount": str(tx.amount), "nonce": tx.nonce,
                         "token": _token_of(tx), "collection": _collection_of(tx),
                         "piece": _piece_of(tx), **_joined_of(tx)} for tx in block.txs],
                "tickets": sum(1 for tx in block.txs if tx.kind == TICKET),
                "evidence": len(block.evidence),
                # Measured by this node when it executed the block (not consensus):
                # absent for blocks it only read from disk. `exec_source` says how the
                # block came: "construit" (this node proposed it), "valide" (a proposal
                # it checked), "rejeu" (read from disk at start).
                "exec_ms": (round(chain.block_metrics[height][0], 1)
                            if height in chain.block_metrics else None),
                "gas_used": (chain.block_metrics[height][1]
                             if height in chain.block_metrics else None),
                "exec_source": (chain.block_metrics[height][2]
                                if height in chain.block_metrics else None),
                # Merkle root of the block's contract receipts, computed by every node:
                # two nodes may compare it. From the rule CONTRACT_RECEIPTS (RSVM v0.1)
                # the header carries it too (rsvm_root), checked by every validator.
                "receipts_root_rsvm": (chain.rsvm_roots[height].hex()
                                       if height in chain.rsvm_roots else None),
                "rsvm_root": hdr.rsvm_root.hex() if hdr.rsvm_root is not None else None,
                "shard": hdr.shard_id,
                "receipts_in": len(block.inbound),
                "receipts_out": len(chain.outgoing.get(height, ())),
                "commit_round": commit.round,
                "signers": [format_address(a) for a in sorted(signers)],
                "counted_signers": [format_address(a) for a in sorted(counted)],
            }
        if method == "POST" and parts == ["tx"]:
            if not self.allow_tx:
                return 403, {"error": "this node is read-only; submit transactions to another node"}
            tx = Transaction.decode(bytes.fromhex(json.loads(body)["tx"]))
            self.service.submit_tx(tx)
            return 200, {"hash": tx.hash.hex()}
        return 404, {"error": "unknown route"}
