"""REGAM Smart Virtual Machine (RSVM), version 0: the reference implementation.

The machine that runs smart contracts on REGAM Blockchain. This Python version
fixes the design (instruction set, gas, storage, the rules of a call) and serves
as the oracle of the native runtime to come: both must give the same result on
the same programs.

  opcodes.py     the instruction set and its gas
  machine.py     the interpreter
  host.py        what the machine sees of the chain, with the journal of a call
  contracts.py   deploying and calling as transactions, gas and fees
  assembler.py   text to bytecode, and back
  script.py      REGAM Script, the contract language compiled to bytecode (v0.2)

Post-quantum by design: the chain signs with ML-DSA-65, and PQVERIFY lets a
contract verify such a signature itself (multi-signature wallets, delegated
orders, proofs of consent).

Author: Aziz Mernissi
"""
from .assembler import AsmError, assemble, disassemble, listing
from .contracts import (BLOCK_GAS_LIMIT, GAS_PRICE, MAX_CALLDATA, MAX_CODE, MAX_DEPLOYABLE_CODE_V0,
                        MAX_OUTPUT, MAX_TX_GAS, ContractError, Receipt, check_deploy_gas,
                        deploy_payload, fee_for_gas, gas_limit_of, intrinsic_gas, parse_deploy,
                        receipts_root, simulate)
from .errors import Revert, VMError
from .host import Log, MemoryHost, StateHost, code_key, contract_address, storage_key
from .machine import Machine, Message, Result, to_bytes32, to_word
from .opcodes import GAS_SCHEDULE, GAS_SCHEDULE_CALL_TOKENS, GAS_SCHEDULE_CONTRACT_NFTS

VERSION = "0.2"

__all__ = [
    "AsmError", "assemble", "disassemble", "listing",
    "BLOCK_GAS_LIMIT", "GAS_PRICE", "MAX_CALLDATA", "MAX_CODE", "MAX_DEPLOYABLE_CODE_V0",
    "MAX_OUTPUT", "MAX_TX_GAS", "ContractError", "Receipt", "check_deploy_gas", "deploy_payload",
    "fee_for_gas", "gas_limit_of", "intrinsic_gas", "parse_deploy", "receipts_root", "simulate", "Revert", "VMError", "Log", "MemoryHost", "StateHost", "code_key",
    "contract_address", "storage_key", "Machine", "Message", "Result", "to_bytes32", "to_word",
    "VERSION", "GAS_SCHEDULE", "GAS_SCHEDULE_CALL_TOKENS", "GAS_SCHEDULE_CONTRACT_NFTS",
]
