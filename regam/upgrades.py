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
"""
from __future__ import annotations

MANDATE_LOCK = "mandate_lock"

RULES = (MANDATE_LOCK,)

# "<genesis hash, hex>": {rule: first height where it applies}
ACTIVATIONS: dict[str, dict[str, int]] = {
}


def activation_heights(genesis_hash: bytes) -> dict[str, int]:
    """First height of each rule on the network of this genesis (0: from the start)."""
    listed = ACTIVATIONS.get(genesis_hash.hex(), {})
    return {rule: int(listed.get(rule, 0)) for rule in RULES}
