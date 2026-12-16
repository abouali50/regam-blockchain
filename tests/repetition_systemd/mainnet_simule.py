"""Stand-in for the mainnet validator of one machine of the systemd rehearsal of the
multi-site trial (repetition.sh). It runs as the systemd service `regam-validator` and
answers on 127.0.0.1:26601 like a validator of the mainnet: chain 7342, official genesis,
validator, four peers, and a height that grows with the wall clock (one block every two
seconds), so that the five machines see the same chain. Nothing real: no key, no node.

Author: Aziz Mernissi."""
import hashlib
import http.server
import json
import time

GENESE = "0568fed9d5d2378f056064cd9a5ba1a59536f775bf0b273016557c9d8ff16bcd"
DEPART = 1_765_000_000          # a fixed moment: the five machines compute the same height


def hauteur():
    return 500_000 + int((time.time() - DEPART) / 2)


class Reponse(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        h = hauteur()
        if self.path == "/status":
            body = {"height": h, "validators": 5, "peers": 4, "is_validator": True, "chain_id": 7342,
                    "genesis_hash": GENESE, "tip_hash": hashlib.sha256(str(h).encode()).hexdigest()}
        elif self.path.startswith("/block/") and self.path.rsplit("/", 1)[1].isdigit() \
                and int(self.path.rsplit("/", 1)[1]) <= h:
            n = self.path.rsplit("/", 1)[1]
            body = {"height": int(n), "hash": hashlib.sha256(n.encode()).hexdigest()}
        else:
            body = {}
        data = json.dumps(body).encode()
        self.send_response(200 if body else 404)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *_):
        pass


http.server.ThreadingHTTPServer(("127.0.0.1", 26601), Reponse).serve_forever()
