#!/usr/bin/env python3
"""REGAM Blockchain - essai multisite : l'outil lancé SUR chaque serveur (version 3).

Personne ne tape ces commandes à la main : c'est deploy/essai-multisite.sh, lancé depuis
l'ordinateur de l'opérateur, qui les envoie aux serveurs, dans l'ordre. Le plan de
l'essai, ce qu'il mesure et ce qui l'arrête sont dans docs/ESSAI-MULTISITE.md.

L'essai installe sur chaque serveur un nœud d'un RÉSEAU D'ESSAI (une autre genèse, un
autre numéro de réseau, des clés créées pour l'essai), À CÔTÉ du validateur du mainnet,
sans y toucher :

                    essai                               mainnet (jamais modifié)
    code            /opt/regam-essai                    /opt/regam
    données         /var/lib/regam-essai                /var/lib/regam, /var/lib/regam-validator
    inventaire      /var/lib/regam-essai.inventaire.json
    services        regam-essai, regam-essai-gardien    regam-validator, regam-node@N
    ports           28600, 28601                        26600 à 26607
    utilisateur     regam-essai                         regam

Le nœud d'essai passe après le validateur : un demi-cœur et 512 Mo au plus, priorité
basse ; le gardien : un dixième de cœur et 96 Mo au plus. Ni l'un ni l'autre ne démarre
avec le serveur. Du mainnet, cet outil ne fait que LIRE : le service tourne-t-il, quelle
version, la hauteur avance-t-elle.

Python 3.10 ou plus, sans autre dépendance que le code du dépôt.

Auteur : Aziz Mernissi
"""
import argparse
import hashlib
import io
import json
import os
import shutil
import signal
import socket
import statistics
import subprocess
import sys
import tarfile
import time
import urllib.request

RACINE = os.environ.get("ESSAI_RACINE", "")                 # rehearsal only: another root for every path
SANS_SYSTEMD = os.environ.get("ESSAI_SANS_SYSTEMD") == "1"  # rehearsal only: plain processes
PORT = int(os.environ.get("ESSAI_PORT", "28600"))
TENTATIVE = os.environ.get("ESSAI_TENTATIVE", "")           # the attempt every result belongs to
PHASE = os.environ.get("ESSAI_PHASE", "")
CODE = RACINE + "/opt/regam-essai"
DONNEES = RACINE + "/var/lib/regam-essai"
INVENTAIRE = RACINE + "/var/lib/regam-essai.inventaire.json"   # beside the data: written before anything else
DEPOT, VERSION, OUTIL = CODE + "/depot", CODE + "/code", CODE + "/outil"
NOEUD, CREATION = DONNEES + "/noeud", DONNEES + "/creation"
SAUVEGARDE, MANIFESTE = DONNEES + "/sauvegarde.tar", DONNEES + "/sauvegarde.json"
CLE_EN_ATTENTE = DONNEES + "/cle-en-attente.json"       # key.json, kept out while a restored node catches up
DEMARRAGES = DONNEES + "/demarrages.json"               # how many times the node was started
RELANCE = DONNEES + "/relance.json"                     # when the node last went down (monotonic clock)
HISTORIQUE = DONNEES + "/fautes-historique.txt"         # faults of node folders that were erased
BATTEMENT, ALARME = DONNEES + "/battement.json", DONNEES + "/alarme.txt"
MARQUE = ".essai-multisite"                             # in each folder the trial creates: whose it is
UTILISATEUR = "regam-essai"
SERVICE, SERVICE_GARDIEN = "regam-essai", "regam-essai-gardien"
VALIDATEURS = 5
MAINNET_CODE = "/opt/regam"
# On a real server, a mainnet validator is ALWAYS expected beside the trial: its absence is
# an alarm, never "nothing to watch". In a rehearsal (ESSAI_RACINE), only if a stand-in is given.
MAINNET_RPC = int(os.environ.get("ESSAI_MAINNET_RPC") or 26601)
MAINNET_ATTENDU = not RACINE or bool(os.environ.get("ESSAI_MAINNET_RPC"))
GARDIEN_PAS = float(os.environ.get("ESSAI_GARDIEN_PAS_S", "3"))
GARDIEN_MAINNET = float(os.environ.get("ESSAI_GARDIEN_MAINNET_S", "40"))
GARDIEN_SILENCE = float(os.environ.get("ESSAI_GARDIEN_SILENCE_S", "600"))
GARDIEN_RESERVE = int(os.environ.get("ESSAI_GARDIEN_RESERVE_MO", "700"))
# Resources, all of the trial counted: the node and the watchdog.
MEMOIRE_NOEUD_MO, MEMOIRE_GARDIEN_MO = 512, 96
CPU_NOEUD, CPU_GARDIEN = 50, 10
MEMOIRE_MIN = 1500                   # MB available before installing: 608 for the trial, the rest kept
RETOUR_MAX = 240                     # seconds, from the node going down to a stable catch-up
INTERDITS = ("/opt/regam", "/var/lib/regam", "/var/lib/regam-validator", "/opt/regam-rsvm",
             "/var/lib/regam-rsvm", "/var/lib/regam-rsvm-public", "/var/lib/regam-rsvm-rust")
PORTS_PRIS = set(range(26600, 26608)) | set(range(27600, 27622))
PORTS = (PORT, PORT + 1)
# What a validator's backup must hold. sign_state.json (and .block) keeps it from signing
# twice at a height it already signed.
CLES = ("key.json", "node_key.json", "node_pq_key.json", "pq_pins.json", "config.json", "genesis.json",
        "sign_state.json", "sign_state.json.block")
MOTIFS = {
    "autre-cle": "refusé : il prouve une autre clé post-quantique",
    "sans-preuve": "refusé : il ne prouve plus la clé post-quantique",
}

UNITE_NOEUD = """# {marque} {tentative}
[Unit]
Description=REGAM Blockchain - ESSAI multisite - reseau d'essai, PAS le mainnet
After=network-online.target
Wants=network-online.target

[Service]
User={user}
Group={user}
WorkingDirectory={code}
ExecStart=/usr/bin/env python3 {outil}/tests/lanceur_fautes.py {home}
Restart=no
OOMScoreAdjust=500
Environment=PYTHONUNBUFFERED=1
Environment=PYTHONDONTWRITEBYTECODE=1
StandardOutput=append:{journal}
StandardError=inherit
NoNewPrivileges=yes
ProtectSystem=strict
ReadWritePaths={home}
ProtectHome=yes
PrivateTmp=yes
PrivateDevices=yes
ProtectKernelTunables=yes
ProtectControlGroups=yes
RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX
MemoryMax={memoire}M
CPUQuota={cpu}%
CPUWeight=20
IOWeight=20
Nice=10
TasksMax=128
"""

UNITE_GARDIEN = """# {marque} {tentative}
[Unit]
Description=REGAM Blockchain - ESSAI multisite, gardien : arrete l'essai si le mainnet ne suit plus

[Service]
ExecStart=/usr/bin/env python3 {outil}/deploy/essai_multisite.py gardien
Restart=always
RestartSec=2
Environment=PYTHONUNBUFFERED=1
Environment=PYTHONDONTWRITEBYTECODE=1
StandardOutput=append:{journal}
StandardError=inherit
MemoryMax={memoire}M
CPUQuota={cpu}%
"""


# ================================================================= small things

def nom_serveur():
    return os.environ.get("ESSAI_NOM") or socket.gethostname()


def dit(*parts):
    print(*parts, flush=True)


def resultat(**fields):
    """One line the report is built from, with the attempt and the phase it belongs to."""
    dit("RESULTAT " + json.dumps(dict(fields, serveur=nom_serveur(), tentative=TENTATIVE, phase=PHASE,
                                      quand=round(time.time(), 3)), ensure_ascii=False, sort_keys=True))


def echec(message, code=1):
    print(f"ERREUR ({nom_serveur()}) : {message}", file=sys.stderr, flush=True)
    sys.exit(code)


def lance(command, check=True, **kw):
    done = subprocess.run(command, capture_output=True, text=True, **kw)
    if check and done.returncode != 0:
        echec(f"{' '.join(map(str, command))} : {(done.stderr or done.stdout).strip()[-600:]}")
    return done


def rpc(port, path, timeout=4):
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=timeout) as answer:
            return json.loads(answer.read())
    except (OSError, ValueError):
        return None


def lit_json(path, default=None):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def ecrit_json(path, data, mode=0o644):
    tmp = f"{path}.{os.getpid()}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, mode)
    with os.fdopen(fd, "w") as f:
        json.dump(data, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def joignable(address, timeout=4):
    """"ouvert": something answers; "ferme": reached, nothing listens; "filtre": no answer."""
    host, port = address.rsplit(":", 1)
    s = socket.socket()
    s.settimeout(timeout)
    try:
        s.connect((host, int(port)))
        return "ouvert"
    except ConnectionRefusedError:
        return "ferme"
    except OSError:
        return "filtre"
    finally:
        s.close()


def port_libre(port):
    probe = socket.socket()
    probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        probe.bind(("0.0.0.0", port))
        return True
    except OSError:
        return False
    finally:
        probe.close()


def identite():
    """What tells this machine from another: its machine-id (and, in a rehearsal, its root)."""
    try:
        machine = open("/etc/machine-id").read().strip()
    except OSError:
        machine = socket.gethostname()
    return hashlib.sha256(f"{machine}|{RACINE}".encode()).hexdigest()[:24]


# ================================================================= guards

def garde_fous(alarme=True, gardien=True):
    """Before any action: own folders and ports only; no alarm of the watchdog; and, once
    the trial is installed, a watchdog that runs."""
    for path in (CODE, DONNEES):
        if path[len(RACINE):] in INTERDITS or not path[len(RACINE):].endswith("regam-essai"):
            echec(f"{path} n'est pas un dossier de l'essai")
    if not RACINE and set(PORTS) & PORTS_PRIS:
        echec(f"le port {PORT} est réservé au mainnet ou au testnet RSVM")
    if not RACINE and hasattr(os, "geteuid") and os.geteuid() != 0:
        echec("à lancer en root (ou avec sudo)")
    if alarme and os.path.exists(ALARME):
        echec("LE GARDIEN A ARRÊTÉ L'ESSAI sur ce serveur : " + open(ALARME).read().strip())
    if gardien and os.path.exists(INVENTAIRE) and os.path.isdir(DONNEES) and not gardien_actif():
        echec("le gardien de l'essai ne tourne pas sur ce serveur : rien ne continue sans lui")


# ================================================================= the mainnet: read only

def mainnet():
    """What this tool may know of the mainnet validator of this server. Nothing is written.
    "present" says whether one is EXPECTED here: on a real server always, even when it no
    longer answers (that is precisely what must be seen)."""
    if not MAINNET_ATTENDU:
        return {"present": False}
    status = rpc(MAINNET_RPC, "/status") or {}
    if SANS_SYSTEMD:
        services = ["simulé"] if status else []
    else:
        services = [s for s in ("regam-validator", "regam-node@1", "regam-node@2")
                    if lance(["systemctl", "is-active", "--quiet", s], check=False).returncode == 0]
    commit = lance(["git", "-C", MAINNET_CODE, "rev-parse", "HEAD"], check=False).stdout.strip() if not RACINE else ""
    return {"present": True, "services": services, "commit": commit, "hauteur": status.get("height"),
            "validateurs": status.get("validators"), "pairs": status.get("peers"), "siege": status.get("is_validator")}


def mainnet_avance(seconds=40):
    """Does the mainnet validator of this server follow its chain? A height going DOWN is
    never progress."""
    first = mainnet()
    if not first["present"]:
        return first, True
    if not first["services"] or first["hauteur"] is None:
        return first, False
    limit = time.monotonic() + seconds
    while time.monotonic() < limit:
        time.sleep(2)
        now = (rpc(MAINNET_RPC, "/status") or {}).get("height")
        if now is None or now < first["hauteur"]:
            return dict(first, hauteur=now, recul=now is not None), False
        if now > first["hauteur"]:
            return dict(first, hauteur=now), True
    return first, False


# ================================================================= the watchdog

def _pid(name):
    """The process of the trial node ("noeud") or of the watchdog ("gardien"), if it runs."""
    if SANS_SYSTEMD:
        try:
            pid = int(open(f"{DONNEES}/{name}.pid").read())
            with open(f"/proc/{pid}/stat") as f:
                return None if f.read().rsplit(")", 1)[1].split()[0] == "Z" else pid
        except (OSError, ValueError, IndexError):
            return None
    unit = SERVICE if name == "noeud" else SERVICE_GARDIEN
    out = lance(["systemctl", "show", unit, "-p", "MainPID", "--value"], check=False).stdout.strip()
    return int(out) if out.isdigit() and int(out) > 0 else None


def gardien_actif():
    if SANS_SYSTEMD:
        return _pid("gardien") is not None
    return lance(["systemctl", "is-active", "--quiet", SERVICE_GARDIEN], check=False).returncode == 0


def memoire_libre_mo():
    with open("/proc/meminfo") as f:
        return next(int(line.split()[1]) for line in f if line.startswith("MemAvailable")) // 1024


def gardien_regarde(memo, now=None, wall=None):
    """One look of the watchdog. Returns why the trial must stop, or None. `memo` keeps the
    highest mainnet height seen and since when it has not grown."""
    now = time.monotonic() if now is None else now
    wall = time.time() if wall is None else wall
    if MAINNET_ATTENDU:
        status = rpc(MAINNET_RPC, "/status", timeout=3)
        height = status.get("height") if isinstance(status, dict) else None
        if height is not None and memo.get("haut") is not None and height < memo["haut"]:
            return f"la hauteur du validateur du mainnet de ce serveur RECULE : {memo['haut']} puis {height}"
        if height is not None and (memo.get("haut") is None or height > memo["haut"]):
            memo["haut"], memo["depuis"] = height, now
        memo.setdefault("depuis", now)
        if now - memo["depuis"] >= GARDIEN_MAINNET:
            seen = "ne répond plus" if height is None else f"reste à la hauteur {height}"
            return f"le validateur du mainnet de ce serveur {seen} depuis {int(now - memo['depuis'])} s"
    # The operator's computer: only its pilot writes this file (action "battement").
    try:
        with open(BATTEMENT) as f:
            beat = json.load(f)
        when = float(beat["quand"])
        if "tentative" in memo and beat.get("tentative") != memo["tentative"]:
            return "le signal de présence vient d'une autre tentative"
    except FileNotFoundError:
        return "aucun signal de présence de l'ordinateur de l'opérateur"
    except (OSError, ValueError, KeyError, TypeError):
        return "le signal de présence de l'ordinateur de l'opérateur est illisible"
    if wall - when >= GARDIEN_SILENCE:
        return f"aucun signal de l'ordinateur de l'opérateur depuis {int(wall - when)} s (connexion perdue ?)"
    if when - wall > 60:
        return "le signal de présence est daté dans le futur"
    free = memoire_libre_mo()
    if free < GARDIEN_RESERVE:
        return f"mémoire libre du serveur : {free} Mo, sous la réserve de {GARDIEN_RESERVE} Mo"
    return None


def gardien_arrete_noeud():
    """Stop the trial node, by force. Never the mainnet."""
    if SANS_SYSTEMD:
        pid = _pid("noeud")
        if pid is not None:
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
    else:
        lance(["systemctl", "kill", "--signal=KILL", SERVICE], check=False)
        lance(["systemctl", "stop", SERVICE], check=False)


def gardien_arrete_tout(why):
    """The node first; then, if it can, the reason in alarme.txt. The node is stopped even
    when the reason cannot be written."""
    gardien_arrete_noeud()
    dit(f"{time.strftime('%H:%M:%S')} {nom_serveur()} : GARDIEN : {why}. Nœud d'essai arrêté.")
    try:
        with open(ALARME, "w") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S UTC', time.gmtime())} : {why}\n")
    except OSError as e:
        dit(f"{nom_serveur()} : GARDIEN : l'alarme n'a pas pu être écrite ({e}) ; le nœud reste arrêté")


def a_gardien(a):
    """Runs as root for as long as the trial is installed. Stops the trial node of this
    server, alone, if: the mainnet validator of this server stops following its chain or
    goes back; the operator's computer has been silent too long (or its signal is missing
    or unreadable); memory runs short. Once it has stopped the node it keeps it stopped,
    look after look, alarm file written or not. The mainnet validator is never touched."""
    memo, alarm = {}, None
    beat = lit_json(BATTEMENT, {})
    if isinstance(beat, dict) and beat.get("tentative"):
        memo["tentative"] = beat["tentative"]
    dit(f"{nom_serveur()} : gardien en marche (mainnet {'surveillé' if MAINNET_ATTENDU else 'absent'}, "
        f"immobile au plus {GARDIEN_MAINNET:g} s, silence au plus {GARDIEN_SILENCE:g} s, réserve {GARDIEN_RESERVE} Mo)")
    while os.path.isdir(DONNEES):
        if alarm is None and os.path.exists(ALARME):
            alarm = open(ALARME).read().strip() or "alarme"
        if alarm is None:
            alarm = gardien_regarde(memo)
            if alarm:
                gardien_arrete_tout(alarm)
        elif _pid("noeud") is not None:
            gardien_arrete_noeud()
        time.sleep(GARDIEN_PAS)


def a_battement(a):
    """Only the pilot on the operator's computer calls this: "I am still here"."""
    garde_fous(alarme=False, gardien=False)
    if not os.path.isdir(DONNEES):
        echec("l'essai n'est pas installé ici")
    ecrit_json(BATTEMENT, {"tentative": TENTATIVE, "quand": time.time()})


def a_gardien_demarrer(a):
    garde_fous(gardien=False)
    if not os.path.exists(BATTEMENT):
        echec("pas de signal de présence : le gardien ne démarre pas sans lui")
    if gardien_actif():
        dit(f"{nom_serveur()} : le gardien tourne déjà")
        return
    if SANS_SYSTEMD:
        with open(DONNEES + "/journal-gardien.txt", "ab") as log:
            p = subprocess.Popen([sys.executable, OUTIL + "/deploy/essai_multisite.py", "gardien"], stdout=log,
                                 stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True,
                                 env=dict(os.environ, PYTHONUNBUFFERED="1"))
        with open(DONNEES + "/gardien.pid", "w") as f:
            f.write(str(p.pid))
    else:
        lance(["systemctl", "start", SERVICE_GARDIEN])
    for _ in range(20):
        if gardien_actif():
            dit(f"{nom_serveur()} : gardien démarré")
            resultat(gardien="demarre")
            return
        time.sleep(0.25)
    echec("le gardien de l'essai ne démarre pas")


# ================================================================= the trial node

def journal_noeud():
    return DONNEES + "/journal-noeud.txt"


def actif():
    if SANS_SYSTEMD:
        return _pid("noeud") is not None
    return lance(["systemctl", "is-active", "--quiet", SERVICE], check=False).returncode == 0


def demarrages():
    return int((lit_json(DEMARRAGES, {}) or {}).get("n", 0))


def demarre():
    if actif():
        return
    if not os.path.exists(NOEUD + "/config.json"):
        echec(f"ce serveur n'a pas de nœud d'essai ({NOEUD})")
    ecrit_json(DEMARRAGES, {"n": demarrages() + 1})        # a backup older than this start is no longer valid
    if SANS_SYSTEMD:
        with open(journal_noeud(), "ab") as log:
            p = subprocess.Popen([sys.executable, OUTIL + "/tests/lanceur_fautes.py", NOEUD], cwd=VERSION,
                                 stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True,
                                 env=dict(os.environ, PYTHONPATH="", PYTHONUNBUFFERED="1", PYTHONIOENCODING="utf-8"))
        with open(DONNEES + "/noeud.pid", "w") as f:
            f.write(str(p.pid))
    else:
        lance(["systemctl", "start", SERVICE])
    for _ in range(60):
        if rpc(PORT + 1, "/status") is not None:
            return
        if not actif():
            break
        time.sleep(0.5)
    echec("le nœud d'essai ne démarre pas ; fin de son journal :\n" + fin_du_journal())


def arrete(brutal=False):
    """Stop the trial node. The moment it goes down starts the clock of its return."""
    pid = _pid("noeud")
    if pid is None:
        return
    ecrit_json(RELANCE, {"monotone": time.monotonic(), "quand": time.time()})
    begun = time.time()
    if SANS_SYSTEMD:
        os.kill(pid, signal.SIGKILL if brutal else signal.SIGTERM)
        for _ in range(100):
            if _pid("noeud") is None:
                break
            time.sleep(0.2)
        try:
            os.waitpid(pid, os.WNOHANG)
        except OSError:
            pass
    elif brutal:
        lance(["systemctl", "kill", "--signal=KILL", SERVICE], check=False)
        lance(["systemctl", "stop", SERVICE], check=False)
        lance(["systemctl", "reset-failed", SERVICE], check=False)
    else:
        lance(["systemctl", "stop", SERVICE], check=False)
    resultat(arret=dict(brutal=brutal, debut=round(begun, 3), fin=round(time.time(), 3)))
    if actif():
        echec("le nœud d'essai ne s'arrête pas")


def usage():
    """(seconds of computing, bytes of memory now, peak bytes), or None when unknown."""
    pid = _pid("noeud")
    if pid is None:
        return None
    if SANS_SYSTEMD:
        try:
            with open(f"/proc/{pid}/stat") as f:
                fields = f.read().rsplit(")", 1)[1].split()
            with open(f"/proc/{pid}/status") as f:
                status = dict(line.split(":", 1) for line in f if ":" in line)
        except OSError:
            return None
        cpu = (int(fields[11]) + int(fields[12])) / os.sysconf("SC_CLK_TCK")
        return cpu, int(status["VmRSS"].split()[0]) * 1024, int(status["VmHWM"].split()[0]) * 1024
    shown = lance(["systemctl", "show", SERVICE, "-p", "CPUUsageNSec", "-p", "MemoryCurrent", "-p", "MemoryPeak"],
                  check=False).stdout
    values = dict(line.split("=", 1) for line in shown.splitlines() if "=" in line)

    def number(key):
        return int(values[key]) if values.get(key, "").isdigit() else None
    cpu, current, peak = number("CPUUsageNSec"), number("MemoryCurrent"), number("MemoryPeak")
    if cpu is None or current is None:
        return None
    return cpu / 1e9, current, peak


def fin_du_journal(lines=15):
    try:
        with open(journal_noeud(), "rb") as f:
            f.seek(max(0, os.path.getsize(journal_noeud()) - 4000))
            return "\n".join(f.read().decode("utf-8", "replace").splitlines()[-lines:])
    except OSError:
        return "(pas de journal)"


def journal_depuis(offset):
    try:
        with open(journal_noeud(), "rb") as f:
            f.seek(offset)
            return f.read().decode("utf-8", "replace")
    except OSError:
        return ""


def taille_journal():
    try:
        return os.path.getsize(journal_noeud())
    except OSError:
        return 0


def fautes():
    """Every fault the node counted against a peer, those of erased folders included:
    (time, weight, address, reason)."""
    out = []
    for path in (HISTORIQUE, NOEUD + "/fautes.txt"):
        try:
            lines = open(path).read().splitlines()
        except OSError:
            continue
        for line in lines:
            parts = line.split(" ", 3)
            if len(parts) == 4:
                out.append([float(parts[0]), float(parts[1]), parts[2], parts[3]])
    return out


def a_nous(path):
    if RACINE or SANS_SYSTEMD:
        return
    lance(["chown", "-R", f"{UTILISATEUR}:{UTILISATEUR}", path])


def version_installee():
    return lance(["git", "-C", VERSION, "rev-parse", "HEAD"], check=False).stdout.strip()


# ================================================================= inventory: what the trial owns

def etat_systeme():
    """What the clean-up must find again: units, user, firewall rules, ports, folders."""
    units = sorted(n for n in os.listdir("/etc/systemd/system") if n.startswith("regam-essai")) \
        if not SANS_SYSTEMD and os.path.isdir("/etc/systemd/system") else []
    user = (not SANS_SYSTEMD) and lance(["id", UTILISATEUR], check=False).returncode == 0
    rules = []
    if not SANS_SYSTEMD and shutil.which("ufw"):
        rules = sorted(line.strip() for line in lance(["ufw", "status"], check=False).stdout.splitlines()
                       if any(f"{p}/tcp" in line for p in PORTS))
    return {"unites": units, "utilisateur": user, "ufw": rules, "ports_libres": [port_libre(p) for p in PORTS],
            "dossiers": [os.path.exists(p) for p in (CODE, DONNEES)]}


def inventaire():
    return lit_json(INVENTAIRE)


def note(kind, name):
    """Written to the inventory BEFORE the resource is made: a crash in between leaves at
    worst a note of something that does not exist, never a resource nobody knows of."""
    inv = inventaire()
    inv["crees"].append({"genre": kind, "nom": name})
    ecrit_json(INVENTAIRE, inv)


def marque(path):
    with open(os.path.join(path, MARQUE), "w") as f:
        f.write(inventaire()["tentative"] + "\n")


def a_nous_appartient(path):
    try:
        return open(os.path.join(path, MARQUE)).read().strip() == inventaire()["tentative"]
    except (OSError, TypeError, KeyError):
        return False


def obstacles_installation():
    """Anything already there that the trial would take or touch: refused."""
    found = []
    for path in (INVENTAIRE, CODE, DONNEES):
        if os.path.lexists(path):
            found.append(f"{path} existe déjà")
    if not SANS_SYSTEMD:
        for name in (SERVICE, SERVICE_GARDIEN):
            if os.path.lexists(f"/etc/systemd/system/{name}.service"):
                found.append(f"le service {name} existe déjà")
        if lance(["id", UTILISATEUR], check=False).returncode == 0:
            found.append(f"l'utilisateur {UTILISATEUR} existe déjà")
    for port in PORTS:
        if not port_libre(port):
            found.append(f"le port {port} est déjà pris")
    return found


# ================================================================= actions: survey and install

def a_releve(a):
    """Read only: can the trial be installed here, and how is the mainnet validator?"""
    obstacles, remarques = [], []
    if sys.version_info < (3, 10):
        obstacles.append(f"Python {sys.version.split()[0]} : il faut 3.10 ou plus")
    crypto = lance([sys.executable, "-c", "import cryptography;from cryptography.hazmat.primitives.asymmetric import "
                    "mldsa, mlkem;mldsa.MLDSA65PrivateKey.generate();mlkem.MLKEM768PrivateKey.generate();"
                    "print(cryptography.__version__)"], check=False)
    if crypto.returncode != 0:
        obstacles.append("la bibliothèque cryptography post-quantique manque à python3")
    for tool in ("git", "tar") + (() if SANS_SYSTEMD else ("systemctl",)):
        if shutil.which(tool) is None:
            obstacles.append(f"{tool} est absent")
    obstacles += obstacles_installation()
    free_mb = memoire_libre_mo()
    parent = os.path.dirname(DONNEES) if os.path.exists(os.path.dirname(DONNEES)) else "/"
    disk_gb = shutil.disk_usage(parent).free / 1e9
    cores, load = os.cpu_count() or 1, os.getloadavg()[0]
    if free_mb < MEMOIRE_MIN:
        obstacles.append(f"mémoire libre : {free_mb} Mo (il en faut {MEMOIRE_MIN} : l'essai en prend au plus "
                         f"{MEMOIRE_NOEUD_MO + MEMOIRE_GARDIEN_MO}, le gardien en garde {GARDIEN_RESERVE} au serveur)")
    if disk_gb < 3:
        obstacles.append(f"disque libre : {disk_gb:.1f} Go (il en faut 3)")
    if load > cores:
        remarques.append(f"serveur chargé : charge {load:.1f} pour {cores} cœur(s)")
    main = mainnet()
    if MAINNET_ATTENDU and (not main["services"] or main["hauteur"] is None):
        obstacles.append("le validateur du mainnet ne répond pas sur ce serveur : on n'installe rien à côté "
                         "d'un validateur qui ne va pas bien")
    address = f"{socket.gethostbyname(a.adresse) if a.adresse else '127.0.0.1'}:{PORT}"
    for other in filter(None, a.autres.split(",")):
        other = other if ":" in other else f"{socket.gethostbyname(other)}:{PORT}"
        if other != address and joignable(other) == "filtre":
            remarques.append(f"aucune réponse de {other} : il faudra ouvrir {PORT}/tcp chez l'hébergeur de ce serveur-là")
    dit(f"{nom_serveur()} ({address.split(':')[0]}) : {cores} cœur(s), charge {load:.2f}, mémoire libre {free_mb} Mo, "
        f"disque libre {disk_gb:.0f} Go, Python {sys.version.split()[0]}, cryptography {crypto.stdout.strip() or '?'}")
    if main["present"]:
        dit(f"  mainnet : services {', '.join(main['services']) or 'AUCUN'} ; version installée {main['commit'][:12] or '?'} ; "
            f"hauteur {main['hauteur']} ; {main['validateurs']} validateurs ; {main['pairs']} pairs")
    for line in obstacles:
        dit("  OBSTACLE : " + line)
    for line in remarques:
        dit("  remarque : " + line)
    resultat(releve=dict(adresse=address, identite=identite(), coeurs=cores, charge=round(load, 2), memoire_libre_mo=free_mb,
                         disque_libre_go=round(disk_gb, 1), python=sys.version.split()[0],
                         cryptography=crypto.stdout.strip(), obstacles=obstacles, remarques=remarques, mainnet=main))
    dit(f"ADRESSE {address}")
    dit(f"IDENTITE {identite()}")
    if obstacles:
        sys.exit(1)


def a_identite(a):
    dit(f"IDENTITE {identite()}")


def a_joindre(a):
    """Before any node starts: does this server get an answer from the trial port of the
    others? Nothing listens yet, so an open path answers "refused" at once."""
    closed = [o for o in filter(None, a.adresses.split(",")) if o != a.moi and joignable(o) == "filtre"]
    if closed:
        echec("aucune réponse du port d'essai de : " + ", ".join(closed) + ". Il est sans doute fermé par le pare-feu "
              "de l'hébergeur de ce serveur-là : ouvre-y ce port en TCP, puis relance l'essai après « nettoyer »")
    dit(f"{nom_serveur()} : le port d'essai des autres serveurs lui répond")


def a_installer(a):
    """The trial's own code, folders, user and services. Each resource is noted in the
    inventory before it is made. Nothing is started."""
    garde_fous(gardien=False)
    for commit in (a.outil, a.avant, a.apres):
        if len(commit) != 40 or any(c not in "0123456789abcdef" for c in commit):
            echec(f"version invalide (il faut les 40 chiffres) : {commit}")
    found = obstacles_installation()
    if found:
        echec("rien n'est installé : " + " ; ".join(found))
    os.makedirs(os.path.dirname(INVENTAIRE), exist_ok=True)
    ecrit_json(INVENTAIRE, {"tentative": TENTATIVE, "avant_installation": etat_systeme(), "crees": [],
                            "versions": {"outil": a.outil, "avant": a.avant, "apres": a.apres}})
    note("dossier", DONNEES)
    os.makedirs(DONNEES)
    marque(DONNEES)
    os.chmod(DONNEES, 0o755)
    note("dossier", CODE)
    os.makedirs(CODE)
    marque(CODE)
    if os.environ.get("ESSAI_PANNE_APRES") == "dossiers":       # rehearsal: an install cut short here
        os.kill(os.getpid(), signal.SIGKILL)
    lance(["git", "clone", "-q", "--no-checkout", a.depot, DEPOT])
    for path, commit in ((OUTIL, a.outil), (VERSION, a.avant)):
        if lance(["git", "-C", DEPOT, "cat-file", "-e", commit + "^{commit}"], check=False).returncode != 0:
            echec(f"la version {commit[:12]} n'est pas dans {a.depot}")
        lance(["git", "-C", DEPOT, "worktree", "add", "-q", "-f", "--detach", path, commit])
    if lance(["git", "-C", DEPOT, "cat-file", "-e", a.apres + "^{commit}"], check=False).returncode != 0:
        echec(f"la version {a.apres[:12]} n'est pas dans {a.depot}")
    lance(["chmod", "-R", "go+rX", CODE])
    if not SANS_SYSTEMD:
        note("utilisateur", UTILISATEUR)
        lance(["useradd", "--system", "--no-create-home", "--home-dir", DONNEES, "--shell", "/usr/sbin/nologin", UTILISATEUR])
        for name, text in ((SERVICE, UNITE_NOEUD.format(marque=MARQUE, tentative=TENTATIVE, user=UTILISATEUR, code=VERSION,
                                                        outil=OUTIL, home=NOEUD, journal=journal_noeud(),
                                                        memoire=MEMOIRE_NOEUD_MO, cpu=CPU_NOEUD)),
                           (SERVICE_GARDIEN, UNITE_GARDIEN.format(marque=MARQUE, tentative=TENTATIVE, outil=OUTIL,
                                                                  journal=DONNEES + "/journal-gardien.txt",
                                                                  memoire=MEMOIRE_GARDIEN_MO, cpu=CPU_GARDIEN))):
            path = f"/etc/systemd/system/{name}.service"
            note("unite", name)
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
            with os.fdopen(fd, "w") as f:
                f.write(text)
        lance(["systemctl", "daemon-reload"])
        status = lance(["ufw", "status"], check=False).stdout if shutil.which("ufw") else ""
        if "Status: active" in status and f"{PORT}/tcp" not in status:
            note("ufw", PORT)
            lance(["ufw", "allow", f"{PORT}/tcp"])
    dit(f"{nom_serveur()} : essai installé (code {CODE}, données {DONNEES}, version de départ {a.avant[:12]}), rien n'est démarré")
    resultat(installe=dict(outil=a.outil, avant=a.avant, apres=a.apres))


def a_empreinte_pilote(a):
    dit("PILOTE " + sha256(OUTIL + "/deploy/essai-multisite.sh"))


def a_creer(a):
    """On the first server only: the keys and the genesis of the trial network."""
    garde_fous()
    addresses = [x for x in a.adresses.split(",") if x]
    if len(addresses) != VALIDATEURS:
        echec(f"il faut {VALIDATEURS} adresses, {len(addresses)} données")
    if os.path.exists(NOEUD + "/key.json") or os.path.exists(CREATION):
        echec("un réseau d'essai existe déjà ici")
    command = [sys.executable, "-m", "regam", "init", "--dir", CREATION, "--validators", str(VALIDATEURS),
               "--host", "127.0.0.1", "--listen", "0.0.0.0", "--base-port", str(PORT + 100), "--epoch-blocks", str(a.epoque)]
    if a.bloc_ms:
        command += ["--block-time-ms", str(a.bloc_ms)]
    lance(command, cwd=VERSION, env=dict(os.environ, PYTHONPATH="", PYTHONDONTWRITEBYTECODE="1"))
    ids = [json.load(open(f"{CREATION}/node{i}/node_key.json"))["public_key"] for i in range(1, VALIDATEURS + 1)]
    for i, address in enumerate(addresses):
        path = f"{CREATION}/node{i + 1}/config.json"
        config = json.load(open(path))
        config.update(listen_host="0.0.0.0", p2p_port=int(address.rsplit(":", 1)[1]), rpc_host="127.0.0.1",
                      rpc_port=int(address.rsplit(":", 1)[1]) + 1, public_addr=address, allowed_peers=[],
                      peers=[f"{ids[j]}@{addresses[j]}" for j in range(VALIDATEURS) if j != i])
        with open(path, "w") as f:
            json.dump(config, f, indent=1)
    genesis = json.load(open(CREATION + "/genesis.json"))
    members = sorted(json.load(open(f"{CREATION}/node{i}/key.json"))["address"] for i in range(1, VALIDATEURS + 1))
    dit(f"réseau d'essai créé : numéro de réseau {genesis['params']['chain_id']} (ce n'est pas celui du mainnet), "
        f"{VALIDATEURS} validateurs d'essai, époque de {a.epoque} blocs")
    dit("COMITE " + ",".join(members))
    resultat(reseau=dict(numero=genesis["params"]["chain_id"], epoque=a.epoque, bloc_ms=genesis["params"]["block_time_ms"],
                         adresses=addresses, noeuds=ids, comite=members))


def a_emballer(a):
    garde_fous()
    source = f"{CREATION}/node{a.numero}"
    if not os.path.isdir(source):
        echec(f"pas de nœud {a.numero} dans {CREATION}")
    with tarfile.open(fileobj=sys.stdout.buffer, mode="w|") as tar:
        for name in sorted(os.listdir(source)):
            tar.add(os.path.join(source, name), arcname=name)
        tar.add(CREATION + "/genesis.json", arcname="genesis.json")


def _deballe(stream, wanted=None):
    os.makedirs(NOEUD, exist_ok=True)
    os.chmod(NOEUD, 0o700)
    names = []
    with tarfile.open(fileobj=stream, mode="r|") as tar:
        for member in tar:
            if not member.isfile() or "/" in member.name or member.name.startswith(".") or member.size > 5_000_000:
                echec(f"contenu inattendu dans l'archive : {member.name}")
            if wanted is not None and member.name not in wanted:
                continue
            data = tar.extractfile(member).read()
            fd = os.open(os.path.join(NOEUD, member.name), os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, "wb") as f:
                f.write(data)
            names.append(member.name)
    a_nous(NOEUD)
    return names


def a_recevoir(a):
    garde_fous()
    if os.path.exists(NOEUD + "/key.json"):
        echec("ce serveur a déjà un nœud d'essai")
    names = _deballe(sys.stdin.buffer)
    if not {"key.json", "node_key.json", "config.json", "genesis.json"} <= set(names):
        echec(f"archive incomplète : {names}")
    dit(f"{nom_serveur()} : nœud d'essai reçu")


def a_oublier_creation(a):
    garde_fous()
    shutil.rmtree(CREATION, ignore_errors=True)
    dit(f"{nom_serveur()} : les clés d'essai des autres serveurs sont effacées d'ici")


# ================================================================= actions: the node

def a_demarrer(a):
    garde_fous()
    demarre()
    dit(f"{nom_serveur()} : nœud d'essai démarré, version {version_installee()[:12]}"
        + (" (OBSERVATEUR : sa clé de validateur est mise de côté)" if os.path.exists(CLE_EN_ATTENTE) else ""))


def a_arreter(a):
    garde_fous()
    arrete()
    dit(f"{nom_serveur()} : nœud d'essai arrêté")


def a_tuer(a):
    garde_fous()
    arrete(brutal=True)
    dit(f"{nom_serveur()} : nœud d'essai interrompu brutalement")


def a_version(a):
    garde_fous()
    before = version_installee()
    arrete()
    lance(["git", "-C", VERSION, "checkout", "-q", "--detach", a.commit])
    demarre()
    dit(f"{nom_serveur()} : version {before[:12]} -> {a.commit[:12]}, nœud relancé")
    resultat(version=dict(avant=before, apres=a.commit))


def etat():
    port = PORT + 1
    status = rpc(port, "/status")
    out = {"actif": actif(), "version": version_installee(), "mode": None, "repond": status is not None,
           "observateur": os.path.exists(CLE_EN_ATTENTE)}
    config = lit_json(NOEUD + "/config.json", {}) or {}
    out["mode"] = config.get("pq_auth", "learn")
    out["pairs_attendus"] = sorted(p.split("@")[0] for p in config.get("peers", []))
    key = lit_json(NOEUD + "/key.json", {}) or {}
    out["adresse_validateur"] = key.get("address")
    if status is not None:
        height = status["height"]
        recent, signers = {}, {}
        for h in range(max(1, height - 39), height + 1):
            block = rpc(port, f"/block/{h}")
            if block is not None:
                recent[str(h)] = block["hash"]
                for signer in block.get("signers", []):
                    signers[signer] = signers.get(signer, 0) + 1
        peers = rpc(port, "/peers") or {}
        committee = rpc(port, "/validators") or {}
        out.update(hauteur=height, genese=status["genesis_hash"], validateurs=status["validators"], pairs=status["peers"],
                   siege=status["is_validator"], recents=recent, signataires=signers, noeud=peers.get("node_id"),
                   connectes=peers.get("connected", []), comite=sorted(v["address"] for v in committee.get("validators", [])))
    return out


def a_etat(a):
    garde_fous(alarme=False, gardien=False)
    alarm = open(ALARME).read().strip() if os.path.exists(ALARME) else None
    if alarm:
        dit(f"{nom_serveur()} : LE GARDIEN A ARRÊTÉ L'ESSAI : {alarm}")
    e = etat()
    e.update(alarme=alarm, gardien=gardien_actif(), mainnet=mainnet())
    if e["repond"]:
        dit(f"{nom_serveur()} : essai hauteur {e['hauteur']}, {e['pairs']} pair(s), {e['validateurs']} validateurs, "
            f"version {e['version'][:12]}, réglage {e['mode']}, gardien {'en marche' if e['gardien'] else 'ARRÊTÉ'}")
    else:
        dit(f"{nom_serveur()} : le nœud d'essai ne répond pas ({'en marche' if e['actif'] else 'arrêté'}), "
            f"gardien {'en marche' if e['gardien'] else 'ARRÊTÉ'}")
    if e["mainnet"]["present"]:
        dit(f"  mainnet : {', '.join(e['mainnet']['services']) or 'SERVICE ARRÊTÉ'}, hauteur {e['mainnet']['hauteur']}")
    resultat(etat=e)


def a_hauteur(a):
    status = rpc(PORT + 1, "/status")
    if status is None:
        echec("le nœud d'essai ne répond pas")
    dit(f"HAUTEUR {status['height']}")


def retour_stable(samples, wanted_peers, minimum, hold=5.0):
    """From (time, peers, height) samples: the time at which the node had all its peers,
    had caught up (height >= minimum) and kept both, its height growing, for `hold`
    seconds. None if that never happened."""
    start = None
    for t, peers, height in samples:
        if peers is not None and peers >= wanted_peers and height is not None and height >= minimum:
            if start is None:
                start = (t, height)
            elif t - start[0] >= hold and height > start[1]:
                return start[0]
        else:
            start = None
    return None


def isole(samples, hold):
    """From (time, peers) samples taken while the node answers: False as soon as it is
    seen with a peer; True once it has been seen with NO peer for `hold` seconds; None
    while it is too early to say."""
    if not samples:
        return None
    if any(peers for _, peers in samples):
        return False
    return True if samples[-1][0] - samples[0][0] >= hold else None


def a_attendre(a):
    """Wait for the node to come back (all its peers, caught up, stable), or, with
    --isole, to stay without any peer: kept out by the others. A single peer seen while
    it must stay out fails at once."""
    garde_fous()
    port, begun = PORT + 1, time.monotonic()
    # a return is timed from the moment the node went down; any other wait from now
    went_down = (lit_json(RELANCE, {}) or {}) if a.nom.startswith("retour") else {}
    clock = float(went_down.get("monotone", begun))
    samples, answered = [], False
    while time.monotonic() - begun < a.delai:
        status = rpc(port, "/status", timeout=2)
        now = time.monotonic()
        if status is not None:
            answered = True
            if a.isole:
                samples.append((now, status["peers"]))
                seen = isole(samples, a.tenir)
                if seen is False:
                    resultat(isolement=dict(nom=a.nom, tenu=False, pairs=status["peers"]))
                    echec(f"« {a.nom} » : le nœud a été ADMIS par {status['peers']} pair(s) alors qu'il devait être refusé")
                if seen:
                    dit(f"{nom_serveur()} : aucun pair pendant {a.tenir:g} s : il est tenu à l'écart")
                    resultat(isolement=dict(nom=a.nom, tenu=True, secondes=round(now - samples[0][0], 1)))
                    return
            else:
                samples.append((now, status["peers"], status["height"]))
                at = retour_stable(samples, a.pairs, a.hauteur_min)
                if at is not None:
                    took = at - clock
                    dit(f"{nom_serveur()} : {status['peers']} pair(s), hauteur {status['height']}, stable ; retour en "
                        f"{took:.1f} s depuis l'arrêt du nœud")
                    resultat(attente=dict(nom=a.nom, secondes=round(took, 1), pairs=status["peers"], hauteur=status["height"],
                                          limite=RETOUR_MAX))
                    if a.nom.startswith("retour") and took > RETOUR_MAX:
                        echec(f"« {a.nom} » : retour en {took:.0f} s, au-delà de {RETOUR_MAX} s")
                    return
        time.sleep(0.25 if a.isole else 0.5)
    if a.isole and not answered:
        echec(f"« {a.nom} » : le nœud ne répond pas")
    resultat(attente=dict(nom=a.nom, secondes=None, limite=RETOUR_MAX))
    echec(f"attente dépassée ({a.delai:g} s) pour « {a.nom} » ; fin du journal :\n" + fin_du_journal())


def a_comparer(a):
    """From the states of several servers (standard input): same chain, each connected to
    exactly its expected peers, the expected committee, every member taking part."""
    states = []
    for line in sys.stdin:
        if line.startswith("RESULTAT "):
            data = json.loads(line[9:])
            if "etat" in data:
                states.append((data["serveur"], data["etat"]))
    if len(states) != a.serveurs:
        echec(f"{len(states)} état(s) reçu(s), {a.serveurs} attendus")
    expected_committee = sorted(filter(None, a.comite.split(",")))
    if len(expected_committee) != VALIDATEURS:
        echec(f"comité attendu : {len(expected_committee)} membre(s) donnés, {VALIDATEURS} attendus")
    partial = a.serveurs < VALIDATEURS
    problems = []
    for name, e in states:
        if e.get("alarme"):
            problems.append(f"{name} : LE GARDIEN A ARRÊTÉ L'ESSAI : {e['alarme']}")
        if not e.get("gardien"):
            problems.append(f"{name} : le gardien ne tourne pas")
        m = e.get("mainnet") or {}
        if m.get("present") and (not m.get("services") or m.get("hauteur") is None):
            problems.append(f"{name} : LE VALIDATEUR DU MAINNET NE RÉPOND PLUS")
        if not e.get("repond"):
            problems.append(f"{name} : le nœud d'essai ne répond pas")
    alive = [(n, e) for n, e in states if e.get("repond")]
    if alive and len(alive) == len(states):
        if len({e["genese"] for _, e in alive}) != 1:
            problems.append("les serveurs ne suivent pas la même genèse")
        heights = [e["hauteur"] for _, e in alive]
        if max(heights) - min(heights) > a.ecart:
            problems.append(f"hauteurs trop écartées : {dict((n, e['hauteur']) for n, e in alive)}")
        common = set.intersection(*(set(e["recents"]) for _, e in alive))
        if not common:
            problems.append("aucune hauteur commune à comparer")
        else:
            at = max(common, key=int)
            if len({e["recents"][at] for _, e in alive}) != 1:
                problems.append(f"DIVERGENCE : à la hauteur {at}, les serveurs n'ont pas le même bloc")
        ids = {e.get("noeud") for _, e in alive}
        for name, e in alive:
            if expected_committee and e["comite"] != expected_committee:
                problems.append(f"{name} : comité de {len(e['comite'])} membre(s), différent du comité attendu")
            wanted = set(e["pairs_attendus"]) & ids if partial else set(e["pairs_attendus"])
            if set(e["connectes"]) != wanted:
                problems.append(f"{name} : relié à {len(e['connectes'])} pair(s) ; attendus exactement {len(wanted)}, "
                                "ses pairs configurés" + (" présents" if partial else ""))
            if a.participation:
                missing = [m for m in expected_committee if not e["signataires"].get(m)]
                if missing:
                    problems.append(f"{name} : {len(missing)} membre(s) du comité n'ont signé aucun des "
                                    f"{len(e['recents'])} derniers blocs")
    if problems:
        resultat(accord=dict(nom=a.nom, ok=False, problemes=problems))
        echec("les serveurs ne sont pas d'accord :\n  " + "\n  ".join(problems))
    dit(f"même chaîne sur {len(alive)} serveur(s), hauteur {min(e['hauteur'] for _, e in alive)}, comité de "
        f"{len(expected_committee)}, chacun relié exactement à ses pairs attendus")
    resultat(accord=dict(nom=a.nom, ok=True, serveurs=len(alive), hauteur=min(e["hauteur"] for _, e in alive)))


def a_mainnet(a):
    """Read only. Stops the trial node of this server if its mainnet validator does not follow."""
    garde_fous(gardien=False)
    seen, ok = mainnet_avance()
    if not seen["present"]:
        dit(f"{nom_serveur()} : pas de validateur du mainnet attendu ici (répétition)")
    elif ok:
        dit(f"{nom_serveur()} : le validateur du mainnet suit sa chaîne (hauteur {seen['hauteur']})")
    resultat(mainnet=dict(seen, avance=ok))
    if not ok:
        gardien_arrete_tout("le validateur du mainnet ne suit plus sa chaîne (vu par la commande « mainnet »)")
        echec("LE VALIDATEUR DU MAINNET NE SUIT PLUS SA CHAÎNE. Le nœud d'essai de ce serveur vient d'être arrêté. "
              "Regarde : systemctl status regam-validator")


# ================================================================= actions: cards, mode, keys

def pq(args, stdin=None):
    return subprocess.run([sys.executable, "-m", "regam", "pq", "--home", NOEUD, *args], cwd=VERSION, input=stdin,
                          capture_output=True, text=True, env=dict(os.environ, PYTHONPATH="", PYTHONDONTWRITEBYTECODE="1",
                                                                    PYTHONIOENCODING="utf-8"))


def a_fiche(a):
    garde_fous()
    out = pq(["--fiche"])
    card = out.stdout.strip()
    if out.returncode != 0 or len(card.split()) != 5:
        echec(f"pas de fiche signée : {out.stderr.strip()[-400:]}")
    dit("FICHE " + card)


def lire_verification(text):
    """What `regam pq --verifier` said: counts, and the lines that are errors."""
    sure = None
    for line in text.splitlines():
        if line.startswith("associations vérifiées") and "dont" in line:
            sure = int(line.split("dont")[1].split()[0])
    return {"identiques": text.count("IDENTIQUE"), "differentes": text.count("DIFFÉRENTE"),
            "pas_vues": text.count("PAS ENCORE VUE"), "garanties": sure, "fixees": text.count("fixée par fiche"),
            "erreurs": [line for line in text.splitlines() if "ERREUR" in line]}


def verification_conforme(seen, code, attendu, differentes=0, fixees=False):
    """Exactly what is expected: the unchanged associations all identical AND guaranteed,
    exactly `differentes` different ones, none unseen, no error line, and a return code
    that says so."""
    same = attendu - differentes
    return (seen["identiques"] == same and seen["garanties"] == same and seen["differentes"] == differentes
            and seen["pas_vues"] == 0 and not seen["erreurs"] and (code == 0) == (differentes == 0)
            and (not fixees or seen["fixees"] >= same))


def a_verifier(a):
    """`regam pq --verifier`, and exactly what is expected of it. During a rotation: the
    unchanged associations all identical AND guaranteed, exactly the expected number of
    differences, nothing unseen, no error line."""
    garde_fous()
    out = pq(["--verifier", "-"], stdin=sys.stdin.read())
    for line in out.stdout.splitlines():
        dit("  | " + line)
    seen = lire_verification(out.stdout)
    same = a.attendu - a.differentes
    ok = verification_conforme(seen, out.returncode, a.attendu, a.differentes, a.fixees)
    resultat(associations=dict(seen, nom=a.nom, code=out.returncode, attendu=a.attendu, differentes_attendues=a.differentes,
                               ok=ok))
    if not ok:
        echec(f"« {a.nom} » : attendu {same} identique(s) et garantie(s), {a.differentes} différente(s), aucune erreur ; "
              f"vu {seen} (code {out.returncode}) {out.stderr.strip()[-300:]}")
    dit(f"{nom_serveur()} : {seen['identiques']} association(s) identique(s), {seen['garanties']} garantie(s)"
        + (f", {seen['differentes']} différente(s) comme attendu" if a.differentes else ""))


def a_fixer(a):
    garde_fous()
    out = pq(["--fixer", "-"] + (["--rotation"] if a.rotation else []), stdin=sys.stdin.read())
    if out.returncode != 0:
        echec(f"fixer : {out.stderr.strip()[-400:]}")
    dit(f"{nom_serveur()} : " + out.stdout.strip().splitlines()[-1])
    resultat(fixe=dict(rotation=a.rotation))


def a_mode(a):
    """Set the mode as the operator does, restart, and read what the node says it LOADED."""
    garde_fous()
    out = pq(["--mode", a.mode])
    if out.returncode != 0:
        echec(f"mode : {out.stderr.strip()[-400:]}")
    mark = taille_journal()
    arrete()
    demarre()
    loaded, limit = None, time.monotonic() + 30
    while loaded is None and time.monotonic() < limit:
        for line in journal_depuis(mark).splitlines():
            if "(pq_auth : " in line:
                loaded = line.rsplit("(pq_auth : ", 1)[1].split(")")[0]
        time.sleep(0.3)
    resultat(mode=dict(demande=a.mode, charge=loaded))
    if loaded != a.mode:
        echec(f"le nœud relancé dit avoir chargé le réglage {loaded!r}, pas {a.mode!r}")
    dit(f"{nom_serveur()} : réglage {a.mode}, nœud relancé ; il dit l'avoir chargé")


def a_nouvelle_cle(a):
    garde_fous()
    out = pq(["--nouvelle-cle"])
    if out.returncode != 0:
        echec(f"nouvelle clé : {out.stderr.strip()[-400:]}")
    arrete()
    demarre()
    dit(f"{nom_serveur()} : nouvelle clé post-quantique, nœud relancé")
    resultat(nouvelle_cle=True)


def a_repere(a):
    garde_fous()
    ecrit_json(DONNEES + "/repere.json", {"journal": taille_journal(), "fautes": len(fautes())})


def a_attend_journal(a):
    """Wait for a line of the node's log, written since the last mark. Required."""
    garde_fous()
    wanted, begun = MOTIFS[a.motif], time.monotonic()
    mark = (lit_json(DONNEES + "/repere.json", {}) or {}).get("journal", 0)
    while time.monotonic() - begun < a.delai:
        if wanted in journal_depuis(mark):
            dit(f"{nom_serveur()} : a écrit « {wanted} »")
            resultat(journal=dict(motif=a.motif, vu=True))
            return
        time.sleep(0.5)
    resultat(journal=dict(motif=a.motif, vu=False))
    echec(f"« {wanted} » n'a pas été écrit en {a.delai:g} s ; fin du journal :\n" + fin_du_journal())


# ================================================================= actions: measures and faults

def arrivees(observations, de, a):
    """From (monotonic time, height seen) observations: when each height from `de` to `a`
    was first seen. A height reached together with a later one (passed over in a single
    jump) has no arrival time of its own: it is AMBIGUOUS. Returns (arrivals, ambiguous)."""
    arrived, ambiguous, last = {}, set(), None
    for t, height in observations:
        if height is None:
            continue
        if last is not None and height > last + 1:
            ambiguous.update(h for h in range(last + 1, height) if de <= h <= a)
        if last is None or height > last:
            if de <= height <= a:
                arrived.setdefault(height, t)
            last = height
    for h in ambiguous:
        arrived.pop(h, None)
    return arrived, sorted(ambiguous)


def centile(values, q):
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(q * len(ordered)))]


def a_mesurer(a):
    """Between two heights, on THIS server: the wait between the arrival of two blocks at
    its own monotonic clock, the rounds missed (commit_round of each block), the computing
    and the memory of the node, what it wrote and counted. A window with a missing or
    ambiguous height, or with no memory reading, is incomplete: never zero."""
    garde_fous()
    port, limit = PORT + 1, time.monotonic() + a.delai
    while (rpc(port, "/status") or {}).get("height", -1) < a.de - 1:
        if time.monotonic() > limit:
            echec(f"mesure « {a.nom} » : la hauteur {a.de - 1} n'est pas atteinte")
        time.sleep(0.05)
    use0, log0, faults0, t0 = usage(), taille_journal(), len(fautes()), time.monotonic()
    observations, peak, readings, last_check = [], 0, 0, 0.0
    while True:
        status = rpc(port, "/status", timeout=2)
        observations.append((time.monotonic(), status.get("height") if status else None))
        if status and status["height"] >= a.a:
            break
        if time.monotonic() > limit:
            echec(f"mesure « {a.nom} » : la hauteur {a.a} n'est pas atteinte en {a.delai:g} s ; fin du journal :\n"
                  + fin_du_journal())
        if time.monotonic() - last_check > 5:
            current, last_check = usage(), time.monotonic()
            if current is not None:
                readings += 1
                peak = max(peak, current[1] or 0, current[2] or 0)
            garde_fous()
        time.sleep(0.05)
    use1, spent = usage(), time.monotonic() - t0
    arrived, ambiguous = arrivees(observations, a.de, a.a)
    missing = [h for h in range(a.de, a.a + 1) if h not in arrived and h not in ambiguous]
    rounds, blocks_missing = 0, []
    for h in range(a.de, a.a + 1):
        block = rpc(port, f"/block/{h}")
        if block is None or "commit_round" not in block:
            blocks_missing.append(h)
        else:
            rounds += int(block["commit_round"])
    gaps = [int(1000 * (arrived[h + 1] - arrived[h])) for h in range(a.de, a.a) if h in arrived and h + 1 in arrived]
    written = journal_depuis(log0).splitlines()
    notable = [line for line in written if "bloc #" not in line]
    new_faults = fautes()[faults0:]
    m = dict(nom=a.nom, de=a.de, a=a.a, blocs=a.a - a.de, secondes=round(spent, 1), tours_manques=rounds,
             hauteurs_ambigues=len(ambiguous), hauteurs_manquantes=len(missing) + len(blocks_missing),
             journal_lignes=len(notable), journal_extraits=[line[:160] for line in notable[:6]],
             fautes=new_faults[:20], fautes_nombre=len(new_faults))
    if gaps:
        m.update(arrivee_mediane_ms=int(statistics.median(gaps)), arrivee_p95_ms=int(centile(gaps, 0.95)),
                 arrivee_p99_ms=int(centile(gaps, 0.99)), arrivee_max_ms=int(max(gaps)))
    if use0 and use1 and readings:
        m.update(calcul_pct=round(100 * max(use1[0] - use0[0], 0) / max(spent, 0.001), 1),
                 memoire_mo=round((use1[1] or 0) / 1e6, 1),
                 memoire_max_mo=round(max(peak, use1[1] or 0, use1[2] or 0) / 1e6, 1))
    m["complete"] = (not ambiguous and not missing and not blocks_missing and len(gaps) == a.a - a.de
                     and m.get("memoire_max_mo") is not None)
    dit(f"{nom_serveur()} « {a.nom} » : {m['blocs']} blocs en {m['secondes']} s ; arrivée ici : médiane "
        f"{m.get('arrivee_mediane_ms', '?')} ms, p95 {m.get('arrivee_p95_ms', '?')} ms ; tours manqués {rounds} ; "
        f"mémoire au plus haut {m.get('memoire_max_mo', '?')} Mo ; fautes {m['fautes_nombre']}"
        + ("" if m["complete"] else f" ; MESURE INCOMPLÈTE ({len(ambiguous)} hauteur(s) ambiguë(s), "
                                    f"{m['hauteurs_manquantes']} manquante(s))"))
    resultat(mesure=m)


def a_fautes(a):
    garde_fous()
    every = fautes()
    dit(f"{nom_serveur()} : {len(every)} faute(s) comptée(s) contre un pair depuis le début")
    resultat(fautes=dict(nom=a.nom, nombre=len(every), liste=every[:600]))


# ================================================================= actions: backup and restore

def a_sauvegarder(a):
    """Stop the node, then back up its files, signing state included, with a manifest
    (each file's sha256, how many times the node had started). The node stays stopped:
    the backup is valid only until it starts again."""
    garde_fous()
    arrete()
    names = [n for n in CLES if os.path.exists(os.path.join(NOEUD, n))]
    if "sign_state.json" not in names or "key.json" not in names:
        echec("pas d'état de signature ou pas de clé de validateur dans le dossier du nœud : sauvegarde refusée")
    fd = os.open(SAUVEGARDE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as f, tarfile.open(fileobj=f, mode="w") as tar:
        for name in names:
            tar.add(os.path.join(NOEUD, name), arcname=name)
    signed = lit_json(NOEUD + "/sign_state.json", {}) or {}
    top = max([int(e[0]) for e in signed.get("signed", [])] + [int(signed.get("height", 0)) - 1, 0])
    ecrit_json(MANIFESTE, {"fichiers": {n: sha256(os.path.join(NOEUD, n)) for n in names}, "archive": sha256(SAUVEGARDE),
                           "demarrages": demarrages(), "signe_jusqu_a": top}, mode=0o600)
    dit(f"{nom_serveur()} : nœud arrêté, sauvegarde faite ({', '.join(names)}) ; dernière hauteur signée {top}")
    resultat(sauvegarde=dict(fichiers=names, signe_jusqu_a=top))


def sauvegarde_valide():
    """The backup is whole (sha256 of the archive and of each file in it) and no start of
    the node happened since it was made. Returns its manifest, or stops."""
    manifest = lit_json(MANIFESTE)
    if not manifest or not os.path.exists(SAUVEGARDE):
        echec("pas de sauvegarde")
    if sha256(SAUVEGARDE) != manifest["archive"]:
        echec("la sauvegarde est ABÎMÉE (empreinte de l'archive) : rien n'est fait")
    with tarfile.open(SAUVEGARDE) as tar:
        inside = {m.name: hashlib.sha256(tar.extractfile(m).read()).hexdigest() for m in tar if m.isfile()}
    if inside != manifest["fichiers"]:
        echec("la sauvegarde est ABÎMÉE (empreinte d'un fichier) : rien n'est fait")
    if demarrages() != manifest["demarrages"]:
        echec("le nœud a redémarré depuis la sauvegarde : elle est en retard sur son état de signature, elle n'est "
              "plus valable. Rien n'est fait")
    return manifest


def a_effacer_noeud(a):
    """The server is lost: the node's folder goes, chain included. Only with a whole,
    still valid backup, the node stopped. Its counted faults are kept apart."""
    garde_fous()
    if actif():
        echec("le nœud tourne : rien n'est effacé")
    sauvegarde_valide()
    current = NOEUD + "/fautes.txt"
    if os.path.exists(current):
        with open(HISTORIQUE, "a") as out, open(current) as f:
            out.write(f.read())
    shutil.rmtree(NOEUD)
    dit(f"{nom_serveur()} : dossier du nœud d'essai effacé (la sauvegarde reste, ses fautes sont gardées)")


def a_restaurer(a):
    """Restore from a whole, valid backup, WITHOUT the validator key: the node starts as an
    observer, cannot propose nor vote, and catches up. The key comes back only with
    « reprendre-signature », once the chain is caught up and checked."""
    garde_fous()
    if os.path.exists(NOEUD + "/node_key.json"):
        echec("le dossier du nœud existe encore")
    manifest = sauvegarde_valide()
    wanted = [n for n in CLES if n != "key.json" and not (a.sans_cle_pq and n == "node_pq_key.json")]
    with open(SAUVEGARDE, "rb") as f:
        data = f.read()
    names = _deballe(io.BytesIO(data), wanted)
    if "sign_state.json" not in names:
        echec("la sauvegarde n'a pas d'état de signature")
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        key = tar.extractfile("key.json").read()
    fd = os.open(CLE_EN_ATTENTE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(key)
    dit(f"{nom_serveur()} : restauré ({', '.join(names)}) SANS sa clé de validateur : il démarrera en observateur"
        + (" ; SANS la clé post-quantique" if a.sans_cle_pq else ""))
    resultat(restauration=dict(fichiers=names, sans_cle_pq=a.sans_cle_pq, signe_jusqu_a=manifest["signe_jusqu_a"]))


def a_reprendre_signature(a):
    """The restored node has caught up as an observer: check it, then give it back its
    validator key. Refused if its chain is not past the last height it signed before the
    backup, nor at the height of the others."""
    garde_fous()
    if not os.path.exists(CLE_EN_ATTENTE):
        echec("pas de clé mise de côté")
    status = rpc(PORT + 1, "/status")
    if status is None:
        echec("le nœud ne répond pas")
    top = int((lit_json(MANIFESTE, {}) or {}).get("signe_jusqu_a", 0))
    if status["height"] <= top or status["height"] < a.hauteur_min:
        echec(f"le nœud n'a pas rattrapé la chaîne (hauteur {status['height']}, dernière hauteur signée {top}, "
              f"les autres à {a.hauteur_min}) : sa clé reste de côté")
    arrete()
    os.replace(CLE_EN_ATTENTE, NOEUD + "/key.json")
    a_nous(NOEUD)
    demarre()
    dit(f"{nom_serveur()} : chaîne rattrapée (hauteur {status['height']} > {top}) ; clé de validateur rendue, nœud relancé")
    resultat(reprise=dict(hauteur=status["height"], signe_jusqu_a=top))


def a_remettre_cle_pq(a):
    """The operator finds the backup of the post-quantum key: that file alone goes back."""
    garde_fous()
    arrete()
    current = NOEUD + "/node_pq_key.json"
    with tarfile.open(SAUVEGARDE) as tar:
        data = tar.extractfile("node_pq_key.json").read()
    if hashlib.sha256(data).hexdigest() != (lit_json(MANIFESTE, {}) or {}).get("fichiers", {}).get("node_pq_key.json"):
        echec("la clé post-quantique de la sauvegarde est ABÎMÉE")
    if os.path.exists(current):
        os.rename(current, f"{current}.ecartee-{int(time.time())}")
    fd = os.open(current, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
    a_nous(NOEUD)
    demarre()
    dit(f"{nom_serveur()} : clé post-quantique de la sauvegarde remise en place, nœud relancé")


# ================================================================= the report and its verdict

EXIGENCES = {"phases": ("0", "1", "2", "3", "4a", "4b", "4c", "4d", "4e", "6"),
             "mainnet": ("0", "1", "2", "3", "4e", "6"),
             "fautes": ("1", "3", "4e", "6"),
             "mesures": ("reference-1", "reference-2", "apres-mise-a-jour-learn", "pinned"),
             "associations": ("avant-fixation", "apres-fixation", "apres-relance", "en-pinned", "apres-rotation", "final"),
             "isolements": ("tenu-a-l-ecart-autre-cle", "tenu-a-l-ecart-rotation", "tenu-a-l-ecart-version-d-avant")}


def verdict(all_lines):
    """RÉUSSI, ÉCHEC or INCOMPLET, and why. Only the lines of the LAST attempt count, and
    each phase and each server must have its proofs: a missing one is never read as zero.
    Returns (verdict, reasons, unexplained faults, lines of the attempt)."""
    attempts = [r["tentative"] for r in all_lines if r.get("tentative")]
    if not attempts:
        return "INCOMPLET", ["aucun résultat d'une tentative"], [], []
    last = attempts[-1]
    lines = [r for r in all_lines if r.get("tentative") == last]
    failures, missing = [], []
    starts = [r for r in lines if "debut" in r]
    if not starts:
        return "INCOMPLET", ["la tentative n'a pas de ligne de début"], [], lines
    start = starts[-1]["debut"]
    servers = start.get("serveurs", [])
    names = [s["nom"] for s in servers]
    if len(names) != VALIDATEURS or len({s.get("identite") for s in servers}) != VALIDATEURS:
        failures.append("les serveurs de l'essai ne sont pas cinq machines distinctes")
    for key, size in (("pilote", 64), ("outil", 40), ("avant", 40), ("apres", 40)):
        if len(str(start.get(key, ""))) != size:
            missing.append(f"version « {key} » non figée")
    steps = {r["etape"] for r in lines if "etape" in r}
    for phase in EXIGENCES["phases"]:
        if f"phase {phase}" not in steps:
            missing.append(f"phase {phase} non faite")
    if "essai termine" not in steps:
        missing.append("l'essai n'est pas allé au bout")
    for phase in EXIGENCES["mainnet"]:
        for name in names:
            seen = [r["mainnet"] for r in lines if "mainnet" in r and r["phase"] == phase and r["serveur"] == name]
            if not seen:
                missing.append(f"phase {phase}, {name} : aucun contrôle du mainnet")
            elif not all(s.get("avance") for s in seen):
                failures.append(f"phase {phase}, {name} : le mainnet ne suivait pas sa chaîne")
    for phase in EXIGENCES["fautes"]:
        for name in names:
            if not any("fautes" in r and r["phase"] == phase and r["serveur"] == name for r in lines):
                missing.append(f"phase {phase}, {name} : aucun relevé des fautes")
    measures = [r for r in lines if "mesure" in r]
    for wanted in EXIGENCES["mesures"]:
        for name in names:
            found = [r["mesure"] for r in measures if r["serveur"] == name and r["mesure"]["nom"] == wanted]
            if len(found) != 1:
                missing.append(f"{name} : mesure « {wanted} » {'absente' if not found else 'en double'}")
            elif not found[0].get("complete"):
                missing.append(f"{name} : mesure « {wanted} » incomplète")
    assoc = [r for r in lines if "associations" in r]
    for wanted in EXIGENCES["associations"]:
        for name in names:
            found = [r["associations"] for r in assoc if r["serveur"] == name and r["associations"]["nom"] == wanted]
            if not found:
                missing.append(f"{name} : associations « {wanted} » non vérifiées")
            elif not all(f["ok"] and f["garanties"] == VALIDATEURS - 1 for f in found):
                failures.append(f"{name} : associations « {wanted} » : pas 4 sur 4 garanties")
    rotation = [r["associations"] for r in assoc if r["associations"]["nom"] == "rotation-avant"]
    if len(rotation) != VALIDATEURS - 1:
        missing.append(f"rotation : {len(rotation)} vérification(s) sur {VALIDATEURS - 1}")
    elif not all(r["ok"] and r["identiques"] == 3 and r["garanties"] == 3 and r["differentes"] == 1 and not r["erreurs"]
                 for r in rotation):
        failures.append("rotation : une vérification n'a pas donné 3 associations inchangées et garanties, et 1 différente")
    for wanted in EXIGENCES["isolements"]:
        found = [r["isolement"] for r in lines if "isolement" in r and r["isolement"]["nom"] == wanted]
        if not found:
            missing.append(f"incident « {wanted} » non observé")
        elif not all(f["tenu"] for f in found):
            failures.append(f"incident « {wanted} » : le nœud a été admis")
    for motif, phase in (("autre-cle", "4c"), ("sans-preuve", "4e")):
        found = [r for r in lines if "journal" in r and r["journal"]["motif"] == motif and r["phase"] == phase]
        if len({r["serveur"] for r in found if r["journal"]["vu"]}) != VALIDATEURS - 1:
            missing.append(f"phase {phase} : le refus « {motif} » n'est pas écrit par chacun des quatre autres")
    if len([r for r in lines if "reprise" in r]) < 2:
        missing.append("restauration : la clé de validateur n'a pas été rendue après rattrapage (4b, 4c)")
    for r in lines:
        if "attente" in r and r["attente"]["nom"].startswith("retour"):
            if r["attente"].get("secondes") is None or r["attente"]["secondes"] > RETOUR_MAX:
                failures.append(f"{r['serveur']} : « {r['attente']['nom']} » au-delà de {RETOUR_MAX} s")
        if "accord" in r and not r["accord"]["ok"]:
            failures.append(f"accord « {r['accord']['nom']} » : " + "; ".join(r["accord"]["problemes"])[:300])
        if "etat" in r and r["etat"].get("alarme"):
            failures.append(f"{r['serveur']} : gardien : {r['etat']['alarme']}")
        if "mode" in r and r["mode"]["charge"] != r["mode"]["demande"]:
            failures.append(f"{r['serveur']} : réglage chargé {r['mode']['charge']}, demandé {r['mode']['demande']}")
    # thresholds, against the worse of the two references of each server
    for name in names:
        refs = [m["mesure"] for m in measures if m["serveur"] == name and m["mesure"]["nom"] in ("reference-1", "reference-2")
                and m["mesure"].get("complete")]
        if sorted(m["nom"] for m in refs) != ["reference-1", "reference-2"]:
            continue
        p95 = max(m["arrivee_p95_ms"] for m in refs)
        rounds = max(m["tours_manques"] for m in refs)
        memory = max(m["memoire_max_mo"] for m in refs)
        for m in (x["mesure"] for x in measures if x["serveur"] == name and x["mesure"]["nom"] in EXIGENCES["mesures"][2:]):
            if not m.get("complete"):
                continue
            if m["arrivee_p95_ms"] > 1.25 * p95 + 250:
                failures.append(f"{name}, « {m['nom']} » : p95 {m['arrivee_p95_ms']} ms > seuil {int(1.25 * p95 + 250)} ms")
            if m["tours_manques"] > rounds + 2:
                failures.append(f"{name}, « {m['nom']} » : {m['tours_manques']} tours manqués > seuil {rounds + 2}")
            if m["memoire_max_mo"] > memory + 64:
                failures.append(f"{name}, « {m['nom']} » : mémoire {m['memoire_max_mo']} Mo > seuil {round(memory + 64, 1)} Mo")
    # faults: each explained by the stop of a node, or else to be looked at
    stops = [(r["arret"]["debut"] - 1.0, r["arret"]["fin"] + 2.5) for r in lines if "arret" in r]
    others = []
    finals = {r["serveur"]: r["fautes"] for r in lines if "fautes" in r and r["phase"] == "6"}
    for name in names:
        for when, weight, ip, reason in (finals.get(name) or {}).get("liste", []):
            if not (reason == "poignée de main ratée" and any(lo <= when <= hi for lo, hi in stops)):
                others.append(f"{name} : « {reason} » de {ip} à {time.strftime('%H:%M:%S', time.gmtime(when))} UTC")
    if others:
        failures.append(f"{len(others)} faute(s) inexpliquée(s)")
    cleaned = {r["serveur"]: r["nettoye"] for r in lines if "nettoye" in r}
    for name in names:
        if name not in cleaned:
            missing.append(f"{name} : nettoyage non vérifié")
        elif cleaned[name]["reste"] or not cleaned[name]["etat_initial"]:
            failures.append(f"{name} : le nettoyage n'a pas tout rendu : {cleaned[name]['reste']}")
    if failures:
        return "ÉCHEC", failures, others, lines
    if missing:
        return "INCOMPLET", missing, others, lines
    return "RÉUSSI", [], others, lines


def rapport(all_lines):
    result, reasons, others, lines = verdict(all_lines)
    out = ["# Essai multisite REGAM 0.9.5 : résultats", "", f"**Verdict de l'essai : {result}**", ""]
    out += [f"- {r}" for r in reasons[:80]] + ([""] if reasons else [])
    start = next((r["debut"] for r in reversed(lines) if "debut" in r), None)
    if start:
        out += [f"Tentative {start.get('tentative')}. Pilote (sha256) {start.get('pilote')}, outil {start.get('outil')}, "
                f"version d'avant {start.get('avant')}, version essayée {start.get('apres')}.", "",
                "| Ordre | Serveur | Adresse | Identité de la machine | Mainnet : version installée |",
                "| --- | --- | --- | --- | --- |"]
        releves = {r["serveur"]: r["releve"] for r in lines if "releve" in r}
        for i, s in enumerate(start.get("serveurs", []), 1):
            m = (releves.get(s["nom"]) or {}).get("mainnet", {})
            out.append(f"| {i} | {s['nom']} | {s.get('adresse')} | {s.get('identite')} | {(m.get('commit') or '—')[:12]} |")
    out += ["", "## Mesures", "", "Attente entre l'arrivée de deux blocs sur le serveur, à son horloge monotone ; tours "
            "manqués : somme des commit_round des blocs.", "",
            "| Mesure | Serveur | Blocs | Médiane | p95 | p99 | max | Tours manqués | Calcul | Mémoire au plus haut | Complète |",
            "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |"]
    for r in lines:
        if "mesure" in r:
            m = r["mesure"]
            out.append(f"| {m['nom']} | {r['serveur']} | {m['blocs']} | {m.get('arrivee_mediane_ms', '—')} | "
                       f"{m.get('arrivee_p95_ms', '—')} | {m.get('arrivee_p99_ms', '—')} | {m.get('arrivee_max_ms', '—')} | "
                       f"{m['tours_manques']} | {m.get('calcul_pct', '—')} % | {m.get('memoire_max_mo', '—')} Mo | "
                       f"{'oui' if m['complete'] else 'NON'} |")
    out += ["", "## Retours de serveurs (de l'arrêt du nœud au rattrapage stable)", "",
            "| Moment | Serveur | Secondes |", "| --- | --- | --- |"]
    for r in lines:
        if "attente" in r:
            out.append(f"| {r['attente']['nom']} | {r['serveur']} | {r['attente'].get('secondes')} |")
    out += ["", "## Associations", "", "| Moment | Serveur | Identiques | Garanties | Différentes | Erreurs |",
            "| --- | --- | --- | --- | --- | --- |"]
    for r in lines:
        if "associations" in r:
            c = r["associations"]
            out.append(f"| {c['nom']} | {r['serveur']} | {c['identiques']} | {c['garanties']} | {c['differentes']} | "
                       f"{len(c['erreurs'])} |")
    out += ["", "## Incidents", ""]
    for r in lines:
        if "isolement" in r:
            out.append(f"- {r['isolement']['nom']} ({r['serveur']}) : "
                       + ("aucun pair pendant toute l'observation" if r["isolement"]["tenu"] else "ADMIS par un pair"))
        if "journal" in r:
            out.append(f"- phase {r['phase']}, {r['serveur']} a écrit « {r['journal']['motif']} » : "
                       f"{'oui' if r['journal']['vu'] else 'NON'}")
        if "reprise" in r:
            out.append(f"- {r['serveur']} : clé de validateur rendue à la hauteur {r['reprise']['hauteur']} "
                       f"(dernière hauteur signée avant la sauvegarde : {r['reprise']['signe_jusqu_a']})")
    out += ["", "## Fautes inexpliquées", ""] + ([f"- {o}" for o in others] or ["Aucune."])
    out += ["", "## Le mainnet pendant l'essai", "", "| Phase | Serveur | Suivait sa chaîne |", "| --- | --- | --- |"]
    for r in lines:
        if "mainnet" in r:
            out.append(f"| {r['phase']} | {r['serveur']} | {'oui' if r['mainnet'].get('avance') else 'NON'} |")
    out += ["", "## Nettoyage", ""]
    for r in lines:
        if "nettoye" in r:
            n = r["nettoye"]
            out.append(f"- {r['serveur']} : " + ("état d'avant l'essai retrouvé" if n["etat_initial"] and not n["reste"]
                                                 else f"RESTE : {n['reste']}"))
    out.append("")
    return result, "\n".join(out)


def a_rapport(a):
    """The report (standard output) from the RESULTAT lines of a file. Exit code: 0 RÉUSSI,
    1 ÉCHEC, 2 INCOMPLET."""
    lines = []
    with open(a.fichier) as f:
        for line in f:
            if line.startswith("RESULTAT "):
                try:
                    lines.append(json.loads(line[9:]))
                except ValueError:
                    pass
    result, text = rapport(lines)
    sys.stdout.write(text)
    sys.stdout.flush()
    sys.exit({"RÉUSSI": 0, "ÉCHEC": 1, "INCOMPLET": 2}[result])


# ================================================================= clean-up

def a_nettoyer(a):
    """Remove what the inventory says the trial created, and only what is proven to be
    its own (the mark of the attempt in a folder or a unit), in reverse order; then check
    the server is back to the state found before the install. Fails if not."""
    garde_fous(alarme=False, gardien=False)
    inv = inventaire()
    if inv is None:
        left = [p for p in (CODE, DONNEES) if os.path.lexists(p)]
        if left:
            echec("pas d'inventaire de l'essai, mais " + ", ".join(left) + " existe : rien n'est enlevé, à regarder à la main")
        dit(f"{nom_serveur()} : pas d'essai installé ici")
        resultat(nettoye=dict(enleve=[], reste=[], etat_initial=True))
        return
    removed, refused = [], []
    if SANS_SYSTEMD:
        for name in ("gardien", "noeud"):
            pid = _pid(name)
            if pid is not None:
                os.kill(pid, signal.SIGKILL)
                for _ in range(50):
                    if _pid(name) is None:
                        break
                    time.sleep(0.1)
    else:
        for item in reversed(inv["crees"]):
            if item["genre"] == "unite":
                lance(["systemctl", "stop", item["nom"]], check=False)
    for item in reversed(inv["crees"]):
        kind, name = item["genre"], item["nom"]
        if kind == "dossier":
            if not os.path.lexists(name):
                continue
            if a_nous_appartient(name):
                shutil.rmtree(name)
                removed.append(name)
            else:
                refused.append(f"{name} (pas la marque de cette tentative : laissé en place)")
        elif kind == "unite":
            path = f"/etc/systemd/system/{name}.service"
            if not os.path.exists(path):
                continue
            if f"{MARQUE} {inv['tentative']}" in open(path).read():
                os.remove(path)
                lance(["systemctl", "reset-failed", name], check=False)
                removed.append(path)
            else:
                refused.append(f"{path} (pas la marque de cette tentative : laissé en place)")
        elif kind == "ufw":
            lance(["ufw", "delete", "allow", f"{int(name)}/tcp"], check=False)
            removed.append(f"règle ufw {name}/tcp")
        elif kind == "utilisateur":
            if lance(["id", name], check=False).returncode == 0:
                lance(["userdel", name], check=False)
                removed.append(f"utilisateur {name}")
    if not SANS_SYSTEMD:
        lance(["systemctl", "daemon-reload"], check=False)
    now, before = etat_systeme(), inv["avant_installation"]
    left = list(refused)
    for key in ("unites", "utilisateur", "ufw", "ports_libres", "dossiers"):
        if now[key] != before[key]:
            left.append(f"{key} : avant {before[key]}, maintenant {now[key]}")
    procs = set()
    for pattern in (f"lanceur_fautes.py {NOEUD}", f"{OUTIL}/deploy/essai_multisite.py gardien"):
        procs |= {p for p in lance(["pgrep", "-f", pattern], check=False).stdout.split() if int(p) != os.getpid()}
    left += [f"processus {p} de l'essai" for p in sorted(procs)]
    if not left:
        os.remove(INVENTAIRE)
    dit(f"{nom_serveur()} : essai enlevé ({', '.join(removed) or 'rien à enlever'})")
    seen = mainnet()
    if seen["present"]:
        dit(f"  mainnet : {', '.join(seen['services']) or 'SERVICE ARRÊTÉ'}, hauteur {seen['hauteur']}")
    resultat(nettoye=dict(enleve=removed, reste=left, etat_initial=not left))
    if left:
        echec("le serveur n'est pas revenu à son état d'avant l'essai : " + " ; ".join(left))
    dit(f"{nom_serveur()} : vérifié, le serveur est revenu à son état d'avant l'essai")


def main():
    p = argparse.ArgumentParser(description="essai multisite REGAM : outil d'un serveur")
    sub = p.add_subparsers(dest="action", required=True)

    def action(name, fn, *args):
        s = sub.add_parser(name)
        s.set_defaults(fn=fn)
        for flags, kw in args:
            s.add_argument(*flags, **kw)
    nom = (("--nom",), dict(default=""))
    action("releve", a_releve, (("--adresse",), dict(default="")), (("--autres",), dict(default="")))
    action("identite", a_identite)
    action("joindre", a_joindre, (("--adresses",), dict(required=True)), (("--moi",), dict(default="")))
    action("installer", a_installer, (("--depot",), dict(required=True)), (("--outil",), dict(required=True)),
           (("--avant",), dict(required=True)), (("--apres",), dict(required=True)))
    action("empreinte-pilote", a_empreinte_pilote)
    action("battement", a_battement)
    action("gardien-demarrer", a_gardien_demarrer)
    action("gardien", a_gardien)
    action("creer", a_creer, (("--adresses",), dict(required=True)), (("--epoque",), dict(type=int, default=150)),
           (("--bloc-ms",), dict(type=int, default=0)))
    action("emballer", a_emballer, (("numero",), dict(type=int)))
    action("recevoir", a_recevoir)
    action("oublier-creation", a_oublier_creation)
    action("demarrer", a_demarrer)
    action("arreter", a_arreter)
    action("tuer", a_tuer)
    action("version", a_version, (("commit",), {}))
    action("etat", a_etat)
    action("hauteur", a_hauteur)
    action("attendre", a_attendre, nom, (("--pairs",), dict(type=int, default=VALIDATEURS - 1)),
           (("--isole",), dict(action="store_true")), (("--tenir",), dict(type=float, default=20)),
           (("--delai",), dict(type=float, default=RETOUR_MAX + 60)), (("--hauteur-min",), dict(type=int, default=0)))
    action("comparer", a_comparer, nom, (("--serveurs",), dict(type=int, default=VALIDATEURS)),
           (("--comite",), dict(required=True)), (("--ecart",), dict(type=int, default=15)),
           (("--participation",), dict(action="store_true")))
    action("mainnet", a_mainnet)
    action("fiche", a_fiche)
    action("verifier", a_verifier, nom, (("--attendu",), dict(type=int, default=VALIDATEURS - 1)),
           (("--differentes",), dict(type=int, default=0)), (("--fixees",), dict(action="store_true")))
    action("fixer", a_fixer, (("--rotation",), dict(action="store_true")))
    action("mode", a_mode, (("mode",), dict(choices=["learn", "pinned", "required"])))
    action("nouvelle-cle", a_nouvelle_cle)
    action("repere", a_repere)
    action("attend-journal", a_attend_journal, (("--motif",), dict(required=True, choices=list(MOTIFS))),
           (("--delai",), dict(type=float, default=30)))
    action("mesurer", a_mesurer, nom, (("--de",), dict(type=int, required=True)), (("--a",), dict(type=int, required=True)),
           (("--delai",), dict(type=float, default=1800)))
    action("fautes", a_fautes, nom)
    action("sauvegarder", a_sauvegarder)
    action("effacer-noeud", a_effacer_noeud)
    action("restaurer", a_restaurer, (("--sans-cle-pq",), dict(action="store_true")))
    action("reprendre-signature", a_reprendre_signature, (("--hauteur-min",), dict(type=int, default=0)))
    action("remettre-cle-pq", a_remettre_cle_pq)
    action("rapport", a_rapport, (("--fichier",), dict(required=True)))
    action("nettoyer", a_nettoyer)
    a = p.parse_args()
    a.fn(a)


if __name__ == "__main__":
    main()
