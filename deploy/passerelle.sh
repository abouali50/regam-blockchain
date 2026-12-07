#!/usr/bin/env bash
# REGAM Blockchain - passerelle publique des transactions.
#
#   bash deploy/passerelle.sh blockchain.pay212.online
#
# A lancer en root sur un serveur qui porte deja un validateur (validator.sh) et
# Caddy. Cree un noeud observateur sans cle (/var/lib/regam-public) qui :
#   - sert l'explorateur et l'API en lecture ;
#   - accepte les transactions deja signees (POST /tx) de n'importe qui, avec des
#     limites strictes : 1 par seconde et par adresse IP, 64 Ko au plus, et
#     bannissement d'une adresse qui envoie des signatures fausses ;
#   - les transmet au reseau.
# Le validateur reste derriere, joignable seulement par le reseau chiffre : un
# afflux de requetes ne touche que la passerelle.
# Auteur : Aziz Mernissi
set -euo pipefail

CODE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SOURCE="${REGAM_VALIDATOR_DATA:-/var/lib/regam-validator}"
DATA_DIR=/var/lib/regam-public
P2P_PORT="${REGAM_PUBLIC_P2P_PORT:-26620}"
RPC_PORT="${REGAM_PUBLIC_RPC_PORT:-26621}"
UNIT=/etc/systemd/system/regam-public.service
DOMAIN="${1:-}"

step() { printf '\n== %s\n' "$*"; }
die()  { printf '\nERREUR : %s\n' "$*" >&2; exit 1; }

[ "$(id -u)" = 0 ] || die "lance ce script en root"
[ -n "$DOMAIN" ] || die "donne le nom : bash deploy/passerelle.sh blockchain.pay212.online"
[ -e "$SOURCE/genesis.json" ] || die "pas de validateur ici ($SOURCE) : la passerelle se place a cote d'un validateur"
id regam >/dev/null 2>&1 || die "l'utilisateur regam manque : installe d'abord le validateur"

step "1/3 Passerelle"
if [ -e "$DATA_DIR/config.json" ]; then
  echo "deja creee dans $DATA_DIR"
else
  (cd "$CODE_DIR" && python3 -m regam passerelle --from "$SOURCE" --home "$DATA_DIR" \
     --p2p-port "$P2P_PORT" --rpc-port "$RPC_PORT")
fi
chown -R regam:regam "$DATA_DIR"
chmod 700 "$DATA_DIR"

step "2/3 Service regam-public"
sed -e "s#@CODE_DIR@#$CODE_DIR#g" -e "s#@DATA_DIR@#$DATA_DIR#g" \
    -e "s#noeud observateur#passerelle publique des transactions#" \
    "$CODE_DIR/deploy/regam-observer.service" > "$UNIT"
systemctl daemon-reload
systemctl enable -q regam-public
systemctl restart regam-public
PORT="$(python3 -c "import json; print(json.load(open('$DATA_DIR/config.json'))['rpc_port'])")"
for _ in $(seq 1 30); do
  python3 -c "import json,urllib.request; json.load(urllib.request.urlopen('http://127.0.0.1:$PORT/status', timeout=5))" 2>/dev/null && break
  sleep 2
done
python3 -c "import json,urllib.request; s=json.load(urllib.request.urlopen('http://127.0.0.1:$PORT/status', timeout=5)); print('passerelle en marche, hauteur', s['height'], '-', s['peers'], 'pairs')" \
  || die "la passerelle ne repond pas : journalctl -u regam-public -n 50"

step "3/3 HTTPS (Caddy)"
REGAM_HTTPS_PORT="$PORT" bash "$CODE_DIR/deploy/https.sh" "$DOMAIN"
