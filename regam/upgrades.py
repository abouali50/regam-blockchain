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

  CONTRACTS     Smart contracts run by the REGAM Smart Virtual Machine (rsvm/):
                the transactions CONTRACT_DEPLOY and CONTRACT_CALL exist from this
                height. On the mainnet: block 1 247 401, from version 0.9.3.2 (until
                0.9.3.1 it was not scheduled: on 11 December 2026 the machine was
                first to live on a test network, which it did from 12 December).

  CONTRACT_RECEIPTS  RSVM v0.1: the header of every block carries the Merkle root of
                the block's contract receipts (Header.rsvm_root, rsvm.receipts_root),
                the empty root when the block has no contract transaction. A node
                that executes the block refuses it if its own root differs. Before
                this height the header has no such field and is encoded as before.
                On the mainnet: block 1 247 401, with CONTRACTS (version 0.9.3.2).

  POLW2         Light mining, version 2 (polw.py, beacon.py; white paper, chapters 4
                and 10). The puzzle becomes Equihash: about a second to solve, a few
                microseconds to check, so a block may carry 64 tickets instead of
                the genesis limit. Each ticket also carries a value of the miner's
                hash onion (or a new anchor); the values of an epoch make the random
                beacon that draws the next committee, in place of the hash of the
                last block, which its proposer could grind. From this height a
                ticket has the version 2 form only. On the mainnet: block 523 801,
                decided on 15 December 2026 after the rehearsal of the switch
                (tests/test_bascule_polw2.py, docs/MINAGE-V2.md).

  CALL_TOKENS   Native tokens joined to a contract call (docs/RSVM.md, « Jetons joints
                à un appel »). The transaction CONTRACT_CALL_TOKEN exists from this
                height: it calls a contract and moves units of one native token from
                its sender to the contract in the same transaction, given back if the
                call fails. From the same height the machine has two more
                instructions, TOKENID and TOKENVALUE (gas schedule 2: schedule 1 plus
                these two and the price of the move). Before this height the
                transaction is unknown and the two instructions are invalid, exactly
                as they were before this rule existed. Needs CONTRACTS and TOKENS. On
                the mainnet: block 1 247 401, with CONTRACTS (version 0.9.3.2).

  DEPOSIT_SHARES  The miners' pool of an epoch is shared by deposit, not by ticket:
                each ticket of the epoch counts one share per whole `min_deposit`
                its author still has locked when the epoch is paid (at the first
                block of the next epoch), with no cap. Before this height every
                ticket has one equal share, whatever the deposit behind it.

  CONTRACT_NFTS  Unique pieces (nfts.py) in contracts (docs/RSVM.md, « Pièces uniques
                dans les contrats »). From this height the machine has four more
                instructions: NFTOWNER (who owns a piece), NFTSEND (a contract gives a
                piece it owns), NFTID and NFTNUMBER (the piece joined to this call);
                and the transaction CONTRACT_CALL_NFT exists: it calls a contract and
                gives it one piece of its sender in the same transaction, given back
                if the call fails (gas schedule 3: schedule 2 plus these instructions
                and the price of the move). Before this height the transaction is
                unknown and the four instructions are invalid, exactly as they were
                before this rule existed. It applies only where CONTRACTS, TOKENS and
                CALL_TOKENS apply too (State.nft_calls). Not scheduled on the mainnet
                (written on 22 December 2026).

                Why: the chain sees addresses, not people. With equal shares, one
                person who splits a deposit between five addresses takes five
                shares where an honest miner takes one (seen on the mainnet on
                15 December 2026). With one share per `min_deposit`, five addresses
                of 1 000 earn exactly what one address of 5 000 earns: splitting
                brings nothing, to anyone. It is the rule the committee already
                follows for its votes (one vote per `min_deposit`). No cap per
                address, on purpose: a cap is what splitting gets round.

                A ticket still needs the minimum deposit, the puzzle and the fee,
                and there is still one ticket per identity and per epoch. A miner
                whose deposit fell under `min_deposit` before the epoch is paid
                (withdrawn, confiscated) has no share. What the division leaves
                stays in the pool for the next epoch, as before.

                The first pool shared this way is the one of the epoch that ends
                just before this height. Written on 15 December 2026 at the request
                of Aziz Mernissi; on the mainnet from block 682 201, chosen by him on
                16 December 2026 (docs/PARTS-SELON-DEPOT.md).

Restart of a stopped chain (RECOVERIES, decided 13 December 2026). When a third of the
votes or more stop voting for good (a server lost, a key lost), no block is final any
more, the epoch never ends and the committee is never renewed: the chain stops and
cannot start again by itself (white paper, chapters 4 and 10). The node operators then
decide, outside the chain, which members are gone, and publish a version that lists
them here with the height of the first block that could not be finalized. When a node
running that version reaches the block before it, the listed members are put aside
for the given number of epochs, exactly as a member that stopped voting is: no fine,
their deposit untouched, and the remaining members vote that block and the next ones.
Every node applies it at the same height, so they all keep the same state; a node
that does not run the version stays stopped at that height. Procedure: docs/RELANCE.md.

A rule that a listed network does not name is NOT active on it (NEVER): a running
network takes a new rule only at a height written here, never by default.

The fee burned to create a token or a collection is counted in REGAM, and the chain
does not know what a REGAM is worth: a fee that is right today is too high once the
coin is worth more. It starts very low (CREATE_FEE, decided 10 December 2026) and
may be changed from a given height, the same way a rule starts (CREATE_FEE_CHANGES):
every validator then applies the new fee at the same block, and the blocks before
it replay with the fee of their time.
"""
from __future__ import annotations

import secrets

MANDATE_LOCK = "mandate_lock"
CONTRACT_NFTS = "contract_nfts"
TOKENS = "tokens"
CONTRACTS = "contracts"
CONTRACT_RECEIPTS = "contract_receipts"
POLW2 = "polw2"
CALL_TOKENS = "call_tokens"
DEPOSIT_SHARES = "deposit_shares"

RULES = (MANDATE_LOCK, TOKENS, CONTRACTS, CONTRACT_RECEIPTS, POLW2, CALL_TOKENS, DEPOSIT_SHARES,
         CONTRACT_NFTS)
NEVER = 1 << 62

# Tickets a block may carry once POLW2 applies (before it: Params.max_block_tickets).
# Checking an Equihash ticket costs a few microseconds: what limits them now is the
# size of a ticket (about 5 KB with its post-quantum signature).
POLW2_BLOCK_TICKETS = 64

# "<genesis hash, hex>": {rule: first height where it applies}
# A height is always the first block of an epoch: the committee drawn there
# already follows the new rule.
ACTIVATIONS: dict[str, dict[str, int]] = {
    # REGAM mainnet (chain 7342), launched on 5 December 2026. Block 205 201 opens
    # epoch 114, about 48 hours after this version: all four validators must run it
    # before then (second security review, 8 December 2026).
    "0568fed9d5d2378f056064cd9a5ba1a59536f775bf0b273016557c9d8ff16bcd": {
        MANDATE_LOCK: 205_201,
        # Native tokens and unique pieces (docs/JETONS.md). Block 300 601 opens epoch
        # 167: all four validators must run this version before then. Decided by
        # Aziz Mernissi on 10 December 2026, after the replay of blocks 1 to 208 251.
        TOKENS: 300_601,
        # Light mining, version 2: Equihash puzzle and random beacon (docs/MINAGE-V2.md).
        # Block 523 801 opens epoch 291, on Friday 18 December 2026 at the pace of the
        # chain. Decided by Aziz Mernissi on 15 December 2026, after the rehearsal of
        # the switch (tests/test_bascule_polw2.py). The five validators and the public
        # gateway must run this version before then, and at least four of the five: a
        # validator that does not stops at block 523 800. The miners downloaded before
        # this version stop at that block too and must be replaced by the new release.
        POLW2: 523_801,
        # The miners' pool shared by deposit, one share per 1 000 RGC still locked
        # (docs/PARTS-SELON-DEPOT.md). Block 682 201 opens epoch 379, on Tuesday
        # 22 December 2026 around 12:40 UTC at the pace of the chain (2.14 s per
        # block, measured on 16 December). The first pool shared this way is the one
        # of epoch 378, paid at this block. Decided by Aziz Mernissi on 16 December
        # 2026, after five addresses on one computer took five shares (15 December).
        # The five validators and the public gateway must run this version before
        # then: one that does not pays the pool by ticket and leaves the chain there.
        # Miners have nothing to download: the ticket does not change.
        DEPOSIT_SHARES: 682_201,
        # Smart contracts (docs/RSVM.md), from version 0.9.3.2. Block 1 247 401 opens
        # epoch 693, around 5 January 2027 at the pace of the chain (2.14 s per
        # block). The three rules start together: CONTRACTS (the RSVM and its
        # transactions), CONTRACT_RECEIPTS (the receipts root in every block header
        # from there) and CALL_TOKENS (native tokens joined to a call). Chosen by
        # Aziz Mernissi on 19 December 2026, after the RSVM ran on the Paris test
        # network from 12 December. The five validators and the public gateway must
        # run this version before then: one that does not leaves the chain at that block.
        CONTRACTS: 1_247_401,
        CONTRACT_RECEIPTS: 1_247_401,
        CALL_TOKENS: 1_247_401,
    },
}


# "<genesis hash, hex>": the number that network signs with (Params.chain_id).
# The number is in every transaction, block and vote, and it is all that tells one
# network from another in a signature: what is signed for a network is valid on every
# network that carries the same number. So no other network may carry the number of a
# listed (running, real) one. A new network draws its own (`regam init`), and a network
# that shares the number of a listed one is not opened to strangers: it never has a tap
# (faucet.py), and the script of the test network asks for a new chain (deploy/).
NETWORK_NUMBERS: dict[str, int] = {
    "0568fed9d5d2378f056064cd9a5ba1a59536f775bf0b273016557c9d8ff16bcd": 7342,   # REGAM mainnet
}
NUMBER_MAX = (1 << 32) - 1            # the number is written on four bytes
# A new network draws its number here: far from the small numbers people pick by hand.
FRESH_NUMBER_FROM, FRESH_NUMBER_BELOW = 100_000_000, 2_000_000_000


def reserved_number(chain_id: int) -> bool:
    """Is this the number of a listed network?"""
    return int(chain_id) in NETWORK_NUMBERS.values()


def shares_a_real_number(genesis_hash: bytes, chain_id: int) -> bool:
    """A network that is not listed, and yet carries the number of a listed one: what is
    signed on it is valid on that real network too (and the other way round)."""
    return genesis_hash.hex() not in NETWORK_NUMBERS and reserved_number(chain_id)


def fresh_number(draw=None) -> int:
    """The number of a new network: drawn at random, never the number of a listed one.
    Two networks made this way do not accept each other's signatures."""
    draw = draw or secrets.randbelow
    while True:
        number = FRESH_NUMBER_FROM + draw(FRESH_NUMBER_BELOW - FRESH_NUMBER_FROM)
        if not reserved_number(number):
            return number


# "<genesis hash, hex>": ((height of the stuck block, (("<address hex>", epochs), ...)), ...)
# Empty on every network: nothing has ever stopped.
RECOVERIES: dict[str, tuple] = {}


def recoveries(genesis_hash: bytes) -> dict[int, tuple[tuple[bytes, int], ...]]:
    """Height -> the members put aside from that height, with how many epochs each."""
    out: dict[int, tuple] = {}
    for height, members in RECOVERIES.get(genesis_hash.hex(), ()):
        height = int(height)
        plan = tuple((bytes.fromhex(a), int(n)) for a, n in members)
        if height < 2 or height in out or not plan or any(len(a) != 32 or n < 1 for a, n in plan):
            raise ValueError("a restart needs a height of 2 or more, once, and members with epochs >= 1")
        out[height] = plan
    return out


# Burned to create a token or a collection, in the smallest unit: 0.1 RGC.
CREATE_FEE = 100_000_000

# "<genesis hash, hex>": ((first height, fee), ...) in rising heights. Each entry
# replaces the fee from its height on. A fee is never changed for past blocks.
CREATE_FEE_CHANGES: dict[str, tuple[tuple[int, int], ...]] = {
    # REGAM mainnet: no change yet. To lower the fee to 0.01 RGC from block N:
    # "0568fed9d5d2378f056064cd9a5ba1a59536f775bf0b273016557c9d8ff16bcd": ((N, 10_000_000),),
}


def create_fees(genesis_hash: bytes) -> tuple[tuple[int, int], ...]:
    """The creation fee over time on the network of this genesis: (first height, fee),
    in rising heights, starting with CREATE_FEE at height 0."""
    changes = tuple((int(h), int(f)) for h, f in CREATE_FEE_CHANGES.get(genesis_hash.hex(), ()))
    if any(h <= 0 or f < 0 for h, f in changes) or list(changes) != sorted(set(changes)) \
            or len({h for h, _ in changes}) != len(changes):
        raise ValueError("creation fee changes must be in rising heights, each height once")
    return ((0, CREATE_FEE),) + changes


def fee_at(schedule: tuple[tuple[int, int], ...], height: int) -> int:
    """The creation fee that applies to the block at `height`."""
    fee = schedule[0][1]
    for first, value in schedule:
        if height >= first:
            fee = value
    return fee


def activation_heights(genesis_hash: bytes) -> dict[str, int]:
    """First height of each rule on the network of this genesis (0: from the start;
    NEVER: a running network that has not scheduled the rule)."""
    listed = ACTIVATIONS.get(genesis_hash.hex())
    if listed is None:
        return {rule: 0 for rule in RULES}            # a new chain: every rule from the start
    return {rule: int(listed.get(rule, NEVER)) for rule in RULES}
