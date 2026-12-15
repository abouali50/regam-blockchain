"""REGAM — mineur léger, en un double-clic (Windows, Mac, Linux).

Point d'entrée des exécutables fabriqués par GitHub (.github/workflows/mineur.yml).
Il lance « regam mineur » sur le réseau public et garde la fenêtre ouverte à la fin,
pour qu'on puisse lire le dernier message.
Auteur : Aziz Mernissi
"""
import os
import sys

from regam.__main__ import MINER_KEY, PUBLIC_RPC, essai_mineur, essai_reseau, mineur


def main() -> None:
    for stream in (sys.stdout, sys.stderr):
        # A console shows accents by itself; output sent to a file or a pipe is written
        # in UTF-8. Nothing that cannot be shown may stop the miner.
        try:
            if stream.isatty():
                stream.reconfigure(errors="replace")
            else:
                stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError, OSError):
            pass
    if os.environ.get("REGAM_MINEUR_ESSAI"):
        # No network: this file makes a ticket of each form and checks it (the builds are
        # tried this way before they are published). A failure ends with its reason and
        # a failure code.
        essai_mineur()
        return
    rpc = os.environ.get("REGAM_RPC", PUBLIC_RPC)
    if os.environ.get("REGAM_MINEUR_ESSAI_RESEAU"):
        # Reaches the node once over HTTPS and stops: a built file is tried this way too.
        essai_reseau(rpc)
        return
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
