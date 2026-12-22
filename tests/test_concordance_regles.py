"""The rule table of the mainnet, written twice (regam/upgrades.py for the Python nodes,
rust/regam-core/src/rules.rs for the Rust node), must say the same thing: the same rules,
the same heights, the same network number, the same creation fee. A height changed in
one file and not in the other is a fork waiting to happen; this test reads the Rust file
as text, so it fails at once, with no Rust compiler and no vectors to make again.

Review of version 0.9.3.1, point 2 (17 December 2026). Author: Aziz Mernissi."""
import re
from pathlib import Path

from regam.upgrades import (CREATE_FEE, NETWORK_NUMBERS, NEVER, RULES, activation_heights,
                            create_fees)

RULES_RS = (Path(__file__).resolve().parent.parent / "rust" / "regam-core" / "src" / "rules.rs").read_text()
MAINNET = "0568fed9d5d2378f056064cd9a5ba1a59536f775bf0b273016557c9d8ff16bcd"


def rust_number(text):
    """A Rust integer as written in rules.rs: 682_201, NEVER, CREATE_FEE."""
    text = text.strip()
    if text == "NEVER":
        return rust_const("NEVER")
    if text == "CREATE_FEE":
        return rust_const("CREATE_FEE")
    return int(text.replace("_", ""))


def rust_const(name):
    m = re.search(rf"pub const {name}: \w+ = ([^;]+);", RULES_RS)
    assert m, name
    value = m.group(1).strip()
    if "<<" in value:
        a, b = value.split("<<")
        return int(a) << int(b)
    return int(value.replace("_", ""))


def rust_mainnet_table():
    """The fields of the `Self { ... }` returned for MAINNET_GENESIS in Rules::of."""
    body = RULES_RS[RULES_RS.index("if genesis_hash == &MAINNET_GENESIS {"):]
    body = body[body.index("return Self {") + len("return Self {"):body.index("};")]
    fields = {}
    for line in body.splitlines():
        line = line.split("//")[0].strip().rstrip(",")
        if ":" in line:
            name, value = (part.strip() for part in line.split(":", 1))
            fields[name] = value
    return fields


def test_the_same_mainnet_genesis_and_network_number():
    m = re.search(r"pub const MAINNET_GENESIS: Hash = \[(.*?)\];", RULES_RS, re.S)
    rust = bytes(int(b, 16) for b in re.findall(r"0x([0-9a-f]{2})", m.group(1)))
    assert rust.hex() == MAINNET
    assert NETWORK_NUMBERS[MAINNET] == 7342
    assert re.search(r"NETWORK_NUMBERS: \[\(Hash, u32\); 1\] = \[\(MAINNET_GENESIS, (\d+)\)\]", RULES_RS).group(1) == "7342"
    assert rust_const("NEVER") == NEVER


def test_the_same_rules_at_the_same_heights_on_the_mainnet():
    rust = rust_mainnet_table()
    python = activation_heights(bytes.fromhex(MAINNET))
    # every rule of one side is a rule of the other: a rule added on one side only fails here
    assert set(RULES) == set(python) == set(rust) - {"create_fees", "recoveries"}, (sorted(RULES), sorted(rust))
    for rule in RULES:
        assert rust_number(rust[rule]) == python[rule], (rule, rust[rule], python[rule])
    # what this review is about: the pool shared by deposit from block 682 201, after mining version 2
    assert python["deposit_shares"] == 682_201 and python["polw2"] == 523_801


def test_the_same_creation_fee_and_no_restart_on_the_mainnet():
    rust = rust_mainnet_table()
    assert rust["create_fees"] == "vec![(0, CREATE_FEE)]"
    assert rust_const("CREATE_FEE") == CREATE_FEE
    assert create_fees(bytes.fromhex(MAINNET)) == ((0, CREATE_FEE),)
    assert rust["recoveries"].startswith("BTreeMap::new()")


def test_a_new_network_takes_every_rule_from_its_first_block_on_both_sides():
    python = activation_heights(bytes(32))
    assert set(python.values()) <= {0, 1}
    start = RULES_RS[RULES_RS.index("pub fn all_from_start() -> Self {"):]
    start = start[:start.index("}\n")]
    for rule in RULES:
        assert re.search(rf"\b{rule}: 0\b", start), rule
