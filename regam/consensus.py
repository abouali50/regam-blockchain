"""BFT consensus rules of the validator committee (Tendermint family).

The committee of an epoch is drawn among the light miners (state.draw_committee);
each seat weighs one vote. A block is final the moment precommits from more than
2/3 of the seats exist: no forks, no probabilistic confirmations. Safety holds
while less than 1/3 of the committee is malicious; if more than 1/3 is offline
the chain stops rather than fork.
"""
from __future__ import annotations

from .block import PRECOMMIT, Commit, Evidence, Vote, vote_hash
from .crypto import KeyPair, h, verify


class ConsensusError(Exception):
    pass


def quorum(total_stake: int) -> int:
    """Smallest voting weight strictly greater than 2/3 of the total."""
    return total_stake * 2 // 3 + 1


def select_proposer(validators: dict[bytes, int], tip_hash: bytes, height: int,
                    round_: int) -> bytes:
    """Weighted by voting power, deterministic, and unknown until the previous block is final."""
    total = sum(validators.values())
    if total <= 0:
        raise ConsensusError("empty validator set")
    seed = h(b"regam/proposer", tip_hash, height.to_bytes(8, "big"), round_.to_bytes(4, "big"))
    point = int.from_bytes(seed, "big") % total
    for addr in sorted(validators):
        point -= validators[addr]
        if point < 0:
            return addr
    raise AssertionError("unreachable")


def make_vote(kp: KeyPair, chain_id: int, shard_id: int, height: int, round_: int, kind: int,
              block_hash: bytes) -> Vote:
    sig = kp.sign(vote_hash(chain_id, shard_id, height, round_, kind, block_hash))
    return Vote(chain_id, shard_id, height, round_, kind, block_hash, kp.address, sig)


def tally(votes, chain_id: int, shard_id: int, height: int, round_: int, kind: int,
          block_hash: bytes, validators: dict[bytes, int], pubkeys: dict[bytes, bytes]) -> int:
    """Stake behind `block_hash`, counting each validator once and only valid signatures."""
    seen: set[bytes] = set()
    stake = 0
    for v in votes:
        if (v.chain_id, v.shard_id, v.height, v.round, v.kind, v.block_hash) != \
                (chain_id, shard_id, height, round_, kind, block_hash):
            continue
        if v.validator in seen or v.validator not in validators:
            continue
        if not verify(pubkeys[v.validator], v.sign_hash, v.signature):
            continue
        seen.add(v.validator)
        stake += validators[v.validator]
    return stake


def verify_commit(commit: Commit, block_hash: bytes, height: int, chain_id: int, shard_id: int,
                  validators: dict[bytes, int], pubkeys: dict[bytes, bytes]) -> None:
    if commit.height != height or commit.block_hash != block_hash:
        raise ConsensusError("commit is for another block")
    stake = tally(commit.votes, chain_id, shard_id, height, commit.round, PRECOMMIT, block_hash,
                  validators, pubkeys)
    if stake < quorum(sum(validators.values())):
        raise ConsensusError("commit lacks a 2/3 stake quorum")


def is_equivocation(ev: Evidence) -> bool:
    a, b = ev.vote_a, ev.vote_b
    return ((a.chain_id, a.shard_id, a.height, a.round, a.kind, a.validator) ==
            (b.chain_id, b.shard_id, b.height, b.round, b.kind, b.validator)
            and a.block_hash != b.block_hash)
