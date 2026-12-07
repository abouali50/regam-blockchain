"""REGAM — mineur léger, en un double-clic (Windows, Mac, Linux).

Point d'entrée des exécutables fabriqués par GitHub (.github/workflows/mineur.yml).
Il lance « regam mineur » sur le réseau public et garde la fenêtre ouverte à la fin,
pour qu'on puisse lire le dernier message.
Auteur : Aziz Mernissi
"""
import os
import sys

from regam.__main__ import MINER_KEY, PUBLIC_RPC, mineur


def main() -> None:
    for stream in (sys.stdout, sys.stderr):   # an old Windows console must not stop the miner
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass
    rpc = os.environ.get("REGAM_RPC", PUBLIC_RPC)
    try:
        mineur(rpc, os.environ.get("REGAM_MINEUR_CLE", MINER_KEY),
               once=bool(os.environ.get("REGAM_MINEUR_UNE_FOIS")))
    except KeyboardInterrupt:
        print("\nmineur arrêté")
    except SystemExit as e:
        if e.code not in (None, 0):
            print(f"\n{e.code}")
    if sys.stdin and sys.stdin.isatty():
        try:
            input("\nAppuie sur Entrée pour fermer cette fenêtre.")
        except (EOFError, KeyboardInterrupt):
            pass


if __name__ == "__main__":
    main()
