"""Checkpoints: a node restarts from a recent copy of its state (checkpoint.py).

A start from a checkpoint must leave the node exactly where a full replay leaves it,
and a checkpoint that fails any check must be ignored, never trusted.
Author: Aziz Mernissi
"""
import sqlite3

import pytest

from regam import UNIT, Blockchain, KeyPair, stake, transfer
from regam import checkpoint
from regam.checkpoint import CheckpointError, decode_account, encode, restore
from regam.crypto import HASH_LEN, h
from regam.network import LocalNetwork
from regam.node import Node
from regam.state import Account
from regam.storage import MemoryStore, SqliteStore
from regam.transaction import collection_create, nft_mint, token_create, token_transfer, unstake

from test_regam import CID, DEPOSIT, FEE, P, run_to_epoch

EVERY = 4


def _busy_net(store, blocks=14, every=EVERY):
    """A network whose chain holds a bit of everything: transfers, a deposit and a
    withdrawal in progress, a ticket, a token, a piece, and an epoch boundary. One
    observer keeps the chain in `store` and writes checkpoints."""
    keys = [KeyPair.generate() for _ in range(3)]
    net, vkeys, genesis = LocalNetwork.create(
        [DEPOSIT] * 4, {k.address: 5_000 * UNIT for k in keys}, P, liquid=10 * UNIT)
    disk = Node(genesis, name="disk", store=store, checkpoint_every=every)
    net.add_node(disk)
    a, b, c = keys
    net.submit(stake(b, P.min_deposit, 0, FEE, CID))
    net.step()
    net.mine([b])
    net.submit(token_create(a, 1_000, 0, "TEST", "Jeton", 0, FEE, CID))
    net.submit(collection_create(c, "ART", "Collection", 0, FEE, CID))
    net.step()
    from regam.nfts import collection_id
    from regam.tokens import token_id
    net.submit(token_transfer(a, token_id(a.address, 0), b.address, 40, 1, FEE, CID))
    net.submit(nft_mint(c, collection_id(c.address, 0), b.address, 1, FEE, CID, b"\x07" * 32, "piece"))
    net.submit(stake(c, P.min_deposit, 2, FEE, CID))
    net.step()
    nonce = 2
    while disk.chain.height < blocks:
        if disk.chain.height == 10:           # released at block 14: in progress at 12
            net.submit(unstake(c, P.min_deposit, 3, FEE, CID))
        net.submit(transfer(a, c.address, UNIT, nonce, FEE, CID))
        nonce += 1
        net.step()
    return net, genesis, disk, keys


def _same(x: Blockchain, y: Blockchain):
    assert (x.height, x.tip_hash) == (y.height, y.tip_hash)
    assert x.state.root() == y.state.root()
    assert x.state._scalars() == y.state._scalars()
    assert {a: acc.encode() for a, acc in x.state.accounts.items()} == \
           {a: acc.encode() for a, acc in y.state.accounts.items()}
    assert x.state.records == y.state.records
    assert {k: sorted(v) for k, v in x.state.queue.items()} == \
           {k: sorted(v) for k, v in y.state.queue.items()}
    assert (x.validators, x.pubkeys) == (y.validators, y.pubkeys)
    assert (x.tip_validators, x.tip_pubkeys, x.tip_round) == (y.tip_validators, y.tip_pubkeys, y.tip_round)
    assert x.tip_votes == y.tip_votes
    assert x.next_base_fee() == y.next_base_fee() and x.mining_info() == y.mining_info()


def test_un_compte_se_relit_comme_il_a_ete_ecrit():
    for acc in (Account(), Account(5, 2, 7, True, b"\x01" * 40, ((3, 9), (4, 12)), (10, 5, 50), 6, 8, 2),
                Account(balance=1 << 100, ticket_epoch=-1)):
        back = decode_account(acc.encode())
        assert back.encode() == acc.encode() and back.ticket_epoch == acc.ticket_epoch
    with pytest.raises(Exception):
        decode_account(Account(5).encode() + b"\x00")


def test_la_reprise_donne_exactement_l_etat_d_une_relecture_complete():
    store = MemoryStore()
    net, genesis, disk, _ = _busy_net(store)
    at_12 = restore(store._checkpoints[12], P, disk.chain.genesis_hash)[2]
    assert at_12.records and at_12.queue                            # tokens and a withdrawal in it
    assert [h_ for h_, _ in store.checkpoints()] == [12, 8]         # the two latest only
    full = Blockchain(genesis, store)
    assert full.resumed_from == 0
    fast = Blockchain(genesis, store, checkpoint_every=EVERY)
    assert fast.resumed_from == 12 and not fast.checkpoint_refused
    _same(fast, full)
    _same(fast, disk.chain)


def test_seuls_les_blocs_apres_le_point_sont_relus(monkeypatch):
    store = MemoryStore()
    net, genesis, disk, _ = _busy_net(store)
    replayed = []
    real = Blockchain.commit_block
    monkeypatch.setattr(Blockchain, "commit_block",
                        lambda self, block, commit, persist=True: (
                            replayed.append(block.header.height), real(self, block, commit, persist))[1])
    Blockchain(genesis, store, checkpoint_every=EVERY)
    assert replayed == [13, 14]


def test_un_noeud_repris_continue_avec_le_reseau():
    store = MemoryStore()
    net, genesis, disk, keys = _busy_net(store)
    again = Node(genesis, name="disk", store=store, checkpoint_every=EVERY)
    assert again.chain.resumed_from == 12
    net.nodes[net.nodes.index(disk)] = again
    run_to_epoch(net, 4)
    net.step()
    assert again.chain.height == net.nodes[0].chain.height > 20
    assert again.chain.tip_hash == net.nodes[0].chain.tip_hash
    assert again.chain.state.root() == net.nodes[0].chain.state.root()
    assert store.checkpoints()[0][0] == again.chain.height // EVERY * EVERY
    _same(Blockchain(genesis, store, checkpoint_every=EVERY), Blockchain(genesis, store))


def test_un_validateur_repris_vote_et_propose_encore(tmp_path):
    from test_restart import ROUNDS, Rig
    rig = Rig(tmp_path)
    rig.nodes = [Node(rig.genesis, rig.keys[i], rig.stores[i], f"v{i}", rig.paths[i],
                      checkpoint_every=EVERY) for i in range(4)]
    net = rig.net()
    for _ in range(10):
        net.step(max_rounds=ROUNDS)
    rig.nodes = [Node(rig.genesis, rig.keys[i], rig.stores[i], f"v{i}", rig.paths[i],
                      checkpoint_every=EVERY) for i in range(4)]
    assert all(n.chain.resumed_from == 8 for n in rig.nodes)
    net = rig.net()
    for _ in range(6):
        net.step(max_rounds=ROUNDS)
    assert {n.chain.height for n in rig.nodes} == {16}
    assert len({n.chain.tip_hash for n in rig.nodes}) == 1


def test_sur_disque_la_reprise_survit_a_la_fermeture(tmp_path):
    path = str(tmp_path / "chain.db")
    net, genesis, disk, _ = _busy_net(SqliteStore(path))
    root, height = disk.chain.state.root(), disk.chain.height
    disk.chain.store.close()
    fast = Blockchain(genesis, SqliteStore(path), checkpoint_every=EVERY)
    assert fast.resumed_from == 12 and (fast.height, fast.state.root()) == (height, root)
    fast.store.close()
    db = sqlite3.connect(path)
    assert [r[0] for r in db.execute("SELECT height FROM checkpoints ORDER BY height")] == [8, 12]
    db.close()


def test_sans_point_de_reprise_la_premiere_relecture_en_ecrit_un():
    store = MemoryStore()
    net, genesis, disk, _ = _busy_net(store, every=0)           # the old version: none written
    assert not store.checkpoints()
    first = Blockchain(genesis, store, checkpoint_every=EVERY)
    assert first.resumed_from == 0 and [x for x, _ in store.checkpoints()] == [14]
    second = Blockchain(genesis, store, checkpoint_every=EVERY)
    assert second.resumed_from == 14
    _same(second, first)


def _reseal(body: bytes) -> bytes:
    return body + h(b"regam/checkpoint", body)


def test_un_point_abime_est_ecarte_et_le_precedent_sert():
    store = MemoryStore()
    net, genesis, disk, _ = _busy_net(store)
    good = store._checkpoints[12]
    damaged = bytearray(good)
    damaged[200] ^= 1
    store._checkpoints[12] = bytes(damaged)
    chain = Blockchain(genesis, store, checkpoint_every=EVERY)
    assert chain.resumed_from == 8 and "checksum" in chain.checkpoint_refused[0]
    _same(chain, Blockchain(genesis, store))


def test_un_etat_faux_bien_scelle_est_refuse_par_la_racine():
    """Someone edits an account in the checkpoint and recomputes its checksum: the
    coins still add up, but the state no longer hashes to the root the validators
    signed."""
    store = MemoryStore()
    net, genesis, disk, keys = _busy_net(store)
    body = store._checkpoints[12][:-HASH_LEN]
    rich = disk.chain.state.accounts[keys[0].address].encode()
    at = body.index(keys[0].address + len(rich).to_bytes(4, "big")) + 32 + 4
    forged = bytearray(body)
    forged[at + 23] ^= 1                                  # the nonce, low byte
    for h_ in (8, 12):
        store._checkpoints[h_] = _reseal(bytes(forged)) if h_ == 12 else b"junk"
    chain = Blockchain(genesis, store, checkpoint_every=EVERY)
    assert chain.resumed_from == 0 and len(chain.checkpoint_refused) == 2
    assert "commits to" in chain.checkpoint_refused[0]
    _same(chain, Blockchain(genesis, store))
    assert store.checkpoints()[0][0] == 14                # a sound one replaces them


def test_un_point_d_un_autre_reseau_ou_d_un_autre_bloc_est_refuse():
    store = MemoryStore()
    net, genesis, disk, _ = _busy_net(store)
    data = store._checkpoints[12]
    with pytest.raises(CheckpointError, match="another network"):
        restore(data, P, b"\x05" * 32)
    other = MemoryStore()
    _, genesis2, disk2, _ = _busy_net(other)
    other._checkpoints = {12: data}                       # same height, another chain
    chain = Blockchain(genesis2, other, checkpoint_every=EVERY)
    assert chain.resumed_from == 0 and "another network" in chain.checkpoint_refused[0]


def test_une_file_de_retrait_incomplete_est_refusee():
    """The release queue is not under the state root: it is checked against the
    withdrawals the accounts hold."""
    store = MemoryStore()
    net, genesis, disk, keys = _busy_net(store, blocks=12)
    chain = disk.chain
    assert any(acc.unbonding for acc in chain.state.accounts.values())
    saved = dict(chain.state.queue)
    chain.state.queue.clear()
    forged = encode(chain)
    chain.state.queue.update(saved)
    with pytest.raises(CheckpointError, match="release queue"):
        restore(forged, P, chain.genesis_hash)
    restore(encode(chain), P, chain.genesis_hash)


def test_un_index_en_retard_impose_la_relecture_complete():
    store = MemoryStore()
    net, genesis, disk, keys = _busy_net(store)
    store._indexed, store._index = 5, {}
    chain = Blockchain(genesis, store, checkpoint_every=EVERY)
    assert chain.resumed_from == 0 and "index" in chain.checkpoint_refused[0]
    assert store.indexed_to() == 14 and store.history(keys[0].address, 50, 1 << 60)


def test_par_defaut_tout_est_relu_et_rien_n_est_ecrit():
    store = MemoryStore()
    net, genesis, disk, _ = _busy_net(store, every=0)
    chain = Blockchain(genesis, store)
    assert chain.resumed_from == 0 and not store.checkpoints()
    assert checkpoint.EVERY == 1800 and checkpoint.KEEP == 2
