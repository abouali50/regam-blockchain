"""Contracts as transactions of the chain: deploying, calling, paying the gas.

Two transaction kinds (transaction.py), which exist only where the rule
CONTRACTS is active (upgrades.py):

  CONTRACT_DEPLOY  payload = init code | runtime code | constructor arguments,
                   each with its length (deploy_payload). `to` is the zero
                   address; `amount` is the endowment credited to the contract.
                   The contract's address is derived from the sender and the
                   nonce (host.contract_address).
  CONTRACT_CALL    `to` is the contract, `payload` its call data, `amount` the
                   REGAM sent along with the call.

Gas and fees. REGAM has one fixed fee per transaction; a contract adds the gas
it consumes, at GAS_PRICE per unit (1 nano-REGAM: a million gas costs 0.001 RGC).
The transaction's `fee` already means "the most the sender accepts to pay", so
nothing changes shape: the gas limit of a transaction is what its fee allows
above the block fee, capped by MAX_TX_GAS. The sender is charged
  base fee + gas used * GAS_PRICE
and never more; the gas it did not use costs nothing. The same share of the whole
charge is burned as for any other fee.

A transaction whose contract fails or reverts is still a valid transaction: it is
included, its nonce advances, its gas is paid, and nothing else happens. Only the
checks made before running (nonce, fee, balance, payload, gas limit, block gas)
can refuse it, and they refuse it before anything moved, like every other kind.

Author: Aziz Mernissi
"""
from __future__ import annotations

from ..codec import CodecError, Reader, Writer
from ..crypto import ZERO_ADDR
from .host import StateHost, code_key, contract_address, storage_key  # noqa: F401 (re-exported)
from .machine import Machine, Message

GAS_PRICE = 1                 # smallest unit of REGAM per unit of gas
MAX_TX_GAS = 2_000_000        # for this Python reference; the Rust runtime will raise it
BLOCK_GAS_LIMIT = 8_000_000   # gas of all the contract transactions of one block
TX_GAS = 21_000               # a transaction that runs code
TX_DATA_GAS = 16              # per byte of payload
DEPLOY_GAS = 32_000           # creating a contract ...
CODE_DEPOSIT_GAS = 200        # ... plus each byte of runtime code kept in the state
MAX_CODE = 24_576             # bytes of runtime code (the EVM limit, EIP-170)
MAX_INIT = 24_576
MAX_ARGS = 4_096
MAX_CALLDATA = 4_096
MAX_DEPLOY_PAYLOAD = 12 + MAX_INIT + MAX_CODE + MAX_ARGS
MAX_OUTPUT = 4_096            # bytes of return data kept in a receipt


class ContractError(ValueError):
    pass


# ------------------------------------------------------------------ payloads
def deploy_payload(init: bytes, runtime: bytes, args: bytes = b"") -> bytes:
    payload = Writer().var(init).var(runtime).var(args).done()
    parse_deploy(payload)
    return payload


def parse_deploy(payload: bytes) -> tuple[bytes, bytes, bytes]:
    """(init, runtime, args) of a deployment payload. Raises ContractError."""
    r = Reader(payload)
    try:
        init, runtime, args = r.var(MAX_INIT), r.var(MAX_CODE), r.var(MAX_ARGS)
        r.end()
    except CodecError as e:
        raise ContractError(f"malformed deployment: {e}") from e
    if not runtime:
        raise ContractError("a contract needs runtime code")
    return init, runtime, args


# ----------------------------------------------------------------------- gas
def intrinsic_gas(payload: bytes, deploy: bool, runtime_len: int = 0) -> int:
    """Gas paid before the first instruction runs."""
    gas = TX_GAS + TX_DATA_GAS * len(payload)
    if deploy:
        gas += DEPLOY_GAS + CODE_DEPOSIT_GAS * runtime_len
    return gas


def gas_limit_of(fee: int, base_fee: int) -> int:
    """The gas a transaction may use, given the most its sender accepts to pay."""
    return min((fee - base_fee) // GAS_PRICE, MAX_TX_GAS) if fee > base_fee else 0


def fee_for_gas(base_fee: int, gas: int) -> int:
    """The fee to put in a transaction that wants `gas` units of gas."""
    return base_fee + min(gas, MAX_TX_GAS) * GAS_PRICE


# -------------------------------------------------------------------- receipt
class Receipt:
    """What a contract transaction did. Kept by the node for the block being
    executed (State.receipts_rsvm); not part of the state root in version 0."""
    __slots__ = ("tx_hash", "success", "gas_used", "output", "error", "logs", "contract")

    def __init__(self, tx_hash: bytes, success: bool, gas_used: int, output: bytes, error: str,
                 logs: list, contract: bytes | None) -> None:
        self.tx_hash = tx_hash
        self.success = success
        self.gas_used = gas_used
        self.output = output
        self.error = error
        self.logs = logs
        self.contract = contract

    def to_json(self) -> dict:
        from ..crypto import format_address
        return {
            "tx": self.tx_hash.hex(), "success": self.success, "gas_used": self.gas_used,
            "output": self.output.hex(), "error": self.error,
            "contract": format_address(self.contract) if self.contract else None,
            "logs": [{"address": format_address(lg.address),
                      "topics": [t.hex() for t in lg.topics], "data": lg.data.hex()}
                     for lg in self.logs],
        }


# ------------------------------------------------------------------ execution
def run_deploy(state, tx, height: int, gas_limit: int, init: bytes, runtime: bytes,
               args: bytes) -> Receipt:
    """Deploy the contract of `tx` against `state`. Called by apply_tx after its
    checks; the state is changed only if the deployment ends well."""
    gas = gas_limit - intrinsic_gas(tx.payload, True, len(runtime))
    sender = tx.sender
    address = contract_address(sender, tx.nonce)
    host = StateHost(state, height, state.block_timestamp_ms, sender)
    machine = Machine(host)
    r = machine.deploy(sender, address, init, runtime, args, tx.amount, gas)
    return _finish(host, tx, gas_limit, r, address if r.success else None)


def run_call(state, tx, height: int, gas_limit: int) -> Receipt:
    gas = gas_limit - intrinsic_gas(tx.payload, False)
    sender = tx.sender
    host = StateHost(state, height, state.block_timestamp_ms, sender)
    machine = Machine(host)
    r = machine.call(Message(sender, tx.to, tx.amount, tx.payload, gas))
    return _finish(host, tx, gas_limit, r, None)


def _finish(host: StateHost, tx, gas_limit: int, r, contract: bytes | None) -> Receipt:
    if r.success:
        logs = list(host.logs)
        host.flush()
    else:
        logs = []
    gas_used = gas_limit - r.gas_left
    return Receipt(tx.hash, r.success, gas_used, r.output[:MAX_OUTPUT], r.error, logs, contract)


def simulate(state, sender: bytes, to: bytes, data: bytes, value: int, gas: int,
             height: int, timestamp_ms: int):
    """Run a call without a transaction and without touching the state: what a
    node answers to a read-only query. Returns the machine Result and the logs."""
    host = StateHost(state, height, timestamp_ms, sender)
    r = Machine(host).call(Message(sender, to, value, data, min(gas, MAX_TX_GAS)))
    return r, list(host.logs)


assert ZERO_ADDR == bytes(32)
