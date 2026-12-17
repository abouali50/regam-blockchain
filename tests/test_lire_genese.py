"""deploy/lire-genese.py: the genesis hash and slash_bps read from the same object, offline.
Author: Aziz Mernissi."""
import json
import subprocess
import sys
from pathlib import Path

from regam import Genesis, KeyPair, Params
from regam.chain import Blockchain

TOOL = Path(__file__).resolve().parent.parent / "deploy" / "lire-genese.py"


def a_genesis(tmp_path, drop_slash=False, slash=10_000):
    p = Params(chain_id=1_931_337_077, slash_bps=slash)
    keys = [KeyPair.generate() for _ in range(3)]
    g = Genesis(p, 1_700_000_000_000, {}, [(k.public, 10 * p.min_deposit) for k in keys])
    data = json.loads(g.to_json())
    if drop_slash:
        del data["params"]["slash_bps"]
    path = tmp_path / "genesis.json"
    path.write_text(json.dumps(data))
    return path, Blockchain(Genesis.from_json(path.read_text())).genesis_hash.hex()


def run(*args):
    r = subprocess.run([sys.executable, str(TOOL), *map(str, args)], capture_output=True, text=True)
    return r.returncode, r.stdout


def test_the_hash_is_the_one_the_node_computes_and_the_parameter_comes_from_the_same_file(tmp_path):
    path, expected = a_genesis(tmp_path, slash=5_000)
    code, out = run(path, expected)
    assert code == 0, out
    assert f"empreinte de la genese : {expected}" in out
    assert "slash_bps              : 5000 (ecrit dans le fichier)" in out
    assert "GENESE ATTENDUE, PARAMETRES LUS DANS CE MEME FICHIER" in out


def test_another_genesis_is_said(tmp_path):
    path, _ = a_genesis(tmp_path)
    code, out = run(path)                                    # compared with the mainnet's
    assert code == 1 and "CE N'EST PAS LA GENESE ATTENDUE" in out
    assert "empreinte attendue     : 0568fed9d5d2378f056064cd9a5ba1a59536f775bf0b273016557c9d8ff16bcd" in out


def test_a_parameter_absent_from_the_file_is_said_to_come_from_the_program(tmp_path):
    path, expected = a_genesis(tmp_path, drop_slash=True)
    code, out = run(path, expected)
    assert code == 0 and "slash_bps              : 10000 (absent du fichier : valeur du programme)" in out


def test_an_unreadable_file_is_code_2(tmp_path):
    bad = tmp_path / "x.json"
    bad.write_text("{")
    assert run(bad)[0] == 2
    assert run(tmp_path / "absent.json")[0] == 2
