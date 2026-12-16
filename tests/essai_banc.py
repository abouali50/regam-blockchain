"""The bench of the multi-site trial rehearsals (tests/test_essai_multisite*.py): the tool
loaded as a module, free ports, a repository holding this code, a stand-in for the mainnet
validator of every server, and the results of a complete attempt built from the tool's own
plan. Nothing here reaches a real server, a real validator or a real key.

Author: Aziz Mernissi."""
import hashlib
import http.server
import importlib.util
import json
import os
import shutil
import socket
import subprocess
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "deploy", "essai-multisite.sh")
# Another file of the tool may be put to the test (to reproduce a defect of an earlier
# version): REGAM_ESSAI_OUTIL_A_TESTER=<path>.
TOOL = os.environ.get("REGAM_ESSAI_OUTIL_A_TESTER") or os.path.join(ROOT, "deploy", "essai_multisite.py")
FAUX_SSH = os.path.join(ROOT, "tests", "faux_ssh.sh")
BEFORE = "997a32de344e14ed701914c670e5596ed49a40ee"
NAMES = [f"srv{n}" for n in range(1, 6)]


def load_tool(name="essai_multisite_outil"):
    spec = importlib.util.spec_from_file_location(name, TOOL)
    tool = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tool)
    return tool


def free_ports():
    """A base port with every port the five servers will use free above it, below the
    ports the system hands out to outgoing connections (32768 and above)."""
    for base in range(23000, 31000, 200):
        held = []
        try:
            for n in range(1, 6):
                for offset in (0, 1):
                    s = socket.socket()
                    s.bind(("127.0.0.1", base + 20 * n + offset))
                    held.append(s)
        except OSError:
            continue
        finally:
            for s in held:
                s.close()
        return base
    raise AssertionError("aucun port libre")


def repository(tmp_path):
    """A repository holding this code as it is now (committed or not), and its history."""
    depot = str(tmp_path / "depot")
    git = ["git", "-c", "user.name=essai", "-c", "user.email=essai@exemple.invalid"]
    subprocess.run(["git", "clone", "-q", ROOT, depot], check=True)
    changed = subprocess.run(["git", "ls-files", "-m", "-o", "--exclude-standard"], cwd=ROOT, capture_output=True,
                             text=True, check=True).stdout.split("\n")
    for name in filter(None, changed):
        if os.path.isfile(os.path.join(ROOT, name)):
            os.makedirs(os.path.dirname(os.path.join(depot, name)), exist_ok=True)
            shutil.copy(os.path.join(ROOT, name), os.path.join(depot, name))
    subprocess.run(git + ["add", "-A"], cwd=depot, check=True)
    subprocess.run(git + ["commit", "-q", "--allow-empty", "-m", "essai"], cwd=depot, check=True)
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=depot, capture_output=True, text=True, check=True).stdout.strip()
    assert subprocess.run(["git", "cat-file", "-e", BEFORE + "^{commit}"], cwd=depot).returncode == 0
    return depot, head


class Mainnet:
    """A stand-in for the mainnet validator of every server: what its API answers. `mode`
    makes it wrong in one way: "fige" (height frozen), "observateur" (not a validator),
    "seul" (no peer), "autre-chaine" (another chain id), "autre-genese", "recule"."""
    GENESE = "0568fed9d5d2378f056064cd9a5ba1a59536f775bf0b273016557c9d8ff16bcd"

    def __init__(self, block_s=0.5):
        self.mode, self.block_s = "normal", block_s
        self._base, self._t0, self._fixed = 1000, time.monotonic(), None
        stand_in = self

        class Answer(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                m = stand_in.mode
                stand_in.height = stand_in.hauteur()
                if self.path == "/status":
                    body = {"height": stand_in.height, "validators": 5, "peers": 0 if m == "seul" else 4,
                            "is_validator": m != "observateur", "chain_id": 999 if m == "autre-chaine" else 7342,
                            "genesis_hash": "00" * 32 if m == "autre-genese" else Mainnet.GENESE,
                            "tip_hash": hashlib.sha256(str(stand_in.height).encode()).hexdigest()}
                elif self.path.startswith("/block/"):
                    h = self.path.rsplit("/", 1)[1]
                    body = {"height": int(h), "hash": hashlib.sha256(h.encode()).hexdigest()}
                else:
                    body = {}
                data = json.dumps(body).encode()
                self.send_response(200 if body else 404)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *_):
                pass
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Answer)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def hauteur(self):
        """One chain, seen alike by the five servers: its height grows with time (one block
        every block_s), stays where it is when frozen, goes back when told to."""
        now = self._base + int((time.monotonic() - self._t0) / self.block_s)
        if self.mode == "fige":
            if self._fixed is None:
                self._fixed = now
            return self._fixed
        if self.mode == "recule":
            if self._fixed is None:
                self._fixed = now
            self._fixed -= 3
            return self._fixed
        self._fixed = None
        return now

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def environment(tmp_path, depot, head, mainnet, **extra):
    servers = tmp_path / "serveurs.txt"
    servers.write_text("# cinq serveurs\n" + "".join(f"srv{n} root@127.0.0.1\n" for n in range(1, 6)))
    env = dict(os.environ, FAUX_BASE=str(tmp_path / "serveurs"), FAUX_PORT=str(free_ports()),
               REGAM_SERVEURS=str(servers), REGAM_SSH=f"bash {FAUX_SSH}",
               REGAM_DEPOT=depot, REGAM_ESSAI_OUTIL=head, REGAM_ESSAI_OUTIL_FICHIER=TOOL,
               REGAM_ESSAI_DOSSIER=str(tmp_path / "ordinateur"), REGAM_ESSAI_BLOC_MS="1000", REGAM_ESSAI_EPOQUE="30",
               REGAM_ESSAI_BLOCS="32", REGAM_ESSAI_ATTENTE="120", REGAM_ESSAI_TENIR="6", REGAM_ESSAI_BATTEMENT_S="2",
               ESSAI_MAINNET_RPC=str(mainnet.port), ESSAI_GARDIEN_PAS_S="1", ESSAI_GARDIEN_MAINNET_S="8",
               ESSAI_GARDIEN_SILENCE_S="30")
    env.update(extra)
    return env


def nodes_running(tmp_path):
    out = subprocess.run(["pgrep", "-f", str(tmp_path / "serveurs")], capture_output=True, text=True).stdout.split()
    return [pid for pid in out if int(pid) != os.getpid()]


def nothing_left(tmp_path):
    for n in range(1, 6):
        root = tmp_path / "serveurs" / f"srv{n}"
        assert not (root / "var/lib/regam-essai").exists() and not (root / "opt/regam-essai").exists()
        assert not (root / "var/lib/regam-essai.inventaire.json").exists()
    assert nodes_running(tmp_path) == []


# ----------------------------------------------------------------- a complete attempt, by the plan

def complete_attempt(tool, tentative="t2", names=NAMES):
    """The results a complete attempt that went well gives, built from the tool's own plan:
    every proof, from the right machine, at the right phase, in order."""
    lines, clock = [], [1000.0]
    machine = {n: f"id{i}" for i, n in enumerate(names)}
    start = {"tentative": tentative, "pilote": "p" * 64, "outil": "a" * 40, "avant": "b" * 40, "apres": "a" * 40,
             "blocs": 160, "tenir": 20, "epoque": 150,
             "serveurs": [{"nom": n, "adresse": f"10.0.0.{i + 1}:28600", "identite": machine[n]} for i, n in enumerate(names)]}

    def r(phase, serveur, **fields):
        clock[0] += 1
        lines.append(dict(fields, phase=phase, serveur=serveur, tentative=tentative, quand=clock[0],
                          identite=machine.get(serveur), repetition=False))
    r("installation", "ordinateur", debut=start)
    for kind, phase, server, name in tool.plan(names):
        if kind == "etape":
            r(phase, server, etape=name)
        elif kind == "accord":
            expected = sorted(names[:4]) if name.startswith("a-quatre") else sorted(names)
            for n in expected:
                r(phase, n, etat={"pour": name, "alarme": None})
            r(phase, expected[0], accord={"nom": name, "ok": True, "serveurs": expected})
        elif kind == "attente":
            if name.startswith("retour"):
                r(phase, server, arret={"brutal": False, "debut": clock[0] + 1, "fin": clock[0] + 1.5})
                clock[0] += 10
                r(phase, server, attente={"nom": name, "secondes": 11.0, "pairs": 4, "attendus": 4, "chronometre": True,
                                          "limite": 240})
            else:
                r(phase, server, attente={"nom": name, "secondes": 5.0, "pairs": 3, "attendus": 3, "chronometre": False})
        elif kind == "mesure":
            r(phase, server, mesure={"nom": name, "de": 1000, "a": 1160, "blocs": 160, "blocs_comptes": 160, "attentes": 160,
                                     "complete": True, "hauteurs_ambigues": 0, "hauteurs_manquantes": 0,
                                     "arrivee_mediane_ms": 2000, "arrivee_p95_ms": 2100, "tours_manques": 0,
                                     "memoire_max_mo": 180.0})
        elif kind == "associations":
            same = 3 if name == "rotation-avant" else 4
            r(phase, server, associations={"nom": name, "ok": True, "identiques": same, "garanties": same,
                                           "differentes": 4 - same, "erreurs": []})
        elif kind == "isolement":
            r(phase, server, isolement={"nom": name, "tenu": True, "secondes": 20, "releves": 60})
        elif kind == "journal":
            r(phase, server, journal={"motif": name, "vu": True})
        elif kind == "mode":
            r(phase, server, mode={"demande": "pinned", "charge": "pinned"})
        elif kind == "version":
            r(phase, server, version={"avant": start["avant"], "apres": start["apres"]})
        elif kind == "mainnet":
            r(phase, server, mainnet={"present": True, "avance": True, "defauts": []})
        elif kind == "mainnet_accord":
            r(phase, server, mainnet_accord={"ok": True, "problemes": []})
        elif kind in ("filtrage", "limites"):
            r(phase, server, **{kind: {"verifie": True, "ok": True}})
        elif kind == "gardien":
            r(phase, server, gardien="demarre")
        elif kind == "fautes":
            r(phase, server, fautes={"nom": "x", "nombre": 0, "liste": []})
        elif kind == "sauvegarde":
            r(phase, server, sauvegarde={"signe_jusqu_a": 500, "hauteur": 500})
        elif kind == "restauration":
            r(phase, server, restauration={"sans_cle_pq": phase == "4c", "signe_jusqu_a": 500})
        elif kind == "reprise":
            r(phase, server, reprise={"hauteur": 600, "signe_jusqu_a": 500, "bloc_commun": 598, "blocs_sans_sa_signature": 100})
        elif kind == "nettoye":
            r(phase, server, nettoye={"enleve": [], "reste": [], "etat_initial": True, "alarmes": [],
                                      "mainnet": {"present": True, "ok": True, "defauts": [], "service": True, "siege": True,
                                                  "numero": 7342, "genese": tool.MAINNET_GENESE, "hauteur": 2000,
                                                  "recents": {"1999": "h1999", "2000": "h2000"}}})
        else:
            raise AssertionError(f"preuve inconnue du banc : {kind}")
    k = names[4]
    r("4e", k, version={"avant": start["apres"], "apres": start["avant"]})
    r("4e", k, version={"avant": start["avant"], "apres": start["apres"]})
    return lines
