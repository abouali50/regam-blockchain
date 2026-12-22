#!/usr/bin/env python3
"""REGAM Blockchain - lit une genese hors ligne, sans rien changer.

    python3 deploy/lire-genese.py <copie de genesis.json> [empreinte attendue]

L'empreinte de la genese et `slash_bps` sont calcules a partir du MEME objet Genesis,
celui que le noeud construit au demarrage (regam/chain.py : Genesis.from_json, puis
l'en-tete du bloc 0). Une lecture separee du fichier et de l'API ne lierait pas le
parametre a ce fichier (relecture de la R2, 17 decembre 2026, point D8).

Sans empreinte attendue, celle du mainnet est utilisee. Code 0 : l'empreinte est celle
attendue ; 1 : elle ne l'est pas ; 2 : le fichier est illisible.
Auteur : Aziz Mernissi
"""
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from regam.chain import Genesis  # noqa: E402

MAINNET = "0568fed9d5d2378f056064cd9a5ba1a59536f775bf0b273016557c9d8ff16bcd"


def main(argv):
    if len(argv) not in (2, 3):
        print(__doc__.strip().splitlines()[2].strip())
        return 2
    path, expected = argv[1], (argv[2] if len(argv) == 3 else MAINNET).lower()
    try:
        with open(path, encoding="utf-8") as f:
            text = f.read()
        written = json.loads(text).get("params", {})
        genesis = Genesis.from_json(text)
        digest = genesis.header(genesis.build_state(0)).hash.hex()
    except Exception as e:                       # noqa: BLE001 - tout echec de lecture se dit
        print(f"genese illisible : {type(e).__name__} : {e}")
        return 2
    p = genesis.params
    print(f"fichier                : {path}")
    print(f"empreinte de la genese : {digest}")
    print(f"empreinte attendue     : {expected}")
    print(f"numero du reseau       : {p.chain_id}")
    origin = "ecrit dans le fichier" if "slash_bps" in written else "absent du fichier : valeur du programme"
    print(f"slash_bps              : {p.slash_bps} ({origin})")
    print(f"depot minimum          : {p.min_deposit}")
    if digest != expected:
        print("RESULTAT : CE N'EST PAS LA GENESE ATTENDUE")
        return 1
    print("RESULTAT : GENESE ATTENDUE, PARAMETRES LUS DANS CE MEME FICHIER")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
