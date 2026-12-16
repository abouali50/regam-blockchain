#!/usr/bin/env python3
"""REGAM Blockchain - essai multisite : l'outil lancé SUR chaque serveur.

Personne ne tape ces commandes à la main : c'est deploy/essai-multisite.sh, lancé depuis
l'ordinateur de l'opérateur, qui les envoie aux serveurs, dans l'ordre. Le plan de
l'essai, ce qu'il mesure et ce qui l'arrête sont dans docs/ESSAI-MULTISITE.md.

L'essai installe sur chaque serveur un nœud d'un RÉSEAU D'ESSAI (une autre genèse, un
autre numéro de réseau, des clés créées pour l'essai), À CÔTÉ du validateur du mainnet,
sans y toucher :

                    essai                         mainnet (jamais modifié)
    code            /opt/regam-essai              /opt/regam
    données         /var/lib/regam-essai          /var/lib/regam, /var/lib/regam-validator
    services        regam-essai, regam-essai-temoin   regam-validator, regam-node@N
    ports           28600, 28601 (témoin : 28610, 28611)   26600 à 26607
    utilisateur     regam-essai                   regam

Le nœud d'essai tourne avec les mêmes isolements qu'un validateur et passe après lui :
un demi-cœur au plus, 768 Mo au plus, priorité basse (CPUWeight=20, Nice=10). Il n'est
pas relancé tout seul et ne démarre pas avec le serveur. Du mainnet, cet outil ne fait
que LIRE : le service tourne-t-il, quelle version, la hauteur avance-t-elle.

Python 3.10 ou plus, sans autre dépendance que le code du dépôt.

Auteur : Aziz Mernissi
"""
import argparse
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

RACINE = os.environ.get("ESSAI_RACINE", "")                 # tests only: another root for every path
SANS_SYSTEMD = os.environ.get("ESSAI_SANS_SYSTEMD") == "1"  # tests only: plain processes
PORT = int(os.environ.get("ESSAI_PORT", "28600"))
CODE = RACINE + "/opt/regam-essai"
DONNEES = RACINE + "/var/lib/regam-essai"
DEPOT, VERSION, OUTIL = CODE + "/depot", CODE + "/code", CODE + "/outil"
NOEUD, TEMOIN, CREATION = DONNEES + "/noeud", DONNEES + "/temoin", DONNEES + "/creation"
SAUVEGARDE = DONNEES + "/sauvegarde.tar"
UTILISATEUR = "regam-essai"
SERVICES = {"noeud": "regam-essai", "temoin": "regam-essai-temoin"}
DOSSIERS = {"noeud": NOEUD, "temoin": TEMOIN}
VALIDATEURS = 5
MAINNET_CODE = "/opt/regam"
# On a real server, a mainnet validator is ALWAYS expected beside the trial: its absence is
# an alarm, never "nothing to watch". In a rehearsal (ESSAI_RACINE), only if a stand-in is given.
MAINNET_RPC = int(os.environ.get("ESSAI_MAINNET_RPC") or 26601)
MAINNET_ATTENDU = not RACINE or bool(os.environ.get("ESSAI_MAINNET_RPC"))
# The watchdog (action "gardien"), one per server, running for as long as the trial is
# installed. It stops the trial nodes of its server, alone, as soon as one of these is seen:
GARDIEN_PAS = float(os.environ.get("ESSAI_GARDIEN_PAS_S", "3"))              # seconds between two looks
GARDIEN_MAINNET = float(os.environ.get("ESSAI_GARDIEN_MAINNET_S", "40"))     # mainnet height still for that long
GARDIEN_SILENCE = float(os.environ.get("ESSAI_GARDIEN_SILENCE_S", "600"))    # no word from the operator's computer
GARDIEN_RESERVE = int(os.environ.get("ESSAI_GARDIEN_RESERVE_MO", "700"))     # memory left to the server, in MB
MEMOIRE_MIN = 1500          # MB available before the install: the trial takes at most 512 + 256
BATTEMENT, ALARME, INVENTAIRE = DONNEES + "/battement", DONNEES + "/alarme.txt", DONNEES + "/inventaire.json"
SERVICE_GARDIEN = "regam-essai-gardien"
# Nothing of the trial may ever be one of these.
INTERDITS = ("/opt/regam", "/var/lib/regam", "/var/lib/regam-validator", "/opt/regam-rsvm",
             "/var/lib/regam-rsvm", "/var/lib/regam-rsvm-public", "/var/lib/regam-rsvm-rust")
PORTS_PRIS = set(range(26600, 26608)) | set(range(27600, 27622))
# What a validator's backup must hold. sign_state.json (and .block) is what keeps it from
# signing twice at a height it already signed: a node restored without it could.
CLES = ("key.json", "node_key.json", "node_pq_key.json", "pq_pins.json", "config.json", "genesis.json",
        "sign_state.json", "sign_state.json.block")
MOTIFS = {      # what a node writes in its log, by the name the orchestrator uses
    "autre-cle": "refusé : il prouve une autre clé post-quantique",
    "sans-preuve": "refusé : il ne prouve plus la clé post-quantique",
    "attention-autre-cle": "ATTENTION : il prouve une autre clé post-quantique",
}

UNITE = """[Unit]
Description=REGAM Blockchain - ESSAI multisite ({role}) - reseau d'essai, PAS le mainnet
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

# Les isolements d'un validateur (deploy/regam-validator.service), et il passe apres lui.
NoNewPrivileges=yes
ProtectSystem=strict
ReadWritePaths={home}
ProtectHome=yes
PrivateTmp=yes
PrivateDevices=yes
ProtectKernelTunables=yes
ProtectControlGroups=yes
RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX
MemoryMax={memoire}
CPUQuota=50%
CPUWeight=20
IOWeight=20
Nice=10
TasksMax=128
"""

UNITE_GARDIEN = """[Unit]
Description=REGAM Blockchain - ESSAI multisite, gardien : arrete l'essai si le mainnet ne suit plus
After=network-online.target

[Service]
ExecStart=/usr/bin/env python3 {outil}/deploy/essai_multisite.py gardien
Restart=on-failure
RestartSec=2
Environment=PYTHONUNBUFFERED=1
Environment=PYTHONDONTWRITEBYTECODE=1
Nice=-5
MemoryMax=96M
"""
MEMOIRES = {"noeud": "512M", "temoin": "256M"}


def dit(*parts):
    print(*parts, flush=True)


def resultat(**fields):
    """One line the report is built from (deploy/essai-multisite.sh keeps every line)."""
    dit("RESULTAT " + json.dumps(dict(fields, serveur=nom_serveur(), quand=round(time.time(), 3)),
                                 ensure_ascii=False, sort_keys=True))


def echec(message):
    print(f"ERREUR ({nom_serveur()}) : {message}", file=sys.stderr, flush=True)
    sys.exit(1)


def nom_serveur():
    return os.environ.get("ESSAI_NOM") or socket.gethostname()


def lance(command, check=True, **kw):
    done = subprocess.run(command, capture_output=True, text=True, **kw)
    if check and done.returncode != 0:
        echec(f"{' '.join(map(str, command))} : {(done.stderr or done.stdout).strip()[-600:]}")
    return done


def garde_fous(alarme=True):
    if alarme and os.path.exists(ALARME):
        echec("LE GARDIEN A ARRÊTÉ L'ESSAI sur ce serveur : " + open(ALARME).read().strip())
    if os.path.isdir(DONNEES):
        try:
            os.utime(BATTEMENT, None) if os.path.exists(BATTEMENT) else open(BATTEMENT, "w").close()
        except OSError:
            pass
    for path in (CODE, DONNEES):
        if path[len(RACINE):] in INTERDITS or not path[len(RACINE):].endswith("regam-essai"):
            echec(f"{path} n'est pas un dossier de l'essai")
    if not RACINE and ({PORT, PORT + 1, PORT + 10, PORT + 11} & PORTS_PRIS):
        echec(f"le port {PORT} est réservé au mainnet ou au testnet RSVM")
    if not RACINE and hasattr(os, "geteuid") and os.geteuid() != 0:
        echec("à lancer en root (ou avec sudo)")


def rpc(port, path, timeout=4):
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=timeout) as answer:
            return json.loads(answer.read())
    except (OSError, ValueError):
        return None


def joignable(address, timeout=4):
    """Can this server open a connection to `host:port`? "ouvert": something answers there;
    "ferme": the port is reached and nothing listens (yet); "filtre": no answer at all,
    as behind a firewall."""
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


def port_de(role):
    return PORT if role == "noeud" else PORT + 10


def journal_de(role):
    return f"{DONNEES}/journal-{role}.txt"


# ---------------------------------------------------------------- the two services

def _pidfile(role):
    return f"{DONNEES}/{role}.pid"


def _pid(role):
    if SANS_SYSTEMD:
        try:
            pid = int(open(_pidfile(role)).read())
            os.kill(pid, 0)
            with open(f"/proc/{pid}/stat") as f:          # a zombie is not a running node
                return None if f.read().rsplit(")", 1)[1].split()[0] == "Z" else pid
        except (OSError, ValueError):
            return None
    out = lance(["systemctl", "show", SERVICES[role], "-p", "MainPID", "--value"], check=False).stdout.strip()
    return int(out) if out.isdigit() and int(out) > 0 else None


def actif(role):
    if SANS_SYSTEMD:
        return _pid(role) is not None
    return lance(["systemctl", "is-active", "--quiet", SERVICES[role]], check=False).returncode == 0


def demarre(role):
    gardien_demarre()
    if actif(role):
        return
    if not os.path.exists(DOSSIERS[role] + "/config.json"):
        echec(f"ce serveur n'a pas encore reçu son nœud d'essai ({DOSSIERS[role]})")
    if SANS_SYSTEMD:
        with open(journal_de(role), "ab") as log:
            p = subprocess.Popen([sys.executable, OUTIL + "/tests/lanceur_fautes.py", DOSSIERS[role]], cwd=VERSION,
                                 stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True,
                                 env=dict(os.environ, PYTHONPATH="", PYTHONUNBUFFERED="1", PYTHONIOENCODING="utf-8"))
        with open(_pidfile(role), "w") as f:
            f.write(str(p.pid))
    else:
        lance(["systemctl", "start", SERVICES[role]])
    for _ in range(40):
        if rpc(port_de(role) + 1, "/status") is not None:
            return
        if not actif(role):
            break
        time.sleep(0.5)
    echec(f"le nœud d'essai ({role}) ne démarre pas ; fin de son journal :\n" + fin_du_journal(role))


def arrete(role, brutal=False):
    pid, begun = _pid(role), time.time()
    if pid is not None:
        _arrete(role, pid, brutal)
        resultat(arret=dict(role=role, brutal=brutal, debut=round(begun, 3), fin=round(time.time(), 3)))
    if actif(role):
        echec(f"le nœud d'essai ({role}) ne s'arrête pas")


def _arrete(role, pid, brutal):
    if SANS_SYSTEMD:
        if pid is not None:
            os.kill(pid, signal.SIGKILL if brutal else signal.SIGTERM)
            for _ in range(100):
                if _pid(role) is None:
                    break
                time.sleep(0.2)
            try:
                os.waitpid(pid, os.WNOHANG)
            except OSError:
                pass
    elif brutal:
        lance(["systemctl", "kill", "--signal=KILL", SERVICES[role]], check=False)
        lance(["systemctl", "stop", SERVICES[role]], check=False)
        lance(["systemctl", "reset-failed", SERVICES[role]], check=False)
    else:
        lance(["systemctl", "stop", SERVICES[role]], check=False)


def gardien_actif():
    if SANS_SYSTEMD:
        try:
            pid = int(open(DONNEES + "/gardien.pid").read())
            with open(f"/proc/{pid}/stat") as f:
                return f.read().rsplit(")", 1)[1].split()[0] != "Z"
        except (OSError, ValueError):
            return False
    return lance(["systemctl", "is-active", "--quiet", SERVICE_GARDIEN], check=False).returncode == 0


def gardien_demarre():
    """The watchdog runs before any trial node does, and for as long as the trial is here."""
    if gardien_actif():
        return
    if SANS_SYSTEMD:
        with open(DONNEES + "/journal-gardien.txt", "ab") as log:
            p = subprocess.Popen([sys.executable, os.path.abspath(__file__), "gardien"], stdout=log, stderr=subprocess.STDOUT,
                                 stdin=subprocess.DEVNULL, start_new_session=True, env=dict(os.environ, PYTHONUNBUFFERED="1"))
        with open(DONNEES + "/gardien.pid", "w") as f:
            f.write(str(p.pid))
    else:
        lance(["systemctl", "start", SERVICE_GARDIEN])
    for _ in range(20):
        if gardien_actif():
            return
        time.sleep(0.25)
    echec("le gardien de l'essai ne démarre pas : aucun nœud d'essai ne démarre sans lui")


def memoire_libre_mo():
    with open("/proc/meminfo") as f:
        return next(int(line.split()[1]) for line in f if line.startswith("MemAvailable")) // 1024


def gardien_regarde(memo, now=None):
    """One look of the watchdog. `memo` keeps, between looks, the last mainnet height and
    since when it has not moved. Returns why the trial must stop, or None."""
    now = time.monotonic() if now is None else now
    if MAINNET_ATTENDU:
        status = rpc(MAINNET_RPC, "/status", timeout=3)
        height = status.get("height") if status else None
        if height is not None and height != memo.get("hauteur"):
            memo["hauteur"], memo["depuis"] = height, now
        memo.setdefault("depuis", now)
        if now - memo["depuis"] >= GARDIEN_MAINNET:
            seen = "ne répond plus" if height is None else f"reste à la hauteur {height}"
            return f"le validateur du mainnet de ce serveur {seen} depuis {int(now - memo['depuis'])} s"
    try:
        silent = time.time() - os.path.getmtime(BATTEMENT)
    except OSError:
        silent = 0.0
    if silent >= GARDIEN_SILENCE:
        return f"aucune commande de l'ordinateur de l'opérateur depuis {int(silent)} s (connexion perdue ?)"
    free = memoire_libre_mo()
    if free < GARDIEN_RESERVE:
        return f"mémoire libre du serveur : {free} Mo, sous la réserve de {GARDIEN_RESERVE} Mo"
    return None


def gardien_arrete_tout(why):
    with open(ALARME, "w") as f:
        f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S UTC', time.gmtime())} : {why}\n")
    for role in SERVICES:
        pid = _pid(role)
        if pid is not None:
            _arrete(role, pid, brutal=True)
    dit(f"{nom_serveur()} : GARDIEN : {why}. Nœuds d'essai arrêtés.")


def a_gardien(a):
    """Runs on its own, as root, for as long as the trial is installed (service
    regam-essai-gardien). Stops the trial nodes of this server, alone, without waiting for
    the operator's computer, if the mainnet validator of this server stops following its
    chain, if the operator's computer has been silent too long, or if memory runs short.
    The mainnet validator itself is never touched."""
    memo = {}
    dit(f"{nom_serveur()} : gardien en marche (mainnet {'surveillé' if MAINNET_ATTENDU else 'absent'}, "
        f"immobile au plus {GARDIEN_MAINNET:g} s, silence au plus {GARDIEN_SILENCE:g} s, réserve {GARDIEN_RESERVE} Mo)")
    while os.path.isdir(DONNEES) and not os.path.exists(ALARME):
        why = gardien_regarde(memo)
        if why:
            gardien_arrete_tout(why)
            return
        time.sleep(GARDIEN_PAS)


def usage(role):
    """(seconds of computing since the service started, bytes of memory now, peak or None)."""
    pid = _pid(role)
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
    shown = lance(["systemctl", "show", SERVICES[role], "-p", "CPUUsageNSec", "-p", "MemoryCurrent", "-p", "MemoryPeak"],
                  check=False).stdout
    values = dict(line.split("=", 1) for line in shown.splitlines() if "=" in line)

    def number(key):
        return int(values[key]) if values.get(key, "").isdigit() else None
    cpu = number("CPUUsageNSec")
    return (cpu / 1e9 if cpu is not None else 0.0), number("MemoryCurrent"), number("MemoryPeak")


def fin_du_journal(role, lines=15):
    try:
        with open(journal_de(role), "rb") as f:
            f.seek(max(0, os.path.getsize(journal_de(role)) - 4000))
            return "\n".join(f.read().decode("utf-8", "replace").splitlines()[-lines:])
    except OSError:
        return "(pas de journal)"


def journal_depuis(role, offset):
    try:
        with open(journal_de(role), "rb") as f:
            f.seek(offset)
            return f.read().decode("utf-8", "replace")
    except OSError:
        return ""


def taille_journal(role="noeud"):
    try:
        return os.path.getsize(journal_de(role))
    except OSError:
        return 0


def fautes(role="noeud"):
    """Every fault the node counted against a peer: (time, weight, address, reason)."""
    try:
        lines = open(DOSSIERS[role] + "/fautes.txt").read().splitlines()
    except OSError:
        return []
    out = []
    for line in lines:
        parts = line.split(" ", 3)
        if len(parts) == 4:
            out.append([float(parts[0]), float(parts[1]), parts[2], parts[3]])
    return out


def a_nous(path):
    """The node's files belong to the user of the service, as on a real validator."""
    if RACINE or SANS_SYSTEMD:
        return
    lance(["chown", "-R", f"{UTILISATEUR}:{UTILISATEUR}", path])


# ---------------------------------------------------------------- the mainnet: read only

def mainnet():
    """What this tool may know of the mainnet validator of this server. Nothing is written.
    "present" says whether one is EXPECTED here: on a real server always, even when it no
    longer answers (that is precisely what must be seen)."""
    if not MAINNET_ATTENDU:
        return {"present": False}
    status = rpc(MAINNET_RPC, "/status") or {}
    if SANS_SYSTEMD:                                    # rehearsal: a stand-in answers on MAINNET_RPC
        services = ["simulé"] if status else []
    else:
        services = [s for s in ("regam-validator", "regam-node@1", "regam-node@2")
                    if lance(["systemctl", "is-active", "--quiet", s], check=False).returncode == 0]
    commit = lance(["git", "-C", MAINNET_CODE, "rev-parse", "HEAD"], check=False).stdout.strip() if not RACINE else ""
    return {"present": True, "services": services, "commit": commit,
            "hauteur": status.get("height"), "validateurs": status.get("validators"), "pairs": status.get("peers"),
            "siege": status.get("is_validator")}


def mainnet_avance(seconds=40):
    """Is the mainnet validator of this server still following its chain? (or: there is none)"""
    first = mainnet()
    if not first["present"]:
        return first, True
    if not first["services"] or first["hauteur"] is None:
        return first, False
    limit = time.monotonic() + seconds
    while time.monotonic() < limit:
        time.sleep(2)
        now = rpc(MAINNET_RPC, "/status") or {}
        if now.get("height") is not None and now["height"] > first["hauteur"]:
            return dict(first, hauteur=now["height"]), True
    return first, False


# ---------------------------------------------------------------- actions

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
    busy = []
    for port in (PORT, PORT + 1, PORT + 10, PORT + 11):
        s = socket.socket()
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind(("0.0.0.0", port))
        except OSError:
            busy.append(port)
        finally:
            s.close()
    installed = os.path.exists(CODE) or os.path.exists(DONNEES)
    if busy and not installed:
        obstacles.append(f"ports déjà utilisés : {busy}")
    with open("/proc/meminfo") as f:
        mem = {line.split(":")[0]: int(line.split()[1]) for line in f if ":" in line}
    free_mb = mem.get("MemAvailable", 0) // 1024
    parent = os.path.dirname(DONNEES) if os.path.exists(os.path.dirname(DONNEES)) else "/"
    disk_gb = shutil.disk_usage(parent).free / 1e9
    cores, load = os.cpu_count() or 1, os.getloadavg()[0]
    if free_mb < MEMOIRE_MIN:
        obstacles.append(f"mémoire libre : {free_mb} Mo (il en faut {MEMOIRE_MIN} : l'essai en prend au plus 768, "
                         f"et le gardien en garde {GARDIEN_RESERVE} pour le reste du serveur)")
    if disk_gb < 3:
        obstacles.append(f"disque libre : {disk_gb:.1f} Go (il en faut 3)")
    if load > cores:
        remarques.append(f"serveur chargé : charge {load:.1f} pour {cores} cœur(s)")
    main = mainnet()
    if main["present"] and (not main["services"] or main["hauteur"] is None):
        obstacles.append("le validateur du mainnet ne répond pas sur ce serveur : on n'installe rien à côté "
                         "d'un validateur qui ne va pas bien")
    firewall = "inactif"
    if shutil.which("ufw") and "Status: active" in lance(["ufw", "status"], check=False).stdout:
        firewall = "ufw actif"
    address = f"{socket.gethostbyname(a.adresse) if a.adresse else '127.0.0.1'}:{PORT}"
    for other in filter(None, a.autres.split(",")):
        other = other if ":" in other else f"{socket.gethostbyname(other)}:{PORT}"
        if other != address and joignable(other) == "filtre":
            remarques.append(f"aucune réponse de {other} : si ce serveur-là a le pare-feu ufw, l'installation ouvrira le "
                             f"port ; sinon il faut ouvrir {other.rsplit(':', 1)[1]}/tcp chez son hébergeur")
    dit(f"{nom_serveur()} ({address.split(':')[0]}) : {cores} cœur(s), charge {load:.2f}, mémoire libre {free_mb} Mo, "
        f"disque libre {disk_gb:.0f} Go, Python {sys.version.split()[0]}, cryptography {crypto.stdout.strip() or '?'}, "
        f"pare-feu {firewall}")
    if main["present"]:
        dit(f"  mainnet : services {', '.join(main['services']) or 'AUCUN'} ; version installée {main['commit'][:12] or '?'} ; "
            f"hauteur {main['hauteur']} ; {main['validateurs']} validateurs ; {main['pairs']} pairs")
    dit("  essai : " + ("déjà installé" if installed else "pas installé") +
        (f" ; nœud {'en marche' if actif('noeud') else 'arrêté'}" if installed else ""))
    for line in obstacles:
        dit("  OBSTACLE : " + line)
    for line in remarques:
        dit("  remarque : " + line)
    resultat(releve=dict(adresse=address, coeurs=cores, charge=round(load, 2), memoire_libre_mo=free_mb,
                         disque_libre_go=round(disk_gb, 1), python=sys.version.split()[0], cryptography=crypto.stdout.strip(),
                         pare_feu=firewall, installe=installed, obstacles=obstacles, remarques=remarques, mainnet=main))
    dit(f"ADRESSE {address}")
    if obstacles:
        sys.exit(1)


def a_joindre(a):
    """Before the nodes start: does this server reach the trial port of each other server?
    Nothing listens yet, so an open path answers "refused" at once; a firewall on the way
    answers nothing. (Asked before the start on purpose: a node counts a connection that
    says nothing as a failed handshake, and the trial counts those.)"""
    closed = [other for other in list(filter(None, a.adresses.split(","))) + ([a.temoin] if a.temoin else [])
              if other != a.moi and joignable(other) == "filtre"]
    if closed:
        echec("aucune réponse du port d'essai de : " + ", ".join(closed) + ". Il est sans doute fermé par le pare-feu de "
              "l'hébergeur de ce serveur-là : ouvre-y ce port en TCP, lance « nettoyer », puis « installer » de nouveau")
    dit(f"{nom_serveur()} : le port d'essai des autres serveurs lui répond")


def a_installer(a):
    """The trial's own code, folders, user and services. Nothing is started."""
    garde_fous()
    for commit in (a.outil, a.avant):
        if not commit or any(c not in "0123456789abcdef" for c in commit):
            echec(f"version invalide : {commit}")
    os.makedirs(CODE, exist_ok=True)
    os.makedirs(DONNEES, exist_ok=True)
    os.chmod(DONNEES, 0o755)
    if not os.path.exists(DEPOT):
        lance(["git", "clone", "-q", "--no-checkout", a.depot, DEPOT])
    else:
        lance(["git", "-C", DEPOT, "fetch", "-q", "origin"])
    for path, commit in ((OUTIL, a.outil), (VERSION, a.avant)):
        if lance(["git", "-C", DEPOT, "cat-file", "-e", commit + "^{commit}"], check=False).returncode != 0:
            echec(f"la version {commit[:12]} n'est pas dans {a.depot}")
        if not os.path.exists(path):
            lance(["git", "-C", DEPOT, "worktree", "add", "-q", "-f", "--detach", path, commit])
        else:
            lance(["git", "-C", path, "checkout", "-q", "--detach", commit])
    lance(["chmod", "-R", "go+rX", CODE])          # the service and `regam pq` read it as another user
    # What the trial creates is written down as it is created: the clean-up removes that and
    # nothing else (a user, a unit or a firewall rule that existed before stays).
    inventory = {"utilisateur": False, "unites": [], "ufw": [], "outil": a.outil, "avant": a.avant}
    if not SANS_SYSTEMD:
        if lance(["id", UTILISATEUR], check=False).returncode != 0:
            lance(["useradd", "--system", "--no-create-home", "--home-dir", DONNEES, "--shell", "/usr/sbin/nologin",
                   UTILISATEUR])
            inventory["utilisateur"] = True
        units = {SERVICES[role]: UNITE.format(role=role, user=UTILISATEUR, code=VERSION, outil=OUTIL, home=DOSSIERS[role],
                                              journal=journal_de(role), memoire=MEMOIRES[role]) for role in SERVICES}
        units[SERVICE_GARDIEN] = UNITE_GARDIEN.format(outil=OUTIL)
        for name, text in units.items():
            path = f"/etc/systemd/system/{name}.service"
            if os.path.exists(path):
                echec(f"{path} existe déjà et n'a pas été créé par l'essai : rien n'est modifié")
            with open(path, "w") as f:
                f.write(text)
            inventory["unites"].append(name)
        lance(["systemctl", "daemon-reload"])
        status = lance(["ufw", "status"], check=False).stdout if shutil.which("ufw") else ""
        if "Status: active" in status:
            for port in (PORT, PORT + 10):
                if f"{port}/tcp" not in status:
                    lance(["ufw", "allow", f"{port}/tcp"])
                    inventory["ufw"].append(port)
    with open(INVENTAIRE, "w") as f:
        json.dump(inventory, f)
    dit(f"{nom_serveur()} : essai installé (code {CODE}, données {DONNEES}, version de départ {a.avant[:12]}), rien n'est démarré")
    resultat(installe=dict(outil=a.outil, avant=a.avant))


def a_creer(a):
    """On the first server only: the keys and the genesis of the trial network."""
    garde_fous()
    addresses = [x for x in a.adresses.split(",") if x]
    if len(addresses) != VALIDATEURS:
        echec(f"il faut {VALIDATEURS} adresses, {len(addresses)} données")
    if os.path.exists(NOEUD + "/key.json") or os.path.exists(CREATION):
        echec("un réseau d'essai existe déjà ici : lance d'abord « nettoyer »")
    command = [sys.executable, "-m", "regam", "init", "--dir", CREATION, "--validators", str(VALIDATEURS),
               "--host", "127.0.0.1", "--listen", "0.0.0.0", "--base-port", str(PORT + 100), "--epoch-blocks", str(a.epoque)]
    if a.bloc_ms:
        command += ["--block-time-ms", str(a.bloc_ms)]
    lance(command, cwd=VERSION, env=dict(os.environ, PYTHONPATH="", PYTHONDONTWRITEBYTECODE="1"))
    ids = [json.load(open(f"{CREATION}/node{i}/node_key.json"))["public_key"] for i in range(1, VALIDATEURS + 1)]
    for i, address in enumerate(addresses):
        host, port = address.rsplit(":", 1)
        path = f"{CREATION}/node{i + 1}/config.json"
        config = json.load(open(path))
        config.update(listen_host="0.0.0.0", p2p_port=int(port), rpc_host="127.0.0.1", rpc_port=int(port) + 1,
                      public_addr=address, allowed_peers=[],
                      peers=[f"{ids[j]}@{addresses[j]}" for j in range(VALIDATEURS) if j != i])
        with open(path, "w") as f:
            json.dump(config, f, indent=1)
    genesis = json.load(open(CREATION + "/genesis.json"))
    dit(f"réseau d'essai créé : numéro de réseau {genesis['params']['chain_id']} (ce n'est pas celui du mainnet), "
        f"{VALIDATEURS} validateurs d'essai, époque de {a.epoque} blocs")
    resultat(reseau=dict(numero=genesis["params"]["chain_id"], epoque=a.epoque,
                         bloc_ms=genesis["params"]["block_time_ms"], adresses=addresses))


def a_emballer(a):
    """The folder of one trial validator, to the standard output (to be piped to its server)."""
    garde_fous()
    source = f"{CREATION}/node{a.numero}"
    if not os.path.isdir(source):
        echec(f"pas de nœud {a.numero} dans {CREATION}")
    with tarfile.open(fileobj=sys.stdout.buffer, mode="w|") as tar:
        for name in sorted(os.listdir(source)):
            tar.add(os.path.join(source, name), arcname=name)
        tar.add(CREATION + "/genesis.json", arcname="genesis.json")


def _deballe(stream, wanted=None):
    """Plain files with plain names, into the node's folder. Returns their names."""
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
        echec("ce serveur a déjà un nœud d'essai : lance d'abord « nettoyer »")
    names = _deballe(sys.stdin.buffer)
    if not {"key.json", "node_key.json", "config.json", "genesis.json"} <= set(names):
        echec(f"archive incomplète : {names}")
    dit(f"{nom_serveur()} : nœud d'essai reçu")


def a_oublier_creation(a):
    garde_fous()
    shutil.rmtree(CREATION, ignore_errors=True)
    dit(f"{nom_serveur()} : les clés d'essai des autres serveurs sont effacées d'ici")


def a_demarrer(a):
    garde_fous()
    demarre(a.role)
    dit(f"{nom_serveur()} : nœud d'essai ({a.role}) démarré, version {version_installee()[:12]}")


def a_arreter(a):
    garde_fous()
    arrete(a.role)
    dit(f"{nom_serveur()} : nœud d'essai ({a.role}) arrêté")


def a_tuer(a):
    """An interruption with no warning (SIGKILL), as a crash or a power cut would be."""
    garde_fous()
    arrete("noeud", brutal=True)
    dit(f"{nom_serveur()} : nœud d'essai interrompu brutalement")
    resultat(interruption="brutale")


def version_installee():
    return lance(["git", "-C", VERSION, "rev-parse", "HEAD"], check=False).stdout.strip()


def a_version(a):
    """Stop, change the code, start: what an update does (deploy/mise-a-jour.sh)."""
    garde_fous()
    before, begun = version_installee(), time.time()
    arrete("noeud")
    lance(["git", "-C", VERSION, "checkout", "-q", "--detach", a.commit])
    stopped = time.time() - begun
    demarre("noeud")
    dit(f"{nom_serveur()} : version {before[:12]} -> {a.commit[:12]}, nœud relancé")
    resultat(version=dict(avant=before, apres=a.commit, arret_s=round(stopped, 2)))


def etat(role="noeud"):
    port = port_de(role) + 1
    status = rpc(port, "/status")
    out = {"role": role, "actif": actif(role), "version": version_installee(), "mode": None, "repond": status is not None}
    try:
        out["mode"] = json.load(open(DOSSIERS[role] + "/config.json")).get("pq_auth", "learn")
    except (OSError, ValueError):
        pass
    if status is not None:
        height = status["height"]
        recent = {}
        for h in range(max(1, height - 39), height + 1):
            block = rpc(port, f"/block/{h}")
            if block is not None:
                recent[str(h)] = block["hash"]
        out.update(hauteur=height, genese=status["genesis_hash"], validateurs=status["validators"], voix=status["votes"],
                   exclus=status["excluded"], pairs=status["peers"], siege=status["is_validator"], recents=recent)
    return out


def a_etat(a):
    garde_fous(alarme=False)
    if os.path.exists(ALARME):
        dit(f"{nom_serveur()} : LE GARDIEN A ARRÊTÉ L'ESSAI : {open(ALARME).read().strip()}")
    e = etat(a.role)
    e["alarme"] = open(ALARME).read().strip() if os.path.exists(ALARME) else None
    e["gardien"] = gardien_actif()
    e["mainnet"] = mainnet()
    if e["repond"]:
        dit(f"{nom_serveur()} : essai ({a.role}) hauteur {e['hauteur']}, {e['pairs']} pair(s), {e['validateurs']} validateurs, "
            f"version {e['version'][:12]}, réglage {e['mode']}")
    else:
        dit(f"{nom_serveur()} : le nœud d'essai ({a.role}) ne répond pas ({'en marche' if e['actif'] else 'arrêté'})")
    if e["mainnet"]["present"]:
        dit(f"  mainnet : {', '.join(e['mainnet']['services']) or 'SERVICE ARRÊTÉ'}, hauteur {e['mainnet']['hauteur']}")
    resultat(etat=e)


def a_hauteur(a):
    status = rpc(PORT + 1, "/status")
    if status is None:
        echec("le nœud d'essai ne répond pas")
    dit(f"HAUTEUR {status['height']}")


def a_attendre(a):
    """Wait until the node answers, has its peers and follows the chain. Says how long."""
    garde_fous()
    port, begun, first, last, alone = port_de(a.role) + 1, time.monotonic(), None, None, None
    while time.monotonic() - begun < a.delai:
        status = rpc(port, "/status")
        if status is not None:
            last = status
            if first is None:
                first = status["height"]
            if a.pairs_max is None:
                ok = (status["peers"] >= a.pairs and status["height"] >= first + a.blocs
                      and status["height"] >= a.hauteur_min)
            else:                       # kept out by the others: at most `pairs_max` peers, for `tenir` seconds
                alone = (alone or time.monotonic()) if status["peers"] <= a.pairs_max else None
                ok = alone is not None and time.monotonic() - alone >= a.tenir
            if ok:
                took = time.monotonic() - begun
                dit(f"{nom_serveur()} : {status['peers']} pair(s), hauteur {status['height']}, après {took:.1f} s")
                resultat(attente=dict(nom=a.nom, secondes=round(took, 1), pairs=status["peers"], hauteur=status["height"]))
                return
        time.sleep(0.5)
    seen = f"{last['peers']} pair(s), hauteur {last['height']}" if last else "aucune réponse"
    echec(f"attente dépassée ({a.delai} s) pour « {a.nom} » : {seen} ; fin du journal :\n" + fin_du_journal(a.role))


def a_comparer(a):
    """From the states of several servers (standard input): do they follow the same chain?"""
    states = []
    for line in sys.stdin:
        if line.startswith("RESULTAT "):
            data = json.loads(line[9:])
            if "etat" in data:
                states.append((data["serveur"], data["etat"]))
    if len(states) < a.serveurs:
        echec(f"{len(states)} état(s) reçu(s), {a.serveurs} attendus")
    problems = []
    for name, e in states:
        if e.get("alarme"):
            problems.append(f"{name} : LE GARDIEN A ARRÊTÉ L'ESSAI : {e['alarme']}")
        if not e.get("repond"):
            problems.append(f"{name} : le nœud d'essai ne répond pas")
        m = e.get("mainnet") or {}
        if m.get("present") and (not m.get("services") or m.get("hauteur") is None):
            problems.append(f"{name} : LE VALIDATEUR DU MAINNET NE RÉPOND PLUS")
    alive = [(n, e) for n, e in states if e.get("repond")]
    if alive:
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
        for name, e in alive:
            if e["validateurs"] != VALIDATEURS:
                problems.append(f"{name} : {e['validateurs']} validateurs au comité, {VALIDATEURS} attendus")
            if e["pairs"] < a.pairs:
                problems.append(f"{name} : {e['pairs']} pair(s), {a.pairs} attendus")
    if problems:
        echec("les serveurs ne sont pas d'accord :\n  " + "\n  ".join(problems))
    dit(f"même chaîne sur {len(alive)} serveur(s), hauteur {min(e['hauteur'] for _, e in alive)}, "
        f"{VALIDATEURS} validateurs au comité")
    resultat(accord=dict(nom=a.nom, serveurs=len(alive), hauteur=min(e["hauteur"] for _, e in alive)))


def a_mainnet(a):
    """Read only. Stops the trial node of this server if its mainnet validator stopped following."""
    seen, ok = mainnet_avance()
    if not seen["present"]:
        dit(f"{nom_serveur()} : pas de validateur du mainnet sur ce serveur")
    elif ok:
        dit(f"{nom_serveur()} : le validateur du mainnet suit sa chaîne (hauteur {seen['hauteur']})")
    resultat(mainnet=dict(seen, avance=ok))
    if not ok:
        for role in SERVICES:
            if os.path.exists(DONNEES):
                arrete(role)
        echec("LE VALIDATEUR DU MAINNET NE SUIT PLUS SA CHAÎNE. Le nœud d'essai de ce serveur vient d'être arrêté. "
              "Regarde : systemctl status regam-validator")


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


def a_verifier(a):
    """`regam pq --verifier` on the cards of the standard input, and what is expected of it."""
    garde_fous()
    out = pq(["--verifier", "-"], stdin=sys.stdin.read())
    text = out.stdout
    for line in text.splitlines():
        dit("  | " + line)
    same, other, unseen = text.count("IDENTIQUE"), text.count("DIFFÉRENTE"), text.count("PAS ENCORE VUE")
    sure = 0
    for line in text.splitlines():
        if line.startswith("associations vérifiées") and "dont" in line:
            sure = int(line.split("dont")[1].split()[0])
    resultat(associations=dict(nom=a.nom, identiques=same, differentes=other, pas_vues=unseen, garanties=sure,
                               code=out.returncode, fixees=text.count("fixée par fiche")))
    if a.differentes:
        if out.returncode == 0 or other != a.differentes:
            echec(f"« {a.nom} » : {a.differentes} empreinte(s) différente(s) attendue(s), {other} vue(s)")
    elif out.returncode != 0 or same != a.attendu or sure != a.attendu or "ERREUR" in text:
        echec(f"« {a.nom} » : {a.attendu} associations garanties attendues ; vu {same} identiques, {sure} garanties "
              f"(code {out.returncode}) {out.stderr.strip()[-300:]}")
    if a.fixees and text.count("fixée par fiche") < a.attendu:
        echec(f"« {a.nom} » : les empreintes ne sont pas toutes fixées par fiche")
    dit(f"{nom_serveur()} : {same} association(s) identique(s), {sure} garantie(s) par un membre du comité"
        + (f", {other} différente(s) comme attendu" if a.differentes else ""))


def a_fixer(a):
    garde_fous()
    out = pq(["--fixer", "-"] + (["--rotation"] if a.rotation else []), stdin=sys.stdin.read())
    if out.returncode != 0:
        echec(f"fixer : {out.stderr.strip()[-400:]}")
    dit(f"{nom_serveur()} : " + out.stdout.strip().splitlines()[-1])
    resultat(fixe=dict(rotation=a.rotation, texte=out.stdout.strip().splitlines()[-1]))


def a_mode(a):
    """Set the mode as the operator does, then restart: a node reads its mode when it starts."""
    garde_fous()
    out = pq(["--mode", a.mode])
    if out.returncode != 0:
        echec(f"mode : {out.stderr.strip()[-400:]}")
    mark = taille_journal()
    arrete("noeud")
    demarre("noeud")
    # what the node says it loaded when it started, not what the file says
    loaded, limit = None, time.monotonic() + 30
    while loaded is None and time.monotonic() < limit:
        for line in journal_depuis("noeud", mark).splitlines():
            if "(pq_auth : " in line:
                loaded = line.rsplit("(pq_auth : ", 1)[1].split(")")[0]
        time.sleep(0.3)
    if loaded != a.mode:
        echec(f"le nœud relancé dit avoir chargé le réglage {loaded!r}, pas {a.mode!r}")
    dit(f"{nom_serveur()} : réglage {a.mode}, nœud relancé ; il dit l'avoir chargé")
    resultat(mode=dict(demande=a.mode, charge=loaded))


def a_nouvelle_cle(a):
    garde_fous()
    out = pq(["--nouvelle-cle"])
    if out.returncode != 0:
        echec(f"nouvelle clé : {out.stderr.strip()[-400:]}")
    arrete("noeud")
    demarre("noeud")
    dit(f"{nom_serveur()} : nouvelle clé post-quantique, nœud relancé")
    resultat(nouvelle_cle=True)


def a_repere(a):
    """Remember where the log and the faults stand: later checks look only at what comes after."""
    garde_fous()
    with open(DONNEES + "/repere.json", "w") as f:
        json.dump({"journal": taille_journal(), "fautes": len(fautes()), "quand": time.time()}, f)


def _repere():
    try:
        return json.load(open(DONNEES + "/repere.json"))
    except (OSError, ValueError):
        return {"journal": 0, "fautes": 0, "quand": 0}


def a_attend_journal(a):
    """Wait for a line of the node's log, written since the last mark."""
    garde_fous()
    wanted, begun, mark = MOTIFS[a.motif], time.monotonic(), _repere()["journal"]
    while time.monotonic() - begun < a.delai:
        if wanted in journal_depuis("noeud", mark):
            dit(f"{nom_serveur()} : a écrit « {wanted} »")
            resultat(journal=dict(motif=a.motif, vu=True, secondes=round(time.monotonic() - begun, 1)))
            return
        time.sleep(0.5)
    resultat(journal=dict(motif=a.motif, vu=False))
    if a.facultatif:        # a node writes the same thing about the same peer once in ten minutes
        dit(f"{nom_serveur()} : n'a pas écrit « {wanted} » (une ligne par pair et par motif toutes les dix minutes)")
        return
    echec(f"« {wanted} » n'a pas été écrit en {a.delai} s ; fin du journal :\n" + fin_du_journal("noeud"))


def manques(gap_ms, usual_ms):
    """Consensus rounds missed before a block that came `gap_ms` after the one before: a
    missed round costs about 3 s more than a usual block, each further one 1 s more."""
    missed, extra, wait = 0, gap_ms - usual_ms, 3_000
    while extra >= wait - 300:
        missed, extra, wait = missed + 1, extra - wait, wait + 1_000
    return missed


def centile(values, q):
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(q * len(ordered)))]


def a_mesurer(a):
    """What the network and this node do between two heights: the wait between blocks, the
    rounds missed, the computing and the memory of the node, what it wrote and counted."""
    garde_fous()
    port = port_de(a.role) + 1
    limit = time.monotonic() + a.delai
    while (rpc(port, "/status") or {}).get("height", -1) < a.de:
        if time.monotonic() > limit:
            echec(f"mesure « {a.nom} » : la hauteur {a.de} n'est pas atteinte")
        time.sleep(0.3)
    use0, log0, faults0, t0 = usage(a.role), taille_journal(a.role), len(fautes(a.role)), time.time()
    # When each block ARRIVED HERE, seen by this server's own clock: the timestamps written
    # in the blocks are the proposer's, the same on every server, and say nothing of the
    # delay to this site. Looked at every 0.1 s.
    arrived, peak, touched = {}, 0, time.monotonic()
    while True:
        height = (rpc(port, "/status", timeout=2) or {}).get("height", -1)
        now = time.time()
        for h in range(max(a.de, max(arrived, default=a.de - 1) + 1), height + 1):
            arrived.setdefault(h, now)
        if height >= a.a:
            break
        if time.monotonic() > limit:
            echec(f"mesure « {a.nom} » : la hauteur {a.a} n'est pas atteinte en {a.delai} s ; fin du journal :\n"
                  + fin_du_journal(a.role))
        if time.monotonic() - touched > 5:
            current, touched = usage(a.role), time.monotonic()
            peak = max(peak, (current or (0, 0, 0))[1] or 0)
            garde_fous()                                   # the watchdog's alarm, and the heartbeat
        time.sleep(0.1)
    use1, spent = usage(a.role), time.time() - t0
    stamps = []
    for h in range(a.de, a.a + 1):
        block = rpc(port, f"/block/{h}")
        if block is None:
            echec(f"mesure « {a.nom} » : le bloc {h} manque")
        stamps.append(block["timestamp_ms"])
    gaps = [b - x for x, b in zip(stamps, stamps[1:])]
    usual = statistics.median(gaps)
    local = [int(1000 * (arrived[h + 1] - arrived[h])) for h in range(a.de, a.a) if h in arrived and h + 1 in arrived]
    written = journal_depuis(a.role, log0).splitlines()
    notable = [line for line in written if "bloc #" not in line]
    new_faults = fautes(a.role)[faults0:]
    m = dict(nom=a.nom, role=a.role, de=a.de, a=a.a, blocs=len(gaps), secondes=round(spent, 1),
             attente_mediane_ms=int(usual), attente_p95_ms=int(centile(gaps, 0.95)), attente_p99_ms=int(centile(gaps, 0.99)),
             attente_max_ms=int(max(gaps)), tours_manques=sum(manques(g, usual) for g in gaps),
             arrivee_mediane_ms=int(statistics.median(local)), arrivee_p95_ms=int(centile(local, 0.95)),
             arrivee_p99_ms=int(centile(local, 0.99)), arrivee_max_ms=int(max(local)),
             journal_lignes=len(notable), journal_octets=sum(len(line) + 1 for line in written),
             journal_extraits=[line[:160] for line in notable[:6]], fautes=new_faults[:20], fautes_nombre=len(new_faults))
    if use0 and use1:
        m.update(calcul_pct=round(100 * max(use1[0] - use0[0], 0) / max(spent, 0.001), 1),
                 memoire_mo=round((use1[1] or 0) / 1e6, 1),
                 memoire_max_mo=round(max(use1[2] or 0, peak, use1[1] or 0) / 1e6, 1))
    dit(f"{nom_serveur()} « {a.nom} » : {m['blocs']} blocs en {m['secondes']} s ; arrivée ici : médiane {m['arrivee_mediane_ms']} ms, "
        f"p95 {m['arrivee_p95_ms']} ms, max {m['arrivee_max_ms']} ms ; tours manqués {m['tours_manques']} ; "
        f"calcul {m.get('calcul_pct', '?')} % d'un cœur ; mémoire {m.get('memoire_mo', '?')} Mo ; "
        f"journal {m['journal_lignes']} ligne(s) ; fautes comptées {m['fautes_nombre']}")
    resultat(mesure=m)


def a_fautes(a):
    garde_fous()
    since = fautes()[_repere()["fautes"]:] if a.depuis_repere else fautes()
    dit(f"{nom_serveur()} : {len(since)} faute(s) comptée(s) contre un pair" + (" depuis le repère" if a.depuis_repere else ""))
    resultat(fautes=dict(nom=a.nom, nombre=len(since), liste=since[:600]))


def a_pluie(a):
    """Handshakes sent from this server to a node of another (tests/mesure_pq.py)."""
    garde_fous()
    host, port = a.cible.rsplit(":", 1)
    code = ("import asyncio, json, sys\n"
            f"sys.path[:0] = [{OUTIL!r}, {OUTIL + '/tests'!r}]\n"
            "import mesure_pq\n"
            "from regam.chain import Genesis\n"
            f"g = Genesis.from_json(open({NOEUD + '/genesis.json'!r}).read())\n"
            "prologue = b'regam/p2p/1' + g.header(g.build_state(0)).hash\n"
            f"print(json.dumps(asyncio.run(mesure_pq.rain({int(port)}, prologue, {a.genre!r}, {a.secondes}, "
            f"{a.par_seconde}, host={host!r})), ensure_ascii=False))\n")
    begun = time.time()
    out = lance(["nice", "-n", "15", sys.executable, "-c", code], cwd=OUTIL, timeout=a.secondes + 120,
                env=dict(os.environ, PYTHONPATH="", PYTHONDONTWRITEBYTECODE="1", PYTHONIOENCODING="utf-8"))
    counts = json.loads(out.stdout.strip().splitlines()[-1])
    dit(f"{nom_serveur()} -> {a.cible} « {a.nom} » : {counts}")
    resultat(pluie=dict(nom=a.nom, cible=a.cible, genre=a.genre, par_seconde=a.par_seconde, secondes=round(time.time() - begun, 1),
                        issues=counts))


def a_temoin_installer(a):
    """An observer of the trial network on this server, which knows only this server's trial
    validator: for it, every other server is an ordinary address, limited like any stranger."""
    garde_fous()
    peers = rpc(PORT + 1, "/peers")
    if peers is None:
        echec("le nœud d'essai ne répond pas")
    os.makedirs(TEMOIN, exist_ok=True)
    os.chmod(TEMOIN, 0o700)
    shutil.copy(NOEUD + "/genesis.json", TEMOIN + "/genesis.json")
    with open(TEMOIN + "/config.json", "w") as f:
        json.dump({"listen_host": "0.0.0.0", "p2p_port": PORT + 10, "rpc_host": "127.0.0.1", "rpc_port": PORT + 11,
                   "rpc_allow_tx": False, "peers": [f"{peers['node_id']}@127.0.0.1:{PORT}"], "allowed_peers": [],
                   "discover": False}, f, indent=1)
    a_nous(TEMOIN)
    dit(f"{nom_serveur()} : témoin installé (port {PORT + 10})")


def a_sauvegarder(a):
    """What an operator backs up of a validator: its keys, its post-quantum key, the pins,
    and its signing state. Taken with the node STOPPED, and it stays stopped: a backup of a
    running validator holds a signing state that is already late, and a node restored from
    it could sign a second time at heights it signed after the backup."""
    garde_fous()
    arrete("noeud")
    names = [n for n in CLES if os.path.exists(os.path.join(NOEUD, n))]
    if "sign_state.json" not in names:
        echec("pas d'état de signature (sign_state.json) dans le dossier du nœud : sauvegarde refusée")
    fd = os.open(SAUVEGARDE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as f, tarfile.open(fileobj=f, mode="w") as tar:
        for name in names:
            tar.add(os.path.join(NOEUD, name), arcname=name)
    dit(f"{nom_serveur()} : nœud arrêté, sauvegarde faite ({', '.join(names)})")
    resultat(sauvegarde=names)


def a_effacer_noeud(a):
    """The server is lost: the node's whole folder goes, chain included. The backup stays.
    Only right after a backup, with the node not restarted since: else the backup's
    signing state would be late."""
    garde_fous()
    if not os.path.exists(SAUVEGARDE):
        echec("pas de sauvegarde : rien n'est effacé")
    if actif("noeud"):
        echec("le nœud a été relancé depuis la sauvegarde : elle est en retard sur son état de signature. Rien n'est effacé")
    shutil.rmtree(NOEUD)
    dit(f"{nom_serveur()} : dossier du nœud d'essai effacé (la sauvegarde reste)")


def a_restaurer(a):
    garde_fous()
    if os.path.exists(NOEUD + "/key.json"):
        echec("le dossier du nœud existe encore")
    wanted = [n for n in CLES if not (a.sans_cle_pq and n == "node_pq_key.json")]
    with open(SAUVEGARDE, "rb") as f:
        names = _deballe(io.BytesIO(f.read()), wanted)
    if "sign_state.json" not in names:
        echec("la sauvegarde n'a pas d'état de signature : le nœud restauré ne doit pas démarrer")
    dit(f"{nom_serveur()} : restauré depuis la sauvegarde ({', '.join(names)})"
        + (" SANS la clé post-quantique" if a.sans_cle_pq else ""))
    resultat(restauration=dict(fichiers=names, sans_cle_pq=a.sans_cle_pq))


def a_remettre_cle_pq(a):
    """The operator finds the backup of the post-quantum key: it goes back in place."""
    garde_fous()
    arrete("noeud")
    current = NOEUD + "/node_pq_key.json"
    if os.path.exists(current):
        os.rename(current, f"{current}.ecartee-{int(time.time())}")
    with open(SAUVEGARDE, "rb") as f:
        _deballe(io.BytesIO(f.read()), ["node_pq_key.json"])
    demarre("noeud")
    dit(f"{nom_serveur()} : clé post-quantique de la sauvegarde remise en place, nœud relancé")
    resultat(cle_pq_remise=True)


def a_rapport(a):
    """From every RESULTAT line of the trial (standard input): the report, in Markdown."""
    lines = [json.loads(line[9:]) for line in sys.stdin if line.startswith("RESULTAT ")]
    sys.stdout.write(rapport(lines))


def rapport(lines):
    def of(key):
        return [(r["serveur"], r[key]) for r in lines if key in r]
    out = ["# Essai multisite REGAM 0.9.5 : résultats", ""]
    servers = []
    for name, r in of("releve"):
        if name not in servers:
            servers.append(name)
    out += [f"Serveurs : {', '.join(servers)}.", ""]
    network = of("reseau")
    if network:
        n = network[-1][1]
        out += [f"Réseau d'essai : numéro {n['numero']}, époque de {n['epoque']} blocs, bloc de {n['bloc_ms']} ms.", ""]
    out += ["## Les serveurs avant l'essai", "", "| Serveur | Cœurs | Charge | Mémoire libre | Mainnet : version installée | Mainnet : hauteur |",
            "| --- | --- | --- | --- | --- | --- |"]
    seen = {}
    for name, r in of("releve"):
        seen[name] = r
    for name, r in seen.items():
        m = r["mainnet"]
        out.append(f"| {name} | {r['coeurs']} | {r['charge']} | {r['memoire_libre_mo']} Mo | "
                   f"{(m.get('commit') or '—')[:12]} | {m.get('hauteur', '—')} |")
    out += ["", "## Mesures", "", "Attente entre l'arrivée de deux blocs sur ce serveur, à sa propre horloge.", "",
            "| Mesure | Serveur | Blocs | Attente médiane | p95 | p99 | max | Tours manqués | Calcul | Mémoire (au plus haut) | Journal | Fautes |",
            "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |"]
    measures = of("mesure")
    for name, m in measures:
        out.append(f"| {m['nom']} | {name}{' (témoin)' if m['role'] == 'temoin' else ''} | {m['blocs']} | {m['arrivee_mediane_ms']} ms | "
                   f"{m['arrivee_p95_ms']} ms | {m['arrivee_p99_ms']} ms | {m['arrivee_max_ms']} ms | {m['tours_manques']} | "
                   f"{m.get('calcul_pct', '?')} % | {m.get('memoire_mo', '?')} Mo ({m.get('memoire_max_mo', '?')}) | "
                   f"{m['journal_lignes']} l. | {m['fautes_nombre']} |")
    waits = of("attente")
    out += ["", "## Retour d'un serveur relancé", "",
            "Secondes entre la relance du nœud et le moment où il a retrouvé tous ses pairs et rattrapé la chaîne.", "",
            "| Moment | Serveur | Secondes | Pairs | Hauteur |", "| --- | --- | --- | --- | --- |"]
    for name, w in waits:
        if not w["nom"].startswith(("tenu-a-l-ecart", "chaine-a-quatre")):
            out.append(f"| {w['nom']} | {name} | {w['secondes']} | {w['pairs']} | {w['hauteur']} |")
    out += ["", "## Incidents : un serveur refusé par les autres, la chaîne continue à quatre", ""]
    for name, w in waits:
        if w["nom"].startswith("tenu-a-l-ecart"):
            out.append(f"- {w['nom']} : {name} est resté sans aucun pair ({w['pairs']}) pendant toute l'observation.")
        elif w["nom"].startswith("chaine-a-quatre"):
            out.append(f"- {w['nom']} : vu de {name}, {w['pairs']} pairs et cinq blocs de plus en {w['secondes']} s.")
    for name, j in of("journal"):
        out.append(f"- journal de {name}, motif « {j['motif']} » : {'écrit' if j['vu'] else 'pas écrit (une ligne par pair et par motif toutes les dix minutes)'}")
    out += ["", "## Associations (fiches)", "", "| Moment | Serveur | Identiques | Garanties par un membre du comité | Différentes | Fixées par fiche |",
            "| --- | --- | --- | --- | --- | --- |"]
    totals = {}
    for name, c in of("associations"):
        out.append(f"| {c['nom']} | {name} | {c['identiques']} | {c['garanties']} | {c['differentes']} | {c['fixees']} |")
        t = totals.setdefault(c["nom"], [0, 0])
        t[0], t[1] = t[0] + c["identiques"], t[1] + c["garanties"]
    out.append("")
    for moment, (same, sure) in totals.items():
        out.append(f"- {moment} : **{same} associations identiques, {sure} garanties**, tous serveurs confondus.")
    out += ["", "## Pluies de poignées de main", "", "| Pluie | De | Vers | Par seconde | Ce que le nœud visé a fait |", "| --- | --- | --- | --- | --- |"]
    for name, p in of("pluie"):
        out.append(f"| {p['nom']} | {name} | {p['cible']} | {p['par_seconde']} | {p['issues']} |")
    out += ["", "## Fautes comptées contre un pair", "",
            "Nombre cumulé depuis le début de l'essai, relevé à chaque moment. Les pluies de la phase 5 envoient exprès "
            "des preuves fausses et des poignées de main jamais finies : chacune est une faute, comptée par le nœud visé.", ""]
    moments, counts = [], {}
    for name, f in of("fautes"):
        if f["nom"] not in moments:
            moments.append(f["nom"])
        counts[(f["nom"], name)] = f
    out += ["| Moment | " + " | ".join(servers) + " |", "| --- |" + " --- |" * len(servers)]
    for moment in moments:
        out.append(f"| {moment} | " + " | ".join(str(counts[(moment, n)]["nombre"]) if (moment, n) in counts else "—"
                                                 for n in servers) + " |")
    # Why each fault was counted: sent on purpose by a rain; or a handshake cut by the stop
    # of a node (its own, or the peer that was calling: QUALIFICATION-0.9.5.md, chapter 3);
    # or neither, and then it is to be looked at.
    rains = [(r["quand"] - r["pluie"]["secondes"] - 3, r["quand"] + 8) for r in lines if "pluie" in r]
    stops = [(r["serveur"], r["arret"]["debut"] - 1.0, r["arret"]["fin"] + 2.5) for r in lines if "arret" in r]
    out += ["", "| Serveur | Pendant une pluie | Pendant l'arrêt d'un nœud | AUTRES, à examiner |", "| --- | --- | --- | --- |"]
    others = []
    for name in servers:
        last = counts.get((moments[-1], name)) if moments else None
        in_rain = in_stop = 0
        for when, weight, ip, reason in (last["liste"] if last else []):
            if any(a <= when <= b for a, b in rains):
                in_rain += 1
            elif reason == "poignée de main ratée" and any(a <= when <= b for _, a, b in stops):
                in_stop += 1
            else:
                others.append(f"- {name}, {time.strftime('%H:%M:%S', time.gmtime(when))} UTC : « {reason} », poids {weight:g}, de {ip}")
        rest = (last["nombre"] if last else 0) - in_rain - in_stop
        out.append(f"| {name} | {in_rain} | {in_stop} | {rest} |")
    out += ["", "Fautes AUTRES, une par une :", ""] + (others or ["Aucune."])
    out += ["", "## Ce que les nœuds ont écrit pendant les mesures (hors blocs)", ""]
    said = []
    for name, m in measures:
        for line in m.get("journal_extraits", []):
            text = line.split(" ", 1)[-1] if line[:1].isdigit() else line
            if any(word in text for word in ("refusé", "ATTENTION", "attention", "banni", "ERREUR", "non écrite")) and text not in said:
                said.append(text)
    out += [f"- {text}" for text in said[:20]] or ["Rien d'autre que les lignes habituelles."]
    out += ["", "## Le mainnet pendant l'essai", "", "| Serveur | Relevés | Toujours en marche et en progression |", "| --- | --- | --- |"]
    checks = {}
    for name, m in of("mainnet"):
        c = checks.setdefault(name, [0, True, m.get("present", False)])
        c[0], c[1] = c[0] + 1, c[1] and m.get("avance", False)
    for name, (count, ok, present) in checks.items():
        out.append(f"| {name} | {count} | {'oui' if ok else 'NON'} |" if present else f"| {name} | {count} | (pas de validateur du mainnet) |")
    out += ["", "## Comparaison avec la mesure de référence", "",
            "Référence de chaque serveur : la moins bonne de ses deux mesures de la phase 0. Les attentes sont celles de "
            "l'arrivée des blocs SUR ce serveur, à sa propre horloge.", ""]
    verdicts, incomplete = [], []
    ref = {}
    for name, m in measures:
        if m["role"] == "noeud" and m["nom"].startswith("reference"):
            r = ref.setdefault(name, {"arrivee_p95_ms": 0, "tours_manques": 0, "memoire_max_mo": 0, "n": 0})
            r["arrivee_p95_ms"] = max(r["arrivee_p95_ms"], m.get("arrivee_p95_ms", 0))
            r["tours_manques"] = max(r["tours_manques"], m["tours_manques"])
            r["memoire_max_mo"] = max(r["memoire_max_mo"], m.get("memoire_max_mo") or m.get("memoire_mo") or 0)
            r["n"] += 1
    expected = ("apres-mise-a-jour-learn", "pinned")
    for name in servers:
        if ref.get(name, {}).get("n", 0) < 2:
            incomplete.append(f"{name} : {ref.get(name, {}).get('n', 0)} mesure(s) de référence sur 2")
        for wanted in expected:
            if not any(n == name and m["nom"] == wanted and m["role"] == "noeud" for n, m in measures):
                incomplete.append(f"{name} : mesure « {wanted} » absente")
    for name, m in measures:
        if m["role"] != "noeud" or m["nom"] not in expected or name not in ref:
            continue
        r = ref[name]
        limit = int(1.25 * r["arrivee_p95_ms"] + 250)
        memory = m.get("memoire_max_mo") or m.get("memoire_mo") or 0
        bad = [what for what, over in (("p95", m.get("arrivee_p95_ms", 10 ** 9) > limit),
                                       ("tours manqués", m["tours_manques"] > r["tours_manques"] + 2),
                                       ("mémoire", memory > r["memoire_max_mo"] + 64)) if over]
        verdict = "À EXAMINER (" + ", ".join(bad) + ")" if bad else "dans les seuils"
        verdicts.append(verdict)
        out.append(f"- {m['nom']}, {name} : arrivée p95 {m.get('arrivee_p95_ms', '?')} ms (seuil {limit} ms), tours manqués "
                   f"{m['tours_manques']} (seuil {r['tours_manques'] + 2}), mémoire au plus haut {memory} Mo "
                   f"(seuil {round(r['memoire_max_mo'] + 64, 1)} Mo) : **{verdict}**")
    if not verdicts:
        out.append("Pas de mesure à comparer.")
    # The verdict of the whole trial. Anything missing is INCOMPLET, never a success.
    steps = [r for _, r in of("etape")]
    finished = any(step.startswith("Essai termine") for step in steps)
    if not finished:
        incomplete.append("l'essai n'est pas allé jusqu'à la phase 6")
    wanted_moments = ("avant-fixation", "apres-fixation", "en-pinned", "apres-rotation", "final")
    for moment in wanted_moments:
        same, sure = totals.get(moment, (0, 0))
        if moment not in totals:
            incomplete.append(f"associations « {moment} » non vérifiées")
    failures = []
    failures += [f"associations « {m} » : {totals[m][1]} garanties sur 20" for m in wanted_moments
                 if m in totals and totals[m][1] != 20]
    failures += [v for v in verdicts if v.startswith("À EXAMINER")]
    if others:
        failures.append(f"{len(others)} faute(s) AUTRE(S)")
    failures += [f"mainnet de {name} : NON" for name, (count, ok, present) in checks.items() if present and not ok]
    failures += [f"gardien : {r['alarme']}" for r in (e for _, e in of("etat")) if r.get("alarme")]
    if failures:
        overall = "ÉCHEC : " + " ; ".join(failures)
    elif incomplete:
        overall = "INCOMPLET : " + " ; ".join(incomplete)
    else:
        overall = "RÉUSSI : toutes les étapes faites, toutes les mesures dans les seuils"
    out.insert(2, f"**Verdict de l'essai : {overall}**")
    out.insert(3, "")
    out += ["", "## Étapes", ""]
    for name, r in of("etape"):
        out.append(f"- {r}")
    out.append("")
    return "\n".join(out)


def a_etape(a):
    resultat(etape=a.texte.replace("_", " "))


def a_nettoyer(a):
    """Remove from this server what the trial created, and only that (inventaire.json), then
    check that nothing of it is left. The mainnet is not touched. Fails if anything remains."""
    garde_fous(alarme=False)
    try:
        inventory = json.load(open(INVENTAIRE))
    except (OSError, ValueError):
        inventory = {"utilisateur": False, "unites": [], "ufw": []}
    removed = []
    if SANS_SYSTEMD:
        for name in ("gardien.pid",):
            try:
                os.kill(int(open(f"{DONNEES}/{name}").read()), signal.SIGKILL)
            except (OSError, ValueError):
                pass
    else:
        for name in [SERVICE_GARDIEN] + list(SERVICES.values()):
            lance(["systemctl", "stop", name], check=False)
    for role in SERVICES:
        pid = _pid(role) if os.path.exists(DONNEES) else None
        if pid is not None:
            _arrete(role, pid, brutal=True)
    if not SANS_SYSTEMD:
        for name in inventory.get("unites", []):
            unit = f"/etc/systemd/system/{name}.service"
            if os.path.exists(unit):
                os.remove(unit)
                removed.append(unit)
            lance(["systemctl", "reset-failed", name], check=False)
        lance(["systemctl", "daemon-reload"], check=False)
        for port in inventory.get("ufw", []):
            lance(["ufw", "delete", "allow", f"{int(port)}/tcp"], check=False)
            removed.append(f"règle ufw {port}/tcp")
        if inventory.get("utilisateur") and lance(["id", UTILISATEUR], check=False).returncode == 0:
            lance(["userdel", UTILISATEUR], check=False)
            removed.append(f"utilisateur {UTILISATEUR}")
    for path in (DONNEES, CODE):
        if os.path.exists(path):
            shutil.rmtree(path)
            removed.append(path)
    # What is left of the trial, if anything: then this is a failure, said as such.
    left = [path for path in (DONNEES, CODE) if os.path.exists(path)]
    if not SANS_SYSTEMD:
        for name in inventory.get("unites", []) + list(SERVICES.values()) + [SERVICE_GARDIEN]:
            if os.path.exists(f"/etc/systemd/system/{name}.service"):
                left.append(f"/etc/systemd/system/{name}.service")
            if lance(["systemctl", "is-active", "--quiet", name], check=False).returncode == 0:
                left.append(f"service {name} en marche")
        if inventory.get("utilisateur") and lance(["id", UTILISATEUR], check=False).returncode == 0:
            left.append(f"utilisateur {UTILISATEUR}")
        status = lance(["ufw", "status"], check=False).stdout if shutil.which("ufw") else ""
        left += [f"règle ufw {port}/tcp" for port in inventory.get("ufw", []) if f"{port}/tcp" in status]
    procs = lance(["pgrep", "-f", "regam-essai"], check=False).stdout.split() if not RACINE else \
        lance(["pgrep", "-f", RACINE + "/var/lib/regam-essai"], check=False).stdout.split()
    left += [f"processus {pid}" for pid in procs if int(pid) != os.getpid()]
    for port in (PORT, PORT + 1, PORT + 10, PORT + 11):
        probe = socket.socket()
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind(("0.0.0.0", port))
        except OSError:
            left.append(f"port {port} encore pris")
        finally:
            probe.close()
    dit(f"{nom_serveur()} : essai enlevé ({', '.join(removed) or 'il n y avait rien'})")
    seen = mainnet()
    if seen["present"]:
        dit(f"  mainnet : {', '.join(seen['services']) or 'SERVICE ARRÊTÉ'}, hauteur {seen['hauteur']}")
    resultat(nettoye=dict(enleve=removed, reste=left))
    if left:
        echec("il reste de l'essai sur ce serveur : " + ", ".join(left))
    dit(f"{nom_serveur()} : vérifié, il ne reste rien de l'essai")


def main():
    p = argparse.ArgumentParser(description="essai multisite REGAM : outil d'un serveur")
    sub = p.add_subparsers(dest="action", required=True)

    def action(name, fn, *args):
        s = sub.add_parser(name)
        s.set_defaults(fn=fn)
        for flags, kw in args:
            s.add_argument(*flags, **kw)
        return s
    role = (("--role",), dict(default="noeud", choices=list(SERVICES)))
    nom = (("--nom",), dict(default=""))
    action("releve", a_releve, (("--adresse",), dict(default="")), (("--autres",), dict(default="")))
    action("joindre", a_joindre, (("--adresses",), dict(required=True)), (("--moi",), dict(default="")),
           (("--temoin",), dict(default="")))
    action("installer", a_installer, (("--depot",), dict(required=True)), (("--outil",), dict(required=True)),
           (("--avant",), dict(required=True)))
    action("creer", a_creer, (("--adresses",), dict(required=True)), (("--epoque",), dict(type=int, default=150)),
           (("--bloc-ms",), dict(type=int, default=0)))
    action("emballer", a_emballer, (("numero",), dict(type=int)))
    action("recevoir", a_recevoir)
    action("oublier-creation", a_oublier_creation)
    action("demarrer", a_demarrer, role)
    action("arreter", a_arreter, role)
    action("tuer", a_tuer)
    action("version", a_version, (("commit",), {}))
    action("etat", a_etat, role)
    action("hauteur", a_hauteur)
    action("attendre", a_attendre, role, nom, (("--pairs",), dict(type=int, default=VALIDATEURS - 1)),
           (("--pairs-max",), dict(type=int, default=None)), (("--tenir",), dict(type=float, default=15)),
           (("--blocs",), dict(type=int, default=3)), (("--delai",), dict(type=float, default=180)),
           (("--hauteur-min",), dict(type=int, default=0)))
    action("comparer", a_comparer, nom, (("--serveurs",), dict(type=int, default=VALIDATEURS)),
           (("--pairs",), dict(type=int, default=VALIDATEURS - 1)), (("--ecart",), dict(type=int, default=15)))
    action("mainnet", a_mainnet)
    action("fiche", a_fiche)
    action("verifier", a_verifier, nom, (("--attendu",), dict(type=int, default=VALIDATEURS - 1)),
           (("--differentes",), dict(type=int, default=0)), (("--fixees",), dict(action="store_true")))
    action("fixer", a_fixer, (("--rotation",), dict(action="store_true")))
    action("mode", a_mode, (("mode",), dict(choices=["learn", "pinned", "required"])))
    action("nouvelle-cle", a_nouvelle_cle)
    action("repere", a_repere)
    action("attend-journal", a_attend_journal, (("--motif",), dict(required=True, choices=list(MOTIFS))),
           (("--delai",), dict(type=float, default=60)), (("--facultatif",), dict(action="store_true")))
    action("mesurer", a_mesurer, role, nom, (("--de",), dict(type=int, required=True)), (("--a",), dict(type=int, required=True)),
           (("--delai",), dict(type=float, default=1800)))
    action("fautes", a_fautes, nom, (("--depuis-repere",), dict(action="store_true")))
    action("pluie", a_pluie, nom, (("--cible",), dict(required=True)),
           (("--genre",), dict(required=True, choices=["preuve", "sans", "fausse", "inachevee"])),
           (("--secondes",), dict(type=int, default=30)), (("--par-seconde",), dict(type=int, default=60)))
    action("temoin-installer", a_temoin_installer)
    action("sauvegarder", a_sauvegarder)
    action("effacer-noeud", a_effacer_noeud)
    action("restaurer", a_restaurer, (("--sans-cle-pq",), dict(action="store_true")))
    action("remettre-cle-pq", a_remettre_cle_pq)
    action("rapport", a_rapport)
    action("etape", a_etape, (("texte",), {}))
    action("nettoyer", a_nettoyer)
    action("gardien", a_gardien)
    a = p.parse_args()
    a.fn(a)


if __name__ == "__main__":
    main()
