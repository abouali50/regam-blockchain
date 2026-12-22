"""Instruction set of the REGAM Smart Virtual Machine (RSVM), version 0.

A word is an unsigned 256-bit integer: an address, a hash or a storage key fits in
one word. Arithmetic wraps modulo 2**256. There is no signed arithmetic and no
floating point in version 0: a contract that needs negative numbers keeps a sign
of its own, and nothing in the machine can give two nodes two different answers.

The numbering follows the EVM wherever the meaning is the same (PUSH, DUP, SWAP,
LOG, the arithmetic, the memory and storage instructions): anyone who has read EVM
bytecode reads RSVM bytecode. The instructions the EVM does not have carry numbers
the EVM does not use:

  0x20 HASH       BLAKE2b-256 of a memory range (the hash of the chain, not Keccak)
  0x44 EPOCH      the epoch of the block being executed
  0xB0 TRANSFER   pay REGAM to an address without running any code
  0xB1 PQVERIFY   verify an ML-DSA-65 signature (FIPS 204, post-quantum)
  0xB2 TOKENBAL   balance of a native token (tokens.py) held by an address
  0xB3 TOKENSEND  pay units of a native token the contract holds
  0xB4 TOKENID    the native token joined to this call, 0 if none   (rule CALL_TOKENS)
  0xB5 TOKENVALUE how many units of it were joined, 0 if none       (rule CALL_TOKENS)
  0xB6 NFTOWNER   owner of a unique piece (nfts.py), 0 if none      (rule CONTRACT_NFTS)
  0xB7 NFTSEND    give a piece the contract owns                    (rule CONTRACT_NFTS)
  0xB8 NFTID      the collection of the piece joined to this call, 0 if none   (same rule)
  0xB9 NFTNUMBER  the number of that piece, 0 if none                          (same rule)

Gas. Each instruction has a fixed price; the instructions that read or write
memory add the cost of growing it, and the ones that call, store or verify add
their own dynamic part (machine.py). The prices of the heavy operations (storage,
hashing, calls, logs, signatures) are those of the EVM, so the published estimates
of contract costs stay usable.

The cheap instructions (arithmetic, stack, jumps, environment) cost CHEAP_FACTOR
times their EVM price. Measured on 12 December 2026 on a validator of the test
network (Hostinger KVM 8, half a CPU per node): with the EVM prices, a block of
7.6 M gas of such instructions took 2.4 s to execute, more than the 2 s block
time, and the chain slowed to 7 s per block; a block of SSTOREs took 16 ms. The
EVM prices assume an interpreter fifty to a hundred times faster than this Python
reference. Decided by Aziz Mernissi the same day: factor 8, limits unchanged. The
Rust runtime of version 1 may bring the factor down by a rule with an activation
height; changing it is a change of consensus.

Author: Aziz Mernissi
"""
from __future__ import annotations

WORD_BITS = 256
WORD_MASK = (1 << WORD_BITS) - 1
WORD_BYTES = 32

# --- stop and arithmetic
STOP, ADD, MUL, SUB, DIV, MOD, ADDMOD, MULMOD, EXP = 0x00, 0x01, 0x02, 0x03, 0x04, 0x06, 0x08, 0x09, 0x0A
# --- comparison and bitwise
LT, GT, EQ, ISZERO, AND, OR, XOR, NOT, BYTE, SHL, SHR = (
    0x10, 0x11, 0x14, 0x15, 0x16, 0x17, 0x18, 0x19, 0x1A, 0x1B, 0x1C)
# --- hashing
HASH = 0x20
# --- environment
ADDRESS, BALANCE, ORIGIN, CALLER, CALLVALUE = 0x30, 0x31, 0x32, 0x33, 0x34
CALLDATALOAD, CALLDATASIZE, CALLDATACOPY, CODESIZE, CODECOPY = 0x35, 0x36, 0x37, 0x38, 0x39
RETURNDATASIZE, RETURNDATACOPY = 0x3D, 0x3E
# --- block
TIMESTAMP, HEIGHT, EPOCH, CHAINID, SELFBALANCE = 0x42, 0x43, 0x44, 0x46, 0x47
# --- stack, memory, storage, flow
POP, MLOAD, MSTORE, MSTORE8, SLOAD, SSTORE = 0x50, 0x51, 0x52, 0x53, 0x54, 0x55
JUMP, JUMPI, PC, MSIZE, GAS, JUMPDEST = 0x56, 0x57, 0x58, 0x59, 0x5A, 0x5B
# --- push, dup, swap, log
PUSH1, PUSH32 = 0x60, 0x7F
DUP1, DUP16 = 0x80, 0x8F
SWAP1, SWAP16 = 0x90, 0x9F
LOG0, LOG4 = 0xA0, 0xA4
# --- REGAM
TRANSFER, PQVERIFY, TOKENBAL, TOKENSEND = 0xB0, 0xB1, 0xB2, 0xB3
TOKENID, TOKENVALUE = 0xB4, 0xB5
# The instructions that exist only where the rule CALL_TOKENS applies (upgrades.py).
# Elsewhere the machine treats them as it always did: invalid instructions.
CALL_TOKEN_OPS = frozenset((TOKENID, TOKENVALUE))
# The same for the rule CONTRACT_NFTS: unique pieces in contracts.
NFTOWNER, NFTSEND, NFTID, NFTNUMBER = 0xB6, 0xB7, 0xB8, 0xB9
CONTRACT_NFT_OPS = frozenset((NFTOWNER, NFTSEND, NFTID, NFTNUMBER))
# --- calls and exits
CALL, RETURN, REVERT = 0xF1, 0xF3, 0xFD

# Gas constants shared with machine.py and contracts.py.
#
# Every price below is consensus. They form the gas schedule ("barème") number 1,
# the one the CONTRACTS rule brings. A network that has recorded contracts under a
# schedule can never change a price in place: its history would stop replaying
# (verified by the second review, December 2026: an old block of contracts is
# refused after the factor-8 change, which is why the private test network was
# recreated from a new genesis). Any later change is a new schedule number, under
# a rule with its own activation height; the machine must keep the old schedule
# for the blocks before that height.
GAS_SCHEDULE = 1
# Schedule 2 is schedule 1, with no price changed, plus what the rule CALL_TOKENS adds:
# the two instructions TOKENID and TOKENVALUE (they read the frame, like CALLVALUE, and
# cost the same) and GAS_CALL_TOKEN, paid before the first instruction by a call that
# joins tokens (it writes the same two balances as TOKENSEND, and costs the same).
# These three prices were decided by Aziz Mernissi on 13 December 2026. Like every
# price of a schedule, they can no longer be changed in place once a network has
# recorded blocks under them: a change would be a new schedule, under a new rule.
GAS_SCHEDULE_CALL_TOKENS = 2
# Schedule 3 is schedule 2, with no price changed, plus what the rule CONTRACT_NFTS
# adds: NFTOWNER (one record read, the price of TOKENBAL), NFTSEND (one record
# written, the price of TOKENSEND), NFTID and NFTNUMBER (they read the frame, like
# TOKENID) and GAS_CALL_NFT, paid before the first instruction by a call that joins
# a piece (the same move as NFTSEND, the same price). Decided by Aziz Mernissi on
# 22 December 2026;
# like every price they are fixed once a network has recorded blocks under them.
GAS_SCHEDULE_CONTRACT_NFTS = 3
CHEAP_FACTOR = 8           # the cheap instructions, times their EVM price (see above)
GAS_ZERO = 0
GAS_BASE, GAS_VERYLOW, GAS_LOW, GAS_MID, GAS_HIGH = (2 * CHEAP_FACTOR, 3 * CHEAP_FACTOR,
                                                     5 * CHEAP_FACTOR, 8 * CHEAP_FACTOR,
                                                     10 * CHEAP_FACTOR)
GAS_JUMPDEST = 1 * CHEAP_FACTOR
GAS_EXP_BYTE = 50          # per byte of the exponent (pow runs in C)
GAS_HASH, GAS_HASH_WORD = 30, 6
GAS_BALANCE = 400
GAS_COPY_WORD = 3          # per word copied (a slice, in C)
GAS_SLOAD = 200
GAS_SSTORE_SET = 20_000    # zero -> non-zero: a new record in the state
GAS_SSTORE_RESET = 5_000   # any other change, including deleting
GAS_LOG, GAS_LOG_TOPIC, GAS_LOG_BYTE = 375, 375, 8
GAS_CALL = 700
GAS_CALL_VALUE = 9_000
GAS_TRANSFER = 9_000
GAS_PQVERIFY = 50_000      # an ML-DSA-65 verification: the heaviest thing a contract can ask
GAS_TOKENBAL = 400
GAS_TOKENSEND = 10_000
GAS_CALL_TOKEN = 10_000    # schedule 2: moving the tokens joined to a call
GAS_NFTOWNER = 400         # schedule 3
GAS_NFTSEND = 10_000       # schedule 3
GAS_CALL_NFT = 10_000      # schedule 3: moving the piece joined to a call
GAS_MEMORY_WORD = 3        # linear part of growing the memory ...
GAS_MEMORY_QUAD = 512      # ... and the divisor of its quadratic part

_SIMPLE = {
    STOP: (0, 0, GAS_ZERO), ADD: (2, 1, GAS_VERYLOW), MUL: (2, 1, GAS_LOW), SUB: (2, 1, GAS_VERYLOW),
    DIV: (2, 1, GAS_LOW), MOD: (2, 1, GAS_LOW), ADDMOD: (3, 1, GAS_MID), MULMOD: (3, 1, GAS_MID),
    EXP: (2, 1, GAS_HIGH),
    LT: (2, 1, GAS_VERYLOW), GT: (2, 1, GAS_VERYLOW), EQ: (2, 1, GAS_VERYLOW),
    ISZERO: (1, 1, GAS_VERYLOW), AND: (2, 1, GAS_VERYLOW), OR: (2, 1, GAS_VERYLOW),
    XOR: (2, 1, GAS_VERYLOW), NOT: (1, 1, GAS_VERYLOW), BYTE: (2, 1, GAS_VERYLOW),
    SHL: (2, 1, GAS_VERYLOW), SHR: (2, 1, GAS_VERYLOW),
    HASH: (2, 1, GAS_HASH),
    ADDRESS: (0, 1, GAS_BASE), BALANCE: (1, 1, GAS_BALANCE), ORIGIN: (0, 1, GAS_BASE),
    CALLER: (0, 1, GAS_BASE), CALLVALUE: (0, 1, GAS_BASE), CALLDATALOAD: (1, 1, GAS_VERYLOW),
    CALLDATASIZE: (0, 1, GAS_BASE), CALLDATACOPY: (3, 0, GAS_VERYLOW), CODESIZE: (0, 1, GAS_BASE),
    CODECOPY: (3, 0, GAS_VERYLOW), RETURNDATASIZE: (0, 1, GAS_BASE),
    RETURNDATACOPY: (3, 0, GAS_VERYLOW),
    TIMESTAMP: (0, 1, GAS_BASE), HEIGHT: (0, 1, GAS_BASE), EPOCH: (0, 1, GAS_BASE),
    CHAINID: (0, 1, GAS_BASE), SELFBALANCE: (0, 1, GAS_LOW),
    POP: (1, 0, GAS_BASE), MLOAD: (1, 1, GAS_VERYLOW), MSTORE: (2, 0, GAS_VERYLOW),
    MSTORE8: (2, 0, GAS_VERYLOW), SLOAD: (1, 1, GAS_SLOAD), SSTORE: (2, 0, 0),
    JUMP: (1, 0, GAS_MID), JUMPI: (2, 0, GAS_HIGH), PC: (0, 1, GAS_BASE), MSIZE: (0, 1, GAS_BASE),
    GAS: (0, 1, GAS_BASE), JUMPDEST: (0, 0, GAS_JUMPDEST),
    TRANSFER: (2, 1, GAS_TRANSFER), PQVERIFY: (6, 1, GAS_PQVERIFY), TOKENBAL: (2, 1, GAS_TOKENBAL),
    TOKENSEND: (3, 1, GAS_TOKENSEND),
    TOKENID: (0, 1, GAS_BASE), TOKENVALUE: (0, 1, GAS_BASE),
    NFTOWNER: (2, 1, GAS_NFTOWNER), NFTSEND: (3, 1, GAS_NFTSEND),
    NFTID: (0, 1, GAS_BASE), NFTNUMBER: (0, 1, GAS_BASE),
    CALL: (7, 1, GAS_CALL), RETURN: (2, 0, GAS_ZERO), REVERT: (2, 0, GAS_ZERO),
}

_NAMES = {
    STOP: "STOP", ADD: "ADD", MUL: "MUL", SUB: "SUB", DIV: "DIV", MOD: "MOD", ADDMOD: "ADDMOD",
    MULMOD: "MULMOD", EXP: "EXP", LT: "LT", GT: "GT", EQ: "EQ", ISZERO: "ISZERO", AND: "AND",
    OR: "OR", XOR: "XOR", NOT: "NOT", BYTE: "BYTE", SHL: "SHL", SHR: "SHR", HASH: "HASH",
    ADDRESS: "ADDRESS", BALANCE: "BALANCE", ORIGIN: "ORIGIN", CALLER: "CALLER",
    CALLVALUE: "CALLVALUE", CALLDATALOAD: "CALLDATALOAD", CALLDATASIZE: "CALLDATASIZE",
    CALLDATACOPY: "CALLDATACOPY", CODESIZE: "CODESIZE", CODECOPY: "CODECOPY",
    RETURNDATASIZE: "RETURNDATASIZE", RETURNDATACOPY: "RETURNDATACOPY", TIMESTAMP: "TIMESTAMP",
    HEIGHT: "HEIGHT", EPOCH: "EPOCH", CHAINID: "CHAINID", SELFBALANCE: "SELFBALANCE", POP: "POP",
    MLOAD: "MLOAD", MSTORE: "MSTORE", MSTORE8: "MSTORE8", SLOAD: "SLOAD", SSTORE: "SSTORE",
    JUMP: "JUMP", JUMPI: "JUMPI", PC: "PC", MSIZE: "MSIZE", GAS: "GAS", JUMPDEST: "JUMPDEST",
    TRANSFER: "TRANSFER", PQVERIFY: "PQVERIFY", TOKENBAL: "TOKENBAL", TOKENSEND: "TOKENSEND",
    TOKENID: "TOKENID", TOKENVALUE: "TOKENVALUE",
    NFTOWNER: "NFTOWNER", NFTSEND: "NFTSEND", NFTID: "NFTID", NFTNUMBER: "NFTNUMBER",
    CALL: "CALL", RETURN: "RETURN", REVERT: "REVERT",
}


class Op:
    """One instruction: its name, what it pops and pushes, and its fixed gas."""
    __slots__ = ("code", "name", "pops", "pushes", "gas", "size")

    def __init__(self, code: int, name: str, pops: int, pushes: int, gas: int, size: int = 1) -> None:
        self.code = code
        self.name = name
        self.pops = pops
        self.pushes = pushes
        self.gas = gas
        self.size = size            # bytes of code the instruction occupies (1 + immediate)

    def __repr__(self) -> str:
        return f"Op({self.name})"


OPS: dict[int, Op] = {}
for _code, (_pops, _pushes, _gas) in _SIMPLE.items():
    OPS[_code] = Op(_code, _NAMES[_code], _pops, _pushes, _gas)
for _n in range(1, 33):
    OPS[PUSH1 + _n - 1] = Op(PUSH1 + _n - 1, f"PUSH{_n}", 0, 1, GAS_VERYLOW, 1 + _n)
for _n in range(1, 17):
    OPS[DUP1 + _n - 1] = Op(DUP1 + _n - 1, f"DUP{_n}", _n, _n + 1, GAS_VERYLOW)
    OPS[SWAP1 + _n - 1] = Op(SWAP1 + _n - 1, f"SWAP{_n}", _n + 1, _n + 1, GAS_VERYLOW)
for _n in range(0, 5):
    OPS[LOG0 + _n] = Op(LOG0 + _n, f"LOG{_n}", 2 + _n, 0, GAS_LOG + GAS_LOG_TOPIC * _n)

BY_NAME: dict[str, Op] = {op.name: op for op in OPS.values()}


def push_size(code: int) -> int:
    """Bytes of immediate data after a PUSH, 0 for any other instruction."""
    return code - PUSH1 + 1 if PUSH1 <= code <= PUSH32 else 0


def jump_destinations(code: bytes) -> frozenset[int]:
    """Offsets of the JUMPDEST instructions, skipping the bytes inside PUSH data:
    a jump may only land on one of them, so code can never be entered in the
    middle of an instruction."""
    dests, i, n = set(), 0, len(code)
    while i < n:
        c = code[i]
        if c == JUMPDEST:
            dests.add(i)
        i += 1 + push_size(c)
    return frozenset(dests)


def memory_cost(words: int) -> int:
    """Total gas of a memory of `words` words (32 bytes each)."""
    return GAS_MEMORY_WORD * words + words * words // GAS_MEMORY_QUAD
