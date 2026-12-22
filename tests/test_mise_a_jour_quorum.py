"""The quorum check of deploy/mise-a-jour.sh on the real consensus code. Author: Aziz Mernissi.

Five validators of 10 votes run in memory (regam LocalNetwork): they really propose, vote
and finalize; the validator API is the real one (RpcServer); its base is a real SQLite file
holding, byte for byte, the blocks the validator accepted (copied from its store after each
block, in the table of regam/storage.py); the check is the very Python code of the script,
taken from it as it is. Only the HTTP transport and the waiting are replaced: each wait of
the script lets the network produce one more block (or several at once, see `burst`).

Second review of R2 (17 December 2026, « quorum_local.py »): a peer stops voting at block
12; a check that looks at blocks 8 to 12 sees it in 4 of 5 and counts it as voting.

Third review, of R3 (17 December 2026, R4-01): the chain is at block 14 when the check
reads; R3 examined blocks 8 to 12, all with 40 votes without the validator to update, and
said « go », while block 13, already verifiable (block 14 carries its votes), has only 30:
stopping the validator, the network produces no block. Several blocks can come between two
readings. The check of this revision reads every block up to the last one whose votes are
known, and reads again while new ones become readable.

R4-05: a node of version 0.9.3 gives no counted_signers; its `signers` are the stored
certificate plus the votes the next block carries, and a stored certificate may hold a vote
its check left out. R3 then read `signers`. The check of this revision reads the votes the
next block carries in the validator's base, whatever its version.
"""
import dataclasses
import io
import json
import os
import sqlite3
import sys
import time
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import urlparse

import pytest

from regam import LocalNetwork, NoQuorum, Params, format_address
from regam.block import Commit
from regam.consensus import quorum
from regam.rpc import RpcServer

ROOT = Path(__file__).resolve().parent.parent
# REGAM_SCRIPT_MAJ: another copy of the script, to show what an older revision did.
SCRIPT = Path(os.environ.get("REGAM_SCRIPT_MAJ") or ROOT / "deploy" / "mise-a-jour.sh")


def control_source():
    text = SCRIPT.read_text()
    mark = 'cat > "$CONTROLE_PY" <<\'PY\''
    if mark in text:                                   # R5: the checks are a file of their own
        return text.split(mark, 1)[1].split("\n", 1)[1].split("\nPY\n", 1)[0]
    body = text.split("controle() {", 1)[1]
    return body.split("<<'PY'\n", 1)[1].split("\nPY\n}", 1)[0]


class Bench:
    def __init__(self, tmp_path, silent_from=None, old_api=False, forged=False):
        params = Params()
        self.net, _, _ = LocalNetwork.create([10 * params.min_deposit] * 5, {}, params)
        self.target, self.silent = self.net.nodes[0], self.net.nodes[1]
        self.me = format_address(self.target.address)
        self.silent_from = silent_from
        self.old_api = old_api            # answers as a 0.9.3 node: no counted_signers
        self.forged = forged              # each stored certificate holds a vote « of » the silent peer
        self.burst = {}                   # block read -> blocks produced right then (once)
        self.per_tick = {}                # height -> blocks produced by the wait that reaches it
        service = SimpleNamespace(node=self.target, p2p=SimpleNamespace(peer_count=lambda: 4, book={}))
        self.rpc = RpcServer(service, "127.0.0.1", 0)
        self.base = tmp_path / "chain.db"
        self.decision = tmp_path / "decision"
        db = sqlite3.connect(self.base)
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("CREATE TABLE blocks (height INTEGER PRIMARY KEY, block BLOB NOT NULL, commit_cert BLOB NOT NULL)")
        db.commit()
        db.close()
        self.copied = 0
        self.slow = 0.0                   # seconds the clock gains at each read of the API
        self.offset = 0.0

    def step(self, n=1):
        for _ in range(n):
            height = self.target.chain.height + 1
            away = [self.silent] if self.silent_from is not None and height >= self.silent_from else []
            self.net.step(offline=away, max_rounds=32)
            self.copy()

    def copy(self):
        """The base of the validator: its accepted blocks, as its store holds them."""
        store = self.target.chain.store
        rows = []
        for h in range(self.copied + 1, self.target.chain.height + 1):
            raw_block, raw_commit = store.get(h)
            if self.forged:
                commit = Commit.decode(raw_commit)
                fake = dataclasses.replace(commit.votes[0], validator=self.silent.address)
                raw_commit = Commit(commit.height, commit.round, commit.block_hash, commit.votes + (fake,)).encode()
                store._blocks[h - 1] = (raw_block, raw_commit)
            rows.append((h, raw_block, raw_commit))
        db = sqlite3.connect(self.base)
        with db:
            db.executemany("INSERT INTO blocks VALUES (?, ?, ?)", rows)
        db.close()
        self.copied = self.target.chain.height

    def route(self, path):
        status, data = self.rpc._route("GET", path, b"")
        assert status == 200, (path, status)
        if path.startswith("/block/"):
            h = int(path.rsplit("/", 1)[1])
            if h in self.burst:
                self.step(self.burst.pop(h))
            if self.old_api:
                data = dict(data)
                data.pop("counted_signers", None)
        return data

    def urlopen(self, url, timeout=None):
        assert url.startswith("http://127.0.0.1:26601/")
        self.offset += self.slow
        return io.BytesIO(json.dumps(self.route(urlparse(url).path)).encode())

    def tick(self, _seconds):
        self.step(self.per_tick.pop(self.target.chain.height + 1, 1))

    def confirm(self, label, age=30, limit=0):
        """The guard's check at the restart request (R5): `confirmer`."""
        return self.run(["-", "26601", str(self.base), str(ROOT), "30", "confirmer", self.me, label, str(age),
                         str(limit), str(self.decision)])

    def check(self, label):
        source = control_source()
        if "def counted(" in source:                                   # R4 and after
            argv = ["-", "26601", str(self.base), str(ROOT), "30", "quorum", self.me, "90", label,
                    "arret-comite", str(self.decision)]
        elif "def quorum_check(me, wait, label, observed=5)" in source:  # R2 and before
            argv = ["-", "26601", "quorum", self.me, "90", label]
        else:                                                          # R3
            argv = ["-", "26601", "quorum", self.me, "90", label, "arret-comite"]
        return self.run(argv)

    def run(self, argv):
        source = control_source()
        out = io.StringIO()
        real = time.time
        with patch.object(urllib.request, "urlopen", self.urlopen), patch.object(time, "sleep", self.tick), \
                patch.object(time, "time", lambda: real() + self.offset), \
                patch.object(sys, "argv", argv), patch.object(sys, "stdout", out):
            try:
                exec(compile(source, "mise-a-jour.sh:controle", "exec"), {"__name__": "__main__"})
            except SystemExit as result:
                return result.code, out.getvalue()
        raise AssertionError("le controle n'a rien rendu")

    def weights_without_target(self, first, last):
        seats = {v["address"]: v["votes"] for v in self.route("/validators")["validators"]}
        return [sum(seats[a] for a in self.rpc._route("GET", f"/block/{h}", b"")[1]["counted_signers"]
                    if a != self.me) for h in range(first, last + 1)], quorum(sum(seats.values()))

    def stopping_the_target_stops_the_chain(self):
        with pytest.raises(NoQuorum):
            self.net.step(offline=[self.silent, self.target], max_rounds=8)
        return True


def test_r4_01_the_block_before_the_tip_is_examined_even_after_a_jump_of_two_blocks(tmp_path):
    """The reviewer's case (R4-01): blocks 8 to 13, without the target, [40, 40, 40, 40,
    40, 30]; the tip is 14 when the check reads (the wait that reaches block 13 lets two
    blocks come). R3 looked at 8 to 12 and said « go »."""
    bench = Bench(tmp_path, silent_from=13)
    bench.step()
    code, out = bench.check("premier controle")
    assert code == 0, out
    assert bench.target.chain.height == 7                           # blocks 2 to 6, and 7 for their votes
    bench.per_tick[13] = 2                                          # 12 -> 14 in one wait
    code, out = bench.check("controle juste avant l'arret")
    assert code == 1, out                                           # refused
    assert "blocs 8 a 13" in out and "pointe 14" in out, out
    assert "[40, 40, 40, 40, 40, 30]" in out
    weights, need = bench.weights_without_target(13, bench.target.chain.height - 1)
    assert need == 34 and set(weights) == {30}
    assert bench.stopping_the_target_stops_the_chain()              # what the refusal spares
    height = bench.target.chain.height
    bench.net.step(offline=[bench.silent], max_rounds=32)           # the target is back: the chain goes on
    assert bench.target.chain.height == height + 1


def test_r4_01_blocks_that_come_while_the_votes_are_read_are_read_too(tmp_path):
    """Two blocks come while the check reads block 12 (between two readings of the tip):
    the newest one has only 30 votes without the target. Read again, refused."""
    bench = Bench(tmp_path, silent_from=14)
    bench.step()
    code, out = bench.check("premier controle")
    assert code == 0, out
    bench.burst[12] = 2                                             # tip 13 -> 15 during the reading
    code, out = bench.check("controle juste avant l'arret")
    assert code == 1, out
    assert "blocs 8 a 14" in out and "pointe 15" in out, out
    assert bench.stopping_the_target_stops_the_chain()


def test_r4_05_a_vote_kept_in_the_certificates_of_an_old_node_is_never_counted(tmp_path):
    """A 0.9.3 node (no counted_signers): every stored certificate holds a vote « of » the
    peer that has been silent from the start (its check left it out). R3 read `signers`:
    40 votes without the target, « go ». In the base, the votes the next block carries:
    30, refused."""
    bench = Bench(tmp_path, silent_from=1, old_api=True, forged=True)
    bench.step(3)
    shown = bench.route(f"/block/{bench.target.chain.height - 1}")
    assert format_address(bench.silent.address) in shown["signers"] and "counted_signers" not in shown
    code, out = bench.check("controle juste avant l'arret")
    assert code == 1, out
    assert "au dernier bloc : 30 voix" in out
    assert bench.stopping_the_target_stops_the_chain()


def test_r2_a_peer_that_stops_at_the_last_block_of_the_window_is_seen_and_the_stop_refused(tmp_path):
    bench = Bench(tmp_path, silent_from=12)
    bench.step()
    code, out = bench.check("premier controle")
    assert code == 0, out
    code, out = bench.check("controle juste avant l'arret")
    assert code == 1, out
    assert "au dernier bloc : 30 voix" in out
    weights, need = bench.weights_without_target(12, bench.target.chain.height - 1)
    assert need == 34 and set(weights) == {30}
    assert bench.stopping_the_target_stops_the_chain()


def test_with_the_five_voting_the_check_says_go_and_writes_its_decision(tmp_path):
    bench = Bench(tmp_path)
    bench.step()
    for label in ("premier controle", "controle juste avant l'arret"):
        code, out = bench.check(label)
        assert code == 0, out
        assert "au dernier bloc : 40 voix" in out
    tip, when = bench.decision.read_text().split()[:2]
    assert int(tip) == bench.target.chain.height and abs(float(when) - time.time()) < 60
    # and stopping the target then is safe: the four others finalize without it
    height = bench.target.chain.height
    bench.net.step(offline=[bench.target], max_rounds=32)
    assert bench.target.chain.height == height                # it was away
    assert bench.silent.chain.height == height + 1


def test_a_peer_already_silent_before_the_check_is_never_counted(tmp_path):
    bench = Bench(tmp_path, silent_from=1)
    bench.step()
    code, out = bench.check("controle juste avant l'arret")
    assert code == 1 and "au dernier bloc : 30 voix" in out, out


# ---- R5-01: the confirmation at the restart request ------------------------------------

def test_r5_01_new_blocks_without_the_quorum_refuse_the_request(tmp_path):
    """The decision is taken with the five voting; then a peer stops and three blocks come.
    At the request, those blocks are read: 30 votes without the target (quorum 34)."""
    bench = Bench(tmp_path)
    bench.step()
    code, out = bench.check("controle juste avant l'arret")
    assert code == 0, out
    bench.silent_from = bench.target.chain.height + 1
    bench.step(3)
    code, out = bench.confirm("confirmation juste avant la relance")
    assert code == 1, out
    assert "devenus verifiables depuis la decision" in out and "sans celui-ci, pas de quorum" in out
    assert "30" in out.split("voix sans celui-ci : ", 1)[1].split("]", 1)[0]
    assert bench.stopping_the_target_stops_the_chain()


def test_r5_01_new_blocks_with_the_quorum_let_the_request_go(tmp_path):
    bench = Bench(tmp_path)
    bench.step()
    code, out = bench.check("controle juste avant l'arret")
    assert code == 0, out
    bench.step(3)
    code, out = bench.confirm("confirmation juste avant la relance")
    assert code == 0 and "le quorum tient toujours sans celui-ci" in out, out


def test_r5_01_no_new_block_keeps_a_fresh_decision(tmp_path):
    bench = Bench(tmp_path)
    bench.step()
    code, out = bench.check("controle juste avant l'arret")
    assert code == 0, out
    code, out = bench.confirm("confirmation juste avant la relance")
    assert code == 0 and "aucun bloc nouveau depuis la decision" in out, out


def test_r5_01_an_old_decision_or_a_chain_too_near_the_limit_refuses(tmp_path):
    bench = Bench(tmp_path)
    bench.step()
    code, out = bench.check("controle juste avant l'arret")
    assert code == 0, out
    code, out = bench.confirm("confirmation", age=-1)
    assert code == 1 and "plus de -1 s" in out, out
    bench.step(2)
    code, out = bench.confirm("confirmation", limit=bench.target.chain.height)
    assert code == 1 and "trop pres de la regle nouvelle" in out, out


# ---- R6-01: the last read of the chain, then the age and the margin ------------------

def test_r6_01_a_block_that_comes_during_the_last_reads_is_seen(tmp_path):
    """The decision is taken at the tip T; no block since. While the confirmation reads the
    time of block T (its freshness), blocks T+1 and T+2 come, the silent peer gone: the
    votes for T+1 are 30 without the target (quorum 34). R5 read that time after its last
    look at the tip, answered « nothing new » and let the request go. The tip is read again
    after every other read: the new blocks are seen, refused."""
    bench = Bench(tmp_path)
    bench.step()
    code, out = bench.check("controle juste avant l'arret")
    assert code == 0, out
    tip = int(bench.decision.read_text().split()[0])
    assert bench.target.chain.height == tip
    bench.silent_from = tip + 1
    bench.burst[tip - 1] = 2                     # T+1 and T+2 come as block T-1 is read again
    code, out = bench.confirm("confirmation juste avant la relance")
    assert bench.target.chain.height == tip + 2
    assert code == 1, out
    assert f"blocs {tip} a {tip + 1}" in out and f"pas de quorum au bloc {tip + 1}" in out
    weights, need = bench.weights_without_target(tip + 1, tip + 1)
    assert need == 34 and weights == [30]
    assert bench.stopping_the_target_stops_the_chain()


def test_r6_01_the_age_of_the_decision_is_checked_last(tmp_path):
    """A decision of 29.8 s when the confirmation starts; its reads take a little time
    (0.1 s by read of the API, a slow server). R5 looked at the age first only, and said
    « yes » to a decision older than 30 s. The age is looked at last: refused."""
    bench = Bench(tmp_path)
    bench.step()
    code, out = bench.check("controle juste avant l'arret")
    assert code == 0, out
    bench.step(2)
    tip, _, fp = bench.decision.read_text().split()
    bench.decision.write_text(f"{tip} {time.time() - 29.8} {fp}\n")
    bench.slow = 0.1
    code, out = bench.confirm("confirmation juste avant la relance")
    assert code == 1, out
    assert "au moment de repondre, plus de 30 s" in out


def test_r6_01_a_fresh_decision_with_quick_reads_still_goes(tmp_path):
    bench = Bench(tmp_path)
    bench.step()
    code, out = bench.check("controle juste avant l'arret")
    assert code == 0, out
    bench.step(2)
    code, out = bench.confirm("confirmation juste avant la relance")
    assert code == 0 and "le quorum tient toujours sans celui-ci" in out, out

