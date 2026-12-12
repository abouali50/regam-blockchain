"""A small assembler for RSVM bytecode, and its disassembler.

One instruction per line; `;` starts a comment. Numbers are decimal or 0x-hex.

    ; a counter: storage slot 0 goes up by one at each call
    PUSH 0            ; the slot
    SLOAD
    PUSH 1
    ADD
    PUSH 0
    SSTORE
    STOP

  PUSH <number>   chooses the smallest PUSHn that holds the number (PUSH1..PUSH32)
  PUSHn <number>  forces a width
  PUSH @label     the offset of a label, always on 2 bytes (code is at most 24 KiB)
  label:          marks a jump destination: a JUMPDEST is put there
  DB <hex bytes>  raw bytes, for data placed after the code

Author: Aziz Mernissi
"""
from __future__ import annotations

from .opcodes import BY_NAME, JUMPDEST, OPS, PUSH1, push_size


class AsmError(ValueError):
    pass


def _number(text: str, line: int) -> int:
    try:
        value = int(text, 0)
    except ValueError:
        raise AsmError(f"line {line}: not a number: {text!r}") from None
    if not 0 <= value < 1 << 256:
        raise AsmError(f"line {line}: number out of the 256-bit range")
    return value


def _tokens(source: str):
    for no, raw in enumerate(source.splitlines(), 1):
        text = raw.split(";", 1)[0].strip()
        if text:
            yield no, text.split()


def assemble(source: str) -> bytes:
    """Assemble a program. Raises AsmError with the line of the mistake."""
    # First pass: the size of every statement, so labels get their offsets.
    items: list[tuple[int, list[str], int]] = []     # (line, words, size)
    labels: dict[str, int] = {}
    offset = 0
    for no, words in _tokens(source):
        head = words[0].upper()
        if head.endswith(":") and len(words) == 1:
            name = words[0][:-1]
            if not name or name in labels:
                raise AsmError(f"line {no}: bad or duplicate label {words[0]!r}")
            labels[name] = offset
            size = 1                                  # the JUMPDEST
        elif head == "DB":
            size = len(bytes.fromhex("".join(words[1:]).replace("0x", "")))
        elif head == "PUSH":
            if len(words) != 2:
                raise AsmError(f"line {no}: PUSH takes one operand")
            if words[1].startswith("@"):
                size = 3
            else:
                value = _number(words[1], no)
                size = 1 + max(1, (value.bit_length() + 7) // 8)
        elif head.startswith("PUSH") and head in BY_NAME:
            size = OPS[BY_NAME[head].code].size
        elif head in BY_NAME:
            if len(words) != 1:
                raise AsmError(f"line {no}: {head} takes no operand")
            size = 1
        else:
            raise AsmError(f"line {no}: unknown instruction {words[0]!r}")
        items.append((no, words, size))
        offset += size
    # Second pass: emit.
    out = bytearray()
    for no, words, size in items:
        head = words[0].upper()
        if head.endswith(":"):
            out.append(JUMPDEST)
        elif head == "DB":
            out += bytes.fromhex("".join(words[1:]).replace("0x", ""))
        elif head == "PUSH" or (head.startswith("PUSH") and head in BY_NAME):
            if len(words) != 2:
                raise AsmError(f"line {no}: {head} takes one operand")
            if words[1].startswith("@"):
                name = words[1][1:]
                if name not in labels:
                    raise AsmError(f"line {no}: unknown label {name!r}")
                value, width = labels[name], 2
            else:
                value = _number(words[1], no)
                width = size - 1
            if value >> (8 * width):
                raise AsmError(f"line {no}: {value} does not fit in {width} byte(s)")
            out.append(PUSH1 + width - 1)
            out += value.to_bytes(width, "big")
        else:
            out.append(BY_NAME[head].code)
    return bytes(out)


def disassemble(code: bytes) -> list[tuple[int, str, str]]:
    """[(offset, name, immediate hex or '')]; an unknown byte shows as ??."""
    out, i, n = [], 0, len(code)
    while i < n:
        c = code[i]
        o = OPS.get(c)
        if o is None:
            out.append((i, f"?? 0x{c:02x}", ""))
            i += 1
            continue
        k = push_size(c)
        imm = code[i + 1:i + 1 + k].hex() if k else ""
        out.append((i, o.name, "0x" + imm if imm else ""))
        i += 1 + k
    return out


def listing(code: bytes) -> str:
    return "\n".join(f"{off:5d}  {name} {imm}".rstrip() for off, name, imm in disassemble(code))
