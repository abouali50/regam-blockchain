"""REGAM Script: a small contract language compiled to RSVM bytecode (RSVM v0.2).

A contract is written as readable code, checked, and turned into the two programs
the machine runs: the init code (run once, at deployment) and the runtime code
(run at every call). Nothing here is consensus: the chain only ever sees bytecode,
so the language can grow without touching the validators.

    contract Coffre {
        storage owner: address;
        map deposits: address => u256;
        event Deposit(from: address, amount: u256);

        init(o: address) { owner = o; }

        receive { deposits[caller] += value; emit Deposit(caller, value); }

        pub fn withdraw(amount: u256) {
            require(caller == owner, "not owner");
            transfer(caller, amount);
        }

        pub view fn deposited(who: address) -> u256 { return deposits[who]; }
    }

The language, in short (docs/REGAM-SCRIPT.md has the whole of it):

  types       u256 (unsigned 256-bit), address, bool. Every value is one word.
  state       `storage x: T;` one slot; `map m: K => V;` or `map m: (K1, K2) => V;`
              entries kept under the hash of the slot and the keys
  functions   `pub fn` callable from outside (selector: first 4 bytes of the
              BLAKE2b-256 of "name(t1,t2)"), plain `fn` internal only; `payable`
              accepts REGAM, `view` may not change anything; `init(...)` runs once,
              `receive { }` runs for a call without data (it accepts REGAM);
              `token_payable` accepts units of a native token joined to the call
              (rule CALL_TOKENS): the function reads them with `token_in` (the id
              of the token) and `token_value` (the units), and must look at
              `token_in`, or any token would be taken for the right one;
              `nft_payable` accepts one unique piece joined to the call (rule
              CONTRACT_NFTS): the function reads it with `nft_in` (the id of its
              collection) and `nft_number`, and must look at `nft_in`
  statements  let, assignment (=, +=, -=, *=), if / else, while, return,
              require(cond, "message"), revert("message"), emit Event(...)
  safety      + - * revert on overflow, / and % revert on division by zero;
              a function that does not accept REGAM refuses them; in a contract
              that has a `token_payable` function, every other function refuses
              joined tokens, and the same for `nft_payable` and a joined piece; a `bool`
              argument other than 0 or 1 is refused; `transfer(...)` and
              `token_send(...)` used as statements revert if the payment fails,
              and so does `nft_send(...)`;
              internal functions may not call themselves, even indirectly
  built-ins   caller, value, self, origin, height, epoch, timestamp, chain_id,
              self_balance, token_in, token_value; balance(a), transfer(to, amount),
              token_balance(t, a),
              token_send(t, to, amount), hash(x, ...), address(x), u256(x);
              nft_in, nft_number; nft_owner(c, n) (the zero address if there is no
              such piece), nft_send(c, n, to) (a piece the contract owns);
              `5 rgc` is 5 REGAM in the smallest unit (10^9)

Author: Aziz Mernissi
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field

from .assembler import assemble

VERSION = "0.2"
UNIT = 10 ** 9                  # one REGAM in the smallest unit
MAX_WORDS = 16                  # arguments of hash() and words of an event, at most
SCRATCH = 32 * (MAX_WORDS + 1)  # memory 0 .. SCRATCH: hashing, events, return, revert
TYPES = ("u256", "address", "bool")


class ScriptError(ValueError):
    """A mistake in a REGAM Script program, with its line and column."""

    def __init__(self, message: str, line: int = 0, col: int = 0) -> None:
        self.line, self.col = line, col
        super().__init__(f"ligne {line}, colonne {col} : {message}" if line else message)


def _h(text: str) -> bytes:
    return hashlib.blake2b(text.encode(), digest_size=32).digest()


def selector_of(signature: str) -> int:
    """First 4 bytes of the BLAKE2b-256 of "name(t1,t2)", the hash of the chain."""
    return int.from_bytes(_h(signature)[:4], "big")


# ----------------------------------------------------------------------- lexer
_TOKEN = re.compile(r"""
    (?P<space>[ \t\r]+) | (?P<newline>\n) | (?P<comment>//[^\n]*)
  | (?P<number>0x[0-9a-fA-F_]+|[0-9][0-9_]*)
  | (?P<string>"[^"\n]*")
  | (?P<name>[A-Za-z_][A-Za-z0-9_]*)
  | (?P<op>=>|->|==|!=|<=|>=|&&|\|\||\+=|-=|\*=|[-+*/%<>=!(){}\[\];:,])
""", re.VERBOSE)
KEYWORDS = {"contract", "storage", "map", "event", "const", "init", "receive", "pub", "fn",
            "payable", "view", "token_payable", "nft_payable", "let", "if", "else", "while", "return",
            "require", "revert", "emit", "true", "false"}
# The values a contract reads about the tokens joined to a call (rule CALL_TOKENS).
TOKEN_VALUES = ("token_in", "token_value")
# The same for the unique piece joined to a call (rule CONTRACT_NFTS).
NFT_VALUES = ("nft_in", "nft_number")
NFT_OPS = ("NFTOWNER", "NFTSEND", "NFTID", "NFTNUMBER")


@dataclass
class Tok:
    kind: str           # name, keyword, number, string, op, end
    text: str
    line: int
    col: int


def tokenize(source: str) -> list[Tok]:
    out, i, line, start = [], 0, 1, 0
    while i < len(source):
        m = _TOKEN.match(source, i)
        if not m:
            raise ScriptError(f"caractère inattendu {source[i]!r}", line, i - start + 1)
        kind, text = m.lastgroup, m.group()
        if kind == "newline":
            line, start = line + 1, m.end()
        elif kind not in ("space", "comment"):
            if kind == "name" and text in KEYWORDS:
                kind = "keyword"
            out.append(Tok(kind, text, line, i - start + 1))
        i = m.end()
    out.append(Tok("end", "", line, i - start + 1))
    return out


# ------------------------------------------------------------------------- AST
@dataclass
class Node:
    line: int
    col: int


@dataclass
class Num(Node):
    value: int


@dataclass
class Bool(Node):
    value: bool


@dataclass
class Name(Node):
    name: str


@dataclass
class Index(Node):
    name: str
    keys: list


@dataclass
class Call(Node):
    name: str
    args: list


@dataclass
class Unary(Node):
    op: str
    expr: Node


@dataclass
class Binary(Node):
    op: str
    left: Node
    right: Node


@dataclass
class Let(Node):
    name: str
    type: str | None
    expr: Node


@dataclass
class Assign(Node):
    target: Node        # Name or Index
    op: str             # = += -= *=
    expr: Node


@dataclass
class If(Node):
    cond: Node
    then: list
    other: list | None


@dataclass
class While(Node):
    cond: Node
    body: list


@dataclass
class Return(Node):
    expr: Node | None


@dataclass
class Require(Node):
    cond: Node
    message: str


@dataclass
class Revert(Node):
    message: str


@dataclass
class Emit(Node):
    event: str
    args: list


@dataclass
class ExprStmt(Node):
    expr: Node


@dataclass
class Function:
    name: str
    params: list            # [(name, type)]
    returns: str | None
    body: list
    public: bool = False
    payable: bool = False
    view: bool = False
    line: int = 0
    token_payable: bool = False     # accepts native tokens joined to the call
    nft_payable: bool = False       # accepts a unique piece joined to the call

    @property
    def signature(self) -> str:
        return f"{self.name}({','.join(t for _, t in self.params)})"


@dataclass
class Contract:
    name: str
    storage: dict = field(default_factory=dict)     # name -> (slot, type)
    maps: dict = field(default_factory=dict)        # name -> (slot, [key types], value type)
    events: dict = field(default_factory=dict)      # name -> [(name, type)]
    consts: dict = field(default_factory=dict)      # name -> (type, value)
    functions: dict = field(default_factory=dict)   # name -> Function
    init: Function | None = None
    receive: Function | None = None


# ---------------------------------------------------------------------- parser
class Parser:
    def __init__(self, tokens: list[Tok]) -> None:
        self.t, self.i = tokens, 0

    # helpers
    @property
    def cur(self) -> Tok:
        return self.t[self.i]

    def error(self, message: str, tok: Tok | None = None):
        tok = tok or self.cur
        raise ScriptError(message, tok.line, tok.col)

    def at(self, text: str) -> bool:
        return self.cur.text == text and self.cur.kind in ("op", "keyword")

    def take(self, text: str) -> Tok:
        if not self.at(text):
            self.error(f"« {text} » attendu, trouvé « {self.cur.text or 'fin du fichier'} »")
        tok = self.cur
        self.i += 1
        return tok

    def accept(self, text: str) -> bool:
        if self.at(text):
            self.i += 1
            return True
        return False

    def ident(self) -> Tok:
        if self.cur.kind != "name":
            self.error(f"nom attendu, trouvé « {self.cur.text or 'fin du fichier'} »")
        tok = self.cur
        self.i += 1
        return tok

    def type_(self) -> str:
        tok = self.ident()
        if tok.text not in TYPES:
            self.error(f"type inconnu « {tok.text} » (u256, address ou bool)", tok)
        return tok.text

    # program
    def contract(self) -> Contract:
        self.take("contract")
        c = Contract(self.ident().text)
        self.take("{")
        slots = 0
        names: set[str] = set()

        def fresh(tok: Tok) -> str:
            if tok.text in names or tok.text in BUILTIN_VALUES or tok.text in BUILTIN_FUNCS:
                self.error(f"le nom « {tok.text} » est déjà pris", tok)
            names.add(tok.text)
            return tok.text

        while not self.accept("}"):
            if self.accept("storage"):
                name = fresh(self.ident())
                self.take(":")
                c.storage[name] = (slots, self.type_())
                slots += 1
                self.take(";")
            elif self.accept("map"):
                name = fresh(self.ident())
                self.take(":")
                if self.accept("("):
                    keys = [self.type_()]
                    while self.accept(","):
                        keys.append(self.type_())
                    self.take(")")
                else:
                    keys = [self.type_()]
                if len(keys) > MAX_WORDS - 1:
                    self.error("trop de clés")
                self.take("=>")
                c.maps[name] = (slots, keys, self.type_())
                slots += 1
                self.take(";")
            elif self.accept("event"):
                name = fresh(self.ident())
                c.events[name] = self.params()
                if len(c.events[name]) > MAX_WORDS:
                    self.error(f"un événement a au plus {MAX_WORDS} champs")
                self.take(";")
            elif self.accept("const"):
                name = fresh(self.ident())
                self.take(":")
                typ = self.type_()
                self.take("=")
                c.consts[name] = (typ, self.expr())
                self.take(";")
            elif self.at("init"):
                tok = self.take("init")
                if c.init:
                    self.error("un seul init", tok)
                c.init = Function("init", self.params(), None, self.block(), payable=True,
                                  line=tok.line)
            elif self.at("receive"):
                tok = self.take("receive")
                if c.receive:
                    self.error("un seul receive", tok)
                c.receive = Function("receive", [], None, self.block(), payable=True,
                                     line=tok.line)
            else:
                public = self.accept("pub")
                payable = view = token_payable = nft_payable = False
                while True:
                    if self.accept("payable"):
                        payable = True
                    elif self.accept("view"):
                        view = True
                    elif self.accept("token_payable"):
                        token_payable = True
                    elif self.accept("nft_payable"):
                        nft_payable = True
                    else:
                        break
                tok = self.take("fn")
                name = fresh(self.ident())
                params = self.params()
                returns = self.type_() if self.accept("->") else None
                if payable and view:
                    self.error("une fonction ne peut pas être à la fois payable et view", tok)
                if payable and not public:
                    self.error("seule une fonction pub peut être payable", tok)
                if token_payable and view:
                    self.error("une fonction ne peut pas être à la fois token_payable et view", tok)
                if token_payable and not public:
                    self.error("seule une fonction pub peut être token_payable", tok)
                if nft_payable and view:
                    self.error("une fonction ne peut pas être à la fois nft_payable et view", tok)
                if nft_payable and not public:
                    self.error("seule une fonction pub peut être nft_payable", tok)
                c.functions[name] = Function(name, params, returns, self.block(), public,
                                             payable, view, tok.line, token_payable, nft_payable)
        if self.cur.kind != "end":
            self.error("rien n'est attendu après la fin du contrat")
        return c

    def params(self) -> list:
        self.take("(")
        out = []
        if not self.at(")"):
            while True:
                tok = self.ident()
                name = tok.text
                if name in BUILTIN_VALUES or name in BUILTIN_FUNCS:
                    self.error(f"« {name} » est un nom réservé du langage", tok)
                self.take(":")
                out.append((name, self.type_()))
                if not self.accept(","):
                    break
        self.take(")")
        if len({n for n, _ in out}) != len(out):
            self.error("deux paramètres portent le même nom")
        return out

    def block(self) -> list:
        self.take("{")
        out = []
        while not self.accept("}"):
            out.append(self.statement())
        return out

    def statement(self) -> Node:
        tok = self.cur
        if self.accept("let"):
            ntok = self.ident()
            name = ntok.text
            if name in BUILTIN_VALUES or name in BUILTIN_FUNCS:
                self.error(f"« {name} » est un nom réservé du langage", ntok)
            typ = self.type_() if self.accept(":") else None
            self.take("=")
            node = Let(tok.line, tok.col, name, typ, self.expr())
        elif self.accept("if"):
            return self.if_rest(tok)
        elif self.accept("while"):
            return While(tok.line, tok.col, self.expr(), self.block())
        elif self.accept("return"):
            node = Return(tok.line, tok.col, None if self.at(";") else self.expr())
        elif self.accept("require"):
            self.take("(")
            cond = self.expr()
            message = self.string() if self.accept(",") else "require"
            self.take(")")
            node = Require(tok.line, tok.col, cond, message)
        elif self.accept("revert"):
            self.take("(")
            message = "revert" if self.at(")") else self.string()
            self.take(")")
            node = Revert(tok.line, tok.col, message)
        elif self.accept("emit"):
            name = self.ident().text
            node = Emit(tok.line, tok.col, name, self.args())
        else:
            target = self.expr()
            if self.cur.text in ("=", "+=", "-=", "*=") and self.cur.kind == "op":
                op = self.cur.text
                self.i += 1
                if not isinstance(target, (Name, Index)):
                    self.error("on ne peut affecter qu'une variable ou une entrée de map", tok)
                node = Assign(tok.line, tok.col, target, op, self.expr())
            else:
                node = ExprStmt(tok.line, tok.col, target)
        self.take(";")
        return node

    def if_rest(self, tok: Tok) -> If:
        cond = self.expr()
        then = self.block()
        other = None
        if self.accept("else"):
            if self.at("if"):
                t2 = self.take("if")
                other = [self.if_rest(t2)]
            else:
                other = self.block()
        return If(tok.line, tok.col, cond, then, other)

    def string(self) -> str:
        if self.cur.kind != "string":
            self.error("message entre guillemets attendu")
        text = self.cur.text[1:-1]
        self.i += 1
        if len(text.encode()) > 96:
            self.error("message trop long (96 octets au plus)")
        return text

    def args(self) -> list:
        self.take("(")
        out = []
        if not self.at(")"):
            while True:
                out.append(self.expr())
                if not self.accept(","):
                    break
        self.take(")")
        return out

    # expressions, by rising precedence
    LEVELS = (("||",), ("&&",), ("==", "!="), ("<", "<=", ">", ">="), ("+", "-"), ("*", "/", "%"))

    def expr(self, level: int = 0) -> Node:
        if level == len(self.LEVELS):
            return self.unary()
        left = self.expr(level + 1)
        while self.cur.kind == "op" and self.cur.text in self.LEVELS[level]:
            tok = self.cur
            self.i += 1
            left = Binary(tok.line, tok.col, tok.text, left, self.expr(level + 1))
        return left

    def unary(self) -> Node:
        tok = self.cur
        if self.accept("!"):
            return Unary(tok.line, tok.col, "!", self.unary())
        if self.at("-"):
            self.error("pas de nombres négatifs : tout est non signé")
        return self.primary()

    def primary(self) -> Node:
        tok = self.cur
        if tok.kind == "number":
            self.i += 1
            value = int(tok.text.replace("_", ""), 0)
            if self.cur.kind == "name" and self.cur.text == "rgc":
                self.i += 1
                value *= UNIT
            if value >> 256:
                self.error("nombre trop grand (256 bits au plus)", tok)
            return Num(tok.line, tok.col, value)
        if self.accept("true"):
            return Bool(tok.line, tok.col, True)
        if self.accept("false"):
            return Bool(tok.line, tok.col, False)
        if self.accept("("):
            e = self.expr()
            self.take(")")
            return e
        if tok.kind == "name":
            self.i += 1
            if self.at("("):
                return Call(tok.line, tok.col, tok.text, self.args())
            if self.accept("["):
                keys = [self.expr()]
                while self.accept(","):
                    keys.append(self.expr())
                self.take("]")
                return Index(tok.line, tok.col, tok.text, keys)
            return Name(tok.line, tok.col, tok.text)
        self.error(f"expression attendue, trouvé « {tok.text or 'fin du fichier'} »")


# ------------------------------------------------------------------- built-ins
# name -> (type, assembly)
BUILTIN_VALUES = {
    "caller": ("address", ["CALLER"]), "value": ("u256", ["CALLVALUE"]),
    "self": ("address", ["ADDRESS"]), "origin": ("address", ["ORIGIN"]),
    "height": ("u256", ["HEIGHT"]), "epoch": ("u256", ["EPOCH"]),
    "timestamp": ("u256", ["TIMESTAMP"]), "chain_id": ("u256", ["CHAINID"]),
    "self_balance": ("u256", ["SELFBALANCE"]),
    # the native token joined to the call and its units, 0 and 0 if none (rule CALL_TOKENS)
    "token_in": ("u256", ["TOKENID"]), "token_value": ("u256", ["TOKENVALUE"]),
    # the unique piece joined to the call: its collection and its number, 0 and 0 if
    # none (rule CONTRACT_NFTS)
    "nft_in": ("u256", ["NFTID"]), "nft_number": ("u256", ["NFTNUMBER"]),
}
# name -> (argument types, result type, opcode, changes state)
BUILTIN_FUNCS = {
    "balance": (["address"], "u256", "BALANCE", False),
    "transfer": (["address", "u256"], "bool", "TRANSFER", True),
    "token_balance": (["u256", "address"], "u256", "TOKENBAL", False),
    "token_send": (["u256", "address", "u256"], "bool", "TOKENSEND", True),
    "nft_owner": (["u256", "u256"], "address", "NFTOWNER", False),
    "nft_send": (["u256", "u256", "address"], "bool", "NFTSEND", True),
    "hash": (None, "u256", "HASH", False),
    "address": (None, "address", None, False),
    "u256": (None, "u256", None, False),
}


# --------------------------------------------------------------------- codegen
class _Unit:
    """The code of one program (init or runtime) being generated."""

    def __init__(self, gen: "Codegen") -> None:
        self.gen = gen
        self.lines: list[str] = []
        self.needed: set[str] = set()         # internal functions this unit calls
        self.reverts: dict[str, str] = {}     # message -> label

    def emit(self, *lines: str) -> None:
        self.lines.extend(lines)

    def revert_label(self, message: str) -> str:
        if message not in self.reverts:
            self.reverts[message] = f"rv_{len(self.reverts)}"
        return self.reverts[message]

    def finish(self) -> None:
        for message, label in self.reverts.items():
            self.emit(f"{label}:")
            data = message.encode()
            for k in range(0, len(data), 32):
                chunk = data[k:k + 32].ljust(32, b"\0")
                self.emit(f"PUSH 0x{chunk.hex()}", f"PUSH {k}", "MSTORE")
            self.emit(f"PUSH {len(data)}", "PUSH 0", "REVERT")


class Codegen:
    def __init__(self, c: Contract) -> None:
        self.c = c
        self.labels = 0
        self.frames: dict[str, dict] = {}     # function -> {variable: memory offset}
        self.next_mem = SCRATCH
        self._vtypes: dict = {}               # (function, memory offset) -> type
        self.check_calls()
        self.joins_tokens = self.check_tokens()
        self.joins_pieces = self.check_pieces()

    def label(self, hint: str) -> str:
        self.labels += 1
        return f"{hint}_{self.labels}"

    # -------------------------------------------------------------- checks
    def check_calls(self) -> None:
        """Internal functions may not call themselves, even through others: their
        variables live at fixed places in memory."""
        graph = {name: self._callees(f.body) for name, f in self.c.functions.items()}
        state: dict[str, int] = {}

        def visit(name: str, path: list) -> None:
            if state.get(name) == 2:
                return
            if state.get(name) == 1:
                cycle = " -> ".join(path[path.index(name):] + [name])
                raise ScriptError(f"appel récursif interdit : {cycle}", self.c.functions[name].line)
            state[name] = 1
            for callee in graph[name]:
                visit(callee, path + [name])
            state[name] = 2

        for name in graph:
            visit(name, [])

    def check_tokens(self) -> bool:
        """Does the contract take native tokens joined to a call (rule CALL_TOKENS)?
        It does as soon as one function is `token_payable`; its other entry points
        then refuse joined tokens, which would otherwise stay in the contract for
        nothing. A contract that has none compiles exactly as before the rule, with
        none of its instructions, and runs on a network that does not have it.

        Two mistakes are refused here: reading the joined tokens where none can come
        (init, or a contract without a `token_payable` function), and a
        `token_payable` function that never looks at `token_in`, which would take
        any token for the one it expects."""
        c = self.c
        takers = [f for f in c.functions.values() if f.token_payable]
        if c.init and self._mentions(c.init.body, TOKEN_VALUES, set()):
            raise ScriptError("init ne reçoit pas de jetons : token_in et token_value n'y ont "
                              "pas de sens", c.init.line)
        if not takers:
            for f in list(c.functions.values()) + ([c.receive] if c.receive else []):
                if self._mentions(f.body, TOKEN_VALUES, set()):
                    raise ScriptError("token_in et token_value demandent une fonction "
                                      "token_payable dans le contrat", f.line)
            return False
        for f in takers:
            if not self._mentions(f.body, ("token_in",), set()):
                raise ScriptError(f"{f.name} est token_payable mais ne vérifie pas token_in : "
                                  "n'importe quel jeton serait accepté", f.line)
        return True

    def check_pieces(self) -> bool:
        """Does the contract take a unique piece joined to a call (rule CONTRACT_NFTS)?
        The same care as check_tokens: it does as soon as one function is
        `nft_payable`, and its other entry points then refuse a joined piece, which
        would otherwise stay in the contract for nothing; reading the joined piece
        where none can come is refused, and so is an `nft_payable` function that
        never looks at `nft_in`, which would take any piece for the one it expects."""
        c = self.c
        takers = [f for f in c.functions.values() if f.nft_payable]
        if c.init and self._mentions(c.init.body, NFT_VALUES, set()):
            raise ScriptError("init ne reçoit pas de pièce : nft_in et nft_number n'y ont "
                              "pas de sens", c.init.line)
        if not takers:
            for f in list(c.functions.values()) + ([c.receive] if c.receive else []):
                if self._mentions(f.body, NFT_VALUES, set()):
                    raise ScriptError("nft_in et nft_number demandent une fonction "
                                      "nft_payable dans le contrat", f.line)
            return False
        for f in takers:
            if not self._mentions(f.body, ("nft_in",), set()):
                raise ScriptError(f"{f.name} est nft_payable mais ne vérifie pas nft_in : "
                                  "n'importe quelle pièce serait acceptée", f.line)
        return True

    def _mentions(self, stmts, names: tuple, seen: set) -> bool:
        """Is one of the built-in values `names` read in these statements, or in an
        internal function they call?"""
        found = False

        def walk(n) -> None:
            nonlocal found
            if found:
                return
            if isinstance(n, list):
                for x in n:
                    walk(x)
            elif isinstance(n, Name):
                if n.name in names:
                    found = True
            elif isinstance(n, Node):
                if isinstance(n, Call) and n.name in self.c.functions and n.name not in seen:
                    seen.add(n.name)
                    walk(self.c.functions[n.name].body)
                for v in vars(n).values():
                    if isinstance(v, (Node, list)):
                        walk(v)

        walk(stmts)
        return found

    def _callees(self, stmts) -> set:
        out: set = set()

        def walk(n) -> None:
            if isinstance(n, list):
                for x in n:
                    walk(x)
            elif isinstance(n, Call) and n.name in self.c.functions:
                out.add(n.name)
                walk(n.args)
            elif isinstance(n, Node):
                for v in vars(n).values():
                    if isinstance(v, (Node, list)):
                        walk(v)

        walk(stmts)
        return out

    # ---------------------------------------------------------------- units
    def runtime(self) -> str:
        u = _Unit(self)
        pubs = [f for f in self.c.functions.values() if f.public]
        no_data = self.label("nodata")
        u.emit("CALLDATASIZE", "ISZERO", f"PUSH @{no_data}", "JUMPI")
        u.emit(f"PUSH {4}", "CALLDATASIZE", "LT", f"PUSH @{u.revert_label('unknown function')}", "JUMPI")
        u.emit("PUSH 0", "CALLDATALOAD", "PUSH 224", "SHR")
        seen: dict[int, str] = {}
        for f in pubs:
            sel = selector_of(f.signature)
            if sel in seen:
                raise ScriptError(f"deux fonctions ont le même sélecteur : {seen[sel]} et {f.name}", f.line)
            seen[sel] = f.name
            u.emit("DUP1", f"PUSH 0x{sel:08x}", "EQ", f"PUSH @pub_{f.name}", "JUMPI")
        u.emit(f"PUSH @{u.revert_label('unknown function')}", "JUMP")
        # a call without data
        u.emit(f"{no_data}:")
        if self.joins_tokens:
            u.emit("TOKENVALUE", f"PUSH @{u.revert_label('tokens not accepted')}", "JUMPI")
        if self.joins_pieces:
            u.emit("NFTNUMBER", f"PUSH @{u.revert_label('piece not accepted')}", "JUMPI")
        if self.c.receive:
            self.frame(self.c.receive)
            self.block(u, self.c.receive, self.c.receive.body)
            u.emit("STOP")
        else:
            u.emit(f"PUSH @{u.revert_label('no receive')}", "JUMP")
        for f in pubs:
            u.emit(f"pub_{f.name}:", "POP")
            if not f.payable:
                u.emit("CALLVALUE", f"PUSH @{u.revert_label('not payable')}", "JUMPI")
            if self.joins_tokens and not f.token_payable:
                u.emit("TOKENVALUE", f"PUSH @{u.revert_label('tokens not accepted')}", "JUMPI")
            if self.joins_pieces and not f.nft_payable:
                u.emit("NFTNUMBER", f"PUSH @{u.revert_label('piece not accepted')}", "JUMPI")
            size = 4 + 32 * len(f.params)
            u.emit(f"PUSH {size}", "CALLDATASIZE", "EQ", "ISZERO",
                   f"PUSH @{u.revert_label('bad arguments')}", "JUMPI")
            back = self.label("ret")
            u.emit(f"PUSH @{back}")
            for k, (_, typ) in enumerate(f.params):
                u.emit(f"PUSH {4 + 32 * k}", "CALLDATALOAD")
                if typ == "bool":
                    u.emit("PUSH 1", "DUP2", "GT", f"PUSH @{u.revert_label('bad arguments')}", "JUMPI")
            u.emit(f"PUSH @fn_{f.name}", "JUMP")
            u.needed.add(f.name)
            u.emit(f"{back}:")
            if f.returns:
                u.emit("PUSH 0", "MSTORE", "PUSH 32", "PUSH 0", "RETURN")
            else:
                u.emit("STOP")
        self.functions(u)
        u.finish()
        return "\n".join(u.lines)

    def init_code(self) -> str:
        f = self.c.init
        u = _Unit(self)
        self.frame(f)
        size = 32 * len(f.params)
        u.emit(f"PUSH {size}", "CALLDATASIZE", "EQ", "ISZERO",
               f"PUSH @{u.revert_label('bad arguments')}", "JUMPI")
        for k, (name, typ) in enumerate(f.params):
            u.emit(f"PUSH {32 * k}", "CALLDATALOAD")
            if typ == "bool":
                u.emit("PUSH 1", "DUP2", "GT", f"PUSH @{u.revert_label('bad arguments')}", "JUMPI")
            u.emit(f"PUSH {self.frames['init'][name]}", "MSTORE")
        self.block(u, f, f.body)
        u.emit("STOP")
        self.functions(u)
        u.finish()
        return "\n".join(u.lines)

    def frame(self, f: Function) -> dict:
        if f.name not in self.frames:
            fr = {}
            for name, _ in f.params:
                fr[name] = self.next_mem
                self.next_mem += 32
            self.frames[f.name] = fr
        return self.frames[f.name]

    def functions(self, u: _Unit) -> None:
        done: set = set()
        while u.needed - done:
            name = sorted(u.needed - done)[0]
            done.add(name)
            f = self.c.functions[name]
            fr = self.frame(f)
            u.emit(f"fn_{name}:")
            # stack: [ret, a1 .. an]: the arguments go to their places in memory
            for pname, _ in reversed(f.params):
                u.emit(f"PUSH {fr[pname]}", "MSTORE")
            self.block(u, f, f.body)
            if f.returns is None:
                u.emit("JUMP")                    # falls off the end: back to the caller
            else:
                u.emit(f"PUSH @{u.revert_label('missing return')}", "JUMP")

    # ------------------------------------------------------------ statements
    def block(self, u: _Unit, f: Function, stmts: list, scope: dict | None = None) -> None:
        scope = dict(scope if scope is not None else self.frames[f.name])
        for s in stmts:
            self.statement(u, f, s, scope)

    def statement(self, u: _Unit, f: Function, s: Node, scope: dict) -> None:
        if isinstance(s, Let):
            if s.name in scope and s.name in dict(f.params):
                raise ScriptError(f"« {s.name} » est déjà un paramètre", s.line, s.col)
            if s.name in self.c.storage or s.name in self.c.maps or s.name in self.c.consts:
                raise ScriptError(f"« {s.name} » est déjà une variable du contrat", s.line, s.col)
            t = self.expr(u, f, s.expr, scope)
            if t is None:
                raise ScriptError("cette expression n'a pas de valeur", s.line, s.col)
            if s.type and s.type != t:
                raise ScriptError(f"« {s.name} » est {s.type}, l'expression est {t}", s.line, s.col)
            off = self.next_mem
            self.next_mem += 32
            scope[s.name] = off
            self._vtypes[(f.name, off)] = t
            u.emit(f"PUSH {off}", "MSTORE")
        elif isinstance(s, Assign):
            self.assign(u, f, s, scope)
        elif isinstance(s, If):
            other, end = self.label("else"), self.label("endif")
            self.cond(u, f, s.cond, scope)
            u.emit("ISZERO", f"PUSH @{other}", "JUMPI")
            self.block(u, f, s.then, scope)
            u.emit(f"PUSH @{end}", "JUMP", f"{other}:")
            if s.other:
                self.block(u, f, s.other, scope)
            u.emit(f"{end}:")
        elif isinstance(s, While):
            top, end = self.label("loop"), self.label("endloop")
            u.emit(f"{top}:")
            self.cond(u, f, s.cond, scope)
            u.emit("ISZERO", f"PUSH @{end}", "JUMPI")
            self.block(u, f, s.body, scope)
            u.emit(f"PUSH @{top}", "JUMP", f"{end}:")
        elif isinstance(s, Return):
            if f.name in ("init", "receive"):
                if s.expr is not None:
                    raise ScriptError(f"{f.name} ne renvoie rien", s.line, s.col)
                u.emit("STOP")
                return
            if (s.expr is None) != (f.returns is None):
                raise ScriptError(f"{f.name} renvoie " + (f.returns or "rien"), s.line, s.col)
            if s.expr is not None:
                t = self.expr(u, f, s.expr, scope)
                if t != f.returns:
                    raise ScriptError(f"{f.name} renvoie {f.returns}, pas {t}", s.line, s.col)
                u.emit("SWAP1")
            u.emit("JUMP")
        elif isinstance(s, Require):
            self.cond(u, f, s.cond, scope)
            u.emit("ISZERO", f"PUSH @{u.revert_label(s.message)}", "JUMPI")
        elif isinstance(s, Revert):
            u.emit(f"PUSH @{u.revert_label(s.message)}", "JUMP")
        elif isinstance(s, Emit):
            self.no_view(f, s, "émettre un événement")
            fields = self.c.events.get(s.event)
            if fields is None:
                raise ScriptError(f"événement inconnu « {s.event} »", s.line, s.col)
            if len(fields) != len(s.args):
                raise ScriptError(f"{s.event} attend {len(fields)} valeur(s)", s.line, s.col)
            for (fname, ftype), a in zip(fields, s.args):
                t = self.expr(u, f, a, scope)
                if t != ftype:
                    raise ScriptError(f"{s.event}.{fname} est {ftype}, pas {t}", a.line, a.col)
            self.to_scratch(u, len(fields), 0)
            topic = _h(f"{s.event}({','.join(t for _, t in fields)})")
            u.emit(f"PUSH 0x{topic.hex()}", f"PUSH {32 * len(fields)}", "PUSH 0", "LOG1")
        elif isinstance(s, ExprStmt):
            e = s.expr
            if not isinstance(e, Call):
                raise ScriptError("cette instruction ne fait rien", s.line, s.col)
            t = self.expr(u, f, e, scope)
            if e.name in ("transfer", "token_send", "nft_send"):
                u.emit("ISZERO", f"PUSH @{u.revert_label(e.name + ' failed')}", "JUMPI")
            elif t is not None:
                u.emit("POP")
        else:                                                   # pragma: no cover
            raise ScriptError("instruction inconnue", s.line, s.col)

    def no_view(self, f: Function, node: Node, what: str) -> None:
        if f.view:
            raise ScriptError(f"une fonction view ne peut pas {what}", node.line, node.col)

    def assign(self, u: _Unit, f: Function, s: Assign, scope: dict) -> None:
        target = s.target
        if s.op != "=":
            # x op= e  is  x = x op e
            expr = Binary(s.line, s.col, s.op[0], target, s.expr)
        else:
            expr = s.expr
        if isinstance(target, Name):
            name = target.name
            if name in scope:
                vt = self._vtypes.get((f.name, scope[name])) or dict(f.params).get(name)
                t = self.expr(u, f, expr, scope)
                if t != vt:
                    raise ScriptError(f"« {name} » est {vt}, l'expression est {t}", s.line, s.col)
                u.emit(f"PUSH {scope[name]}", "MSTORE")
            elif name in self.c.storage:
                self.no_view(f, s, "changer le stockage")
                slot, vt = self.c.storage[name]
                t = self.expr(u, f, expr, scope)
                if t != vt:
                    raise ScriptError(f"« {name} » est {vt}, l'expression est {t}", s.line, s.col)
                u.emit(f"PUSH {slot}", "SSTORE")
            else:
                raise ScriptError(f"on ne peut pas affecter « {name} »", s.line, s.col)
        else:
            self.no_view(f, s, "changer le stockage")
            if target.name not in self.c.maps:
                raise ScriptError(f"map inconnue « {target.name} »", s.line, s.col)
            _, _, vt = self.c.maps[target.name]
            t = self.expr(u, f, expr, scope)
            if t != vt:
                raise ScriptError(f"« {target.name} » contient des {vt}, pas des {t}", s.line, s.col)
            self.map_key(u, f, target, scope)
            u.emit("SSTORE")

    # ----------------------------------------------------------- expressions
    def cond(self, u: _Unit, f: Function, e: Node, scope: dict) -> None:
        t = self.expr(u, f, e, scope)
        if t != "bool":
            raise ScriptError(f"une condition doit être bool, pas {t}", e.line, e.col)

    def to_scratch(self, u: _Unit, n: int, first: int) -> None:
        """Move the n words on top of the stack to memory, word k at first + 32k."""
        for k in reversed(range(n)):
            u.emit(f"PUSH {first + 32 * k}", "MSTORE")

    def map_key(self, u: _Unit, f: Function, ix: Index, scope: dict) -> None:
        slot, keys, _ = self.c.maps[ix.name]
        if len(keys) != len(ix.keys):
            raise ScriptError(f"« {ix.name} » a {len(keys)} clé(s)", ix.line, ix.col)
        for kt, k in zip(keys, ix.keys):
            t = self.expr(u, f, k, scope)
            if t != kt:
                raise ScriptError(f"la clé de « {ix.name} » est {kt}, pas {t}", k.line, k.col)
        self.to_scratch(u, len(keys), 32)
        u.emit(f"PUSH {slot}", "PUSH 0", "MSTORE", f"PUSH {32 * (len(keys) + 1)}", "PUSH 0", "HASH")

    def expr(self, u: _Unit, f: Function, e: Node, scope: dict) -> str | None:
        if isinstance(e, Num):
            u.emit(f"PUSH {e.value}")
            return "u256"
        if isinstance(e, Bool):
            u.emit(f"PUSH {int(e.value)}")
            return "bool"
        if isinstance(e, Name):
            n = e.name
            if n in scope:
                u.emit(f"PUSH {scope[n]}", "MLOAD")
                return self._vtypes.get((f.name, scope[n])) or dict(f.params)[n]
            if n in self.c.storage:
                slot, t = self.c.storage[n]
                u.emit(f"PUSH {slot}", "SLOAD")
                return t
            if n in self.c.consts:
                t, ce = self.c.consts[n]
                if not isinstance(ce, (Num, Bool)):
                    raise ScriptError("une constante doit être un nombre ou true/false", ce.line, ce.col)
                ct = "bool" if isinstance(ce, Bool) else "u256"
                if ct != t and not (ct == "u256" and t == "address"):
                    raise ScriptError(f"la constante « {n} » est {t}", ce.line, ce.col)
                u.emit(f"PUSH {int(ce.value)}")
                return t
            if n in BUILTIN_VALUES:
                t, code = BUILTIN_VALUES[n]
                u.emit(*code)
                return t
            if n in self.c.maps:
                raise ScriptError(f"« {n} » est une map : écrire {n}[clé]", e.line, e.col)
            raise ScriptError(f"nom inconnu « {n} »", e.line, e.col)
        if isinstance(e, Index):
            if e.name not in self.c.maps:
                raise ScriptError(f"map inconnue « {e.name} »", e.line, e.col)
            self.map_key(u, f, e, scope)
            u.emit("SLOAD")
            return self.c.maps[e.name][2]
        if isinstance(e, Unary):
            t = self.expr(u, f, e.expr, scope)
            if t != "bool":
                raise ScriptError("« ! » s'applique à un bool", e.line, e.col)
            u.emit("ISZERO")
            return "bool"
        if isinstance(e, Binary):
            return self.binary(u, f, e, scope)
        if isinstance(e, Call):
            return self.call(u, f, e, scope)
        raise ScriptError("expression inconnue", e.line, e.col)       # pragma: no cover

    def binary(self, u: _Unit, f: Function, e: Binary, scope: dict) -> str:
        op = e.op
        if op in ("&&", "||"):
            end = self.label("sc")
            if self.expr(u, f, e.left, scope) != "bool":
                raise ScriptError(f"« {op} » s'applique à des bool", e.line, e.col)
            u.emit("DUP1")
            if op == "&&":
                u.emit("ISZERO")
            u.emit(f"PUSH @{end}", "JUMPI", "POP")
            if self.expr(u, f, e.right, scope) != "bool":
                raise ScriptError(f"« {op} » s'applique à des bool", e.line, e.col)
            u.emit(f"{end}:")
            return "bool"
        # right first, so the left operand is on top: the machine takes a op b, a on top
        tr = self.expr(u, f, e.right, scope)
        tl = self.expr(u, f, e.left, scope)
        if op in ("==", "!="):
            if tl != tr or tl is None:
                raise ScriptError(f"on ne compare pas {tl} et {tr}", e.line, e.col)
            u.emit("EQ", *(["ISZERO"] if op == "!=" else []))
            return "bool"
        if tl != "u256" or tr != "u256":
            raise ScriptError(f"« {op} » s'applique à des u256, pas {tl} et {tr}", e.line, e.col)
        if op == "<":
            u.emit("LT")
        elif op == ">":
            u.emit("GT")
        elif op == "<=":
            u.emit("GT", "ISZERO")
        elif op == ">=":
            u.emit("LT", "ISZERO")
        else:
            ovf = f"PUSH @{u.revert_label('overflow')}"
            if op == "+":                                   # [b, a] -> a + b
                u.emit("DUP1", "SWAP2", "ADD", "DUP1", "SWAP2", "GT", ovf, "JUMPI")
            elif op == "-":                                 # [b, a] -> a - b
                u.emit("DUP2", "DUP2", "LT", ovf, "JUMPI", "SUB")
            elif op == "*":                                 # [b, a] -> a * b
                u.emit("DUP2", "DUP2", "MUL", "SWAP2", "DUP2", "DUP4", "DIV", "EQ",
                       "SWAP1", "ISZERO", "OR", "ISZERO", ovf, "JUMPI")
            else:                                           # / %
                u.emit("DUP2", "ISZERO", f"PUSH @{u.revert_label('division by zero')}", "JUMPI",
                       "DIV" if op == "/" else "MOD")
            return "u256"
        return "bool"

    def call(self, u: _Unit, f: Function, e: Call, scope: dict) -> str | None:
        n = e.name
        if n in self.c.functions:
            g = self.c.functions[n]
            if f.view and not g.view:
                raise ScriptError(f"une fonction view ne peut appeler que des view ({n})", e.line, e.col)
            if len(e.args) != len(g.params):
                raise ScriptError(f"{n} attend {len(g.params)} argument(s)", e.line, e.col)
            back = self.label("ret")
            u.emit(f"PUSH @{back}")
            for (pname, pt), a in zip(g.params, e.args):
                t = self.expr(u, f, a, scope)
                if t != pt:
                    raise ScriptError(f"{n}({pname}) attend {pt}, pas {t}", a.line, a.col)
            u.emit(f"PUSH @fn_{n}", "JUMP", f"{back}:")
            u.needed.add(n)
            return g.returns
        if n not in BUILTIN_FUNCS:
            raise ScriptError(f"fonction inconnue « {n} »", e.line, e.col)
        params, result, code, changes = BUILTIN_FUNCS[n]
        if changes:
            self.no_view(f, e, f"appeler {n}")
        if n == "hash":
            if not 1 <= len(e.args) <= MAX_WORDS:
                raise ScriptError(f"hash prend de 1 à {MAX_WORDS} valeurs", e.line, e.col)
            for a in e.args:
                if self.expr(u, f, a, scope) is None:
                    raise ScriptError("cette expression n'a pas de valeur", a.line, a.col)
            self.to_scratch(u, len(e.args), 0)
            u.emit(f"PUSH {32 * len(e.args)}", "PUSH 0", "HASH")
            return "u256"
        if n in ("address", "u256"):
            if len(e.args) != 1:
                raise ScriptError(f"{n}(...) prend une valeur", e.line, e.col)
            t = self.expr(u, f, e.args[0], scope)
            if t is None:
                raise ScriptError("cette expression n'a pas de valeur", e.line, e.col)
            if n == "address" and t == "bool":
                raise ScriptError("un bool n'est pas une adresse", e.line, e.col)
            return n
        if len(e.args) != len(params):
            raise ScriptError(f"{n} attend {len(params)} argument(s)", e.line, e.col)
        # the machine pops the first argument first: push them last to first
        for pt, a in reversed(list(zip(params, e.args))):
            t = self.expr(u, f, a, scope)
            if t != pt:
                raise ScriptError(f"{n} attend {pt}, pas {t}", a.line, a.col)
        u.emit(code)
        return result


def _always_returns(stmts: list) -> bool:
    for s in stmts:
        if isinstance(s, (Return, Revert)):
            return True
        if isinstance(s, If) and s.other is not None and _always_returns(s.then) \
                and _always_returns(s.other):
            return True
    return False


# ------------------------------------------------------------------- results
@dataclass
class Compiled:
    name: str
    runtime: bytes
    init: bytes
    abi: dict
    asm_runtime: str
    asm_init: str

    def call_data(self, function: str, *args) -> bytes:
        """The data of a call to `function` with `args` (ints, bools or 32-byte
        addresses)."""
        f = self.abi["functions"].get(function)
        if f is None:
            raise ScriptError(f"fonction publique inconnue « {function} »")
        return bytes.fromhex(f["selector"]) + _encode(f["params"], args, function)

    def init_args(self, *args) -> bytes:
        return _encode(self.abi["init"], args, "init")

    def package(self) -> dict:
        """Everything a wallet needs to deploy and call the contract by name: its
        description (functions, selectors, events) and its code (.contrat.json)."""
        return {"format": "regam-contrat/1", "abi": self.abi, "runtime": self.runtime.hex(),
                "init": self.init.hex()}

    def topic(self, event: str) -> bytes:
        return bytes.fromhex(self.abi["events"][event]["topic"])


def _encode(params: list, args: tuple, what: str) -> bytes:
    if len(params) != len(args):
        raise ScriptError(f"{what} attend {len(params)} argument(s), {len(args)} donné(s)")
    out = b""
    for (name, typ), a in zip(params, args):
        if isinstance(a, bool):
            if typ != "bool":
                raise ScriptError(f"{what}({name}) est {typ}")
            a = int(a)
        if isinstance(a, (bytes, bytearray)):
            if len(a) != 32:
                raise ScriptError(f"{what}({name}) : 32 octets attendus")
            a = int.from_bytes(a, "big")
        if not isinstance(a, int) or not 0 <= a < 1 << 256 or (typ == "bool" and a > 1):
            raise ScriptError(f"{what}({name}) : valeur refusée {a!r}")
        out += a.to_bytes(32, "big")
    return out


def compile_script(source: str) -> Compiled:
    """Compile a REGAM Script program. Raises ScriptError with the line of the mistake."""
    c = Parser(tokenize(source)).contract()
    for f in list(c.functions.values()) + [x for x in (c.init, c.receive) if x]:
        if f.returns and not _always_returns(f.body):
            raise ScriptError(f"{f.name} doit se terminer par return sur tous ses chemins", f.line)
    if not any(f.public for f in c.functions.values()) and not c.receive:
        raise ScriptError("le contrat n'a ni fonction pub ni receive : personne ne pourrait l'appeler")
    gen = Codegen(c)
    for f in c.functions.values():
        gen.frame(f)
        for name, typ in f.params:
            gen._vtypes[(f.name, gen.frames[f.name][name])] = typ
    if c.init:
        gen.frame(c.init)
        for name, typ in c.init.params:
            gen._vtypes[("init", gen.frames["init"][name])] = typ
    asm_runtime = gen.runtime()
    asm_init = gen.init_code() if c.init else ""
    abi = {
        "contract": c.name, "language": f"REGAM Script {VERSION}",
        "functions": {f.name: {"selector": f"{selector_of(f.signature):08x}",
                               "signature": f.signature, "params": f.params,
                               "returns": f.returns, "payable": f.payable, "view": f.view,
                               "token_payable": f.token_payable,
                               "nft_payable": f.nft_payable}
                      for f in c.functions.values() if f.public},
        # True: the code uses the instructions of the rule CALL_TOKENS, and runs only
        # on a network that has it.
        "call_tokens": gen.joins_tokens,
        # True: the code uses the instructions of the rule CONTRACT_NFTS (a piece
        # joined to a call, nft_owner, nft_send), and runs only on a network that has it.
        "contract_nfts": any(word in NFT_OPS for word in (asm_runtime + " " + asm_init).split()),
        "init": c.init.params if c.init else [],
        "receive": c.receive is not None,
        "events": {name: {"topic": _h(f"{name}({','.join(t for _, t in fields)})").hex(),
                          "fields": fields}
                   for name, fields in c.events.items()},
    }
    return Compiled(c.name, assemble(asm_runtime), assemble(asm_init) if asm_init else b"", abi,
                    asm_runtime, asm_init)
