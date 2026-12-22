"""The interpreter of the REGAM Smart Virtual Machine (RSVM), version 0.

A frame runs the code of one contract: a stack of at most 1024 words, a memory
that grows by words and is paid for as it grows, the storage of the contract,
and a gas counter that pays every instruction before it runs. When the gas is
gone the frame stops at once and keeps nothing; when the contract reverts, the
frame keeps nothing either but gives back the gas it did not use.

Rules that differ from the EVM, on purpose:
  - No re-entry. A contract that is already running (on the call stack) cannot be
    called again until it returns: CALL answers 0. The whole family of
    re-entrancy attacks (The DAO, 2016) is impossible by construction, instead of
    being left to every author to remember.
  - TRANSFER pays REGAM without running any code, so paying is never a call.
  - A call may carry units of one native token (rule CALL_TOKENS): they move from
    the caller to the contract before its code runs, with the REGAM of the call,
    and come back with them if the call fails. The contract reads which token and
    how many with TOKENID and TOKENVALUE, as it reads the REGAM with CALLVALUE.
    Only a transaction joins tokens: a contract calling another one (CALL) cannot.
  - A call may carry one unique piece instead (rule CONTRACT_NFTS): it goes from the
    caller to the contract before its code runs and comes back if the call fails.
    The contract reads which one with NFTID and NFTNUMBER, asks who owns any piece
    with NFTOWNER, and gives a piece it owns with NFTSEND. Only a transaction joins
    a piece, and never together with tokens.
  - Integers only, 256 bits, unsigned: nothing here depends on the machine it runs on.
  - The call depth stops at 64 (the EVM allows 1024), enough for any program and
    safe for a reference written in Python.

Author: Aziz Mernissi
"""
from __future__ import annotations

import hashlib

from . import opcodes as op
from .errors import (BadJump, InvalidMemoryAccess, InvalidOpcode, OutOfGas, Revert,
                     StackOverflow, StackUnderflow, VMError)
from .host import BaseHost, Log
from .opcodes import OPS, WORD_BYTES, WORD_MASK, jump_destinations, memory_cost

MAX_STACK = 1024
MAX_CALL_DEPTH = 64
MAX_MEMORY = 1 << 24          # 16 MiB; the quadratic gas makes it unreachable anyway
_WORD0 = bytes(WORD_BYTES)


def _hash(data: bytes) -> bytes:
    return hashlib.blake2b(data, digest_size=WORD_BYTES).digest()


def to_word(b: bytes) -> int:
    return int.from_bytes(b, "big")


def to_bytes32(x: int) -> bytes:
    return (x & WORD_MASK).to_bytes(WORD_BYTES, "big")


def _words(n: int) -> int:
    return (n + 31) // 32


class Message:
    """One call: who calls whom, with what value, data and gas; and, under the rule
    CALL_TOKENS, the native token joined to the call (`token`, its id) and how many
    units of it (`token_value`; 0: no token joined); and, under the rule
    CONTRACT_NFTS, the unique piece joined to the call (`nft`, the id of its
    collection, and `nft_number`; 0: no piece joined)."""
    __slots__ = ("caller", "to", "value", "data", "gas", "code", "depth", "token", "token_value",
                 "nft", "nft_number")

    def __init__(self, caller: bytes, to: bytes, value: int, data: bytes, gas: int,
                 code: bytes | None = None, depth: int = 0, token: bytes = b"",
                 token_value: int = 0, nft: bytes = b"", nft_number: int = 0) -> None:
        self.caller = caller
        self.to = to
        self.value = value
        self.data = data
        self.gas = gas
        self.code = code            # None: the code recorded for `to`
        self.depth = depth
        self.token = token
        self.token_value = token_value
        self.nft = nft
        self.nft_number = nft_number


class Result:
    __slots__ = ("success", "gas_left", "output", "error")

    def __init__(self, success: bool, gas_left: int, output: bytes = b"", error: str = "") -> None:
        self.success = success
        self.gas_left = gas_left
        self.output = output
        self.error = error

    def __repr__(self) -> str:
        return f"Result(success={self.success}, gas_left={self.gas_left}, output={self.output.hex()}, error={self.error!r})"


class Frame:
    __slots__ = ("code", "address", "caller", "value", "data", "gas", "stack", "memory",
                 "memory_gas", "pc", "returndata", "dests", "depth", "token", "token_value",
                 "nft", "nft_number")

    def __init__(self, msg: Message, code: bytes, dests: frozenset[int]) -> None:
        self.code = code
        self.address = msg.to
        self.caller = msg.caller
        self.value = msg.value
        self.data = msg.data
        self.gas = msg.gas
        self.depth = msg.depth
        self.token = msg.token
        self.token_value = msg.token_value
        self.nft = msg.nft
        self.nft_number = msg.nft_number
        self.stack: list[int] = []
        self.memory = bytearray()
        self.memory_gas = 0
        self.pc = 0
        self.returndata = b""
        self.dests = dests

    # ------------------------------------------------------------------- gas
    def use(self, amount: int) -> None:
        if amount > self.gas:
            self.gas = 0
            raise OutOfGas()
        self.gas -= amount

    # ---------------------------------------------------------------- memory
    def grow(self, offset: int, size: int) -> None:
        """Make sure memory covers [offset, offset+size) and pay for the growth."""
        if size == 0:
            return
        end = offset + size
        if end > MAX_MEMORY:
            raise InvalidMemoryAccess()
        need = _words(end) * 32
        if need > len(self.memory):
            cost = memory_cost(need // 32)
            self.use(cost - self.memory_gas)
            self.memory_gas = cost
            self.memory.extend(bytes(need - len(self.memory)))

    def read(self, offset: int, size: int) -> bytes:
        self.grow(offset, size)
        return bytes(self.memory[offset:offset + size]) if size else b""

    def write(self, offset: int, data: bytes) -> None:
        self.grow(offset, len(data))
        if data:
            self.memory[offset:offset + len(data)] = data

    # ----------------------------------------------------------------- stack
    def pop(self) -> int:
        try:
            return self.stack.pop()
        except IndexError:
            raise StackUnderflow() from None

    def push(self, x: int) -> None:
        if len(self.stack) >= MAX_STACK:
            raise StackOverflow()
        self.stack.append(x)


class Machine:
    """Executes calls against a host. One Machine per transaction."""

    def __init__(self, host: BaseHost) -> None:
        self.host = host
        self.active: list[bytes] = []            # contracts on the call stack (no re-entry)
        self._dests: dict[bytes, frozenset[int]] = {}

    # ------------------------------------------------------------ entry points
    def call(self, msg: Message) -> Result:
        """Run a call. Value moves first, then the tokens joined to the call, then
        the piece joined to it; everything the frame did is undone if it fails or
        reverts, these moves included; the logs it emitted are dropped with it."""
        host = self.host
        if msg.depth > MAX_CALL_DEPTH:
            return Result(False, 0, error="call depth exceeded")
        code = msg.code if msg.code is not None else host.code(msg.to)
        cp = host.checkpoint()
        if msg.value and not host.transfer(msg.caller, msg.to, msg.value):
            return Result(False, msg.gas, error="insufficient balance for the value")
        if msg.token_value and not (host.call_tokens and host.token_send(
                msg.token, msg.caller, msg.to, msg.token_value)):
            host.rollback(cp)
            return Result(False, msg.gas, error="insufficient tokens for the call")
        if msg.nft_number and not (host.contract_nfts and host.nft_send(
                msg.nft, msg.nft_number, msg.caller, msg.to)):
            host.rollback(cp)
            return Result(False, msg.gas, error="the piece joined to the call is not the caller's")
        if not code:
            return Result(True, msg.gas)        # paying an address without code
        if msg.to in self.active:
            host.rollback(cp)
            return Result(False, msg.gas, error="re-entry refused")
        self.active.append(msg.to)
        try:
            output, gas_left = self._run(msg, code)
            return Result(True, gas_left, output)
        except Revert as r:
            host.rollback(cp)
            return Result(False, r.gas_left, r.data, "reverted")
        except VMError as e:
            host.rollback(cp)
            return Result(False, 0, error=type(e).__name__)
        finally:
            self.active.pop()

    def deploy(self, deployer: bytes, address: bytes, init: bytes, runtime: bytes, args: bytes,
               value: int, gas: int) -> Result:
        """Create a contract: credit its endowment, run its init code (if any) with
        `args` as call data, then record its runtime code. Nothing is kept if the
        init code fails or reverts."""
        host = self.host
        cp = host.checkpoint()
        if host.code(address):
            return Result(False, 0, error="a contract already lives at this address")
        if value and not host.transfer(deployer, address, value):
            return Result(False, gas, error="insufficient balance for the value")
        if init:
            msg = Message(deployer, address, value, args, gas, code=init)
            self.active.append(address)
            try:
                output, gas = self._run(msg, init)
            except Revert as r:
                host.rollback(cp)
                return Result(False, r.gas_left, r.data, "reverted")
            except VMError as e:
                host.rollback(cp)
                return Result(False, 0, error=type(e).__name__)
            finally:
                self.active.pop()
        host.set_code(address, runtime)
        return Result(True, gas)

    # --------------------------------------------------------------- the loop
    def _dests_of(self, code: bytes) -> frozenset[int]:
        key = _hash(code)
        d = self._dests.get(key)
        if d is None:
            d = self._dests[key] = jump_destinations(code)
        return d

    def _run(self, msg: Message, code: bytes) -> tuple[bytes, int]:
        f = Frame(msg, code, self._dests_of(code))
        host = self.host
        n = len(code)
        stack = f.stack
        while f.pc < n:
            c = code[f.pc]
            o = OPS.get(c)
            if o is None or (c in op.CALL_TOKEN_OPS and not host.call_tokens) \
                    or (c in op.CONTRACT_NFT_OPS and not host.contract_nfts):
                raise InvalidOpcode(f"0x{c:02x} at {f.pc}")
            if len(stack) < o.pops:
                raise StackUnderflow(o.name)
            if len(stack) - o.pops + o.pushes > MAX_STACK:
                raise StackOverflow(o.name)
            f.use(o.gas)
            f.pc += 1
            # ------------------------------------------------ push / dup / swap
            if op.PUSH1 <= c <= op.PUSH32:
                k = c - op.PUSH1 + 1
                stack.append(to_word(code[f.pc:f.pc + k].ljust(k, b"\0")))
                f.pc += k
            elif op.DUP1 <= c <= op.DUP16:
                stack.append(stack[-(c - op.DUP1 + 1)])
            elif op.SWAP1 <= c <= op.SWAP16:
                k = c - op.SWAP1 + 2
                stack[-1], stack[-k] = stack[-k], stack[-1]
            # ------------------------------------------------------ arithmetic
            elif c == op.ADD:
                a, b = stack.pop(), stack.pop()
                stack.append((a + b) & WORD_MASK)
            elif c == op.MUL:
                a, b = stack.pop(), stack.pop()
                stack.append((a * b) & WORD_MASK)
            elif c == op.SUB:
                a, b = stack.pop(), stack.pop()
                stack.append((a - b) & WORD_MASK)
            elif c == op.DIV:
                a, b = stack.pop(), stack.pop()
                stack.append(a // b if b else 0)
            elif c == op.MOD:
                a, b = stack.pop(), stack.pop()
                stack.append(a % b if b else 0)
            elif c == op.ADDMOD:
                a, b, m = stack.pop(), stack.pop(), stack.pop()
                stack.append((a + b) % m if m else 0)
            elif c == op.MULMOD:
                a, b, m = stack.pop(), stack.pop(), stack.pop()
                stack.append((a * b) % m if m else 0)
            elif c == op.EXP:
                a, e = stack.pop(), stack.pop()
                f.use(op.GAS_EXP_BYTE * ((e.bit_length() + 7) // 8))
                stack.append(pow(a, e, 1 << 256))
            # ------------------------------------------------------ comparison
            elif c == op.LT:
                a, b = stack.pop(), stack.pop()
                stack.append(1 if a < b else 0)
            elif c == op.GT:
                a, b = stack.pop(), stack.pop()
                stack.append(1 if a > b else 0)
            elif c == op.EQ:
                a, b = stack.pop(), stack.pop()
                stack.append(1 if a == b else 0)
            elif c == op.ISZERO:
                stack.append(1 if stack.pop() == 0 else 0)
            elif c == op.AND:
                stack.append(stack.pop() & stack.pop())
            elif c == op.OR:
                stack.append(stack.pop() | stack.pop())
            elif c == op.XOR:
                stack.append(stack.pop() ^ stack.pop())
            elif c == op.NOT:
                stack.append(WORD_MASK ^ stack.pop())
            elif c == op.BYTE:
                i, x = stack.pop(), stack.pop()
                stack.append((x >> (8 * (31 - i))) & 0xFF if i < 32 else 0)
            elif c == op.SHL:
                s, x = stack.pop(), stack.pop()
                stack.append((x << s) & WORD_MASK if s < 256 else 0)
            elif c == op.SHR:
                s, x = stack.pop(), stack.pop()
                stack.append(x >> s if s < 256 else 0)
            # --------------------------------------------------------- hashing
            elif c == op.HASH:
                off, size = stack.pop(), stack.pop()
                f.use(op.GAS_HASH_WORD * _words(size))
                stack.append(to_word(_hash(f.read(off, size))))
            # ----------------------------------------------------- environment
            elif c == op.ADDRESS:
                stack.append(to_word(f.address))
            elif c == op.BALANCE:
                stack.append(host.balance(to_bytes32(stack.pop())))
            elif c == op.ORIGIN:
                stack.append(to_word(host.origin))
            elif c == op.CALLER:
                stack.append(to_word(f.caller))
            elif c == op.CALLVALUE:
                stack.append(f.value)
            elif c == op.CALLDATALOAD:
                i = stack.pop()
                stack.append(to_word(f.data[i:i + 32].ljust(32, b"\0")) if i < len(f.data) else 0)
            elif c == op.CALLDATASIZE:
                stack.append(len(f.data))
            elif c == op.CALLDATACOPY:
                self._copy(f, f.data, stack.pop(), stack.pop(), stack.pop())
            elif c == op.CODESIZE:
                stack.append(n)
            elif c == op.CODECOPY:
                self._copy(f, code, stack.pop(), stack.pop(), stack.pop())
            elif c == op.RETURNDATASIZE:
                stack.append(len(f.returndata))
            elif c == op.RETURNDATACOPY:
                dst, src, size = stack.pop(), stack.pop(), stack.pop()
                if src + size > len(f.returndata):
                    raise InvalidMemoryAccess("return data")
                self._copy(f, f.returndata, dst, src, size)
            # ----------------------------------------------------------- block
            elif c == op.TIMESTAMP:
                stack.append(host.timestamp_ms)
            elif c == op.HEIGHT:
                stack.append(host.height)
            elif c == op.EPOCH:
                stack.append(host.epoch)
            elif c == op.CHAINID:
                stack.append(host.chain_id)
            elif c == op.SELFBALANCE:
                stack.append(host.balance(f.address))
            # ------------------------------------------- stack, memory, storage
            elif c == op.POP:
                stack.pop()
            elif c == op.MLOAD:
                stack.append(to_word(f.read(stack.pop(), 32)))
            elif c == op.MSTORE:
                off, x = stack.pop(), stack.pop()
                f.write(off, to_bytes32(x))
            elif c == op.MSTORE8:
                off, x = stack.pop(), stack.pop()
                f.write(off, bytes([x & 0xFF]))
            elif c == op.SLOAD:
                stack.append(to_word(host.sload(f.address, to_bytes32(stack.pop()))))
            elif c == op.SSTORE:
                key, x = to_bytes32(stack.pop()), to_bytes32(stack.pop())
                old = host.sload(f.address, key)
                if old == x:
                    f.use(op.GAS_SLOAD)
                elif old == _WORD0:
                    f.use(op.GAS_SSTORE_SET)
                else:
                    f.use(op.GAS_SSTORE_RESET)
                host.sstore(f.address, key, x)
            elif c == op.JUMP:
                dest = stack.pop()
                if dest not in f.dests:
                    raise BadJump(str(dest))
                f.pc = dest
            elif c == op.JUMPI:
                dest, cond = stack.pop(), stack.pop()
                if cond:
                    if dest not in f.dests:
                        raise BadJump(str(dest))
                    f.pc = dest
            elif c == op.PC:
                stack.append(f.pc - 1)
            elif c == op.MSIZE:
                stack.append(len(f.memory))
            elif c == op.GAS:
                stack.append(f.gas)
            elif c == op.JUMPDEST:
                pass
            # ------------------------------------------------------------ logs
            elif op.LOG0 <= c <= op.LOG4:
                off, size = stack.pop(), stack.pop()
                topics = tuple(to_bytes32(stack.pop()) for _ in range(c - op.LOG0))
                f.use(op.GAS_LOG_BYTE * size)
                host.logs.append(Log(f.address, topics, f.read(off, size)))
            # ----------------------------------------------------------- REGAM
            elif c == op.TRANSFER:
                to, amount = to_bytes32(stack.pop()), stack.pop()
                stack.append(1 if host.transfer(f.address, to, amount) else 0)
            elif c == op.PQVERIFY:
                pub_off, pub_len = stack.pop(), stack.pop()
                msg_off, msg_len = stack.pop(), stack.pop()
                sig_off, sig_len = stack.pop(), stack.pop()
                pub = f.read(pub_off, pub_len)
                message = f.read(msg_off, msg_len)
                sig = f.read(sig_off, sig_len)
                stack.append(1 if host.pq_verify(pub, message, sig) else 0)
            elif c == op.TOKENBAL:
                tid, holder = to_bytes32(stack.pop()), to_bytes32(stack.pop())
                stack.append(host.token_balance(tid, holder))
            elif c == op.TOKENSEND:
                tid, to, amount = to_bytes32(stack.pop()), to_bytes32(stack.pop()), stack.pop()
                stack.append(1 if host.token_send(tid, f.address, to, amount) else 0)
            elif c == op.TOKENID:
                stack.append(to_word(f.token) if f.token_value else 0)
            elif c == op.TOKENVALUE:
                stack.append(f.token_value)
            elif c == op.NFTOWNER:
                cid, number = to_bytes32(stack.pop()), stack.pop()
                stack.append(to_word(host.nft_owner(cid, number)))
            elif c == op.NFTSEND:
                cid, number, to = to_bytes32(stack.pop()), stack.pop(), to_bytes32(stack.pop())
                stack.append(1 if host.nft_send(cid, number, f.address, to) else 0)
            elif c == op.NFTID:
                stack.append(to_word(f.nft) if f.nft_number else 0)
            elif c == op.NFTNUMBER:
                stack.append(f.nft_number)
            # ----------------------------------------------------------- calls
            elif c == op.CALL:
                gas_asked, to, value = stack.pop(), to_bytes32(stack.pop()), stack.pop()
                in_off, in_len, out_off, out_len = stack.pop(), stack.pop(), stack.pop(), stack.pop()
                if value:
                    f.use(op.GAS_CALL_VALUE)
                data = f.read(in_off, in_len)
                f.grow(out_off, out_len)
                if f.depth >= MAX_CALL_DEPTH:      # too deep: the call simply fails
                    f.returndata = b""
                    stack.append(0)
                    continue
                gas = min(gas_asked, f.gas - f.gas // 64)
                f.gas -= gas
                r = self.call(Message(f.address, to, value, data, gas, depth=f.depth + 1))
                f.gas += r.gas_left
                f.returndata = r.output
                if out_len:
                    f.write(out_off, r.output[:out_len].ljust(out_len, b"\0"))
                stack.append(1 if r.success else 0)
            # ----------------------------------------------------------- exits
            elif c == op.STOP:
                return b"", f.gas
            elif c == op.RETURN:
                off, size = stack.pop(), stack.pop()
                return f.read(off, size), f.gas
            elif c == op.REVERT:
                off, size = stack.pop(), stack.pop()
                raise Revert(f.read(off, size), f.gas)
            else:                                       # a code with an entry but no handler
                raise InvalidOpcode(o.name)
        return b"", f.gas                               # fell off the end of the code: STOP

    @staticmethod
    def _copy(f: Frame, source: bytes, dst: int, src: int, size: int) -> None:
        f.use(op.GAS_COPY_WORD * _words(size))
        if size:
            chunk = source[src:src + size] if src < len(source) else b""
            f.write(dst, chunk.ljust(size, b"\0"))
