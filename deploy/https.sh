#!/usr/bin/env bash
# REGAM Blockchain - donne a la page en direct un nom et le cadenas (HTTPS).
#
#   bash deploy/https.sh blockchain.pay212.online
#
# A lancer sur le serveur qui porte la page en direct, apres avoir fait pointer le nom
# vers ce serveur (enregistrement DNS de type A). Le certificat est obtenu et renouvele
# par Caddy, le serveur web deja en place. Aucun autre site du serveur n'est modifie.
# Auteur : Aziz Mernissi
set -euo pipefail

CODE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DATA_DIR="${REGAM_DATA:-/var/lib/regam}"
DOMAIN="${1:-}"
CADDYFILE=/etc/caddy/Caddyfile
# Le site du mainnet. Un autre reseau du meme serveur (le testnet RSVM,
# deploy/testnet-rsvm-https.sh) donne son propre fichier pour ne pas remplacer celui-ci.
EXTRAIT="${REGAM_CADDY_EXTRAIT:-/etc/caddy/regam.caddy}"
# Ecritures laissees passer vers le noeud en plus de POST /tx et /contract/call. Rien pour le
# mainnet. Le testnet RSVM y met /faucet : son robinet d'essai (deploy/testnet-robinet.sh).
POST_PLUS="${REGAM_HTTPS_POST_PLUS:-}"

step() { printf '\n== %s\n' "$*"; }
die()  { printf '\nERREUR : %s\n' "$*" >&2; exit 1; }

[ "$(id -u)" = 0 ] || die "lance ce script en root"
case "$DOMAIN" in
  *.*) ;;
  *) die "donne le nom : bash deploy/https.sh blockchain.pay212.online" ;;
esac
DOMAIN="$(printf '%s' "$DOMAIN" | tr 'A-Z' 'a-z' | sed 's#^https\?://##; s#/.*##')"
printf '%s' "$DOMAIN" | grep -Eq '^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$' \
  || die "nom invalide : $DOMAIN"

if [ -n "$POST_PLUS" ]; then
  printf '%s' "$POST_PLUS" | grep -Eq '^/[a-z0-9_-]+( /[a-z0-9_-]+)*$' || die "chemins refuses : $POST_PLUS"
  [ "$EXTRAIT" != /etc/caddy/regam.caddy ] \
    || die "le site du mainnet ne laisse passer que les transactions signees : aucune autre ecriture n'y est ajoutee"
fi

step "1/4 Page en direct de ce serveur"
# The public gateway when this server has one (deploy/passerelle.sh), else the node
# of the old two-server layout whose API listens on every interface.
PORT="${REGAM_HTTPS_PORT:-$(python3 - "$DATA_DIR" <<'PY'
import glob, json, os, sys
gateway = "/var/lib/regam-public/config.json"
if os.path.exists(gateway):
    print(json.load(open(gateway))["rpc_port"])
    sys.exit()
for path in sorted(glob.glob(sys.argv[1] + "/node*/config.json")):
    c = json.load(open(path))
    if c.get("rpc_host") == "0.0.0.0":
        print(c["rpc_port"])
        break
PY
)}" || true
[ -n "$PORT" ] || die "ce serveur ne porte pas la page en direct de REGAM : lance cette ligne sur le serveur ou tourne le noeud 1 (Paris)"
python3 -c "import json,sys,urllib.request; json.load(urllib.request.urlopen('http://127.0.0.1:$PORT/status', timeout=10))" \
  || die "la page en direct ne repond pas sur le port $PORT : verifie que les noeuds tournent (regam status)"
echo "page en direct sur le port $PORT"

step "2/4 Nom $DOMAIN"
IP="$( (ip -4 route get 1.1.1.1 2>/dev/null || true) | sed -n 's/.* src \([0-9.]*\).*/\1/p' | head -1)"
PUBLIC="$(python3 -c "import urllib.request; print(urllib.request.urlopen('https://api.ipify.org', timeout=10).read().decode().strip())" 2>/dev/null || true)"
POINTS="$(getent ahostsv4 "$DOMAIN" 2>/dev/null | awk '{print $1}' | sort -u | tr '\n' ' ')"
[ -n "$POINTS" ] || die "le nom $DOMAIN ne pointe encore vers aucun serveur. Ajoute chez Hostinger (DNS de ${DOMAIN#*.}) un enregistrement de type A : nom '${DOMAIN%%.*}', valeur ${PUBLIC:-${IP:-l\'adresse IP de ce serveur}}. Attends quelques minutes puis relance cette meme ligne. Rien n'a ete modifie."
case " $POINTS" in
  *" ${PUBLIC:-x} "*|*" ${IP:-x} "*) echo "$DOMAIN pointe bien vers ce serveur ($POINTS)" ;;
  *) die "le nom $DOMAIN pointe vers $POINTS, pas vers ce serveur (${PUBLIC:-$IP}). Corrige l'enregistrement A chez Hostinger, attends quelques minutes puis relance cette meme ligne. Rien n'a ete modifie." ;;
esac

step "3/4 Caddy"
command -v caddy >/dev/null && [ -f "$CADDYFILE" ] \
  || die "Caddy n'est pas installe sur ce serveur (il sert pourtant wallet.pay212.online sur le serveur de Paris) : verifie que tu es sur le bon serveur. Rien n'a ete modifie."
sed -e "s#@DOMAIN@#$DOMAIN#g" -e "s#@PORT@#$PORT#g" -e "s#@POST_PLUS@#${POST_PLUS:+ $POST_PLUS}#g" \
    "$CODE_DIR/deploy/caddy/regam.caddy.in" > "$EXTRAIT.nouveau"
[ -f "$EXTRAIT" ] && cp "$EXTRAIT" "$EXTRAIT.avant" || rm -f "$EXTRAIT.avant"
mv "$EXTRAIT.nouveau" "$EXTRAIT"
ADDED=""
if ! grep -qF "import $EXTRAIT" "$CADDYFILE"; then
  cp "$CADDYFILE" "$CADDYFILE.avant-regam"
  printf '\nimport %s\n' "$EXTRAIT" >> "$CADDYFILE"
  ADDED=oui
fi
if caddy validate --config "$CADDYFILE" --adapter caddyfile >/tmp/regam-caddy.log 2>&1; then
  systemctl reload caddy
  echo "configuration acceptee, Caddy recharge (les autres sites continuent)"
else
  tail -5 /tmp/regam-caddy.log
  if [ -f "$EXTRAIT.avant" ]; then mv "$EXTRAIT.avant" "$EXTRAIT"; else rm -f "$EXTRAIT"; fi
  [ -n "$ADDED" ] && cp "$CADDYFILE.avant-regam" "$CADDYFILE"
  die "configuration refusee par Caddy : retour a l'etat precedent, les autres sites ne sont pas touches"
fi
rm -f "$EXTRAIT.avant"

step "4/4 Verification"
CODE=""
for _ in $(seq 1 30); do          # the first certificate takes a few seconds to a minute
  CODE="$(curl -sS -m 15 -o /dev/null -w '%{http_code}' "https://$DOMAIN/status" 2>/dev/null || true)"
  [ "$CODE" = 200 ] && break
  sleep 4
done
[ "$CODE" = 200 ] || die "le certificat n'est pas encore pret (reponse ${CODE:-aucune}). Verifie que les ports 80 et 443 sont ouverts chez Hostinger, attends une minute puis relance cette meme ligne."

printf '\n==================================================================\n'
printf ' PAGE REGAM EN HTTPS : https://%s/\n' "$DOMAIN"
printf ' Certificat obtenu et renouvele automatiquement par Caddy.\n'
printf ' Lecture pour tous ; seules les transactions signees passent (POST /tx).\n'
printf '==================================================================\n'
