"""The distribution of the coin: GET /distribution and the explorer page #/repartition.

Who received what in the genesis, under which name and with which unlocking schedule,
and where those coins are now. A reader of the explorer could see how many coins exist
and how many were mined, hence how many the genesis created, but not which addresses
hold them nor what each fund is for (29 December 2026).

Everything here is read: the genesis the node started from (the same file on every
node, its hash names the chain) and the last committed state. Nothing is a rule of the
chain, nothing is written; the amounts are those GET /account gives for each address.
Author: Aziz Mernissi.
"""

from .crypto import address_from_pub, format_address
from .shard import shard_of


def distribution(genesis, chain) -> dict:
    """The genesis allocations and validators, each with what its account holds now.

    Amounts are strings in the smallest unit, as everywhere in the API. `locked` is the
    part an unlocking schedule still freezes for the next block (state.Account.locked):
    the chain refuses to spend it, whoever holds the key. The totals are those of a
    network of one shard, the only kind a node runs today (service.py); an address that
    lives on another shard has no figures here (null)."""
    p = chain.params
    scalars = chain.state.committed_scalars()
    height = chain.height + 1                    # what the next block could spend, as /account

    def account(addr: bytes):
        if shard_of(addr, p.shard_count) != chain.shard_id:
            return None
        return chain.state.committed(addr)

    funds, locked_total = [], 0
    for addr, amount in genesis.balances.items():
        acc = account(addr)
        entry = {
            "label": genesis.labels.get(addr),
            "address": format_address(addr),
            "genesis_amount": str(amount),
            # Heights: everything is frozen until `cliff`, then released block by block
            # until `end`. None: the fund was liquid from the first block.
            "vesting": ({"cliff": genesis.vesting[addr][0], "end": genesis.vesting[addr][1]}
                        if addr in genesis.vesting else None),
            "balance": None, "locked": None, "spendable": None, "deposit": None,
        }
        if acc is not None:
            locked = acc.locked(height)
            locked_total += locked
            entry.update(balance=str(acc.balance), locked=str(locked),
                         spendable=str(acc.spendable(height)), deposit=str(acc.stake))
        funds.append(entry)
    funds.sort(key=lambda e: (-int(e["genesis_amount"]), e["address"]))   # the largest first

    validators = []
    for pub, deposit in genesis.validators:
        addr = address_from_pub(pub)
        acc = account(addr)
        validators.append({
            "address": format_address(addr),
            "genesis_deposit": str(deposit),
            "deposit": None if acc is None else str(acc.stake),
        })

    created = sum(genesis.balances.values()) + sum(d for _, d in genesis.validators)
    return {
        "height": chain.height,
        "block_time_ms": p.block_time_ms,
        "genesis_timestamp_ms": genesis.timestamp_ms,
        "max_supply": str(p.max_supply),
        # Created by the genesis, before any block: the funds and the first deposits.
        "genesis_total": str(created),
        # Only ever created by block rewards (config.block_reward), and what is left of it.
        "mining_reserve": str(p.mining_reserve),
        "minted": str(scalars["minted"]),
        "to_mine": str(max(0, p.mining_reserve - scalars["minted"])),
        "burned": str(scalars["burned"]),
        "total_supply": str(scalars["total_supply"]),
        # Still frozen by the unlocking schedules of the funds below.
        "locked": str(locked_total),
        "funds": funds,
        "validators": validators,
    }
