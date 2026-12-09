"""Rule changes of a running network, each with the height from which it applies.

The chain parameters are hashed into the genesis block, so a rule added later
cannot be one of them without changing the identity of the network. A network
that already runs lists here, under the hash of its genesis block, the first
height at which each new rule applies: every validator then switches at the
same block, and the blocks before it replay under the old rules.

A network that is not listed (a new chain, a test network) applies every rule
from its first block.

Rules:
  MANDATE_LOCK  A committee member cannot withdraw the part of its deposit that
                backs its votes while it sits, even when the committee is renewed
                as it was for lack of candidates. A double vote is accepted as
                evidence only while the deposit that backed it is still locked
                or unbonding (security review of December 2026, points 2, 3, 5b).
                When the committee is renewed as it was, each member keeps at most
                the votes its deposit still covers: a deposit withdrawn under the
                old rule does not keep votes it no longer backs.

                A member leaves by no longer standing as a candidate: it is out of
                the committee at the next epoch whose candidates are enough to draw
                one, and may then withdraw. While too few others stand, it stays:
                a validator never leaves votes without a deposit behind them nor
                the network without a quorum (decided 8 December 2026).

  TOKENS        Native tokens (tokens.py): the transactions TOKEN_CREATE,
                TOKEN_TRANSFER, TOKEN_MINT, TOKEN_BURN and TOKEN_CLOSE, and those of the
                collections of unique pieces (nfts.py), exist from this height. Before it they are unknown
                transactions, refused exactly as they were before this rule existed.

A rule that a listed network does not name is NOT active on it (NEVER): a running
network takes a new rule only at a height written here, never by default.
"""
from __future__ import annotations

MANDATE_LOCK = "mandate_lock"
TOKENS = "tokens"

RULES = (MANDATE_LOCK, TOKENS)
NEVER = 1 << 62

# "<genesis hash, hex>": {rule: first height where it applies}
# A height is always the first block of an epoch: the committee drawn there
# already follows the new rule.
ACTIVATIONS: dict[str, dict[str, int]] = {
    # REGAM mainnet (chain 7342), launched on 5 December 2026. Block 205 201 opens
    # epoch 114, about 48 hours after this version: all four validators must run it
    # before then (second security review, 8 December 2026).
    "0568fed9d5d2378f056064cd9a5ba1a59536f775bf0b273016557c9d8ff16bcd": {
        MANDATE_LOCK: 205_201,
    },
}


def activation_heights(genesis_hash: bytes) -> dict[str, int]:
    """First height of each rule on the network of this genesis (0: from the start;
    NEVER: a running network that has not scheduled the rule)."""
    listed = ACTIVATIONS.get(genesis_hash.hex())
    if listed is None:
        return {rule: 0 for rule in RULES}            # a new chain: every rule from the start
    return {rule: int(listed.get(rule, NEVER)) for rule in RULES}
