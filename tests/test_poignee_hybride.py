"""The COMPLETE hybrid handshake, post-quantum proof included, against recorded
handshakes: Noise_XXhfs_25519+MLKEM768_ChaChaPoly_BLAKE2b with the ML-DSA-65 proof of
each side.

Two files of vectors: the handshakes the Python node made (rust/poignee_hybride.py) and
those the Rust node made (rust/regam-noeud/examples/vecteurs_hybrides.rs). Each gives
every private key of both sides. Here:

- the Python node plays each of them again in BOTH roles and must write the same three
  messages byte for byte (the Rust node does the same in rust/regam-noeud/tests/hybride.rs);
- a third program that imports nothing of this repository
  (rust/verifier_poignee_hybride.py) rebuilds each of them from the specification with
  the primitives alone, state after state;
- that third program is not a formality: one byte changed anywhere and it says so;
- a handshake made now, by today's code, passes the same check;
- the file of the Rust node is the one its code writes today.

Author: Aziz Mernissi."""
import copy
import json
import os
import random
import shutil
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "rust"))

import poignee_hybride                      # noqa: E402
import verifier_poignee_hybride as outside  # noqa: E402

FILES = {"python": poignee_hybride.PYTHON, "rust": poignee_hybride.RUST}


def handshakes(language):
    return poignee_hybride.lire(FILES[language])["poignees"]


@pytest.mark.parametrize("language", ["python", "rust"])
def test_the_python_node_plays_every_recorded_handshake_again_in_both_roles(language):
    recorded = handshakes(language)
    assert len(recorded) >= 3
    for v in recorded:
        assert v["produit_par"] == {"initiateur": language, "repondeur": language}
        assert [len(m) // 2 for m in v["messages"]] == [1216, 6463, 5327]
        assert len(v["charges"][1]) // 2 == len(v["charges"][2]) // 2 == 5263 and v["charges"][0] == ""
        liees = poignee_hybride.rejouer(v)
        assert len(set(liees)) == 3
    # the vectors of Rust are whole: they also give the 32 bytes its encapsulation drew
    assert all((v["repondeur"]["kem_m"] is not None) == (language == "rust") for v in recorded)
    # those of Python give the state after each of the 14 operations
    assert all((v["etapes"] is not None and len(v["etapes"]) == 14) == (language == "python") for v in recorded)


@pytest.mark.parametrize("language", ["python", "rust"])
def test_a_program_outside_the_repository_rebuilds_every_handshake(language):
    for v in handshakes(language):
        done = outside.verifier(v)
        assert done["operations"] == 14 and len(set(done["empreintes"])) == 2
        # without the post-quantum primitives it still checks all the rest
        assert outside.verifier(v, avec_pq=False)["operations"] == 14
    source = open(outside.__file__).read()
    assert "import regam" not in source and "from regam" not in source


def flipped(text, at=0):
    raw = bytearray(bytes.fromhex(text))
    raw[at] ^= 1
    return raw.hex()


def test_one_byte_changed_anywhere_and_the_outside_program_says_so():
    for language in FILES:
        good = handshakes(language)[0]
        outside.verifier(good)
        changes = {
            "prologue": lambda v: v.update(prologue=flipped(v["prologue"], 20)),
            "message 1": lambda v: v["messages"].__setitem__(0, flipped(v["messages"][0], 40)),
            "message 2, the ML-KEM ciphertext": lambda v: v["messages"].__setitem__(1, flipped(v["messages"][1], 100)),
            "message 2, its last byte": lambda v: v["messages"].__setitem__(1, flipped(v["messages"][1], -1)),
            "message 3": lambda v: v["messages"].__setitem__(2, flipped(v["messages"][2], 60)),
            "the proof of the answerer": lambda v: v["charges"].__setitem__(1, flipped(v["charges"][1], 3000)),
            "the proof of the caller, its version": lambda v: v["charges"].__setitem__(2, flipped(v["charges"][2], 0)),
            "what a proof is bound to": lambda v: v["liees"].__setitem__(1, flipped(v["liees"][1])),
            "the ML-KEM secret": lambda v: v["kem"].update(secret=flipped(v["kem"]["secret"])),
            "the ML-KEM ciphertext": lambda v: v["kem"].update(chiffre=flipped(v["kem"]["chiffre"], 500)),
            "the ML-KEM seed": lambda v: v["initiateur"].update(kem_graine=flipped(v["initiateur"]["kem_graine"])),
            "a one-time key": lambda v: v["repondeur"].update(e=flipped(v["repondeur"]["e"], 5)),
            "a node key": lambda v: v["initiateur"].update(s=flipped(v["initiateur"]["s"], 5)),
            "the ML-DSA seed": lambda v: v["repondeur"].update(pq_graine=flipped(v["repondeur"]["pq_graine"])),
            "the final hash": lambda v: v.update(empreinte=flipped(v["empreinte"])),
            "traffic": lambda v: v["trafic"]["retour"][1].__setitem__(1, flipped(v["trafic"]["retour"][1][1])),
            "the protocol": lambda v: v.update(protocole="Noise_XX_25519_ChaChaPoly_BLAKE2b"),
        }
        if good.get("etapes") is not None:
            changes["a state on the way"] = lambda v: v["etapes"][7].update(ck=flipped(v["etapes"][7]["ck"]))
            changes["a traffic key"] = lambda v: v["cles"].update(aller=flipped(v["cles"]["aller"]))
        for name, change in changes.items():
            wrong = copy.deepcopy(good)
            change(wrong)
            with pytest.raises(Exception):
                outside.verifier(wrong)
            if name != "a traffic key":              # the node never shows its traffic keys: nothing to compare
                with pytest.raises(Exception):
                    poignee_hybride.rejouer(wrong)
        # a proof moved to the other side: each is bound to its role and its node key
        swapped = copy.deepcopy(good)
        swapped["charges"][1], swapped["charges"][2] = good["charges"][2], good["charges"][1]
        with pytest.raises(Exception):
            outside.verifier(swapped)


def test_a_handshake_made_now_passes_the_same_checks():
    """Not only the files: today's code, with keys nobody has seen."""
    rng = random.Random()
    fresh = poignee_hybride.completer(poignee_hybride.enregistrer(lambda n: bytes(rng.randrange(256) for _ in range(n))))
    assert outside.verifier(fresh)["operations"] == 14
    poignee_hybride.rejouer(json.loads(json.dumps(fresh)))


@pytest.mark.skipif(shutil.which("cargo") is None, reason="cargo absent")
def test_the_file_of_the_rust_node_is_the_one_its_code_writes(tmp_path):
    out = str(tmp_path / "vecteurs.json")
    run = subprocess.run(["cargo", "run", "--release", "-q", "-p", "regam-noeud", "--example", "vecteurs_hybrides",
                          "--", out], cwd=os.path.join(ROOT, "rust"), capture_output=True, text=True, timeout=900)
    assert run.returncode == 0, run.stderr[-2000:]
    assert open(out).read() == open(FILES["rust"]).read()
