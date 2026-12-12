"""Load test of the RSVM on a running network: does a block full of contracts
still fit in the block time?

    regam rsvm-charge --key faucet.json --tx 40 --mode boucle

The tool funds a few sender keys from the given key, deploys two "burner"
contracts, then sends `tx` transactions that each use almost the whole gas of a
transaction (MAX_TX_GAS), spread over the senders so the mempool accepts them all
at once. Every node then has blocks of BLOCK_GAS_LIMIT to execute. The tool reads
back, block by block, what the node measured (`exec_ms` on GET /block/<h>, the
time this node took to execute the block) and prints a table and a verdict:

  boucle    the worst case for a Python interpreter: a tight loop of cheap
            instructions (40 gas per iteration, ten instructions);
  ecriture  the worst case for the state: a loop of SSTORE on new slots
            (about 20 000 gas each, one Merkle record each);
  mixte     half and half.

What the figures mean: `exec_ms` must stay well under the block time (2 000 ms on
REGAM) with a margin for the network and the votes. If it does not, the prices of
the cheap instructions are too low for this runtime, or the gas limits are too
high: both are consensus parameters, to be changed knowingly, not here.

Author: Aziz Mernissi
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.request

from .. import UNIT
from ..crypto import KeyPair, format_address
from ..transaction import contract_call, contract_deploy, transfer
from . import assemble, contract_address
from .contracts import BLOCK_GAS_LIMIT, MAX_TX_GAS, intrinsic_gas
from .opcodes import GAS_HIGH, GAS_JUMPDEST, GAS_MID, GAS_SSTORE_SET, GAS_VERYLOW

# n = word 0 of the call data; the loop runs n times. Ten instructions per
# iteration (DUP1 ISZERO PUSH JUMPI PUSH SWAP1 SUB PUSH JUMP JUMPDEST).
BOUCLE = """
    PUSH 0
    CALLDATALOAD
boucle:
    DUP1
    ISZERO
    PUSH @fin
    JUMPI
    PUSH 1
    SWAP1
    SUB
    PUSH @boucle
    JUMP
fin:
    STOP
"""
BOUCLE_GAS = 7 * GAS_VERYLOW + GAS_HIGH + GAS_MID + GAS_JUMPDEST   # per iteration
BOUCLE_HEAD = 2 * GAS_VERYLOW                                        # PUSH, CALLDATALOAD
# Writes slot (base + n) = n for n down to 1, with n = word 0 and base = word 1 of
# the call data: one new Merkle record per iteration, as long as every transaction
# of the test uses its own base (a second write of the same value costs 200, not
# 20 000: the first version of this tool measured exactly that by mistake).
ECRITURE = """
    PUSH 0
    CALLDATALOAD
boucle:
    DUP1
    ISZERO
    PUSH @fin
    JUMPI
    DUP1
    PUSH 32
    CALLDATALOAD
    ADD
    DUP2
    SWAP1
    SSTORE
    PUSH 1
    SWAP1
    SUB
    PUSH @boucle
    JUMP
fin:
    STOP
"""
ECRITURE_GAS = GAS_SSTORE_SET + 13 * GAS_VERYLOW + GAS_HIGH + GAS_MID + GAS_JUMPDEST   # the slot being new


class ChargeError(Exception):
    pass


def _rpc(url: str, path: str, body=None, timeout: float = 10.0):
    data = json.dumps(body).encode() if body is not None else None
    try:
        with urllib.request.urlopen(urllib.request.Request(url.rstrip("/") + path, data=data),
                                    timeout=timeout) as resp:
            return json.loads(resp.read())
    except urllib.error.HTTPError as e:
        raise ChargeError(f"refusé par le nœud ({path}) : {json.loads(e.read()).get('error')}") from e
    except OSError as e:
        raise ChargeError(f"nœud injoignable ({url}) : {e}") from e


def _wait(url: str, what: str, ready, timeout: float = 90.0, every: float = 1.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if ready():
            return
        time.sleep(every)
    raise ChargeError(f"délai dépassé en attendant : {what}")


def iterations_for(mode: str, gas: int, data_len: int = 64) -> int:
    """Iterations that use about 95 % of `gas` once the intrinsic gas is paid."""
    budget = (gas - intrinsic_gas(bytes(data_len), False)) * 95 // 100
    per = BOUCLE_GAS if mode == "boucle" else ECRITURE_GAS
    return max(1, (budget - BOUCLE_HEAD) // per)


def run(rpc: str, funder: KeyPair, tx_count: int, mode: str, senders: int, gas: int,
        log=print) -> dict:
    """Run the load test; returns the summary (also printed through `log`)."""
    if mode not in ("boucle", "ecriture", "mixte"):
        raise ChargeError("mode : boucle, ecriture ou mixte")
    gas = min(gas, MAX_TX_GAS)
    status = _rpc(rpc, "/status")
    if not status.get("contracts"):
        raise ChargeError("ce réseau n'a pas activé les contrats (règle CONTRACTS)")
    chain_id, base_fee = status["chain_id"], int(status["base_fee"])
    block_time = int(status.get("block_time_ms", 2000) or 2000)
    per_block = max(1, BLOCK_GAS_LIMIT // gas)
    log(f"réseau {rpc} : bloc toutes les {block_time} ms, {per_block} transactions de "
        + f"{gas:,}".replace(",", " ") + " gas par bloc au plus")

    # 1. senders, funded from the given key (one transfer each)
    keys = [KeyPair.generate() for _ in range(senders)]
    nonce = _rpc(rpc, f"/account/{format_address(funder.address)}")["pending_nonce"]
    per_tx_cost = base_fee + gas + 0                     # the most one transaction can cost
    stake = per_tx_cost * (tx_count // senders + 2) + UNIT // 10
    for kp in keys:
        _rpc(rpc, "/tx", {"tx": transfer(funder, kp.address, stake, nonce, base_fee * 2, chain_id).encode().hex()})
        nonce += 1
    log(f"{senders} expéditeurs créés et alimentés ({stake / UNIT:.4f} RGC chacun)")

    # 2. the two burner contracts, from the funder
    deployed = {}
    for name, src in (("boucle", BOUCLE), ("ecriture", ECRITURE)):
        tx = contract_deploy(funder, assemble(src), nonce, base_fee, chain_id, gas=300_000)
        _rpc(rpc, "/tx", {"tx": tx.encode().hex()})
        deployed[name] = (contract_address(funder.address, nonce), tx.hash.hex())
        nonce += 1
    for name, (addr, txh) in deployed.items():
        _wait(rpc, f"déploiement de {name}",
              lambda txh=txh: _try_receipt(rpc, txh) is not None)
        rec = _try_receipt(rpc, txh)
        if not rec["success"]:
            raise ChargeError(f"le déploiement de {name} a échoué : {rec['error']}")
    _wait(rpc, "arrivée des fonds des expéditeurs",
          lambda: all(int(_rpc(rpc, f"/account/{format_address(k.address)}")["balance"]) >= stake for k in keys))
    log(f"contrats prêts : boucle {format_address(deployed['boucle'][0])[:14]}…, "
        f"ecriture {format_address(deployed['ecriture'][0])[:14]}…")

    # 3. fire
    start_height = _rpc(rpc, "/status")["height"]
    nonces = {k.address: 0 for k in keys}
    hashes = []
    t0 = time.monotonic()
    for i in range(tx_count):
        kp = keys[i % senders]
        m = mode if mode != "mixte" else ("boucle" if i % 2 == 0 else "ecriture")
        n = iterations_for(m, gas)
        data = n.to_bytes(32, "big") + (i * 1_000_000).to_bytes(32, "big")   # its own slots
        tx = contract_call(kp, deployed[m][0], data, nonces[kp.address], base_fee, chain_id, gas=gas)
        nonces[kp.address] += 1
        _rpc(rpc, "/tx", {"tx": tx.encode().hex()})
        hashes.append(tx.hash.hex())
    sent_in = time.monotonic() - t0
    log(f"{tx_count} transactions envoyées en {sent_in:.1f} s (mode {mode}) ; hauteur de départ {start_height}")

    # 4. watch the blocks until every transaction has a receipt
    def done():
        return _try_receipt(rpc, hashes[-1]) is not None and _rpc(rpc, "/status")["mempool"] == 0
    _wait(rpc, "inclusion de toutes les transactions", done, timeout=max(120, tx_count * block_time / 1000 * 3))
    end_height = _rpc(rpc, "/status")["height"]
    rows = []
    prev_ts = None
    for height in range(start_height, end_height + 1):
        b = _rpc(rpc, f"/block/{height}")
        contract_txs = sum(1 for t in b["txs"] if t["kind"] in (15, 16))
        gap = (b["timestamp_ms"] - prev_ts) if prev_ts else None
        prev_ts = b["timestamp_ms"]
        rows.append({"height": height, "txs": len(b["txs"]), "contracts": contract_txs,
                     "gas": b.get("gas_used") or 0, "exec_ms": b.get("exec_ms"), "gap_ms": gap})
    full = [r for r in rows if r["contracts"] > 0]
    receipts = [_try_receipt(rpc, hsh) for hsh in hashes]
    ok = sum(1 for r in receipts if r and r["success"])
    failed = [r for r in receipts if r and not r["success"]]
    log("")
    log(f"{'bloc':>7} {'tx':>4} {'contrats':>8} {'gas':>10} {'exécution':>10} {'intervalle':>11}")
    for r in rows:
        if r["contracts"] or r is rows[0]:
            log(f"{r['height']:>7} {r['txs']:>4} {r['contracts']:>8} {r['gas']:>10,} "
                f"{(str(r['exec_ms']) + ' ms') if r['exec_ms'] is not None else '   n/d':>10} "
                f"{(str(r['gap_ms']) + ' ms') if r['gap_ms'] is not None else '':>11}".replace(",", " "))
    measured = [r["exec_ms"] for r in full if r["exec_ms"] is not None]
    summary = {
        "mode": mode, "transactions": tx_count, "succeeded": ok, "failed": len(failed),
        "blocks_with_contracts": len(full), "max_gas_in_a_block": max((r["gas"] for r in full), default=0),
        "exec_ms_max": max(measured, default=None), "exec_ms_mean": (sum(measured) / len(measured)) if measured else None,
        "block_time_ms": block_time, "gap_ms_max": max((r["gap_ms"] for r in full if r["gap_ms"]), default=None),
        "worst_ms_per_million_gas": None,
    }
    if full and measured:
        worst = max(full, key=lambda r: (r["exec_ms"] or 0) / max(r["gas"], 1))
        summary["worst_ms_per_million_gas"] = round((worst["exec_ms"] or 0) * 1_000_000 / max(worst["gas"], 1), 1)
    log("")
    log(f"transactions réussies : {ok}/{tx_count}" + (f" ({len(failed)} échouées : {failed[0]['error']})" if failed else ""))
    if measured:
        log(f"exécution d'un bloc : au plus {summary['exec_ms_max']:.0f} ms, en moyenne {summary['exec_ms_mean']:.0f} ms, "
            f"pour au plus {summary['max_gas_in_a_block']:,} gas".replace(",", " "))
        log(f"soit au pire {summary['worst_ms_per_million_gas']} ms par million de gas")
        budget = block_time // 2
        if summary["exec_ms_max"] <= budget:
            log(f"VERDICT : tenable. Un bloc plein s'exécute en moins de la moitié du temps de bloc ({budget} ms).")
        elif summary["exec_ms_max"] <= block_time:
            log(f"VERDICT : juste. Un bloc plein tient dans le temps de bloc ({block_time} ms) mais sans marge "
                "pour le réseau et les votes : baisser BLOCK_GAS_LIMIT ou relever les prix des instructions bon marché.")
        else:
            log(f"VERDICT : trop lent. Un bloc plein dépasse le temps de bloc ({block_time} ms) : les plafonds de "
                "gas (BLOCK_GAS_LIMIT, MAX_TX_GAS) sont trop hauts pour cette version Python, ou les instructions "
                "bon marché trop peu chères.")
    else:
        log("ce nœud n'a pas de mesure d'exécution (il a lu ces blocs sur disque) : interroge un nœud qui les a exécutés")
    if summary["gap_ms_max"] and summary["gap_ms_max"] > block_time * 2:
        log(f"attention : un intervalle entre blocs de {summary['gap_ms_max']} ms, la chaîne a ralenti")
    return summary


def _try_receipt(rpc: str, tx_hash: str):
    try:
        with urllib.request.urlopen(rpc.rstrip("/") + f"/receipt/{tx_hash}", timeout=10) as resp:
            return json.loads(resp.read())
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise ChargeError(f"reçu : {e}") from e
    except OSError as e:
        raise ChargeError(f"nœud injoignable : {e}") from e
