#!/usr/bin/env bash
# REGAM Blockchain - le robinet d'essai du testnet RSVM de ce serveur (docs/ROBINET.md).
#
#   bash deploy/testnet-robinet.sh
#       ouvre le robinet ; relance plus tard, la meme ligne remet sa reserve a niveau
#   bash deploy/testnet-robinet.sh fermer
#       ferme le robinet (sa cle et ce qui reste de sa reserve sont gardes)
#
# A lancer en root sur le serveur du testnet RSVM, une fois le testnet en HTTPS
# (deploy/testnet-rsvm-https.sh). Le robinet est une page (https://le-nom/robinet) ou l'on
# colle son adresse pour recevoir quelques RGC d'essai, dans des limites strictes : une
# fois par adresse et par jour, quelques dons par connexion, un total par jour.
#
# Ce que fait le script :
#   - une cle a part pour le robinet (robinet.json, dans le dossier de la passerelle
#     publique du testnet), jamais la cle de la monnaie d'essai du reseau ;
#   - une reserve limitee envoyee sur cette cle : le robinet ne peut jamais donner plus ;
#   - le robinet inscrit dans la configuration de la passerelle, qui est relancee ;
#   - la demande au robinet (POST /faucet) laissee passer par le site du testnet.
#
# Un reseau reel n'a jamais de robinet : le noeud le refuse quelle que soit sa
# configuration, et ce script refuse les dossiers et le code du mainnet.
# Le mainnet (/opt/regam, /var/lib/regam*, regam-*) et son site ne sont pas touches.
# Auteur : Aziz Mernissi
set -euo pipefail

CODE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SOURCE_DIR="${RSVM_DATA:-/var/lib/regam-rsvm}"
DATA_DIR="${RSVM_PUBLIC_DATA:-/var/lib/regam-rsvm-public}"
EXTRAIT=/etc/caddy/regam-rsvm.caddy
KEY="$DATA_DIR/robinet.json"
CONFIG="$DATA_DIR/config.json"
DON="${ROBINET_DON:-20}"                  # RGC d'essai par don
RESERVE="${ROBINET_RESERVE:-10000}"       # RGC d'essai gardes sur la cle du robinet
PAR_CONNEXION="${ROBINET_PAR_CONNEXION:-3}"   # dons par connexion Internet et par jour
PAR_JOUR="${ROBINET_PAR_JOUR:-100}"       # dons par jour, en tout
ACTION="${1:-ouvrir}"

step() { printf '\n== %s\n' "$*"; }
die()  { printf '\nERREUR : %s\n' "$*" >&2; exit 1; }
whole() { printf '%s' "$1" | grep -Eq '^[1-9][0-9]{0,6}$'; }
status_of() { python3 -c "import json,urllib.request; print(json.load(urllib.request.urlopen('http://127.0.0.1:$1/status', timeout=5)).get('$2'))" 2>/dev/null || true; }

[ "$(id -u)" = 0 ] || die "lance ce script en root"
case "$ACTION" in ouvrir|fermer) ;; *) die "bash deploy/testnet-robinet.sh   ou   bash deploy/testnet-robinet.sh fermer" ;; esac
[ "$CODE_DIR" != /opt/regam ] || die "ce script ne doit pas tourner depuis le code du mainnet (/opt/regam) : lance-le depuis /opt/regam-rsvm"
case "$DATA_DIR" in /var/lib/regam-public|/var/lib/regam|/var/lib/regam-validator) die "ce dossier est celui du mainnet : $DATA_DIR" ;; esac
case "$SOURCE_DIR" in /var/lib/regam-public|/var/lib/regam|/var/lib/regam-validator) die "ce dossier est celui du mainnet : $SOURCE_DIR" ;; esac
[ -e "$CONFIG" ] && [ -f /etc/systemd/system/rsvm-public.service ] \
  || die "le testnet n'est pas encore en HTTPS sur ce serveur : lance d'abord bash deploy/testnet-rsvm-https.sh avec son nom"
for n in "$DON" "$RESERVE" "$PAR_CONNEXION" "$PAR_JOUR"; do whole "$n" || die "nombre refuse : $n (un entier positif)"; done
[ "$DON" -le 1000 ] || die "un don de plus de 1000 RGC d'essai n'a pas de sens"
[ "$RESERVE" -ge "$DON" ] || die "la reserve ($RESERVE) est plus petite qu'un don ($DON)"
PORT="$(python3 -c "import json; print(json.load(open('$CONFIG'))['rpc_port'])")"

if [ "$ACTION" = fermer ]; then
  step "Fermeture du robinet"
  python3 - "$CONFIG" <<'PY'
import json, os, sys
path = sys.argv[1]
with open(path) as f:
    config = json.load(f)
config.pop("faucet", None)
with open(path + ".nouveau", "w") as f:
    json.dump(config, f, indent=2)
os.replace(path + ".nouveau", path)
PY
  chown regam:regam "$CONFIG"
  systemctl restart rsvm-public
  OPEN=""
  for _ in $(seq 1 30); do          # "None": the gateway answers, and names no tap
    OPEN="$(status_of "$PORT" faucet)"
    [ "$OPEN" = None ] && break
    sleep 2
  done
  [ "$OPEN" = None ] || die "la passerelle du testnet ne repond pas encore : attends une minute, puis verifie avec  rsvm status"
  printf '\n==================================================================\n'
  printf ' ROBINET FERME : le testnet ne donne plus de RGC d essai.\n'
  printf ' Sa cle et sa reserve sont gardees. Pour le rouvrir : bash deploy/testnet-robinet.sh\n'
  printf '==================================================================\n'
  exit 0
fi

[ -e "$SOURCE_DIR/faucet.json" ] || die "la monnaie d'essai de ce testnet est introuvable ($SOURCE_DIR/faucet.json)"
[ -f "$EXTRAIT" ] || die "le site du testnet est introuvable ($EXTRAIT) : lance d'abord bash deploy/testnet-rsvm-https.sh avec son nom"
DOMAIN="$(sed -n 's/^\([a-z0-9][a-z0-9.-]*\.[a-z0-9-]*\)[[:space:]]*{[[:space:]]*$/\1/p' "$EXTRAIT" | head -1)"
[ -n "$DOMAIN" ] || die "le nom du site du testnet ne se lit pas dans $EXTRAIT"
# A real network never has a tap, nor a network that carries the number of one: checked
# here before anything is written, and by the node itself.
KIND=0
(cd "$CODE_DIR" && python3 - "$DATA_DIR/genesis.json" <<'PY') || KIND=$?
import sys
from regam import Blockchain, Genesis
from regam.faucet import Faucet
from regam.upgrades import ACTIVATIONS
with open(sys.argv[1]) as f:
    chain = Blockchain(Genesis.from_json(f.read()))
if chain.genesis_hash.hex() in ACTIVATIONS:
    sys.exit(3)
sys.exit(0 if Faucet.allowed_on(chain.genesis_hash, chain.params.chain_id) else 4)
PY
case "$KIND" in
  0) ;;
  4) die "ce testnet porte le numero de reseau du mainnet : ce qui est signe ici vaudrait aussi sur le mainnet, et un robinet y inviterait des visiteurs. Donne-lui d'abord son propre numero avec  RSVM_RESET=1 bash deploy/testnet-rsvm.sh  (la chaine d'essai repart de zero), puis relance cette ligne. Rien n'a ete modifie." ;;
  *) die "ce reseau est un reseau reel : il n'aura jamais de robinet. Rien n'a ete modifie." ;;
esac
TX_PORT="$(python3 - "$SOURCE_DIR" <<'PY'
import glob, json, sys
for path in sorted(glob.glob(sys.argv[1] + "/node*/config.json")):
    with open(path) as f:
        c = json.load(f)
    if c.get("rpc_allow_tx", True):
        print(int(c["rpc_port"]))
        break
PY
)"
[ -n "$TX_PORT" ] || die "aucun noeud du testnet n'accepte de transaction ($SOURCE_DIR)"
[ -n "$(status_of "$TX_PORT" height)" ] || die "les noeuds du testnet ne repondent pas : lance d'abord bash deploy/testnet-rsvm.sh"
balance_of() { python3 -c "import json,urllib.request; print(int(json.load(urllib.request.urlopen('http://127.0.0.1:$TX_PORT/account/$1', timeout=5))['balance']) // 10**9)" 2>/dev/null || true; }

step "1/5 Cle du robinet (a part de la monnaie d'essai du reseau)"
if [ -e "$KEY" ]; then
  echo "deja creee"
else
  (cd "$CODE_DIR" && python3 -m regam keygen --out "$KEY" >/dev/null)
fi
chown regam:regam "$KEY"
chmod 600 "$KEY"
ADDRESS="$(python3 -c "import json; print(json.load(open('$KEY'))['address'])")"
echo "adresse du robinet : $ADDRESS"

step "2/5 Reserve du robinet : $RESERVE RGC d'essai"
HAVE="$(balance_of "$ADDRESS")"
[ -n "$HAVE" ] || die "le solde du robinet ne se lit pas (noeud du port $TX_PORT)"
if [ "$HAVE" -ge "$RESERVE" ]; then
  echo "le robinet a deja $HAVE RGC d'essai"
else
  (cd "$CODE_DIR" && python3 -m regam send --rpc "http://127.0.0.1:$TX_PORT" --key "$SOURCE_DIR/faucet.json" \
     --to "$ADDRESS" --amount "$((RESERVE - HAVE))") || die "l'envoi de la reserve a ete refuse (voir la ligne ci-dessus)"
  for _ in $(seq 1 45); do
    HAVE="$(balance_of "$ADDRESS")"
    [ -n "$HAVE" ] && [ "$HAVE" -ge "$RESERVE" ] && break
    sleep 2
  done
  [ -n "$HAVE" ] && [ "$HAVE" -ge "$RESERVE" ] || die "la reserve n'est pas arrivee (solde : ${HAVE:-inconnu}) : verifie que la chaine d'essai avance (rsvm status), puis relance cette meme ligne"
  echo "reserve arrivee : $HAVE RGC d'essai"
fi

step "3/5 Le robinet dans la configuration de la passerelle du testnet"
python3 - "$CONFIG" "$KEY" "$DON" "$PAR_CONNEXION" "$PAR_JOUR" <<'PY'
import json, os, sys
path, key, gift, per_client, per_day = sys.argv[1:]
with open(path) as f:
    config = json.load(f)
assert config.get("public_gateway"), "ce noeud n'est pas une passerelle publique"
config["faucet"] = {"key": key, "amount": int(gift), "per_client": int(per_client), "per_day": int(per_day)}
with open(path + ".nouveau", "w") as f:
    json.dump(config, f, indent=2)
os.replace(path + ".nouveau", path)
print(f"un don : {gift} RGC d'essai ; par connexion : {per_client} par jour ; en tout : {per_day} par jour")
PY
chown regam:regam "$CONFIG"

step "4/5 Passerelle du testnet relancee"
systemctl restart rsvm-public
TIP="$(status_of "$TX_PORT" height)"
OPEN=""; HEIGHT=""
for _ in $(seq 1 60); do           # the gateway reads the test chain again before it answers
  OPEN="$(status_of "$PORT" faucet)"; HEIGHT="$(status_of "$PORT" height)"
  [ "$OPEN" = True ] && [ -n "$HEIGHT" ] && [ "$HEIGHT" -ge "${TIP:-0}" ] && break
  sleep 2
done
if [ "$OPEN" != True ]; then
  (journalctl -u rsvm-public -n 40 --no-pager 2>/dev/null || true) | grep -i robinet || true
  die "la passerelle tourne mais le robinet ne s'est pas ouvert (voir la ligne ci-dessus). Les pages du testnet marchent comme avant."
fi
python3 -c "import json,urllib.request
t = json.load(urllib.request.urlopen('http://127.0.0.1:$PORT/faucet', timeout=5))
assert t['address'] == '$ADDRESS', 'le robinet ouvert n est pas celui de cette cle'
print('robinet ouvert : il reste', t['left_today'], 'dons aujourd hui')"

step "5/5 Le site du testnet laisse passer la demande au robinet"
if grep -Eq '^[[:space:]]*path /tx /contract/call /faucet[[:space:]]*$' "$EXTRAIT"; then
  echo "deja fait ($EXTRAIT)"
else
  REGAM_HTTPS_PORT="$PORT" REGAM_HTTPS_POST_PLUS=/faucet REGAM_CADDY_EXTRAIT="$EXTRAIT" bash "$CODE_DIR/deploy/https.sh" "$DOMAIN" \
    | grep -E '^(configuration|ERREUR)' || die "le site du testnet n'a pas pu etre mis a jour (voir les lignes ci-dessus)"
fi
# The request the page itself makes (it names the site, as a browser does), with something
# that is not an address: the tap answers 400. Another answer means the request did not
# reach the tap as the page's own (403: the site, or the tap, still refuses it).
CODE=""
for _ in $(seq 1 10); do
  CODE="$(curl -sS -m 15 -o /dev/null -w '%{http_code}' -X POST -H 'Content-Type: application/json' \
            -H "Origin: https://$DOMAIN" -d '{"to":"RG"}' "https://$DOMAIN/faucet" 2>/dev/null || true)"
  [ "$CODE" = 400 ] && break
  sleep 3
done
[ "$CODE" = 400 ] || die "la demande de la page au robinet n'arrive pas jusqu'au noeud par https://$DOMAIN/faucet (reponse ${CODE:-aucune}) : relance cette meme ligne dans une minute"
PAGE="$(curl -sS -m 15 -o /dev/null -w '%{http_code}' "https://$DOMAIN/robinet" 2>/dev/null || true)"
[ "$PAGE" = 200 ] || die "la page du robinet ne repond pas (https://$DOMAIN/robinet : ${PAGE:-aucune reponse})"

printf '\n==================================================================\n'
printf ' ROBINET D ESSAI OUVERT : https://%s/robinet\n' "$DOMAIN"
printf ' Un don : %s RGC d essai. Une adresse : 1 fois par jour.\n' "$DON"
printf ' Une connexion : %s dons par jour. En tout : %s dons par jour.\n' "$PAR_CONNEXION" "$PAR_JOUR"
printf ' Reserve : %s RGC d essai. Pour la remettre a niveau : relance cette meme ligne.\n' "$HAVE"
printf ' Pour fermer le robinet : bash deploy/testnet-robinet.sh fermer\n'
printf ' Le mainnet et son site n ont pas ete touches.\n'
printf '==================================================================\n'
