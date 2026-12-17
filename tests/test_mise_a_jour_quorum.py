"""The quorum check of deploy/mise-a-jour.sh on the real consensus code. Author: Aziz Mernissi.

Five validators of 10 votes run in memory (regam LocalNetwork): they really propose, vote
and finalize; the validator API is the real one (RpcServer); the check is the very Python
code of the script, taken from it as it is. Only the HTTP transport and the waiting are
replaced: each wait of the script lets the network produce one more block.

The second independent review of R2 (17 December 2026, « quorum_local.py ») showed this
case: a peer stops voting at block 12; the check just before the stop looks at blocks 8 to
12, where that peer signed 4 times of 5, and counted it as voting: 40 votes without the
validator to update, so « go ». In fact, from block 12 on, only 30 votes remain without it
(quorum 34): stopping it, the network produces no block. The check of this revision sees
the last block, observes again, and refuses.
"""
import io
import json
import os
import sys
import time
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import urlparse

import pytest

from regam import LocalNetwork, NoQuorum, Params, format_address
from regam.consensus import quorum
from regam.rpc import RpcServer

# REGAM_SCRIPT_MAJ: another copy of the script, to show what an older revision did.
SCRIPT = Path(os.environ.get("REGAM_SCRIPT_MAJ") or
              Path(__file__).resolve().parent.parent / "deploy" / "mise-a-jour.sh")


def control_source():
    text = SCRIPT.read_text()
    return text.split("controle() {", 1)[1].split("\n", 1)[1].split("\nPY\n}", 1)[0]


class Bench:
    def __init__(self, silent_from=None):
        params = Params()
        self.net, _, _ = LocalNetwork.create([10 * params.min_deposit] * 5, {}, params)
        self.target, self.silent = self.net.nodes[0], self.net.nodes[1]
        self.me = format_address(self.target.address)
        self.silent_from = silent_from
        service = SimpleNamespace(node=self.target, p2p=SimpleNamespace(peer_count=lambda: 4, book={}))
        self.rpc = RpcServer(service, "127.0.0.1", 0)

    def route(self, path):
        status, data = self.rpc._route("GET", path, b"")
        assert status == 200, (path, status)
        return data

    def urlopen(self, url, timeout=None):
        assert url.startswith("http://127.0.0.1:26601/")
        return io.BytesIO(json.dumps(self.route(urlparse(url).path)).encode())

    def tick(self, _seconds):
        height = self.target.chain.height + 1
        away = [self.silent] if self.silent_from is not None and height >= self.silent_from else []
        self.net.step(offline=away, max_rounds=32)

    def check(self, label):
        source = control_source()
        old = "def quorum_check(me, wait, label, observed=5)" in source        # R2 and before
        argv = ["-", "26601", "quorum", self.me, "90", label] + ([] if old else ["arret-comite"])
        out = io.StringIO()
        with patch.object(urllib.request, "urlopen", self.urlopen), patch.object(time, "sleep", self.tick), \
                patch.object(sys, "argv", argv), patch.object(sys, "stdout", out):
            try:
                exec(compile(source, "mise-a-jour.sh:controle", "exec"), {"__name__": "__main__"})
            except SystemExit as result:
                return result.code, out.getvalue()
        raise AssertionError("le controle n'a rien rendu")

    def weights_without_target(self, first, last):
        seats = {v["address"]: v["votes"] for v in self.route("/validators")["validators"]}
        return [sum(seats[a] for a in self.route(f"/block/{h}")["counted_signers"] if a != self.me)
                for h in range(first, last + 1)], quorum(sum(seats.values()))


def test_a_peer_that_stops_at_the_last_block_of_the_window_is_seen_and_the_stop_refused():
    bench = Bench(silent_from=12)
    bench.net.step()
    code, out = bench.check("premier controle")
    assert code == 0, out
    assert bench.target.chain.height == 7                    # blocks 2 to 6, and 7 for their votes
    code, out = bench.check("controle juste avant l'arret")
    # the window 8 to 12 shows the peer in 4 blocks of 5, but not in the last one
    assert "nouveaux blocs 8 a 12" in out, out
    assert code == 1, out                                     # observed again: refused
    assert "[40, 40, 40, 40, 30]" in out
    assert "le dernier bloc examine (12) n'a que 30 voix sans celui-ci" in out
    weights, need = bench.weights_without_target(12, bench.target.chain.height - 1)
    assert need == 34 and set(weights) == {30}
    # what the refusal spares: without the peer and the target, no block is final
    height = bench.target.chain.height
    with pytest.raises(NoQuorum):
        bench.net.step(offline=[bench.silent, bench.target], max_rounds=8)
    bench.net.step(offline=[bench.silent], max_rounds=32)    # the target is back: the chain goes on
    assert bench.target.chain.height == height + 1


def test_with_the_five_voting_the_check_says_go():
    bench = Bench()
    bench.net.step()
    for label in ("premier controle", "controle juste avant l'arret"):
        code, out = bench.check(label)
        assert code == 0, out
    # and stopping the target then is safe: the four others finalize without it
    height = bench.target.chain.height
    bench.net.step(offline=[bench.target], max_rounds=32)
    assert bench.target.chain.height == height                # it was away
    assert bench.silent.chain.height == height + 1


def test_a_peer_already_silent_before_the_check_is_never_counted():
    bench = Bench(silent_from=1)
    bench.net.step(offline=[bench.silent])
    code, out = bench.check("controle juste avant l'arret")
    assert code == 1 and "sans celui-ci : 30 voix" in out, out
