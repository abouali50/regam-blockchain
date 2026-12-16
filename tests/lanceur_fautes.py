"""For the tests: starts the node of a folder exactly as `regam node --home` does, with
the code of the current directory (this version or an older one), and writes in
<home>/fautes.txt every fault this node counts against a peer (a failed handshake, a
message that does not decode or does not verify, a flood), with the time to the millisecond.

On one machine every peer is a loopback address, which a node never bans: the count
itself is invisible from outside. Here each call is noted before that exemption.

    cd <code> && python3 tests/lanceur_fautes.py <home>

Author: Aziz Mernissi."""
import os
import sys
import time

sys.path.insert(0, os.getcwd())

from regam import guard                      # noqa: E402
from regam.__main__ import run_node          # noqa: E402

home = os.path.abspath(sys.argv[1])
counted = guard.Guard.fault


def noted(self, ip, weight, reason=""):
    with open(os.path.join(home, "fautes.txt"), "a") as f:
        f.write(f"{time.time():.3f} {weight} {ip} {reason}\n")
    return counted(self, ip, weight, reason)


guard.Guard.fault = noted
run_node(home, None)
