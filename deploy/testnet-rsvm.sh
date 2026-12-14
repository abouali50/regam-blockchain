#!/usr/bin/env bash
# REGAM Blockchain - testnet de la REGAM Smart Virtual Machine (RSVM) sur ce serveur.
#
#   bash deploy/testnet-rsvm.sh
#       la premiere fois : cree un testnet de 4 validateurs avec les contrats actifs, et
#       y deploie les deux exemples (compteur, coffre) ; ensuite : met le code a jour en
#       gardant la chaine
#   RSVM_RESET=1 bash deploy/testnet-rsvm.sh
#       efface la chaine d'essai et repart d'une nouvelle genese
#
# Ce testnet vit entierement a cote du mainnet et ne le touche pas :
#   code      /opt/regam-rsvm          (le mainnet : /opt/regam)
#   donnees   /var/lib/regam-rsvm      (le mainnet : /var/lib/regam)
#   services  rsvm-node@1 ... @4       (le mainnet : regam-node@N, regam-validator)
#   ports     27600 - 27607            (le mainnet : 26600 - 26607)
#   commande  rsvm ...                 (le mainnet : regam ...)
# Le script refuse de tourner depuis /opt/regam ou vers /var/lib/regam.
#
# Auteur : Aziz Mernissi
set -euo pipefail

CODE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DATA_DIR="${RSVM_DATA:-/var/lib/regam-rsvm}"
BASE_PORT="${RSVM_BASE_PORT:-27600}"
VALIDATORS=4
RUN_USER=regam
UNIT=/etc/systemd/system/rsvm-node@.service
CMD=/usr/local/bin/rsvm
# La passerelle publique du testnet, si elle a ete installee (deploy/testnet-rsvm-https.sh) :
# elle sert les pages en HTTPS. Elle suit les mises a jour et les remises a zero d'ici.
PUBLIC_DIR="${RSVM_PUBLIC_DATA:-/var/lib/regam-rsvm-public}"
PUBLIC_UNIT=/etc/systemd/system/rsvm-public.service
PUBLIC_P2P="${RSVM_PUBLIC_P2P_PORT:-27620}"
PUBLIC_RPC="${RSVM_PUBLIC_RPC_PORT:-27621}"

step() { printf '\n== %s\n' "$*"; }
die()  { printf '\nERREUR : %s\n' "$*" >&2; exit 1; }
node_status() { (cd "$CODE_DIR" && python3 -m regam status --rpc "http://127.0.0.1:$1" 2>/dev/null) || true; }
height_of()   { node_status "$1" | sed -n 's/^hauteur \([0-9]*\).*/\1/p'; }
node_ids()    { (ls -d "$DATA_DIR"/node[0-9]* 2>/dev/null || true) | sed 's#.*/node##' | sort -n | tr '\n' ' '; }
# La chaine d'essai existante est-elle relisible par ce code ? La genese doit se lire, et
# les blocs deja ecrits doivent suivre les regles que ce code leur applique (par exemple la
# racine des recus dans l'en-tete, RSVM v0.1 : une chaine creee avant ne se relit pas).
compatible()  { (cd "$CODE_DIR" && python3 - "$1" "$DATA_DIR" <<'PY'
import glob, os, sys
from regam import Blockchain, Genesis
from regam.block import Block
from regam.storage import SqliteStore
from regam.transaction import TICKET, ticket_len
from regam.upgrades import CONTRACT_RECEIPTS, POLW2
genesis = Genesis.from_json(open(sys.argv[1]).read())
rules = Blockchain(genesis).state.activations
first, polw2 = rules[CONTRACT_RECEIPTS], rules[POLW2]
for db in glob.glob(os.path.join(sys.argv[2], "node*", "chain.db")):
    store = SqliteStore(db)
    for height in {1, store.height()} - {0}:
        header = Block.decode(store.get(height)[0]).header
        if (header.rsvm_root is not None) != (height >= first):
            sys.exit(1)
    # mining version 2 (POLW2): tickets of the old form in the first epochs
    for height in range(1, min(store.height(), 3 * genesis.params.epoch_blocks) + 1):
        for tx in Block.decode(store.get(height)[0]).txs:
            if tx.kind == TICKET and len(tx.payload) != ticket_len(genesis.params, height >= polw2):
                sys.exit(1)
PY
) >/dev/null 2>&1; }

# Le numero de reseau de la chaine d'essai (il est dans chaque signature). Une chaine
# d'essai qui porte le numero du mainnet est dangereuse : ce qui y est signe vaut aussi
# sur le mainnet. number_of rend ce numero ; own_number dit s'il est bien le sien seul.
number_of()   { python3 -c "import json,sys; print(json.load(open(sys.argv[1]))['params']['chain_id'])" "$1" 2>/dev/null || true; }
own_number()  { (cd "$CODE_DIR" && python3 -c "
import json, sys
from regam.upgrades import reserved_number
sys.exit(1 if reserved_number(json.load(open(sys.argv[1]))['params']['chain_id']) else 0)" "$1"); }

[ "$(id -u)" = 0 ] || die "lance ce script en root"
command -v systemctl >/dev/null || die "systemd est requis"
command -v python3 >/dev/null || die "python3 est absent"
python3 -c 'import sys; sys.exit(sys.version_info < (3, 10))' \
  || die "Python 3.10 ou plus recent est requis (trouve : $(python3 -V 2>&1))"
case "$CODE_DIR" in /root/*|/home/*) die "place le code hors de /root et /home (par exemple /opt/regam-rsvm)";; esac
[ "$CODE_DIR" != /opt/regam ] || die "ce script ne doit pas tourner depuis le code du mainnet (/opt/regam) : clone la branche dans /opt/regam-rsvm"
[ "$DATA_DIR" != /var/lib/regam ] || die "les donnees du testnet RSVM ne peuvent pas etre celles du mainnet"
(cd "$CODE_DIR" && python3 -c 'import regam.rsvm') 2>/dev/null \
  || die "ce code n'a pas la RSVM : dans $CODE_DIR, lance 'git checkout main' puis relance"

step "1/6 Dependance Python : cryptography post-quantique"
if ! python3 -c 'from cryptography.hazmat.primitives.asymmetric import mldsa, mlkem; mldsa.MLDSA65PrivateKey.generate(); mlkem.MLKEM768PrivateKey.generate()' 2>/dev/null; then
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
fi
python3 -c 'import cryptography; print("cryptography", cryptography.__version__, "- ML-DSA-65 disponible")'

step "2/6 Utilisateur systeme '$RUN_USER'"
id "$RUN_USER" >/dev/null 2>&1 \
  || useradd --system --no-create-home --home-dir "$DATA_DIR" --shell /usr/sbin/nologin "$RUN_USER"
echo "ok"

step "3/6 Reseau d'essai (contrats actifs des le premier bloc)"
if [ "${RSVM_RESET:-0}" = 1 ] && [ -d "$DATA_DIR" ]; then
  for i in $(seq 1 $VALIDATORS); do systemctl stop "rsvm-node@$i" 2>/dev/null || true; done
  if [ -f "$PUBLIC_UNIT" ]; then
    # The gateway follows the old chain: keep its ports, drop its copy of that chain.
    systemctl stop rsvm-public 2>/dev/null || true
    PORTS="$(python3 -c "import json; c = json.load(open('$PUBLIC_DIR/config.json')); print(c['p2p_port'], c['rpc_port'])" 2>/dev/null || true)"
    [ -z "$PORTS" ] || { PUBLIC_P2P="${PORTS% *}"; PUBLIC_RPC="${PORTS#* }"; }
    # The tap of the old chain (deploy/testnet-robinet.sh) goes with it: said at the end.
    if grep -q '"faucet"' "$PUBLIC_DIR/config.json" 2>/dev/null; then TAP_LOST=1; fi
    rm -rf "$PUBLIC_DIR"
  fi
  rm -rf "$DATA_DIR"
  echo "ancienne chaine d'essai effacee"
fi
if [ ! -f "$DATA_DIR/genesis.json" ]; then
  python3 - "$BASE_PORT" $((2 * VALIDATORS)) <<'PY' || die "des ports sont deja utilises ; relance avec RSVM_BASE_PORT=28600 devant la commande"
import socket, sys
base, count = int(sys.argv[1]), int(sys.argv[2])
busy = []
for port in range(base, base + count):
    s = socket.socket()
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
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
  (cd "$CODE_DIR" && python3 -m regam init --dir "$DATA_DIR" --validators $VALIDATORS \
      --host 127.0.0.1 --listen 127.0.0.1 --base-port "$BASE_PORT" --public-status) \
    || die "le reseau n'a pas ete cree (voir la ligne ci-dessus). Rien n'a ete installe."
  NEW=1
else
  own_number "$DATA_DIR/genesis.json" || die "cette chaine d'essai porte le numero de reseau du mainnet ($(number_of "$DATA_DIR/genesis.json")) : ce qui est signe ici vaudrait aussi sur le mainnet. Relance avec RSVM_RESET=1 devant 'bash' : la nouvelle chaine d'essai aura son propre numero (ses pools et ses RGC d'essai repartent de zero). Rien n'a ete modifie."
  compatible "$DATA_DIR/genesis.json" || die "cette version change les regles de la chaine d'essai : relance avec RSVM_RESET=1 devant 'bash' pour repartir d'une nouvelle genese. Rien n'a ete modifie."
  echo "chaine d'essai existante conservee ($DATA_DIR)"
  NEW=0
fi
NODES="$(node_ids)"
[ -n "$NODES" ] || die "aucun noeud dans $DATA_DIR"
eval "$(python3 - "$DATA_DIR" $NODES <<'PY'
import json, os, sys
directory, ids = sys.argv[1], [int(i) for i in sys.argv[2:]]
status = tx = ""
for i in ids:
    with open(os.path.join(directory, f"node{i}", "config.json")) as f:
        c = json.load(f)
    print(f"RPC_{i}={int(c['rpc_port'])}")
    if c.get("rpc_host") == "0.0.0.0" and not status:
        status = int(c["rpc_port"])
    if c.get("rpc_allow_tx", True) and not tx:
        tx = int(c["rpc_port"])
print(f"STATUS_PORT={status}")
print(f"TX_PORT={tx}")
PY
)"
chown -R "$RUN_USER:$RUN_USER" "$DATA_DIR"
chown -R root:root "$DATA_DIR/faucet.json" "$DATA_DIR/fonds"
chmod 600 "$DATA_DIR/faucet.json"
chmod 700 "$DATA_DIR/fonds"

step "4/6 Services rsvm-node@1 ... @$VALIDATORS"
sed -e "s#@CODE_DIR@#$CODE_DIR#g" -e "s#@DATA_DIR@#$DATA_DIR#g" \
    -e "s#Description=REGAM Blockchain - noeud#Description=REGAM Blockchain - testnet RSVM, noeud#" \
    "$CODE_DIR/deploy/regam-node@.service" > "$UNIT"
cat > "$CMD" <<WRAP
#!/bin/sh
# Raccourci du testnet RSVM : "rsvm status", "rsvm contract-deploy ...", "rsvm contract ..."
export REGAM_RPC="\${REGAM_RPC:-http://127.0.0.1:$TX_PORT}"
export REGAM_DIR="\${REGAM_DIR:-$DATA_DIR}"
cd "$CODE_DIR" && exec python3 -m regam "\$@"
WRAP
chmod 755 "$CMD"
systemctl daemon-reload
BEFORE="$(height_of "$TX_PORT")"
for i in $NODES; do
  systemctl enable -q "rsvm-node@$i"
  systemctl restart "rsvm-node@$i"
  if [ -n "$BEFORE" ] && [ "$BEFORE" -gt 0 ]; then
    eval "PORT=\$RPC_$i"
    for _ in $(seq 1 30); do
      H="$(height_of "$PORT")"
      if [ -n "$H" ] && [ "$H" -ge "$BEFORE" ]; then break; fi
      sleep 1
    done
    sleep 2
  fi
done
if [ -f "$PUBLIC_UNIT" ]; then
  if [ ! -e "$PUBLIC_DIR/config.json" ]; then        # after a reset: a gateway for the new chain
    (cd "$CODE_DIR" && python3 -m regam passerelle --from "$DATA_DIR/node${NODES%% *}" --home "$PUBLIC_DIR" \
       --p2p-port "$PUBLIC_P2P" --rpc-port "$PUBLIC_RPC") || die "la passerelle du testnet n'a pas pu etre recreee"
    chown -R "$RUN_USER:$RUN_USER" "$PUBLIC_DIR"
    chmod 700 "$PUBLIC_DIR"
  fi
  systemctl restart rsvm-public
  echo "passerelle publique du testnet relancee (rsvm-public, pages en HTTPS)"
fi
if [ -n "$STATUS_PORT" ]; then
  if command -v ufw >/dev/null && ufw status 2>/dev/null | grep -q "Status: active"; then
    ufw allow "$STATUS_PORT/tcp" >/dev/null && echo "pare-feu ufw : port $STATUS_PORT ouvert (page en direct)"
  elif command -v firewall-cmd >/dev/null && firewall-cmd --state >/dev/null 2>&1; then
    firewall-cmd -q --permanent --add-port="$STATUS_PORT/tcp" && firewall-cmd -q --reload
    echo "pare-feu firewalld : port $STATUS_PORT ouvert (page en direct)"
  else
    echo "aucun pare-feu actif sur le serveur"
  fi
fi

step "5/6 Verification"
sleep 10
for i in $NODES; do
  if ! systemctl is-active --quiet "rsvm-node@$i"; then
    journalctl -u "rsvm-node@$i" -n 30 --no-pager || true
    die "le noeud $i n'a pas demarre (voir les lignes ci-dessus)"
  fi
done
H1="$(height_of "$TX_PORT")"
sleep 8
H2="$(height_of "$TX_PORT")"
node_status "$TX_PORT"
[ -n "$H1" ] && [ -n "$H2" ] || { journalctl -u "rsvm-node@${NODES%% *}" -n 20 --no-pager || true; die "les noeuds tournent mais ne repondent pas"; }
[ "$H2" -gt "$H1" ] || { journalctl -u "rsvm-node@${NODES%% *}" -n 20 --no-pager || true; die "la chaine d'essai n'avance pas (hauteur $H1 puis $H2)"; }
(cd "$CODE_DIR" && python3 -m regam status --rpc "http://127.0.0.1:$TX_PORT" >/dev/null)
CONTRACTS="$(python3 - "$TX_PORT" <<'PY'
import json, sys, urllib.request
with urllib.request.urlopen(f"http://127.0.0.1:{sys.argv[1]}/status", timeout=5) as r:
    print("oui" if json.load(r).get("contracts") else "non")
PY
)"
[ "$CONTRACTS" = oui ] || die "les contrats ne sont pas actifs sur ce reseau d'essai (regle CONTRACTS)"

step "6/6 Les deux exemples : compteur et coffre"
EX="$CODE_DIR/docs/exemples-rsvm"
FAUCET="$DATA_DIR/faucet.json"
NOTE="$DATA_DIR/contrats-exemples.txt"
if [ "$NEW" = 1 ] || [ ! -f "$NOTE" ]; then
  # The owner of the vault: the community fund of this test network (its key signs the deployment).
  OWNER="$(cd "$CODE_DIR" && python3 -c 'import sys; from regam.__main__ import _load_key; from regam.crypto import format_address; print(format_address(_load_key(sys.argv[1]).address))' "$FAUCET")"
  OWNER_HEX="$(cd "$CODE_DIR" && python3 -c 'import sys; from regam.__main__ import _load_key; print(_load_key(sys.argv[1]).address.hex())' "$FAUCET")"
  OUT1="$("$CMD" contract-deploy --key "$FAUCET" --runtime "$EX/compteur.rasm" --gas 300000)"
  echo "$OUT1"
  sleep 6
  OUT2="$("$CMD" contract-deploy --key "$FAUCET" --runtime "$EX/coffre.rasm" --init "$EX/coffre-init.rasm" --args "$OWNER_HEX" --amount 10 --gas 300000)"
  echo "$OUT2"
  COMPTEUR="$(echo "$OUT1" | sed -n 's/^adresse du contrat : \(RG[0-9a-f]*\).*/\1/p')"
  COFFRE="$(echo "$OUT2" | sed -n 's/^adresse du contrat : \(RG[0-9a-f]*\).*/\1/p')"
  printf 'compteur %s\ncoffre %s\nproprietaire-du-coffre %s\n' "$COMPTEUR" "$COFFRE" "$OWNER" > "$NOTE"
  sleep 8
else
  COMPTEUR="$(sed -n 's/^compteur //p' "$NOTE")"
  COFFRE="$(sed -n 's/^coffre //p' "$NOTE")"
fi
IP="$( (ip -4 route get 1.1.1.1 2>/dev/null || true) | sed -n 's/.* src \([0-9.]*\).*/\1/p' | head -1)"
[ -n "$IP" ] || IP="$( (hostname -I 2>/dev/null || true) | awk '{print $1}')"
printf '\n==================================================================\n'
printf ' TESTNET RSVM EN MARCHE : hauteur %s -> %s en 8 secondes, contrats actifs\n' "$H1" "$H2"
printf ' Page en direct : http://%s:%s/\n' "${IP:-IP_DU_SERVEUR}" "${STATUS_PORT:-$TX_PORT}"
printf ' Numero du reseau : %s (propre a ce testnet : ce qui est signe ici ne vaut pas sur le mainnet)\n' "$(number_of "$DATA_DIR/genesis.json")"
printf ' Compteur       : %s\n' "${COMPTEUR:-(voir $NOTE)}"
printf ' Coffre         : %s\n' "${COFFRE:-(voir $NOTE)}"
printf ' Essayer        : rsvm contract --address %s --call ""\n' "${COMPTEUR:-RG...}"
printf '                  rsvm contract-call --key %s --to %s --gas 100000\n' "$FAUCET" "${COMPTEUR:-RG...}"
printf '                  rsvm status\n'
printf '                  journalctl -u rsvm-node@1 -f\n'
if [ "${TAP_LOST:-0}" = 1 ]; then
  printf ' Le robinet d essai est parti avec l ancienne chaine. Pour le rouvrir : bash deploy/testnet-robinet.sh\n'
fi
printf ' Le mainnet (/opt/regam, regam-node@N, ports 26600+) n a pas ete touche.\n'
printf '==================================================================\n'
