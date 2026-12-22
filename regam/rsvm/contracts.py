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

One more kind exists where the rule CALL_TOKENS is active as well:

  CONTRACT_CALL_TOKEN  a call that joins units of one native token: the payload is
                   the token id, the number of units, then the call data
                   (transaction.py). The units move from the sender to the contract
                   before its code runs and come back if the call fails. It pays
                   GAS_CALL_TOKEN more than a plain call before its first instruction.

And one more where the rule CONTRACT_NFTS applies:

  CONTRACT_CALL_NFT  a call that joins one unique piece (nfts.py): the payload is the
                   collection id, the number of the piece, then the call data. The
                   piece goes from the sender to the contract before its code runs
                   and comes back if the call fails. It pays GAS_CALL_NFT more than
                   a plain call before its first instruction.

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

import hashlib

from ..codec import CodecError, Reader, Writer
from ..crypto import ZERO_ADDR, h, merkle_root
from .host import StateHost, code_key, contract_address, storage_key  # noqa: F401 (re-exported)
from .machine import Machine, Message
from .opcodes import GAS_CALL_NFT, GAS_CALL_TOKEN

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
MAX_OUTPUT = 4_096            # bytes of return data kept in a receipt (the rest is hashed)
# The largest runtime code a deployment can pay for in version 0: with no init code
# and no arguments, 21 000 + 32 000 + 16 * (12 + n) + 200 * n <= MAX_TX_GAS gives
# n = 9 013 bytes. MAX_CODE stays the limit of the state; the Rust runtime, with a
# higher MAX_TX_GAS, will make the rest of it reachable without changing any price.
MAX_DEPLOYABLE_CODE_V0 = (MAX_TX_GAS - TX_GAS - DEPLOY_GAS - TX_DATA_GAS * 12) // (TX_DATA_GAS + CODE_DEPOSIT_GAS)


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
def intrinsic_gas(payload: bytes, deploy: bool, runtime_len: int = 0,
                  joins_tokens: bool = False, joins_piece: bool = False) -> int:
    """Gas paid before the first instruction runs. `payload` is the whole payload of
    the transaction; a call that joins tokens (`joins_tokens`) or a unique piece
    (`joins_piece`) also pays their move."""
    gas = TX_GAS + TX_DATA_GAS * len(payload)
    if deploy:
        gas += DEPLOY_GAS + CODE_DEPOSIT_GAS * runtime_len
    if joins_tokens:
        gas += GAS_CALL_TOKEN
    if joins_piece:
        gas += GAS_CALL_NFT
    return gas


def check_deploy_gas(payload: bytes, runtime: bytes) -> None:
    """Refuse a deployment no transaction could ever pay for (its intrinsic gas
    alone exceeds MAX_TX_GAS): it would be refused by apply_tx anyway, so it is
    refused before it is signed, and before it enters a block."""
    needed = intrinsic_gas(payload, True, len(runtime))
    if needed > MAX_TX_GAS:
        raise ContractError(f"this deployment needs {needed:,} gas before running; a transaction "
                            f"may use at most {MAX_TX_GAS:,} (about {MAX_DEPLOYABLE_CODE_V0:,} bytes "
                            "of code without init or arguments)".replace(",", " "))


def gas_limit_of(fee: int, base_fee: int) -> int:
    """The gas a transaction may use, given the most its sender accepts to pay."""
    return min((fee - base_fee) // GAS_PRICE, MAX_TX_GAS) if fee > base_fee else 0


def fee_for_gas(base_fee: int, gas: int) -> int:
    """The fee to put in a transaction that wants `gas` units of gas."""
    return base_fee + min(gas, MAX_TX_GAS) * GAS_PRICE


# -------------------------------------------------------------------- receipt
class Receipt:
    """What a contract transaction did. Kept by the node for the block being
    executed (State.receipts_rsvm). Not part of the state root in version 0: the
    receipts root (receipts_root) is computed by every node and, from the rule
    CONTRACT_RECEIPTS (RSVM v0.1, upgrades.py), written in the block header.

    `output` keeps at most MAX_OUTPUT bytes; `output_size` and `output_hash` describe
    the whole return data, so nothing is lost for the commitment.

    `token_receivers` is not part of the receipt two nodes compare (encode, hash): it
    is what this node noted while running, (address, token id) for each address that
    received units of a native token, so that its index of what an address holds
    (GET /assets) knows a token received from a contract. `piece_receivers` is the
    same for unique pieces: (address, piece id)."""
    __slots__ = ("tx_hash", "success", "gas_used", "output", "output_size", "output_hash",
                 "error", "logs", "contract", "token_receivers", "piece_receivers")

    def __init__(self, tx_hash: bytes, success: bool, gas_used: int, output: bytes, error: str,
                 logs: list, contract: bytes | None, token_receivers: tuple = (),
                 piece_receivers: tuple = ()) -> None:
        self.tx_hash = tx_hash
        self.success = success
        self.gas_used = gas_used
        self.output = output[:MAX_OUTPUT]
        self.output_size = len(output)
        self.output_hash = hashlib.blake2b(output, digest_size=32).digest()
        self.error = error
        self.logs = logs
        self.contract = contract
        self.token_receivers = tuple(token_receivers)
        self.piece_receivers = tuple(piece_receivers)

    def encode(self) -> bytes:
        """Canonical bytes of the receipt: what two implementations must agree on,
        byte for byte. The error text is not part of it (it is a message for people);
        success, gas, the whole return data (by hash), the contract created and
        every log are."""
        w = (Writer().raw(self.tx_hash).u8(1 if self.success else 0).u64(self.gas_used)
             .raw(self.output_hash).u32(self.output_size).raw(self.contract or ZERO_ADDR)
             .u32(len(self.logs)))
        for lg in self.logs:
            w.raw(lg.address).u8(len(lg.topics))
            for t in lg.topics:
                w.raw(t)
            w.var(lg.data)
        return w.done()

    def hash(self) -> bytes:
        return h(b"regam/rsvm-rcpt", self.encode())

    def to_json(self) -> dict:
        from ..crypto import format_address
        return {
            "tx": self.tx_hash.hex(), "success": self.success, "gas_used": self.gas_used,
            "output": self.output.hex(), "output_size": self.output_size,
            "output_truncated": self.output_size > len(self.output),
            "output_hash": self.output_hash.hex(), "error": self.error,
            "contract": format_address(self.contract) if self.contract else None,
            "logs": [{"address": format_address(lg.address),
                      "topics": [t.hex() for t in lg.topics], "data": lg.data.hex()}
                     for lg in self.logs],
            "receipt_hash": self.hash().hex(),
        }


def receipts_root(receipts: list) -> bytes:
    """Merkle root of the receipts of one block, in block order. Computed by every
    node; written in the header (Header.rsvm_root) from the rule CONTRACT_RECEIPTS."""
    return merkle_root([r.hash() for r in receipts])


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
    """Run the call of `tx`, with the tokens it joins if it is a CONTRACT_CALL_TOKEN
    (apply_tx has checked that the rule CALL_TOKENS applies and that the sender
    holds them), or the piece it joins if it is a CONTRACT_CALL_NFT (apply_tx has
    checked the rule CONTRACT_NFTS and that the sender owns it)."""
    from ..transaction import CONTRACT_CALL_NFT, CONTRACT_CALL_TOKEN
    joins = tx.kind == CONTRACT_CALL_TOKEN
    piece = tx.kind == CONTRACT_CALL_NFT
    gas = gas_limit - intrinsic_gas(tx.payload, False, joins_tokens=joins, joins_piece=piece)
    sender = tx.sender
    host = StateHost(state, height, state.block_timestamp_ms, sender)
    machine = Machine(host)
    if joins:
        msg = Message(sender, tx.to, tx.amount, tx.call_data, gas, token=tx.call_token,
                      token_value=tx.call_token_amount)
    elif piece:
        msg = Message(sender, tx.to, tx.amount, tx.call_data, gas, nft=tx.call_piece,
                      nft_number=tx.call_piece_number)
    else:
        msg = Message(sender, tx.to, tx.amount, tx.payload, gas)
    r = machine.call(msg)
    return _finish(host, tx, gas_limit, r, None)


def _finish(host: StateHost, tx, gas_limit: int, r, contract: bytes | None) -> Receipt:
    if r.success:
        logs = list(host.logs)
        receivers = tuple(dict.fromkeys(host.token_moves))      # each pair once, in order
        pieces = tuple(dict.fromkeys(host.piece_moves))
        host.flush()
    else:
        logs, receivers, pieces = [], (), ()
    gas_used = gas_limit - r.gas_left
    return Receipt(tx.hash, r.success, gas_used, r.output, r.error, logs, contract, receivers,
                   pieces)


def simulate(state, sender: bytes, to: bytes, data: bytes, value: int, gas: int,
             height: int, timestamp_ms: int, epoch: int | None = None,
             token: bytes = b"", token_value: int = 0, nft: bytes = b"", nft_number: int = 0):
    """Run a call without a transaction and without touching the state: what a
    node answers to a read-only query. The caller says in which block the call is
    imagined (height, timestamp, epoch): the three must describe the same block.
    Every read comes from the last final block (committed view), so the answer
    does not depend on a proposal the node happens to be executing at that moment.
    Returns the machine Result and the logs; the gas of the Result is execution gas
    only, a transaction adds intrinsic_gas(data, False) on top of it. `token` and
    `token_value` imagine tokens joined to the call (rule CALL_TOKENS): the call
    fails, as the transaction would be refused, if `sender` does not hold them.
    `nft` and `nft_number` imagine a piece joined to it (rule CONTRACT_NFTS)."""
    host = StateHost(state, height, timestamp_ms, sender, epoch, committed=True)
    r = Machine(host).call(Message(sender, to, value, data, min(gas, MAX_TX_GAS),
                                   token=token, token_value=token_value,
                                   nft=nft, nft_number=nft_number))
    return r, list(host.logs)


assert ZERO_ADDR == bytes(32)
