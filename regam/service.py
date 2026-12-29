"""A running node: chain + consensus driver + P2P + RPC, wired together."""
from __future__ import annotations

import asyncio
import json
import os
import threading

from .block import Block, Commit, Proposal, Vote, proposal_hash
from .chain import BlockError, Genesis
from .codec import CodecError, Reader, Writer
from .consensus import ConsensusError
from .crypto import KeyPair, h, verify
from . import noise, polw, pqauth
from .driver import ConsensusDriver, Timing
from .faucet import Faucet
from .mempool import MempoolError
from .node import Node
from .p2p import (MSG_BLOCKS, MSG_GET_BLOCKS, MSG_PROPOSAL, MSG_STATUS, MSG_TX, MSG_VOTE,
                  P2P, Peer)
from .rpc import RpcServer
from .storage import SqliteStore
from .transaction import Transaction, TxError
from .upgrades import shares_a_real_number

SYNC_BATCH = 50
SYNC_BYTES = 8 * 1024 * 1024


def load_or_create_node_key(path: str):
    """The node's long-term network identity (separate from any validator key)."""
    if os.path.exists(path):
        with open(path) as f:
            return noise.key_from_bytes(bytes.fromhex(json.load(f)["private_key"]))
    key = noise.generate_key()
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)   # owner-only file
    with os.fdopen(fd, "w") as f:
        json.dump({"public_key": noise.public_bytes(key).hex(),
                   "private_key": noise.key_to_bytes(key).hex()}, f, indent=2)
    return key


class NodeService:
    def __init__(self, genesis: Genesis, keypair: KeyPair | None = None,
                 home: str | None = None, host: str = "127.0.0.1", p2p_port: int = 0,
                 rpc_port: int = 0, rpc_host: str = "127.0.0.1", peers=(),
                 timing: Timing | None = None, name: str = "", log=None,
                 allowed_peers=None, max_peers: int = 64, rpc_allow_tx: bool = True,
                 mine: bool = True, public_addr: tuple[str, int] | None = None,
                 target_peers: int = 8, discover: bool = True,
                 discover_every: float = 5.0, guard=None, public_gateway: bool = False,
                 faucet=None, pq_auth: str = pqauth.LEARN, pq_pins=None, pq: bool = True) -> None:
        if genesis.params.shard_count != 1:
            # Receipts between shards are not carried by the network protocol yet:
            # coins sent to another shard would never arrive.
            raise ValueError("this version runs several shards in the local simulator only")
        self.home = home
        self.genesis = genesis    # read by GET /distribution: its labels are nowhere else
        store = sign_path = ckpt_path = None
        node_key = noise.generate_key()   # used as is when the node has no home directory
        if home:
            os.makedirs(home, exist_ok=True)
            store = SqliteStore(os.path.join(home, "chain.db"))
            sign_path = os.path.join(home, "sign_state.json")
            ckpt_path = os.path.join(home, "reprise.ckpt")   # fast restart (checkpoint.py)
            node_key = load_or_create_node_key(os.path.join(home, "node_key.json"))
        # The node's post-quantum key for the network and what it remembers of its peers'
        # (pqauth.py). `pq=False`: a node of a version that had none, for the tests.
        pq_key = pins = None
        if pq:
            pq_key = (pqauth.load_or_create_key(os.path.join(home, "node_pq_key.json")) if home
                      else KeyPair.generate())
            pins = pqauth.Pins(os.path.join(home, "pq_pins.json") if home else None, pq_pins, report=log)
        self.node = Node(genesis, keypair, store, name, sign_path, checkpoint_path=ckpt_path)
        block_time = self.node.chain.params.block_time_ms / 1000
        self.timing = timing or Timing(block_interval=block_time)
        self.mine = mine and keypair is not None   # a node with an identity mines its ticket
        self._miner: asyncio.Task | None = None
        self._miner_job: tuple | None = None       # (epoch, seed) being solved
        self._miner_stop: threading.Event | None = None
        self._solution: tuple | None = None        # ((epoch, seed), puzzle nonce)
        self.node_id = noise.public_bytes(node_key)
        prologue = b"regam/p2p/1" + self.node.chain.genesis_hash
        book = os.path.join(home, "peers.json") if home else None
        self.p2p = P2P(self, host, p2p_port, node_key, prologue, allowed_peers, max_peers,
                       public_addr=public_addr, book_path=book, target_peers=target_peers,
                       discover=discover, discover_every=discover_every, guard=guard,
                       pq_key=pq_key, pq_mode=pq_auth, pq_pins=pins, log=log)
        self.pq_id = self.p2p.pq_id                # the fingerprint of its post-quantum key
        chain = self.node.chain
        if log is not None and shares_a_real_number(chain.genesis_hash, chain.params.chain_id):
            log(f"attention : ce réseau porte le numéro d'un réseau réel ({chain.params.chain_id}). Ce "
                "qui est signé ici vaut aussi là-bas : n'y utilise aucune clé du réseau réel. Un "
                "nouveau réseau (regam init) tire son propre numéro.")
        # The tap of a test network (faucet.py), when the configuration asks for one:
        # never on a real network, nor on one that shares its number, whatever the
        # configuration says.
        self.faucet = Faucet.from_config(faucet, chain.genesis_hash, chain.params.chain_id, log)
        self.rpc = RpcServer(self, rpc_host, rpc_port, rpc_allow_tx, guard=self.p2p.guard,
                             public=public_gateway, faucet=self.faucet)
        self.driver = ConsensusDriver(self.node, self.broadcast, self.timing, self._committed)
        self.initial_peers = list(peers)
        self.log = log
        self._signing_blocked = False              # told to whoever runs the node, once
        self._seen: set[bytes] = set()
        self._sync_until = 0.0
        self._ticker: asyncio.Task | None = None
        self._loop: asyncio.AbstractEventLoop | None = None

    # ----------------------------------------------------------------- lifecycle
    async def start(self) -> None:
        self._loop = asyncio.get_running_loop()
        await self.p2p.start()
        await self.rpc.start()
        for peer in self.initial_peers:   # (host, port) or (host, port, node key)
            self.p2p.add_peer(*peer)
        self.driver.start()
        self._ticker = self._loop.create_task(self._tick())

    async def stop(self) -> None:
        self.driver.stop()
        if self._miner_stop is not None:
            self._miner_stop.set()
        if self._miner is not None:
            await asyncio.gather(self._miner, return_exceptions=True)
        if self._ticker is not None:
            self._ticker.cancel()
            await asyncio.gather(self._ticker, return_exceptions=True)
        await self.rpc.stop()
        await self.p2p.stop()
        with self.driver.block_execution():
            self.node.chain.drop_pending()
        self.node.chain.save_checkpoint()   # the next start resumes from here
        self.node.chain.store.close()

    async def _tick(self) -> None:
        t = self.timing
        while True:
            await asyncio.sleep(t.gossip)
            self.p2p.broadcast(MSG_STATUS, self._status())
            now = self._loop.time()
            self.driver.retry()          # a vote the disk refused to record: ask for it again
            if now - self.driver.last_commit > t.block_interval + t.gossip:
                self.driver.regossip()   # no block for a while: heal lost messages
            self._sync_if_behind()
            self._maybe_mine()
            self._watch_signing_state()

    def _watch_signing_state(self) -> None:
        """Say it once when the signing state cannot be written to disk (the validator
        signs nothing meanwhile), and once when the disk takes it again."""
        error = self.node.storage_error
        if (error is not None) == self._signing_blocked:
            return
        self._signing_blocked = error is not None
        if self.log is None:
            return
        if error is not None:
            self.log(f"ALERTE : l'état de signature ne s'écrit pas sur le disque ({error}) ; "
                     "ce validateur ne signe plus rien tant que l'écriture échoue")
        else:
            self.log("l'état de signature s'écrit de nouveau sur le disque : ce validateur signe à nouveau")

    # --------------------------------------------------------------- light mining
    def _maybe_mine(self) -> None:
        """Once per epoch, solve the puzzle in a background thread and submit the ticket."""
        if not self.mine:
            return
        job = self.node.mining_job()
        if self._miner is not None and not self._miner.done():
            if job != self._miner_job:
                self._miner_stop.set()     # the epoch changed, or the ticket is no longer needed
            return
        if job is None:
            return
        if self._solution is not None and self._solution[0] == job:
            self._submit_ticket(job, self._solution[1])   # solved, but not accepted yet
            return
        self._miner_job, self._miner_stop = job, threading.Event()
        self._miner = self._loop.create_task(self._solve(job, self._miner_stop))

    async def _solve(self, job: tuple, stop: threading.Event) -> None:
        node = self.node
        started = self._loop.time()
        epoch, seed, version, onion = job
        nonce = await asyncio.to_thread(polw.make_proof, node.chain.params, version, seed,
                                        node.kp, epoch, onion, stop)
        if nonce is None:
            return
        self._solution = (job, nonce)
        if self.log is not None:
            self.log(f"ticket de minage résolu pour l'époque {job[0]} "
                     f"en {self._loop.time() - started:.1f} s")
        self._submit_ticket(job, nonce)

    def _submit_ticket(self, job: tuple, nonce: bytes) -> None:
        if self.node.mining_job() != job:
            return
        try:
            self.submit_tx(self.node.make_ticket(job[0], nonce))
        except MempoolError:
            pass   # for instance no coins yet for the fee: tried again at the next tick

    # ------------------------------------------------------------------- helpers
    def _status(self) -> bytes:
        return Writer().u64(self.node.chain.height).done()

    def _mark(self, key: bytes) -> None:
        if len(self._seen) > 200_000:
            self._seen.clear()
        self._seen.add(key)

    def broadcast(self, mtype: int, payload: bytes, exclude: Peer | None = None) -> None:
        self._mark(h(b"regam/msg", bytes([mtype]), payload))
        self.p2p.broadcast(mtype, payload, exclude)

    def submit_tx(self, tx: Transaction) -> None:
        """Entry point for the RPC: raises MempoolError when the tx is refused."""
        self.node.mempool.add(tx)
        self.broadcast(MSG_TX, tx.encode())

    def _committed(self, block: Block, commit: Commit) -> None:
        self.p2p.broadcast(MSG_STATUS, self._status())
        if self.log is not None:
            self.log(f"bloc #{block.header.height} final  round={commit.round} "
                     f"tx={len(block.txs)} signatures={len(commit.votes)} "
                     f"pairs={self.p2p.peer_count()} hash={block.hash.hex()[:12]}")

    # ---------------------------------------------------------------- P2P events
    def hello_payload(self) -> bytes:
        chain = self.node.chain
        w = Writer().u32(chain.params.chain_id).raw(chain.genesis_hash)
        return w.u64(chain.height).done()

    def check_hello(self, peer: Peer, payload: bytes) -> bool:
        r = Reader(payload)
        chain_id, genesis_hash, height = r.u32(), r.raw(32), r.u64()
        r.end()
        chain = self.node.chain
        if chain_id != chain.params.chain_id or genesis_hash != chain.genesis_hash:
            return False   # another network
        peer.height = height
        return True

    def on_peer(self, peer: Peer) -> None:
        self._sync_if_behind()

    def on_message(self, peer: Peer, mtype: int, payload: bytes) -> None:
        try:
            self._dispatch(peer, mtype, payload)
        except (CodecError, TxError, BlockError, ConsensusError, OverflowError, KeyError) as e:
            raise ValueError(f"bad message from peer: {e}") from e   # P2P drops the peer

    def _dispatch(self, peer: Peer, mtype: int, payload: bytes) -> None:
        if mtype in (MSG_TX, MSG_PROPOSAL, MSG_VOTE):
            key = h(b"regam/msg", bytes([mtype]), payload)
            if key in self._seen:
                return
            if mtype == MSG_TX:
                try:
                    self.node.mempool.add(Transaction.decode(payload))
                except MempoolError as e:
                    if str(e) == "invalid signature":
                        # An honest node relays only what it verified: this was forged.
                        raise ValueError("forged transaction signature") from e
                    return
            elif mtype == MSG_VOTE:
                r = Reader(payload)
                vote = Vote.read(r)
                r.end()
                if self._forged_vote(vote):
                    raise ValueError("forged vote signature")
                if not self.driver.on_vote(vote):
                    return
            else:
                proposal = Proposal.decode(payload)
                if self._forged_proposal(proposal):
                    raise ValueError("forged proposal signature")
                if not self.driver.on_proposal(proposal):
                    return
            self._mark(key)
            self.p2p.broadcast(mtype, payload, exclude=peer)   # relay what was new and valid
        elif mtype == MSG_STATUS:
            r = Reader(payload)
            peer.height = r.u64()
            r.end()
            if peer.height > self.node.chain.height:
                # Give our own consensus a moment to commit before asking for blocks.
                self._loop.call_later(min(0.5, self.timing.block_interval + 0.1),
                                      self._sync_if_behind)
        elif mtype == MSG_GET_BLOCKS:
            r = Reader(payload)
            start, count = r.u64(), min(r.u32(), SYNC_BATCH)
            r.end()
            self._send_blocks(peer, start, count)
        elif mtype == MSG_BLOCKS:
            self._on_blocks(peer, payload)

    # ------------------------------------------------------------- forged messages
    # Checking a post-quantum signature costs CPU: a peer that sends signatures that
    # cannot be valid is cut off and its address scored (guard.py), instead of being
    # allowed to make the node verify them for free. Votes and proposals that are
    # merely late or for another round are never punished: only a signature that
    # fails under the very key of its author.
    def _known_pubkey(self, addr: bytes) -> bytes | None:
        chain = self.node.chain
        return chain.pubkeys.get(addr) or chain.tip_pubkeys.get(addr)

    def _forged_vote(self, vote: Vote) -> bool:
        chain = self.node.chain
        pub = self._known_pubkey(vote.validator)
        return (pub is not None and vote.chain_id == chain.params.chain_id
                and vote.shard_id == chain.shard_id
                and not verify(pub, vote.sign_hash, vote.signature))

    def _forged_proposal(self, p: Proposal) -> bool:
        chain = self.node.chain
        pub = self._known_pubkey(p.proposer)
        if pub is None or p.height != chain.height + 1:
            return False
        digest = proposal_hash(chain.params.chain_id, p.height, p.round, p.block.hash,
                               p.pol_round)
        return not verify(pub, digest, p.signature)

    # ---------------------------------------------------------------------- sync
    def _sync_if_behind(self) -> None:
        if self._loop.time() < self._sync_until:
            return
        height = self.node.chain.height
        best = None
        for conns in self.p2p.peers.values():
            peer = conns[0]
            if peer.height > height and (best is None or peer.height > best.height):
                best = peer
        if best is not None:
            self._sync_until = self._loop.time() + 3.0
            best.send(MSG_GET_BLOCKS, Writer().u64(height + 1).u32(SYNC_BATCH).done())

    def _send_blocks(self, peer: Peer, start: int, count: int) -> None:
        store, top = self.node.chain.store, self.node.chain.height
        w, n, size = Writer(), 0, 0
        body = Writer()
        for height in range(start, min(start + count, top + 1)):
            if height < 1:
                break
            raw_block, raw_commit = store.get(height)
            body.var(raw_block).var(raw_commit)
            n += 1
            size += len(raw_block) + len(raw_commit)
            if size > SYNC_BYTES:
                break
        peer.send(MSG_BLOCKS, w.u32(n).raw(body.done()).done())

    def _on_blocks(self, peer: Peer, payload: bytes) -> None:
        r = Reader(payload)
        start = self.node.chain.height
        try:
            with self.driver.block_execution():
                for _ in range(min(r.u32(), SYNC_BATCH)):
                    raw_block, raw_commit = r.var(), r.var()
                    block = Block.decode(raw_block)
                    if block.header.height != self.node.chain.height + 1:
                        continue
                    # commit_block verifies the 2/3 finality certificate first.
                    self.node.on_commit(block, Commit.decode(raw_commit))
        finally:
            applied = self.node.chain.height - start
            if applied:
                self.driver.last_commit = self._loop.time()
                self.driver.new_height()
        self._sync_until = 0.0
        if applied:
            self.p2p.broadcast(MSG_STATUS, self._status())
            if self.log is not None:
                self.log(f"synchronisé jusqu'au bloc #{self.node.chain.height} (+{applied})")
            self._sync_if_behind()
