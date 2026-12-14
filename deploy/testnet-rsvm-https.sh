#!/usr/bin/env bash
# REGAM Blockchain - le testnet RSVM de ce serveur en HTTPS, sous un nom.
#
#   bash deploy/testnet-rsvm-https.sh testnet.exemple.com
#
# A lancer en root sur le serveur du testnet RSVM (deploy/testnet-rsvm.sh), apres avoir
# fait pointer le nom vers ce serveur (enregistrement DNS de type A). Pourquoi : un
# portefeuille ne s'ouvre que sur une adresse sure (https). Ouvert par son adresse en
# chiffres, le testnet montre ses pages mais ne laisse ni acheter ni vendre.
#
# Ce que fait le script, comme pour le mainnet (deploy/passerelle.sh) :
#   - une passerelle publique du testnet : un noeud observateur sans cle
#     (/var/lib/regam-rsvm-public, service rsvm-public) qui sert l'explorateur, le
#     portefeuille et les pools, et accepte les transactions deja signees avec des
#     limites strictes. Les quatre validateurs d'essai restent derriere ;
#   - le nom et le certificat, par le Caddy du serveur, dans un fichier a part
#     (/etc/caddy/regam-rsvm.caddy) : le site du mainnet n'est pas modifie.
#
# Le mainnet (/opt/regam, /var/lib/regam*, regam-*) n'est pas touche.
# Auteur : Aziz Mernissi
set -euo pipefail

CODE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SOURCE_DIR="${RSVM_DATA:-/var/lib/regam-rsvm}"
DATA_DIR="${RSVM_PUBLIC_DATA:-/var/lib/regam-rsvm-public}"
P2P_PORT="${RSVM_PUBLIC_P2P_PORT:-27620}"
RPC_PORT="${RSVM_PUBLIC_RPC_PORT:-27621}"
UNIT=/etc/systemd/system/rsvm-public.service
EXTRAIT=/etc/caddy/regam-rsvm.caddy
MAINNET_EXTRAIT=/etc/caddy/regam.caddy
DOMAIN="${1:-}"

step() { printf '\n== %s\n' "$*"; }
die()  { printf '\nERREUR : %s\n' "$*" >&2; exit 1; }

[ "$(id -u)" = 0 ] || die "lance ce script en root"
[ -n "$DOMAIN" ] || die "donne le nom : bash deploy/testnet-rsvm-https.sh testnet.exemple.com"
DOMAIN="$(printf '%s' "$DOMAIN" | tr 'A-Z' 'a-z' | sed 's#^https\?://##; s#/.*##')"
printf '%s' "$DOMAIN" | grep -Eq '^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$' \
  || die "nom invalide : $DOMAIN"
[ "$CODE_DIR" != /opt/regam ] || die "ce script ne doit pas tourner depuis le code du mainnet (/opt/regam) : lance-le depuis /opt/regam-rsvm"
case "$DATA_DIR" in /var/lib/regam-public|/var/lib/regam|/var/lib/regam-validator) die "ce dossier est celui du mainnet : $DATA_DIR" ;; esac
[ -e "$SOURCE_DIR/genesis.json" ] || die "pas de testnet RSVM ici ($SOURCE_DIR) : lance d'abord bash deploy/testnet-rsvm.sh"
id regam >/dev/null 2>&1 || die "l'utilisateur regam manque : lance d'abord bash deploy/testnet-rsvm.sh"
NODE="$( (ls -d "$SOURCE_DIR"/node[0-9]* 2>/dev/null || true) | sort -V | head -1)"
[ -n "$NODE" ] || die "aucun noeud dans $SOURCE_DIR"
# The name of the mainnet page must stay the mainnet's: one name, one network.
if [ -f "$MAINNET_EXTRAIT" ] && grep -Eq "^[[:space:]]*${DOMAIN//./\\.}[[:space:]]*\{" "$MAINNET_EXTRAIT"; then
  die "le nom $DOMAIN est deja celui de la page du mainnet. Choisis un autre nom pour le testnet. Rien n'a ete modifie."
fi

step "1/3 Passerelle publique du testnet"
if [ -e "$DATA_DIR/config.json" ]; then
  echo "deja creee dans $DATA_DIR"
else
  python3 - "$P2P_PORT" "$RPC_PORT" <<'PY' || die "des ports sont deja utilises ; relance avec RSVM_PUBLIC_P2P_PORT=28620 RSVM_PUBLIC_RPC_PORT=28621 devant la commande"
import socket, sys
busy = []
for port in map(int, sys.argv[1:]):
    s = socket.socket()
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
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
  (cd "$CODE_DIR" && python3 -m regam passerelle --from "$NODE" --home "$DATA_DIR" \
     --p2p-port "$P2P_PORT" --rpc-port "$RPC_PORT")
fi
chown -R regam:regam "$DATA_DIR"
chmod 700 "$DATA_DIR"

step "2/3 Service rsvm-public"
sed -e "s#@CODE_DIR@#$CODE_DIR#g" -e "s#@DATA_DIR@#$DATA_DIR#g" \
    -e "s#Description=REGAM Blockchain - noeud observateur#Description=REGAM Blockchain - testnet RSVM, passerelle publique#" \
    "$CODE_DIR/deploy/regam-observer.service" > "$UNIT"
systemctl daemon-reload
systemctl enable -q rsvm-public
systemctl restart rsvm-public
PORT="$(python3 -c "import json; print(json.load(open('$DATA_DIR/config.json'))['rpc_port'])")"
TIP="$(python3 -c "import json,glob,urllib.request
best = 0
for path in glob.glob('$SOURCE_DIR/node*/config.json'):
    try:
        best = max(best, json.load(urllib.request.urlopen('http://127.0.0.1:%d/status' % json.load(open(path))['rpc_port'], timeout=5))['height'])
    except Exception:
        pass
print(best)")"
HEIGHT=""
for _ in $(seq 1 60); do           # the gateway reads the test chain from its first block
  HEIGHT="$(python3 -c "import json,urllib.request; print(json.load(urllib.request.urlopen('http://127.0.0.1:$PORT/status', timeout=5))['height'])" 2>/dev/null || true)"
  [ -n "$HEIGHT" ] && [ "$HEIGHT" -ge "$TIP" ] && break
  sleep 2
done
[ -n "$HEIGHT" ] || { journalctl -u rsvm-public -n 30 --no-pager || true; die "la passerelle du testnet ne repond pas (voir les lignes ci-dessus)"; }
[ "$HEIGHT" -ge "$TIP" ] || die "la passerelle du testnet n'a pas encore rattrape la chaine (bloc $HEIGHT sur $TIP) : attends une minute puis relance cette meme ligne"
python3 -c "import json,urllib.request
s = json.load(urllib.request.urlopen('http://127.0.0.1:$PORT/status', timeout=5))
assert s.get('contracts'), 'les contrats ne sont pas actifs sur ce reseau'
print('passerelle du testnet en marche, hauteur', s['height'], '- contrats actifs')" \
  || die "la passerelle repond mais ce n'est pas le testnet RSVM attendu"

step "3/3 HTTPS (Caddy)"
# Le site du testnet laisse aussi passer POST /faucet : la demande au robinet d'essai
# (deploy/testnet-robinet.sh). Tant qu'aucun robinet n'est ouvert, le noeud repond 404.
REGAM_HTTPS_PORT="$PORT" REGAM_HTTPS_POST_PLUS=/faucet REGAM_CADDY_EXTRAIT="$EXTRAIT" bash "$CODE_DIR/deploy/https.sh" "$DOMAIN"

printf '\n==================================================================\n'
printf ' TESTNET RSVM EN HTTPS : https://%s/\n' "$DOMAIN"
printf ' Les pools      : https://%s/pools\n' "$DOMAIN"
printf ' Le portefeuille : https://%s/portefeuille\n' "$DOMAIN"
printf ' Monnaie d essai : rsvm send --key %s/faucet.json --to RG... --amount 50\n' "$SOURCE_DIR"
printf ' Robinet d essai : bash deploy/testnet-robinet.sh   (une page ou chacun recoit quelques RGC d essai)\n'
printf ' Le mainnet et son site n ont pas ete touches.\n'
printf '==================================================================\n'
