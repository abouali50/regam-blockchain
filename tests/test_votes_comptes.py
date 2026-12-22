"""Which votes a deployment check may count. Author: Aziz Mernissi.

`/block/<h>` shows `signers`: the votes of the finality certificate stored with the block,
plus the votes the next block carries. A stored certificate is kept as it came: its check
(regam/consensus.py, valid_votes) leaves out a vote that is badly signed, but the vote stays
in the bytes on disk. A node that catches up from a peer stores the peer's certificate.

`counted_signers` shows only the votes the chain itself checked and counted: those the next
block carries (each one checked when that block was accepted, and the count of absences uses
them), or, for the last block, those checked one by one. deploy/mise-a-jour.sh counts these
(second review of 0.9.3.1 R2, 17 December 2026, "Vérifier les votes réellement validés").
Nothing here takes part in consensus.
"""
import dataclasses
from types import SimpleNamespace

from regam import LocalNetwork, Params, format_address
from regam.block import Block, Commit
from regam.node import Node
from regam.rpc import RpcServer


def api(node):
    rpc = RpcServer(SimpleNamespace(node=node, p2p=SimpleNamespace(peer_count=lambda: 0, book={})),
                    "127.0.0.1", 0)

    def get(path):
        status, data = rpc._route("GET", path, b"")
        assert status == 200, (path, status, data)
        return data
    return get


def test_a_forged_vote_kept_in_a_stored_certificate_is_never_counted():
    p = Params()
    net, keys, genesis = LocalNetwork.create([10 * p.min_deposit] * 5, {}, p)
    silent = net.nodes[4]
    for _ in range(4):
        net.step(offline=[silent])                  # four validators vote, the fifth is away
    source = net.nodes[0].chain
    assert source.height == 4
    # A node catches up from a peer that adds to the certificate of block 2 a vote "of" the
    # silent validator: a real signature of another validator, so a wrong one for it.
    follower = Node(genesis)
    for height in range(1, source.height + 1):
        raw_block, raw_commit = source.store.get(height)
        block, commit = Block.decode(raw_block), Commit.decode(raw_commit)
        if height == 2:
            forged = dataclasses.replace(commit.votes[0], validator=silent.address)
            commit = Commit(commit.height, commit.round, commit.block_hash, commit.votes + (forged,))
        follower.on_commit(block, commit)           # accepted: the check leaves the vote out
    assert follower.chain.height == 4
    stored = Commit.decode(follower.chain.store.get(2)[1])
    assert silent.address in {v.validator for v in stored.votes}       # but it is on disk
    shown = api(follower)("/block/2")
    name = format_address(silent.address)
    assert name in shown["signers"]                                    # shown as a signer
    assert name not in shown["counted_signers"]                        # never counted
    assert set(shown["counted_signers"]) == {format_address(n.address) for n in net.nodes[:4]}


def test_counted_signers_are_the_votes_the_next_block_carries_or_the_votes_of_the_tip():
    p = Params()
    net, _, _ = LocalNetwork.create([10 * p.min_deposit] * 5, {}, p)
    for _ in range(3):
        net.step()
    node = net.nodes[0]
    get = api(node)
    chain = node.chain
    for height in (1, 2):
        carried = Block.decode(chain.store.get(height + 1)[0]).votes
        assert get(f"/block/{height}")["counted_signers"] == sorted(format_address(v.validator) for v in carried)
    tip = get(f"/block/{chain.height}")
    assert tip["counted_signers"] == sorted(format_address(a) for a in chain.tip_votes)
    assert set(tip["counted_signers"]) <= set(tip["signers"])
