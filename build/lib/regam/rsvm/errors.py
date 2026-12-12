"""Ways an RSVM execution ends other than normally.

An exceptional halt (anything below but Revert) consumes all the gas of the frame:
a contract that breaks a rule of the machine pays for everything it asked. A
REVERT is the contract's own decision to undo what it did, and it keeps the gas
it has not used. Neither ever stops the block: the transaction is included,
charged, and its effects are rolled back.

Author: Aziz Mernissi
"""
from __future__ import annotations


class VMError(Exception):
    """Exceptional halt: all the gas of the frame is consumed."""


class OutOfGas(VMError):
    pass


class StackUnderflow(VMError):
    pass


class StackOverflow(VMError):
    pass


class InvalidOpcode(VMError):
    pass


class BadJump(VMError):
    pass


class InvalidMemoryAccess(VMError):
    pass


class CallDepthExceeded(VMError):
    pass


class Revert(Exception):
    """The contract asked to undo its frame; carries its return data."""

    def __init__(self, data: bytes = b"", gas_left: int = 0) -> None:
        super().__init__("reverted")
        self.data = data
        self.gas_left = gas_left
