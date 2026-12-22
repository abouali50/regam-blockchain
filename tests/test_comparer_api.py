"""deploy/comparer-api-rust.py: what may differ between two nodes, and what may not.
Author: Aziz Mernissi.

Two tiny HTTP servers answer the same questions as a Python node and a Rust node, with the
same values except one. Third review of R3 (17 December 2026, R4-10): the comparator let a
difference of `counted_signers` pass on any block, with the tip at 3 and block 2 different.
Below the tip, these are the votes the next block carries, covered by its hash: they must
be exactly the same.
"""
import json
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TOOL = ROOT / "deploy" / "comparer-api-rust.py"
A, B, C = "RGa" + "0" * 46, "RGb" + "0" * 46, "RGc" + "0" * 46


def node(counted_2):
    answers = {
        "/status": {"height": 3, "genesis_hash": "ab" * 32, "is_validator": True},
        "/validators": {"validators": [{"address": a, "votes": 10} for a in (A, B, C)], "excluded": []},
    }
    for h in (1, 2):
        answers[f"/block/{h}"] = {"height": h, "hash": f"{h:064x}", "proposer": A, "txs": [], "evidence": 0,
                                  "signers": [A, B, C], "counted_signers": counted_2 if h == 2 else [A, B, C]}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path in answers:
                code, body = 200, answers[self.path]
            elif self.path.startswith(("/account/RG", "/mining/RG")) and self.path != "/account/RG00":
                code, body = 200, {"balance": "0"}
            else:
                code, body = (400 if self.path == "/account/RG00" else 404), {"error": "non"}
            data = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def compare(py_counted, rs_counted):
    py, rs = node(py_counted), node(rs_counted)
    try:
        r = subprocess.run([sys.executable, str(TOOL), f"http://127.0.0.1:{py.server_address[1]}",
                            f"http://127.0.0.1:{rs.server_address[1]}"], capture_output=True, text=True, timeout=120)
    finally:
        py.shutdown()
        rs.shutdown()
    return r.returncode, r.stdout + r.stderr


def test_r4_10_counted_votes_below_the_tip_must_be_the_same():
    code, out = compare([A, B, C], [A, B])                 # block 2, the tip being 3
    assert code == 1, out
    assert "/block/2 : counted_signers" in out


def test_the_same_counted_votes_are_the_same():
    code, out = compare([A, B, C], [A, B, C])
    assert code == 0, out
