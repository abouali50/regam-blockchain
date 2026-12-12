"""Fast restart (regam/checkpoint.py): a node that starts again resumes from a
picture of the state at a final block and replays only what came after, and the
picture is never trusted without being checked against the blocks on disk.
Author: Aziz Mernissi"""
import os

import pytest

from regam import UNIT, Genesis, KeyPair, Node, transfer
from regam import checkpoint
from regam.block import Block
from regam.network import LocalNetwork
from regam.rsvm import assemble, contract_address, storage_key, to_word
from regam.storage import SqliteStore
from regam.transaction import contract_call, contract_deploy, stake, token_create, token_transfer, unstake
from regam.tokens import balance_of, token_id

from test_regam import CID, FEE, P
from test_rsvm import COUNTER, WORD0

DEPOSIT = 10 * P.min_deposit


class Rig:
    """Four validators with their blocks in SQLite and a checkpoint file each, like
    a real node directory; a restart builds a new Node from what is on disk."""

    def __init__(self, tmp_path, n=4):
        self.tmp = tmp_path
        self.keys = [KeyPair.generate() for _ in range(n)]
        self.alice, self.bob = KeyPair.generate(), KeyPair.generate()
        self.genesis = Genesis(P, 1_700_000_000_000,
                               {self.alice.address: 1_000 * UNIT, self.bob.address: 100 * UNIT,
                                **{k.address: 10 * UNIT for k in self.keys}},
                               [(k.public, DEPOSIT) for k in self.keys])
        self.nodes = [self.boot(i) for i in range(n)]
        self.net = LocalNetwork(list(self.nodes))

    def ckpt(self, i):
        return str(self.tmp / f"node{i}" / "reprise.ckpt")

    def boot(self, i, checkpoint_path=None):
        home = self.tmp / f"node{i}"
        home.mkdir(parents=True, exist_ok=True)
        store = SqliteStore(str(home / "chain.db"))
        return Node(self.genesis, self.keys[i], store, f"v{i}", str(home / "sign.json"),
                    checkpoint_path=checkpoint_path or self.ckpt(i))

    def restart(self, i, **kw):
        self.nodes[i].chain.store.close()
        self.nodes[i] = self.boot(i, **kw)
        self.net = LocalNetwork(list(self.nodes))
        return self.nodes[i]

    def send(self, tx):
        self.net.next_proposer().mempool.add(tx)

    def step(self, n=1):
        for _ in range(n):
            self.net.step()


def _activity(rig):
    """Twelve blocks with a bit of everything the state can hold: transfers, a
    native token, a contract and its storage, a validator's ticket."""
    alice, bob = rig.alice, rig.bob
    rig.send(transfer(alice, bob.address, 5 * UNIT, 0, FEE, CID))
    rig.step()
    rig.send(token_create(alice, 1_000, 0, "TST", "Jeton", 1, FEE, CID, True))
    rig.step()
    tid = token_id(alice.address, 1)
    rig.send(token_transfer(alice, tid, bob.address, 250, 2, FEE, CID))
    rig.step()
    rig.send(contract_deploy(alice, assemble(COUNTER), 3, P.base_fee, CID, gas=200_000))
    rig.step()
    addr = contract_address(alice.address, 3)
    rig.send(contract_call(bob, addr, b"", 0, P.base_fee, CID, gas=100_000))
    rig.step()
    rig.send(contract_call(alice, addr, b"", 4, P.base_fee, CID, gas=100_000))
    rig.net.mine()                                   # tickets of the validators
    rig.step()
    rig.send(stake(bob, 20 * UNIT, 1, FEE, CID))      # bob puts a deposit...
    while rig.nodes[0].chain.height < 9:
        rig.step()
    # ... and takes part of it back: the release queue is in use until
    # 10 + unbonding_blocks, after the last picture of the run
    rig.send(unstake(bob, 5 * UNIT, 2, FEE, CID))
    while rig.nodes[0].chain.height < 12:
        rig.step()
    return tid, addr


def _same_everywhere(nodes):
    roots = {n.chain.tip.state_root for n in nodes}
    heights = {n.chain.height for n in nodes}
    assert len(roots) == 1 and len(heights) == 1, (roots, heights)
    for n in nodes:
        assert n.chain.state.root() == n.chain.tip.state_root
        assert n.chain.state.check_supply()


def test_un_noeud_reprend_au_dernier_point_et_relit_seulement_la_suite(tmp_path, monkeypatch):
    monkeypatch.setattr(checkpoint, "CHECKPOINT_EVERY", 5)
    rig = Rig(tmp_path)
    tid, addr = _activity(rig)
    _same_everywhere(rig.nodes)
    # pictures were written at heights 5 and 10 (the file holds the latest)
    pic = checkpoint.read(rig.ckpt(0))
    assert pic["height"] == 10
    assert pic["tip_hash"] == Block.decode(rig.nodes[1].chain.store.get(10)[0]).hash
    before = rig.nodes[0].chain.tip
    node = rig.restart(0)
    assert node.chain.resumed_at == 10 and node.chain.resume_note == ""
    assert node.chain.height == 12 and node.chain.tip == before
    _same_everywhere(rig.nodes)
    st = node.chain.state
    assert balance_of(st, tid, rig.bob.address) == 250
    assert to_word(st.committed_record(storage_key(addr, WORD0))) == 2
    assert node.chain.validators == rig.nodes[1].chain.validators
    assert node.chain.tip_votes.keys() == rig.nodes[1].chain.tip_votes.keys()
    assert st.get(rig.bob.address).unbonding and st.queue == rig.nodes[1].chain.state.queue
    # the metrics of the two replayed blocks say "rejeu"; the older ones are gone
    assert {m[2] for m in node.chain.block_metrics.values()} == {"rejeu"}
    assert sorted(node.chain.block_metrics) == [11, 12]
    # and the network goes on with it, as proposer and as voter
    for _ in range(8):
        rig.send(transfer(rig.alice, rig.bob.address, UNIT, rig.nodes[1].mempool.pending_nonce(rig.alice.address),
                          FEE, CID))
        rig.step()
    _same_everywhere(rig.nodes)
    assert rig.nodes[0].chain.height == 20
    assert all(rig.nodes[0].chain.block_metrics[h][2] in ("construit", "valide") for h in range(13, 21))


def test_un_arret_propre_laisse_un_point_a_la_hauteur_exacte(tmp_path, monkeypatch):
    monkeypatch.setattr(checkpoint, "CHECKPOINT_EVERY", 1_000)   # no periodic picture
    rig = Rig(tmp_path)
    _activity(rig)
    assert not os.path.exists(rig.ckpt(2))
    assert rig.nodes[2].chain.save_checkpoint()          # what NodeService.stop() does
    node = rig.restart(2)
    assert node.chain.resumed_at == 12 and node.chain.height == 12
    assert node.chain.block_metrics == {}                # nothing replayed at all
    _same_everywhere(rig.nodes)
    rig.step(3)
    _same_everywhere(rig.nodes)


def test_une_image_alteree_ou_etrangere_est_ignoree_et_la_chaine_relue(tmp_path, monkeypatch):
    monkeypatch.setattr(checkpoint, "CHECKPOINT_EVERY", 5)
    rig = Rig(tmp_path)
    _activity(rig)
    path = rig.ckpt(1)
    good = open(path, "rb").read()

    def restart_with(data):
        """Restart node 1 with `data` as its only picture (no previous one to fall back on)."""
        open(path, "wb").write(data)
        if os.path.exists(checkpoint.previous_path(path)):
            os.remove(checkpoint.previous_path(path))
        return rig.restart(1)

    # 1. a flipped byte: the digest no longer matches
    bad = bytearray(good)
    bad[40] ^= 1
    node = restart_with(bad)
    assert node.chain.resumed_at == 0 and "digest" in node.chain.resume_note
    assert node.chain.height == 12
    _same_everywhere(rig.nodes)
    # 2. a consistent file (right digest) whose state was tampered with: one balance
    #    raised by one coin. The digest passes; the state root does not.
    #    (written through encode() from a chain whose state was changed in memory)
    tampered_chain = rig.nodes[1].chain
    acc = tampered_chain.state.accounts[rig.bob.address]
    acc.balance += 1
    forged = checkpoint.encode(tampered_chain)
    acc.balance -= 1
    assert checkpoint.parse(forged)["height"] == tampered_chain.height == 12
    node = restart_with(forged)
    assert node.chain.resumed_at == 0 and "racine d'état" in node.chain.resume_note
    assert node.chain.height == 12
    _same_everywhere(rig.nodes)
    # 2b. a consistent file whose release queue forgot the withdrawal: the root does
    #     not cover the queue, this check does
    saved_queue = dict(tampered_chain.state.queue)
    tampered_chain.state.queue.clear()
    forged = checkpoint.encode(tampered_chain)
    tampered_chain.state.queue.update(saved_queue)
    node = restart_with(forged)
    assert node.chain.resumed_at == 0 and "release queue" in node.chain.resume_note
    _same_everywhere(rig.nodes)
    # 3. the picture of another network
    other = Rig(tmp_path / "autre")
    _activity(other)
    node = restart_with(open(other.ckpt(1), "rb").read())
    assert node.chain.resumed_at == 0 and "autre réseau" in node.chain.resume_note
    _same_everywhere(rig.nodes)
    # 4. a picture ahead of the blocks on disk (the node lost its last blocks)
    store = rig.nodes[1].chain.store
    store.db.execute("DELETE FROM blocks WHERE height > 8")
    store.db.commit()
    node = restart_with(good)
    assert node.chain.resumed_at == 0 and "le disque s'arrête au bloc 8" in node.chain.resume_note
    assert node.chain.height == 8
    # 5. not a checkpoint at all
    node = restart_with(b"bonjour")
    assert node.chain.resumed_at == 0 and "not a checkpoint" in node.chain.resume_note
    # 6. no file: the chain starts as it always did, and writes one on the way
    os.remove(path)
    if os.path.exists(checkpoint.previous_path(path)):
        os.remove(checkpoint.previous_path(path))
    node = rig.restart(1)
    assert node.chain.resumed_at == 0 and node.chain.resume_note == ""
    assert checkpoint.read(path)["height"] == 5           # written during the replay
    # 7. the latest picture is damaged but the one before it holds: it is used
    rig.step(5)                                           # node 1 caught up with the others
    top = rig.nodes[1].chain.height
    latest, previous = checkpoint.read(path)["height"], checkpoint.read(checkpoint.previous_path(path))["height"]
    assert latest == previous + 5 and latest <= top
    open(path, "wb").write(b"abime")
    node = rig.restart(1)
    assert node.chain.resumed_at == previous and "le plus récent ignoré" in node.chain.resume_note
    assert node.chain.height == top
    _same_everywhere(rig.nodes)
    # 8. REGAM_REPLAY_ALL=1: the pictures are there, the operator wants a full replay
    monkeypatch.setenv("REGAM_REPLAY_ALL", "1")
    node = rig.restart(1)
    assert node.chain.resumed_at == 0 and "REGAM_REPLAY_ALL" in node.chain.resume_note
    assert sorted(node.chain.block_metrics) == list(range(1, top + 1))
    _same_everywhere(rig.nodes)


def test_un_index_en_retard_force_la_relecture_complete(tmp_path, monkeypatch):
    monkeypatch.setattr(checkpoint, "CHECKPOINT_EVERY", 5)
    rig = Rig(tmp_path)
    _activity(rig)
    store = rig.nodes[3].chain.store
    assert store.indexed() == 12
    # the index stops at 7: the picture at 10 is refused, the one at 5 serves, and
    # the replay from 6 fills the index from 8 on
    store.db.execute("UPDATE meta SET value = 7 WHERE key = 'indexed_to'")
    store.db.commit()
    node = rig.restart(3)
    assert node.chain.resumed_at == 5 and "index" in node.chain.resume_note
    assert node.chain.store.indexed() == 12
    _same_everywhere(rig.nodes)
    # the index stops at 3: both pictures are refused, everything is replayed
    store = rig.nodes[3].chain.store
    store.db.execute("UPDATE meta SET value = 3 WHERE key = 'indexed_to'")
    store.db.commit()
    node = rig.restart(3)
    assert node.chain.resumed_at == 0 and "index" in node.chain.resume_note
    assert node.chain.store.indexed() == 12 and sorted(node.chain.block_metrics) == list(range(1, 13))
    _same_everywhere(rig.nodes)


def test_pas_d_image_au_milieu_d_un_bloc():
    from test_regam import make_net
    net, _, (alice, bob, _), _ = make_net()
    chain = net.nodes[0].chain
    assert chain.save_checkpoint() is False               # no path: never written
    chain.state.snapshot()
    with pytest.raises(checkpoint.CheckpointError, match="at rest"):
        checkpoint.encode(chain)
    chain.state.revert()
    data = checkpoint.encode(chain)
    pic = checkpoint.parse(data)
    assert pic["height"] == chain.height and pic["genesis_hash"] == chain.genesis_hash
    assert pic["accounts"].keys() == chain.state.accounts.keys()
