#!/usr/bin/env bash
# REGAM Blockchain - installe ou met a jour les noeuds REGAM de ce serveur (systemd).
#
#   bash deploy/install-vps.sh
#       la premiere fois : cree un testnet de 4 validateurs sur ce serveur ;
#       ensuite : met a jour le code des noeuds de ce serveur en gardant la chaine
#   REGAM_RESET=1 bash deploy/install-vps.sh
#       efface la chaine et repart d'une nouvelle genese
#   REGAM_RESET=1 REGAM_SECOND_SERVER=2 bash deploy/install-vps.sh
#       nouvelle genese dont 2 des 4 validateurs tourneront sur un second serveur. La chaine
#       demarre quand ce second serveur les a lances, avec deploy/join-server.sh et le code
#       affiche a la fin (ou celui donne ici par REGAM_CODE=...)
#   REGAM_BASE_PORT=27600 bash deploy/install-vps.sh   si les ports 26600-26607 sont pris
#
# Le script peut etre relance sans risque. Sur un second serveur, il met a jour les
# validateurs que deploy/join-server.sh y a installes.
set -euo pipefail

CODE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DATA_DIR="${REGAM_DATA:-/var/lib/regam}"
BASE_PORT="${REGAM_BASE_PORT:-26600}"
REMOTE="${REGAM_SECOND_SERVER:-0}"
VALIDATORS=4
RUN_USER=regam
UNIT=/etc/systemd/system/regam-node@.service

step() { printf '\n== %s\n' "$*"; }
die()  { printf '\nERREUR : %s\n' "$*" >&2; exit 1; }
node_status() { (cd "$CODE_DIR" && python3 -m regam status --rpc "http://127.0.0.1:$1" 2>/dev/null) || true; }
height_of()   { node_status "$1" | sed -n 's/^hauteur \([0-9]*\).*/\1/p'; }
peers_of()    { node_status "$1" | sed -n 's/.*pairs \([0-9]*\).*/\1/p' | head -1; }
# The nodes installed on this server, by number.
node_ids()    { (ls -d "$DATA_DIR"/node[0-9]* 2>/dev/null || true) | sed 's#.*/node##' | sort -n | tr '\n' ' '; }
# Can this version of the code read the chain that is already on disk?
compatible()  { (cd "$CODE_DIR" && python3 -c 'import sys; from regam import Genesis; Genesis.from_json(open(sys.argv[1]).read())' "$1") >/dev/null 2>&1; }

[ "$(id -u)" = 0 ] || die "lance ce script en root"
command -v systemctl >/dev/null || die "systemd est requis"
command -v python3 >/dev/null || die "python3 est absent"
python3 -c 'import sys; sys.exit(sys.version_info < (3, 10))' \
  || die "Python 3.10 ou plus recent est requis (trouve : $(python3 -V 2>&1))"
case "$CODE_DIR" in /root/*|/home/*) die "place le code hors de /root et /home (par exemple /opt/regam)";; esac
case "$REMOTE" in 0|1|2|3) ;; *) die "REGAM_SECOND_SERVER vaut 1, 2 ou 3 : le nombre de validateurs (sur $VALIDATORS) laisses au second serveur";; esac

step "1/5 Dependance Python : cryptography post-quantique"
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

step "2/5 Utilisateur systeme '$RUN_USER'"
id "$RUN_USER" >/dev/null 2>&1 \
  || useradd --system --no-create-home --home-dir "$DATA_DIR" --shell /usr/sbin/nologin "$RUN_USER"
echo "ok"

step "3/5 Reseau"
CODE=""
if [ "${REGAM_RESET:-0}" = 1 ] && [ -d "$DATA_DIR" ]; then
  for i in $(node_ids) $(seq 1 $VALIDATORS); do systemctl stop "regam-node@$i" 2>/dev/null || true; done
  rm -rf "$DATA_DIR"
  echo "ancienne chaine effacee"
fi
if [ ! -f "$DATA_DIR/genesis.json" ]; then
  python3 - "$BASE_PORT" $((2 * (VALIDATORS - REMOTE))) <<'PY' || die "des ports sont deja utilises ; relance avec REGAM_BASE_PORT=27600 devant la commande"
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
  SPLIT=()
  if [ "$REMOTE" != 0 ]; then
    # Both servers derive the keys of the second server's validators from this code.
    CODE="${REGAM_CODE:-$(cd "$CODE_DIR" && python3 -m regam code)}"
    SPLIT=(--remote "$REMOTE" --code "$CODE")
  fi
  (cd "$CODE_DIR" && python3 -m regam init --dir "$DATA_DIR" --validators $VALIDATORS \
      --host 127.0.0.1 --listen 0.0.0.0 --base-port "$BASE_PORT" --public-status ${SPLIT[@]+"${SPLIT[@]}"}) \
    || die "le reseau n'a pas ete cree (voir la ligne ci-dessus). Rien n'a ete installe."
else
  compatible "$DATA_DIR/genesis.json" || die "cette version change les regles de la chaine : la chaine actuelle ne peut pas etre reprise. Relance la meme commande avec REGAM_RESET=1 devant 'bash' pour repartir d'une nouvelle genese (la chaine d'essai actuelle sera effacee). Rien n'a ete modifie, les noeuds actuels tournent toujours."
  [ "$REMOTE" = 0 ] || die "REGAM_SECOND_SERVER ne vaut que pour une nouvelle genese : ajoute REGAM_RESET=1 devant (la chaine d'essai actuelle sera effacee). Rien n'a ete modifie, les noeuds actuels tournent toujours."
  echo "chaine existante conservee ($DATA_DIR)"
fi
NODES="$(node_ids)"
[ -n "$NODES" ] || die "aucun noeud dans $DATA_DIR"
# What the configuration of the nodes says: ports, and which ones face the Internet.
eval "$(python3 - "$DATA_DIR" $NODES <<'PY'
import json, os, sys
directory, ids = sys.argv[1], [int(i) for i in sys.argv[2:]]
status = tx = ""
to_open = []
for i in ids:
    with open(os.path.join(directory, f"node{i}", "config.json")) as f:
        c = json.load(f)
    print(f"RPC_{i}={int(c['rpc_port'])}")
    if c.get("listen_host") != "127.0.0.1":
        to_open.append(int(c["p2p_port"]))
    if c.get("rpc_host") == "0.0.0.0" and not status:
        status = int(c["rpc_port"])
        to_open.append(status)
    if c.get("rpc_allow_tx", True) and not tx:
        tx = int(c["rpc_port"])
with open(os.path.join(directory, "genesis.json")) as f:
    total = len(json.load(f)["validators"])
print(f"STATUS_PORT={status}")
print(f"TX_PORT={tx}")
print(f"OPEN_PORTS='{' '.join(map(str, to_open))}'")
print(f"TOTAL={total}")
PY
)"
LOCAL="$(echo $NODES | wc -w)"
chown -R "$RUN_USER:$RUN_USER" "$DATA_DIR"
if [ -e "$DATA_DIR/faucet.json" ]; then
  # The keys of the funds are not needed by the nodes: root only.
  chown -R root:root "$DATA_DIR/faucet.json" "$DATA_DIR/fonds"
  chmod 600 "$DATA_DIR/faucet.json"
  chmod 700 "$DATA_DIR/fonds"
fi
[ "$LOCAL" = "$TOTAL" ] || echo "validateurs sur ce serveur : noeuds $NODES(sur $TOTAL, les autres sur un autre serveur)"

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
for i in $(seq 1 $VALIDATORS); do
  # A validator that now runs on another server no longer starts here.
  case " $NODES" in *" $i "*) ;; *)
    systemctl stop "regam-node@$i" 2>/dev/null || true
    systemctl disable -q "regam-node@$i" 2>/dev/null || true ;;
  esac
done
BEFORE="$(height_of "$TX_PORT")"   # empty on a first install: no node is running yet
for i in $NODES; do
  systemctl enable -q "regam-node@$i"
  systemctl restart "regam-node@$i"
  if [ -n "$BEFORE" ] && [ "$BEFORE" -gt 0 ]; then
    # An update restarts the validators one at a time. Wait until this one has read
    # its chain again before stopping the next: the others stay at work.
    eval "PORT=\$RPC_$i"
    for _ in $(seq 1 30); do
      H="$(height_of "$PORT")"
      if [ -n "$H" ] && [ "$H" -ge "$BEFORE" ]; then break; fi
      sleep 1
    done
    sleep 2
  fi
done
if [ -z "$OPEN_PORTS" ]; then
  echo "aucun port a ouvrir : ces noeuds se connectent eux-memes a l'autre serveur"
elif command -v ufw >/dev/null && ufw status 2>/dev/null | grep -q "Status: active"; then
  for p in $OPEN_PORTS; do ufw allow "$p/tcp" >/dev/null; done
  echo "pare-feu ufw : ports ouverts ( $OPEN_PORTS )"
elif command -v firewall-cmd >/dev/null && firewall-cmd --state >/dev/null 2>&1; then
  for p in $OPEN_PORTS; do firewall-cmd -q --permanent --add-port="$p/tcp"; done
  firewall-cmd -q --reload
  echo "pare-feu firewalld : ports ouverts ( $OPEN_PORTS )"
else
  echo "aucun pare-feu actif sur le serveur"
fi

step "5/5 Verification"
sleep 10
for i in $NODES; do
  if ! systemctl is-active --quiet "regam-node@$i"; then
    journalctl -u "regam-node@$i" -n 30 --no-pager || true
    die "le noeud $i n'a pas demarre (voir les lignes ci-dessus)"
  fi
done
FIRST="${NODES%% *}"
IP="$( (ip -4 route get 1.1.1.1 2>/dev/null || true) | sed -n 's/.* src \([0-9.]*\).*/\1/p' | head -1)"
[ -n "$IP" ] || IP="$( (hostname -I 2>/dev/null || true) | awk '{print $1}')"
if [ -n "$STATUS_PORT" ]; then
  # Leave the invitation with the nodes: another server then joins with the address alone.
  (cd "$CODE_DIR" && python3 -m regam invite --dir "$DATA_DIR" --host "${IP:-127.0.0.1}" --save >/dev/null) \
    && chown "$RUN_USER:$RUN_USER" "$DATA_DIR"/node*/invitation.txt \
    || echo "invitation non enregistree : utilise 'regam invite' pour relier un autre serveur"
fi
H1="$(height_of "$TX_PORT")"
sleep 8
H2="$(height_of "$TX_PORT")"
PEERS="$(peers_of "$TX_PORT")"
if [ "$LOCAL" != "$TOTAL" ] && [ "${H2:-}" = 0 ] && [ "${PEERS:-0}" -ge $((TOTAL - 1)) ]; then
  # Every validator of both servers is connected: the first block is a matter of seconds.
  for _ in $(seq 1 30); do
    sleep 2
    H1="$(height_of "$TX_PORT")"
    [ -n "$H1" ] && [ "$H1" -gt 0 ] && break
  done
  sleep 8
  H2="$(height_of "$TX_PORT")"
fi
node_status "$TX_PORT"
if [ -z "$H1" ] || [ -z "$H2" ]; then
  journalctl -u "regam-node@$FIRST" -n 20 --no-pager || true
  die "les noeuds tournent mais ne repondent pas"
fi
if [ "$H2" -le "$H1" ] && [ "$LOCAL" != "$TOTAL" ] && [ "$H2" = 0 ] && [ -n "$STATUS_PORT" ]; then
  # The chain has not started: it takes more than two thirds of the votes to write a
  # block, and the validators of the second server are not running yet.
  JOIN="cd /opt/regam && git pull --ff-only && bash deploy/join-server.sh http://${IP:-IP_DE_CE_SERVEUR}:$STATUS_PORT ${CODE:-LE_CODE}"
  printf '\n==================================================================\n'
  printf ' REGAM : %s VALIDATEURS SUR %s EN MARCHE ICI, EN ATTENTE DU SECOND SERVEUR\n' "$LOCAL" "$TOTAL"
  printf ' La chaine demarre des que les %s autres tournent sur le second serveur.\n' "$((TOTAL - LOCAL))"
  printf ' Sur le second serveur, en root (la ligne entiere) :\n'
  printf '   %s\n' "$JOIN"
  [ -n "$CODE" ] || printf ' (LE_CODE : celui donne a la creation de ce reseau)\n'
  printf ' Page en direct : http://%s:%s/   (hauteur 0 jusque-la)\n' "${IP:-IP_DE_CE_SERVEUR}" "$STATUS_PORT"
  printf '==================================================================\n'
  exit 0
fi
if [ "$H2" -le "$H1" ]; then
  journalctl -u "regam-node@$FIRST" -n 20 --no-pager || true
  if [ "$LOCAL" = "$TOTAL" ]; then
    die "les noeuds tournent mais la chaine n'avance pas (hauteur $H1 puis $H2)"
  elif [ "${PEERS:-0}" -lt $((TOTAL - 1)) ]; then
    die "la chaine n'avance pas (hauteur $H1 puis $H2) : les validateurs de l'autre serveur ne sont pas tous connectes (${PEERS:-0} noeuds connectes sur $((TOTAL - 1))). Verifie que l'autre serveur est en marche et que les ports P2P du premier serveur sont ouverts (pare-feu du serveur et de l'hebergeur), puis relance cette meme ligne. Si le reseau a ete recree sur le premier serveur, c'est la ligne de deploy/join-server.sh, avec le code, qu'il faut relancer ici."
  else
    die "les validateurs des deux serveurs sont connectes mais la chaine n'avance pas (hauteur $H1 puis $H2)"
  fi
fi

printf '\n==================================================================\n'
printf ' REGAM TESTNET EN MARCHE : hauteur %s -> %s en 8 secondes (un bloc toutes les 2 s)\n' "$H1" "$H2"
[ "$LOCAL" = "$TOTAL" ] || printf ' Validateurs sur ce serveur : noeuds %s(sur %s, les autres sur un autre serveur)\n' "$NODES" "$TOTAL"
if [ -n "$STATUS_PORT" ]; then
  printf ' Page en direct : http://%s:%s/\n' "${IP:-IP_DU_SERVEUR}" "$STATUS_PORT"
  printf ' Relier un serveur observateur (la ligne entiere, sur cet autre serveur) :\n'
  printf '   cd /opt/regam && git pull --ff-only && bash deploy/join-server.sh http://%s:%s\n' "${IP:-IP_DU_SERVEUR}" "$STATUS_PORT"
fi
printf ' Commandes      : regam status\n'
printf '                  journalctl -u regam-node@%s -f\n' "$FIRST"
printf '==================================================================\n'
