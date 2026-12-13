"""The seed of the committee draw: a random beacon nobody can choose (rule POLW2).

Auteur : Aziz Mernissi

Before this rule the committee of the next epoch was drawn with the hash of the
last block of the epoch, which its proposer can grind: it may try many block
contents and keep the one whose draw favours it (white paper, chapter 10, point 9).

Post-quantum verifiable random functions are not mature yet, so the beacon uses
only hashes, the way RANDAO does with a "hash onion":

- Each miner commits once to the end of a hash chain (its anchor):
      secret = h("regam/onion-key", private seed | epoch of the anchor)
      anchor = step^N(secret)        step(v) = h("regam/onion", v), N = ONION_LENGTH
  The anchor rides in a mining ticket; nothing else is needed.
- In each later epoch its ticket reveals the next value of the chain, going back
  towards the secret: step(value) must give the value it revealed before. Each
  value is fixed by the anchor: the miner can only show it or not show it.
- The values revealed in an epoch are folded together, in any order:
      mix = XOR of h("regam/beacon-in", address | epoch | value)
  and at the end of the epoch the beacon moves on:
      beacon = h("regam/beacon", previous beacon | epoch | mix)
  That beacon draws the committee of the next epoch. No block hash goes in, so a
  proposer cannot grind it by changing its block.

What is left (documented in the white paper): a miner may keep its value back (it
then loses the miner share of that epoch), and the proposers of the last blocks of
an epoch may leave out a ticket that arrives at the very end. With k such choices
an attacker picks the best of 2^k draws, nothing more; honest miners send their
ticket in the first minutes of the epoch.

A miner whose chain is used up (N epochs, more than seven years) or who has not
revealed for more than MAX_GAP epochs sends a new anchor instead: that epoch it
adds nothing to the beacon, the next one it reveals again.
"""
from __future__ import annotations

from .crypto import h

ONION_LENGTH = 1 << 16        # epochs one anchor covers: 65 536 hours, about 7.5 years
MAX_GAP = 168                 # epochs between two reveals (one week): bounds the check
VALUE_LEN = 32
REVEAL, ANCHOR = 0, 1
PART_LEN = 1 + VALUE_LEN      # the beacon part of a ticket: mode, value

# Record keys are 32-byte hashes, like those of tokens (state.py, checkpoint.py).
BEACON_KEY = h(b"regam/beacon-key")   # record: beacon (32) | mix of the current epoch (32)
ZERO = bytes(32)


class BeaconError(Exception):
    pass


def step(value: bytes) -> bytes:
    return h(b"regam/onion", value)


def walk(value: bytes, times: int) -> bytes:
    for _ in range(times):
        value = h(b"regam/onion", value)
    return value


def secret(seed: bytes, anchor_epoch: int) -> bytes:
    """The start of the chain anchored in `anchor_epoch`: a new chain for every anchor."""
    return h(b"regam/onion-key", seed, anchor_epoch.to_bytes(8, "big"))


def anchor_value(seed: bytes, anchor_epoch: int) -> bytes:
    return walk(secret(seed, anchor_epoch), ONION_LENGTH)


def reveal_value(seed: bytes, anchor_epoch: int, epoch: int) -> bytes:
    """The value a miner shows in `epoch` for the chain anchored in `anchor_epoch`."""
    return walk(secret(seed, anchor_epoch), ONION_LENGTH - (epoch - anchor_epoch))


def onion_key(address: bytes) -> bytes:
    """Record of a miner's chain: anchor epoch (8) | last epoch (8) | last value (32)."""
    return h(b"regam/onion-rec", address)


def read_onion(raw: bytes | None) -> tuple[int, int, bytes] | None:
    if raw is None:
        return None
    return int.from_bytes(raw[:8], "big"), int.from_bytes(raw[8:16], "big"), raw[16:48]


def write_onion(anchor_epoch: int, last_epoch: int, value: bytes) -> bytes:
    return anchor_epoch.to_bytes(8, "big") + last_epoch.to_bytes(8, "big") + value


def can_reveal(onion: tuple[int, int, bytes] | None, epoch: int) -> bool:
    """Can a miner whose chain is `onion` reveal in `epoch`? Otherwise it anchors."""
    if onion is None:
        return False
    anchor_epoch, last_epoch, _ = onion
    return 0 < epoch - last_epoch <= MAX_GAP and epoch - anchor_epoch < ONION_LENGTH


def check(onion: tuple[int, int, bytes] | None, epoch: int, mode: int, value: bytes) -> None:
    """Raises BeaconError if the beacon part of a ticket of `epoch` is refused."""
    if len(value) != VALUE_LEN:
        raise BeaconError("malformed beacon value")
    if mode == ANCHOR:
        return
    if mode != REVEAL:
        raise BeaconError("unknown beacon mode")
    if not can_reveal(onion, epoch):
        raise BeaconError("no chain to reveal from: send a new anchor")
    if walk(value, epoch - onion[1]) != onion[2]:
        raise BeaconError("the revealed value does not follow the anchored chain")


def contribution(address: bytes, epoch: int, value: bytes) -> bytes:
    return h(b"regam/beacon-in", address, epoch.to_bytes(8, "big"), value)


def xor(a: bytes, b: bytes) -> bytes:
    return (int.from_bytes(a, "big") ^ int.from_bytes(b, "big")).to_bytes(32, "big")


def read_beacon(raw: bytes | None) -> tuple[bytes, bytes]:
    """(beacon, mix of the current epoch); both zero before the first ticket."""
    if raw is None:
        return ZERO, ZERO
    return raw[:32], raw[32:64]


def roll(beacon: bytes, epoch: int, mix: bytes) -> bytes:
    """The beacon after `epoch` closed with the values folded into `mix`."""
    return h(b"regam/beacon", beacon, epoch.to_bytes(8, "big"), mix)


def part(seed: bytes, onion: tuple[int, int, bytes] | None, epoch: int) -> bytes:
    """What a miner puts in its ticket of `epoch`: the next value, or a new anchor."""
    if can_reveal(onion, epoch):
        return bytes([REVEAL]) + reveal_value(seed, onion[0], epoch)
    return bytes([ANCHOR]) + anchor_value(seed, epoch)
