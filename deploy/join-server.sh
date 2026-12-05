#!/usr/bin/env bash
# REGAM Blockchain - relie ce serveur a un reseau existant.
#
#   bash deploy/join-server.sh http://<adresse du reseau>:26601
#       noeud observateur : il suit la chaine et verifie chaque bloc
#   bash deploy/join-server.sh http://<adresse du reseau>:26601 <code>
#       second serveur : il lance les validateurs que le premier serveur lui a laisses
#       (reseau cree avec REGAM_SECOND_SERVER, voir deploy/install-vps.sh). Le code est
#       celui affiche a la creation du reseau ; un ancien noeud observateur est retire.
#
# L'adresse est celle de la page en direct d'un serveur du reseau : le script y lit
# l'invitation. On peut aussi coller l'invitation elle-meme, la longue ligne affichee
# par "regam invite".
# Dans les deux cas ce serveur n'ouvre aucun port vers l'exterieur : ses noeuds se
# connectent eux-memes aux noeuds du reseau.
#
# Une invitation vers une autre chaine que celle suivie remplace les noeuds de ce serveur.
#   REGAM_RESET=1 bash deploy/join-server.sh <invitation>   efface le noeud et recommence
#   REGAM_P2P_PORT=27700 REGAM_RPC_PORT=27701 ...            si les ports 26700-26701 sont pris
#
# Sans invitation, le script met seulement a jour un noeud observateur deja installe.
# Les validateurs d'un second serveur se mettent a jour avec deploy/install-vps.sh.
set -euo pipefail

CODE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DATA_DIR="${REGAM_OBSERVER_DATA:-/var/lib/regam-observer}"
P2P_PORT="${REGAM_P2P_PORT:-26700}"
RPC_PORT="${REGAM_RPC_PORT:-26701}"
RUN_USER=regam
UNIT=/etc/systemd/system/regam-observer.service
TOKEN="${1:-}"
CODE="${2:-}"                                  # given: this server runs validators
VAL_DIR="${REGAM_DATA:-/var/lib/regam}"        # where they live, as on the first server

step() { printf '\n== %s\n' "$*"; }
die()  { printf '\nERREUR : %s\n' "$*" >&2; exit 1; }
node_status() { (cd "$CODE_DIR" && python3 -m regam status --rpc "http://127.0.0.1:$RPC_PORT" 2>/dev/null) || true; }
field() { node_status | sed -n "s/.*$1 \([0-9]*\).*/\1/p" | head -1; }
# Can this version of the code read the chain that is already on disk?
compatible() { (cd "$CODE_DIR" && python3 -c 'import sys; from regam import Genesis; Genesis.from_json(open(sys.argv[1]).read())' "$1") >/dev/null 2>&1; }

[ "$(id -u)" = 0 ] || die "lance ce script en root"
command -v systemctl >/dev/null || die "systemd est requis"
command -v python3 >/dev/null || die "python3 est absent"
python3 -c 'import sys; sys.exit(sys.version_info < (3, 10))' \
  || die "Python 3.10 ou plus recent est requis (trouve : $(python3 -V 2>&1))"
case "$CODE_DIR" in /root/*|/home/*) die "place le code hors de /root et /home (par exemple /opt/regam)";; esac

if [ -n "$CODE" ]; then OF=3; else OF=4; fi
step "1/$OF Dependance Python : cryptography post-quantique"
if ! python3 -c 'from cryptography.hazmat.primitives.asymmetric import mldsa, mlkem; mldsa.MLDSA65PrivateKey.generate(); mlkem.MLKEM768PrivateKey.generate()' 2>/dev/null; then
  # REGAM v0.9 est post-quantique : ML-DSA et ML-KEM demandent cryptography 48 ou plus,
  # plus recent que le paquet du systeme ; pip l'installe avec sa propre OpenSSL.
  if ! python3 -m pip --version >/dev/null 2>&1; then
    if command -v apt-get >/dev/null; then
      export DEBIAN_FRONTEND=noninteractive
      apt-get update -qq
      apt-get install -y -qq python3-pip
    elif command -v dnf >/dev/null; then
      dnf install -y -q python3-pip
    else
      die "installe pip pour python3 puis relance"
    fi
  fi
  python3 -m pip install -q --upgrade --ignore-installed --break-system-packages 'cryptography>=48' \
    || python3 -m pip install -q --upgrade 'cryptography>=48' \
    || die "impossible d'installer cryptography 48 ou plus"
  python3 -c 'from cryptography.hazmat.primitives.asymmetric import mldsa, mlkem; mldsa.MLDSA65PrivateKey.generate(); mlkem.MLKEM768PrivateKey.generate()' \
    || die "cryptography est installe mais ML-DSA / ML-KEM restent indisponibles"
fi
python3 -c 'import cryptography; print("cryptography", cryptography.__version__, "- ML-DSA-65 et ML-KEM-768 disponibles")'

step "2/$OF Utilisateur systeme '$RUN_USER'"
id "$RUN_USER" >/dev/null 2>&1 \
  || useradd --system --no-create-home --home-dir "$DATA_DIR" --shell /usr/sbin/nologin "$RUN_USER"
echo "ok"

if [ -n "$CODE" ]; then step "3/3 Validateurs de ce serveur"; else step "3/4 Noeud observateur"; fi
VERDICT=""
if [ -n "$CODE" ]; then GENESIS="$VAL_DIR/genesis.json"; else GENESIS="$DATA_DIR/genesis.json"; fi
case "$TOKEN" in
  http://*|https://*)
    # An address instead of an invitation: read the invitation the network serves there.
    URL="${TOKEN%/}"
    TOKEN="$(python3 - "$URL" <<'PY'
import json, sys, urllib.request
try:
    with urllib.request.urlopen(sys.argv[1] + "/invite", timeout=20) as r:
        print(json.load(r)["invitation"])
except Exception:
    sys.exit(1)
PY
)" || die "impossible de lire l'invitation a l'adresse $URL. Verifie que le serveur du reseau est a jour et en marche, puis relance la meme ligne. Rien n'a ete modifie."
    echo "invitation lue a l'adresse $URL" ;;
esac
# How the invitation compares with the chain a folder of this server holds:
# new (no chain there), same, other, or unreadable / old / newer for the invitation itself.
verdict_for() {
  (cd "$CODE_DIR" && python3 - "$TOKEN" "$1" <<'PY'
import base64, json, sys, zlib
from regam import Genesis, GenesisFormatError
try:
    text = json.loads(zlib.decompress(base64.urlsafe_b64decode(sys.argv[1].strip())))["genesis"]
    invited = json.loads(text)
except Exception:
    print("unreadable")
    raise SystemExit
try:
    Genesis.from_json(text)
except GenesisFormatError as e:
    print("newer" if e.newer else "old")
    raise SystemExit
except Exception:
    print("unreadable")
    raise SystemExit
try:
    current = json.load(open(sys.argv[2]))
except Exception:
    current = None
print("new" if current is None else "same" if invited == current else "other")
PY
  ) || echo unreadable
}
stop_validators() {
  for i in $( (ls -d "$VAL_DIR"/node[0-9]* 2>/dev/null || true) | sed 's#.*/node##') 1 2 3 4; do
    systemctl stop "regam-node@$i" 2>/dev/null || true
    systemctl disable -q "regam-node@$i" 2>/dev/null || true
  done
}
if [ -n "$TOKEN" ]; then
  # The invitation is checked before anything installed here is touched.
  VERDICT="$(verdict_for "$GENESIS")"
  case "$VERDICT" in
    unreadable)
      die "invitation illisible : recopie la ligne entiere, sans coupure. Rien n'a ete modifie." ;;
    old)
      die "cette invitation vient d'une ancienne version de REGAM. Sur le serveur du reseau, mets le code a jour (git pull puis install-vps.sh), refais 'regam invite' et colle ici la nouvelle ligne. Rien n'a ete modifie." ;;
    newer)
      die "cette invitation vient d'une version plus recente de REGAM que le code de ce serveur. Mets d'abord ce serveur a jour : cd $CODE_DIR && git pull   puis recolle la meme ligne. Rien n'a ete modifie." ;;
  esac
fi
if [ -n "$CODE" ]; then
  # ---------------------------------------------------------------- validators
  [ -n "$TOKEN" ] || die "donne l'adresse du reseau puis le code : bash deploy/join-server.sh http://<adresse>:26601 <code>"
  if [ "$VERDICT" = other ] && [ -e "$VAL_DIR/faucet.json" ] && [ "${REGAM_RESET:-0}" != 1 ]; then
    die "ce serveur fait tourner son propre reseau REGAM ($VAL_DIR) : cette ligne est pour le second serveur. Rien n'a ete modifie."
  fi
  # The code is checked against the invitation before anything is replaced.
  (cd "$CODE_DIR" && python3 -m regam adopt --check --token "$TOKEN" --code "$CODE") \
    || die "le code ne va pas avec ce reseau (voir la ligne ci-dessus). Rien n'a ete modifie."
  if [ -d "$VAL_DIR" ] && { [ "$VERDICT" = other ] || [ "${REGAM_RESET:-0}" = 1 ]; }; then
    # The network was created again: the validators of the former one are replaced.
    stop_validators
    rm -rf "$VAL_DIR"
    echo "ce serveur suivait une autre chaine : ses validateurs sont remplaces par ceux de l'invitation"
  fi
  (cd "$CODE_DIR" && python3 -m regam adopt --dir "$VAL_DIR" --token "$TOKEN" --code "$CODE" \
      --base-port "${REGAM_BASE_PORT:-26600}") \
    || die "les validateurs n'ont pas ete installes : voir la ligne ci-dessus."
  if [ -d "$DATA_DIR" ] || [ -e "$UNIT" ]; then
    # This server now votes: the observer node it had is of no use any more.
    systemctl stop regam-observer 2>/dev/null || true
    systemctl disable -q regam-observer 2>/dev/null || true
    rm -rf "$DATA_DIR" "$UNIT"
    echo "ancien noeud observateur retire : ce serveur lance maintenant des validateurs"
  fi
  # Services, firewall and checks are those of every server that runs validators.
  exec env -u REGAM_RESET -u REGAM_SECOND_SERVER bash "$CODE_DIR/deploy/install-vps.sh"
fi
if [ -n "$TOKEN" ] && [ ! -e "$VAL_DIR/faucet.json" ] && [ "$(verdict_for "$VAL_DIR/genesis.json")" = other ]; then
  # This server ran validators of a network that was created again without it.
  stop_validators
  rm -rf "$VAL_DIR"
  echo "ce serveur lancait des validateurs d'une autre chaine : ils sont retires"
fi
if [ "${REGAM_RESET:-0}" = 1 ] && [ -d "$DATA_DIR" ]; then
  systemctl stop regam-observer 2>/dev/null || true
  rm -rf "$DATA_DIR"
  echo "ancien noeud efface"
fi
if [ "$VERDICT" = other ] && [ -d "$DATA_DIR" ]; then
  # An invitation to another chain than the one this node follows replaces the node.
  systemctl stop regam-observer 2>/dev/null || true
  rm -rf "$DATA_DIR"
  echo "ce noeud suivait une autre chaine : il est remplace par celle de l'invitation"
fi
if [ ! -f "$DATA_DIR/config.json" ]; then
  [ -n "$TOKEN" ] || die "donne l'invitation : bash deploy/join-server.sh <invitation>"
  python3 - "$P2P_PORT" "$RPC_PORT" <<'PY' || die "ports deja utilises ; relance avec REGAM_P2P_PORT=27700 REGAM_RPC_PORT=27701 devant la commande"
import socket, sys
busy = []
for port in map(int, sys.argv[1:]):
    s = socket.socket()
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)   # only a live listener blocks
    try:
        s.bind(("127.0.0.1", port))
    except OSError:
        busy.append(port)
    finally:
        s.close()
if busy:
    print("ports occupes :", *busy)
    sys.exit(1)
PY
  (cd "$CODE_DIR" && python3 -m regam join --home "$DATA_DIR" --token "$TOKEN" \
      --p2p-port "$P2P_PORT" --rpc-port "$RPC_PORT")
else
  compatible "$DATA_DIR/genesis.json" || die "cette version change les regles de la chaine : ce noeud suit une ancienne chaine. Relance avec REGAM_RESET=1 devant 'bash' et une nouvelle invitation : REGAM_RESET=1 bash deploy/join-server.sh <invitation>. Rien n'a ete modifie."
  RPC_PORT="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["rpc_port"])' "$DATA_DIR/config.json")"
  echo "noeud existant conserve ($DATA_DIR)"
fi
chown -R "$RUN_USER:$RUN_USER" "$DATA_DIR"

step "4/4 Service et verification"
sed -e "s#@CODE_DIR@#$CODE_DIR#g" -e "s#@DATA_DIR@#$DATA_DIR#g" \
    "$CODE_DIR/deploy/regam-observer.service" > "$UNIT"
if [ ! -e /usr/local/bin/regam ] || grep -q "regam-observer" /usr/local/bin/regam; then
  cat > /usr/local/bin/regam <<WRAP
#!/bin/sh
# Raccourci vers le noeud observateur (regam-observer) : "regam status", "regam balance ..."
export REGAM_RPC="\${REGAM_RPC:-http://127.0.0.1:$RPC_PORT}"
cd "$CODE_DIR" && exec python3 -m regam "\$@"
WRAP
  chmod 755 /usr/local/bin/regam
fi
systemctl daemon-reload
systemctl enable -q regam-observer
systemctl restart regam-observer

PEERS=""; H1=""; H2=""
for _ in $(seq 1 20); do          # up to 40 s to connect and catch up
  sleep 2
  if ! systemctl is-active --quiet regam-observer; then
    journalctl -u regam-observer -n 30 --no-pager || true
    die "le noeud n'a pas demarre (voir les lignes ci-dessus)"
  fi
  PEERS="$(field pairs)"; H1="$(field hauteur)"
  [ -n "$PEERS" ] && [ "$PEERS" -ge 1 ] && [ -n "$H1" ] && [ "$H1" -ge 1 ] && break
done
if [ -z "$PEERS" ] || [ "$PEERS" -lt 1 ]; then
  journalctl -u regam-observer -n 15 --no-pager || true
  die "aucun noeud du reseau n'a repondu : verifie que les ports P2P du reseau sont ouverts (pare-feu du serveur et de l'hebergeur)"
fi
sleep 8
H2="$(field hauteur)"
node_status
if [ -z "$H1" ] || [ -z "$H2" ] || [ "$H2" -le "$H1" ]; then
  die "connecte a $PEERS noeud(s) mais la chaine n'avance pas ici (hauteur $H1 puis $H2)"
fi

printf '\n==================================================================\n'
printf ' NOEUD OBSERVATEUR RELIE AU RESEAU : %s noeuds connectes\n' "$PEERS"
printf ' Hauteur %s -> %s en 8 secondes, chaque bloc verifie ici\n' "$H1" "$H2"
printf ' Commandes : regam status\n'
printf '             journalctl -u regam-observer -f\n'
printf '==================================================================\n'
