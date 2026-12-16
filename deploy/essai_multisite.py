#!/usr/bin/env python3
"""REGAM Blockchain - essai multisite : l'outil lancé SUR chaque serveur (version 4).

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
    pare-feu        table nftables « regam_essai »      (ses propres règles, jamais touchées)
    utilisateur     regam-essai                         regam

Le nœud d'essai passe après le validateur : un demi-cœur et 512 Mo au plus, priorité
basse ; le gardien : un dixième de cœur et 96 Mo au plus ; les commandes auxiliaires (git,
regam pq) : priorité la plus basse, et sous systemd un quart de cœur et 256 Mo. Le port
28600 n'accepte que les quatre autres serveurs. Du mainnet, cet outil ne fait que LIRE.

Python 3.10 ou plus, sans autre dépendance que le code du dépôt.

Auteur : Aziz Mernissi
"""
import argparse
import fcntl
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
TENTATIVE = os.environ.get("ESSAI_TENTATIVE", "")           # the attempt every result and every change belongs to
PHASE = os.environ.get("ESSAI_PHASE", "")
CODE = RACINE + "/opt/regam-essai"
DONNEES = RACINE + "/var/lib/regam-essai"
INVENTAIRE = RACINE + "/var/lib/regam-essai.inventaire.json"   # beside the data: written before anything else
VERROU = RACINE + "/run/regam-essai.verrou"                     # one install or clean-up at a time
DEPOT, VERSION, OUTIL = CODE + "/depot", CODE + "/code", CODE + "/outil"
NOEUD, CREATION = DONNEES + "/noeud", DONNEES + "/creation"
SAUVEGARDE, MANIFESTE = DONNEES + "/sauvegarde.tar", DONNEES + "/sauvegarde.json"
CLE_EN_ATTENTE = DONNEES + "/cle-en-attente.json"       # key.json, kept out while a restored node catches up
DEMARRAGES = DONNEES + "/demarrages.json"               # how many times the node was started
RELANCE = DONNEES + "/relance.json"                     # first stop of the incident in progress (monotonic clock)
HISTORIQUE = DONNEES + "/fautes-historique.txt"         # faults of node folders that were erased
BATTEMENT, ALARME = DONNEES + "/battement.json", DONNEES + "/alarme.txt"
GARDIEN_VU = DONNEES + "/gardien-vu.json"               # the watchdog's last look: it is alive and what it saw
JOURNAL_GARDIEN = DONNEES + "/journal-gardien.txt"
MARQUE = ".essai-multisite"                             # in each folder the trial creates: whose it is
UTILISATEUR = "regam-essai"
SERVICE, SERVICE_GARDIEN = "regam-essai", "regam-essai-gardien"
TABLE_NFT = "regam_essai"
VALIDATEURS = 5
MAINNET_CODE = "/opt/regam"
MAINNET_NUMERO = 7342
MAINNET_GENESE = "0568fed9d5d2378f056064cd9a5ba1a59536f775bf0b273016557c9d8ff16bcd"   # regam/upgrades.py
MAINNET_SERVICE = "regam-validator"
# On a real server, a mainnet validator is ALWAYS expected beside the trial: its absence is
# an alarm, never "nothing to watch". In a rehearsal (ESSAI_RACINE), only if a stand-in is given.
MAINNET_RPC = int(os.environ.get("ESSAI_MAINNET_RPC") or 26601)
MAINNET_ATTENDU = not RACINE or bool(os.environ.get("ESSAI_MAINNET_RPC"))
GARDIEN_PAS = float(os.environ.get("ESSAI_GARDIEN_PAS_S", "3"))
GARDIEN_MAINNET = float(os.environ.get("ESSAI_GARDIEN_MAINNET_S", "40"))
GARDIEN_SILENCE = float(os.environ.get("ESSAI_GARDIEN_SILENCE_S", "600"))
GARDIEN_RESERVE = int(os.environ.get("ESSAI_GARDIEN_RESERVE_MO", "700"))
GARDIEN_FRAIS = max(15.0, 5 * GARDIEN_PAS)          # a watchdog not seen looking for longer is not running
# Resources, all of the trial counted: the node, the watchdog, the auxiliary commands, the disk.
MEMOIRE_NOEUD_MO, MEMOIRE_GARDIEN_MO, MEMOIRE_AUX_MO = 512, 96, 256
CPU_NOEUD, CPU_GARDIEN, CPU_AUX = 50, 10, 25
MEMOIRE_MIN = 1600                   # MB available before installing: 864 at most for the trial, 700 kept
DISQUE_MIN_GO = 3                    # free before installing
DISQUE_RESERVE_GO = 2                # the watchdog stops the trial below this
VOLUME_CODE_MO, VOLUME_DONNEES_MO = 600, 2000
RETOUR_MAX = 240                     # seconds, from the first stop of the node to a confirmed stable return
TROU_MAX = 2.0                       # seconds without an answer that break an observation
TENUE = 5.0                          # seconds a return must hold, height growing
BLOCS_PREUVE = 5                     # blocks since the backup, none signed with its key, before giving it back
GARDE_PAS = 5.0                      # every long wait checks the guards this often: it stops with the trial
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


_IDENTITE = None


def identite():
    """What tells this machine from another: its machine-id (and, in a rehearsal, its root)."""
    global _IDENTITE
    if _IDENTITE is None:
        try:
            machine = open("/etc/machine-id").read().strip()
        except OSError:
            machine = socket.gethostname()
        _IDENTITE = hashlib.sha256(f"{machine}|{RACINE}".encode()).hexdigest()[:24]
    return _IDENTITE


def resultat(**fields):
    """One line the report is built from: the attempt, the phase, the machine."""
    dit("RESULTAT " + json.dumps(dict(fields, serveur=nom_serveur(), tentative=TENTATIVE, phase=PHASE,
                                      identite=identite(), repetition=bool(RACINE), quand=round(time.time(), 3)),
                                 ensure_ascii=False, sort_keys=True))


def echec(message, code=1):
    print(f"ERREUR ({nom_serveur()}) : {message}", file=sys.stderr, flush=True)
    sys.exit(code)


def lance(command, check=True, **kw):
    done = subprocess.run(command, capture_output=True, text=True, **kw)
    if check and done.returncode != 0:
        echec(f"{' '.join(map(str, command))} : {(done.stderr or done.stdout).strip()[-600:]}")
    return done


def auxiliaire(command):
    """An auxiliary command (git, regam pq, regam init): lowest priority, and under systemd
    its own memory and processor ceiling, so that it never takes from the validator."""
    prefix = ["nice", "-n", "19"] + (["ionice", "-c", "3"] if shutil.which("ionice") else [])
    if not SANS_SYSTEMD and shutil.which("systemd-run"):
        prefix = ["systemd-run", "--scope", "--quiet", "-p", f"MemoryMax={MEMOIRE_AUX_MO}M",
                  "-p", f"CPUQuota={CPU_AUX}%"] + prefix
    return prefix + list(command)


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


def volume_mo(path):
    total = 0
    for top, _, files in os.walk(path):
        for name in files:
            try:
                total += os.lstat(os.path.join(top, name)).st_size
            except OSError:
                pass
    return total / 1e6


# ================================================================= inventory: what the trial owns

def inventaire():
    return lit_json(INVENTAIRE)


def inventaire_valide():
    """The inventory, if it is whole and belongs to THIS machine; otherwise None."""
    inv = inventaire()
    if not isinstance(inv, dict) or not inv.get("tentative") or inv.get("identite") != identite() \
            or not isinstance(inv.get("crees"), list):
        return None
    return inv


def a_nous_appartient(path, tentative):
    try:
        return open(os.path.join(path, MARQUE)).read().strip() == tentative
    except OSError:
        return False


# ================================================================= guards

def garde_fous(alarme=True, gardien=True, tentative=True):
    """Before any action: own folders and ports only; no alarm of the watchdog; once the
    trial is installed, this machine and this attempt only (the inventory's), and a
    watchdog that runs and has looked."""
    for path in (CODE, DONNEES):
        if path[len(RACINE):] in INTERDITS or not path[len(RACINE):].endswith("regam-essai"):
            echec(f"{path} n'est pas un dossier de l'essai")
    if not RACINE and set(PORTS) & PORTS_PRIS:
        echec(f"le port {PORT} est réservé au mainnet ou au testnet RSVM")
    if not RACINE and hasattr(os, "geteuid") and os.geteuid() != 0:
        echec("à lancer en root (ou avec sudo)")
    if tentative:
        inv = inventaire()
        if inv is None:
            echec("l'essai n'est pas installé ici")
        if inventaire_valide() is None:
            echec("l'inventaire de l'essai n'est pas celui de cette machine, ou il est abîmé : rien n'est fait")
        if not TENTATIVE or inv["tentative"] != TENTATIVE:
            echec(f"cette commande est de la tentative {TENTATIVE or '(aucune)'}, l'essai installé ici est la "
                  f"tentative {inv['tentative']} : rien n'est fait")
    if alarme and os.path.exists(ALARME):
        echec("LE GARDIEN A ARRÊTÉ L'ESSAI sur ce serveur : " + open(ALARME).read().strip())
    if gardien and os.path.exists(INVENTAIRE) and os.path.isdir(DONNEES) and not gardien_actif():
        echec("le gardien de l'essai ne tourne pas, ou n'a pas regardé récemment, sur ce serveur : rien ne "
              "continue sans lui")


# ================================================================= the mainnet: read only

def mainnet():
    """What this tool may know of the mainnet validator of this server. Nothing is written.
    "present" says whether one is EXPECTED here: on a real server always, even when it no
    longer answers (that is precisely what must be seen)."""
    if not MAINNET_ATTENDU:
        return {"present": False}
    status = rpc(MAINNET_RPC, "/status") or {}
    if SANS_SYSTEMD:
        service = bool(status)
    else:
        service = lance(["systemctl", "is-active", "--quiet", MAINNET_SERVICE], check=False).returncode == 0
    commit = lance(["git", "-C", MAINNET_CODE, "rev-parse", "HEAD"], check=False).stdout.strip() if not RACINE else ""
    return {"present": True, "service": service, "commit": commit, "hauteur": status.get("height"),
            "numero": status.get("chain_id"), "genese": status.get("genesis_hash"), "siege": status.get("is_validator"),
            "pairs": status.get("peers"), "validateurs": status.get("validators"), "sommet": status.get("tip_hash")}


def mainnet_defauts(m):
    """What is wrong with what was read of the mainnet validator of this server."""
    if not m.get("present"):
        return []
    out = []
    if not m.get("service"):
        out.append(f"le service {MAINNET_SERVICE} ne tourne pas")
    if m.get("hauteur") is None:
        out.append("son API ne répond pas")
        return out
    if m.get("numero") != MAINNET_NUMERO:
        out.append(f"il est sur le réseau {m.get('numero')}, pas sur le mainnet ({MAINNET_NUMERO})")
    if m.get("genese") != MAINNET_GENESE:
        out.append("sa genèse n'est pas celle du mainnet")
    if m.get("siege") is not True:
        out.append("il n'est pas validateur")
    if not m.get("pairs"):
        out.append("il n'a aucun pair")
    return out


def mainnet_avance(seconds=40):
    """Does the mainnet validator of this server follow its chain? Everything checked, and
    a height going DOWN is never progress."""
    first = mainnet()
    if not first["present"]:
        return first, True, []
    wrong = mainnet_defauts(first)
    if wrong:
        return first, False, wrong
    limit = time.monotonic() + seconds
    while time.monotonic() < limit:
        time.sleep(2)
        now = (rpc(MAINNET_RPC, "/status") or {}).get("height")
        if now is None:
            return dict(first, hauteur=None), False, ["son API ne répond plus"]
        if now < first["hauteur"]:
            return dict(first, hauteur=now), False, [f"sa hauteur RECULE : {first['hauteur']} puis {now}"]
        if now > first["hauteur"]:
            return dict(first, hauteur=now), True, []
    return first, False, [f"sa hauteur reste à {first['hauteur']} pendant {seconds} s"]


def mainnet_recents(height, count=10):
    out = {}
    for h in range(max(1, height - count), height + 1):
        block = rpc(MAINNET_RPC, f"/block/{h}")
        if isinstance(block, dict) and block.get("hash"):
            out[str(h)] = block["hash"]
    return out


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


def gardien_vivant():
    if SANS_SYSTEMD:
        return _pid("gardien") is not None
    return lance(["systemctl", "is-active", "--quiet", SERVICE_GARDIEN], check=False).returncode == 0


def gardien_actif():
    """The watchdog runs, has looked within GARDIEN_FRAIS seconds, saw nothing wrong, and
    watches the attempt of the inventory."""
    if not gardien_vivant():
        return False
    vu = lit_json(GARDIEN_VU, {}) or {}
    inv = inventaire_valide()
    return (isinstance(vu, dict) and vu.get("ok") is True and inv is not None and vu.get("tentative") == inv["tentative"]
            and time.time() - float(vu.get("quand", 0)) < GARDIEN_FRAIS)


def memoire_libre_mo():
    with open("/proc/meminfo") as f:
        return next(int(line.split()[1]) for line in f if line.startswith("MemAvailable")) // 1024


def gardien_regarde(memo, now=None, wall=None):
    """One look of the watchdog. Returns why the trial must stop, or None. `memo` keeps the
    attempt (from the inventory), the highest mainnet height seen and since when it has not
    grown, and since when the mainnet validator has had no peer."""
    now = time.monotonic() if now is None else now
    wall = time.time() if wall is None else wall
    memo["regards"] = memo.get("regards", 0) + 1
    if MAINNET_ATTENDU:
        status = rpc(MAINNET_RPC, "/status", timeout=3)
        status = status if isinstance(status, dict) else {}
        height = status.get("height")
        if height is not None:
            if status.get("chain_id") != MAINNET_NUMERO or status.get("genesis_hash") != MAINNET_GENESE:
                return "l'API du mainnet de ce serveur donne une autre chaîne"
            if status.get("is_validator") is not True:
                return "le validateur du mainnet de ce serveur n'est plus validateur"
            if not status.get("peers"):
                memo.setdefault("sans_pair", now)
                if now - memo["sans_pair"] >= GARDIEN_MAINNET:
                    return f"le validateur du mainnet de ce serveur n'a aucun pair depuis {int(now - memo['sans_pair'])} s"
            else:
                memo.pop("sans_pair", None)
        if height is not None and memo.get("haut") is not None and height < memo["haut"]:
            return f"la hauteur du validateur du mainnet de ce serveur RECULE : {memo['haut']} puis {height}"
        if height is not None and (memo.get("haut") is None or height > memo["haut"]):
            memo["haut"], memo["depuis"] = height, now
        memo.setdefault("depuis", now)
        if now - memo["depuis"] >= GARDIEN_MAINNET:
            seen = "ne répond plus" if height is None else f"reste à la hauteur {height}"
            return f"le validateur du mainnet de ce serveur {seen} depuis {int(now - memo['depuis'])} s"
        if not SANS_SYSTEMD and memo["regards"] % 10 == 1 and \
                lance(["systemctl", "is-active", "--quiet", MAINNET_SERVICE], check=False).returncode != 0:
            return f"le service {MAINNET_SERVICE} de ce serveur ne tourne plus"
    # The operator's computer: only its pilot writes this file (action "battement").
    try:
        with open(BATTEMENT) as f:
            beat = json.load(f)
        when = float(beat["quand"])
        if beat.get("tentative") != memo.get("tentative"):
            return "le signal de présence vient d'une autre tentative que celle de l'inventaire"
    except FileNotFoundError:
        return "aucun signal de présence de l'ordinateur de l'opérateur"
    except (OSError, ValueError, KeyError, TypeError):
        return "le signal de présence de l'ordinateur de l'opérateur est illisible"
    if wall - when >= GARDIEN_SILENCE:
        return f"aucun signal de l'ordinateur de l'opérateur depuis {int(wall - when)} s (connexion perdue ou pilote bloqué ?)"
    if when - wall > 60:
        return "le signal de présence est daté dans le futur"
    free = memoire_libre_mo()
    if free < GARDIEN_RESERVE:
        return f"mémoire libre du serveur : {free} Mo, sous la réserve de {GARDIEN_RESERVE} Mo"
    if memo["regards"] % 20 == 1 and os.path.isdir(DONNEES):
        disk = shutil.disk_usage(DONNEES).free / 1e9
        if disk < DISQUE_RESERVE_GO:
            return f"disque libre du serveur : {disk:.1f} Go, sous la réserve de {DISQUE_RESERVE_GO} Go"
        used = volume_mo(DONNEES)
        if used > VOLUME_DONNEES_MO:
            return f"les données de l'essai occupent {used:.0f} Mo, au-delà de {VOLUME_DONNEES_MO} Mo"
    return None


def gardien_arrete_noeud(wait=10.0):
    """Stop the trial node, by force, and check that it is gone. Never the mainnet."""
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
    limit = time.monotonic() + wait
    while time.monotonic() < limit:
        if _pid("noeud") is None:
            return True
        time.sleep(0.2)
    return _pid("noeud") is None


def gardien_arrete_tout(why):
    """The node first, checked stopped; then, if it can, the reason in alarme.txt. The node
    is stopped even when the reason cannot be written."""
    stopped = gardien_arrete_noeud()
    if not stopped:
        why += " ; LE NŒUD D'ESSAI NE S'ARRÊTE PAS"
    dit(f"{time.strftime('%H:%M:%S')} {nom_serveur()} : GARDIEN : {why}. "
        + ("Nœud d'essai arrêté (vérifié)." if stopped else "Nouvelle tentative d'arrêt à chaque tour."))
    try:
        with open(ALARME, "a") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S UTC', time.gmtime())} : {why}\n")
    except OSError as e:
        dit(f"{nom_serveur()} : GARDIEN : l'alarme n'a pas pu être écrite ({e}) ; le nœud reste arrêté")
    return stopped


def gardien_note(memo, ok):
    try:
        ecrit_json(GARDIEN_VU, {"quand": time.time(), "tentative": memo.get("tentative"), "ok": ok,
                                "regards": memo.get("regards", 0), "pid": os.getpid()})
    except OSError:
        pass


def a_gardien(a):
    """Runs as root for as long as the trial is installed. Watches the attempt of the
    VALIDATED inventory (also after a restart of the watchdog). Stops the trial node of this
    server, alone, if the mainnet validator of this server is not what it must be or stops
    following its chain; if the operator's computer is silent, or its signal wrong; if
    memory or disk run short. Once it has stopped the node it keeps it stopped, look after
    look. It writes each look (gardien-vu.json): a watchdog that stops looking is seen."""
    memo, alarm = {}, None
    inv = inventaire_valide()
    if inv is None:
        alarm = "inventaire absent, abîmé ou d'une autre machine : le gardien ne sait pas quelle tentative surveiller"
        gardien_arrete_tout(alarm)
    else:
        memo["tentative"] = inv["tentative"]
    dit(f"{nom_serveur()} : gardien en marche, tentative {memo.get('tentative')} (mainnet "
        f"{'surveillé' if MAINNET_ATTENDU else 'absent'}, immobile au plus {GARDIEN_MAINNET:g} s, silence au plus "
        f"{GARDIEN_SILENCE:g} s, réserve {GARDIEN_RESERVE} Mo)")
    while os.path.isdir(DONNEES):
        if alarm is None and os.path.exists(ALARME):
            alarm = open(ALARME).read().strip() or "alarme"
        if alarm is None:
            alarm = gardien_regarde(memo)
            if alarm:
                gardien_arrete_tout(alarm)
        elif _pid("noeud") is not None:
            gardien_arrete_tout("le nœud d'essai tournait malgré l'alarme")
        gardien_note(memo, alarm is None)
        time.sleep(GARDIEN_PAS)


def a_battement(a):
    """Only the pilot on the operator's computer calls this: "I am still here"."""
    garde_fous(alarme=False, gardien=False)
    ecrit_json(BATTEMENT, {"tentative": TENTATIVE, "quand": time.time()})
    dit("BATTEMENT ok")


def a_gardien_demarrer(a):
    """Start the watchdog, and wait for its FIRST POSITIVE look: before it, no node starts."""
    garde_fous(gardien=False)
    if not os.path.exists(BATTEMENT):
        echec("pas de signal de présence : le gardien ne démarre pas sans lui")
    if not gardien_vivant():
        if SANS_SYSTEMD:
            with open(JOURNAL_GARDIEN, "ab") as log:
                p = subprocess.Popen([sys.executable, OUTIL + "/deploy/essai_multisite.py", "gardien"], stdout=log,
                                     stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True,
                                     env=dict(os.environ, PYTHONUNBUFFERED="1"))
            with open(DONNEES + "/gardien.pid", "w") as f:
                f.write(str(p.pid))
        else:
            lance(["systemctl", "start", SERVICE_GARDIEN])
    limit = time.monotonic() + max(30.0, 4 * GARDIEN_PAS + 10)
    while time.monotonic() < limit:
        if os.path.exists(ALARME):
            echec("le gardien a déjà donné l'alarme : " + open(ALARME).read().strip())
        if gardien_actif():
            dit(f"{nom_serveur()} : gardien démarré ; son premier regard est bon")
            resultat(gardien="demarre")
            return
        time.sleep(0.25)
    echec("le gardien de l'essai ne démarre pas, ou n'a pas eu de premier regard bon")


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
    if not gardien_actif():
        echec("le gardien n'a pas regardé récemment avec un résultat bon : le nœud d'essai ne démarre pas")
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
    """Stop the trial node. The FIRST stop of an incident starts its clock; a later stop
    before the return is confirmed does not restart it."""
    pid = _pid("noeud")
    if pid is None:
        return
    if not os.path.exists(RELANCE):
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
        return usage_processus(pid)
    shown = lance(["systemctl", "show", SERVICE, "-p", "CPUUsageNSec", "-p", "MemoryCurrent", "-p", "MemoryPeak"],
                  check=False).stdout
    values = dict(line.split("=", 1) for line in shown.splitlines() if "=" in line)

    def number(key):
        return int(values[key]) if values.get(key, "").isdigit() else None
    cpu, current, peak = number("CPUUsageNSec"), number("MemoryCurrent"), number("MemoryPeak")
    if cpu is not None and current is not None:
        return cpu / 1e9, current, peak
    # Where systemd does not account them (cgroup v1: no CPUUsageNSec, no MemoryPeak; seen in
    # the systemd rehearsal of version 5), the node process itself is read.
    own = usage_processus(pid)
    if own is None:
        return None
    return own[0], current if current is not None else own[1], max(peak or 0, current or 0, own[2])


def usage_processus(pid):
    """(seconds of computing, bytes of memory now, peak bytes) of one process, or None."""
    try:
        with open(f"/proc/{pid}/stat") as f:
            fields = f.read().rsplit(")", 1)[1].split()
        with open(f"/proc/{pid}/status") as f:
            status = dict(line.split(":", 1) for line in f if ":" in line)
    except OSError:
        return None
    cpu = (int(fields[11]) + int(fields[12])) / os.sysconf("SC_CLK_TCK")
    return cpu, int(status["VmRSS"].split()[0]) * 1024, int(status["VmHWM"].split()[0]) * 1024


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
    (time, weight, address, reason). None is dropped."""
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


# ================================================================= install: inventory, lock, firewall

def regles_ufw():
    if SANS_SYSTEMD or not shutil.which("ufw"):
        return []
    return sorted(line.strip() for line in lance(["ufw", "status"], check=False).stdout.splitlines()
                  if any(f"{p}/tcp" in line or f" {p} " in f" {line} " for p in PORTS))


def table_nft():
    """The text of the trial's own nftables table, or None."""
    if SANS_SYSTEMD or not shutil.which("nft"):
        return None
    done = lance(["nft", "list", "table", "inet", TABLE_NFT], check=False)
    return done.stdout if done.returncode == 0 else None


def etat_systeme():
    """What the clean-up must find again: units, user, firewall, ports, folders."""
    units = sorted(n for n in os.listdir("/etc/systemd/system") if n.startswith("regam-essai")) \
        if not SANS_SYSTEMD and os.path.isdir("/etc/systemd/system") else []
    user = (not SANS_SYSTEMD) and lance(["id", UTILISATEUR], check=False).returncode == 0
    return {"unites": units, "utilisateur": user, "ufw": regles_ufw(), "nft": table_nft() is not None,
            "ports_libres": [port_libre(p) for p in PORTS], "dossiers": [os.path.exists(p) for p in (CODE, DONNEES)]}


def note(kind, name):
    """Written to the inventory BEFORE the resource is made: a crash in between leaves at
    worst a note of something that does not exist, never a resource nobody knows of."""
    inv = inventaire()
    inv["crees"].append({"genre": kind, "nom": name})
    ecrit_json(INVENTAIRE, inv, mode=0o600)


def marque(path):
    with open(os.path.join(path, MARQUE), "w") as f:
        f.write(TENTATIVE + "\n")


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
        if table_nft() is not None:
            found.append(f"la table nftables {TABLE_NFT} existe déjà")
        if regles_ufw():
            found.append(f"des règles ufw visent déjà le port {PORT}")
    for port in PORTS:
        if not port_libre(port):
            found.append(f"le port {port} est déjà pris")
    return found


class Verrou:
    """One install or clean-up at a time on this machine."""
    def __enter__(self):
        os.makedirs(os.path.dirname(VERROU), exist_ok=True)
        self.fd = os.open(VERROU, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(self.fd)
            echec("une autre installation ou un autre nettoyage de l'essai est en cours sur cette machine")
        return self

    def __exit__(self, *_):
        try:
            os.unlink(VERROU)
        except OSError:
            pass
        os.close(self.fd)


def regles_nft(sources):
    """The trial's own table: port 28600 only from the four other servers, 28601 only from
    this machine. It matches no other port: the mainnet's traffic never meets it."""
    allowed = ", ".join(sources)
    return (f"table inet {TABLE_NFT} {{\n"
            f"  comment \"{MARQUE} {TENTATIVE}\"\n"
            f"  chain entree {{\n"
            f"    type filter hook input priority -5; policy accept;\n"
            f"    meta nfproto ipv6 tcp dport {{ {PORT}, {PORT + 1} }} drop\n"
            f"    tcp dport {PORT} ip saddr != {{ {allowed} }} drop\n"
            f"    tcp dport {PORT + 1} iifname != \"lo\" drop\n"
            f"  }}\n}}\n")


def a_releve(a):
    """Read only: can the trial be installed here, and is the mainnet validator what it
    must be? Changes nothing."""
    obstacles, remarques = [], []
    if sys.version_info < (3, 10):
        obstacles.append(f"Python {sys.version.split()[0]} : il faut 3.10 ou plus")
    crypto = lance([sys.executable, "-c", "import cryptography;from cryptography.hazmat.primitives.asymmetric import "
                    "mldsa, mlkem;mldsa.MLDSA65PrivateKey.generate();mlkem.MLKEM768PrivateKey.generate();"
                    "print(cryptography.__version__)"], check=False)
    if crypto.returncode != 0:
        obstacles.append("la bibliothèque cryptography post-quantique manque à python3")
    for tool in ("git", "tar", "nice") + (() if SANS_SYSTEMD else ("systemctl", "systemd-run", "nft")):
        if shutil.which(tool) is None:
            obstacles.append(f"{tool} est absent")
    obstacles += obstacles_installation()
    free_mb = memoire_libre_mo()
    parent = os.path.dirname(DONNEES) if os.path.exists(os.path.dirname(DONNEES)) else "/"
    disk_gb = shutil.disk_usage(parent).free / 1e9
    cores, load = os.cpu_count() or 1, os.getloadavg()[0]
    if free_mb < MEMOIRE_MIN:
        obstacles.append(f"mémoire libre : {free_mb} Mo (il en faut {MEMOIRE_MIN})")
    if disk_gb < DISQUE_MIN_GO:
        obstacles.append(f"disque libre : {disk_gb:.1f} Go (il en faut {DISQUE_MIN_GO})")
    if load > cores:
        remarques.append(f"serveur chargé : charge {load:.1f} pour {cores} cœur(s)")
    main = mainnet()
    obstacles += [f"mainnet : {w}" for w in mainnet_defauts(main)]
    address = f"{socket.gethostbyname(a.adresse) if a.adresse else '127.0.0.1'}:{PORT}"
    dit(f"{nom_serveur()} ({address.split(':')[0]}) : {cores} cœur(s), charge {load:.2f}, mémoire libre {free_mb} Mo, "
        f"disque libre {disk_gb:.0f} Go, Python {sys.version.split()[0]}, cryptography {crypto.stdout.strip() or '?'}")
    if main["present"]:
        dit(f"  mainnet : service {MAINNET_SERVICE} {'en marche' if main['service'] else 'ARRÊTÉ'} ; réseau "
            f"{main['numero']} ; validateur {main['siege']} ; hauteur {main['hauteur']} ; {main['pairs']} pairs")
    for line in obstacles:
        dit("  OBSTACLE : " + line)
    for line in remarques:
        dit("  remarque : " + line)
    resultat(releve=dict(adresse=address, coeurs=cores, charge=round(load, 2), memoire_libre_mo=free_mb,
                         disque_libre_go=round(disk_gb, 1), python=sys.version.split()[0],
                         cryptography=crypto.stdout.strip(), obstacles=obstacles, remarques=remarques, mainnet=main))
    dit(f"ADRESSE {address}")
    dit(f"IDENTITE {identite()}")
    if obstacles:
        sys.exit(1)


def a_identite(a):
    dit(f"IDENTITE {identite()}")


def a_installer(a):
    """The trial's own code, folders, user, services and firewall table. Each resource is
    noted in the inventory before it is made. Nothing is started."""
    garde_fous(gardien=False, tentative=False)
    if not TENTATIVE or len(TENTATIVE) > 64 or any(c not in "0123456789abcdefghijklmnopqrstuvwxyz-" for c in TENTATIVE):
        echec(f"identifiant de tentative invalide : {TENTATIVE!r}")
    for commit in (a.outil, a.avant, a.apres):
        if len(commit) != 40 or any(c not in "0123456789abcdef" for c in commit):
            echec(f"version invalide (il faut les 40 chiffres) : {commit}")
    sources = [s for s in a.sources.split(",") if s]
    if len(sources) != VALIDATEURS - 1 or len(set(sources)) != VALIDATEURS - 1 and not RACINE:
        echec(f"il faut les adresses des {VALIDATEURS - 1} autres serveurs, distinctes : {sources}")
    for s in sources:
        try:
            socket.inet_aton(s)
        except OSError:
            echec(f"adresse invalide : {s}")
    size = 0.0
    with Verrou():
        found = obstacles_installation()
        if found:
            echec("rien n'est installé : " + " ; ".join(found))
        os.makedirs(os.path.dirname(INVENTAIRE), exist_ok=True)
        fd = os.open(INVENTAIRE, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        os.close(fd)
        ecrit_json(INVENTAIRE, {"tentative": TENTATIVE, "identite": identite(), "adresse": a.adresse,
                                "sources": sources, "avant_installation": etat_systeme(), "crees": [],
                                "versions": {"outil": a.outil, "avant": a.avant, "apres": a.apres}}, mode=0o600)
        note("dossier", DONNEES)
        os.makedirs(DONNEES)
        marque(DONNEES)
        os.chmod(DONNEES, 0o755)
        note("dossier", CODE)
        os.makedirs(CODE)
        marque(CODE)
        if os.environ.get("ESSAI_PANNE_APRES") == "dossiers":       # rehearsal: an install cut short here
            os.kill(os.getpid(), signal.SIGKILL)
        lance(auxiliaire(["git", "clone", "-q", "--no-checkout", a.depot, DEPOT]))
        for path, commit in ((OUTIL, a.outil), (VERSION, a.avant)):
            if lance(["git", "-C", DEPOT, "cat-file", "-e", commit + "^{commit}"], check=False).returncode != 0:
                echec(f"la version {commit[:12]} n'est pas dans {a.depot}")
            lance(auxiliaire(["git", "-C", DEPOT, "worktree", "add", "-q", "-f", "--detach", path, commit]))
        if lance(["git", "-C", DEPOT, "cat-file", "-e", a.apres + "^{commit}"], check=False).returncode != 0:
            echec(f"la version {a.apres[:12]} n'est pas dans {a.depot}")
        lance(["chmod", "-R", "go+rX", CODE])
        size = volume_mo(CODE)
        if size > VOLUME_CODE_MO:
            echec(f"le code de l'essai occupe {size:.0f} Mo, au-delà de {VOLUME_CODE_MO} Mo")
        if not SANS_SYSTEMD:
            note("utilisateur", UTILISATEUR)
            lance(["useradd", "--system", "--no-create-home", "--home-dir", DONNEES, "--shell", "/usr/sbin/nologin",
                   UTILISATEUR])
            for name, text in ((SERVICE, UNITE_NOEUD.format(marque=MARQUE, tentative=TENTATIVE, user=UTILISATEUR,
                                                            code=VERSION, outil=OUTIL, home=NOEUD, journal=journal_noeud(),
                                                            memoire=MEMOIRE_NOEUD_MO, cpu=CPU_NOEUD)),
                               (SERVICE_GARDIEN, UNITE_GARDIEN.format(marque=MARQUE, tentative=TENTATIVE, outil=OUTIL,
                                                                      journal=JOURNAL_GARDIEN,
                                                                      memoire=MEMOIRE_GARDIEN_MO, cpu=CPU_GARDIEN))):
                path = f"/etc/systemd/system/{name}.service"
                note("unite", name)
                fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
                with os.fdopen(fd, "w") as f:
                    f.write(text)
            lance(["systemctl", "daemon-reload"])
            note("nft", TABLE_NFT)
            lance(["nft", "-f", "-"], input=regles_nft(sources))
            ufw_active = shutil.which("ufw") and "Status: active" in lance(["ufw", "status"], check=False).stdout
            if ufw_active:
                for source in sources:
                    note("ufw", source)
                    lance(["ufw", "allow", "from", source, "to", "any", "port", str(PORT), "proto", "tcp"])
    dit(f"{nom_serveur()} : essai installé (tentative {TENTATIVE}, code {CODE} : {size:.0f} Mo), rien n'est démarré")
    resultat(installe=dict(outil=a.outil, avant=a.avant, apres=a.apres, code_mo=round(size, 1), sources=sources))


def a_empreinte_pilote(a):
    dit("PILOTE " + sha256(OUTIL + "/deploy/essai-multisite.sh"))


def a_joindre(a):
    """Before any node starts: this server gets an answer from the trial port of the four
    others (they are allowed), and the filtering of its own port is in force: a source that
    is not one of the four (this machine, from its public address) gets NO answer."""
    garde_fous()
    closed = [o for o in filter(None, a.adresses.split(",")) if o != a.moi and joignable(o) == "filtre"]
    if closed:
        echec("aucune réponse du port d'essai de : " + ", ".join(closed) + ". Il est sans doute fermé par le pare-feu "
              "de l'hébergeur de ce serveur-là : ouvre-y ce port en TCP aux quatre autres serveurs, puis relance une "
              "tentative après « nettoyer »")
    if SANS_SYSTEMD:
        resultat(filtrage=dict(verifie=False, raison="répétition sans pare-feu : filtrage non vérifiable"))
        dit(f"{nom_serveur()} : le port d'essai des autres serveurs lui répond (filtrage non vérifiable en répétition)")
        return
    table = " ".join((table_nft() or "").split())
    inv = inventaire_valide()
    rules = all(s in table for s in inv["sources"]) and f"tcp dport {PORT}" in table and "drop" in table
    own = joignable(a.moi, timeout=3)
    if not table or not rules or own != "filtre":
        resultat(filtrage=dict(verifie=True, ok=False, table=bool(table), regles=rules, propre_adresse=own))
        echec(f"le filtrage du port {PORT} n'est pas en vigueur (table {'présente' if table else 'ABSENTE'}, règles "
              f"{'complètes' if rules else 'INCOMPLÈTES'} ; une adresse qui n'est pas des quatre obtient « {own} » au "
              "lieu d'aucune réponse)")
    resultat(filtrage=dict(verifie=True, ok=True, sources=inv["sources"]))
    dit(f"{nom_serveur()} : le port d'essai des quatre autres lui répond ; le sien ne répond qu'à eux (vérifié)")


def a_limites(a):
    """The limits systemd really applies to the two services, and the space taken."""
    garde_fous()
    code_mo, data_mo = volume_mo(CODE), volume_mo(DONNEES)
    disk = shutil.disk_usage(DONNEES).free / 1e9
    problems = []
    if code_mo > VOLUME_CODE_MO or data_mo > VOLUME_DONNEES_MO or disk < DISQUE_RESERVE_GO:
        problems.append(f"espace : code {code_mo:.0f} Mo, données {data_mo:.0f} Mo, disque libre {disk:.1f} Go")
    if SANS_SYSTEMD:
        resultat(limites=dict(verifie=False, ok=not problems, raison="répétition sans systemd", code_mo=round(code_mo, 1),
                              donnees_mo=round(data_mo, 1), disque_libre_go=round(disk, 1), problemes=problems))
        if problems:
            echec("; ".join(problems))
        dit(f"{nom_serveur()} : espace vérifié ({code_mo:.0f} Mo de code, {data_mo:.0f} Mo de données) ; limites systemd "
            "non vérifiables en répétition")
        return
    wanted = {SERVICE: (MEMOIRE_NOEUD_MO, CPU_NOEUD), SERVICE_GARDIEN: (MEMOIRE_GARDIEN_MO, CPU_GARDIEN)}
    seen = {}
    for unit, (memory, cpu) in wanted.items():
        shown = lance(["systemctl", "show", unit, "-p", "MemoryMax", "-p", "CPUQuotaPerSecUSec"], check=False).stdout
        values = dict(line.split("=", 1) for line in shown.splitlines() if "=" in line)
        seen[unit] = values
        if values.get("MemoryMax") != str(memory * 1024 * 1024):
            problems.append(f"{unit} : MemoryMax={values.get('MemoryMax')}, attendu {memory} Mo")
        if values.get("CPUQuotaPerSecUSec") != f"{cpu * 10}ms":
            problems.append(f"{unit} : CPUQuotaPerSecUSec={values.get('CPUQuotaPerSecUSec')}, attendu {cpu * 10}ms")
    resultat(limites=dict(verifie=True, ok=not problems, vu=seen, code_mo=round(code_mo, 1), donnees_mo=round(data_mo, 1),
                          disque_libre_go=round(disk, 1), problemes=problems))
    if problems:
        echec("limites : " + " ; ".join(problems))
    dit(f"{nom_serveur()} : limites systemd vérifiées ({MEMOIRE_NOEUD_MO} Mo et {CPU_NOEUD} % pour le nœud, "
        f"{MEMOIRE_GARDIEN_MO} Mo et {CPU_GARDIEN} % pour le gardien) ; espace vérifié")


def a_creer(a):
    """On the first server only: the keys and the genesis of the trial network. Each node
    accepts only the four others (allowed_peers) and discovers no peer by itself."""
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
    lance(auxiliaire(command), cwd=VERSION, env=dict(os.environ, PYTHONPATH="", PYTHONDONTWRITEBYTECODE="1"))
    ids = [json.load(open(f"{CREATION}/node{i}/node_key.json"))["public_key"] for i in range(1, VALIDATEURS + 1)]
    for i, address in enumerate(addresses):
        path = f"{CREATION}/node{i + 1}/config.json"
        config = json.load(open(path))
        others = [j for j in range(VALIDATEURS) if j != i]
        config.update(listen_host="0.0.0.0", p2p_port=int(address.rsplit(":", 1)[1]), rpc_host="127.0.0.1",
                      rpc_port=int(address.rsplit(":", 1)[1]) + 1, public_addr=address, discover=False,
                      allowed_peers=[ids[j] for j in others], peers=[f"{ids[j]}@{addresses[j]}" for j in others])
        with open(path, "w") as f:
            json.dump(config, f, indent=1)
    genesis = json.load(open(CREATION + "/genesis.json"))
    if genesis["params"]["chain_id"] == MAINNET_NUMERO:
        echec("le réseau d'essai a le numéro du mainnet : refusé")
    members = sorted(json.load(open(f"{CREATION}/node{i}/key.json"))["address"] for i in range(1, VALIDATEURS + 1))
    dit(f"réseau d'essai créé : numéro de réseau {genesis['params']['chain_id']} (ce n'est pas celui du mainnet), "
        f"{VALIDATEURS} validateurs d'essai, époque de {a.epoque} blocs ; chaque nœud n'accepte que les quatre autres, "
        "sans découverte de pairs")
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
    lance(auxiliaire(["git", "-C", VERSION, "checkout", "-q", "--detach", a.commit]))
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
    out["pairs_autorises"] = sorted(config.get("allowed_peers", []))
    out["decouverte"] = config.get("discover", True)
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
        out.update(hauteur=height, genese=status["genesis_hash"], numero=status.get("chain_id"),
                   validateurs=status["validators"], pairs=status["peers"], siege=status["is_validator"], recents=recent,
                   signataires=signers, noeud=peers.get("node_id"), connectes=peers.get("connected", []),
                   comite=sorted(v["address"] for v in committee.get("validators", [])))
    return out


def a_etat(a):
    garde_fous(alarme=False, gardien=False, tentative=bool(a.pour))
    alarm = open(ALARME).read().strip() if os.path.exists(ALARME) else None
    if alarm:
        dit(f"{nom_serveur()} : LE GARDIEN A ARRÊTÉ L'ESSAI : {alarm}")
    e = etat()
    e.update(alarme=alarm, gardien=gardien_actif(), mainnet=mainnet(), pour=a.pour)
    if e["repond"]:
        dit(f"{nom_serveur()} : essai hauteur {e['hauteur']}, {e['pairs']} pair(s), {e['validateurs']} validateurs, "
            f"version {e['version'][:12]}, réglage {e['mode']}, gardien {'en marche' if e['gardien'] else 'ARRÊTÉ'}")
    else:
        dit(f"{nom_serveur()} : le nœud d'essai ne répond pas ({'en marche' if e['actif'] else 'arrêté'}), "
            f"gardien {'en marche' if e['gardien'] else 'ARRÊTÉ'}")
    if e["mainnet"]["present"]:
        dit(f"  mainnet : {'en marche' if e['mainnet']['service'] else 'SERVICE ARRÊTÉ'}, hauteur {e['mainnet']['hauteur']}")
    resultat(etat=e)


def a_hauteur(a):
    status = rpc(PORT + 1, "/status")
    if status is None:
        echec("le nœud d'essai ne répond pas")
    dit(f"HAUTEUR {status['height']}")


def a_bloc(a):
    """Read only: the hash of the block at a height of the trial chain, as this node has it."""
    block = rpc(PORT + 1, f"/block/{a.hauteur}")
    if not isinstance(block, dict) or not block.get("hash"):
        echec(f"pas de bloc {a.hauteur} ici")
    dit(f"BLOC {a.hauteur}:{block['hash']}")


def retour_stable(samples, wanted_peers, minimum, hold=TENUE, gap=TROU_MAX):
    """From (time, peers, height) samples (peers None: no answer): the time at which the
    node was CONFIRMED back: all its peers, caught up (height >= minimum), both kept for
    `hold` seconds with the height growing and no answer missing nor any gap longer than
    `gap` in between. None if that never happened."""
    start, last = None, None
    for t, peers, height in samples:
        broken = peers is None or (last is not None and t - last > gap)
        last = t if peers is not None else None
        if broken or peers < wanted_peers or height is None or height < minimum:
            start = None
            continue
        if start is None:
            start = (t, height)
        elif t - start[0] >= hold and height > start[1]:
            return t
    return None


def isole(samples, hold, gap=TROU_MAX):
    """From (time, peers) samples (peers None: no answer): False as soon as the node is seen
    with a peer; True once it has been seen with NO peer, CONTINUOUSLY, for `hold` seconds
    (no answer missing, no gap longer than `gap`); None while it is too early to say. An
    interrupted observation starts again from zero."""
    begun, last = None, None
    for t, peers in samples:
        if peers:
            return False
        if peers is None:
            begun, last = None, None
            continue
        if last is not None and t - last > gap:
            begun = None
        if begun is None:
            begun = t
        last = t
        if t - begun >= hold:
            return True
    return None


class Garde:
    """In a long wait: the guards again every GARDE_PAS seconds. A wait left behind by a
    stopped attempt (alarm, clean-up, another attempt) ends there."""
    def __init__(self):
        self.last = time.monotonic()

    def __call__(self):
        if time.monotonic() - self.last >= GARDE_PAS:
            self.last = time.monotonic()
            garde_fous()


def a_attendre(a):
    """Wait for the node to come back (retour-*: timed from the FIRST stop of the incident
    to the confirmation of a stable return, at most RETOUR_MAX), or, with --isole, to stay
    without any peer, observed without a break: kept out by the others."""
    garde_fous()
    garde = Garde()
    port, begun = PORT + 1, time.monotonic()
    timed = a.nom.startswith("retour")
    went_down = (lit_json(RELANCE, {}) or {}) if timed else {}
    if timed and "monotone" not in went_down:
        echec(f"« {a.nom} » : aucun arrêt du nœud n'est noté : rien à chronométrer")
    clock = float(went_down.get("monotone", begun))
    samples = []
    while time.monotonic() - begun < a.delai:
        garde()
        status = rpc(port, "/status", timeout=1.5)
        now = time.monotonic()
        if a.isole:
            samples.append((now, None if status is None else status["peers"]))
            seen = isole(samples, a.tenir)
            if seen is False:
                resultat(isolement=dict(nom=a.nom, tenu=False, pairs=status["peers"]))
                echec(f"« {a.nom} » : le nœud a été ADMIS par {status['peers']} pair(s) alors qu'il devait être refusé")
            if seen:
                count = sum(1 for t, p in samples if p is not None and t >= now - a.tenir)
                dit(f"{nom_serveur()} : aucun pair pendant {a.tenir:g} s d'observation continue : il est tenu à l'écart")
                resultat(isolement=dict(nom=a.nom, tenu=True, secondes=a.tenir, releves=count))
                return
        else:
            samples.append((now, None, None) if status is None else (now, status["peers"], status["height"]))
            at = retour_stable(samples, a.pairs, a.hauteur_min)
            if at is not None:
                took = now - clock
                dit(f"{nom_serveur()} : {status['peers']} pair(s), hauteur {status['height']}, retour stable confirmé ; "
                    + (f"{took:.1f} s depuis le premier arrêt du nœud" if timed else f"{took:.1f} s d'attente"))
                resultat(attente=dict(nom=a.nom, secondes=round(took, 1), pairs=status["peers"], attendus=a.pairs, hauteur=status["height"],
                                      chronometre=timed, limite=RETOUR_MAX if timed else None))
                if timed:
                    os.remove(RELANCE)
                    if took > RETOUR_MAX:
                        echec(f"« {a.nom} » : retour en {took:.0f} s, au-delà de {RETOUR_MAX} s")
                return
        time.sleep(0.25)
    if a.isole:
        resultat(isolement=dict(nom=a.nom, tenu=None, raison="observation jamais continue assez longtemps"))
        echec(f"« {a.nom} » : pas d'observation continue de {a.tenir:g} s : isolement INCOMPLET")
    resultat(attente=dict(nom=a.nom, secondes=None, chronometre=timed, limite=RETOUR_MAX if timed else None))
    echec(f"attente dépassée ({a.delai:g} s) pour « {a.nom} » ; fin du journal :\n" + fin_du_journal())


def a_comparer(a):
    """From the states of several servers (standard input), taken for this check: same
    chain, each linked to exactly its expected peers, the expected committee, and, with
    --participation, every member signing."""
    states = []
    for line in sys.stdin:
        if line.startswith("RESULTAT "):
            data = json.loads(line[9:])
            if "etat" in data and data["etat"].get("pour") == a.nom and data.get("tentative") == TENTATIVE:
                states.append((data["serveur"], data["etat"]))
    if len(states) != a.serveurs or len({n for n, _ in states}) != a.serveurs:
        echec(f"{len(states)} état(s) reçu(s) pour « {a.nom} », {a.serveurs} attendus")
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
        if mainnet_defauts(e.get("mainnet") or {}):
            problems.append(f"{name} : mainnet : " + "; ".join(mainnet_defauts(e["mainnet"])))
        if not e.get("repond"):
            problems.append(f"{name} : le nœud d'essai ne répond pas")
        if e.get("decouverte") is not False or sorted(e.get("pairs_autorises", [])) != sorted(e.get("pairs_attendus", [])):
            problems.append(f"{name} : il n'est pas limité à ses quatre pairs (découverte ou pairs autorisés)")
    alive = [(n, e) for n, e in states if e.get("repond")]
    if alive and len(alive) == len(states):
        if len({e["genese"] for _, e in alive}) != 1:
            problems.append("les serveurs ne suivent pas la même genèse")
        if any(e.get("numero") == MAINNET_NUMERO for _, e in alive):
            problems.append("un nœud d'essai est sur le numéro du mainnet")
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
            if e["comite"] != expected_committee:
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
    seen = sorted(n for n, _ in states)
    if problems:
        resultat(accord=dict(nom=a.nom, ok=False, serveurs=seen, problemes=problems))
        echec("les serveurs ne sont pas d'accord :\n  " + "\n  ".join(problems))
    dit(f"même chaîne sur {len(alive)} serveur(s), hauteur {min(e['hauteur'] for _, e in alive)}, comité de "
        f"{len(expected_committee)}, chacun relié exactement à ses pairs attendus")
    resultat(accord=dict(nom=a.nom, ok=True, serveurs=seen, participation=a.participation,
                         hauteur=min(e["hauteur"] for _, e in alive)))


def a_mainnet(a):
    """Read only. Stops the trial node of this server if its mainnet validator is not what
    it must be or does not follow."""
    garde_fous(gardien=False)
    seen, ok, wrong = mainnet_avance()
    if seen["present"] and seen.get("hauteur"):
        seen["recents"] = mainnet_recents(seen["hauteur"])
    if not seen["present"]:
        dit(f"{nom_serveur()} : pas de validateur du mainnet attendu ici (répétition sans mainnet)")
    elif ok:
        dit(f"{nom_serveur()} : le validateur du mainnet suit sa chaîne (hauteur {seen['hauteur']}, réseau {seen['numero']}, "
            "genèse officielle, validateur, avec des pairs)")
    resultat(mainnet=dict(seen, avance=ok, defauts=wrong))
    if not ok:
        gardien_arrete_tout("le validateur du mainnet : " + "; ".join(wrong))
        echec("LE VALIDATEUR DU MAINNET N'EST PAS CE QU'IL DOIT ÊTRE : " + "; ".join(wrong) + ". Le nœud d'essai de ce "
              "serveur vient d'être arrêté.")


def a_controle_mainnet(a):
    """After the clean-up, when the trial is gone: the mainnet validator of this server read
    again, all of it, and its progress. Read only; nothing of the trial is needed here."""
    seen, ok, wrong = mainnet_avance()
    if seen["present"] and seen.get("hauteur"):
        seen["recents"] = mainnet_recents(seen["hauteur"])
    if not seen["present"]:
        dit(f"{nom_serveur()} : pas de validateur du mainnet attendu ici (répétition sans mainnet)")
    elif ok:
        dit(f"{nom_serveur()} : après le nettoyage, le validateur du mainnet suit sa chaîne (hauteur {seen['hauteur']}, "
            f"réseau {seen['numero']}, genèse officielle, validateur, avec des pairs)")
    resultat(mainnet=dict(seen, avance=ok, defauts=wrong))
    if not ok:
        echec("ALERTE MAINNET : après le nettoyage, le validateur du mainnet de ce serveur n'est pas ce qu'il doit "
              "être : " + "; ".join(wrong))


def a_comparer_mainnet(a):
    """From the mainnet readings of the five servers (standard input, or a file), taken now:
    the same official chain, close heights, the same block at their highest common height."""
    seen = {}
    source = open(a.fichier, encoding="utf-8") if getattr(a, "fichier", None) else sys.stdin
    for line in source:
        if line.startswith("RESULTAT "):
            data = json.loads(line[9:])
            if "mainnet" in data and data.get("tentative") == TENTATIVE and data.get("phase") == PHASE:
                seen[data["serveur"]] = data["mainnet"]
    problems = []
    if len(seen) != a.serveurs:
        problems.append(f"{len(seen)} relevé(s) du mainnet sur {a.serveurs}")
    present = {n: m for n, m in seen.items() if m.get("present")}
    if present:
        if any(not m.get("avance") for m in present.values()):
            problems.append("un validateur du mainnet ne suit pas sa chaîne")
        if {m.get("genese") for m in present.values()} != {MAINNET_GENESE}:
            problems.append("les serveurs ne donnent pas tous la genèse officielle du mainnet")
        heights = [m.get("hauteur") or 0 for m in present.values()]
        if max(heights) - min(heights) > 30:
            problems.append(f"hauteurs du mainnet trop écartées : {heights}")
        common = set.intersection(*(set(m.get("recents") or {}) for m in present.values()))
        if not common:
            problems.append("aucune hauteur commune du mainnet à comparer")
        elif len({m["recents"][max(common, key=int)] for m in present.values()}) != 1:
            problems.append(f"les cinq validateurs du mainnet n'ont pas le même bloc à la hauteur {max(common, key=int)}")
    resultat(mainnet_accord=dict(ok=not problems, serveurs=sorted(seen), problemes=problems, simule=not present))
    if problems:
        echec(("ALERTE MAINNET : " if PHASE == "final" else "mainnet : ") + " ; ".join(problems))
    dit("mainnet : " + ("même chaîne officielle sur les cinq serveurs, même bloc à la hauteur commune" if present
                        else "aucun mainnet attendu (répétition sans mainnet)"))


# ================================================================= actions: cards, mode, keys

def pq(args, stdin=None):
    return subprocess.run(auxiliaire([sys.executable, "-m", "regam", "pq", "--home", NOEUD, *args]), cwd=VERSION,
                          input=stdin, capture_output=True, text=True,
                          env=dict(os.environ, PYTHONPATH="", PYTHONDONTWRITEBYTECODE="1", PYTHONIOENCODING="utf-8"))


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
    garde = Garde()
    wanted, begun = MOTIFS[a.motif], time.monotonic()
    mark = (lit_json(DONNEES + "/repere.json", {}) or {}).get("journal", 0)
    while time.monotonic() - begun < a.delai:
        garde()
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
    was first seen. A height passed over in a single jump has no arrival time of its own:
    it is AMBIGUOUS. Returns (arrivals, ambiguous)."""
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
    """A window of `a - de` blocks, on THIS server: the wait between the arrival of block h
    and block h+1 (h from de to a-1) at its own monotonic clock, the rounds missed by those
    `a - de` blocks (sum of their commit_round), the computing and memory of the node, what
    it wrote and counted. A window with a missing or ambiguous height, or with no memory
    reading, is incomplete: never zero."""
    garde_fous()
    garde = Garde()
    port, limit = PORT + 1, time.monotonic() + a.delai
    while (rpc(port, "/status") or {}).get("height", -1) < a.de - 1:
        garde()
        if time.monotonic() > limit:
            echec(f"mesure « {a.nom} » : la hauteur {a.de - 1} n'est pas atteinte")
        time.sleep(0.05)
    use0, log0, faults0, t0 = usage(), taille_journal(), len(fautes()), time.monotonic()
    observations, peak, readings, last_check = [], 0, 0, 0.0
    while True:
        garde()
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
    for h in range(a.de + 1, a.a + 1):                 # the `a - de` blocks whose arrival is measured
        block = rpc(port, f"/block/{h}")
        if block is None or "commit_round" not in block:
            blocks_missing.append(h)
        else:
            rounds += int(block["commit_round"])
    gaps = [int(1000 * (arrived[h + 1] - arrived[h])) for h in range(a.de, a.a) if h in arrived and h + 1 in arrived]
    written = journal_depuis(log0).splitlines()
    notable = [line for line in written if "bloc #" not in line]
    new_faults = fautes()[faults0:]
    m = dict(nom=a.nom, de=a.de, a=a.a, blocs=a.a - a.de, blocs_comptes=a.a - a.de - len(blocks_missing),
             secondes=round(spent, 1), tours_manques=rounds, hauteurs_ambigues=len(ambiguous),
             hauteurs_manquantes=len(missing) + len(blocks_missing), journal_lignes=len(notable),
             journal_extraits=[line[:160] for line in notable[:6]], fautes=new_faults, fautes_nombre=len(new_faults))
    if gaps:
        m.update(arrivee_mediane_ms=int(statistics.median(gaps)), arrivee_p95_ms=int(centile(gaps, 0.95)),
                 arrivee_p99_ms=int(centile(gaps, 0.99)), arrivee_max_ms=int(max(gaps)), attentes=len(gaps))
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
    resultat(fautes=dict(nom=a.nom, nombre=len(every), liste=every))


# ================================================================= actions: backup and restore

def etat_signature(data):
    """The last height a signing state shows signed, or None if it is not a signing state."""
    try:
        state = json.loads(data)
        heights = [int(e[0]) for e in state["signed"]]
        return max(heights + [int(state["height"]) - 1, 0])
    except (ValueError, KeyError, TypeError, IndexError):
        return None


def a_sauvegarder(a):
    """Stop the node, then back up its files, signing state included, with a manifest
    (each file's sha256, the archive's, how many times the node had started, the last
    height signed, the height of the chain). The backup is valid only until the node starts
    again."""
    garde_fous()
    status = rpc(PORT + 1, "/status") or {}
    arrete()
    names = [n for n in CLES if os.path.exists(os.path.join(NOEUD, n))]
    if "sign_state.json" not in names or "key.json" not in names:
        echec("pas d'état de signature ou pas de clé de validateur dans le dossier du nœud : sauvegarde refusée")
    top = etat_signature(open(NOEUD + "/sign_state.json", "rb").read())
    if top is None:
        echec("l'état de signature du nœud est illisible : sauvegarde refusée")
    fd = os.open(SAUVEGARDE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as f, tarfile.open(fileobj=f, mode="w") as tar:
        for name in names:
            tar.add(os.path.join(NOEUD, name), arcname=name)
    ecrit_json(MANIFESTE, {"fichiers": {n: sha256(os.path.join(NOEUD, n)) for n in names}, "archive": sha256(SAUVEGARDE),
                           "demarrages": demarrages(), "signe_jusqu_a": top, "hauteur": status.get("height")}, mode=0o600)
    dit(f"{nom_serveur()} : nœud arrêté, sauvegarde faite ({', '.join(names)}) ; dernière hauteur signée {top}")
    resultat(sauvegarde=dict(fichiers=names, signe_jusqu_a=top, hauteur=status.get("height")))


def manifeste_strict():
    """The manifest, whole and matching the archive, every file of it included, and the
    signing state in the archive giving the height the manifest says. Or stops."""
    manifest = lit_json(MANIFESTE)
    keys = ("fichiers", "archive", "demarrages", "signe_jusqu_a")
    if not isinstance(manifest, dict) or any(k not in manifest for k in keys) or not isinstance(manifest["fichiers"], dict) \
            or not isinstance(manifest["signe_jusqu_a"], int):
        echec("le manifeste de la sauvegarde est absent ou illisible : rien n'est fait")
    if not os.path.exists(SAUVEGARDE) or sha256(SAUVEGARDE) != manifest["archive"]:
        echec("la sauvegarde est ABÎMÉE (empreinte de l'archive) : rien n'est fait")
    try:
        with tarfile.open(SAUVEGARDE) as tar:
            inside = {m.name: tar.extractfile(m).read() for m in tar if m.isfile()}
    except (tarfile.TarError, OSError):
        echec("la sauvegarde est illisible : rien n'est fait")
    if {n: hashlib.sha256(d).hexdigest() for n, d in inside.items()} != manifest["fichiers"]:
        echec("la sauvegarde est ABÎMÉE (empreinte d'un fichier) : rien n'est fait")
    if not {"key.json", "sign_state.json", "node_key.json", "config.json", "genesis.json"} <= set(inside):
        echec("la sauvegarde est incomplète : rien n'est fait")
    if etat_signature(inside["sign_state.json"]) != manifest["signe_jusqu_a"]:
        echec("l'état de signature de la sauvegarde ne donne pas la hauteur du manifeste : rien n'est fait")
    return manifest, inside


def sauvegarde_valide():
    """Whole (manifeste_strict) and no start of the node since it was made."""
    manifest, inside = manifeste_strict()
    if demarrages() != manifest["demarrages"]:
        echec("le nœud a redémarré depuis la sauvegarde : elle est en retard sur son état de signature, elle n'est "
              "plus valable. Rien n'est fait")
    return manifest, inside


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
    « reprendre-signature »."""
    garde_fous()
    if os.path.exists(NOEUD + "/node_key.json"):
        echec("le dossier du nœud existe encore")
    manifest, inside = sauvegarde_valide()
    wanted = [n for n in CLES if n != "key.json" and not (a.sans_cle_pq and n == "node_pq_key.json")]
    with open(SAUVEGARDE, "rb") as f:
        data = f.read()
    names = _deballe(io.BytesIO(data), wanted)
    fd = os.open(CLE_EN_ATTENTE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(inside["key.json"])
    dit(f"{nom_serveur()} : restauré ({', '.join(names)}) SANS sa clé de validateur : il démarrera en observateur"
        + (" ; SANS la clé post-quantique" if a.sans_cle_pq else ""))
    resultat(restauration=dict(fichiers=names, sans_cle_pq=a.sans_cle_pq, signe_jusqu_a=manifest["signe_jusqu_a"]))


def seuil_reprise(manifest):
    """The height the chain must reach before a restored node may get its key back: above
    the last height signed in the backup, with BLOCS_PREUVE blocks made since it."""
    since = max(manifest["signe_jusqu_a"], int(manifest.get("hauteur") or 0)) + 1
    return max(manifest["signe_jusqu_a"] + 1, since + BLOCS_PREUVE - 1)


def a_seuil_reprise(a):
    """Read only: the height the pilot waits for before choosing the reference block."""
    garde_fous()
    manifest, _ = manifeste_strict()
    dit(f"SEUIL {seuil_reprise(manifest)}")


def statut_complet():
    """The node's state, only if it says, in the right form, its height and whether it is a
    validator. An answer missing either, or giving another kind of value, is no evidence."""
    status = rpc(PORT + 1, "/status")
    if not isinstance(status, dict):
        return None
    height, seat = status.get("height"), status.get("is_validator")
    if not isinstance(height, int) or isinstance(height, bool) or height < 0 or not isinstance(seat, bool):
        return None
    return status


def bloc_complet(h):
    """A block of the node, only if it gives its hash and the list of its signers."""
    block = rpc(PORT + 1, f"/block/{h}")
    if not isinstance(block, dict):
        return None
    if not isinstance(block.get("hash"), str) or not block["hash"]:
        return None
    signers = block.get("signers")
    if not isinstance(signers, list) or not all(isinstance(x, str) for x in signers):
        return None
    return block


def a_reprendre_signature(a):
    """The restored node caught up as an observer. Its validator key comes back only if ALL
    of this holds; otherwise it stays an observer:
      - the manifest is whole, the archive and each of its files match it, the signing
        state in the archive gives the height it says;
      - the key kept aside is exactly the one of the backup;
      - the node is an observer now, and its own signing state shows nothing above that height;
      - its height is strictly above the last height signed, and at the height of the others;
      - it has, at a recent height above that one, the same final block as the four others;
      - no block since the backup carries a signature with its validator key (nobody else
        signs with it)."""
    garde_fous()
    manifest, inside = manifeste_strict()
    top = manifest["signe_jusqu_a"]
    if not os.path.exists(CLE_EN_ATTENTE) or sha256(CLE_EN_ATTENTE) != manifest["fichiers"]["key.json"]:
        echec("la clé mise de côté n'est pas celle de la sauvegarde : elle reste de côté")
    try:
        address = json.load(open(CLE_EN_ATTENTE))["address"]
    except (OSError, ValueError, KeyError):
        echec("la clé mise de côté est illisible : elle reste de côté")
    own = open(NOEUD + "/sign_state.json", "rb").read() if os.path.exists(NOEUD + "/sign_state.json") else None
    if own is not None and (etat_signature(own) is None or etat_signature(own) > top):
        echec("l'état de signature du nœud restauré est illisible ou montre une signature après la sauvegarde : "
              "sa clé reste de côté")
    since = max(top, int(manifest.get("hauteur") or 0)) + 1
    refs = [b for b in a.bloc if b]
    pairs = {tuple(r.split(":", 1)) for r in refs}
    if len(refs) != VALIDATEURS - 1 or len(pairs) != 1 or len(next(iter(pairs))) != 2:
        echec(f"il faut le même bloc récent des {VALIDATEURS - 1} autres validateurs, {len(refs)} donné(s), "
              f"{len(pairs)} différent(s) : sa clé reste de côté")
    ref_height, ref_hash = next(iter(pairs))
    try:
        ref_height = int(ref_height)
    except ValueError:
        echec("bloc de référence illisible : sa clé reste de côté")
    if ref_height <= top:
        echec(f"le bloc de référence {ref_height} n'est pas au-dessus de la dernière hauteur signée {top} : sa clé "
              "reste de côté")
    # wait (at most --delai) for the evidence to be there: the chain past all of it, enough
    # blocks made since the backup, and the same block as the four others; then decide
    wanted = max(seuil_reprise(manifest), a.hauteur_min, ref_height)
    garde, limit = Garde(), time.monotonic() + a.delai
    while True:
        status = statut_complet()
        mine = (bloc_complet(ref_height) or {}).get("hash") if status else None
        if status is not None and status["height"] >= wanted and mine == ref_hash:
            break
        if time.monotonic() > limit:
            break
        garde()
        time.sleep(0.5)
    if status is None:
        echec("le nœud ne donne pas un état complet et lisible (hauteur, rôle) : sa clé reste de côté")
    if status["is_validator"] is not False:
        echec("le nœud restauré ne se dit pas observateur : sa clé reste de côté")
    height = status["height"]
    if height <= top or height < a.hauteur_min:
        echec(f"le nœud n'a pas rattrapé la chaîne (hauteur {height}, dernière hauteur signée {top}, les autres à "
              f"{a.hauteur_min}) : sa clé reste de côté")
    if mine != ref_hash:
        echec(f"son bloc {ref_height} ({(mine or 'illisible')[:16]}) n'est pas celui des quatre autres "
              f"({ref_hash[:16]}), après {a.delai:g} s d'attente : sa clé reste de côté")
    if height - since + 1 < BLOCS_PREUVE:
        echec("trop peu de blocs depuis la sauvegarde pour savoir que personne d'autre ne signe avec sa clé : elle "
              "reste de côté")
    for h in range(since, height + 1):
        signed = bloc_complet(h)
        if signed is None:
            echec(f"bloc {h} illisible ou incomplet (empreinte, signataires) : sa clé reste de côté")
        if address in signed["signers"]:
            echec(f"le bloc {h} porte une signature de SA clé de validateur alors qu'il est observateur : quelqu'un "
                  "d'autre signe avec elle. Sa clé reste de côté")
    arrete()
    os.replace(CLE_EN_ATTENTE, NOEUD + "/key.json")
    a_nous(NOEUD)
    demarre()
    dit(f"{nom_serveur()} : chaîne rattrapée (hauteur {height} > {top}), même bloc {ref_height} que les quatre autres, "
        f"aucune signature de sa clé depuis la sauvegarde ; clé de validateur rendue, nœud relancé")
    resultat(reprise=dict(hauteur=height, signe_jusqu_a=top, bloc_commun=ref_height, blocs_sans_sa_signature=height - since + 1))


def a_remettre_cle_pq(a):
    """The operator finds the backup of the post-quantum key: that file alone goes back."""
    garde_fous()
    manifest, inside = manifeste_strict()
    if "node_pq_key.json" not in inside:
        echec("la sauvegarde n'a pas de clé post-quantique")
    arrete()
    current = NOEUD + "/node_pq_key.json"
    if os.path.exists(current):
        os.rename(current, f"{current}.ecartee-{int(time.time())}")
    fd = os.open(current, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(inside["node_pq_key.json"])
    a_nous(NOEUD)
    demarre()
    dit(f"{nom_serveur()} : clé post-quantique de la sauvegarde remise en place, nœud relancé")


# ================================================================= the verdict

PHASES = ("0", "1", "2", "3", "4a", "4b", "4c", "4d", "4e", "6")


def plan(names):
    """Every proof the attempt must give: (kind, phase, server, name). `names` are the five
    servers in the frozen order; the incidents are on the fifth, seen from the first."""
    k, first, others = names[4], names[0], names[:4]
    out = [("etape", None, "ordinateur", s) for s in ["installation du reseau d'essai"] + [f"phase {p}" for p in PHASES]
           + ["essai termine", "nettoyage des cinq serveurs", "controle final des cinq validateurs du mainnet"]]
    for n in names:
        out += [("gardien", "installation", n, "demarre"), ("filtrage", "installation", n, None),
                ("limites", "installation", n, None), ("attente", "installation", n, "depart")]
        for p in ("installation", "0", "1", "2", "3", "4e", "6", "final"):
            out.append(("mainnet", p, n, None))
        for p in ("1", "3", "4e", "6"):
            out.append(("fautes", p, n, None))
        out += [("attente", "1", n, "retour-apres-mise-a-jour"), ("attente", "2", n, "retour-apres-relance"),
                ("attente", "3", n, "retour-apres-pinned"), ("mode", "3", n, "pinned"), ("version", "1", n, None)]
        for name, p in (("avant-fixation", "2"), ("apres-fixation", "2"), ("apres-relance", "2"), ("en-pinned", "3"),
                        ("apres-rotation", "4d"), ("final", "6")):
            out.append(("associations", p, n, name))
        for name, p in (("reference-1", "0"), ("reference-2", "0"), ("apres-mise-a-jour-learn", "1"), ("pinned", "3")):
            out.append(("mesure", p, n, name))
        out.append(("nettoye", "nettoyage", n, None))
    for p in ("installation", "0", "1", "2", "3", "4e", "6", "final"):
        out.append(("mainnet_accord", p, first, None))
    accords = [("installation", "depart"), ("0", "reference"), ("0", "entre-references"), ("0", "apres-reference"),
               ("1", "avant-mise-a-jour")] + [("1", f"mise-a-jour-{i}-sur-5") for i in range(1, 6)] + \
              [("1", "apres-mise-a-jour"), ("2", "avant-fiches"), ("2", "apres-fiches"), ("3", "avant-pinned")] + \
              [("3", f"pinned-{i}-sur-5") for i in range(1, 6)] + \
              [("3", "apres-pinned"), ("4a", "avant-incidents"), ("4a", "apres-interruption"), ("4b", "apres-restauration"),
               ("4c", "a-quatre-autre-cle"), ("4c", "apres-remise-de-la-cle"), ("4d", "apres-rotation"),
               ("4e", "a-quatre-version-d-avant"), ("4e", "apres-incidents"), ("6", "final")]
    for p, name in accords:
        out.append(("accord", p, None, name))
    out += [("attente", "4a", k, "retour-apres-interruption"), ("associations", "4a", k, "apres-interruption"),
            ("sauvegarde", "4b", k, None), ("restauration", "4b", k, None), ("attente", "4b", k, "retour-en-observateur"),
            ("reprise", "4b", k, None), ("attente", "4b", k, "retour-apres-reprise-de-signature"),
            ("associations", "4b", k, "apres-restauration"),
            ("sauvegarde", "4c", k, None), ("restauration", "4c", k, None), ("isolement", "4c", k, "tenu-a-l-ecart-autre-cle"),
            ("attente", "4c", first, "chaine-a-quatre-pendant-le-refus"), ("attente", "4c", k, "retour-apres-remise-de-la-cle"),
            ("reprise", "4c", k, None), ("attente", "4c", k, "retour-apres-reprise-de-signature"),
            ("isolement", "4d", k, "tenu-a-l-ecart-rotation"), ("attente", "4d", k, "retour-apres-rotation"),
            ("isolement", "4e", k, "tenu-a-l-ecart-version-d-avant"),
            ("attente", "4e", first, "chaine-a-quatre-pendant-le-retour-arriere"),
            ("attente", "4e", k, "retour-apres-retour-arriere")]
    for n in others:
        out += [("associations", "4d", n, "rotation-avant"), ("journal", "4c", n, "autre-cle"),
                ("journal", "4e", n, "sans-preuve")]
    return out


def _nom(kind, r):
    v = r[kind]
    if kind in ("attente", "associations", "mesure", "isolement", "accord"):
        return v.get("nom")
    if kind == "journal":
        return v.get("motif")
    if kind == "mode":
        return v.get("demande")
    if kind in ("gardien", "etape"):
        return v
    return None


def nombre(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool)


def mesure_incoherente(m, blocs):
    """Why a measure said complete contradicts its own data, or None. Recomputed from what
    it measured: the window, the blocks counted, the waits, the heights, the memory."""
    if blocs is None or not nombre(blocs) or blocs <= 0:
        return "le nombre de blocs prévu n'est pas figé au début"
    for key in ("de", "a", "blocs", "blocs_comptes", "attentes", "tours_manques", "hauteurs_ambigues",
                "hauteurs_manquantes", "arrivee_mediane_ms", "arrivee_p95_ms", "memoire_max_mo"):
        if not nombre(m.get(key)):
            return f"« {key} » manque ou n'est pas un nombre"
    if not (m["blocs"] == blocs == m["a"] - m["de"] == m["blocs_comptes"] == m["attentes"]):
        return (f"{m['blocs_comptes']} bloc(s) compté(s), {m['attentes']} attente(s), fenêtre de {m['a'] - m['de']} pour "
                f"{blocs} prévus")
    if m["hauteurs_ambigues"] or m["hauteurs_manquantes"]:
        return f"{m['hauteurs_ambigues']} hauteur(s) ambiguë(s), {m['hauteurs_manquantes']} manquante(s)"
    if m["memoire_max_mo"] <= 0 or m["arrivee_p95_ms"] <= 0 or m["arrivee_mediane_ms"] <= 0 or m["tours_manques"] < 0:
        return "une grandeur mesurée est nulle ou négative"
    if m["arrivee_mediane_ms"] > m["arrivee_p95_ms"]:
        return "la médiane dépasse le p95"
    return None


def reprise_incoherente(g):
    """Why a key given back contradicts its own evidence, or None."""
    for key in ("hauteur", "signe_jusqu_a", "bloc_commun", "blocs_sans_sa_signature"):
        if not nombre(g.get(key)):
            return f"« {key} » manque"
    if g["blocs_sans_sa_signature"] < BLOCS_PREUVE:
        return f"{g['blocs_sans_sa_signature']} bloc(s) de preuve, {BLOCS_PREUVE} exigés"
    if not g["signe_jusqu_a"] < g["bloc_commun"] <= g["hauteur"]:
        return (f"le bloc commun {g['bloc_commun']} n'est pas entre la dernière hauteur signée {g['signe_jusqu_a']} et "
                f"la hauteur {g['hauteur']}")
    if g["hauteur"] - g["signe_jusqu_a"] < g["blocs_sans_sa_signature"]:
        return "plus de blocs de preuve que de blocs depuis la sauvegarde"
    return None


def verdict(all_lines):
    """RÉUSSI, ÉCHEC or INCOMPLET, and why. Only the lines of the LAST attempt count; every
    proof of the plan is required, by phase, server, machine and action; a missing proof is
    INCOMPLET, a violation is ÉCHEC, and every violation seen stays in the list.
    Returns (verdict, reasons, unexplained faults, lines of the attempt)."""
    attempts = [r["tentative"] for r in all_lines if r.get("tentative")]
    if not attempts:
        return "INCOMPLET", ["aucun résultat d'une tentative"], [], []
    last = attempts[-1]
    lines = [r for r in all_lines if r.get("tentative") == last]
    failures, missing = [], []
    starts = [r for r in lines if "debut" in r]
    if len(starts) != 1:
        return "INCOMPLET", ["la tentative n'a pas exactement une ligne de début"], [], lines
    start = starts[0]["debut"]
    servers = start.get("serveurs", [])
    names = [s.get("nom") for s in servers]
    if len(names) != VALIDATEURS or len(set(names)) != VALIDATEURS:
        return "INCOMPLET", ["la ligne de début ne donne pas cinq serveurs"], [], lines
    if len({s.get("identite") for s in servers}) != VALIDATEURS:
        failures.append("les serveurs de l'essai ne sont pas cinq machines distinctes")
    machine = {s["nom"]: s.get("identite") for s in servers}
    ips = {s["nom"]: str(s.get("adresse", "")).rsplit(":", 1)[0] for s in servers}
    for key, size in (("pilote", 64), ("outil", 40), ("avant", 40), ("apres", 40)):
        if len(str(start.get(key, ""))) != size:
            missing.append(f"version « {key} » non figée")
    for r in lines:
        if r.get("serveur") in machine and r.get("identite") != machine[r["serveur"]]:
            failures.append(f"{r['serveur']} : un résultat vient d'une autre machine ({r.get('identite')})")
            break
    rehearsal = any(r.get("repetition") for r in lines)
    for r in lines:
        if "interruption" in r:
            (missing if r["interruption"].get("operateur") else failures).append(
                "tentative arrêtée : " + str(r["interruption"].get("raison")))
    for kind, phase, server, name in plan(names):
        found = [r for r in lines if kind in r and (phase is None or r.get("phase") == phase)
                 and (server is None or r.get("serveur") == server) and (name is None or _nom(kind, r) == name)]
        label = f"{kind} « {name} »" if name else kind
        where = f"phase {phase}, " if phase else ""
        who = f"{server} : " if server and server != "ordinateur" else ""
        if not found:
            missing.append(f"{where}{who}{label} absent")
            continue
        v = found[-1][kind]
        if kind == "accord":
            expected = sorted(names[:4]) if name.startswith("a-quatre") else sorted(names)
            if not [r for r in found if r["accord"].get("ok") and r["accord"].get("serveurs") == expected]:
                failures.append(f"{where}accord « {name} » : pas d'accord des serveurs attendus")
            states = {r["serveur"] for r in lines if "etat" in r and r["etat"].get("pour") == name}
            if not set(expected) <= states:
                missing.append(f"{where}accord « {name} » : état de {sorted(set(expected) - states)} absent")
        elif kind == "mesure":
            if len(found) != 1:
                missing.append(f"{who}mesure « {name} » en {len(found)} exemplaires")
            elif not v.get("complete"):
                missing.append(f"{who}mesure « {name} » incomplète")
            else:
                wrong = mesure_incoherente(v, start.get("blocs"))
                if wrong:
                    failures.append(f"{who}mesure « {name} » dite complète mais {wrong}")
        elif kind == "associations":
            for f in found:
                c = f["associations"]
                if name == "rotation-avant":
                    good = c.get("ok") and c.get("identiques") == 3 and c.get("garanties") == 3 and c.get("differentes") == 1 \
                        and not c.get("erreurs")
                else:
                    good = c.get("ok") and c.get("garanties") == VALIDATEURS - 1 and c.get("identiques") == VALIDATEURS - 1 \
                        and c.get("differentes") == 0 and not c.get("erreurs")
                if not good:
                    failures.append(f"{who}associations « {name} » non conformes")
                    break
            if name == "rotation-avant" and len(found) != 1:
                failures.append(f"{who}rotation attestée {len(found)} fois")
        elif kind == "attente":
            if v.get("secondes") is not None and not (nombre(v.get("secondes")) and v["secondes"] >= 0
                                                      and nombre(v.get("attendus")) and v["attendus"] >= 1
                                                      and nombre(v.get("pairs")) and v["pairs"] >= v["attendus"]):
                failures.append(f"{where}{who}« {name} » dit confirmé avec {v.get('pairs')} pair(s) pour "
                                f"{v.get('attendus')} attendu(s) en {v.get('secondes')} s")
            if v.get("secondes") is None:
                failures.append(f"{where}{who}« {name} » : jamais confirmé")
            elif v.get("chronometre") and v["secondes"] > RETOUR_MAX:
                failures.append(f"{where}{who}« {name} » en {v['secondes']} s, au-delà de {RETOUR_MAX} s")
            if name.startswith("retour") and not v.get("chronometre"):
                failures.append(f"{where}{who}« {name} » n'est pas chronométré depuis l'arrêt")
        elif kind == "isolement":
            if any(f["isolement"].get("tenu") is False for f in found):
                failures.append(f"{where}{who}« {name} » : le nœud a été admis")
            elif v.get("tenu") is not True:
                missing.append(f"{where}{who}« {name} » : observation incomplète")
            else:
                held, count, wanted = v.get("secondes"), v.get("releves"), start.get("tenir")
                if not nombre(wanted) or not nombre(held) or not nombre(count) or held < wanted or count < held:
                    failures.append(f"{where}{who}« {name} » dit tenu, mais {count} relevé(s) sur {held} s "
                                    f"(exigé : {start.get('tenir')} s, au moins un relevé par seconde)")
        elif kind == "journal":
            if not v.get("vu"):
                missing.append(f"{where}{who}refus « {name} » non écrit")
        elif kind == "mode":
            if v.get("charge") != v.get("demande"):
                failures.append(f"{who}réglage chargé {v.get('charge')}, demandé {v.get('demande')}")
        elif kind == "version":
            if not (v.get("avant") == start.get("avant") and v.get("apres") == start.get("apres")):
                failures.append(f"{where}{who}mise à jour vers une version qui n'est pas la version figée")
        elif kind == "mainnet":
            bad = [f["mainnet"] for f in found if not f["mainnet"].get("avance")]
            if bad:
                failures.append(f"{where}{who}le mainnet n'était pas ce qu'il doit être : "
                                + "; ".join(bad[0].get("defauts") or ["?"]))
            if not rehearsal and any(not f["mainnet"].get("present") for f in found):
                failures.append(f"{where}{who}aucun mainnet relevé sur un vrai serveur")
        elif kind == "mainnet_accord":
            if not v.get("ok"):
                failures.append(f"{where}mainnet incohérent entre les serveurs : " + "; ".join(v.get("problemes", [])))
        elif kind in ("filtrage", "limites"):
            if v.get("verifie") is False:
                if not rehearsal:
                    missing.append(f"{who}{kind} non vérifié")
            elif not v.get("ok"):
                failures.append(f"{who}{kind} non conforme")
        elif kind == "nettoye":
            if v.get("reste") or not v.get("etat_initial"):
                failures.append(f"{who}le nettoyage n'a pas rendu l'état d'avant : {v.get('reste')}")
            if v.get("alarmes"):
                failures.append(f"{who}alarme du gardien : " + " | ".join(v["alarmes"])[:300])
            m = v.get("mainnet")
            if not isinstance(m, dict):
                missing.append(f"{who}mainnet non revérifié après le nettoyage")
            elif not m.get("ok") or (not rehearsal and not m.get("present")):
                failures.append(f"{who}ALERTE : après le nettoyage, le mainnet n'est pas ce qu'il doit être : "
                                + "; ".join(m.get("defauts") or ["non relevé"]))
    back = [r["version"] for r in lines if "version" in r and r.get("phase") == "4e" and r.get("serveur") == names[4]]
    if [(v.get("avant"), v.get("apres")) for v in back] != [(start.get("apres"), start.get("avant")),
                                                          (start.get("avant"), start.get("apres"))]:
        missing.append("phase 4e : le retour à la version d'avant puis à la version essayée n'est pas attesté")
    for phase in ("4b", "4c"):
        saved = [r["sauvegarde"] for r in lines if "sauvegarde" in r and r.get("phase") == phase]
        given = [r["reprise"] for r in lines if "reprise" in r and r.get("phase") == phase]
        if saved and given and not all(g.get("signe_jusqu_a") == saved[-1].get("signe_jusqu_a")
                                       and g.get("hauteur", 0) > saved[-1].get("signe_jusqu_a", 10 ** 18) for g in given):
            failures.append(f"phase {phase} : clé rendue sans dépasser la dernière hauteur signée de la sauvegarde")
        for g in given:
            wrong = reprise_incoherente(g)
            if wrong:
                failures.append(f"phase {phase} : clé rendue mais {wrong}")
    # the five mainnet validators after the clean-up (phase "final", read at the same moment and
    # compared by the plan's entries above): any failure there is an alert
    if any("phase final" in f or "ALERTE" in f for f in failures):
        failures.insert(0, "ALERTE MAINNET : après le nettoyage, un validateur du mainnet n'est pas ce qu'il doit être, "
                           "ou les cinq ne sont pas d'accord entre eux : à regarder tout de suite")
    for r in lines:
        if "attente" in r and r["attente"].get("chronometre") and r["attente"].get("secondes") is not None:
            stops = []
            for s in lines:
                if s is r:
                    break
                if s.get("serveur") != r["serveur"]:
                    continue
                if "attente" in s and s["attente"].get("chronometre"):
                    stops = []
                elif "arret" in s:
                    stops.append(s)
            if not stops:
                failures.append(f"{r['serveur']} : « {r['attente']['nom']} » sans arrêt noté avant")
                continue
            span = r["quand"] - stops[0]["arret"]["debut"]
            if span > RETOUR_MAX or abs(span - r["attente"]["secondes"]) > 3.0:
                failures.append(f"{r['serveur']} : « {r['attente']['nom']} » annonce {r['attente']['secondes']} s, il s'est "
                                f"passé {span:.1f} s depuis le premier arrêt")
        if "etat" in r and r["etat"].get("alarme"):
            failures.append(f"{r['serveur']} : gardien : {r['etat']['alarme']}")
        if "accord" in r and not r["accord"].get("ok"):
            failures.append(f"accord « {r['accord'].get('nom')} » : " + "; ".join(r["accord"].get("problemes", []))[:300])
    measures = [r for r in lines if "mesure" in r]
    for name in names:
        refs = [m["mesure"] for m in measures if m["serveur"] == name and m["mesure"]["nom"] in ("reference-1", "reference-2")
                and m["mesure"].get("complete") and not mesure_incoherente(m["mesure"], start.get("blocs"))]
        if sorted(m["nom"] for m in refs) != ["reference-1", "reference-2"]:
            continue
        p95 = max(m["arrivee_p95_ms"] for m in refs)
        rounds = max(m["tours_manques"] for m in refs)
        memory = max(m["memoire_max_mo"] for m in refs)
        for m in (x["mesure"] for x in measures if x["serveur"] == name and x["mesure"]["nom"] in ("apres-mise-a-jour-learn",
                                                                                                    "pinned")):
            if not m.get("complete") or mesure_incoherente(m, start.get("blocs")):
                continue                           # already counted as a failure above
            if m["arrivee_p95_ms"] > 1.25 * p95 + 250:
                failures.append(f"{name}, « {m['nom']} » : p95 {m['arrivee_p95_ms']} ms > seuil {int(1.25 * p95 + 250)} ms")
            if m["tours_manques"] > rounds + 2:
                failures.append(f"{name}, « {m['nom']} » : {m['tours_manques']} tours manqués > seuil {rounds + 2}")
            if m["memoire_max_mo"] > memory + 64:
                failures.append(f"{name}, « {m['nom']} » : mémoire {m['memoire_max_mo']} Mo > seuil {round(memory + 64, 1)} Mo")
    stops = [(r["serveur"], r["arret"]["debut"] - 1.0, r["arret"]["fin"] + 2.5) for r in lines if "arret" in r]
    others = []
    finals = {r["serveur"]: r["fautes"] for r in lines if "fautes" in r and r.get("phase") == "6"}
    for name in names:
        f = finals.get(name) or {}
        if f.get("nombre", 0) != len(f.get("liste", [])):
            failures.append(f"{name} : la liste des fautes est incomplète")
        for when, weight, ip, reason in f.get("liste", []):
            if not (reason == "poignée de main ratée" and any(lo <= when <= hi and server != name and ips.get(server) == ip
                                                             for server, lo, hi in stops)):
                others.append(f"{name} : « {reason} » de {ip} à {time.strftime('%H:%M:%S', time.gmtime(when))} UTC")
    if others:
        failures.append(f"{len(others)} faute(s) inexpliquée(s)")
    failures = list(dict.fromkeys(failures))
    if failures:
        return "ÉCHEC", failures + missing, others, lines
    if missing:
        return "INCOMPLET", missing, others, lines
    return "RÉUSSI", [], others, lines


def rapport(all_lines):
    result, reasons, others, lines = verdict(all_lines)
    rehearsal = any(r.get("repetition") for r in lines)
    out = ["# Essai multisite REGAM 0.9.5 : résultats", ""]
    if rehearsal:
        out += ["**RÉPÉTITION sur une seule machine, sans systemd, sans pare-feu, mainnet simulé : ne vaut pas pour les "
                "vrais serveurs.**", ""]
    out += [f"**Verdict de l'essai : {result}**", ""]
    out += [f"- {r}" for r in reasons] + ([""] if reasons else [])
    start = next((r["debut"] for r in lines if "debut" in r), None)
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
            "manqués : somme des commit_round des blocs mesurés.", "",
            "| Mesure | Serveur | Blocs | Attentes | Médiane | p95 | p99 | max | Tours manqués | Calcul | Mémoire au plus haut | Complète |",
            "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |"]
    for r in lines:
        if "mesure" in r:
            m = r["mesure"]
            out.append(f"| {m['nom']} | {r['serveur']} | {m.get('blocs_comptes', m['blocs'])} | {m.get('attentes', '—')} | "
                       f"{m.get('arrivee_mediane_ms', '—')} | {m.get('arrivee_p95_ms', '—')} | {m.get('arrivee_p99_ms', '—')} | "
                       f"{m.get('arrivee_max_ms', '—')} | {m['tours_manques']} | {m.get('calcul_pct', '—')} % | "
                       f"{m.get('memoire_max_mo', '—')} Mo | {'oui' if m['complete'] else 'NON'} |")
    out += ["", "## Retours de serveurs (du premier arrêt du nœud à la confirmation du retour stable)", "",
            "| Phase | Moment | Serveur | Secondes |", "| --- | --- | --- | --- |"]
    for r in lines:
        if "attente" in r:
            out.append(f"| {r.get('phase')} | {r['attente']['nom']} | {r['serveur']} | {r['attente'].get('secondes')} |")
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
            i = r["isolement"]
            out.append(f"- {i['nom']} ({r['serveur']}) : " + ("aucun pair, observation continue" if i.get("tenu") is True
                                                               else "ADMIS par un pair" if i.get("tenu") is False
                                                               else "observation incomplète"))
        if "journal" in r:
            out.append(f"- phase {r['phase']}, {r['serveur']} a écrit « {r['journal']['motif']} » : "
                       f"{'oui' if r['journal']['vu'] else 'NON'}")
        if "reprise" in r:
            p = r["reprise"]
            out.append(f"- phase {r['phase']}, {r['serveur']} : clé de validateur rendue à la hauteur {p['hauteur']} "
                       f"(dernière hauteur signée avant la sauvegarde : {p['signe_jusqu_a']} ; même bloc "
                       f"{p.get('bloc_commun')} que les quatre autres ; {p.get('blocs_sans_sa_signature')} blocs sans sa signature)")
    out += ["", "## Fautes inexpliquées", ""] + ([f"- {o}" for o in others] or ["Aucune."])
    out += ["", "## Le mainnet pendant l'essai", "", "| Phase | Serveur | Ce qu'il doit être, et suit sa chaîne |",
            "| --- | --- | --- |"]
    for r in lines:
        if "mainnet" in r:
            m = r["mainnet"]
            out.append(f"| {r['phase']} | {r['serveur']} | " + ("oui" if m.get("avance") else
                                                                 "NON : " + "; ".join(m.get("defauts", []))) + " |")
    out += ["", "## Nettoyage", ""]
    for r in lines:
        if "nettoye" in r:
            n = r["nettoye"]
            out.append(f"- {r['serveur']} : " + ("état d'avant l'essai retrouvé" if n["etat_initial"] and not n["reste"]
                                                 else f"RESTE : {n['reste']}")
                       + (f" ; ALARMES : {n['alarmes']}" if n.get("alarmes") else ""))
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

def processus_de_l_essai():
    """Every process of the trial on this machine: its node, its watchdog, any action of
    its installed tool still running (this clean-up itself excepted)."""
    procs = set()
    for pattern in (f"lanceur_fautes.py {NOEUD}", f"{OUTIL}/deploy/essai_multisite.py"):
        procs |= {int(p) for p in lance(["pgrep", "-f", pattern], check=False).stdout.split()}
    procs.discard(os.getpid())
    procs.discard(os.getppid())
    return sorted(procs)


def controle_mainnet_final():
    """After the clean-up: the mainnet validator of this server read again, all of it (its
    service, role, network, genesis, peers) and its progress, with its recent blocks for the
    comparison of the five in the verdict."""
    seen, ok, wrong = mainnet_avance()
    if not seen["present"]:
        dit(f"  mainnet : pas de validateur du mainnet attendu ici (répétition sans mainnet)")
        return {"present": False, "ok": True, "defauts": []}
    if seen.get("hauteur"):
        seen["recents"] = mainnet_recents(seen["hauteur"])
    dit(f"  mainnet après le nettoyage : " + ("ce qu'il doit être, hauteur " + str(seen["hauteur"]) if ok
                                              else "ALERTE : " + "; ".join(wrong)))
    return dict(seen, ok=ok, defauts=wrong)


def alarmes_gardees():
    """Every alarm of the watchdog, kept for the verdict before anything is removed."""
    out = []
    if os.path.exists(ALARME):
        out += [line for line in open(ALARME).read().splitlines() if line.strip()]
    try:
        out += [line.strip() for line in open(JOURNAL_GARDIEN, errors="replace") if "GARDIEN :" in line]
    except OSError:
        pass
    return list(dict.fromkeys(out))


def a_nettoyer(a):
    """Remove what the inventory says the trial created: only for THIS attempt (the one of
    the inventory), on THIS machine, and only what is proven to be its own (the mark of the
    attempt in a folder, a unit, the firewall table), in reverse order; then check the
    server is back to the state found before the install. Fails if not, and then the
    inventory stays."""
    garde_fous(alarme=False, gardien=False, tentative=False)
    inv = inventaire()
    if inv is None:
        left = [p for p in (CODE, DONNEES) if os.path.lexists(p)]
        if left:
            echec("pas d'inventaire de l'essai, mais " + ", ".join(left) + " existe : rien n'est enlevé, à regarder à la main")
        dit(f"{nom_serveur()} : pas d'essai installé ici")
        main = controle_mainnet_final()
        resultat(nettoye=dict(enleve=[], reste=[], etat_initial=True, alarmes=[], mainnet=main))
        if not main["ok"]:
            echec("ALERTE MAINNET après le nettoyage : " + "; ".join(main["defauts"]))
        return
    if inventaire_valide() is None:
        echec("l'inventaire est abîmé ou n'est pas celui de cette machine : rien n'est enlevé")
    if not TENTATIVE or inv["tentative"] != TENTATIVE:
        echec(f"l'essai installé ici est la tentative {inv['tentative']}, pas {TENTATIVE or '(aucune)'} : rien n'est enlevé")
    with Verrou():
        alarms = alarmes_gardees()
        removed, refused = [], []
        units = {}
        for item in inv["crees"]:
            if item["genre"] == "unite":
                path = f"/etc/systemd/system/{item['nom']}.service"
                units[item["nom"]] = os.path.exists(path) and f"{MARQUE} {TENTATIVE}" in open(path).read()
        for pid in processus_de_l_essai():                # waits and measures left behind by a stopped attempt
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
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
            for name in (SERVICE_GARDIEN, SERVICE):
                if units.get(name):
                    lance(["systemctl", "stop", name], check=False)
                elif name in units:
                    refused.append(f"service {name} (pas la marque de cette tentative : pas arrêté)")
        alarms = list(dict.fromkeys(alarms + alarmes_gardees()))
        for item in reversed(inv["crees"]):
            kind, name = item["genre"], item["nom"]
            if kind == "dossier":
                if not os.path.lexists(name):
                    continue
                if a_nous_appartient(name, TENTATIVE):
                    shutil.rmtree(name)
                    removed.append(name)
                else:
                    refused.append(f"{name} (pas la marque de cette tentative : laissé en place)")
            elif kind == "unite":
                path = f"/etc/systemd/system/{name}.service"
                if not os.path.exists(path):
                    continue
                if units.get(name):
                    os.remove(path)
                    lance(["systemctl", "reset-failed", name], check=False)
                    removed.append(path)
                else:
                    refused.append(f"{path} (pas la marque de cette tentative : laissé en place)")
            elif kind == "nft":
                table = table_nft()
                if table is None:
                    continue
                if f"{MARQUE} {TENTATIVE}" in table:
                    lance(["nft", "delete", "table", "inet", TABLE_NFT], check=False)
                    removed.append(f"table nftables {TABLE_NFT}")
                else:
                    refused.append(f"table nftables {TABLE_NFT} (pas la marque de cette tentative)")
            elif kind == "ufw":
                lance(["ufw", "delete", "allow", "from", name, "to", "any", "port", str(PORT), "proto", "tcp"], check=False)
                removed.append(f"règle ufw {name} -> {PORT}/tcp")
            elif kind == "utilisateur":
                if lance(["id", name], check=False).returncode == 0:
                    lance(["userdel", name], check=False)
                    removed.append(f"utilisateur {name}")
        if not SANS_SYSTEMD:
            lance(["systemctl", "daemon-reload"], check=False)
        now, before = etat_systeme(), inv["avant_installation"]
        left = list(refused)
        for key in ("unites", "utilisateur", "ufw", "nft", "ports_libres", "dossiers"):
            if now.get(key) != before.get(key):
                left.append(f"{key} : avant {before.get(key)}, maintenant {now.get(key)}")
        time.sleep(0.3)
        left += [f"processus {p} de l'essai" for p in processus_de_l_essai()]
        if not left:
            os.remove(INVENTAIRE)
        else:
            inv["alarmes"] = alarms
            ecrit_json(INVENTAIRE, inv, mode=0o600)
    dit(f"{nom_serveur()} : essai enlevé ({', '.join(removed) or 'rien à enlever'})")
    for line in alarms:
        dit(f"  ALARME GARDÉE POUR LE VERDICT : {line}")
    main = controle_mainnet_final()
    resultat(nettoye=dict(enleve=removed, reste=left, etat_initial=not left, alarmes=alarms, mainnet=main))
    problems = []
    if left:
        problems.append("le serveur n'est pas revenu à son état d'avant l'essai (l'inventaire est gardé) : " + " ; ".join(left))
    if not main["ok"]:
        problems.append("ALERTE MAINNET après le nettoyage : " + "; ".join(main["defauts"]))
    if problems:
        echec(" ; ".join(problems))
    dit(f"{nom_serveur()} : vérifié, le serveur est revenu à son état d'avant l'essai, et son validateur du mainnet "
        "est ce qu'il doit être et suit sa chaîne")


def main():
    p = argparse.ArgumentParser(description="essai multisite REGAM : outil d'un serveur")
    sub = p.add_subparsers(dest="action", required=True)

    def action(name, fn, *args):
        s = sub.add_parser(name)
        s.set_defaults(fn=fn)
        for flags, kw in args:
            s.add_argument(*flags, **kw)
    nom = (("--nom",), dict(default=""))
    action("releve", a_releve, (("--adresse",), dict(default="")))
    action("identite", a_identite)
    action("installer", a_installer, (("--depot",), dict(required=True)), (("--outil",), dict(required=True)),
           (("--avant",), dict(required=True)), (("--apres",), dict(required=True)),
           (("--adresse",), dict(default="")), (("--sources",), dict(required=True)))
    action("empreinte-pilote", a_empreinte_pilote)
    action("battement", a_battement)
    action("gardien-demarrer", a_gardien_demarrer)
    action("gardien", a_gardien)
    action("joindre", a_joindre, (("--adresses",), dict(required=True)), (("--moi",), dict(default="")))
    action("limites", a_limites)
    action("creer", a_creer, (("--adresses",), dict(required=True)), (("--epoque",), dict(type=int, default=150)),
           (("--bloc-ms",), dict(type=int, default=0)))
    action("emballer", a_emballer, (("numero",), dict(type=int)))
    action("recevoir", a_recevoir)
    action("oublier-creation", a_oublier_creation)
    action("demarrer", a_demarrer)
    action("arreter", a_arreter)
    action("tuer", a_tuer)
    action("version", a_version, (("commit",), {}))
    action("etat", a_etat, (("--pour",), dict(default="")))
    action("hauteur", a_hauteur)
    action("bloc", a_bloc, (("--hauteur",), dict(type=int, required=True)))
    action("attendre", a_attendre, nom, (("--pairs",), dict(type=int, default=VALIDATEURS - 1)),
           (("--isole",), dict(action="store_true")), (("--tenir",), dict(type=float, default=20)),
           (("--delai",), dict(type=float, default=RETOUR_MAX + 60)), (("--hauteur-min",), dict(type=int, default=0)))
    action("comparer", a_comparer, nom, (("--serveurs",), dict(type=int, default=VALIDATEURS)),
           (("--comite",), dict(required=True)), (("--ecart",), dict(type=int, default=15)),
           (("--participation",), dict(action="store_true")))
    action("mainnet", a_mainnet)
    action("comparer-mainnet", a_comparer_mainnet, (("--serveurs",), dict(type=int, default=VALIDATEURS)),
           (("--fichier",), dict(default=None)))
    action("controle-mainnet", a_controle_mainnet)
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
    action("reprendre-signature", a_reprendre_signature, (("--hauteur-min",), dict(type=int, default=0)),
           (("--delai",), dict(type=float, default=120)),
           (("--bloc",), dict(action="append", default=[])))
    action("seuil-reprise", a_seuil_reprise)
    action("remettre-cle-pq", a_remettre_cle_pq)
    action("rapport", a_rapport, (("--fichier",), dict(required=True)))
    action("nettoyer", a_nettoyer)
    a = p.parse_args()
    a.fn(a)


if __name__ == "__main__":
    main()
