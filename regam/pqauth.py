"""Post-quantum proof of a node's identity, on top of the Noise handshake.

The handshake (noise.py) already keeps the traffic secret from a future quantum
computer: its session keys mix X25519 and ML-KEM-768. What it did not do is prove WHO
answers: a node proved its identity with its X25519 key alone, and a quantum computer
that finds that private key from the public one could pose as the node during a live
connection. This module adds the second proof, with the signature algorithm the chain
already uses for transactions and votes (ML-DSA-65, NIST FIPS 204).

The scheme is hybrid, as the key exchange is: a node keeps its X25519 node key, which
stays its name on the network ("nodekey@host:port"), and adds an ML-DSA-65 key. To pose
as a node one must now break BOTH.

  - In the handshake message that carries its X25519 key, a node adds a payload:
        version (1 byte, 0x01) | ML-DSA public key (1 + 1952 bytes) | signature (3309 bytes)
    The signature covers the hash of everything exchanged so far in THIS handshake (both
    one-time keys, the ML-KEM ciphertext, the network it belongs to), the signer's role
    and its X25519 key. A proof recorded in one connection is useless in another, and a
    man in the middle who changes one byte makes the two sides sign different hashes.
  - A node remembers which ML-DSA key each node key came with (its fingerprint, 32
    bytes), in `pq_pins.json`: the pins the operator fixed (`regam pq --fixer`, from the
    identity cards of the nodes) and the pins the node learned at a first connection.
    The file is the reference: the node looks at it at every connection.
  - Three cases must not be confused:
        an INVALID proof (a payload of the wrong size, a key that does not decode, a
            signature that does not verify): the handshake fails, in every mode. No
            honest node sends one;
        NO proof (an empty payload, as a node of an older version sends);
        a VALID proof of ANOTHER key than the one kept for that node key.
  - What a node does in the last two cases is its mode (`decide`, the same table in
    Python and in Rust):
        learn     accepted, both. A line in the log when it proves another key or no
                  longer proves the one kept; what is kept does not change. `learn`
                  refuses nobody and therefore protects nothing: an attacker has only
                  to send no proof. It is the mode for updating a network;
        pinned    refused when a fingerprint is kept for that node key and the peer
                  sends no proof or another key. A node key for which nothing is kept
                  is still accepted without proof: `pinned` protects the peers whose
                  fingerprint is kept, and only them;
        required  refused without proof, whoever it is; refused with another key than
                  the one kept. A first proof from an unknown node key is accepted: it
                  says that this node holds that key, not WHO it is.

What this gives depends on two things the operator decides (docs/AUTHENTIFICATION-PQ.md):
the mode, and how the first fingerprint of a node was obtained. A pin learned at a first
connection is trust on first use; a pin fixed from an identity card signed by the
validator's own ML-DSA key is not.

Nothing here changes what protects the ledger: every transaction, vote and block is
verified by its own ML-DSA signature on arrival, whatever the link it came by.

Author: Aziz Mernissi.
"""
from __future__ import annotations

import json
import os
import secrets
import stat
import time
from dataclasses import dataclass

try:
    import fcntl
except ImportError:            # Windows: no lock between a node and the command (one writer is assumed)
    fcntl = None

from .crypto import PUB_LEN, SIG_LEN, KeyPair, address_from_pub, h, verify

PROOF_VERSION = 1
PROOF_LEN = 1 + PUB_LEN + SIG_LEN
FINGERPRINT_LEN = 32
NODE_KEY_LEN = 32
LEARN, PINNED, REQUIRED = "learn", "pinned", "required"
MODES = (LEARN, PINNED, REQUIRED)
MAX_LEARNED = 4_096               # learned pins of ordinary peers; configured and allowed peers are not counted
PINS_VERSION = 2                  # the format of pq_pins.json
MAX_FILE = 4 * 1024 * 1024        # no file of a node's folder read here is larger
CARD_PREFIX = "regam-pq1"         # an identity card (`regam pq --fiche`)
_TAG_PROOF = b"regam/p2p/pq1"     # what a proof signs
_TAG_ID = b"regam/p2p/pqid"       # the fingerprint of a node's ML-DSA key
_TAG_CARD = b"regam/p2p/fiche"    # what a validator signs on the identity card of its node
_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)


class ProofError(ValueError):
    """A peer sent a proof that is not one: wrong size, wrong version, bad signature."""


class FileError(ValueError):
    """A file of the node's folder cannot be read or must not be written. Its text is
    for the operator."""


class RotationNeeded(ValueError):
    """`Pins.fix` was given another fingerprint for node keys that have one already.
    `node_keys`: which ones."""

    def __init__(self, node_keys: list[bytes]) -> None:
        super().__init__("another fingerprint is already kept for these node keys")
        self.node_keys = node_keys


# ------------------------------------------------------------------ files, safely

def read_small(path: str) -> bytes | None:
    """The bytes of a file of the node's folder. None if there is no such file. A link, a
    directory, a device or a huge file is refused: never followed, never read."""
    try:
        fd = os.open(path, os.O_RDONLY | _NOFOLLOW)
    except FileNotFoundError:
        return None
    except OSError as e:
        raise FileError(f"{path} : lecture refusée ({e.strerror or e}) ; un lien n'est jamais suivi") from e
    with os.fdopen(fd, "rb") as f:
        info = os.fstat(f.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise FileError(f"{path} n'est pas un fichier ordinaire")
        if info.st_size > MAX_FILE:
            raise FileError(f"{path} est trop gros ({info.st_size} octets)")
        return f.read(MAX_FILE + 1)


def write_atomic(path: str, data: bytes, mode: int | None = None) -> None:
    """Replace `path` by a file holding `data`, entirely or not at all.

    The new content is written under a name nobody can guess, created by this call alone
    (never an existing file, never through a link), synced to the disk, then renamed over
    `path`. `mode`: the rights of the file; by default those of the file it replaces, or
    owner-only. The owner is whoever runs this: `regam pq` gives up root first
    (`drop_privileges`), so nothing here changes an owner."""
    folder, name = os.path.split(os.path.abspath(path))
    try:
        before = os.lstat(path)
    except FileNotFoundError:
        before = None
    if before is not None and not stat.S_ISREG(before.st_mode):
        raise FileError(f"{path} n'est pas un fichier ordinaire (un lien ?) : rien n'a été écrit")
    if mode is None:
        mode = stat.S_IMODE(before.st_mode) & 0o777 if before is not None else 0o600
    tmp = os.path.join(folder, f".{name}.{os.getpid()}.{secrets.token_hex(8)}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "wb") as f:
            if hasattr(os, "fchmod"):
                os.fchmod(f.fileno(), mode)
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    try:                                   # the rename itself reaches the disk
        fd = os.open(folder, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError:
        pass


class _Lock:
    """One writer of a file at a time, between a node and `regam pq`: an advisory lock on
    `<path>.lock`, the same file the Rust node locks. Waits `wait` seconds at most."""

    def __init__(self, path: str, wait: float) -> None:
        self.path, self.wait, self.fd = path + ".lock", wait, None

    def __enter__(self) -> "_Lock":
        if fcntl is None:
            return self
        self.fd = os.open(self.path, os.O_RDWR | os.O_CREAT | _NOFOLLOW, 0o600)
        deadline = time.monotonic() + self.wait
        while True:
            try:
                fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return self
            except OSError:
                if time.monotonic() >= deadline:
                    os.close(self.fd)
                    self.fd = None
                    raise TimeoutError(f"{self.path} est tenu par un autre programme")
                time.sleep(0.01)

    def __exit__(self, *_) -> None:
        if self.fd is not None:
            try:
                fcntl.flock(self.fd, fcntl.LOCK_UN)
            finally:
                os.close(self.fd)
                self.fd = None


def drop_privileges(home: str) -> bool:
    """Least privilege for `regam pq`. Launched as root on a folder that belongs to the
    node's own user, the command becomes that user, for good, before it reads or writes
    anything: whatever that user planted in its folder (a link, a file with a chosen
    name) is then met with that user's rights only, never root's. True if it did.

    A folder that root owns but others may write is refused: nothing can make it safe."""
    if not hasattr(os, "geteuid") or os.geteuid() != 0:
        return False
    try:
        info = os.lstat(home)
    except OSError as e:
        raise FileError(f"{home} : {e.strerror or e}") from e
    if not stat.S_ISDIR(info.st_mode):
        raise FileError(f"{home} n'est pas un dossier (un lien ?)")
    if info.st_uid == 0:
        if info.st_mode & 0o022:
            raise FileError(f"{home} appartient à root mais d'autres comptes peuvent y écrire : "
                            f"corrige ses droits (chmod 700 {home}) avant d'y lancer cette commande")
        return False
    os.setgroups([])
    os.setgid(info.st_gid)
    os.setuid(info.st_uid)
    if os.geteuid() != info.st_uid or os.getuid() != info.st_uid or os.getegid() != info.st_gid:
        raise FileError("impossible de quitter les droits de root : rien n'a été fait")
    os.umask(0o077)
    return True


# ----------------------------------------------------------------- the node's key

def load_or_create_key(path: str) -> KeyPair:
    """The node's ML-DSA key for the network, next to node_key.json. It signs handshakes
    only: it holds no coins and casts no vote."""
    try:
        raw = read_small(path)
        if raw is not None:
            return KeyPair.from_seed(bytes.fromhex(json.loads(raw)["private_key"]))
    except (OSError, ValueError, TypeError, KeyError) as e:
        # Never replaced by a new key in silence: the other nodes remember this one.
        raise FileError(f"{path} est illisible ({e!r}) : remets ce fichier depuis ta sauvegarde. Ne le "
                        "retire que si elle est perdue : le nœud en créera une autre, et les autres "
                        "nœuds devront recevoir sa nouvelle fiche (regam pq --fixer --rotation)") from e
    key = KeyPair.generate()
    write_key(path, key)
    return key


def write_key(path: str, key: KeyPair) -> None:
    """A new key file, readable by its owner only. Never over an existing file."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump({"public_key": key.public.hex(), "fingerprint": fingerprint(key.public).hex(),
                   "private_key": key.seed().hex()}, f, indent=2)
        f.flush()
        os.fsync(f.fileno())


def fingerprint(public: bytes) -> bytes:
    """The 32 bytes a node is remembered by."""
    return h(_TAG_ID, public)


# ------------------------------------------------------------------------ the proof

def _signed(initiator: bool, transcript: bytes, node_key: bytes) -> bytes:
    """What a proof signs: the signer's role, the hash of the handshake so far, and the
    X25519 node key the proof vouches for."""
    return h(_TAG_PROOF, b"\x01" if initiator else b"\x00", transcript, node_key)


def make_proof(key: KeyPair, initiator: bool, transcript: bytes, node_key: bytes) -> bytes:
    """`initiator`: the role of the node that signs. `node_key`: its X25519 public key."""
    return bytes([PROOF_VERSION]) + key.public + key.sign(_signed(initiator, transcript, node_key))


def check_proof(payload: bytes, initiator: bool, transcript: bytes, node_key: bytes) -> bytes | None:
    """The ML-DSA public key `payload` proves, for the peer whose role is `initiator`
    and whose X25519 key is `node_key`. None when the peer sent no payload at all (an
    older node). A payload that is not a valid proof raises ProofError: it is never
    taken for "no proof"."""
    if not payload:
        return None
    if len(payload) != PROOF_LEN or payload[0] != PROOF_VERSION:
        raise ProofError("malformed post-quantum proof")
    public, signature = payload[1:1 + PUB_LEN], payload[1 + PUB_LEN:]
    if not verify(public, _signed(initiator, transcript, node_key), signature):
        raise ProofError("invalid post-quantum proof")
    return public


# ------------------------------------------------------- what a node decides of a peer

ACCEPT, ACCEPT_WARN, ACCEPT_OTHER_KEY, REFUSE_NO_PROOF, REFUSE_WITHDRAWN, REFUSE_OTHER_KEY = (
    "accept", "accept-warn", "accept-other-key", "refuse-no-proof", "refuse-withdrawn", "refuse-other-key")
ACCEPTED = (ACCEPT, ACCEPT_WARN, ACCEPT_OTHER_KEY)


def decide(mode: str, pinned: bytes | None, proved: bytes | None) -> str:
    """The one rule both implementations apply (pqauth.rs: `decide`), once the proof, if
    any, has been verified. `pinned`: the fingerprint kept for that node key, if any;
    `proved`: the fingerprint of the key it has just proved, None if it sent no proof.

      it proved a key, none is kept          accept (and the node may remember it)
      it proved the key that is kept         accept
      it proved another key, pinned/required refuse
      it proved another key, learn           accept, with a line in the log; the key kept stays
      no proof, mode required                refuse
      no proof, a key is kept, pinned        refuse
      no proof, a key is kept, learn         accept, with a line in the log
      no proof, none is kept                 accept (learn and pinned)

    `learn` refuses nobody: it accepts a peer with no proof at all, so refusing one that
    proves another key would stop no attacker (he sends no proof) and could only cut off
    an honest node that lost its key file. `learn` observes and remembers; `pinned` and
    `required` protect."""
    if proved is not None:
        if pinned is None or pinned == proved:
            return ACCEPT
        return ACCEPT_OTHER_KEY if mode == LEARN else REFUSE_OTHER_KEY
    if mode == REQUIRED:
        return REFUSE_NO_PROOF
    if pinned is None:
        return ACCEPT
    return REFUSE_WITHDRAWN if mode == PINNED else ACCEPT_WARN


# -------------------------------------------------------------- what a node remembers

def _pins_of(raw, what: str) -> dict[bytes, bytes]:
    if not isinstance(raw, dict):
        raise ValueError(f"{what} : une table est attendue")
    pins = {}
    for node_key, pin in raw.items():
        try:
            node_key, pin = bytes.fromhex(node_key), bytes.fromhex(pin)
        except (ValueError, TypeError) as e:
            raise ValueError(f"{what} : clés de nœud et empreintes s'écrivent en hexadécimal") from e
        if len(node_key) != NODE_KEY_LEN or len(pin) != FINGERPRINT_LEN:
            raise ValueError(f"{what} : une clé de nœud et une empreinte font 32 octets chacune")
        pins[node_key] = pin
    return pins


def decode_pins(raw: bytes) -> tuple[dict[bytes, bytes], dict[bytes, bytes]]:
    """(fixed, learned) from the bytes of pq_pins.json. Version 2:
        {"version": 2, "fixed": {node key: fingerprint}, "learned": {node key: fingerprint}}
    The file of version 0.9.4, a bare table of learned pins, is still read. Anything
    else raises ValueError: an entry that cannot be read is never dropped in silence."""
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("une table est attendue")
    if "version" not in data:
        return {}, _pins_of(data, "empreintes")
    if data["version"] != PINS_VERSION or isinstance(data["version"], bool):
        raise ValueError(f"version {data['version']!r} inconnue de ce programme (il connaît la {PINS_VERSION})")
    if set(data) - {"version", "fixed", "learned"}:
        raise ValueError("champs inconnus : " + ", ".join(sorted(set(data) - {"version", "fixed", "learned"})))
    fixed, learned = _pins_of(data.get("fixed", {}), "fixed"), _pins_of(data.get("learned", {}), "learned")
    if set(fixed) & set(learned):
        raise ValueError("une clé de nœud est à la fois dans fixed et dans learned")
    return fixed, learned


def encode_pins(fixed: dict[bytes, bytes], learned: dict[bytes, bytes]) -> bytes:
    table = lambda pins: {k.hex(): v.hex() for k, v in sorted(pins.items())}
    return (json.dumps({"version": PINS_VERSION, "fixed": table(fixed), "learned": table(learned)},
                       indent=1) + "\n").encode()


class Pins:
    """Which ML-DSA key (its fingerprint) each node key came with. Three origins, the
    first that speaks wins:

      config   written by the operator in config.json (`pq_pins`); read when the node starts;
      fixed    written by the operator's command in pq_pins.json (`regam pq --fixer`);
      learned  kept by the node at the first connection where a node key showed a proof.

    pq_pins.json is the reference, for the node as for the command: the node looks at it
    again at every connection (`refresh`: one `stat`, and a read when the file changed),
    so what the operator fixes or removes counts at once, without a restart. Every
    change is made under a lock, on what the file holds at that moment, and replaces the
    file entirely or not at all (`write_atomic`).

    `priority`: the node keys the limit of MAX_LEARNED does not apply to (the configured
    peers and the allowed ones): strangers can never take their place.
    `report`: called with one line for the log when the file cannot be read or written;
    the node then goes on with what it has in memory, and tries again."""

    RETRY = 30.0            # seconds between two attempts to write what could not be written

    def __init__(self, path: str | None = None, config: dict[bytes, bytes] | None = None,
                 report=None, wait: float = 0.5) -> None:
        self.path, self.report, self.wait = path, report, wait
        self.config = dict(config or {})
        for node_key, pin in self.config.items():
            if len(node_key) != NODE_KEY_LEN or len(pin) != FINGERPRINT_LEN:
                raise ValueError("a post-quantum pin is a node key and a fingerprint of 32 bytes each")
        self.priority: set[bytes] = set()
        self.unsaved: dict[bytes, bytes] = {}       # learned, kept in memory, not on the disk yet
        self._stamp = None                          # the file as it was when last read
        self._told: set[str] = set()
        self._tried = 0.0
        self.fixed, self.learned = self._read()     # FileError: the node does not start

    # ---- reading
    def _stat(self):
        try:
            info = os.stat(self.path, follow_symlinks=False)
        except FileNotFoundError:
            return None
        return info.st_mtime_ns, info.st_size, info.st_ino

    def _read(self) -> tuple[dict[bytes, bytes], dict[bytes, bytes]]:
        """(fixed, learned) as the file holds them now."""
        if not self.path:
            return {}, {}
        try:
            stamp = self._stat()
            raw = read_small(self.path)
            pins = decode_pins(raw) if raw is not None else ({}, {})
        except FileError:
            raise
        except (OSError, ValueError) as e:
            # A damaged file must not silently forget who is who: the operator decides.
            raise FileError(f"{self.path} est illisible ({e}) : répare ce fichier ou retire-le ; sans "
                            "lui, le nœud réapprend les clés post-quantiques de ses pairs") from e
        self._stamp = stamp
        return pins

    def get(self, node_key: bytes) -> bytes | None:
        for pins in (self.config, self.fixed, self.learned):
            if node_key in pins:
                return pins[node_key]
        return None

    def origin(self, node_key: bytes) -> str | None:
        """"config", "fixed" or "learned": where the pin of `node_key` comes from."""
        for name, pins in (("config", self.config), ("fixed", self.fixed), ("learned", self.learned)):
            if node_key in pins:
                return name
        return None

    def refresh(self) -> None:
        """Take what the file holds now, if it changed since it was last read. Called by
        the node before it decides anything about a peer. A file that cannot be read
        changes nothing: what the node had in memory stays, and a line says so."""
        if not self.path:
            return
        try:
            if self._stat() != self._stamp:
                fixed, learned = self._read()
                for node_key, pin in list(self.unsaved.items()):
                    if node_key in fixed or node_key in learned:
                        del self.unsaved[node_key]          # the file knows better
                    else:
                        learned[node_key] = pin
                self.fixed, self.learned = fixed, learned
            self._fine("lecture")
        except (FileError, OSError) as e:
            self._tell("lecture", f"{e} Le nœud garde ce qu'il avait en mémoire.")
        if self.unsaved and time.monotonic() - self._tried >= self.RETRY:
            self._change(lambda fixed, learned: True)        # only writes what was not written

    # ---- changing
    def room(self, node_key: bytes, learned: dict[bytes, bytes] | None = None) -> bool:
        """May `node_key` be learned? Always for a configured or allowed peer; for any
        other, while fewer than MAX_LEARNED ordinary peers are remembered."""
        if node_key in self.priority:
            return True
        learned = self.learned if learned is None else learned
        return sum(1 for k in learned if k not in self.priority) < MAX_LEARNED

    def learn(self, node_key: bytes, pin: bytes) -> bool:
        """Remember `pin` for a node key that has none. False if it has one (in memory or
        in the file, where the operator may just have fixed it) or if there is no room.
        When the file cannot be written the pin is kept in memory, a line says so, and it
        is written at a later attempt: True all the same."""
        if self.get(node_key) is not None or not self.room(node_key):
            return False

        def add(fixed, learned) -> bool:
            if node_key in fixed or node_key in learned or not self.room(node_key, learned):
                return False
            learned[node_key] = pin
            return True

        if not self.path:
            return add(self.fixed, self.learned)
        done = self._change(add)
        if done is None:                   # not written: in memory until the next attempt
            self.learned[node_key] = self.unsaved[node_key] = pin
            return True
        return done

    def fix(self, pins: dict[bytes, bytes], rotation: bool = False) -> list[bytes]:
        """The operator's command: keep `pins` as fixed. A node key that has another
        fingerprint already (fixed or learned) is a change of key: RotationNeeded unless
        `rotation`. Returns the node keys whose pin changed. Raises OSError or FileError
        when the file cannot be written: nothing is changed then."""
        changed: list[bytes] = []

        def put(fixed, learned) -> bool:
            other = [k for k, v in pins.items() if (fixed.get(k) or learned.get(k) or v) != v]
            if other and not rotation:
                raise RotationNeeded(other)
            for node_key, pin in pins.items():
                if fixed.get(node_key) != pin or node_key in learned:
                    changed.append(node_key)
                fixed[node_key] = pin
                learned.pop(node_key, None)
            return bool(changed)

        self._change(put, strict=True)
        return changed

    def forget(self, node_key: bytes) -> str | None:
        """The operator's command: remove what the file keeps for `node_key`. Returns
        "fixed" or "learned" (where it was), None if there was nothing. Raises like `fix`."""
        where: list[str] = []

        def drop(fixed, learned) -> bool:
            for name, pins in (("fixed", fixed), ("learned", learned)):
                if pins.pop(node_key, None) is not None:
                    where.append(name)
            return bool(where)

        self._change(drop, strict=True)
        self.unsaved.pop(node_key, None)
        return where[0] if where else None

    def _change(self, edit, strict: bool = False):
        """Under the lock: read the file, apply `edit(fixed, learned)`, write the result,
        with whatever this node could not write before. Returns what `edit` returned.
        When the file cannot be read or written: raises if `strict` (the command),
        else says so in a line and returns None (the node goes on)."""
        self._tried = time.monotonic()
        try:
            with _Lock(self.path, self.wait):
                fixed, learned = self._read()
                late = {k: v for k, v in self.unsaved.items() if k not in fixed and k not in learned}
                learned.update(late)
                done = edit(fixed, learned)
                if done or late:
                    write_atomic(self.path, encode_pins(fixed, learned))
                    self._stamp = self._stat()
                self.fixed, self.learned, self.unsaved = fixed, learned, {}
        except RotationNeeded:
            raise
        except (FileError, OSError) as e:
            if strict:
                raise
            self._tell("écriture", f"{self.path} : écriture impossible ({e}). Les empreintes apprises "
                       "restent en mémoire ; le nœud réessaiera.")
            return None
        self._fine("écriture")
        return done

    def _tell(self, what: str, text: str) -> None:
        """One line for the log, once until things are fine again."""
        if what not in self._told:
            self._told.add(what)
            if self.report is not None:
                self.report(text)

    def _fine(self, what: str) -> None:
        if what in self._told:
            self._told.discard(what)
            if self.report is not None:
                self.report(f"{self.path} : {what} de nouveau possible")


def parse_pins(raw: dict) -> dict[bytes, bytes]:
    """The pins of a configuration file: {"node key hex": "fingerprint hex"}."""
    try:
        return _pins_of(dict(raw or {}), "pq_pins")
    except (TypeError, ValueError) as e:
        raise ValueError(str(e) if "pq_pins" in str(e) else f"pq_pins : {e}") from e


# ------------------------------------------------------------------ identity cards

@dataclass(frozen=True)
class Card:
    """The identity card of a node: its node key and the fingerprint of its ML-DSA key.
    `signer`: the public key of the validator that signed it, None for a card without
    signature (a node that is not a validator, or `--courte`)."""
    node_key: bytes
    pin: bytes
    signer: bytes | None = None

    @property
    def address(self) -> bytes | None:
        return address_from_pub(self.signer) if self.signer is not None else None


def card_digest(genesis_hash: bytes, node_key: bytes, pin: bytes) -> bytes:
    """What a validator signs on the card of its node: this network, this node key, this
    fingerprint. Its tag is its own: a card can be taken for no vote and no transaction."""
    return h(_TAG_CARD, genesis_hash, node_key, pin)


def make_card(node_key: bytes, pin: bytes, genesis_hash: bytes | None = None,
              validator: KeyPair | None = None) -> str:
    """One line: `regam-pq1 <node key> <fingerprint>`, then, signed by `validator` (the
    ML-DSA key the chain knows it by): ` <its public key> <its signature>`."""
    line = f"{CARD_PREFIX} {node_key.hex()} {pin.hex()}"
    if validator is not None:
        signature = validator.sign(card_digest(genesis_hash, node_key, pin))
        line += f" {validator.public.hex()} {signature.hex()}"
    return line


def parse_card(line: str, genesis_hash: bytes) -> Card:
    """The card written on `line`. ValueError if it is not one, or if its signature is
    not the signature of this node key and this fingerprint on this network."""
    words = line.split()
    if len(words) not in (3, 5) or words[0] != CARD_PREFIX:
        raise ValueError("ce n'est pas une fiche (regam-pq1 <clé de nœud> <empreinte> [<clé publique> <signature>])")
    try:
        node_key, pin, *rest = (bytes.fromhex(w) for w in words[1:])
    except ValueError as e:
        raise ValueError("fiche : de l'hexadécimal est attendu") from e
    if len(node_key) != NODE_KEY_LEN or len(pin) != FINGERPRINT_LEN:
        raise ValueError("fiche : la clé de nœud et l'empreinte font 32 octets chacune")
    if not rest:
        return Card(node_key, pin)
    public, signature = rest
    if len(public) != PUB_LEN or len(signature) != SIG_LEN \
            or not verify(public, card_digest(genesis_hash, node_key, pin), signature):
        raise ValueError(f"fiche du nœud {node_key.hex()[:16]}… : SIGNATURE FAUSSE (ou fiche d'un autre réseau)")
    return Card(node_key, pin, public)


def parse_cards(text: str, genesis_hash: bytes) -> list[Card]:
    """The cards of a file, one per line; empty lines and lines starting with # are
    skipped. ValueError at the first line that is not a valid card, or if a node key
    appears twice with two fingerprints."""
    cards: dict[bytes, Card] = {}
    for number, line in enumerate(text.splitlines(), 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        try:
            card = parse_card(line, genesis_hash)
        except ValueError as e:
            raise ValueError(f"ligne {number} : {e}") from e
        known = cards.get(card.node_key)
        if known is not None and known.pin != card.pin:
            raise ValueError(f"ligne {number} : deux empreintes pour le nœud {card.node_key.hex()[:16]}…")
        if known is None or card.signer is not None:
            cards[card.node_key] = card
    return list(cards.values())
