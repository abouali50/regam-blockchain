"""The sheet of a pool with a lock (docs/POOL.md): what a buyer should know before
buying, read from the chain by the node and given in one answer.

Nothing here is consensus. A node answers GET /pool/<address> with `sheet`, and
GET /pool/<address>/buy/<amount> or /sell/<amount> with `quote`. Every value is read
from the last final block: the contract through its own read functions, the token, the
balances and the code straight from the state.

The first thing the sheet says is whether the contract IS the pool: anybody can deploy
a contract that answers like one and lies. The node therefore compares the fingerprint
of the deployed code with the versions it knows (POOL_VERSIONS). For any other code the
sheet says so and repeats nothing of what that contract claims.

The signals are facts read on the chain, graded by fixed thresholds written below. They
do not say whether a project is serious: a long lock on a worthless token is still a
long lock.
Author: Aziz Mernissi
"""
from __future__ import annotations

from . import tokens
from .crypto import ZERO_ADDR, format_address, h
from .rsvm import code_key, simulate
from .rsvm.script import selector_of

# The versions of the pool contract this node recognises: fingerprint of the runtime
# code (the "code_hash" of GET /contract/<address>) -> name shown on the sheet. A new
# version of docs/exemples-rsvm/pool.rsc is ADDED here; an old one is never removed,
# pools already deployed keep their code for ever.
POOL_VERSIONS: dict[bytes, str] = {
    bytes.fromhex("4587f6a3b01d230626b00c9e8aeebd1a2d0873fa720f93c5d8affbcbd355cede"): "PoolCadenas 1",
}

DAY_MS = 86_400_000
LIST_PAGE = 20                         # pools given at once by GET /pool/list
UNIT = 1_000_000_000                   # one RGC, in the smallest unit
READ_GAS = 200_000                     # far above what a read function of the pool uses
MAX_AMOUNT = 1 << 64                   # an amount of a transaction: 8 bytes

# Thresholds of the signals. Decisions of the platform, not of the chain: change them
# here and in docs/POOL.md together.
LOCK_SHORT_MS = 30 * DAY_MS            # less than this left: the lock is called short
LOCK_VERY_SHORT_MS = 7 * DAY_MS        # less than this left: an alert
CREATOR_SHARE_WARN_BP = 2_000          # the creators keep more than 20 % of the supply
CREATOR_SHARE_DANGER_BP = 5_000        # more than half
# The weight of a trade in its pool: how much less it gives than the price of the moment
# would, fees included. A quote above these says so before anything is signed.
IMPACT_WARN_BP = 500                   # more than 5 % less than at the price of the moment
IMPACT_DANGER_BP = 1_500               # more than 15 % less

# A token may carry any symbol, the coin's included: the sheet says so when it does.
COIN_SYMBOLS = frozenset({"RGC", "REGAM"})

CREATED, OPEN, CLOSED = 0, 1, 2
_STATES = {CREATED: "created", OPEN: "open", CLOSED: "closed"}
_LEVELS = ("ok", "info", "warn", "danger")


class PoolError(Exception):
    """The sheet cannot be given: said to the caller as it is."""


def version_of(state, addr: bytes) -> tuple[bytes, str | None] | None:
    """(fingerprint of the code, name of the pool version or None), or None when no
    contract lives at this address."""
    code = state.committed_record(code_key(addr))
    if code is None:
        return None
    fingerprint = h(b"regam/rsvm-hash", code)
    return fingerprint, POOL_VERSIONS.get(fingerprint)


def _read(state, addr: bytes, signature: str, where: tuple[int, int, int], *args: int) -> int:
    """One read function of the contract, run without a transaction in the block
    `where` describes (height, timestamp, epoch). Only ever called on recognised code."""
    data = selector_of(signature).to_bytes(4, "big") + b"".join(a.to_bytes(32, "big") for a in args)
    height, timestamp_ms, epoch = where
    result, _ = simulate(state, ZERO_ADDR, addr, data, 0, READ_GAS, height, timestamp_ms, epoch)
    if not result.success or len(result.output) != 32:
        raise PoolError(f"the pool did not answer {signature}")
    return int.from_bytes(result.output, "big")


def _share_bp(part: int, whole: int) -> int:
    """The share shown, in hundredths of a percent, rounded down."""
    return part * 10_000 // whole if whole > 0 else 0


def _over(part: int, whole: int, bp: int) -> bool:
    """Is `part` strictly more than `bp` hundredths of a percent of `whole`? Compared
    exactly, not on the rounded share: one unit above a threshold is above it."""
    return part * 10_000 > bp * whole


def _impact(amount: int, got: int, reserve_in: int, reserve_out: int) -> tuple[int, str] | None:
    """The weight of a trade in the pool. At the price of the moment `amount` is worth
    amount * reserve_out / reserve_in; the pool gives `got`, which is less: its fee, and
    above all the price the trade itself moves. Returns (the part lost, in hundredths of
    a percent rounded down, its level), or None when there is nothing to compare.
    Whole numbers only: both sides of the comparison are multiplied by reserve_in."""
    worth = amount * reserve_out
    if got <= 0 or reserve_in <= 0 or worth <= 0:
        return None
    lost = max(worth - got * reserve_in, 0)
    level = ("danger" if _over(lost, worth, IMPACT_DANGER_BP)
             else "warn" if _over(lost, worth, IMPACT_WARN_BP) else "ok")
    return _share_bp(lost, worth), level


def sheet(state, addr: bytes, height: int, timestamp_ms: int, epoch: int) -> dict | None:
    """The sheet of the pool at `addr`, read in the block (height, timestamp, epoch) a
    transaction sent now would run in. None: no contract at this address."""
    found = version_of(state, addr)
    if found is None:
        return None
    fingerprint, version = found
    out: dict = {"address": format_address(addr), "code_hash": fingerprint.hex(),
                 "recognized": version is not None, "version": version,
                 "height": height - 1, "now_ms": timestamp_ms}
    if version is None:
        # Not the pool: whatever this contract answers is worth nothing, none of it is shown.
        out["signals"] = [{"level": "danger", "code": "unknown_code"}]
        out["worst"] = "danger"
        return out

    where = (height, timestamp_ms, epoch)
    read = lambda signature, *args: _read(state, addr, signature, where, *args)   # noqa: E731
    creator = read("owner()").to_bytes(32, "big")
    tid = read("token_id()").to_bytes(32, "big")
    step = read("state()")
    until, opened = read("unlock_time()"), read("open_time()")
    reserve_rgc, reserve_token = read("rgc_reserve()"), read("token_reserve()")
    buying = step == OPEN and timestamp_ms < until
    signals: list[dict] = []

    held_rgc = state.committed(addr).balance
    held_token = tokens.balance_of(state, tid, addr, committed=True)
    backed = held_rgc >= reserve_rgc and held_token >= reserve_token
    token = tokens.get_token(state, tid, committed=True)

    out.update({
        "state": _STATES.get(step, "closed"),
        "creator": format_address(creator),
        "lock": {"until_ms": until, "opened_ms": opened, "locked": buying,
                 "remaining_ms": max(until - timestamp_ms, 0) if step == OPEN else 0,
                 "total_ms": max(until - opened, 0) if opened else 0},
        "reserves": {"rgc": str(reserve_rgc), "token": str(reserve_token)},
        "held": {"rgc": str(held_rgc), "token": str(held_token)}, "backed": backed,
        "activity": {"trades": read("trade_count()"), "paid": str(read("total_paid()")),
                     "paid_back": str(read("total_paid_back()"))},
        "buying": buying, "selling": step == OPEN,
        # What one RGC buys at this moment, fees included ("0": the pool does not sell).
        "quote": {"rgc": str(UNIT), "tokens": str(read("quote_buy(u256)", UNIT))},
    })

    # ---- the token, and what its creators keep
    if token is None:
        out["token"] = {"id": tid.hex(), "known": False}
        out["holders"], out["pool_share_bp"] = [], 0
        signals.append({"level": "danger", "code": "unknown_token"})
    else:
        out["token"] = {"id": tid.hex(), "known": True, "symbol": token.symbol, "name": token.name,
                        "decimals": token.decimals, "supply": str(token.supply), "open": token.open,
                        "creator": format_address(token.creator)}
        roles = {creator: "pool_creator"}
        roles[token.creator] = "creator" if token.creator == creator else "token_creator"
        kept = 0
        out["holders"] = []
        for who, role in roles.items():
            balance = tokens.balance_of(state, tid, who, committed=True)
            kept += balance
            out["holders"].append({"role": role, "address": format_address(who),
                                   "balance": str(balance), "share_bp": _share_bp(balance, token.supply)})
        out["pool_share_bp"] = _share_bp(reserve_token, token.supply)
        kept_bp = _share_bp(kept, token.supply)
        if token.symbol in COIN_SYMBOLS:
            signals.append({"level": "warn", "code": "symbol_like_coin"})
        signals.append({"level": "warn", "code": "token_open"} if token.open
                       else {"level": "ok", "code": "token_fixed"})
        # Before the pool opens its creator still holds what will go into it: the share
        # is said, not graded.
        signals.append({"code": "creator_share", "share_bp": kept_bp,
                        "level": "info" if step == CREATED
                        else "danger" if _over(kept, token.supply, CREATOR_SHARE_DANGER_BP)
                        else "warn" if _over(kept, token.supply, CREATOR_SHARE_WARN_BP) else "ok"})

    # ---- the lock
    if step == CREATED:
        signals.insert(0, {"level": "info", "code": "not_open"})
    elif step != OPEN:
        signals.insert(0, {"level": "danger", "code": "closed"})
    else:
        left = until - timestamp_ms
        level = "danger" if left < LOCK_VERY_SHORT_MS else "warn" if left < LOCK_SHORT_MS else "ok"
        signals.insert(0, {"level": level, "code": "lock_over" if left <= 0 else "lock",
                           "remaining_ms": max(left, 0)})
    signals.append({"level": "ok", "code": "backed"} if backed
                   else {"level": "danger", "code": "not_backed"})

    out["signals"] = signals
    out["worst"] = max((s["level"] for s in signals), key=_LEVELS.index)
    return out


def summary(full: dict, created_height: int) -> dict:
    """One line of the list of pools: what `sheet` found, cut down to what a list
    shows. The whole sheet stays one request away (GET /pool/<address>)."""
    token = full["token"]
    levels = [s["level"] for s in full["signals"]]
    return {
        "address": full["address"], "version": full["version"], "created_height": created_height,
        "state": full["state"], "buying": full["buying"],
        "token": {k: token[k] for k in ("id", "known", "symbol", "name", "decimals") if k in token},
        "lock": full["lock"], "rgc": full["reserves"]["rgc"],
        "worst": full["worst"], "alerts": levels.count("danger"), "cautions": levels.count("warn"),
    }


def quote(state, addr: bytes, side: str, amount: int, height: int, timestamp_ms: int,
          epoch: int) -> dict | None:
    """What the pool would give now: tokens for `amount` of RGC (side "buy", smallest
    unit of RGC), or RGC for `amount` units of the token (side "sell"). "0": the pool
    does not trade that way now. None: no contract at this address.

    With what it gives comes the weight of the trade: "impact_bp", how much less that is
    than the price of the moment would give (hundredths of a percent, rounded down), and
    "impact", its level ("ok", "warn", "danger"). A trade that is large for its pool
    moves the price against itself; the buyer is told before signing."""
    found = version_of(state, addr)
    if found is None:
        return None
    if found[1] is None:
        raise PoolError("this contract is not a recognised pool")
    if side not in ("buy", "sell") or not 0 < amount < MAX_AMOUNT:
        raise PoolError("bad quote")
    where = (height, timestamp_ms, epoch)
    signature = "quote_buy(u256)" if side == "buy" else "quote_sell(u256)"
    got = _read(state, addr, signature, where, amount)
    out = {"address": format_address(addr), "side": side, "in": str(amount), "out": str(got),
           "height": height - 1, "now_ms": timestamp_ms}
    if got > 0:
        rgc, token = _read(state, addr, "rgc_reserve()", where), _read(state, addr, "token_reserve()", where)
        weight = _impact(amount, got, *((rgc, token) if side == "buy" else (token, rgc)))
        if weight is not None:
            out["impact_bp"], out["impact"] = weight
    return out
