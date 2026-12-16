#!/usr/bin/env python3
"""Contrôle des tests, pas test : chaque contrôle ajouté par la version 0.9.5 est retiré du
code, un à la fois, et les tests qui le concernent sont relancés. Ils doivent ÉCHOUER.
Un contrôle qu'on peut retirer sans qu'aucun test le voie n'est pas testé.

    python3 tests/controles_retires.py python      les contrôles du nœud Python et de la commande
    python3 tests/controles_retires.py rust        ceux du nœud Rust (chacun le reconstruit)

Une ligne par contrôle : « vu » si un test a échoué, « PAS VU » sinon. Compter dix minutes
en tout.

Ce programme MODIFIE le code le temps de chaque essai, puis le remet tel qu'il était. Il
refuse de démarrer si le dépôt a des changements en cours, et il ne faut rien lancer
d'autre dans ce dépôt pendant qu'il tourne. S'il est interrompu : `git checkout regam rust`
remet tout en place.

Auteur : Aziz Mernissi
"""
import os
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PQ = "tests/test_pqauth.py"
CMD = "tests/test_bascule_pq.py"
DISPO = "tests/test_pq_disponibilite.py"
CMD_K = "command or cards or root or wrong"
FILES = [[PQ], [CMD, "-k", CMD_K]]          # the unit and node tests, then the command's own tests

PYTHON = [
    # (name, file, old, new, pytest arguments)
    ("pairs configurés : la priorité sur la limite est retirée", "regam/pqauth.py",
     "        if node_key in self.priority:\n            return True\n", "        if False:\n            return True\n", [[PQ]]),
    ("la limite des 4 096 ne compte plus que… rien (aucune limite)", "regam/pqauth.py",
     "return sum(1 for k in learned if k not in self.priority) < MAX_LEARNED", "return True", [[PQ]]),
    ("la limite compte aussi les pairs configurés", "regam/pqauth.py",
     "return sum(1 for k in learned if k not in self.priority) < MAX_LEARNED", "return len(learned) < MAX_LEARNED", [[PQ]]),
    ("un inconnu qui appelle est retenu", "regam/p2p.py",
     "        return (peer.outbound or remote in self._pinned or remote in self.book\n                or (self.allowed is not None and remote in self.allowed))",
     "        return True", [[PQ]]),
    ("verrou : plus de verrou", "regam/pqauth.py",
     "        if fcntl is None:\n            return self\n", "        if True:\n            return self\n", [[PQ]]),
    ("lecture : un lien est suivi", "regam/pqauth.py",
     "fd = os.open(path, os.O_RDONLY | _NOFOLLOW)", "fd = os.open(path, os.O_RDONLY)", FILES),
    ("écriture : nom prévisible, fichier existant accepté, lien suivi", "regam/pqauth.py",
     '    tmp = os.path.join(folder, f".{name}.{os.getpid()}.{secrets.token_hex(8)}.tmp")\n    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _NOFOLLOW, 0o600)',
     '    tmp = os.path.join(folder, f"{name}.tmp")\n    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)', FILES),
    ("écriture : une cible qui n'est pas un fichier est remplacée", "regam/pqauth.py",
     "    if before is not None and not stat.S_ISREG(before.st_mode):", "    if False:", FILES),
    ("écriture : plus de synchronisation ni de renommage atomique (écrit sur place)", "regam/pqauth.py",
     "        os.replace(tmp, path)\n    except BaseException:",
     "        open(path, 'wb').write(data); os.unlink(tmp)\n    except BaseException:", [[PQ]]),
    ("root : la commande ne quitte plus root", "regam/pqauth.py",
     '    if not hasattr(os, "geteuid") or os.geteuid() != 0:\n        return False\n    try:\n        info = os.lstat(home)',
     '    if True:\n        return False\n    try:\n        info = os.lstat(home)', FILES),
    ("root : les groupes supplémentaires sont gardés", "regam/pqauth.py",
     "    os.setgroups([])\n", "    pass\n", FILES),
    ("root : un dossier de root ouvert aux autres est accepté", "regam/pqauth.py",
     "        if info.st_mode & 0o022:", "        if False:", FILES),
    ("admission : une autre clé que celle retenue est acceptée", "regam/pqauth.py",
     "        return ACCEPT_OTHER_KEY if mode == LEARN else REFUSE_OTHER_KEY", "        return ACCEPT_OTHER_KEY", [[PQ]]),
    ("admission : learn refuse de nouveau un pair qui prouve une autre clé", "regam/pqauth.py",
     "        return ACCEPT_OTHER_KEY if mode == LEARN else REFUSE_OTHER_KEY", "        return REFUSE_OTHER_KEY", [[PQ]]),
    ("admission : une autre clé prise pour la bonne (acceptée sans rien dire)", "regam/pqauth.py",
     "        if pinned is None or pinned == proved:\n            return ACCEPT\n", "        if True:\n            return ACCEPT\n", [[PQ]]),
    ("admission : en pinned, un pair retenu sans preuve est accepté", "regam/pqauth.py",
     "return REFUSE_WITHDRAWN if mode == PINNED else ACCEPT_WARN", "return ACCEPT_WARN", [[PQ]]),
    ("admission : en required, un pair sans preuve est accepté", "regam/pqauth.py",
     "    if mode == REQUIRED:\n        return REFUSE_NO_PROOF\n", "    if False:\n        return REFUSE_NO_PROOF\n", [[PQ]]),
    ("fiche : la signature n'est plus vérifiée", "regam/pqauth.py",
     "            or not verify(public, card_digest(genesis_hash, node_key, pin), signature):", "            or False:", FILES),
    ("fiche : la genèse n'est plus dans ce qui est signé", "regam/pqauth.py", None, None, FILES),
    ("fixer : une fiche signée hors du comité est acceptée", "regam/__main__.py",
     "            if outsiders:\n                raise SystemExit(\"refusé : fiche signée par une clé qui n'est pas au comité",
     "            if False:\n                raise SystemExit(\"refusé : fiche signée par une clé qui n'est pas au comité", [[CMD, "-k", "five or cards"]]),
    ("fixer : une autre empreinte est acceptée sans --rotation", "regam/pqauth.py",
     "            if other and not rotation:", "            if False:", FILES),
    ("le nœud ne relit plus le fichier avant de décider", "regam/pqauth.py",
     "            if self._stat() != self._stamp:\n                fixed, learned = self._read()\n                for node_key, pin in list(self.unsaved.items()):",
     "            if False:\n                fixed, learned = self._read()\n                for node_key, pin in list(self.unsaved.items()):", [[PQ]]),
    ("une empreinte non écrite n'est plus réessayée", "regam/pqauth.py",
     "        if self.unsaved and time.monotonic() - self._tried >= self.RETRY:", "        if False:", [[PQ]]),
    ("fichier d'une version inconnue accepté", "regam/pqauth.py",
     '    if data["version"] != PINS_VERSION or isinstance(data["version"], bool):', "    if False:", [[PQ]]),
    ("fichier : une clé à la fois fixée et apprise est acceptée", "regam/pqauth.py",
     "    if set(fixed) & set(learned):", "    if False:", [[PQ]]),
    ("limite de toutes les connexions entrantes retirée", "regam/p2p.py",
     "                or not (self.guard.exempt(peer.ip) or self._inbound.take())):", "                or False):", [[DISPO]]),
    ("plafond global des lignes de journal retiré", "regam/p2p.py",
     "        if not self._say_rate.take():", "        if False:", [[PQ], [DISPO]]),
]

CARDS = [[CMD, "-k", "cards"]]
PYTHON_CARDS = [
    ("fixer : une même clé de validateur signe pour deux nœuds, accepté", "regam/__main__.py",
     "            if doubles:\n                raise SystemExit(\"refusé : une même clé", "            if False:\n                raise SystemExit(\"refusé : une même clé", CARDS),
    ("fixer : fiche sans signature ou comité non consulté, acceptés sans option", "regam/__main__.py",
     "            if weak and not unsigned:\n                raise SystemExit(f\"refusé", "            if False:\n                raise SystemExit(f\"refusé", CARDS),
    ("verifier : fiches sans signature vérifiée comptées comme bonnes", "regam/__main__.py",
     " or doubles or own_wrong or (weak and not unsigned)):", " or doubles or own_wrong):", CARDS),
    ("verifier : une clé qui signe pour deux nœuds n'est plus une erreur", "regam/__main__.py",
     " or doubles or own_wrong or (weak and not unsigned)):", " or own_wrong or (weak and not unsigned)):", CARDS),
    ("verifier : la fiche de ce nœud signée par un autre validateur n'est plus une erreur", "regam/__main__.py",
     "            if mine.signer is not None and validator is not None and mine.address != validator:", "            if False:", CARDS),
    ("une fiche garantie : la signature d'un non-membre suffit", "regam/__main__.py",
     "            return (c.signer is not None and committee is not None and c.address in committee\n                    and c not in doubles)",
     "            return c.signer is not None", CARDS),
]

RUST_TESTS = ["cargo", "test", "--release", "--quiet", "-p", "regam-noeud", "--lib", "--test", "reseau", "--test", "hybride"]
RS = "rust/regam-noeud/src/pqauth.rs"
RUST = [
    ("Rust, admission : une autre clé que celle retenue est acceptée", RS,
     "        (Some(found), Some(pin), _) if found != pin => Verdict::RefuseOtherKey,\n", "", None),
    ("Rust, admission : learn refuse de nouveau un pair qui prouve une autre clé", RS,
     "        (Some(found), Some(pin), Mode::Learn) if found != pin => Verdict::AcceptOtherKey,\n", "", None),
    ("Rust, admission : en pinned, un pair retenu sans preuve est accepté", RS,
     "        (None, Some(_), Mode::Pinned) => Verdict::RefuseWithdrawn,", "        (None, Some(_), Mode::Pinned) => Verdict::AcceptWarn,", None),
    ("Rust, pairs configurés : la priorité sur la limite est retirée", RS,
     "        self.priority.contains(node_key) || learned.keys().filter(|k| !self.priority.contains(*k)).count() < MAX_LEARNED",
     "        learned.len() < MAX_LEARNED", None),
    ("Rust, le nœud ne relit plus le fichier avant de décider", RS,
     "        if self.stat() != self.stamp {\n            match self.read() {", "        if false {\n            match self.read() {", None),
    ("Rust, fichier d'une version inconnue accepté", RS,
     "    if version.as_u64() != Some(PINS_VERSION) {", "    if false {", None),
    ("Rust, verrou : plus de verrou", RS,
     "            while unsafe { libc::flock(file.as_raw_fd(), libc::LOCK_EX | libc::LOCK_NB) } != 0 {", "            while false {", "pq"),
    ("Rust, écriture : une cible qui n'est pas un fichier est remplacée", RS,
     "        if !info.file_type().is_file() {\n            return Err(format!(\"{path} n'est pas un fichier ordinaire (un lien ?) : rien n'a été écrit\"));",
     "        if false {\n            return Err(format!(\"{path} n'est pas un fichier ordinaire (un lien ?) : rien n'a été écrit\"));", None),
    ("Rust, lecture : un lien est suivi", RS,
     "    options.read(true);\n    #[cfg(unix)]\n    {\n        use std::os::unix::fs::OpenOptionsExt;\n        options.custom_flags(libc::O_NOFOLLOW);\n    }",
     "    options.read(true);", None),
]


def run(command, cwd):
    done = subprocess.run(command, cwd=cwd, capture_output=True, text=True, timeout=3000)
    tail = [line for line in (done.stdout + done.stderr).splitlines() if line.strip()][-1:]
    return done.returncode, tail[0] if tail else ""


def python(which=None):
    survived = []
    for name, path, old, new, args in (which or PYTHON + PYTHON_CARDS):
        full = os.path.join(ROOT, path)
        text = open(full).read()
        if old is None:                         # the card digest without the genesis hash
            old = "return h(_TAG_CARD, genesis_hash, node_key, pin)"
            new = "return h(_TAG_CARD, node_key, pin)"
        if text.count(old) != 1:
            print(f"?? {name} : le texte à changer apparaît {text.count(old)} fois", flush=True)
            survived.append(name)
            continue
        open(full, "w").write(text.replace(old, new))
        try:
            begun = time.monotonic()
            for suite in args:
                code, last = run([sys.executable, "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider", *suite], ROOT)
                if code != 0:
                    break
        finally:
            open(full, "w").write(text)
        verdict = "vu" if code == 1 else "PAS VU" if code == 0 else f"?? code {code}"
        if code != 1:
            survived.append(name)
        print(f"{verdict:7} {name}  [{last}] {time.monotonic() - begun:.0f} s", flush=True)
    print("contrôles Python retirés sans qu'un test le voie :", survived or "aucun", flush=True)


def rust():
    survived = []
    for name, path, old, new, also in RUST:
        full = os.path.join(ROOT, path)
        text = open(full).read()
        if text.count(old) != 1:
            print(f"?? {name} : le texte à changer apparaît {text.count(old)} fois", flush=True)
            survived.append(name)
            continue
        open(full, "w").write(text.replace(old, new))
        try:
            begun = time.monotonic()
            code, last = run(RUST_TESTS, os.path.join(ROOT, "rust"))
            if code == 0 and also:              # seen from Python: two programs writing at once
                built, _ = run(["cargo", "build", "--release", "--quiet", "-p", "regam-noeud"], os.path.join(ROOT, "rust"))
                code, last = run([sys.executable, "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider", PQ, "-k", "rust or Rust or once or programs"], ROOT)
                code = 101 if code == 1 else code
        finally:
            open(full, "w").write(text)
        verdict = "vu" if code == 101 else "PAS VU" if code == 0 else f"?? code {code}"
        if code != 101:
            survived.append(name)
        print(f"{verdict:7} {name}  [{last}] {time.monotonic() - begun:.0f} s", flush=True)
    run(["cargo", "build", "--release", "--quiet", "-p", "regam-noeud"], os.path.join(ROOT, "rust"))
    print("contrôles Rust retirés sans qu'un test le voie :", survived or "aucun", flush=True)


if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1] not in ("python", "rust"):
        raise SystemExit(__doc__)
    pending = subprocess.run(["git", "-C", ROOT, "status", "--porcelain", "--", "regam", "rust", "tests"],
                             capture_output=True, text=True).stdout.strip()
    if pending:
        raise SystemExit("le dépôt a des changements en cours : ce programme ne démarre que sur un dépôt propre\n" + pending)
    {"python": python, "rust": rust}[sys.argv[1]]()
