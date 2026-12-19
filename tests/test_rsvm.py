"""REGAM Smart Virtual Machine, version 0 (regam/rsvm/): the machine alone, then
contracts as transactions of the chain, then a real local network.
Decided 11 December 2026: a VM of REGAM's own, post-quantum (PQVERIFY), with gas,
stack and storage, never on the mainnet before a long test-network phase.
Author: Aziz Mernissi"""
import json

import pytest

from regam import UNIT, Blockchain, KeyPair, transfer
from regam.chain import BlockError
from regam.config import epoch_of
from regam.crypto import ZERO_ADDR, format_address, h
from regam.executor import schedule_waves
from regam.mempool import MempoolError
from regam.rsvm import (BLOCK_GAS_LIMIT, GAS_PRICE, MAX_CALLDATA, MAX_CODE, MAX_DEPLOYABLE_CODE_V0,
                        MAX_OUTPUT, MAX_TX_GAS, AsmError, ContractError, Machine, MemoryHost,
                        Message, assemble, contract_address, deploy_payload, disassemble,
                        fee_for_gas, gas_limit_of, intrinsic_gas, receipts_root, simulate,
                        storage_key, to_bytes32, to_word)
from regam.rsvm import opcodes as op
from regam.rsvm.host import code_key
from regam.rsvm.machine import MAX_CALL_DEPTH, MAX_STACK
from regam.state import apply_tx
from regam.tokens import balance_of, token_id
from regam.transaction import (CONTRACT_CALL, CONTRACT_DEPLOY, Transaction, TxError,
                               contract_call, contract_deploy, token_create, token_transfer)
from regam.upgrades import (ACTIVATIONS, CONTRACT_RECEIPTS, CONTRACTS, NEVER, TOKENS,
                            activation_heights)

from test_regam import CID, FEE, P, funded_state, make_net

PROPOSER = b"\x50" * 32
MAINNET = "0568fed9d5d2378f056064cd9a5ba1a59536f775bf0b273016557c9d8ff16bcd"
A, B, C = b"\xa1" * 32, b"\xb2" * 32, b"\xc3" * 32
WORD0 = bytes(32)

# A counter: slot 0 goes up by one and is returned.
COUNTER = """
    PUSH 0
    SLOAD
    PUSH 1
    ADD
    PUSH 0
    SSTORE
    PUSH 0
    SLOAD
    PUSH 0
    MSTORE
    PUSH 32
    PUSH 0
    RETURN
"""


def run(src: str, data: bytes = b"", gas: int = 1_000_000, value: int = 0, host=None,
        contract: bytes = A, caller: bytes = B):
    """Run assembly against a sandbox; returns (result, host)."""
    host = host or MemoryHost()
    host.set_code(contract, assemble(src))
    host.fund(caller, value)
    host.flush()
    r = Machine(host).call(Message(caller, contract, value, data, gas))
    return r, host


def word(r) -> int:
    assert r.success, r
    return to_word(r.output)


def ret(expr: str) -> str:
    """Assembly that computes `expr` (pushes one word) and returns it."""
    return expr + "\n PUSH 0\n MSTORE\n PUSH 32\n PUSH 0\n RETURN\n"


def _apply(st, tx, height=1):
    """Apply as a block would (the proposer gets its part of the fee); returns the
    receipt of a contract transaction, None for any other kind."""
    n = len(st.receipts_rsvm)
    owed = apply_tx(st, tx, P.base_fee, height)
    st.mut(PROPOSER).balance += owed
    assert st.check_supply()
    return st.receipts_rsvm[-1] if len(st.receipts_rsvm) > n else None


# ================================================================== the machine
def test_arithmetique_sur_256_bits_non_signee():
    m = (1 << 256) - 1
    assert word(run(ret("PUSH 2\n PUSH 3\n ADD"))[0]) == 5
    assert word(run(ret(f"PUSH 1\n PUSH {m}\n ADD"))[0]) == 0           # wraps
    assert word(run(ret("PUSH 1\n PUSH 0\n SUB"))[0]) == m              # 0 - 1 wraps
    assert word(run(ret("PUSH 3\n PUSH 7\n SUB"))[0]) == 4              # top - next
    assert word(run(ret("PUSH 3\n PUSH 7\n DIV"))[0]) == 2
    assert word(run(ret("PUSH 0\n PUSH 7\n DIV"))[0]) == 0              # by zero: 0, no halt
    assert word(run(ret("PUSH 0\n PUSH 7\n MOD"))[0]) == 0
    assert word(run(ret("PUSH 10\n PUSH 2\n EXP"))[0]) == 1024
    assert word(run(ret("PUSH 256\n PUSH 2\n EXP"))[0]) == 0            # mod 2**256
    assert word(run(ret("PUSH 7\n PUSH 5\n PUSH 4\n ADDMOD"))[0]) == 2
    assert word(run(ret("PUSH 7\n PUSH 5\n PUSH 4\n MULMOD"))[0]) == 6
    assert word(run(ret("PUSH 5\n PUSH 3\n LT"))[0]) == 1               # 3 < 5
    assert word(run(ret("PUSH 5\n PUSH 3\n GT"))[0]) == 0
    assert word(run(ret("PUSH 5\n PUSH 5\n EQ"))[0]) == 1
    assert word(run(ret("PUSH 0\n ISZERO"))[0]) == 1
    assert word(run(ret("PUSH 12\n PUSH 10\n AND"))[0]) == 8
    assert word(run(ret("PUSH 12\n PUSH 10\n OR"))[0]) == 14
    assert word(run(ret("PUSH 12\n PUSH 10\n XOR"))[0]) == 6
    assert word(run(ret("PUSH 0\n NOT"))[0]) == m
    assert word(run(ret("PUSH 1\n PUSH 4\n SHL"))[0]) == 16             # value << shift
    assert word(run(ret("PUSH 16\n PUSH 4\n SHR"))[0]) == 1
    assert word(run(ret("PUSH 1\n PUSH 256\n SHL"))[0]) == 0
    assert word(run(ret("PUSH 0xff00\n PUSH 30\n BYTE"))[0]) == 0xff    # byte 30 from the left
    assert word(run(ret("PUSH 0xff00\n PUSH 40\n BYTE"))[0]) == 0


def test_pile_dup_swap_et_limites():
    assert word(run(ret("PUSH 1\n PUSH 2\n DUP2"))[0]) == 1
    assert word(run(ret("PUSH 1\n PUSH 2\n SWAP1\n POP"))[0]) == 2
    r, _ = run("ADD")                                           # nothing to add
    assert not r.success and r.error == "StackUnderflow" and r.gas_left == 0
    r, _ = run("PUSH 1\n" * (MAX_STACK + 1))
    assert not r.success and r.error == "StackOverflow"
    r, _ = run("PUSH 1\n" * MAX_STACK + "STOP")
    assert r.success


def test_un_saut_ne_tombe_que_sur_un_jumpdest():
    src = """
        PUSH @fin
        JUMP
        PUSH 7          ; skipped
    fin:
        PUSH 42
    """
    assert word(run(ret(src))[0]) == 42
    # The byte 0x5B inside a PUSH immediate is data, not a JUMPDEST.
    code = assemble("PUSH 4\n JUMP\n PUSH2 0x5b5b\n STOP")
    assert code[4] == op.JUMPDEST                     # the byte is there, but inside PUSH2
    host = MemoryHost()
    host.set_code(A, code)
    host.flush()
    r = Machine(host).call(Message(B, A, 0, b"", 100_000))
    assert not r.success and r.error == "BadJump"
    # JUMPI pops the destination, then the condition: not taken means not checked.
    assert run("PUSH 0\n PUSH 99\n JUMPI\n STOP")[0].success
    assert run("PUSH 1\n PUSH 99\n JUMPI\n STOP")[0].error == "BadJump"


def test_un_opcode_inconnu_consomme_tout_le_gas():
    host = MemoryHost()
    host.set_code(A, bytes([0xFE]))
    host.flush()
    r = Machine(host).call(Message(B, A, 0, b"", 5_000))
    assert not r.success and r.error == "InvalidOpcode" and r.gas_left == 0


def test_le_gas_est_compte_et_le_manque_de_gas_ne_laisse_rien():
    r, host = run(COUNTER, gas=100_000)
    # 9 cheap instructions, 2 SLOAD, the first write of a slot (20 000), 1 memory word
    first = 9 * op.GAS_VERYLOW + 2 * op.GAS_SLOAD + op.GAS_SSTORE_SET + 3
    assert first == 20_619 and 100_000 - r.gas_left == first and word(r) == 1
    r2 = Machine(host).call(Message(B, A, 0, b"", 100_000))
    assert 100_000 - r2.gas_left == first - op.GAS_SSTORE_SET + op.GAS_SSTORE_RESET == 5_619
    assert word(r2) == 2                                                # an update: 5 000
    r3 = Machine(host).call(Message(B, A, 0, b"", 5_000))              # not enough
    assert not r3.success and r3.error == "OutOfGas" and r3.gas_left == 0
    assert to_word(host.sload(A, WORD0)) == 2                          # nothing of it kept


def test_revert_annule_tout_et_rend_le_gas_restant():
    src = """
        PUSH 7
        PUSH 0
        SSTORE
        PUSH 0
        PUSH 0
        LOG0
        PUSH 2
        PUSH 0
        MSTORE8
        PUSH 1
        PUSH 0
        REVERT
    """
    r, host = run(src, gas=50_000)
    assert not r.success and r.error == "reverted" and r.output == b"\x02"
    assert r.gas_left > 0 and r.gas_left < 50_000 - 20_000             # paid for what ran
    assert host.sload(A, WORD0) == WORD0 and host.logs == []            # the write and the log are gone


def test_la_memoire_se_paie_et_ne_depasse_pas_la_limite():
    cheap, _ = run("PUSH 0\n PUSH 0\n MSTORE\n STOP", gas=100_000)
    wide, _ = run("PUSH 0\n PUSH 32000\n MSTORE\n STOP", gas=100_000)
    assert cheap.gas_left > wide.gas_left                               # the growth was charged
    far, _ = run(f"PUSH 0\n PUSH {1 << 200}\n MSTORE\n STOP", gas=100_000)
    assert not far.success and far.error in ("InvalidMemoryAccess", "OutOfGas")
    # MLOAD beyond what was written reads zeros, and pays the growth
    assert word(run(ret("PUSH 5000\n MLOAD"))[0]) == 0


def test_sstore_prix_selon_le_changement_et_suppression_a_zero():
    host = MemoryHost()
    host.set_code(A, assemble("""
        PUSH 0
        CALLDATALOAD
        PUSH 1
        SSTORE
        STOP
    """))
    host.flush()
    m = Machine(host)
    gas = lambda v: 100_000 - m.call(Message(B, A, 0, to_bytes32(v), 100_000)).gas_left  # noqa: E731
    base = 3 * op.GAS_VERYLOW                                           # PUSH, CALLDATALOAD, PUSH
    assert gas(5) == base + op.GAS_SSTORE_SET                           # zero -> value
    assert gas(5) == base + op.GAS_SLOAD                                # same value: a read's price
    assert gas(6) == base + op.GAS_SSTORE_RESET                         # value -> other value
    assert gas(0) == base + op.GAS_SSTORE_RESET                         # value -> zero
    assert host.sload(A, to_bytes32(1)) == WORD0


def test_sstore_a_zero_efface_une_case_deja_persistee():
    """Writing zero removes the record from the state, not only from the overlay."""
    host = MemoryHost()
    key = storage_key(A, WORD0)
    host.sstore(A, WORD0, to_bytes32(7))
    host.flush()
    assert host.records[key] == to_bytes32(7)                          # persisted
    r, _ = run("PUSH 0\n PUSH 0\n SSTORE\n STOP", host=host)
    assert r.success and host.sload(A, WORD0) == WORD0
    assert host.records[key] == to_bytes32(7)                          # not flushed yet
    host.flush()
    assert key not in host.records                                      # gone from the state


def test_calldata_code_et_environnement():
    data = bytes(range(1, 41))
    r, _ = run(ret("PUSH 0\n CALLDATALOAD"), data=data)
    assert r.output == data[:32]
    assert word(run(ret("PUSH 36\n CALLDATALOAD"), data=data)[0]) == to_word(data[36:40] + bytes(28))
    assert word(run(ret("PUSH 1000\n CALLDATALOAD"), data=data)[0]) == 0
    assert word(run(ret("CALLDATASIZE"), data=data)[0]) == 40
    r, _ = run("PUSH 8\n PUSH 36\n PUSH 0\n CALLDATACOPY\n PUSH 8\n PUSH 0\n RETURN", data=data)
    assert r.output == data[36:40] + bytes(4)                           # zero-padded past the end
    assert word(run(ret("CODESIZE"))[0]) == len(assemble(ret("CODESIZE")))
    r, _ = run("PUSH 2\n PUSH 0\n PUSH 0\n CODECOPY\n PUSH 2\n PUSH 0\n RETURN")
    assert r.output == bytes([op.PUSH1, 2])
    assert word(run(ret("ADDRESS"))[0]) == to_word(A)
    assert word(run(ret("CALLER"))[0]) == to_word(B)
    assert word(run(ret("CALLVALUE"), value=77)[0]) == 77
    host = MemoryHost(chain_id=7342, height=12_345, timestamp_ms=1_700_000_000_000, epoch=6,
                      origin=C)
    assert word(run(ret("CHAINID"), host=host)[0]) == 7342
    assert word(run(ret("HEIGHT"), host=host)[0]) == 12_345
    assert word(run(ret("TIMESTAMP"), host=host)[0]) == 1_700_000_000_000
    assert word(run(ret("EPOCH"), host=host)[0]) == 6
    assert word(run(ret("ORIGIN"), host=host)[0]) == to_word(C)
    assert word(run(ret("SELFBALANCE"), value=5)[0]) == 5              # the value arrived first
    assert word(run(ret(f"PUSH {to_word(B)}\n BALANCE"), value=5)[0]) == 0
    assert word(run(ret("GAS"), gas=10_000)[0]) == 10_000 - op.GAS_BASE


def test_hash_est_blake2b_256():
    import hashlib
    r, _ = run(ret("PUSH 0x616263\n PUSH 0\n MSTORE\n PUSH 3\n PUSH 29\n HASH"))
    assert r.output == hashlib.blake2b(b"abc", digest_size=32).digest()


def test_les_evenements_sont_journalises_avec_leurs_sujets():
    src = """
        PUSH 0xabcd
        PUSH 0
        MSTORE
        PUSH 7           ; topic 2
        PUSH 9           ; topic 1
        PUSH 2           ; size
        PUSH 30          ; offset
        LOG2
        STOP
    """
    r, host = run(src)
    assert r.success and len(host.logs) == 1
    lg = host.logs[0]
    assert lg.address == A and lg.topics == (to_bytes32(9), to_bytes32(7)) and lg.data == b"\xab\xcd"


# ------------------------------------------------------------------ calls, money
def test_appel_entre_contrats_avec_valeur_et_donnees_de_retour():
    host = MemoryHost()
    host.set_code(B, assemble(COUNTER))               # B is the counter
    caller = f"""
        PUSH 0            ; out size
        PUSH 0            ; out offset
        PUSH 0            ; in size
        PUSH 0            ; in offset
        PUSH 5            ; value
        PUSH {to_word(B)}
        PUSH 50000        ; gas
        CALL
        PUSH 0
        MSTORE            ; success flag at 0
        PUSH 32
        PUSH 0
        PUSH 32
        RETURNDATACOPY    ; the counter's answer at 32
        PUSH 64
        PUSH 0
        RETURN
    """
    host.set_code(A, assemble(caller))
    host.fund(A, 10)
    host.flush()
    r = Machine(host).call(Message(C, A, 0, b"", 200_000))
    assert r.success and to_word(r.output[:32]) == 1 and to_word(r.output[32:]) == 1
    assert host.balance(B) == 5 and host.balance(A) == 5
    assert word(run(ret("RETURNDATASIZE"))[0]) == 0


def test_call_transmet_tout_sauf_un_soixante_quatrieme_et_rend_le_reste():
    """The gas a CALL forwards is min(asked, g - g // 64) with g the gas left after
    the CALL's own price: the formula of this test is the normative one."""
    host = MemoryHost()
    host.set_code(B, assemble(ret("GAS")))                              # B answers its gas
    src = f"""
        PUSH 32
        PUSH 0
        PUSH 0
        PUSH 0
        PUSH 0
        PUSH {to_word(B)}
        PUSH 10000
        CALL
        POP
        PUSH 32
        PUSH 0
        RETURN
    """
    r, _ = run(src, gas=10_000, host=host)
    g = 10_000 - 7 * op.GAS_VERYLOW - op.GAS_CALL - 3                   # 7 PUSH, CALL, 1 memory word
    assert g == 9_129 and g - g // 64 == 8_987                          # not floor(63 g / 64) = 8 986
    assert word(r) == g - g // 64 - op.GAS_BASE                         # GAS's own price, in the callee
    callee = op.GAS_BASE + 4 * op.GAS_VERYLOW + 3                       # GAS, PUSH MSTORE PUSH PUSH, memory
    after = op.GAS_BASE + 2 * op.GAS_VERYLOW                            # POP PUSH PUSH
    assert r.gas_left == g - callee - after


def test_appeler_une_adresse_sans_code_paie_simplement():
    src = f"""
        PUSH 0
        PUSH 0
        PUSH 0
        PUSH 0
        PUSH 4
        PUSH {to_word(C)}
        PUSH 0
        CALL
    """
    host = MemoryHost()
    host.fund(A, 10)
    r, host = run(ret(src), host=host)
    assert word(r) == 1 and host.balance(C) == 4 and host.balance(A) == 6
    host2 = MemoryHost()                              # A has nothing: the call fails, nothing moves
    r, host2 = run(ret(src), host=host2)
    assert word(r) == 0 and host2.balance(C) == 0


def test_la_reentree_est_refusee_par_construction():
    """A calls B; B calls A back while A is still running: the call answers 0 and
    nothing of it happens, so a withdraw-before-update bug cannot be exploited."""
    host = MemoryHost()
    host.set_code(B, assemble(ret(f"""
        PUSH 0
        PUSH 0
        PUSH 0
        PUSH 0
        PUSH 0
        PUSH {to_word(A)}
        PUSH 30000
        CALL               ; back into A: refused
    """)))
    host.set_code(A, assemble(f"""
        PUSH 1
        PUSH 0
        SSTORE             ; A marks that it ran
        PUSH 32
        PUSH 0
        PUSH 0
        PUSH 0
        PUSH 0
        PUSH {to_word(B)}
        PUSH 60000
        CALL
        POP
        PUSH 32
        PUSH 0
        RETURN             ; B's answer: 0
    """))
    host.flush()
    r = Machine(host).call(Message(C, A, 0, b"", 200_000))
    assert r.success and to_word(r.output) == 0
    assert to_word(host.sload(A, WORD0)) == 1                           # A ran exactly once


def test_transfer_paie_sans_executer_de_code_et_refuse_le_zero():
    host = MemoryHost()
    host.set_code(B, assemble("PUSH 1\n PUSH 0\n SSTORE\n STOP"))      # B would write if run
    host.fund(A, 10)
    r, host = run(ret(f"PUSH 4\n PUSH {to_word(B)}\n TRANSFER"), host=host)
    assert word(r) == 1 and host.balance(B) == 4 and host.sload(B, WORD0) == WORD0
    r, host = run(ret(f"PUSH 40\n PUSH {to_word(B)}\n TRANSFER"), host=host)
    assert word(r) == 0 and host.balance(B) == 4                        # too much: nothing moves
    assert word(run(ret("PUSH 1\n PUSH 0\n TRANSFER"), host=host)[0]) == 0


def test_la_profondeur_d_appel_est_bornee():
    host = MemoryHost()
    host.set_code(A, assemble("STOP"))
    host.flush()
    assert Machine(host).call(Message(B, A, 0, b"", 1000, depth=MAX_CALL_DEPTH)).success
    r = Machine(host).call(Message(B, A, 0, b"", 1000, depth=MAX_CALL_DEPTH + 1))
    assert not r.success and r.error == "call depth exceeded"
    # From inside a frame at the limit, CALL answers 0 instead of halting.
    host.set_code(A, assemble(ret(f"PUSH 0\n PUSH 0\n PUSH 0\n PUSH 0\n PUSH 0\n PUSH {to_word(C)}\n PUSH 0\n CALL")))
    host.flush()
    r = Machine(host).call(Message(B, A, 0, b"", 100_000, depth=MAX_CALL_DEPTH))
    assert word(r) == 0


# ------------------------------------------------------------- post-quantum
def test_pqverify_verifie_une_vraie_signature_ml_dsa_65():
    kp = KeyPair.generate()
    message = b"ordre de paiement 42"
    sig = kp.sign(message)
    data = kp.public + message + sig
    src = f"""
        PUSH {len(data)}
        PUSH 0
        PUSH 0
        CALLDATACOPY
        PUSH {len(sig)}
        PUSH {len(kp.public) + len(message)}
        PUSH {len(message)}
        PUSH {len(kp.public)}
        PUSH {len(kp.public)}
        PUSH 0
        PQVERIFY
    """
    r, _ = run(ret(src), data=data, gas=200_000)
    assert word(r) == 1 and 200_000 - r.gas_left > op.GAS_PQVERIFY
    bad = kp.public + b"ordre de paiement 43" + sig
    assert word(run(ret(src), data=bad, gas=200_000)[0]) == 0
    other = KeyPair.generate().public + message + sig
    assert word(run(ret(src), data=other, gas=200_000)[0]) == 0
    # Too little gas for a verification: the frame halts, nothing is verified.
    r, _ = run(ret(src), data=data, gas=op.GAS_PQVERIFY)
    assert not r.success and r.error == "OutOfGas"


def test_pqverify_dans_une_vraie_transaction():
    """A key (1 953 bytes) plus a signature (3 309) exceed the call data limit: the
    realistic layout keeps the public key in the contract's code and sends the
    message and the signature as call data."""
    alice = KeyPair.generate()
    st = funded_state((alice, 10 * UNIT))
    msg = b"ordre de paiement 42"
    sig = alice.sign(msg)
    n = len(alice.public)
    src = f"""
        PUSH {n}
        PUSH {n}
        CODESIZE
        SUB
        PUSH 0
        CODECOPY            ; memory[0:n] = the public key, stored after the code
        CALLDATASIZE
        PUSH 0
        PUSH {n}
        CALLDATACOPY        ; memory[n:] = message | signature
        PUSH {len(sig)}
        PUSH {n + len(msg)}
        PUSH {len(msg)}
        PUSH {n}
        PUSH {n}
        PUSH 0
        PQVERIFY
    """
    code = assemble(ret(src)) + alice.public
    assert len(code) <= MAX_DEPLOYABLE_CODE_V0
    dep = contract_deploy(alice, code, 0, P.base_fee, CID, gas=600_000)
    dep.check_static(P, contracts=True)
    addr = _apply(st, dep).contract
    assert len(msg + sig) <= MAX_CALLDATA
    tx = contract_call(alice, addr, msg + sig, 1, P.base_fee, CID, gas=200_000)
    tx.check_static(P, contracts=True)
    rec = _apply(st, tx)
    assert rec.success and to_word(rec.output) == 1
    bad = contract_call(alice, addr, b"ordre de paiement 43" + sig, 2, P.base_fee, CID, gas=200_000)
    assert to_word(_apply(st, bad).output) == 0


# -------------------------------------------------------------- determinism
def test_deux_machines_donnent_le_meme_resultat():
    kp = KeyPair.generate()
    src = COUNTER + "\n"
    outs = []
    for _ in range(2):
        r, host = run(src, gas=100_000, caller=kp.address)
        r2 = Machine(host).call(Message(kp.address, A, 0, b"", 100_000))
        outs.append((r.output, r.gas_left, r2.output, r2.gas_left, sorted(host.records.items())))
    assert outs[0] == outs[1]


def test_vecteurs_de_reference_de_la_machine():
    """Fixed programs, fixed answers: the oracle for another implementation. A
    change of any of these numbers is a change of consensus and must be meant."""
    vectors = []
    for src, data in (
        (COUNTER, b""),
        (ret("PUSH 3\n PUSH 10\n EXP\n PUSH 7\n PUSH 5\n MULMOD"), b""),
        (ret("PUSH 0\n CALLDATALOAD\n PUSH 1\n SHL\n PUSH 0\n MSTORE\n PUSH 32\n PUSH 0\n HASH"), bytes(range(32))),
        ("PUSH 0xabcd\n PUSH 0\n MSTORE\n PUSH 5\n PUSH 2\n PUSH 30\n LOG1\n PUSH 0\n PUSH 0\n REVERT", b""),
    ):
        host = MemoryHost(chain_id=7342, height=100, timestamp_ms=1_700_000_000_000, epoch=3, origin=C)
        host.set_code(A, assemble(src))
        host.fund(B, 1000)
        host.flush()
        r = Machine(host).call(Message(B, A, 5, data, 100_000))
        host.flush()
        records = b"".join(k + (v or b"") for k, v in sorted(host.records.items()))
        vectors.append((r.success, r.gas_left, r.output.hex(), h(b"regam/rsvm-vec", records).hex()))
    assert vectors == [
        (True, 79_381, "00" * 31 + "01", "7a2754bb02d969d34abde2e0f33eed48e93f95095548658171fe5125196a3226"),
        (True, 99_611, "00" * 31 + "23", "661dd8a8acdeed2bc1ddcf173234fdc35a9d965f492fbdf217110f34875ddf86"),
        (True, 99_673, "4c1dba6e3583ce5764ea09843116e8bc71392dc2c22e7664a04ef7ac8ac3bb95", "1c8a798af81a1004b50d5951327b24735ed5af6512f595913a06650ecb6a7120"),
        (False, 99_039, "", "d4f70051ac0023fe7b6aa8b4da9193c67a4aceb5093fb57973c464106433ed80"),
    ]


def test_vecteur_de_reference_de_la_chaine():
    """Deterministic keys, a deployment and two calls: the state root is fixed.
    Another implementation of the RSVM must reach this exact root."""
    alice = KeyPair.from_seed(bytes(range(32)))
    st = funded_state((alice, 1_000 * UNIT))
    st.begin_block(7, ZERO_ADDR, 1_700_000_000_000)
    _apply(st, contract_deploy(alice, assemble(COUNTER), 0, P.base_fee, CID, gas=200_000), 7)
    addr = contract_address(alice.address, 0)
    _apply(st, contract_call(alice, addr, b"", 1, P.base_fee, CID, gas=100_000, amount=UNIT), 7)
    rec = _apply(st, contract_call(alice, addr, b"\x01\x02", 2, P.base_fee, CID, gas=100_000), 7)
    assert [r.gas_used for r in st.receipts_rsvm] == [57_512, 41_619, 26_651]
    assert rec.encode().hex() == "5c3d5934b264f9a6fcf9ff73eb5e8e13f6a37c2339326631a1b9f8351550b8ec01000000000000681b1f3dc547bbbdc4b55a481334238e74b446a86a85cdc5fddb00fa3b05d3bba02300000020000000000000000000000000000000000000000000000000000000000000000000000000"
    assert receipts_root(st.receipts_rsvm).hex() == "d34f8d01b5dd204c79dad4793cd68210cc28cc6e20159ae252fcb1e1b856aa83"
    assert st.root().hex() == "0abda4ad90cfdbad481f2a97bbbe06819b13c331895fba8adb9e956c02dcb03b"


def test_le_recu_a_une_forme_canonique_et_signale_la_troncature():
    alice = KeyPair.generate()
    st = funded_state((alice, 100 * UNIT))
    big = MAX_OUTPUT + 100
    code = assemble(f"PUSH 1\n PUSH 0\n MSTORE8\n PUSH {big}\n PUSH 0\n RETURN")
    _apply(st, contract_deploy(alice, code, 0, P.base_fee, CID, gas=200_000))
    rec = _apply(st, contract_call(alice, contract_address(alice.address, 0), b"", 1, P.base_fee, CID, gas=100_000))
    assert rec.success and len(rec.output) == MAX_OUTPUT and rec.output_size == big
    j = rec.to_json()
    assert j["output_truncated"] is True and j["output_size"] == big and len(j["output"]) == 2 * MAX_OUTPUT
    import hashlib
    assert rec.output_hash == hashlib.blake2b(b"\x01" + bytes(big - 1), digest_size=32).digest()
    assert rec.encode() == rec.encode() and rec.hash() != st.receipts_rsvm[0].hash()
    assert receipts_root(st.receipts_rsvm) == receipts_root(list(st.receipts_rsvm))
    assert receipts_root([]) == receipts_root([])


def test_un_deploiement_impayable_est_refuse_avant_signature():
    alice = KeyPair.generate()
    ok = b"\x00" * MAX_DEPLOYABLE_CODE_V0
    tx = contract_deploy(alice, ok, 0, P.base_fee, CID, gas=MAX_TX_GAS)
    tx.check_static(P, contracts=True)
    assert intrinsic_gas(tx.payload, True, len(ok)) == MAX_TX_GAS
    with pytest.raises(ContractError, match="may use at most"):
        contract_deploy(alice, ok + b"\x00", 0, P.base_fee, CID, gas=MAX_TX_GAS)
    odd = Transaction(CID, CONTRACT_DEPLOY, alice.public, 0, ZERO_ADDR, 0, fee_for_gas(P.base_fee, MAX_TX_GAS),
                      0, deploy_payload(b"", ok + b"\x00")).sign(alice)
    with pytest.raises(TxError, match="may use at most"):
        odd.check_static(P, contracts=True)


def test_la_simulation_prend_le_contexte_du_bloc_demande():
    alice = KeyPair.generate()
    st = funded_state((alice, 100 * UNIT))
    code = assemble(ret("EPOCH\n PUSH 32\n SHL\n HEIGHT\n OR"))
    _apply(st, contract_deploy(alice, code, 0, P.base_fee, CID, gas=200_000))
    addr = contract_address(alice.address, 0)
    r, _ = simulate(st, alice.address, addr, b"", 0, 50_000, 1_800, 0, epoch=1)
    assert to_word(r.output) == (1 << 32) | 1_800
    r, _ = simulate(st, alice.address, addr, b"", 0, 50_000, 1_800, 0)      # default: the state's epoch
    assert to_word(r.output) == (st.epoch << 32) | 1_800


# ---------------------------------------------------------------- assembler
def test_assembleur_etiquettes_tailles_et_erreurs():
    code = assemble("PUSH 0\n PUSH 255\n PUSH 256\n PUSH 0x1234567890\n PUSH3 1\n DB 0xdead")
    assert code == bytes([0x60, 0, 0x60, 255, 0x61, 1, 0, 0x64, 0x12, 0x34, 0x56, 0x78, 0x90,
                          0x62, 0, 0, 1, 0xde, 0xad])
    names = [n for _, n, _ in disassemble(code)]
    assert names[:5] == ["PUSH1", "PUSH1", "PUSH2", "PUSH5", "PUSH3"]
    with pytest.raises(AsmError, match="unknown instruction"):
        assemble("FLY")
    with pytest.raises(AsmError, match="unknown label"):
        assemble("PUSH @nulle_part")
    with pytest.raises(AsmError, match="does not fit"):
        assemble("PUSH1 300")
    with pytest.raises(AsmError, match="duplicate"):
        assemble("a:\n a:")
    with pytest.raises(AsmError, match="takes no operand"):
        assemble("ADD 1")


# ============================================================ as transactions
def test_le_mainnet_a_la_regle_au_bloc_1_247_401_une_nouvelle_chaine_des_le_debut():
    heights = activation_heights(bytes.fromhex(MAINNET))
    assert heights[CONTRACTS] == 1_247_401 and ACTIVATIONS[MAINNET][CONTRACTS] == 1_247_401   # 0.9.3.2
    assert heights[TOKENS] == 300_601 and heights["mandate_lock"] == 205_201   # untouched
    assert activation_heights(b"\x01" * 32)[CONTRACTS] == 0


def test_sans_la_regle_un_contrat_est_une_transaction_inconnue():
    alice = KeyPair.generate()
    st = funded_state((alice, 100 * UNIT))
    st.activations = {CONTRACTS: 100}
    tx = contract_deploy(alice, assemble(COUNTER), 0, P.base_fee, CID, gas=100_000)
    with pytest.raises(TxError, match="unknown transaction kind"):
        tx.check_static(P)
    with pytest.raises(TxError, match="unknown transaction kind"):
        tx.check_static(P, tokens=True)
    with pytest.raises(TxError, match="unknown transaction kind"):
        apply_tx(st, tx, P.base_fee, 99)
    tx.check_static(P, contracts=True)
    assert not st.receipts_rsvm
    _apply(st, tx, 100)
    assert st.receipts_rsvm[0].success


def test_deployer_puis_appeler_un_compteur_et_payer_le_gas_utilise():
    alice = KeyPair.generate()
    st = funded_state((alice, 100 * UNIT))
    st.begin_block(1, ZERO_ADDR, 1_700_000_000_000)
    tx = contract_deploy(alice, assemble(COUNTER), 0, P.base_fee, CID, gas=200_000)
    assert tx.kind == CONTRACT_DEPLOY and tx.fee == P.base_fee + 200_000 * GAS_PRICE
    assert gas_limit_of(tx.fee, P.base_fee) == 200_000
    before = st.get(alice.address).balance
    rec = _apply(st, tx)
    addr = contract_address(alice.address, 0)
    assert rec.success and rec.contract == addr and rec.error == ""
    assert rec.gas_used == intrinsic_gas(tx.payload, True, len(assemble(COUNTER)))  # no init code ran
    assert before - st.get(alice.address).balance == P.base_fee + rec.gas_used * GAS_PRICE
    assert st.record(code_key(addr)) == assemble(COUNTER)
    assert st.get(alice.address).nonce == 1
    for i in (1, 2, 3):
        call = contract_call(alice, addr, b"", i, P.base_fee, CID, gas=100_000, amount=UNIT if i == 1 else 0)
        rec = _apply(st, call)
        assert rec.success and to_word(rec.output) == i and rec.contract is None
        assert rec.gas_used < 100_000                     # the rest of the gas was not charged
    assert to_word(st.record(storage_key(addr, WORD0))) == 3
    assert st.get(addr).balance == UNIT                   # the amount of the first call
    assert st.block_gas_used == sum(r.gas_used for r in st.receipts_rsvm)
    # Reading without a transaction changes nothing.
    r, logs = simulate(st, alice.address, addr, b"", 0, 100_000, 2, 0)
    assert r.success and to_word(r.output) == 4 and logs == []
    assert to_word(st.record(storage_key(addr, WORD0))) == 3


def test_le_code_d_init_lit_ses_arguments_et_un_init_qui_echoue_ne_laisse_rien():
    alice = KeyPair.generate()
    st = funded_state((alice, 100 * UNIT))
    init = assemble("PUSH 0\n CALLDATALOAD\n PUSH 7\n SSTORE\n STOP")     # slot 7 = first argument
    runtime = assemble(ret("PUSH 7\n SLOAD"))
    tx = contract_deploy(alice, runtime, 0, P.base_fee, CID, gas=200_000, init=init,
                         args=to_bytes32(123_456), amount=3 * UNIT)
    rec = _apply(st, tx)
    addr = contract_address(alice.address, 0)
    assert rec.success and to_word(st.record(storage_key(addr, to_bytes32(7)))) == 123_456
    assert st.get(addr).balance == 3 * UNIT
    rec = _apply(st, contract_call(alice, addr, b"", 1, P.base_fee, CID, gas=50_000))
    assert to_word(rec.output) == 123_456
    # An init that reverts: the transaction is included and paid, no contract exists.
    bad = assemble("PUSH 0\n PUSH 0\n REVERT")
    tx = contract_deploy(alice, runtime, 2, P.base_fee, CID, gas=200_000, init=bad, amount=UNIT)
    before = st.get(alice.address).balance
    rec = _apply(st, tx)
    addr2 = contract_address(alice.address, 2)
    assert not rec.success and rec.error == "reverted" and rec.contract is None
    assert st.record(code_key(addr2)) is None and st.get(addr2).balance == 0
    assert st.get(alice.address).nonce == 3
    assert before - st.get(alice.address).balance == P.base_fee + rec.gas_used * GAS_PRICE
    assert 0 < rec.gas_used < 200_000


def test_un_appel_qui_echoue_est_inclus_et_paye_son_gas():
    alice = KeyPair.generate()
    st = funded_state((alice, 100 * UNIT))
    runtime = assemble("PUSH 1\n PUSH 0\n SSTORE\n PUSH 0\n PUSH 0\n REVERT")
    _apply(st, contract_deploy(alice, runtime, 0, P.base_fee, CID, gas=200_000))
    addr = contract_address(alice.address, 0)
    before = st.get(alice.address).balance
    rec = _apply(st, contract_call(alice, addr, b"", 1, P.base_fee, CID, gas=100_000, amount=UNIT))
    assert not rec.success and rec.error == "reverted"
    assert st.get(addr).balance == 0                                    # the amount came back
    assert st.record(storage_key(addr, WORD0)) is None
    assert before - st.get(alice.address).balance == P.base_fee + rec.gas_used * GAS_PRICE
    # Out of gas: the whole gas is charged, the state is untouched.
    rec = _apply(st, contract_call(alice, addr, b"", 2, P.base_fee, CID, gas=intrinsic_gas(b"", False) + 10))
    assert not rec.success and rec.error == "OutOfGas"
    assert rec.gas_used == intrinsic_gas(b"", False) + 10


def test_ce_qui_est_refuse_avant_d_executer():
    alice, poor = KeyPair.generate(), KeyPair.generate()
    st = funded_state((alice, 100 * UNIT), (poor, P.base_fee + 1000))
    runtime = assemble(COUNTER)
    _apply(st, contract_deploy(alice, runtime, 0, P.base_fee, CID, gas=200_000))
    addr = contract_address(alice.address, 0)
    root = st.root()
    with pytest.raises(TxError, match="no contract at this address"):
        apply_tx(st, contract_call(alice, C, b"", 1, P.base_fee, CID, gas=100_000), P.base_fee, 1)
    with pytest.raises(TxError, match="does not cover the gas"):
        apply_tx(st, contract_call(alice, addr, b"", 1, P.base_fee, CID, gas=100), P.base_fee, 1)
    with pytest.raises(TxError, match="insufficient balance"):
        apply_tx(st, contract_call(poor, addr, b"", 0, P.base_fee, CID, gas=100_000), P.base_fee, 1)
    with pytest.raises(TxError, match="insufficient balance"):
        apply_tx(st, contract_call(alice, addr, b"", 1, P.base_fee, CID, gas=100_000,
                                   amount=100 * UNIT), P.base_fee, 1)
    with pytest.raises(TxError, match="bad nonce"):
        apply_tx(st, contract_call(alice, addr, b"", 5, P.base_fee, CID, gas=100_000), P.base_fee, 1)
    assert st.root() == root and st.get(alice.address).nonce == 1
    # Static checks: sizes, recipients, kinds.
    with pytest.raises(TxError, match="payload too large"):
        contract_call(alice, addr, b"\0" * (MAX_CALLDATA + 1), 1, P.base_fee, CID, gas=1).check_static(P, contracts=True)
    with pytest.raises(ValueError):
        contract_deploy(alice, b"\0" * (MAX_CODE + 1), 1, P.base_fee, CID, gas=1)
    with pytest.raises(ValueError, match="runtime code"):
        contract_deploy(alice, b"", 1, P.base_fee, CID, gas=1)
    odd = Transaction(CID, CONTRACT_DEPLOY, alice.public, 1, C, 0, FEE, 0, deploy_payload(b"", b"\0")).sign(alice)
    with pytest.raises(TxError, match="takes no recipient"):
        odd.check_static(P, contracts=True)
    odd = Transaction(CID, CONTRACT_CALL, alice.public, 1, ZERO_ADDR, 0, FEE, 0, b"").sign(alice)
    with pytest.raises(TxError, match="names the contract"):
        odd.check_static(P, contracts=True)
    assert gas_limit_of(FEE, FEE) == 0 and gas_limit_of(P.base_fee + 10 ** 12, P.base_fee) == MAX_TX_GAS
    assert fee_for_gas(P.base_fee, 10 ** 12) == P.base_fee + MAX_TX_GAS * GAS_PRICE


def test_le_bloc_a_une_limite_de_gas():
    alice = KeyPair.generate()
    st = funded_state((alice, 10_000 * UNIT))
    st.begin_block(1, ZERO_ADDR)
    runtime = assemble(COUNTER)
    _apply(st, contract_deploy(alice, runtime, 0, P.base_fee, CID, gas=200_000))
    addr = contract_address(alice.address, 0)
    nonce = 1
    while st.block_gas_used + MAX_TX_GAS <= BLOCK_GAS_LIMIT:
        _apply(st, contract_call(alice, addr, b"", nonce, P.base_fee, CID, gas=MAX_TX_GAS))
        nonce += 1
    with pytest.raises(TxError, match="no gas left"):
        apply_tx(st, contract_call(alice, addr, b"", nonce, P.base_fee, CID, gas=MAX_TX_GAS), P.base_fee, 1)
    # A smaller transaction still fits, and the next block starts from zero.
    _apply(st, contract_call(alice, addr, b"", nonce, P.base_fee, CID, gas=50_000))
    st.begin_block(2, ZERO_ADDR)
    assert st.block_gas_used == 0 and st.receipts_rsvm == []


def test_un_contrat_manie_les_jetons_natifs_et_les_regam():
    alice, bob = KeyPair.generate(), KeyPair.generate()
    st = funded_state((alice, 100 * UNIT))
    _apply(st, token_create(alice, 1_000, 0, "TEST", "Jeton", 0, FEE, CID))
    tid = token_id(alice.address, 0)
    # The contract keeps the tokens it holds and gives 10 of them, and 1 REGAM, to
    # whoever calls it, as long as it has some.
    runtime = assemble(ret(f"""
        PUSH {UNIT}
        CALLER
        TRANSFER
        POP
        PUSH 10
        CALLER
        PUSH {to_word(tid)}
        TOKENSEND
    """))
    _apply(st, contract_deploy(alice, runtime, 1, P.base_fee, CID, gas=200_000, amount=5 * UNIT))
    addr = contract_address(alice.address, 1)
    _apply(st, token_transfer(alice, tid, addr, 25, 2, FEE, CID))
    assert balance_of(st, tid, addr) == 25
    rec = _apply(st, contract_call(alice, addr, b"", 3, P.base_fee, CID, gas=100_000))
    assert to_word(rec.output) == 1
    assert balance_of(st, tid, addr) == 15 and balance_of(st, tid, alice.address) == 985
    assert st.get(addr).balance == 4 * UNIT
    _apply(st, contract_call(alice, addr, b"", 4, P.base_fee, CID, gas=100_000))
    rec = _apply(st, contract_call(alice, addr, b"", 5, P.base_fee, CID, gas=100_000))
    assert to_word(rec.output) == 0 and balance_of(st, tid, addr) == 5       # 5 left: cannot give 10
    reader = assemble(ret(f"PUSH {to_word(alice.address)}\n PUSH {to_word(tid)}\n TOKENBAL"))
    _apply(st, contract_deploy(alice, reader, 6, P.base_fee, CID, gas=200_000))
    rec = _apply(st, contract_call(alice, contract_address(alice.address, 6), b"", 7, P.base_fee, CID, gas=100_000))
    assert to_word(rec.output) == 995
    assert sum(balance_of(st, tid, a) for a in (alice.address, addr)) == 1_000


def test_une_transaction_de_contrat_est_une_barriere_dans_l_ordonnancement():
    alice, bob = KeyPair.generate(), KeyPair.generate()
    t1 = transfer(alice, bob.address, 1, 0, FEE, CID)
    c = contract_call(alice, C, b"", 1, P.base_fee, CID, gas=50_000)
    t2 = transfer(bob, alice.address, 1, 0, FEE, CID)
    t3 = transfer(KeyPair.generate(), C, 1, 0, FEE, CID)
    waves = schedule_waves([t1, c, t2, t3])
    assert [[tx.hash for tx in w] for w in waves] == [[t1.hash], [c.hash], [t2.hash, t3.hash]]


def test_un_bloc_avec_un_contrat_est_refuse_ou_rejoue_a_l_identique():
    net, vkeys, (alice, bob, _), genesis = make_net(funds=500 * UNIT)
    for n in net.nodes:
        n.chain.state.activations = {TOKENS: 0, CONTRACTS: NEVER}
    deploy = contract_deploy(alice, assemble(COUNTER), 1, P.base_fee, CID, gas=200_000)
    with pytest.raises(MempoolError, match="unknown transaction kind"):
        net.nodes[0].mempool.add(deploy)
    early = Blockchain(genesis)
    early.state.activations = {TOKENS: 0, CONTRACTS: 0}
    block = early.build_block([transfer(alice, bob.address, UNIT, 0, FEE, CID), deploy],
                              [], vkeys[0].address, genesis.timestamp_ms + P.block_time_ms)
    assert [tx.kind for tx in block.txs] == [1, CONTRACT_DEPLOY]
    with pytest.raises(BlockError, match="unknown transaction kind"):
        net.nodes[0].chain._check_static(block)
    # Where the rule applies, two independent nodes execute the block to the same root.
    other = Blockchain(genesis)
    other.state.activations = {TOKENS: 0, CONTRACTS: 0}
    other._check_static(block)
    other.state.snapshot()
    assert other._execute(block) == block.header.state_root
    assert other.state.receipts_rsvm[0].success


def test_sur_un_reseau_local_tous_les_noeuds_sont_d_accord():
    net, vkeys, (alice, bob, _), genesis = make_net(funds=500 * UNIT)
    for n in net.nodes:
        n.chain.state.activations = {TOKENS: 0, CONTRACTS: 0}
    runtime = assemble(COUNTER)
    deploy = contract_deploy(alice, runtime, 0, P.base_fee, CID, gas=200_000)
    addr = contract_address(alice.address, 0)
    net.nodes[0].mempool.add(deploy)
    while net.nodes[0].chain.state.committed_record(code_key(addr)) is None:
        net.step()                                        # the contract is final
    with pytest.raises(MempoolError, match="insufficient balance"):
        net.nodes[0].mempool.add(contract_call(alice, addr, b"", 1, P.base_fee, CID, gas=MAX_TX_GAS,
                                               amount=500 * UNIT))
    net.nodes[0].mempool.add(contract_call(alice, addr, b"", 1, P.base_fee, CID, gas=100_000))
    net.nodes[0].mempool.add(contract_call(alice, addr, b"", 2, P.base_fee, CID, gas=100_000))
    st = net.nodes[1].chain.state
    for _ in range(60):                       # until both calls are final everywhere
        if st.committed_record(storage_key(addr, WORD0)) == to_bytes32(2):
            break
        net.step()
    heights = {n.chain.height for n in net.nodes}
    roots = {n.chain.tip.state_root for n in net.nodes}
    assert len(roots) == 1 and min(heights) >= 1
    assert to_word(st.committed_record(storage_key(addr, WORD0))) == 2
    assert st.check_supply()
    rec = net.nodes[2].chain.receipts_rsvm[deploy.hash][1]
    assert rec.success and rec.contract == addr
    assert all(net.nodes[0].chain.receipts_rsvm[k][1].gas_used == net.nodes[3].chain.receipts_rsvm[k][1].gas_used
               for k in net.nodes[0].chain.receipts_rsvm)


def test_l_adresse_d_un_contrat_ne_peut_pas_etre_celle_d_une_cle():
    kp = KeyPair.generate()
    a = contract_address(kp.address, 0)
    assert len(a) == 32 and a != contract_address(kp.address, 1) != contract_address(C, 1)
    assert a != h(b"regam/addr", kp.public)[:32]


def test_la_file_d_attente_refuse_ce_qui_ne_pourra_jamais_s_executer():
    net, vkeys, (alice, bob, _), genesis = make_net(funds=500 * UNIT)
    for n in net.nodes:
        n.chain.state.activations = {TOKENS: 0, CONTRACTS: 0}
    pool = net.nodes[0].mempool
    with pytest.raises(MempoolError, match="no contract at this address"):
        pool.add(contract_call(alice, C, b"", 0, P.base_fee, CID, gas=100_000))
    with pytest.raises(MempoolError, match="does not cover the gas"):
        pool.add(contract_deploy(alice, assemble(COUNTER), 0, P.base_fee, CID, gas=1_000))
    pool.add(contract_deploy(alice, assemble(COUNTER), 0, P.base_fee, CID, gas=100_000))
    addr = contract_address(alice.address, 0)
    for _ in range(40):                       # the proposer of a step is drawn at random
        if net.nodes[0].chain.state.committed_record(code_key(addr)) is not None:
            break
        net.step()
    assert net.nodes[0].chain.state.committed_record(code_key(addr)) is not None
    pool.add(contract_call(alice, addr, b"", 1, P.base_fee, CID, gas=100_000))   # now it exists


def test_les_exemples_du_depot_s_assemblent_et_tournent():
    import os
    here = os.path.join(os.path.dirname(__file__), "..", "docs", "exemples-rsvm")
    read = lambda name: open(os.path.join(here, name), encoding="utf-8").read()  # noqa: E731
    assert assemble(read("compteur.rasm")) == assemble(COUNTER)
    owner, thief = KeyPair.generate(), KeyPair.generate()
    st = funded_state((owner, 100 * UNIT), (thief, 100 * UNIT))
    tx = contract_deploy(owner, assemble(read("coffre.rasm")), 0, P.base_fee, CID, gas=200_000,
                         init=assemble(read("coffre-init.rasm")), args=owner.address)
    assert _apply(st, tx).success
    vault = contract_address(owner.address, 0)
    assert _apply(st, contract_call(thief, vault, b"", 0, P.base_fee, CID, gas=50_000, amount=7 * UNIT)).success
    assert st.get(vault).balance == 7 * UNIT                            # anyone may deposit
    rec = _apply(st, contract_call(thief, vault, b"\x01", 1, P.base_fee, CID, gas=50_000))
    assert not rec.success and rec.error == "reverted" and st.get(vault).balance == 7 * UNIT
    before = st.get(owner.address).balance
    rec = _apply(st, contract_call(owner, vault, b"\x01", 1, P.base_fee, CID, gas=50_000))
    assert rec.success and to_word(rec.output) == 1 and st.get(vault).balance == 0
    assert st.get(owner.address).balance == before + 7 * UNIT - P.base_fee - rec.gas_used * GAS_PRICE


def test_les_programmes_du_test_de_charge_consomment_le_gas_annonce():
    from regam.rsvm.charge import BOUCLE, BOUCLE_GAS, BOUCLE_HEAD, ECRITURE, ECRITURE_GAS, iterations_for
    for src, per, data in ((BOUCLE, BOUCLE_GAS, b""), (ECRITURE, ECRITURE_GAS, (5_000_000).to_bytes(32, "big"))):
        used = {}
        for n in (1, 10):
            host = MemoryHost()                       # fresh: a slot written twice costs 200, not 20 000
            host.set_code(A, assemble(src))
            host.flush()
            r = Machine(host).call(Message(B, A, 0, n.to_bytes(32, "big") + data, 1_000_000))
            assert r.success
            used[n] = 1_000_000 - r.gas_left
        assert used[10] - used[1] == 9 * per                       # the price of one iteration
        last_test = op.GAS_JUMPDEST + 3 * op.GAS_VERYLOW + op.GAS_HIGH   # boucle: DUP1 ISZERO PUSH JUMPI
        assert used[1] == BOUCLE_HEAD + per + last_test + op.GAS_JUMPDEST   # ... then fin: and STOP
    n = iterations_for("boucle", MAX_TX_GAS)
    assert BOUCLE_HEAD + n * BOUCLE_GAS <= (MAX_TX_GAS - intrinsic_gas(bytes(64), False)) * 95 // 100
    host = MemoryHost()
    host.set_code(A, assemble(ECRITURE))
    host.flush()
    n = iterations_for("ecriture", MAX_TX_GAS)
    r = Machine(host).call(Message(B, A, 0, n.to_bytes(32, "big") + (9).to_bytes(32, "big"), MAX_TX_GAS))
    host.flush()
    assert r.success and len(host.records) == n + 1                 # n slots, plus the code


# ------------------------------------------------- second review, December 2026

def test_le_proposeur_borne_aussi_ses_mesures(monkeypatch):
    """The proposer measured its own blocks without the bound the validator applies
    (second review, constat 2): both paths now go through one method."""
    from regam import chain as chain_mod
    monkeypatch.setattr(chain_mod, "RECEIPTS_KEPT", 2)
    net, _, _, _ = make_net(n=1)                      # one validator: it proposes every block
    for _ in range(3):
        net.step()
    metrics = net.nodes[0].chain.block_metrics
    assert sorted(metrics) == [2, 3]
    assert {m[2] for m in metrics.values()} == {"construit"}
    net4, _, _, _ = make_net(n=4)
    for _ in range(3):
        net4.step()
    for n in net4.nodes:
        assert sorted(n.chain.block_metrics) == [2, 3]
        assert all(m[2] in ("construit", "valide") for m in n.chain.block_metrics.values())


def test_chaque_noeud_calcule_la_racine_des_recus_du_bloc():
    """receipts_root() existed but nothing called it in normal operation (constat 3):
    every node now computes it at commit and the API shows it (not in the header)."""
    from regam.rpc import RpcServer
    net, vkeys, (alice, bob, _), genesis = make_net(funds=500 * UNIT)
    for n in net.nodes:
        n.chain.state.activations = {TOKENS: 0, CONTRACTS: 0}
    deploy = contract_deploy(alice, assemble(COUNTER), 0, P.base_fee, CID, gas=200_000)
    net.next_proposer().mempool.add(deploy)
    net.step()
    height = net.nodes[0].chain.height
    roots = {n.chain.rsvm_roots[height] for n in net.nodes}
    assert len(roots) == 1
    rec = net.nodes[0].chain.receipts_rsvm[deploy.hash]
    assert rec[0] == height and roots == {receipts_root([rec[1]])}
    assert roots != {receipts_root([])}
    net.step()                                        # a block without contracts: the empty root
    assert {n.chain.rsvm_roots[height + 1] for n in net.nodes} == {receipts_root([])}

    class _Service:
        node = net.nodes[1]
    code, body = RpcServer(_Service(), "127.0.0.1", 0)._route("GET", f"/block/{height}", b"")
    assert code == 200 and body["receipts_root_rsvm"] == receipts_root([rec[1]]).hex()
    assert body["exec_source"] in ("construit", "valide") and body["gas_used"] == rec[1].gas_used
    for n in net.nodes[1:]:
        assert n.chain.rsvm_roots[height] == bytes.fromhex(body["receipts_root_rsvm"])


def test_la_simulation_lit_le_dernier_bloc_final_et_dit_son_contexte():
    """A simulation read the live state, which may hold a proposal being executed
    (constat 6): it now reads the committed view only, and the answer carries the
    three values the machine saw (constat 8)."""
    from regam.rpc import RpcServer
    from regam.rsvm import StateHost
    alice = KeyPair.generate()
    st = funded_state((alice, 100 * UNIT))
    st.activations = {TOKENS: 0, CONTRACTS: 0}
    _apply(st, contract_deploy(alice, assemble(COUNTER), 0, P.base_fee, CID, gas=200_000))
    addr = contract_address(alice.address, 0)
    _apply(st, contract_call(alice, addr, b"", 1, P.base_fee, CID, gas=100_000), height=2)
    st.commit()
    assert to_word(st.committed_record(storage_key(addr, WORD0))) == 1
    # A block in progress raised the counter to 2, but it is not final yet.
    st.snapshot()
    st.set_record(storage_key(addr, WORD0), to_bytes32(2))
    assert to_word(st.record(storage_key(addr, WORD0))) == 2
    r, _ = simulate(st, alice.address, addr, b"", 0, 100_000, 3, 0)
    assert r.success and to_word(r.output) == 2                 # 1 (final) + 1: not 3
    live = StateHost(st, 3, 0, alice.address)
    assert to_word(live.sload(addr, WORD0)) == 2                 # what a real transaction would see
    st.revert()
    frozen = StateHost(st, 3, 0, alice.address, committed=True)
    frozen.sstore(addr, WORD0, to_bytes32(9))                    # in its overlay only
    with pytest.raises(RuntimeError, match="read-only"):
        frozen.flush()
    assert to_word(st.committed_record(storage_key(addr, WORD0))) == 1
    # Through the API: the context says in which block the call was imagined.
    net, vkeys, (a2, _, _), genesis = make_net(funds=500 * UNIT)
    for n in net.nodes:
        n.chain.state.activations = {TOKENS: 0, CONTRACTS: 0}
    net.next_proposer().mempool.add(contract_deploy(a2, assemble(COUNTER), 0, P.base_fee, CID, gas=200_000))
    net.step()
    chain = net.nodes[0].chain

    class _Service:
        node = net.nodes[0]
    code, body = RpcServer(_Service(), "127.0.0.1", 0)._route(
        "POST", "/contract/call", json.dumps({"to": format_address(contract_address(a2.address, 0))}).encode())
    assert code == 200 and body["success"] and to_word(bytes.fromhex(body["output"])) == 1
    assert body["context"] == {"height": chain.height + 1, "epoch": epoch_of(P, chain.height + 1),
                               "timestamp_ms": chain.tip.timestamp_ms + P.block_time_ms,
                               "committed_height": chain.height}
    assert body["gas_total"] == body["gas_used"] + body["gas_intrinsic"]


def test_l_outil_de_charge_ne_conclut_que_sur_des_blocs_pleins_et_complets():
    """The tool called "full" any block with a contract transaction and gave a verdict
    whatever the receipts (constats 4 and 5): checked here on fabricated rows, with
    no network, as the review did."""
    from regam.rsvm.charge import FULL_SHARE, classify
    quiet = lambda *_: None  # noqa: E731
    row = lambda h, contracts, gas, ms: {"height": h, "txs": contracts, "contracts": contracts,  # noqa: E731
                                        "gas": gas, "exec_ms": ms, "gap_ms": 2000}
    full_gas = int(BLOCK_GAS_LIMIT * FULL_SHARE)
    # 1. sparse blocks: a few small transactions, fast of course: no verdict
    rows = [row(10, 2, 60_000, 0.5), row(11, 1, 30_000, 0.3), row(12, 1, 30_000, 0.3)]
    receipts = [{"height": 11, "success": True}, {"height": 12, "success": True}]
    s = classify(rows, receipts, 10, 2000, quiet)
    assert s["verdict"] == "non concluante" and s["blocks_full"] == 0 and s["blocks_partial"] == 2
    assert rows[0]["kind"] == "préparation" and "aucun bloc plein" in s["inconclusive"][0]
    # 2. full blocks, every receipt there and successful: a verdict, on the full blocks only
    rows = [row(10, 2, 60_000, 0.5), row(11, 4, full_gas + 10, 300.0), row(12, 4, full_gas, 350.0),
            row(13, 1, full_gas // 4, 90.0)]
    receipts = [{"height": 11, "success": True}] * 4 + [{"height": 12, "success": True}] * 4 \
        + [{"height": 13, "success": True}]
    s = classify(rows, receipts, 10, 2000, quiet)
    assert s["verdict"] == "tenable" and s["blocks_full"] == 2 and s["blocks_partial"] == 1
    assert s["exec_ms_max"] == 350.0 and s["exec_ms_mean"] == 325.0
    assert [r["kind"] for r in rows] == ["préparation", "plein", "plein", "partiel"]
    # 3. the same, one receipt missing or one transaction failed: no verdict
    s = classify([dict(r) for r in rows], receipts[:-1] + [None], 10, 2000, quiet)
    assert s["verdict"] == "non concluante" and s["missing_receipts"] == 1
    s = classify([dict(r) for r in rows], receipts[:-1] + [{"height": 13, "success": False, "error": "out of gas"}],
                 10, 2000, quiet)
    assert s["verdict"] == "non concluante" and "out of gas" in s["inconclusive"][0]
    # 4. full blocks the node only read from disk (no measure): no verdict either
    unread = [dict(r, exec_ms=None) for r in rows]
    s = classify(unread, receipts, 10, 2000, quiet)
    assert s["verdict"] == "non concluante" and s["blocks_full"] == 2 and s["blocks_measured"] == 0
    # 5. the thresholds of the verdict
    slow = [row(10, 2, 60_000, 0.5), row(11, 4, full_gas, 1_500.0)]
    assert classify(slow, [{"height": 11, "success": True}] * 4, 10, 2000, quiet)["verdict"] == "juste"
    slow[1]["exec_ms"] = 2_500.0
    assert classify(slow, [{"height": 11, "success": True}] * 4, 10, 2000, quiet)["verdict"] == "trop lent"


# --------------------------------------------------- v0.1 : la racine des reçus dans l'en-tête
def test_v01_l_en_tete_porte_la_racine_des_recus_et_chaque_validateur_la_verifie():
    """RSVM v0.1 (règle CONTRACT_RECEIPTS) : le proposeur écrit la racine des reçus de
    contrats dans l'en-tête, chaque nœud la recalcule et refuse un bloc qui ment."""
    import dataclasses
    from regam.block import Block, Header
    from regam.rpc import RpcServer
    net, vkeys, (alice, bob, _), genesis = make_net(funds=500 * UNIT)
    for n in net.nodes:
        n.chain.state.activations = {TOKENS: 0, CONTRACTS: 0, CONTRACT_RECEIPTS: 0}
    deploy = contract_deploy(alice, assemble(COUNTER), 0, P.base_fee, CID, gas=200_000)
    net.next_proposer().mempool.add(deploy)
    block, _ = net.step()
    rec = net.nodes[0].chain.receipts_rsvm[deploy.hash][1]
    assert block.header.rsvm_root == receipts_root([rec]) != receipts_root([])
    assert {n.chain.tip.rsvm_root for n in net.nodes} == {block.header.rsvm_root}
    # L'en-tête se relit à l'identique, champ compris.
    assert Header.decode(block.header.encode()) == block.header
    empty, _ = net.step()                                # bloc sans contrat : racine vide
    assert empty.header.rsvm_root == receipts_root([])

    class _Service:
        node = net.nodes[1]
    code, body = RpcServer(_Service(), "127.0.0.1", 0)._route("GET", f"/block/{block.header.height}", b"")
    assert code == 200 and body["rsvm_root"] == body["receipts_root_rsvm"] == rec_root(rec)
    assert net.nodes[1].chain.state.rule(CONTRACT_RECEIPTS, net.nodes[1].chain.height + 1)

    # Un proposeur qui écrit une fausse racine : le bloc est refusé à l'exécution.
    chain = Blockchain(genesis)
    chain.state.activations = {TOKENS: 0, CONTRACTS: 0, CONTRACT_RECEIPTS: 0}
    good = chain.build_block([contract_deploy(alice, assemble(COUNTER), 0, P.base_fee, CID,
                                              gas=200_000)],
                             [], vkeys[0].address, genesis.timestamp_ms + P.block_time_ms)
    chain.drop_pending()
    lie = Block(dataclasses.replace(good.header, rsvm_root=receipts_root([])), good.txs)
    other = Blockchain(genesis)
    other.state.activations = chain.state.activations
    other._check_static(lie)
    other.state.snapshot()
    with pytest.raises(BlockError, match="contract receipts root mismatch"):
        other._execute(lie)
    other.state.revert()
    # Le champ absent alors que la règle s'applique : refusé avant toute exécution.
    bare = Block(dataclasses.replace(good.header, rsvm_root=None), good.txs)
    with pytest.raises(BlockError, match="contract receipts root"):
        other._check_static(bare)
    # Le bon bloc passe.
    other._check_static(good)
    other.state.snapshot()
    assert other._execute(good) == good.header.state_root


def rec_root(rec) -> str:
    return receipts_root([rec]).hex()


def test_v01_avant_sa_hauteur_l_en_tete_reste_celui_d_avant():
    """Avant la hauteur de CONTRACT_RECEIPTS, l'en-tête n'a pas le champ : il est codé
    octet pour octet comme avant la règle, donc le hash de chaque ancien bloc est
    inchangé ; un bloc qui porterait le champ trop tôt est refusé."""
    import dataclasses
    from regam.block import Block, Header
    net, vkeys, (alice, bob, _), genesis = make_net(funds=500 * UNIT)
    for n in net.nodes:
        n.chain.state.activations = {TOKENS: 0, CONTRACTS: 0, CONTRACT_RECEIPTS: 3}
    b1, _ = net.step()
    b2, _ = net.step()
    b3, _ = net.step()
    assert b1.header.rsvm_root is None and b2.header.rsvm_root is None
    assert b3.header.rsvm_root == receipts_root([])
    # Sans le champ, le codage est exactement celui de la v0 (aucun octet de plus).
    assert len(b3.header.encode()) == len(b2.header.encode()) + 32
    assert Header.decode(b2.header.encode()).rsvm_root is None
    # Un bloc 1 qui porterait déjà la racine serait refusé.
    early = Blockchain(genesis)
    early.state.activations = {TOKENS: 0, CONTRACTS: 0, CONTRACT_RECEIPTS: 3}
    blk = early.build_block([], [], vkeys[0].address, genesis.timestamp_ms + P.block_time_ms)
    early.drop_pending()
    assert blk.header.rsvm_root is None
    forged = Block(dataclasses.replace(blk.header, rsvm_root=receipts_root([])), blk.txs)
    with pytest.raises(BlockError, match="present before its rule"):
        early._check_static(forged)


def test_v01_le_mainnet_a_la_regle_avec_les_contrats():
    heights = activation_heights(bytes.fromhex(MAINNET))
    assert heights[CONTRACT_RECEIPTS] == heights[CONTRACTS] == 1_247_401   # 0.9.3.2
    assert activation_heights(b"\x01" * 32)[CONTRACT_RECEIPTS] == 0
