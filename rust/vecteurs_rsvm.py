"""Vecteurs de la machine RSVM pour le code Rust, écrits par la machine Python.

Auteur : Aziz Mernissi

Chaque scénario part d'un état (soldes, enregistrements), puis enchaîne des
déploiements et des appels. Pour chaque pas, Python note le reçu exact (succès, gas,
données rendues, journaux) et l'empreinte de l'état obtenu ; Rust doit retrouver les
deux (rust/regam-core/tests/rsvm.rs).

  - les contrats d'exemple (docs/exemples-rsvm/*.rsc), toutes leurs fonctions, avec
    des arguments et des appelants tirés au hasard ;
  - des cas écrits à la main (signature post-quantique, appels imbriqués, ré-entrée) ;
  - des programmes tirés au hasard, instruction par instruction.

    python3 rust/vecteurs_rsvm.py                 -> rust/regam-core/tests/vecteurs-rsvm.json
    python3 rust/vecteurs_rsvm.py --sortie f.json --hasard 3000 --graine 1
"""
import argparse
import glob
import json
import os
import random
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from regam import KeyPair, tokens  # noqa: E402
from regam.codec import Writer  # noqa: E402
from regam.crypto import h  # noqa: E402
from regam.rsvm import opcodes as op  # noqa: E402
from regam.rsvm.contracts import (Receipt, deploy_payload, intrinsic_gas, parse_deploy,  # noqa: E402
                                  receipts_root)
from regam.rsvm.host import MemoryHost, code_key, contract_address  # noqa: E402
from regam.rsvm.machine import Machine, Message  # noqa: E402
from regam.rsvm.script import compile_script  # noqa: E402

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
UNIT = 10**9
MAX = (1 << 256) - 1


def state_digest(records: dict, balances: dict) -> bytes:
    w = Writer()
    for key in sorted(records):
        w.raw(key).var(records[key])
    w.raw(b"|")
    for addr in sorted(balances):
        if balances[addr]:
            w.raw(addr).u128(balances[addr])
    return h(b"regam/test-state", w.done())


class World:
    """A sandbox state and the steps run on it, each with what Python answered."""

    def __init__(self, rng, env=None):
        self.rng = rng
        self.env = env or {"chain_id": 7342, "height": rng.randrange(1, 10**6),
                           "timestamp_ms": 1_797_000_000_000 + rng.randrange(10**9),
                           "epoch": rng.randrange(1000)}
        self.records: dict = {}
        self.balances: dict = {}
        self.start = None
        self.steps: list = []
        self.receipts: list = []

    def freeze(self):
        self.start = {"records": {k.hex(): v.hex() for k, v in self.records.items()},
                      "balances": {k.hex(): str(v) for k, v in self.balances.items()}}

    def _host(self, origin):
        e = self.env
        host = MemoryHost(e["chain_id"], e["height"], e["timestamp_ms"], e["epoch"], origin)
        host.records, host.balances = self.records, self.balances
        return host

    def _note(self, kind, sender, nonce, to, amount, payload, gas_limit, host, r, contract):
        tx_hash = bytes(self.rng.getrandbits(8) for _ in range(32))
        logs = list(host.logs) if r.success else []
        if r.success:
            host.flush()
        receipt = Receipt(tx_hash, r.success, gas_limit - r.gas_left, r.output, r.error, logs, contract)
        self.receipts.append(receipt)
        self.steps.append({"kind": kind, "tx": tx_hash.hex(), "sender": sender.hex(), "nonce": nonce,
                           "to": to.hex(), "amount": amount, "payload": payload.hex(),
                           "gas_limit": gas_limit, "receipt": receipt.encode().hex(),
                           "state": state_digest(self.records, self.balances).hex()})
        return r

    def deploy(self, sender, nonce, payload, amount=0, gas_limit=1_500_000):
        init, runtime, args = parse_deploy(payload)
        gas = gas_limit - intrinsic_gas(payload, True, len(runtime))
        assert gas >= 0
        address = contract_address(sender, nonce)
        host = self._host(sender)
        r = Machine(host).deploy(sender, address, init, runtime, args, amount, gas)
        self._note("deploy", sender, nonce, bytes(32), amount, payload, gas_limit, host, r,
                   address if r.success else None)
        return address

    def call(self, sender, to, data, amount=0, gas_limit=400_000):
        gas = gas_limit - intrinsic_gas(data, False)
        assert gas >= 0
        host = self._host(sender)
        return self._note("call", sender, 0, to, amount, data, gas_limit, host,
                          Machine(host).call(Message(sender, to, amount, data, gas)), None)

    def plant(self, address, code):
        """Put code at an address between two steps (not a transaction)."""
        self.records[code_key(address)] = code
        self.steps.append({"kind": "code", "to": address.hex(), "payload": code.hex()})

    def done(self, name):
        return {"name": name, "env": self.env, "start": self.start, "steps": self.steps,
                "receipts_root": receipts_root(self.receipts).hex()}


def rb(rng, n):
    return bytes(rng.getrandbits(8) for _ in range(n))


def put_token(world, tid, creator, holders):
    world.records[tokens.token_key(tid)] = tokens.Token(creator, 10**6, 0, "VEC", "Vecteur", 1).encode()
    for holder, units in holders.items():
        world.records[tokens.balance_key(tid, holder)] = units.to_bytes(16, "big")


# ------------------------------------------------------------------ the examples
def examples(rng, rounds):
    out = []
    for path in sorted(glob.glob(os.path.join(ROOT, "docs", "exemples-rsvm", "*.rsc"))):
        name = os.path.basename(path)[:-4]
        compiled = compile_script(open(path).read())
        for attempt in range(rounds):
            w = World(rng)
            actors = [rb(rng, 32) for _ in range(4)]
            tid = rb(rng, 32)
            for a in actors:
                w.balances[a] = rng.choice((0, 1, 50, 5000)) * UNIT + rng.randrange(1000)
            put_token(w, tid, actors[0], {a: rng.randrange(0, 500) for a in actors[:2]})
            contract = contract_address(actors[0], attempt)
            if rng.random() < 0.7:                      # the contract already holds tokens
                w.records[tokens.balance_key(tid, contract)] = (200).to_bytes(16, "big")
            w.freeze()

            def value(typ):
                if typ == "address":
                    return rng.choice(actors + [contract, bytes(32)])
                if typ == "bool":
                    return rng.random() < 0.5
                return rng.choice((0, 1, 2, 3, 5, 100, UNIT // 10, UNIT, 7 * UNIT, 10**30, MAX,
                                   int.from_bytes(tid, "big")))

            abi = compiled.abi
            args = compiled.init_args(*[value(t) for _, t in abi["init"]])
            payload = deploy_payload(compiled.init, compiled.runtime, args)
            # a large contract (the pool) needs more than the smallest of these limits
            # before its first instruction: a deployment always gets at least that
            gas_limit = max(rng.choice((1_500_000, 2_000_000, 400_000)),
                            intrinsic_gas(payload, True, len(compiled.runtime)))
            w.deploy(actors[0], attempt, payload, amount=rng.choice((0, 0, UNIT)), gas_limit=gas_limit)
            names = list(abi["functions"])
            for _ in range(25):
                fn = rng.choice(names)
                f = abi["functions"][fn]
                data = compiled.call_data(fn, *[value(t) for _, t in f["params"]])
                roll = rng.random()
                if roll < 0.08:
                    data = data[:rng.randrange(len(data) + 1)]              # cut call data
                elif roll < 0.14:
                    data = rb(rng, 4) + data[4:]                            # unknown selector
                elif roll < 0.2:
                    data = b""                                              # the receive path
                amount = rng.choice((0, 0, 0, 1, UNIT // 10, UNIT, 3 * UNIT, 10**4 * UNIT))
                w.call(rng.choice(actors), contract, data, amount,
                       gas_limit=rng.choice((400_000, 400_000, 100_000, 30_000, 2_000_000)))
            out.append(w.done(f"{name}-{attempt}"))
    return out


# ------------------------------------------------------------------ by hand
def push(x, size=None):
    if isinstance(x, bytes):
        return bytes([op.PUSH1 + len(x) - 1]) + x
    n = size or max(1, (x.bit_length() + 7) // 8)
    return bytes([op.PUSH1 + n - 1]) + x.to_bytes(n, "big")


def by_hand(rng):
    out = []
    # --- a post-quantum signature checked by a contract
    kp = KeyPair(rb(rng, 32))
    msg = rb(rng, 40)
    sig = kp.sign(msg)
    code = (bytes([op.CALLDATASIZE]) + push(0) + push(0) + bytes([op.CALLDATACOPY])
            + push(len(sig), 2) + push(len(kp.public) + len(msg), 2) + push(len(msg), 2)
            + push(len(kp.public), 2) + push(len(kp.public), 2) + push(0)
            + bytes([op.PQVERIFY]) + push(0) + bytes([op.MSTORE]) + push(32) + push(0) + bytes([op.RETURN]))
    w = World(rng)
    a = rb(rng, 32)
    w.balances[a] = 5 * UNIT
    w.freeze()
    c = w.deploy(a, 0, deploy_payload(b"", code))
    good = kp.public + msg + sig
    r = w.call(a, c, good, gas_limit=2_000_000)
    assert r.success and r.output[-1] == 1, r
    bad = bytearray(good)
    bad[len(kp.public) + 3] ^= 1
    r = w.call(a, c, bytes(bad), gas_limit=2_000_000)
    assert r.success and r.output[-1] == 0
    w.call(a, c, good, gas_limit=150_000)                       # not enough gas for the check
    out.append(w.done("pqverify"))

    # --- calls between contracts: values, reverts, re-entry refused, depth
    w = World(rng)
    a = rb(rng, 32)
    w.balances[a] = 100 * UNIT
    w.freeze()
    # B: stores its call value, logs, then calls back its caller (refused: re-entry) and returns the answer
    b_code = (bytes([op.CALLVALUE]) + push(1) + bytes([op.SSTORE])
              + push(7) + push(0) + bytes([op.MSTORE]) + bytes([op.CALLER]) + push(32) + push(0) + bytes([op.LOG0 + 1])
              + push(0) + push(0) + push(0) + push(0) + push(0) + bytes([op.CALLER]) + bytes([op.GAS, op.CALL])
              + push(0) + bytes([op.MSTORE]) + push(32) + push(0) + bytes([op.RETURN]))
    b = w.deploy(a, 0, deploy_payload(b"", b_code))
    # A: calls B with 1 RGC, copies the answer, stores it, then reverts if call data is not empty
    a_code = (push(32) + push(0) + push(0) + push(0) + push(UNIT) + push(b) + bytes([op.GAS, op.CALL])
              + push(2) + bytes([op.SSTORE]) + bytes([op.RETURNDATASIZE]) + push(0) + push(64) + bytes([op.RETURNDATACOPY])
              + push(0) + bytes([op.MLOAD]) + push(3) + bytes([op.SSTORE]))
    a_code += (bytes([op.CALLDATASIZE]) + push(len(a_code) + 5, 1) + bytes([op.JUMPI, op.STOP, op.JUMPDEST])
               + push(4) + push(28) + bytes([op.REVERT]))
    ca = w.deploy(a, 1, deploy_payload(b"", a_code), amount=10 * UNIT)
    w.call(a, ca, b"")
    w.call(a, ca, b"\x01")                                  # everything undone, B's log dropped
    w.call(a, b, b"", amount=3)                             # B calls back an address without code
    # C: calls itself until the depth or the gas ends
    c_code = (push(0) + push(0) + push(0) + push(0) + push(0) + bytes([op.ADDRESS, op.GAS, op.CALL])
              + push(0) + bytes([op.SLOAD]) + push(1) + bytes([op.ADD]) + push(0) + bytes([op.SSTORE]))
    cc = w.deploy(a, 2, deploy_payload(b"", c_code))
    w.call(a, cc, b"", gas_limit=2_000_000)
    # D: calls a long chain D -> E -> D is refused; D -> E -> F ... built with distinct contracts
    chain = None
    for i in range(70):                                     # deeper than MAX_CALL_DEPTH
        if chain is None:
            code = push(i + 1) + push(0) + bytes([op.SSTORE])
        else:
            code = (push(0) + push(0) + push(0) + push(0) + push(0) + push(chain) + bytes([op.GAS, op.CALL])
                    + push(0) + bytes([op.SSTORE]))
        addr = h(b"regam/test", bytes([i]))
        w.plant(addr, code)
        chain = addr
    w.call(a, chain, b"", gas_limit=2_000_000)
    # init code that reverts, init code that runs out of gas, and a second deployment at a used address
    w.deploy(a, 3, deploy_payload(push(0) + push(0) + bytes([op.REVERT]), b"\x00"))
    w.deploy(a, 4, deploy_payload(bytes([op.JUMPDEST]) + push(0) + bytes([op.JUMP]), b"\x00"), gas_limit=200_000)
    w.deploy(a, 1, deploy_payload(b"", b"\x00"))
    w.deploy(a, 5, deploy_payload(push(9) + push(9) + bytes([op.SSTORE]), b"\x00"), amount=10**6 * UNIT)
    out.append(w.done("appels"))
    return out


# ------------------------------------------------------------------ at random
# The instructions of the rule CALL_TOKENS are left out: these scenarios run without
# the rule (the sandbox does not have it), where they are invalid instructions, and
# the random bytes below already try invalid instructions.
_PLAIN = [c for c in op.OPS if not op.PUSH1 <= c <= op.PUSH32 and c not in op.CALL_TOKEN_OPS]


def random_program(rng, targets, length=None):
    special = [0, 1, 2, 3, 4, 5, 8, 31, 32, 33, 63, 64, 65, 255, 256, 257, 1024, 4096, 65535, 1 << 24,
               (1 << 24) + 1, 1 << 64, (1 << 64) - 1, 1 << 128, 1 << 255, MAX, MAX - 1, 10**9, 7342]
    code = bytearray()
    careful = rng.random() < 0.75       # keeps the stack deep enough: the program runs far
    depth = 0
    for _ in range(length or rng.randrange(4, 90)):
        roll = rng.random()
        if careful and roll >= 0.63:
            o = op.OPS[rng.choice(_PLAIN)]
            if o.code in (op.STOP, op.RETURN, op.REVERT, op.JUMP) and rng.random() < 0.8:
                continue                # an early exit hides what follows
            while depth < o.pops:       # operands first, small ones most of the time
                x = rng.choice(special) if rng.random() < 0.25 else rng.randrange(0, 200)
                code += push(rng.choice(targets) if rng.random() < 0.15 else x)
                depth += 1
            code.append(o.code)
            depth += o.pushes - o.pops
            continue
        if roll < 0.42:
            depth += 1
        elif roll < 0.55:
            depth += 1
        if roll < 0.42:
            x = rng.choice(special) if rng.random() < 0.6 else rng.randrange(0, 300)
            code += push(x)
        elif roll < 0.50:
            code += push(rng.choice(targets))
        elif roll < 0.55:
            n = rng.randrange(1, 33)
            code += bytes([op.PUSH1 + n - 1]) + rb(rng, n)
        elif roll < 0.60:
            code.append(op.JUMPDEST)
        elif roll < 0.63:
            code.append(rng.randrange(256))                 # possibly an invalid instruction
        else:
            code.append(rng.choice(_PLAIN))
    # some pushes become real jump targets
    dests = sorted(op.jump_destinations(bytes(code)))
    i = 0
    while dests and i < len(code):
        c = code[i]
        if c == op.PUSH1 and rng.random() < 0.15 and i + 1 < len(code):
            code[i + 1] = rng.choice(dests) & 0xFF
        i += 1 + op.push_size(c)
    if rng.random() < 0.1 and code:                          # (a very short program may be empty)
        code = code[:rng.randrange(1, len(code) + 1)]        # a PUSH cut by the end of the code
    return bytes(code)


def at_random(rng, count):
    out = []
    for n in range(0, count, 8):
        w = World(rng)
        actors = [rb(rng, 32) for _ in range(3)]
        library = [h(b"regam/test-lib", bytes([i])) for i in range(4)]
        tid = rb(rng, 32)
        targets = actors + library + [bytes(32), tid]
        for a in actors + library[:2]:
            w.balances[a] = rng.choice((0, 5, 10**9, 10**12, 10**20))
        for addr in library:
            w.records[code_key(addr)] = random_program(rng, targets)
        put_token(w, tid, actors[0], {x: rng.randrange(1, 10**4) for x in library + actors[:1]})
        w.freeze()
        for k in range(8):
            sender = rng.choice(actors)
            program = random_program(rng, targets)
            gas_limit = rng.choice((60_000, 120_000, 300_000, 1_000_000))
            data = rb(rng, rng.choice((0, 0, 4, 36, 100)))
            if rng.random() < 0.3:
                init = random_program(rng, targets, rng.randrange(1, 30)) if rng.random() < 0.6 else b""
                payload = deploy_payload(init, program, data)
                need = intrinsic_gas(payload, True, len(program))
                w.deploy(sender, n * 8 + k, payload, amount=rng.choice((0, 0, 3, 10**9)),
                         gas_limit=max(gas_limit, need) + rng.choice((0, 50_000)))
            else:
                target = rng.choice(library)
                if rng.random() < 0.5:
                    w.plant(target, program)
                w.call(sender, target, data, amount=rng.choice((0, 0, 1, 10**9)), gas_limit=gas_limit)
        out.append(w.done(f"hasard-{n // 8}"))
    return out


if __name__ == "__main__":
    here = os.path.dirname(os.path.abspath(__file__))
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--sortie", default=os.path.join(here, "regam-core", "tests", "vecteurs-rsvm.json"))
    ap.add_argument("--hasard", type=int, default=400, help="nombre de programmes tirés au hasard")
    ap.add_argument("--exemples", type=int, default=2, help="scénarios par contrat d'exemple")
    ap.add_argument("--graine", type=int, default=7342)
    args = ap.parse_args()
    rng = random.Random(args.graine)
    worlds = examples(rng, args.exemples) + by_hand(rng) + at_random(rng, args.hasard)
    with open(args.sortie, "w") as f:
        json.dump(worlds, f, separators=(",", ":"))
    steps = sum(1 for w in worlds for s in w["steps"] if s["kind"] != "code")
    ok = sum(1 for w in worlds for s in w["steps"] if s["kind"] != "code" and s["receipt"][64:66] == "01")
    print(f"{args.sortie} : {os.path.getsize(args.sortie) // 1024} Ko, {len(worlds)} scénarios, "
          f"{steps} transactions dont {ok} réussies")
