#!/usr/bin/env bash
# REGAM Blockchain - installe un testnet de 4 validateurs sur un serveur Linux (systemd).
#
#   bash deploy/install-vps.sh              installe, ou met a jour le code en gardant la chaine
#   REGAM_RESET=1 bash deploy/install-vps.sh    efface la chaine et repart d'une nouvelle genese
#   REGAM_BASE_PORT=27600 bash deploy/install-vps.sh   si les ports 26600-26607 sont pris
#
# Le script peut etre relance sans risque.
set -euo pipefail

CODE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DATA_DIR="${REGAM_DATA:-/var/lib/regam}"
BASE_PORT="${REGAM_BASE_PORT:-26600}"
VALIDATORS=4
RUN_USER=regam
UNIT=/etc/systemd/system/regam-node@.service

step() { printf '\n== %s\n' "$*"; }
die()  { printf '\nERREUR : %s\n' "$*" >&2; exit 1; }
node_status() { (cd "$CODE_DIR" && python3 -m regam status --rpc "http://127.0.0.1:$1" 2>/dev/null) || true; }
height_of()   { node_status "$1" | sed -n 's/^hauteur \([0-9]*\).*/\1/p'; }
# Can this version of the code read the chain that is already on disk?
compatible()  { (cd "$CODE_DIR" && python3 -c 'import sys; from regam import Genesis; Genesis.from_json(open(sys.argv[1]).read())' "$1") >/dev/null 2>&1; }

[ "$(id -u)" = 0 ] || die "lance ce script en root"
command -v systemctl >/dev/null || die "systemd est requis"
command -v python3 >/dev/null || die "python3 est absent"
python3 -c 'import sys; sys.exit(sys.version_info < (3, 10))' \
  || die "Python 3.10 ou plus recent est requis (trouve : $(python3 -V 2>&1))"
case "$CODE_DIR" in /root/*|/home/*) die "place le code hors de /root et /home (par exemple /opt/regam)";; esac

step "1/5 Dependance Python : cryptography"
if ! python3 -c 'import cryptography' 2>/dev/null; then
  if command -v apt-get >/dev/null; then
    export DEBIAN_FRONTEND=noninteractive
    apt-get update -qq
    apt-get install -y -qq python3-cryptography
  elif command -v dnf >/dev/null; then
    dnf install -y -q python3-cryptography
  else
    die "installe le paquet Python 'cryptography' puis relance"
  fi
fi
python3 -c 'import cryptography; print("cryptography", cryptography.__version__)'

step "2/5 Utilisateur systeme '$RUN_USER'"
id "$RUN_USER" >/dev/null 2>&1 \
  || useradd --system --no-create-home --home-dir "$DATA_DIR" --shell /usr/sbin/nologin "$RUN_USER"
echo "ok"

step "3/5 Reseau"
if [ "${REGAM_RESET:-0}" = 1 ] && [ -d "$DATA_DIR" ]; then
  for i in $(seq 1 $VALIDATORS); do systemctl stop "regam-node@$i" 2>/dev/null || true; done
  rm -rf "$DATA_DIR"
  echo "ancienne chaine effacee"
fi
if [ ! -f "$DATA_DIR/genesis.json" ]; then
  python3 - "$BASE_PORT" $((2 * VALIDATORS)) <<'PY' || die "des ports sont deja utilises ; relance avec REGAM_BASE_PORT=27600 devant la commande"
import socket, sys
base, count = int(sys.argv[1]), int(sys.argv[2])
busy = []
for port in range(base, base + count):
    s = socket.socket()
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)   # only a live listener blocks
    try:
        s.bind(("0.0.0.0", port))
    except OSError:
        busy.append(port)
    finally:
        s.close()
if busy:
    print("ports occupes :", *busy)
    sys.exit(1)
PY
  mkdir -p "$DATA_DIR"
  (cd "$CODE_DIR" && python3 -m regam init --dir "$DATA_DIR" --validators $VALIDATORS \
      --host 127.0.0.1 --listen 0.0.0.0 --base-port "$BASE_PORT" --public-status)
else
  compatible "$DATA_DIR/genesis.json" || die "cette version change les regles de la chaine : la chaine actuelle ne peut pas etre reprise. Relance la meme commande avec REGAM_RESET=1 devant 'bash' pour repartir d'une nouvelle genese (la chaine d'essai actuelle sera effacee). Rien n'a ete modifie, les noeuds actuels tournent toujours."
  BASE_PORT="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["p2p_port"])' "$DATA_DIR/node1/config.json")"
  echo "chaine existante conservee ($DATA_DIR, ports a partir de $BASE_PORT)"
fi
chown -R "$RUN_USER:$RUN_USER" "$DATA_DIR"
# The keys of the funds are not needed by the nodes: root only.
chown -R root:root "$DATA_DIR/faucet.json" "$DATA_DIR/fonds"
chmod 600 "$DATA_DIR/faucet.json"
chmod 700 "$DATA_DIR/fonds"
STATUS_PORT=$((BASE_PORT + 1))
TX_PORT=$((BASE_PORT + 3))

step "4/5 Services"
sed -e "s#@CODE_DIR@#$CODE_DIR#g" -e "s#@DATA_DIR@#$DATA_DIR#g" \
    "$CODE_DIR/deploy/regam-node@.service" > "$UNIT"
cat > /usr/local/bin/regam <<WRAP
#!/bin/sh
# Raccourci : "regam status", "regam send ...", "regam invite"
export REGAM_RPC="\${REGAM_RPC:-http://127.0.0.1:$TX_PORT}"
export REGAM_DIR="\${REGAM_DIR:-$DATA_DIR}"
cd "$CODE_DIR" && exec python3 -m regam "\$@"
WRAP
chmod 755 /usr/local/bin/regam
systemctl daemon-reload
PORTS=""
BEFORE="$(height_of "$TX_PORT")"   # empty on a first install: no node is running yet
for i in $(seq 1 $VALIDATORS); do
  systemctl enable -q "regam-node@$i"
  systemctl restart "regam-node@$i"
  PORTS="$PORTS $((BASE_PORT + 2 * (i - 1)))"
  if [ -n "$BEFORE" ]; then
    # An update restarts the validators one at a time. Wait until this one has read
    # its chain again before stopping the next: three of the four stay at work.
    for _ in $(seq 1 30); do
      H="$(height_of $((BASE_PORT + 2 * (i - 1) + 1)))"
      if [ -n "$H" ] && [ "$H" -ge "$BEFORE" ]; then break; fi
      sleep 1
    done
    sleep 2
  fi
done
PORTS="$PORTS $STATUS_PORT"
if command -v ufw >/dev/null && ufw status 2>/dev/null | grep -q "Status: active"; then
  for p in $PORTS; do ufw allow "$p/tcp" >/dev/null; done
  echo "pare-feu ufw : ports ouverts ($PORTS )"
elif command -v firewall-cmd >/dev/null && firewall-cmd --state >/dev/null 2>&1; then
  for p in $PORTS; do firewall-cmd -q --permanent --add-port="$p/tcp"; done
  firewall-cmd -q --reload
  echo "pare-feu firewalld : ports ouverts ($PORTS )"
else
  echo "aucun pare-feu actif sur le serveur"
fi

step "5/5 Verification"
sleep 10
for i in $(seq 1 $VALIDATORS); do
  if ! systemctl is-active --quiet "regam-node@$i"; then
    journalctl -u "regam-node@$i" -n 30 --no-pager || true
    die "le noeud $i n'a pas demarre (voir les lignes ci-dessus)"
  fi
done
H1="$(height_of "$TX_PORT")"
sleep 8
H2="$(height_of "$TX_PORT")"
node_status "$TX_PORT"
if [ -z "$H1" ] || [ -z "$H2" ] || [ "$H2" -le "$H1" ]; then
  journalctl -u "regam-node@1" -n 20 --no-pager || true
  die "les noeuds tournent mais la chaine n'avance pas (hauteur $H1 puis $H2)"
fi
IP="$( (ip -4 route get 1.1.1.1 2>/dev/null || true) | sed -n 's/.* src \([0-9.]*\).*/\1/p' | head -1)"
[ -n "$IP" ] || IP="$( (hostname -I 2>/dev/null || true) | awk '{print $1}')"

# Leave the invitation with the nodes: another server then joins with the address alone.
(cd "$CODE_DIR" && python3 -m regam invite --dir "$DATA_DIR" --host "${IP:-127.0.0.1}" --save >/dev/null) \
  && chown "$RUN_USER:$RUN_USER" "$DATA_DIR"/node*/invitation.txt \
  || echo "invitation non enregistree : utilise 'regam invite' pour relier un autre serveur"

printf '\n==================================================================\n'
printf ' REGAM TESTNET EN MARCHE : hauteur %s -> %s en 8 secondes (un bloc toutes les 2 s)\n' "$H1" "$H2"
printf ' Page en direct : http://%s:%s/\n' "${IP:-IP_DU_SERVEUR}" "$STATUS_PORT"
printf ' Relier un autre serveur (la ligne entiere, sur cet autre serveur) :\n'
printf '   cd /opt/regam && git pull --ff-only && bash deploy/join-server.sh http://%s:%s\n' "${IP:-IP_DU_SERVEUR}" "$STATUS_PORT"
printf ' Commandes      : regam status\n'
printf '                  journalctl -u regam-node@1 -f\n'
printf '==================================================================\n'
