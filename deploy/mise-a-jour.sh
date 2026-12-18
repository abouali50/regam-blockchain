#!/usr/bin/env bash
# REGAM Blockchain - mise a jour d'un serveur validateur en une seule commande.
#
# Le script de la version a installer est extrait dans un fichier, verifie, puis lance
# (jamais « git show ... | bash » : une extraction ratee donnerait une entree vide, et
# bash rendrait 0 sans rien faire) :
#
#   cd /opt/regam && git fetch -q origin \
#     && git show <commit>:deploy/mise-a-jour.sh > /root/mise-a-jour.sh \
#     && [ "$(git hash-object /root/mise-a-jour.sh)" = "$(git rev-parse <commit>:deploy/mise-a-jour.sh)" ] \
#     && bash -n /root/mise-a-jour.sh && bash /root/mise-a-jour.sh <commit>
#
# <commit> : l'identifiant complet (40 caracteres). Il n'y a pas de version par defaut.
# mise-a-jour-tous.sh fait tout cela depuis un ordinateur, serveur par serveur.
#
# Un serveur a la fois. Le script :
#   1. verifie que cette machine porte un validateur (unite systemd activee), que son
#      identite est lisible (sa cle), que le service utilise bien cette cle, que le
#      processus se dit validateur exactement quand cette identite est au comite, et
#      que le noeud est sur la genese attendue (le mainnet par defaut) ;
#   2. refuse de commencer si la chaine n'avance pas, ou si l'arret de ce validateur
#      laisserait moins que le quorum (plus des deux tiers des voix). Les votes sont ceux
#      que la chaine a elle-meme verifies et comptes : ceux que porte le bloc suivant, lus
#      dans la base de ce validateur (les blocs qu'il a acceptes), pour toutes les
#      versions, 0.9.3 comprise. CHAQUE bloc, depuis le debut du controle jusqu'au DERNIER
#      dont les votes sont connus (celui d'avant la pointe), doit garder le quorum sans ce
#      validateur ; au moins 5 nouveaux blocs ; la lecture continue tant que la chaine
#      avance pendant qu'on lit ; le dernier bloc doit etre recent ;
#   3. note ce qui est en cours (pour reprendre apres une coupure), les relances a faire
#      (passerelle, mineur) et une sauvegarde verifiee de l'unite systemd, PUIS installe la
#      version demandee, verifie qu'elle se charge, compare ses regles a celles de
#      l'ancienne, prepare la relance (dependances, unite systemd) SANS arreter le
#      validateur, efface les caches Python, et seulement alors compte le quorum de
#      nouveau (la decision finale) ;
#   4. relance le validateur seul : la demande de redemarrage passe par un garde qui,
#      a l'instant meme, relit la pointe et les votes devenus verifiables depuis la
#      decision ; s'ils ne gardent plus le quorum sans ce validateur, la demande ne part
#      pas, rien n'est arrete, l'ancienne version est remise ;
#      puis il attend que le validateur ait relu la chaine et rattrape la hauteur d'avant
#      l'arret ;
#   5. verifie la version chargee, la genese, le role, que la chaine avance, l'accord
#      avec une reference recente, independante et complete, et ses votes dans 10
#      NOUVEAUX blocs, tous posterieurs a une hauteur de reprise lue et validee ;
#   6. alors seulement, relance la passerelle et le mineur, un par un, et controle
#      chacun (nouveau processus, service actif ; la passerelle : meme version, meme
#      genese, sa chaine avance) ;
#   7. controle le validateur une derniere fois, sur de nouveaux blocs ;
#   8. si le validateur ne va pas avant l'etape 6, remet l'ancienne version avec SA PROPRE
#      commande de mise a jour (bash deploy/validator.sh, sans argument : elle existe dans
#      toutes les versions, 0.9.3 comprise), SAUF si l'ancienne ne pourrait plus suivre la
#      chaine (une regle qu'elle ne connait pas est active ou proche : verifie au debut,
#      juste avant cette commande, et a la demande de redemarrage), ou si le validateur
#      peut encore voter et que le quorum des autres sans lui n'est pas demontre : une API
#      qui ne repond pas, ou un etat de systemd autre que « arrete », ne prouve jamais
#      qu'il ne vote pas. La demande de redemarrage de cette commande passe par le meme
#      garde qu'a l'etape 4. La nouvelle version reste alors, code 2.
# Si la version demandee est deja installee, rien n'est relance pour le validateur : le
# script fait les memes verifications ; il relance la passerelle ou le mineur qui ont une
# relance en attente pour cette version, ou qui ne vont pas.
# Une mise a jour coupee (panne, kill -9) reprend ou elle en etait au lancement suivant de
# la meme commande, meme si le validateur tourne encore la 0.9.3 (dont l'API ne donne pas
# sa version). Une connexion SSH perdue n'arrete pas le script : il va au bout, et tout
# est ecrit dans son journal (/var/log/regam/mise-a-jour.log), dont l'ecriture est verifiee.
#
# Il finit toujours par une ligne RESULTAT : REUSSI, DEJA A JOUR, ARRET ou ECHEC.
# Code de sortie :
#   0  reussi, ou deja a jour et tout est verifie, et le journal du serveur a tout recu ;
#   1  echec : l'ancienne version est en place (ou rien n'a ete change) ;
#   2  echec, a regarder tout de suite : la nouvelle version reste (retour impossible ou
#      refuse pour garder le quorum), ou le validateur ne va plus au controle final, ou
#      l'ancienne version remise ne vote pas ; ou l'unite systemd d'avant n'a pas pu etre
#      remise de facon verifiee (sa sauvegarde est gardee) ; ou le journal du serveur n'a
#      pas tout recu (dit apres la ligne RESULTAT) ;
#   3  arret : la version tourne et suit la chaine, mais le validateur est mis a l'ecart
#      (ou n'est plus au comite) : il ne vote pas encore ;
#   4  arret : le validateur est a jour et vote, mais la passerelle ou le mineur de cette
#      machine ne va pas (le validateur n'est pas touche) ;
#   5  arret : le validateur est a jour et vote, mais aucune reference utilisable
#      (joignable, recente, independante, complete) : la comparaison n'est pas faite.
# mise-a-jour-tous.sh s'arrete au premier code different de 0.
#
# Il ne remplace pas la verification sur une copie du mainnet (verifier-rejeu.sh),
# a faire une fois avant d'installer une version qui change les regles.
#
#   bash mise-a-jour.sh --identite   lecture seule : l'identite de ce validateur, son
#                                    siege, sa genese (pour l'inventaire du lot) ; code 0
#                                    seulement si elle a un siege au comite et vote
#   REGAM_RPC_PORT=26601     port de l'API locale du validateur
#   REGAM_FORCER=1           commence meme si la chaine n'avance pas ou si le quorum ne
#                            tiendrait pas (reparation) ; jamais dans un lot ; l'identite
#                            et la genese restent exigees
#   REGAM_REFERENCE="URL..." noeuds de reference, essayes dans l'ordre (defaut : la
#                            passerelle publique) ; « non » : pas de comparaison, jamais
#                            dans un lot ; « lot » : la comparaison est faite par
#                            mise-a-jour-tous.sh, entre deux serveurs
#   REGAM_GENESE=<empreinte> la genese attendue (defaut : celle du mainnet)
#   REGAM_ATTENTE_API=s      attente maximale de la relecture (defaut : selon la hauteur)
#   REGAM_MARGE_RETOUR=n     blocs de marge avant une regle nouvelle : plus pres, pas de
#                            retour automatique a l'ancienne version (defaut : 1800)
#   REGAM_PUBLIC_RPC_PORT=p  port de l'API de la passerelle (defaut : celui de sa
#                            configuration, /var/lib/regam-public/config.json, sinon 26621)
# Auteur : Aziz Mernissi
set -euo pipefail

MAINNET=0568fed9d5d2378f056064cd9a5ba1a59536f775bf0b273016557c9d8ff16bcd
ESSAI="${REGAM_ESSAI:-0}"                 # essais isoles seulement (tests/test_mise_a_jour.py)
essai() { [ "$ESSAI" = 1 ]; }
MODE=maj
case "${1:-}" in
  --identite) MODE=identite; CIBLE="" ;;
  *) CIBLE="${1:-}" ;;
esac
LOT="${REGAM_LOT:-0}"
RPC_PORT="${REGAM_RPC_PORT:-26601}"
SERVICE=regam-validator
DONNEES="${REGAM_VALIDATOR_DATA:-/var/lib/regam-validator}"
CLE="$DONNEES/key.json"
BASE="$DONNEES/chain.db"                  # les blocs que ce validateur a acceptes
PUBLIC_CONFIG="${REGAM_PUBLIC_DATA:-/var/lib/regam-public}/config.json"
REFERENCES="${REGAM_REFERENCE:-https://blockchain.pay212.online}"
GENESE="${REGAM_GENESE:-$MAINNET}"
ATTENTE_BLOC="${REGAM_ATTENTE_BLOC:-90}"
ATTENTE_VOTE="${REGAM_ATTENTE_VOTE:-240}"                  # secondes : revoir ses votes
MARGE_RETOUR="${REGAM_MARGE_RETOUR:-1800}"                 # une epoque, environ une heure
PAUSE_SERVICE="${REGAM_PAUSE_SERVICE:-10}"                 # un service relance tient-il ?
ATTENTE_REF="${REGAM_ATTENTE_REFERENCE:-90}"               # une reference a plus de 30 blocs
AGE_DECISION=30                                            # s : au-dela, une decision de quorum ne sert plus
FRAICHEUR=30                                               # s : age maximal du dernier bloc examine
VERROU="${REGAM_VERROU:-/run/lock/regam-mise-a-jour.lock}"
JOURNAL="${REGAM_JOURNAL:-/var/log/regam/mise-a-jour.log}"
UNITE_FICHIER=/etc/systemd/system/regam-validator.service  # ecrits par deploy/validator.sh
RACCOURCI=/usr/local/bin/regam
PREPARER="bash deploy/validator.sh preparer"               # nouvelle version : tout sauf l'arret
RELANCE="bash deploy/validator.sh relancer"                # nouvelle version : l'arret et le redemarrage
RETOUR="bash deploy/validator.sh"                          # ancienne version : SA mise a jour, sans argument
if essai; then
  PREPARER="${REGAM_PREPARER:-$PREPARER}"
  RELANCE="${REGAM_RELANCE:-$RELANCE}"
  RETOUR="${REGAM_RETOUR:-$RETOUR}"
  UNITE_FICHIER="${REGAM_UNITE_FICHIER:-$UNITE_FICHIER}"
  RACCOURCI="${REGAM_RACCOURCI:-$RACCOURCI}"
  AGE_DECISION="${REGAM_AGE_DECISION:-$AGE_DECISION}"
fi
AUXILIAIRES="regam-public regam-mineur"
DEBUT="$(date +%s)"
PHASE=avant
PREPARE_FAIT=0                            # la preparation (unite systemd) a-t-elle pu avoir lieu ?
TEE=""
ARBRE=""
CACHE_PY="$(mktemp -d)"   # le cache des Python de ce script : vide, rien n'y est ecrit
GARDE="$(mktemp -d)"      # le Python des controles, et le garde de la relance
chmod 755 "$CACHE_PY" "$GARDE"
CONTROLE_PY="$GARDE/controle.py"
nettoyer() { rm -rf "$CACHE_PY" "$GARDE" ${ARBRE:+"$ARBRE"} ${DECISION:+"$DECISION"}; }
trap nettoyer EXIT

# La fin, toujours par une ligne RESULTAT ; puis le journal du serveur doit avoir tout recu
# (son ecrivain, tee, a fini sans erreur, et la ligne RESULTAT est sa derniere ligne).
# Sinon c'est dit apres, et le code n'est jamais 0.
fin() {
  trap '' INT TERM
  local code="$2" i
  echo; echo "RESULTAT : $1"
  if [ -n "$TEE" ]; then
    exec 1>&7 2>&7
    for i in $(seq 100); do kill -0 "$TEE" 2>/dev/null || break; sleep 0.1; done
    if kill -0 "$TEE" 2>/dev/null || ! wait "$TEE" || [ "$(tail -n 1 "$JOURNAL" 2>/dev/null)" != "RESULTAT : $1" ]; then
      echo "ATTENTION : le journal $JOURNAL n'a pas tout recu (ecriture impossible) : ce resultat n'y est pas enregistre"
      [ "$code" != 0 ] || code=2
    fi
  fi
  exit "$code"
}

if [ "$MODE" = maj ]; then
  # Une connexion perdue (SIGHUP) n'arrete pas une mise a jour a moitie faite : le
  # script va au bout ; tout est aussi ecrit dans le journal du serveur, un fichier
  # ordinaire qui doit accepter une premiere ligne avant que rien ne commence.
  trap '' HUP
  mkdir -p "$(dirname "$JOURNAL")" 2>/dev/null || true
  if [ -e "$JOURNAL" ] && [ ! -f "$JOURNAL" ] || [ -L "$JOURNAL" ] \
      || ! printf '== %s mise-a-jour.sh %s\n' "$(date -u '+%Y-%m-%d %H:%M:%S UTC')" "${CIBLE:-?}" >> "$JOURNAL" 2>/dev/null; then
    echo "le journal du serveur $JOURNAL ne peut pas etre ecrit (fichier ordinaire attendu ; dossier, droits ou disque)"
    echo; echo "RESULTAT : ECHEC - journal du serveur impossible a ecrire ; rien n'a ete change"; exit 1
  fi
  exec 7>&1
  exec > >(tee -p -a "$JOURNAL") 2>&1
  TEE=$!
fi

[ "$MODE" = identite ] || [[ "$CIBLE" =~ ^[0-9a-f]{40}$ ]] \
  || fin "ECHEC - version a installer : l'identifiant complet du commit (40 caracteres) est exige, pas « ${CIBLE} »" 1
essai || [ "$(id -u)" = 0 ] || { echo "lance ce script en root (ou avec sudo)" >&2; fin "ECHEC - droits insuffisants" 1; }
CODE="$(git rev-parse --show-toplevel 2>/dev/null)" || { echo "lance ce script depuis le dossier du code (cd /opt/regam)" >&2; fin "ECHEC - mauvais dossier" 1; }
cd "$CODE"
GITDIR="$(git rev-parse --absolute-git-dir)"
EN_COURS="$GITDIR/regam-maj-en-cours"            # « avant apres » : le code change, validateur pas encore relance
EN_ATTENTE="$GITDIR/regam-maj-auxiliaires"       # « commit service » : relances obligatoires
SAUVEGARDE="$GITDIR/regam-maj-sauvegarde"        # l'unite systemd et le raccourci d'avant la preparation
DECISION="$(mktemp)"                             # la derniere decision de quorum : « pointe date »

if [ "$MODE" = maj ]; then
  if [ "$LOT" = 1 ]; then
    [ "${REGAM_FORCER:-0}" != 1 ] || fin "ECHEC - REGAM_FORCER est interdit dans une mise a jour du lot" 1
    [ "$REFERENCES" != non ] || fin "ECHEC - REGAM_REFERENCE=non est interdit dans une mise a jour du lot" 1
  else
    [ "$REFERENCES" != lot ] || fin "ECHEC - REGAM_REFERENCE=lot ne sert qu'a mise-a-jour-tous.sh" 1
  fi
  command -v flock >/dev/null || fin "ECHEC - flock est absent (paquet util-linux)" 1
  exec 9>"$VERROU" || fin "ECHEC - verrou $VERROU impossible a ouvrir" 1
  flock -n 9 || fin "ECHEC - une autre mise a jour tourne deja sur cette machine ; rien n'a ete change" 1
fi

if [ -n "${REGAM_PUBLIC_RPC_PORT:-}" ]; then
  PUBLIC_PORT="$REGAM_PUBLIC_RPC_PORT"
else
  PUBLIC_PORT="$(python3 -I -c "import json, sys; print(int(json.load(open(sys.argv[1]))['rpc_port']))" "$PUBLIC_CONFIG" 2>/dev/null || echo 26621)"
fi

# --- Python : jamais un ancien fichier .pyc ---
# Python ne verifie un cache que par la date et la taille de sa source : deux versions
# d'un fichier de meme taille et de meme date partagent un cache. Les Python de ce script
# lisent leurs caches dans un dossier vide (-X pycache_prefix) et n'en ecrivent pas (-B) ;
# les caches du code en place sont effaces a chaque changement de version, avant toute
# relance (les services lisent les leurs).
py() { python3 -I -B -X pycache_prefix="$CACHE_PY" "$@"; }
purger_caches() {   # code 1 si un cache reste
  find "$CODE" -path "$CODE/.git" -prune -o -type d -name __pycache__ -prune -exec rm -rf {} + 2>/dev/null || true
  [ -z "$(find "$CODE" -path "$CODE/.git" -prune -o -type d -name __pycache__ -print -quit 2>/dev/null)" ]
}
version_du_code() {   # la version du code en place, chargee sans aucun cache
  py -c 'import sys; sys.path.insert(0, sys.argv[1]); import regam, regam.upgrades; print(regam.__version__)' "$CODE"
}
extraire() {   # $1 commit : un dossier neuf avec son paquet regam (lisible par tous)
  local d; d="$(mktemp -d)"; chmod 755 "$d"
  if git archive "$1" regam 2>/dev/null | tar -x -C "$d" 2>/dev/null; then echo "$d"; else rm -rf "$d"; return 1; fi
}

# --- lectures : une lecture ratee n'est jamais prise pour une valeur (ni 0, ni vide) ---
lire() {   # port champ : la valeur du champ de /status ; code 1 si l'API ou le champ manque
  python3 -I - "$1" "$2" <<'PY' 2>/dev/null
import json, sys, urllib.request
s = json.load(urllib.request.urlopen(f"http://127.0.0.1:{sys.argv[1]}/status", timeout=5))
v = s[sys.argv[2]]
print(json.dumps(v) if isinstance(v, bool) or v is None else v)
PY
}
lire_sur() {   # la meme lecture, trois essais avant de conclure qu'elle est impossible
  local i v
  for i in 1 2 3; do
    if v="$(lire "$1" "$2")"; then echo "$v"; return 0; fi
    [ "$i" = 3 ] || sleep 2
  done
  return 1
}
# La version que le validateur qui tourne annonce. Son API repond sans le champ
# « version » : « ancienne » (la 0.9.3 et avant ne le donnent pas ; toute version qui
# installe ce script le donne). Code 1 si l'API ne repond pas : rien n'est conclu.
version_tournante() {
  local i v
  for i in 1 2 3; do
    if v="$(python3 -I - "$RPC_PORT" <<'PY' 2>/dev/null
import json, sys, urllib.request
s = json.load(urllib.request.urlopen(f"http://127.0.0.1:{sys.argv[1]}/status", timeout=5))
if not isinstance(s, dict) or not isinstance(s.get("height"), int) or isinstance(s.get("height"), bool):
    sys.exit(1)
print(s.get("version") or "ancienne")
PY
)"; then echo "$v"; return 0; fi
    [ "$i" = 3 ] || sleep 2
  done
  return 1
}
hauteur_de() {   # une hauteur valide (entier positif), ou code 1
  local h; h="$(lire "$1" height)" || return 1
  [[ "$h" =~ ^[0-9]+$ ]] && [ "$h" -gt 0 ] || return 1
  echo "$h"
}
hauteur_sure() {  # trois essais avant de conclure qu'elle est illisible
  local i h
  for i in 1 2 3; do
    if h="$(hauteur_de "${1:-$RPC_PORT}")"; then echo "$h"; return 0; fi
    [ "$i" = 3 ] || sleep 2
  done
  return 1
}
avance_de() {   # deux hauteurs valides, la seconde plus haute, en moins de $2 secondes
  local h0 h1 t=0
  h0="$(hauteur_sure "$1")" || return 1
  while [ "$t" -lt "$2" ]; do
    sleep 3; t=$((t + 3))
    if h1="$(hauteur_de "$1")" && [ "$h1" -gt "$h0" ]; then return 0; fi
  done
  return 1
}
avance() { avance_de "$RPC_PORT" "$1"; }
etat() { lire "$RPC_PORT" "$1" || echo ""; }    # pour l'affichage seulement
pid_de() {
  local p; p="$(systemctl show -p MainPID --value "$1" 2>/dev/null)" || return 1
  [[ "$p" =~ ^[0-9]+$ ]] || return 1
  echo "$p"
}
# L'etat d'une unite systemd : « absente », « desactivee » ou « activee ». Une lecture
# ratee de systemd n'est jamais prise pour une unite absente : code 1.
unite() {
  local out
  out="$(systemctl show -p LoadState -p UnitFileState "$1" 2>/dev/null)" || return 1
  case "$out" in
    *LoadState=not-found*) echo absente ;;
    *LoadState=loaded*) case "$out" in *UnitFileState=enabled*) echo activee ;; *) echo desactivee ;; esac ;;
    *) return 1 ;;
  esac
}
# L'etat d'un service : active, activating, inactive, failed... ; « ? » si systemd ne
# repond pas. Seuls « inactive » et « failed » disent qu'aucun processus ne tourne.
etat_actif() { local s; s="$(systemctl show -p ActiveState --value "$1" 2>/dev/null)" && [ -n "$s" ] && echo "$s" || echo "?"; }
arrete() { case "$(etat_actif "$1")" in inactive|failed) return 0 ;; esac; return 1; }
# Le service du validateur utilise-t-il bien le dossier de la cle lue ici ?
lien_service() {
  local cmd; cmd="$(systemctl show -p ExecStart --value "$SERVICE" 2>/dev/null)" || return 1
  case "$cmd" in *"--home $DONNEES "*|*"--home $DONNEES") return 0 ;; esac
  return 1
}
attendre_service() {
  # Le service $1 rouvre-t-il son API (port $2) ? Un noeud n'ouvre son API qu'apres avoir
  # relu sa chaine : depuis son point de reprise, quelques secondes ; depuis la genese,
  # environ 3 ms par bloc sur le serveur de Paris (454 039 blocs en 1 317 s, 16 decembre
  # 2026), plus sur un petit serveur. Tant que le meme programme tourne, c'est une
  # relecture en cours. Un echec : le service s'arrete, ou systemd le relance (un autre
  # programme), ou le delai est depasse.
  local t=0 pid0 pid
  sleep 2
  pid0="$(pid_de "$1" || echo "?")"
  while [ "$t" -lt "$ATTENTE_API" ]; do
    hauteur_de "$2" >/dev/null && return 0
    if ! systemctl is-active --quiet "$1" 2>/dev/null; then
      echo "le service $1 s'est arrete pendant la relecture"; return 1
    fi
    pid="$(pid_de "$1" || echo "?")"
    if [ "$pid" != "$pid0" ]; then
      echo "$1 a ete relance par systemd pendant la relecture (programme $pid0, puis $pid) : il est tombe"; return 1
    fi
    if [ "$t" -gt 0 ] && [ $((t % 60)) = 0 ]; then
      echo "$1 : relecture en cours, $((t / 60)) min (le meme programme tourne, $pid)"
    fi
    sleep 5; t=$((t + 5))
  done
  echo "$1 : relecture plus longue que $ATTENTE_API s"; return 1
}
attendre_api() { attendre_service "$SERVICE" "$RPC_PORT"; }
# Les hauteurs d'activation des regles d'une version, pour la genese attendue :
# « regle=hauteur » separees par des espaces ; « ? » si la table est illisible. La
# version est lue dans git, a part, sans toucher au code en place.
regles_de() {
  local tmp out
  if tmp="$(extraire "$1")"; then
    out="$(py - "$tmp" "$GENESE" <<'PY' 2>/dev/null
import sys
sys.path.insert(0, sys.argv[1])
from regam.upgrades import activation_heights
table = activation_heights(bytes.fromhex(sys.argv[2]))
print(" ".join(f"{rule}={height}" for rule, height in sorted(table.items())))
PY
)" || out="?"
    rm -rf "$tmp"
  else
    out="?"
  fi
  echo "${out:-?}"
}
# Le premier bloc ou deux tables different : l'une applique une regle, l'autre pas.
# Rien si elles sont identiques ; « 1 » si l'une des deux est illisible (prudence).
divergence() { python3 -I - "$1" "$2" <<'PY'
import sys
def table(text):
    return dict(item.split("=") for item in text.split()) if text != "?" else None
old, new = table(sys.argv[1]), table(sys.argv[2])
if old is None or new is None:
    print(1)
else:
    differ = [min(int(old.get(r, 1 << 62)), int(new.get(r, 1 << 62)))
              for r in set(old) | set(new) if old.get(r) != new.get(r)]
    print(min(differ) if differ else "")
PY
}

# Les verifications qui lisent l'API et la base du validateur. Codes : 0 bon ; 1 non ;
# 3 mis a l'ecart (ou plus au comite apres la relance) ; 5 aucune reference utilisable ;
# 6 erreur de CE validateur (son API ou sa base ne repond pas, ou mal), jamais confondue
# avec une reference absente ; 7 identite inconnue du comite ; 8 role du processus
# incoherent avec l'identite.
# La base est lue en lecture seule, sous le compte qui la possede (celui du service) : un
# fichier qu'elle creerait serait le sien. Le decodage des blocs est celui du code de la
# version demandee, extrait a part ($ARBRE_VOTES).
controle() {
  local qui=() p
  if [ "$(id -u)" = 0 ] && [ -e "$BASE" ]; then
    p="$(stat -c %U "$BASE" 2>/dev/null || echo root)"
    [ "$p" = root ] || qui=(runuser -u "$p" --)
  fi
  ${qui[@]+"${qui[@]}"} python3 -I -B -X pycache_prefix="$CACHE_PY" "$CONTROLE_PY" "$RPC_PORT" "$BASE" "${ARBRE_VOTES:-}" "$FRAICHEUR" "$@"
}
# Le Python des controles, ecrit une fois dans un fichier neuf (lisible par le compte de la
# base) : le script s'en sert, et le garde de la relance aussi (plus bas).
cat > "$CONTROLE_PY" <<'PY' || fin "ECHEC - le fichier des controles ne peut pas etre ecrit ($CONTROLE_PY) ; rien n'a ete change" 1
import hashlib, json, os, pathlib, sqlite3, sys, time, urllib.request

port, base, tree, fresh, what, args = sys.argv[1], sys.argv[2], sys.argv[3], int(sys.argv[4]), sys.argv[5], sys.argv[6:]
LOCAL = f"http://127.0.0.1:{port}"


class Local(Exception):
    """This validator's own API or base failed or answered badly: never taken for a missing reference."""


class Incomplete(Exception):
    """The network identities of the nodes of this machine could not all be read."""


def get(base_url, path, timeout=8):
    return json.load(urllib.request.urlopen(base_url + path, timeout=timeout))


def local(path, need=()):
    last = None
    for attempt in range(3):
        try:
            data = get(LOCAL, path)
            missing = [k for k in need if k not in data]
            if missing:
                raise KeyError(",".join(missing))
            return data
        except Exception as e:     # noqa: BLE001 - toute erreur locale se dit comme telle
            last = e
            if attempt < 2:
                time.sleep(1)
    raise Local(f"{path} ({type(last).__name__}: {last})")


def positive(value, what):
    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
        raise Local(f"{what} (hauteur invalide : {value!r})")
    return value


def status():
    s = local("/status", ("height", "genesis_hash", "is_validator"))
    positive(s["height"], "/status")
    return s


def height():
    return positive(local("/status", ("height",))["height"], "/status")


def committee():
    v = local("/validators", ("validators", "excluded"))
    seats = {x["address"]: int(x["votes"]) for x in v["validators"]}
    if not seats:
        raise Local("/validators (comite vide)")
    return seats, {x["address"]: x["until_epoch"] for x in v["excluded"]}


_code = []


def decoder():
    if not _code:
        if not tree:
            raise Local("decodage des blocs : code de la version demandee absent")
        sys.path.insert(0, tree)
        from regam.block import Block
        from regam.crypto import format_address
        _code.extend((Block, format_address))
    return _code


def counted(h):
    """The votes for block h that the chain itself checked and counted: those block h+1
    carries. Read in this node's own base, which holds only the blocks it accepted, each
    after checking the votes it carries (chain.py, _check_votes): a vote kept in the
    stored certificate but left out by its check is never there. The same reading for
    every version of the node (0.9.3 has no counted_signers in its API). Block h+1 must
    follow block h as the API gives it, and every vote it carries must be for block h.
    Returns (addresses, timestamp of block h+1 in ms)."""
    block_cls, fmt = decoder()
    mine = local(f"/block/{h}", ("hash",))
    row = None
    for attempt in range(3):
        try:
            con = sqlite3.connect(pathlib.Path(base).absolute().as_uri() + "?mode=ro", uri=True, timeout=5)
            try:
                row = con.execute("SELECT block FROM blocks WHERE height = ?", (h + 1,)).fetchone()
            finally:
                con.close()
        except sqlite3.Error as e:
            raise Local(f"base {base} ({type(e).__name__}: {e})")
        if row is not None:
            break
        time.sleep(0.5)
    if row is None:
        raise Local(f"base {base} : bloc {h + 1} absent")
    try:
        block = block_cls.decode(bytes(row[0]))
    except Exception as e:      # noqa: BLE001
        raise Local(f"base {base} : bloc {h + 1} illisible ({type(e).__name__})")
    if block.header.height != h + 1 or block.header.parent_hash.hex() != mine["hash"]:
        raise Local(f"base {base} : son bloc {h + 1} ne suit pas le bloc {h} que donne l'API")
    if any(v.height != h or v.block_hash.hex() != mine["hash"] for v in block.votes):
        raise Local(f"base {base} : un vote porte par le bloc {h + 1} n'est pas pour le bloc {h}")
    return {fmt(v.validator) for v in block.votes}, block.header.timestamp_ms


def quorum(total):               # regam/consensus.py : plus des deux tiers
    return total * 2 // 3 + 1


def fingerprint(seats, excluded):
    """The committee (seats and set-aside members), in 16 hex digits."""
    return hashlib.sha256(json.dumps([sorted(seats.items()), sorted(excluded.items())]).encode()).hexdigest()[:16]


def short(a):
    return a[:14] + "..." if len(a) > 17 else a


def role(me, seats, st):
    """'' when the process says it validates exactly when this identity has a seat."""
    if me in seats and st["is_validator"] is not True:
        return ("cette identite est au comite, mais le processus repond is_validator=false : "
                "il ne tient pas cette cle ou ne valide pas")
    if me not in seats and st["is_validator"] is True:
        return "le processus se dit validateur, mais cette identite n'est pas au comite : il tient une autre cle"
    return ""


def membre(me, genesis):
    st = status()
    if st["genesis_hash"] != genesis:
        print(f"ce noeud est sur la genese {st['genesis_hash'][:16]}..., pas sur la genese attendue {genesis[:16]}...")
        return 7
    seats, excluded = committee()
    if me not in seats and me not in excluded:
        print(f"identite : {short(me)} n'est pas au comite ({len(seats)} validateurs) ni mise a l'ecart : "
              "ce n'est pas la cle d'un validateur de cette chaine")
        return 7
    r = role(me, seats, st)
    if r:
        print(f"identite : {short(me)} ; {r}")
        return 8
    if me in excluded:
        print(f"identite : {short(me)}, mise a l'ecart jusqu'a l'epoque {excluded[me]} : elle ne vote pas en ce moment")
        return 3
    print(f"identite : {short(me)}, au comite avec {seats[me]} voix ; le processus valide (is_validator)")
    return 0


def quorum_check(me, wait, label, mode, decision, observed=5):
    # Si ce validateur s'arrete maintenant, ceux qui votent gardent-ils le quorum ? CHAQUE
    # bloc, du debut de ce controle jusqu'au DERNIER dont les votes sont connus (le bloc
    # d'avant la pointe : la pointe porte ses votes), doit avoir le quorum sans celui-ci,
    # avec les votes que la chaine a comptes, ponderes par les voix ; au moins `observed`
    # nouveaux blocs. La lecture continue tant qu'un bloc devient lisible pendant qu'on lit
    # (plusieurs blocs peuvent arriver entre deux lectures) : la derniere lecture avant la
    # decision est celle de la pointe, et elle n'a pas bouge. Le bloc qui porte les votes
    # du dernier bloc examine a au plus `fresh` secondes. Le comite est le meme au debut et
    # a la fin. Sinon, nouvelle observation (trois au plus). Modes « arret-comite » et
    # « arret-ecart » (le siege au debut de la mise a jour) : le siege et le role sont aussi
    # verifies ; mode « retour » : seul le quorum compte. La decision (pointe, date) est
    # ecrite dans `decision` : l'arret doit suivre aussitot.
    for attempt in range(1, 4):
        seats, excluded = committee()
        st = status()
        if mode.startswith("arret"):
            if me not in seats and (mode == "arret-comite" or me not in excluded):
                print(f"{label} : cette identite n'est plus au comite depuis le debut de la mise a jour : "
                      "rien ne sera arrete")
                return 7
            r = role(me, seats, st)
            if r:
                print(f"{label} : {r}")
                return 8
        start = st["height"]
        end = time.time() + wait
        while height() < start + observed + 1:
            if time.time() > end:
                print(f"{label} : la chaine n'a pas produit {observed} nouveaux blocs en {wait} s : "
                      "la participation des autres ne peut pas etre demontree")
                return 1
            time.sleep(2)
        seen, stamp = {}, {}
        settle = time.time() + wait
        while True:
            tip = height()
            for h in range(start + 1, tip):
                if h not in seen:
                    seen[h], stamp[h] = counted(h)
            seats2, excluded2 = committee()
            st2 = status()
            if height() == tip:
                break
            if time.time() > settle:
                print(f"{label} : la chaine avance plus vite que la lecture de ses votes : pas de decision sur "
                      "le dernier bloc")
                return 1
        if (seats2, excluded2) != (seats, excluded):
            print(f"{label} : le comite a change pendant l'observation : nouvelle observation")
            continue
        if mode.startswith("arret") and role(me, seats2, st2):
            print(f"{label} : {role(me, seats2, st2)}")
            return 8
        blocks = sorted(seen)
        total, need = sum(seats.values()), quorum(sum(seats.values()))
        weights = [sum(n for a, n in seats.items() if a in seen[h] and a != me) for h in blocks]
        print(f"{label} : comite : {len(seats)} validateurs, {total} voix ; quorum : {need} voix")
        print(f"  blocs {blocks[0]} a {blocks[-1]}, le dernier dont les votes sont connus (pointe {tip}) ; "
              f"votes comptes par la chaine, lus dans la base de ce validateur")
        print(f"  voix sans celui-ci, bloc par bloc : {weights} ; au dernier bloc : {weights[-1]} voix")
        idle = sorted(short(a) for a in seats if a not in seen[blocks[-1]])
        if idle:
            print("  absents du dernier bloc : " + ", ".join(idle))
        age = time.time() - stamp[blocks[-1]] / 1000
        if age > fresh:
            print(f"  le bloc {tip} date de {int(age)} s (plus de {fresh} s) : observation trop ancienne "
                  "(ce noeud rattrape-t-il la chaine ?)")
            if attempt == 3:
                return 1
            continue
        low = [h for h, w in zip(blocks, weights) if w < need]
        if low:
            print(f"  sans celui-ci, pas de quorum au bloc {', '.join(map(str, low))} : nouvelle observation"
                  if attempt < 3 else f"  sans celui-ci, pas de quorum au bloc {', '.join(map(str, low))}")
            if attempt == 3:
                return 1
            continue
        # « fd:3 » : le fichier ouvert par le script (root) ; ce Python tourne sous le
        # compte de la base et n'a pas a pouvoir l'ouvrir lui-meme
        with (os.fdopen(int(decision[3:]), "w") if decision.startswith("fd:") else open(decision, "w")) as f:
            f.write(f"{tip} {time.time():.3f} {fingerprint(seats, excluded)}\n")
        print(f"  decision a la pointe {tip} : le quorum tient sans celui-ci, jusqu'au bloc {blocks[-1]}")
        return 0
    print(f"{label} : pas d'observation fraiche et stable en trois essais : le quorum n'est pas demontre")
    return 1


def confirm(me, label, age_max, limit, decision):
    # Juste avant la demande de redemarrage (appele par le garde de la relance) : depuis la
    # decision (pointe T, ses blocs jusqu'a T-1 verifies), CHAQUE bloc devenu verifiable
    # (de T a la pointe moins un) doit avoir le quorum sans celui-ci ; le comite est celui
    # de la decision ; le dernier bloc (la pointe) a au plus `fresh` secondes. Toutes ces
    # lectures sont dans la boucle, et la derniere lecture de la chaine est celle de la
    # pointe, inchangee depuis le debut du tour. Puis, en dernier, sans plus rien lire : la
    # pointe sous `limit` (0 : pas de limite ; sinon le premier bloc trop pres d'une regle
    # que l'ancienne version ne connait pas) et la decision de `age_max` secondes au plus.
    with (os.fdopen(int(decision[3:])) if decision.startswith("fd:") else open(decision)) as f:
        parts = f.read().split()
    if len(parts) != 3 or not parts[0].isdigit():
        print(f"{label} : pas de decision de quorum lisible")
        return 1
    top, when, fp = int(parts[0]), float(parts[1]), parts[2]
    if time.time() - when > age_max:
        print(f"{label} : la decision de quorum a {time.time() - when:.1f} s, plus de {age_max} s")
        return 1
    seen, stamp = {}, {}
    end = time.time() + 30
    while True:
        tip = height()
        for h in range(top, tip):
            if h not in seen:
                seen[h], stamp[h] = counted(h)
        last = stamp[tip - 1] if tip - 1 in stamp else counted(tip - 1)[1]   # l'heure du bloc `tip`
        seats, excluded = committee()
        if height() == tip:                 # la derniere lecture : rien n'est venu pendant ce tour
            break
        if time.time() > end:
            print(f"{label} : la chaine avance plus vite que la lecture de ses votes")
            return 1
    if fingerprint(seats, excluded) != fp:
        print(f"{label} : le comite a change depuis la decision")
        return 1
    need = quorum(sum(seats.values()))
    blocks = sorted(seen)
    if blocks:
        weights = [sum(n for a, n in seats.items() if a in seen[h] and a != me) for h in blocks]
        print(f"{label} : blocs {blocks[0]} a {blocks[-1]}, devenus verifiables depuis la decision (pointe {tip}) ; "
              f"voix sans celui-ci : {weights} ; quorum : {need}")
        low = [h for h, w in zip(blocks, weights) if w < need]
        if low:
            print(f"  sans celui-ci, pas de quorum au bloc {', '.join(map(str, low))}")
            return 1
    else:
        print(f"{label} : aucun bloc nouveau depuis la decision (pointe {tip}, relue en dernier)")
    old = time.time() - last / 1000
    if old > fresh:
        print(f"  le bloc {tip} date de {old:.1f} s (plus de {fresh} s) : la chaine n'avance plus, "
              f"le quorum n'est plus demontre")
        return 1
    if limit and tip >= limit:
        print(f"  la chaine est au bloc {tip} : trop pres de la regle nouvelle (limite {limit})")
        return 1
    age = time.time() - when            # en dernier : rien ne sera plus lu avant la demande
    if age > age_max:
        print(f"  la decision de quorum a {age:.1f} s au moment de repondre, plus de {age_max} s")
        return 1
    print(f"  le quorum tient toujours sans celui-ci (decision de {age:.1f} s, bloc {tip} de {old:.1f} s)")
    return 0


def compare(ref, genesis, own, wait):
    # Une reference utilisable : joignable, sur la genese attendue, independante (son
    # identite reseau n'est pas celle d'un noeud de cette machine, toutes lues), pas en
    # retard de plus de 30 blocs, et complete. Alors un bloc commun : meme empreinte, meme
    # racine d'etat. Une reference en AVANCE de plus de 30 blocs apres `wait` secondes :
    # c'est ce validateur qui ne suit pas, un echec (pas une reference inutilisable).
    # True : d'accord ; False : divergence verifiee, ou ce validateur en retard ; None :
    # reference inutilisable, on essaie la suivante.
    try:
        theirs = get(ref, "/peers", timeout=10)
        node_id = theirs["node_id"]
    except Exception as e:      # noqa: BLE001
        print(f"reference {ref} : independance non demontree (/peers : {type(e).__name__}) : inutilisable")
        return None
    if node_id in own:
        print(f"reference {ref} : c'est un noeud de cette machine (meme identite reseau) : pas independante")
        return None
    end = time.time() + wait
    while True:
        mine = status()
        if mine["genesis_hash"] != genesis:
            raise Local("/status (genese inattendue)")
        try:
            theirs = get(ref, "/status", timeout=10)
            their_height, their_genesis = theirs["height"], theirs["genesis_hash"]
        except Exception as e:  # noqa: BLE001
            print(f"reference {ref} injoignable ou reponse incomplete ({type(e).__name__})")
            return None
        if not isinstance(their_height, int) or isinstance(their_height, bool) or their_height <= 0:
            print(f"reference {ref} : hauteur invalide ({their_height!r}) : inutilisable")
            return None
        if their_genesis != genesis:
            print(f"reference {ref} : autre chaine (genese differente) : inutilisable")
            return None
        gap = their_height - mine["height"]
        if abs(gap) > 30 and time.time() < end:
            time.sleep(5)
            continue
        if gap < -30:
            print(f"reference {ref} : {-gap} blocs de retard : perimee, inutilisable")
            return None
        if gap > 30:
            print(f"ce validateur a {gap} blocs de retard sur la reference {ref} apres {wait} s : il ne suit pas la chaine")
            return False
        common = min(mine["height"], their_height) - 2
        if common < 1:
            print(f"reference {ref} : pas encore de bloc commun : inutilisable")
            return None
        a = local(f"/block/{common}", ("hash", "state_root"))
        if not (isinstance(a["hash"], str) and a["hash"] and isinstance(a["state_root"], str) and a["state_root"]):
            raise Local(f"/block/{common} (empreinte ou racine d'etat vide)")
        try:
            b = get(ref, f"/block/{common}", timeout=10)
            b_hash, b_root = b["hash"], b["state_root"]
        except Exception as e:  # noqa: BLE001
            print(f"reference {ref} : bloc {common} illisible ou incomplet chez elle ({type(e).__name__}) : inutilisable")
            return None
        if not (isinstance(b_hash, str) and b_hash and isinstance(b_root, str) and b_root):
            print(f"reference {ref} : bloc {common} sans empreinte ou sans racine d'etat : inutilisable")
            return None
        same = a["hash"] == b_hash and a["state_root"] == b_root
        print(f"reference {ref} : hauteur {their_height} (ecart {gap:+d}) ; bloc {common} : "
              f"{'meme empreinte' if a['hash'] == b_hash else 'EMPREINTE DIFFERENTE'}, "
              f"{'meme racine d etat' if a['state_root'] == b_root else 'RACINE D ETAT DIFFERENTE'}")
        return same


def votes(me, wait, start):
    # Le validateur revote-t-il ? Present dans au moins 8 de 10 blocs, tous posterieurs a
    # la hauteur de reprise `start` (lue et validee avant), avec les votes que la chaine a
    # comptes (lus dans la base). Des signatures plus anciennes ne prouvent rien. Mis a
    # l'ecart ou hors du comite : 3. Le processus doit se dire validateur (role).
    positive(start, "hauteur de reprise")
    end = time.time() + wait
    while True:
        seats, excluded = committee()
        if me in excluded:
            print(f"le validateur est mis a l'ecart jusqu'a l'epoque {excluded[me]} (absence trop longue) : "
                  "il ne vote pas avant")
            return 3
        if me not in seats:
            print("le validateur n'est pas au comite : il ne vote pas")
            return 3
        st = status()
        r = role(me, seats, st)
        if r:
            print(r)
            return 8
        tip = st["height"]
        first = max(start + 1, tip - 10)
        got = [me in counted(h)[0] for h in range(first, tip)]
        if len(got) >= 10 and sum(got) >= 8:
            print(f"hauteur de reprise {start} ; au comite avec {seats[me]} voix ; sa voix est dans {sum(got)} "
                  f"des 10 nouveaux blocs ({first} a {tip - 1}, votes comptes par la chaine)")
            return 0
        if time.time() > end:
            if len(got) < 10:
                print(f"hauteur de reprise {start} : seulement {len(got)} nouveaux blocs apres {wait} s, il en "
                      "faut 10 : aucune preuve qu'il vote")
            else:
                print(f"hauteur de reprise {start} ; au comite avec {seats[me]} voix, mais sa voix n'est que dans "
                      f"{sum(got)} des 10 nouveaux blocs apres {wait} s")
            return 1
        time.sleep(3)


def own_ids(public_port, gateway):
    """The network identities of the nodes of this machine. The validator's must be read
    (Local otherwise). The gateway's too, unless systemd says for sure that none runs
    (`gateway` is « facultative » then): an identity left unread could be the reference's,
    which would then be this machine itself (Incomplete)."""
    ids = set()
    try:
        ids.add(local("/peers", ("node_id",))["node_id"])
    except Local as e:
        raise Local(f"/peers de ce validateur : {e}")
    last = None
    for attempt in range(3):
        try:
            ids.add(get(f"http://127.0.0.1:{public_port}", "/peers", timeout=5)["node_id"])
            return ids
        except Exception as e:  # noqa: BLE001
            last = e
            time.sleep(1)
    if gateway != "facultative":
        raise Incomplete(f"la passerelle de cette machine (port {public_port}) ne donne pas son identite reseau "
                         f"({type(last).__name__}) : l'independance d'une reference ne peut pas etre etablie")
    return ids


try:
    if what == "membre":
        sys.exit(membre(args[0], args[1]))
    if what == "quorum":
        sys.exit(quorum_check(args[0], int(args[1]), args[2], args[3], args[4]))
    if what == "votes":
        sys.exit(votes(args[0], int(args[1]), int(args[2])))
    if what == "confirmer":
        sys.exit(confirm(args[0], args[1], int(args[2]), int(args[3]), args[4]))
    if what == "reference":
        genesis, public_port, gateway, wait, refs = args[0], args[1], args[2], int(args[3]), args[4:]
        try:
            own = own_ids(public_port, gateway)
        except Incomplete as e:
            print(f"comparaison non realisee : {e}")
            sys.exit(5)
        for ref in refs:
            result = compare(ref, genesis, own, wait)
            if result is None:
                continue
            if result:
                print(f"chaine comparee avec {ref} : d'accord")
                sys.exit(0)
            sys.exit(1)
        print("comparaison non realisee : aucune reference utilisable (" + " ".join(refs) + ")")
        sys.exit(5)
except Local as e:
    print(f"erreur locale : ce validateur ne repond pas, ou mal : {e}")
    sys.exit(6)
PY
# L'adresse de ce validateur, lue dans sa cle (seule l'adresse publique est affichee).
adresse() {
  if essai && [ -n "${REGAM_ADRESSE:-}" ]; then echo "$REGAM_ADRESSE"; return; fi
  [ -r "$CLE" ] || { echo ""; return; }
  py - "$CODE" "$CLE" <<'PY' 2>/dev/null || echo ""
import json, sys
sys.path.insert(0, sys.argv[1])
from regam.crypto import KeyPair, format_address
print(format_address(KeyPair.from_seed(bytes.fromhex(json.load(open(sys.argv[2]))["private_key"])).address))
PY
}
quorum_tient() { controle quorum "$ADRESSE" "$ATTENTE_BLOC" "$1" "${2:-arret-$SIEGE0}" fd:3 3>"$DECISION"; }

# Le garde de la relance : un « systemctl » place devant le vrai, le temps de la commande
# qui relance le validateur (celle de la nouvelle version : « relancer » ; celle de
# l'ancienne pour un retour : sa mise a jour sans argument, inchangee). Il transmet tout
# au vrai systemctl, sauf une demande qui redemarre, demarre ou arrete le validateur
# (restart, start, stop, kill, try-restart...), qui ne part qu'apres une confirmation faite
# a cet instant, apres tout ce que la commande fait avant :
#   quorum : chaque bloc devenu verifiable depuis la derniere decision de quorum garde le
#            quorum sans ce validateur, le comite n'a pas change, la decision a au plus
#            AGE_DECISION secondes, et la pointe reste sous la limite donnee (la marge avant
#            une regle que l'ancienne version ne connait pas) ;
#   arrete : systemd dit encore que le validateur est arrete (inactive ou failed).
# Un refus laisse le fichier $GARDE/refus, et la commande echoue : rien n'est redemarre.
ecrire_garde() {
  local mode="$1" limite="${2:-0}" reel compte="" p
  reel="$(command -v systemctl)" || return 1
  if [ "$(id -u)" = 0 ] && [ -e "$BASE" ]; then
    p="$(stat -c %U "$BASE" 2>/dev/null || echo root)"
    [ "$p" = root ] || compte="runuser -u $(printf %q "$p") --"
  fi
  rm -f "$GARDE/refus" || return 1
  {
    echo '#!/bin/bash'
    echo '# deploy/mise-a-jour.sh : la demande de redemarrage du validateur ne part qu apres une confirmation.'
    printf 'REEL=%q\n' "$reel"
    echo 'verbe=""; cible=0'
    echo 'for a in "$@"; do'
    echo '  case "$a" in -*) ;; *) [ -n "$verbe" ] || verbe="$a" ;; esac'
    echo '  case "$a" in regam-validator|regam-validator.service) cible=1 ;; esac'
    echo 'done'
    echo 'case "$verbe" in'
    echo '  restart|start|stop|kill|try-restart|reload-or-restart|try-reload-or-restart|condrestart|force-reload) ;;'
    echo '  *) cible=0 ;;'
    echo 'esac'
    echo 'if [ "$cible" = 1 ]; then'
    if [ "$mode" = quorum ]; then
      printf '  if ! %s python3 -I -B -X pycache_prefix=%q %q %q %q %q %q confirmer %q %q %q %q fd:3 3<%q; then\n' \
        "$compte" "$CACHE_PY" "$CONTROLE_PY" "$RPC_PORT" "$BASE" "${ARBRE_VOTES:-}" "$FRAICHEUR" "$ADRESSE" \
        "confirmation juste avant la relance" "$AGE_DECISION" "$limite" "$DECISION"
    else
      echo '  e="$("$REEL" show -p ActiveState --value regam-validator 2>/dev/null)"'
      echo '  echo "confirmation juste avant la relance : systemd dit que le validateur est ${e:-illisible}"'
      if [ "$limite" != 0 ]; then
        # la marge aussi : la hauteur comme retour_possible() l'estime (au moins un bloc
        # toutes les 2 s depuis le debut, ou plus si l'API du validateur repond encore)
        printf '  h=$(( %d + ($(date +%%s) - %d) / 2 ))\n' "$H0" "$DEBUT"
        printf '  l="$(python3 -I -c %q %q 2>/dev/null)" && [ "$l" -gt "$h" ] 2>/dev/null && h="$l"\n' \
          'import json,sys,urllib.request; print(int(json.load(urllib.request.urlopen(f"http://127.0.0.1:{sys.argv[1]}/status", timeout=5))["height"]))' \
          "$RPC_PORT"
        printf '  echo "confirmation juste avant la relance : la chaine est au bloc $h environ (limite %d)"\n' "$limite"
        printf '  if { [ "$e" != inactive ] && [ "$e" != failed ]; } || [ "$h" -ge %d ]; then\n' "$limite"
      else
        echo '  if [ "$e" != inactive ] && [ "$e" != failed ]; then'
      fi
    fi
    printf '    : > %q\n' "$GARDE/refus"
    echo '    echo "RELANCE DU VALIDATEUR REFUSEE juste avant la demande (systemctl $verbe, voir ci-dessus) : rien n est redemarre"'
    echo '    exit 1'
    echo '  fi'
    echo 'fi'
    echo 'exec "$REEL" "$@"'
  } > "$GARDE/systemctl" || return 1
  chmod 755 "$GARDE/systemctl"
}
avec_garde() { PATH="$GARDE:$PATH" "$@"; }

# La machine, l'identite, le lien entre la cle et le service. Sort du script (ECHEC,
# code 1) si l'un manque ; rien n'a encore ete change.
identite() {
  local u
  u="$(unite "$SERVICE")" || fin "ECHEC - lecture de systemd impossible ($SERVICE) ; rien n'a ete change" 1
  if [ "$u" = absente ] && [ ! -e "$CLE" ]; then
    if [ "$(unite regam-public || echo ?)" = activee ]; then
      echo "cette machine n'a pas de validateur (service $SERVICE absent, pas de cle $CLE) :"
      echo "c'est une passerelle observatrice. Ce script ne met a jour que les validateurs."
    else
      echo "cette machine n'a pas de validateur REGAM (service $SERVICE absent, pas de cle $CLE)"
    fi
    fin "ECHEC - pas de validateur sur cette machine ; rien n'a ete change" 1
  fi
  [ "$u" = activee ] || fin "ECHEC - le service $SERVICE est $u sur cette machine ; rien n'a ete change" 1
  ADRESSE="$(adresse)"
  if [ -z "$ADRESSE" ]; then
    echo "la cle $CLE est absente ou illisible : sans l'identite du validateur, ni le quorum"
    echo "ni ses votes ne peuvent etre verifies (aucune donnee de la cle n'est affichee)"
    fin "ECHEC - identite du validateur illisible ; rien n'a ete change" 1
  fi
  lien_service || fin "ECHEC - le service $SERVICE n'utilise pas le dossier $DONNEES de la cle lue ici ; rien n'a ete change" 1
}

echo "== 1/7 Cette machine et son validateur"
identite
if [ "$MODE" = identite ]; then
  # Lecture seule, pour l'inventaire de mise-a-jour-tous.sh : une ligne, rien d'autre.
  # Code 0 seulement pour une identite qui a un siege au comite (ni mise a l'ecart, ni
  # absente, ni un role incoherent).
  G="$(lire_sur "$RPC_PORT" genesis_hash)" || { echo "IDENTITE ERREUR api"; exit 1; }
  [ "$G" = "$GENESE" ] || { echo "IDENTITE ERREUR genese $G"; exit 1; }
  if controle membre "$ADRESSE" "$GENESE" >/dev/null; then
    SIEGE=comite
  else
    case "$?" in 3) SIEGE=ecart ;; 7) SIEGE=absent ;; 8) SIEGE=role ;; *) SIEGE=erreur ;; esac
  fi
  echo "IDENTITE adresse=$ADRESSE siege=$SIEGE version=$(etat version) hauteur=$(etat height) commit=$(git rev-parse HEAD)"
  [ "$SIEGE" = comite ]
  exit $?
fi

[ -z "$(git status --porcelain --untracked-files=no)" ] || { git status --short --untracked-files=no; fin "ECHEC - des fichiers du code ont ete modifies sur ce serveur" 1; }
AVANT="$(git rev-parse HEAD)"
git fetch -q origin || fin "ECHEC - git fetch a echoue ; rien n'a ete change" 1
APRES="$(git rev-parse --verify -q "$CIBLE^{commit}")" || fin "ECHEC - version inconnue : $CIBLE" 1
ARBRE="$(extraire "$APRES")" || fin "ECHEC - le code de la version $CIBLE ne peut pas etre extrait ; rien n'a ete change" 1
ARBRE_VOTES="$ARBRE"
if essai && [ -n "${REGAM_ARBRE_VOTES:-}" ]; then ARBRE_VOTES="$REGAM_ARBRE_VOTES"; fi
H0="$(hauteur_sure)" || H0=0
SIEGE0=comite
echo "version installee : $(git rev-parse --short "$AVANT")   version demandee : $(git rev-parse --short "$APRES")"
echo "hauteur $H0, $(etat validators) validateurs"
if [ "$H0" -gt 0 ]; then
  G0="$(lire_sur "$RPC_PORT" genesis_hash)" || fin "ECHEC - la genese de ce validateur est illisible (son API ne repond pas) ; rien n'a ete change" 1
  [ "$G0" = "$GENESE" ] || fin "ECHEC - ce validateur n'est pas sur la genese attendue ($GENESE) ; rien n'a ete change" 1
  controle membre "$ADRESSE" "$GENESE" && M=0 || M=$?
  case "$M" in
    0) SIEGE0=comite ;;
    3) SIEGE0=ecart ;;
    8) fin "ECHEC - le role du processus ne correspond pas a cette identite (voir ci-dessus) ; rien n'a ete change" 1 ;;
    *) fin "ECHEC - cette identite n'est pas au comite (ou l'API ne repond pas) ; rien n'a ete change" 1 ;;
  esac
elif [ "${REGAM_FORCER:-0}" = 1 ]; then
  echo "le validateur ne repond pas : sa genese et son siege seront verifies apres la relance"
fi
if [ -z "${REGAM_ATTENTE_API:-}" ]; then
  ATTENTE_API=$(( H0 * 9 / 1000 + 600 ))         # trois fois le temps mesure a Paris, plus 10 min
  [ "$ATTENTE_API" -ge 900 ] || ATTENTE_API=900
else
  ATTENTE_API="$REGAM_ATTENTE_API"
fi

# --- ce qui est en cours, et les relances obligatoires de la passerelle et du mineur ---
fin_marqueur() { rm -rf "$EN_COURS" "$SAUVEGARDE" "$SAUVEGARDE.tmp"; }
# Dans une fonction appelee avec && ou ||, bash n'arrete rien tout seul (set -e n'y joue
# pas) : chaque etape ci-dessous est verifiee une par une.
ecrire() {   # $1 fichier, puis ses lignes : ecrit a cote, mis sur le disque, puis renomme
  local f="$1"; shift
  if [ "$#" -gt 0 ]; then printf '%s\n' "$@" > "$f.tmp" || return 1; else : > "$f.tmp" || return 1; fi
  sync "$f.tmp" || return 1
  mv -f "$f.tmp" "$f" || return 1
}
# Une relance obligatoire : « commit service ». Notee pour chaque service de la liste,
# quel que soit ce que systemd en dit sur le moment, AVANT que le code change ; retiree
# seulement apres une relance verifiee (nouveau processus qui tient), ou quand systemd
# dit pour sur que le service n'existe pas, ou ne tourne pas et n'est pas active. Le
# fichier doit etre un fichier ordinaire et lisible : sinon, rien ne commence ; et un
# service dont l'obligation ne peut pas etre lue est relance, par prudence.
lire_obligations() {   # les lignes qui ne correspondent pas au motif $1 ; code 1 si illisible
  [ -e "$EN_ATTENTE" ] || return 0
  [ -f "$EN_ATTENTE" ] || return 1
  grep -v -- "$1" "$EN_ATTENTE"
  [ "$?" -le 1 ]
}
en_attente() {
  local c
  [ -e "$EN_ATTENTE" ] || return 1
  grep -qx -- "$(git rev-parse HEAD) $1" "$EN_ATTENTE" 2>/dev/null && c=0 || c=$?
  [ "$c" != 1 ] || return 1
  [ "$c" = 0 ] || echo "$1 : les relances obligatoires ($EN_ATTENTE) ne peuvent pas etre lues : relance par prudence"
  return 0
}
noter_obligations() {   # « $1 service » pour chaque service ; les lignes des autres commits restent
  local s out lignes=()
  out="$(lire_obligations "^$1 ")" || { echo "les relances obligatoires ($EN_ATTENTE) ne peuvent pas etre lues"; return 1; }
  [ -z "$out" ] || mapfile -t lignes <<< "$out"
  for s in $AUXILIAIRES; do lignes+=("$1 $s"); done
  ecrire "$EN_ATTENTE" "${lignes[@]}" || { echo "les relances obligatoires ($EN_ATTENTE) ne peuvent pas etre ecrites"; return 1; }
}
filtrer_attente() {   # enleve les lignes du motif $1 ; un echec laisse une relance de trop, jamais de moins
  local out lignes=()
  [ -e "$EN_ATTENTE" ] || return 0
  if out="$(lire_obligations "$1")"; then
    [ -z "$out" ] || mapfile -t lignes <<< "$out"
    ecrire "$EN_ATTENTE" ${lignes[@]+"${lignes[@]}"} && return 0
  fi
  echo "ATTENTION : $EN_ATTENTE ne peut pas etre mis a jour (une relance de trop au prochain lancement)"
}
retirer_attente() { filtrer_attente "^$(git rev-parse HEAD) $1\$"; }   # faite, pour ce service
retirer_commit() { filtrer_attente "^$1 "; }                          # ce code n'est plus en place
garder_en_place() {   # a la fin : les lignes des autres commits ne servent plus
  local out c lignes=()
  [ -e "$EN_ATTENTE" ] || return 0
  if [ -f "$EN_ATTENTE" ]; then
    out="$(grep -- "^$(git rev-parse HEAD) " "$EN_ATTENTE")" && c=0 || c=$?
    if [ "$c" -le 1 ]; then
      [ -z "$out" ] || mapfile -t lignes <<< "$out"
      ecrire "$EN_ATTENTE" ${lignes[@]+"${lignes[@]}"} && return 0
    fi
  fi
  echo "ATTENTION : $EN_ATTENTE ne peut pas etre nettoye"
}
# L'unite systemd et le raccourci, tels qu'avant la preparation, pour les remettre tels quels
# si la mise a jour est annulee avant la relance (l'ancienne version n'a pas a savoir les
# ecrire). La sauvegarde est faite dans un dossier temporaire : chaque fichier copie,
# compare octet pour octet a l'original, son empreinte notee dans un manifeste ecrit en
# dernier ; le dossier ne devient la sauvegarde qu'une fois tout verifie. Une restauration
# ne met en place qu'une copie dont l'empreinte est celle du manifeste, d'abord a cote,
# puis par renommage. Si l'integrite ne peut pas etre demontree, rien de douteux n'est mis
# en place et la sauvegarde est gardee (fichier « a-regarder » : le lancement suivant
# s'arrete tant qu'elle est la).
empreinte() { local e; e="$(sha256sum < "$1")" || return 1; echo "${e%% *}"; }
cible_de() {
  case "$1" in
    "$(basename "$UNITE_FICHIER")") echo "$UNITE_FICHIER" ;;
    "$(basename "$RACCOURCI")") echo "$RACCOURCI" ;;
    *) return 1 ;;
  esac
}
sauver_unite() {
  local f n e t="$SAUVEGARDE.tmp"
  rm -rf "$t" || return 1
  mkdir -p "$t" || return 1
  : > "$t/manifeste.part" || return 1
  for f in "$UNITE_FICHIER" "$RACCOURCI"; do
    n="$(basename "$f")"
    if [ -e "$f" ] || [ -L "$f" ]; then
      if [ ! -f "$f" ] || [ -L "$f" ]; then echo "sauvegarde : $f n'est pas un fichier ordinaire"; return 1; fi
      cp -p "$f" "$t/$n" || { echo "sauvegarde : la copie de $f a echoue"; return 1; }
      cmp -s "$f" "$t/$n" || { echo "sauvegarde : la copie de $f n'est pas identique a l'original"; return 1; }
      e="$(empreinte "$t/$n")" || return 1
      echo "$e $n" >> "$t/manifeste.part" || return 1
    else
      echo "absent $n" >> "$t/manifeste.part" || return 1
    fi
  done
  sync "$t"/* || return 1
  mv "$t/manifeste.part" "$t/manifeste" || return 1
  rm -rf "$SAUVEGARDE" || return 1
  mv "$t" "$SAUVEGARDE" || return 1
}
# La sauvegarde est demontree intacte : un manifeste complet (il finit par une fin de
# ligne) d'exactement deux lignes, une pour l'unite et une pour le raccourci, chacune
# « <sha256 en 64 hex> <nom> » ou « absent <nom> » ; chaque copie a l'empreinte donnee.
sauvegarde_valide() {
  local m="$SAUVEGARDE/manifeste" u r e n reste nl=0 nu=0 nr=0
  u="$(basename "$UNITE_FICHIER")"; r="$(basename "$RACCOURCI")"
  [ "$u" != "$r" ] || return 1
  [ -f "$m" ] && [ ! -L "$m" ] && [ -s "$m" ] || return 1
  [ -z "$(tail -c 1 "$m")" ] || return 1
  while read -r e n reste; do
    nl=$((nl + 1))
    [ -n "$e" ] && [ -n "$n" ] && [ -z "$reste" ] || return 1
    case "$n" in
      "$u") nu=$((nu + 1)) ;;
      "$r") nr=$((nr + 1)) ;;
      *) return 1 ;;
    esac
    if [ "$e" = absent ]; then
      [ ! -e "$SAUVEGARDE/$n" ] && [ ! -L "$SAUVEGARDE/$n" ] || return 1
      continue
    fi
    [[ "$e" =~ ^[0-9a-f]{64}$ ]] || return 1
    [ -f "$SAUVEGARDE/$n" ] && [ ! -L "$SAUVEGARDE/$n" ] || return 1
    [ "$(empreinte "$SAUVEGARDE/$n" 2>/dev/null)" = "$e" ] || return 1
  done < "$m"
  [ "$nl" = 2 ] && [ "$nu" = 1 ] && [ "$nr" = 1 ]
}
# L'integrite n'est pas demontree : la sauvegarde est gardee telle quelle, et un marqueur
# arrete tout lancement suivant jusqu'a ce que quelqu'un ait regarde.
garder_sauvegarde() {
  mkdir -p "$SAUVEGARDE" 2>/dev/null && : > "$SAUVEGARDE/a-regarder" 2>/dev/null \
    || echo "ATTENTION : le marqueur $SAUVEGARDE/a-regarder ne peut pas etre ecrit : ne relancer aucune mise a jour sur ce serveur avant d'avoir regarde"
}
# 0 : remis tels quels et verifies (ou rien a remettre : la preparation n'a pas eu lieu) ;
# 1 : integrite non demontree, la sauvegarde est gardee.
restaurer_unite() {
  local e n f tmp
  [ "$PREPARE_FAIT" = 1 ] || return 0
  if ! sauvegarde_valide; then
    echo "restauration : la sauvegarde ($SAUVEGARDE) est absente ou abimee : rien n'est remis"; return 1
  fi
  while read -r e n; do
    f="$(cible_de "$n")" || return 1
    if [ "$e" = absent ]; then rm -f "$f" || return 1; continue; fi
    [ "$(empreinte "$f" 2>/dev/null)" = "$e" ] && continue          # deja tel quel
    tmp="$f.regam-restauration"
    cp -p "$SAUVEGARDE/$n" "$tmp" && [ "$(empreinte "$tmp" 2>/dev/null)" = "$e" ] \
      || { rm -f "$tmp"; echo "restauration : la copie de $n n'est pas celle de la sauvegarde : rien n'est remis"; return 1; }
    mv -f "$tmp" "$f" || { rm -f "$tmp"; echo "restauration : $f ne peut pas etre remplace"; return 1; }
    [ "$(empreinte "$f" 2>/dev/null)" = "$e" ] || { echo "restauration : $f n'a pas l'empreinte de la sauvegarde"; return 1; }
  done < "$SAUVEGARDE/manifeste"
  systemctl daemon-reload || { echo "restauration : systemctl daemon-reload a echoue"; return 1; }
}

# Une mise a jour coupee (le fichier EN_COURS dit d'ou elle venait) reprend la ou elle en
# etait. Le code de la version demandee est en place : le validateur a-t-il ete relance
# dessus ? Sa version le dit ; une API qui repond sans version (0.9.3) : non.
REPRISE_MAJ=0
if [ -e "$SAUVEGARDE/a-regarder" ]; then
  fin "ECHEC - une mise a jour precedente n'a pas pu remettre l'unite systemd d'avant de facon verifiee : sa sauvegarde est gardee dans $SAUVEGARDE ; a regarder (puis supprimer ce dossier) ; rien n'a ete change" 1
fi
if [ -f "$EN_COURS" ]; then
  read -r EC_AVANT EC_APRES < "$EN_COURS" || true
  if [ "${EC_APRES:-}" = "$AVANT" ] && [ "$AVANT" = "$APRES" ]; then
    purger_caches || fin "ECHEC - les caches Python du code en place ne peuvent pas etre effaces ; rien n'a ete change" 1
    NOUVELLE="$(version_du_code 2>/dev/null)" || fin "ECHEC - une mise a jour vers ce commit a ete coupee, et son code ne se charge pas ; rien n'a ete change" 1
    EC_VERSION="$(version_tournante)" \
      || fin "ECHEC - une mise a jour vers ce commit a ete coupee, et le validateur ne repond pas (version illisible) : relancer quand son API repond ; rien n'a ete change" 1
    if [ "$EC_VERSION" != "$NOUVELLE" ]; then
      echo "reprise : une mise a jour de $(git rev-parse --short "$EC_AVANT") vers $(git rev-parse --short "$APRES") a ete coupee avant la relance (le validateur tourne encore : $EC_VERSION)"
      AVANT="$EC_AVANT"; REPRISE_MAJ=1; PREPARE_FAIT=1    # la mise a jour coupee a pu preparer
    else
      echo "une mise a jour vers ce commit a ete coupee apres la relance (le validateur tourne $EC_VERSION) : tout est verifie ci-dessous"
      fin_marqueur
    fi
  elif [ "${EC_AVANT:-}" = "$AVANT" ]; then
    retirer_commit "$EC_APRES"; fin_marqueur     # coupee avant que le code change : rien a reprendre
  elif [ "${EC_APRES:-}" = "$AVANT" ]; then
    fin "ECHEC - une mise a jour vers $(git rev-parse --short "$AVANT") a ete coupee avant la relance du validateur : relancer d'abord la meme commande avec ce commit ($AVANT) ; rien n'a ete change" 1
  else
    fin "ECHEC - etat de mise a jour incoherent ($EN_COURS : ${EC_AVANT:-?} vers ${EC_APRES:-?}, code en place $AVANT) : a regarder" 1
  fi
fi

# Verifie le validateur qui tourne : 0 tout est prouve ; 1 non (RAISON dit pourquoi) ;
# 3 mis a l'ecart ; 5 tout est prouve sauf l'accord avec une reference.
verifier() {
  local reprise="$1" quelle="$2" r v g p
  g="$(lire_sur "$RPC_PORT" genesis_hash)" || { RAISON="l'API du validateur ne repond pas"; return 1; }
  [ "$g" = "$GENESE" ] || { RAISON="la genese n'est pas celle attendue"; return 1; }
  CHARGEE="$(lire_sur "$RPC_PORT" version || echo "")"
  if [ "$CHARGEE" != "$VERSION" ]; then
    RAISON="le validateur ne tourne pas $quelle (il annonce « ${CHARGEE:-rien} », attendu $VERSION)"; return 1
  fi
  echo "version chargee : $CHARGEE ; genese : ${GENESE:0:16}..."
  avance "$ATTENTE_BLOC" || { RAISON="le validateur ne suit pas la chaine"; return 1; }
  r=0
  case "$REFERENCES" in
    non) echo "pas de comparaison avec une reference (REGAM_REFERENCE=non)" ;;
    lot) echo "comparaison de chaine : faite par mise-a-jour-tous.sh, entre deux serveurs" ;;
    *)
      p=exigee
      if [ "$(unite regam-public || echo ?)" = absente ] || arrete regam-public; then p=facultative; fi
      # shellcheck disable=SC2086
      controle reference "$GENESE" "$PUBLIC_PORT" "$p" "$ATTENTE_REF" $REFERENCES && r=0 || r=$?
      case "$r" in
        0|5) ;;
        6) RAISON="erreur locale pendant la comparaison avec la reference"; return 1 ;;
        *) RAISON="le validateur n'est pas d'accord avec la reference, ou ne la suit pas"; return 1 ;;
      esac ;;
  esac
  controle votes "$ADRESSE" "$ATTENTE_VOTE" "$reprise" && v=0 || v=$?
  case "$v" in
    0) ;;
    3) return 3 ;;
    6) RAISON="erreur locale pendant la verification des votes"; return 1 ;;
    8) RAISON="le processus relance ne valide pas avec cette identite"; return 1 ;;
    *) RAISON="le validateur ne vote pas"; return 1 ;;
  esac
  return "$r"
}
# Le dernier controle du validateur, apres la passerelle et le mineur : il tourne, avec
# la bonne version, sa chaine avance et il vote dans 10 nouveaux blocs.
controle_final() {
  local h v
  echo "== Controle final du validateur, apres la passerelle et le mineur"
  h="$(hauteur_sure)" || { RAISON="l'API du validateur ne repond plus"; return 1; }
  v="$(lire_sur "$RPC_PORT" version || echo "")"
  [ "$v" = "$VERSION" ] || { RAISON="le validateur annonce « ${v:-rien} », attendu $VERSION"; return 1; }
  avance "$ATTENTE_BLOC" || { RAISON="le validateur ne suit plus la chaine"; return 1; }
  controle votes "$ADRESSE" "$ATTENTE_VOTE" "$h" && v=0 || v=$?
  [ "$v" = 0 ] || { RAISON="le validateur ne vote plus"; return 1; }
}

# La passerelle et le mineur de cette machine, un par un, apres le validateur. Un service
# qui a une relance obligatoire pour ce commit est relance ; un autre est controle, et
# relance seulement s'il ne va pas. Chaque relance doit donner un nouveau processus qui
# tient. Une lecture ratee de systemd ne retire jamais une obligation. Retourne 1 si l'un
# d'eux ne va pas ; chacun est dit a part.
auxiliaires() {
  local s u bon=0
  for s in $AUXILIAIRES; do
    if ! u="$(unite "$s")"; then
      if en_attente "$s"; then echo "$s : lecture de systemd impossible ; sa relance reste a faire"
      else echo "$s : lecture de systemd impossible"; fi
      bon=1; continue
    fi
    if [ "$u" = absente ]; then
      retirer_attente "$s"; echo "$s : absent de cette machine, rien a faire"; continue
    fi
    if [ "$u" = desactivee ]; then
      if arrete "$s"; then retirer_attente "$s"; echo "$s : desactive et arrete sur cette machine, rien a faire"; continue; fi
      echo "$s : desactive, mais il tourne (ou systemd ne dit pas qu'il est arrete) : il est traite comme les autres"
    fi
    if en_attente "$s"; then
      echo "$s attend sa relance pour cette version"
      relancer_aux "$s" || bon=1
    elif aux_bon "$s"; then
      :
    else
      echo "$s ne va pas : relance de $s seul (le validateur n'est pas touche)"
      relancer_aux "$s" || bon=1
    fi
  done
  return "$bon"
}
relancer_aux() {
  local s="$1" p0 p1 p2
  p0="$(pid_de "$s" || echo 0)"
  if ! systemctl restart "$s" 2>/dev/null; then
    echo "$s ne redemarre pas (systemctl restart a echoue) : journalctl -u $s -n 50"; return 1
  fi
  sleep "$PAUSE_SERVICE"
  p1="$(pid_de "$s" || echo 0)"
  if [ "$p1" = 0 ] || [ "$p1" = "$p0" ]; then
    echo "$s : pas de nouveau processus apres la relance (avant $p0, apres $p1)"; return 1
  fi
  aux_bon "$s" || return 1
  p2="$(pid_de "$s" || echo 0)"
  if [ "$p2" != "$p1" ]; then
    echo "$s : le processus a change pendant le controle ($p1 puis $p2) : il redemarre en boucle"; return 1
  fi
  echo "$s : nouveau processus $p1 (avant $p0), il tient"
  retirer_attente "$s"
}
aux_bon() {   # $1 tourne-t-il comme il faut ?
  local s="$1" v g
  if ! systemctl is-active --quiet "$s" 2>/dev/null; then
    echo "$s ne tourne pas : journalctl -u $s -n 50"; return 1
  fi
  if [ "$s" != regam-public ]; then
    echo "$s : actif (processus $(pid_de "$s" || echo ?))"; return 0
  fi
  attendre_service "$s" "$PUBLIC_PORT" || { echo "passerelle $s : son API (port $PUBLIC_PORT) ne repond pas"; return 1; }
  v="$(lire_sur "$PUBLIC_PORT" version || echo "")"; g="$(lire_sur "$PUBLIC_PORT" genesis_hash || echo "")"
  if [ "$v" != "$VERSION" ]; then echo "$s annonce la version « ${v:-rien} », attendu $VERSION"; return 1; fi
  if [ "$g" != "$GENESE" ]; then echo "$s n'est pas sur la genese attendue (${g:0:16}...)"; return 1; fi
  avance_de "$PUBLIC_PORT" "$ATTENTE_BLOC" || { echo "passerelle $s : la chaine n'avance pas chez elle"; return 1; }
  echo "passerelle $s : version $v, meme genese, hauteur $(hauteur_de "$PUBLIC_PORT" || echo ?), la chaine avance"
}
comparaison_dite() { case "$REFERENCES" in lot) echo " ; comparaison de chaine : par le lot" ;; non) echo " ; sans comparaison de chaine" ;; esac; }

if [ "$AVANT" = "$APRES" ] && [ "$REPRISE_MAJ" = 0 ]; then
  # Deja installee : le validateur n'est pas relance, tout est verifie comme apres une
  # mise a jour ; une passerelle ou un mineur qui attend sa relance la recoit.
  echo "== La version demandee est deja installee : verifications, sans relancer le validateur"
  [ "$H0" -gt 0 ] || fin "ECHEC - version deja installee, mais le validateur ne repond pas : journalctl -u $SERVICE -n 50" 1
  purger_caches || fin "ECHEC - les caches Python du code en place ne peuvent pas etre effaces" 1
  if ! VERSION="$(version_du_code 2>&1)"; then
    echo "$VERSION" | tail -5; fin "ECHEC - le code en place ne se charge pas" 1
  fi
  START="$(hauteur_sure)" || fin "ECHEC - version $VERSION deja installee, mais la hauteur du validateur est illisible ; rien n'a ete change" 1
  verifier "$START" "la version du code en place" && V=0 || V=$?
  case "$V" in
    1) fin "ECHEC - version $VERSION deja installee, mais $RAISON ; rien n'a ete change : journalctl -u $SERVICE -n 50" 1 ;;
    3) fin "ARRET - version $VERSION deja installee et la chaine est suivie, mais ce validateur ne vote pas (voir ci-dessus) : ne pas mettre a jour le serveur suivant avant qu'il revote" 3 ;;
    5) fin "ARRET - version $VERSION deja installee, le validateur vote, mais aucune reference utilisable : la comparaison n'a pas ete realisee (voir ci-dessus)" 5 ;;
  esac
  auxiliaires || fin "ARRET - version $VERSION deja installee et le validateur vote, mais un service de cette machine ne va pas (voir ci-dessus)" 4
  controle_final || fin "ECHEC - version $VERSION deja installee, mais au controle final $RAISON : journalctl -u $SERVICE -n 50" 1
  garder_en_place; fin_marqueur
  fin "DEJA A JOUR - version $VERSION ($(git rev-parse --short HEAD)), le validateur suit la chaine et vote$(comparaison_dite)" 0
fi

echo "== 2/7 Avant l'arret : la chaine et le quorum"
git merge-base --is-ancestor "$AVANT" "$APRES" || fin "ECHEC - la version demandee n'est pas une suite de la version installee" 1
if [ "${REGAM_FORCER:-0}" != 1 ]; then
  [ "$H0" -gt 0 ] || fin "ECHEC - le validateur ne repond pas ; rien n'a ete change (REGAM_FORCER=1 pour reparer)" 1
  avance 30 || fin "ECHEC - la chaine n'avance pas : un autre validateur est peut-etre absent ; rien n'a ete change" 1
  quorum_tient "quorum avant la mise a jour" || fin "ECHEC - si ce validateur s'arrete, ceux qui votent n'ont plus le quorum (ou ce n'est pas demontre, ou son identite ou son role ne vont pas) : la chaine s'arreterait ; rien n'a ete change (REGAM_FORCER=1 pour passer outre, hors lot)" 1
fi
# La hauteur ou en sera la chaine maintenant : au moins un bloc toutes les 2 s depuis le debut
# (les blocs durent 2,14 s en realite ; on surestime, par prudence).
hauteur_estimee() { local h e=$(( H0 + ($(date +%s) - DEBUT) / 2 )); h="$(hauteur_de "$RPC_PORT" || echo 0)"; [ "$h" -gt "$e" ] && echo "$h" || echo "$e"; }

# Remet l'ancienne version (avant la relance : rien n'a ete arrete).
annuler() {
  git reset -q --hard "$AVANT"
  purger_caches || echo "ATTENTION : des caches Python restent dans $CODE : a effacer avant toute relance"
  retirer_commit "$APRES"
  if ! restaurer_unite; then
    garder_sauvegarde
    rm -f "$EN_COURS"
    fin "ECHEC - l'ancienne version est remise et rien n'a ete relance, mais l'unite systemd ou le raccourci d'avant n'ont pas pu etre remis de facon verifiee (voir ci-dessus) : la sauvegarde est gardee dans $SAUVEGARDE ; a regarder maintenant" 2
  fi
  fin_marqueur
}
interrompu() {
  trap '' INT TERM
  case "$PHASE" in
    avant) fin "ECHEC - interrompu avant tout changement ; rien n'a ete change" 1 ;;
    code) echo "interruption : remise de l'ancienne version (rien n'a ete relance)"; annuler
          fin "ECHEC - interrompu avant la relance ; l'ancienne version est remise, rien n'a ete relance" 1 ;;
    *) fin "ECHEC - interrompu pendant ou apres la relance du validateur (etape : $PHASE) : verifications non terminees ; relancer la meme commande, qui verifiera tout (journal : $JOURNAL)" 2 ;;
  esac
}
trap interrompu INT TERM

echo "== 3/7 Nouvelle version"
REGLES_AVANT="$(regles_de "$AVANT")"
PHASE=code
if [ "$REPRISE_MAJ" = 0 ]; then
  # D'abord ce qui doit survivre a une coupure : les relances obligatoires, l'unite
  # d'avant, puis le marqueur ; ensuite seulement, le code change.
  noter_obligations "$APRES" && sauver_unite && ecrire "$EN_COURS" "$AVANT $APRES" \
    || { retirer_commit "$APRES"; fin_marqueur; fin "ECHEC - l'etat de la mise a jour ne peut pas etre ecrit dans $GITDIR ; rien n'a ete change" 1; }
  git merge -q --ff-only "$APRES" || { annuler; fin "ECHEC - git merge a echoue ; l'ancienne version est restee en place" 1; }
else
  if ! sauvegarde_valide; then
    garder_sauvegarde
    fin "ECHEC - reprise : la sauvegarde de l'unite systemd faite au debut de la mise a jour coupee est absente ou abimee ($SAUVEGARDE) : elle est gardee ; a regarder maintenant ; rien n'a ete relance" 2
  fi
  noter_obligations "$APRES" || fin "ECHEC - l'etat de la mise a jour ne peut pas etre ecrit dans $GITDIR ; rien n'a ete change" 1
fi
purger_caches || { annuler; fin "ECHEC - les caches Python du code ne peuvent pas etre effaces ; l'ancienne version est remise, rien n'a ete relance" 1; }
if ! VERSION="$(version_du_code 2>&1)"; then
  echo "$VERSION" | tail -5
  annuler
  fin "ECHEC - la nouvelle version ne se charge pas ; l'ancienne est restee en place, rien n'a ete relance" 1
fi
echo "code $(git rev-parse --short HEAD), version $VERSION"
REGLES_APRES="$(regles_de "$APRES")"
DIVERGE="$(divergence "$REGLES_AVANT" "$REGLES_APRES")"
if [ -n "$DIVERGE" ]; then
  echo "regles : la nouvelle version change la chaine a partir du bloc $DIVERGE ; avant ce bloc, les deux versions suivent la meme chaine"
  echo "         (ancienne : $REGLES_AVANT)"
  echo "         (nouvelle : $REGLES_APRES)"
fi
retour_possible() {   # l'ancienne version pourrait-elle encore suivre la chaine ?
  [ -z "$DIVERGE" ] || [ $(( $(hauteur_estimee) + MARGE_RETOUR )) -lt "$DIVERGE" ]
}
# Toutes les preparations d'abord (dependances, unite systemd, caches effaces) ; puis la
# derniere decision de quorum ; puis la commande de relance, dont la demande de
# redemarrage passe par le garde (une confirmation a l'instant meme).
echo "preparation de la relance (le validateur continue de tourner)"
PREPARE_FAIT=1
if ! $PREPARER; then
  annuler
  fin "ECHEC - la preparation de la relance a echoue ; l'ancienne version est remise, rien n'a ete relance" 1
fi
purger_caches || { annuler; fin "ECHEC - les caches Python du code ne peuvent pas etre effaces ; l'ancienne version est remise, rien n'a ete relance" 1; }
H_ARRET=""
if [ "${REGAM_FORCER:-0}" != 1 ]; then
  if ! quorum_tient "quorum juste avant l'arret"; then
    annuler
    fin "ECHEC - juste avant l'arret, ceux qui votent n'ont plus le quorum sans ce validateur (ou ce n'est pas demontre, ou son identite ou son role ont change) ; l'ancienne version est restee en place, rien n'a ete relance" 1
  fi
  read -r H_ARRET _ < "$DECISION" || H_ARRET=""
  ecrire_garde quorum || { annuler; fin "ECHEC - le garde de la relance ne peut pas etre ecrit ; l'ancienne version est remise, rien n'a ete relance" 1; }
fi
[ -n "$H_ARRET" ] || H_ARRET="$(hauteur_sure)" || H_ARRET="$H0"

# Le retour n'a pas lieu : le code de la nouvelle version, celle qui tourne, est remis, avec
# son unite systemd (la commande de l'ancienne a pu ecrire la sienne avant d'etre arretee).
remettre_nouvelle() {
  git reset -q --hard "$APRES"
  purger_caches || echo "ATTENTION : des caches Python restent dans $CODE : a effacer avant toute relance"
  $PREPARER > /dev/null 2>&1 || echo "ATTENTION : l'unite systemd de la nouvelle version n'a pas pu etre reecrite (deploy/validator.sh preparer) : a regarder"
}

# Remet l'ancienne version apres la relance, avec SA commande de mise a jour. Arreter de
# nouveau ce validateur retire sa voix s'il vote : sauf si systemd dit pour sur qu'il
# est arrete, le quorum des autres sans lui doit etre demontre d'abord (lu dans sa base,
# frais), puis confirme par le garde a la demande de redemarrage. Une API qui ne repond
# pas ne prouve pas qu'il ne vote pas : retour refuse (code 2).
revenir() {
  local e certain=0
  PHASE=retour
  if ! retour_possible; then
    echo "== Pas de retour a l'ancienne version"
    echo "la chaine est au bloc $(hauteur_estimee) environ ; a partir du bloc $DIVERGE, l'ancienne version"
    echo "$(git rev-parse --short "$AVANT") ne pourrait plus suivre la chaine. La nouvelle reste en place."
    fin "ECHEC - $1 ; RETOUR IMPOSSIBLE, a regarder maintenant : journalctl -u $SERVICE -n 80" 2
  fi
  e="$(etat_actif "$SERVICE")"
  case "$e" in
    inactive|failed) certain=1; echo "== Avant le retour : systemd dit que le validateur est arrete ($e) : le retour ne retire aucune voix" ;;
    *)
      echo "== Avant le retour : le validateur peut encore voter (systemd : $e) ; le quorum des autres sans lui doit etre demontre"
      if ! quorum_tient "quorum avant le retour" retour; then
        fin "ECHEC - $1 ; RETOUR REFUSE : sans ce validateur, le quorum des autres n'est pas demontre (il ne tiendrait pas, ou sa participation ne peut pas etre lue) ; la nouvelle version reste en place, a regarder maintenant (journalctl -u $SERVICE -n 80). Retour a la main seulement apres avoir verifie le quorum : cd $CODE && git reset --hard $AVANT && bash deploy/validator.sh" 2
      fi ;;
  esac
  echo "== Retour a l'ancienne version $(git rev-parse --short "$AVANT"), avec sa propre commande ($RETOUR)"
  git reset -q --hard "$AVANT"
  if ! purger_caches; then
    remettre_nouvelle
    fin "ECHEC - $1 ; les caches Python ne peuvent pas etre effaces : retour abandonne, la nouvelle version reste en place, a regarder maintenant" 2
  fi
  # La marge avant une regle que l'ancienne version ne connait pas, de nouveau ; puis le
  # garde : la demande de redemarrage que fera la commande de l'ancienne version ne part
  # qu'apres une confirmation a cet instant (quorum, ou systemd qui dit encore « arrete »),
  # la pointe sous la marge dans les deux cas.
  if ! retour_possible; then
    remettre_nouvelle
    fin "ECHEC - $1 ; RETOUR IMPOSSIBLE : la chaine est maintenant a moins de $MARGE_RETOUR blocs du bloc $DIVERGE, ou l'ancienne version ne pourrait plus la suivre ; la nouvelle version reste en place, a regarder maintenant" 2
  fi
  local limite=0 reprise v r
  [ -z "$DIVERGE" ] || limite=$((DIVERGE - MARGE_RETOUR))
  if [ "$certain" = 1 ]; then ecrire_garde arrete "$limite"; else ecrire_garde quorum "$limite"; fi \
    || { remettre_nouvelle; fin "ECHEC - $1 ; le garde de la relance ne peut pas etre ecrit : retour abandonne, la nouvelle version reste en place" 2; }
  # shellcheck disable=SC2086
  avec_garde $RETOUR && r=0 || r=$?
  if [ -e "$GARDE/refus" ]; then
    remettre_nouvelle
    fin "ECHEC - $1 ; RETOUR REFUSE juste avant la demande de relance (voir ci-dessus) : rien n'a ete redemarre ; la nouvelle version reste en place, a regarder maintenant (journalctl -u $SERVICE -n 80)" 2
  fi
  [ "$r" = 0 ] || fin "ECHEC - $1 ; la commande de mise a jour de l'ancienne version a echoue (voir ci-dessus) : journalctl -u $SERVICE -n 50" 2
  retirer_commit "$APRES"
  if ! attendre_api || ! reprise="$(hauteur_sure)" || ! avance "$ATTENTE_BLOC"; then
    fin "ECHEC - $1 ; l'ancienne version ne rouvre pas son API ou ne suit pas la chaine : journalctl -u $SERVICE -n 50" 2
  fi
  # L'ancienne version tourne : son API ne donne pas de version (0.9.3 et avant), ou
  # celle du code remis ; jamais la nouvelle (si les deux noms different).
  ANCIENNE="$(version_du_code 2>/dev/null || echo "?")"
  v="$(version_tournante || echo "?")"
  if [ "$v" = "?" ] || { [ "$v" != ancienne ] && [ "$v" != "$ANCIENNE" ]; } \
      || { [ "$v" = "$VERSION" ] && [ "$ANCIENNE" != "$VERSION" ]; }; then
    fin "ECHEC - $1 ; apres le retour, le validateur annonce « $v », pas l'ancienne version (${ANCIENNE})" 2
  fi
  lien_service && [ "$(unite "$SERVICE" || echo ?)" = activee ] \
    || fin "ECHEC - $1 ; apres le retour, l'unite systemd n'est pas celle de ce validateur (activee, avec --home $DONNEES)" 2
  controle votes "$ADRESSE" "$ATTENTE_VOTE" "$reprise" && r=0 || r=$?
  case "$r" in
    0) fin "ECHEC - $1 ; l'ancienne version $(git rev-parse --short "$AVANT") est revenue (elle annonce « $v »), elle suit la chaine et vote" 1 ;;
    3) fin "ECHEC - $1 ; l'ancienne version $(git rev-parse --short "$AVANT") est revenue et suit la chaine, mais ce validateur ne vote pas (mis a l'ecart) : ne rien mettre a jour d'autre avant qu'il revote" 2 ;;
    *) fin "ECHEC - $1 ; l'ancienne version $(git rev-parse --short "$AVANT") est revenue, mais ne vote pas : a regarder maintenant (journalctl -u $SERVICE -n 80)" 2 ;;
  esac
}

echo "== 4/7 Relance du validateur (hauteur avant l'arret : $H_ARRET)"
PHASE=relance
if [ "${REGAM_FORCER:-0}" = 1 ]; then
  $RELANCE && R=0 || R=$?
else
  # shellcheck disable=SC2086
  avec_garde $RELANCE && R=0 || R=$?
  if [ -e "$GARDE/refus" ]; then     # la demande de redemarrage n'est pas partie
    PHASE=code
    annuler
    fin "ECHEC - juste avant la demande de relance, le quorum sans ce validateur n'etait plus demontre (voir ci-dessus) ; rien n'a ete arrete, l'ancienne version est remise" 1
  fi
fi
fin_marqueur                       # la relance a eu lieu (ou a ete tentee) : plus rien a reprendre
[ "$R" = 0 ] || revenir "le validateur ne redemarre pas"

echo "== 5/7 Relecture de la chaine puis verifications (quelques secondes depuis le point de reprise ; sans lui, jusqu'a $((ATTENTE_API / 60)) min)"
PHASE=verification
attendre_api || revenir "le validateur ne rouvre pas son API"
# Le rattrapage : une hauteur valide au moins egale a celle d'avant l'arret, puis la
# hauteur de reprise est lue a la pointe ; les votes se comptent apres elle.
T=0
while :; do
  if H="$(hauteur_de "$RPC_PORT")" && [ "$H" -ge "$H_ARRET" ]; then break; fi
  [ "$T" -lt "$ATTENTE_BLOC" ] || revenir "le validateur ne rattrape pas la hauteur d'avant l'arret ($H_ARRET)"
  sleep 3; T=$((T + 3))
done
REPRISE="$(hauteur_sure)" || revenir "la hauteur du validateur est illisible apres sa relance"
echo "API rouverte ; hauteur de reprise $REPRISE (au moins $H_ARRET, la hauteur d'avant l'arret)"
verifier "$REPRISE" "la nouvelle version" && V=0 || V=$?
case "$V" in
  1) revenir "$RAISON" ;;
  3) fin "ARRET - version $VERSION installee et la chaine est suivie, mais ce validateur ne vote pas (voir ci-dessus) : ne pas mettre a jour le serveur suivant avant qu'il revote ; passerelle et mineur pas encore relances (ils le seront au lancement suivant)" 3 ;;
  5) fin "ARRET - version $VERSION installee, le validateur suit la chaine et vote, mais aucune reference utilisable : la comparaison n'a pas ete realisee (voir ci-dessus) ; passerelle et mineur pas encore relances ; relancer la meme commande quand une reference repond" 5 ;;
esac

echo "== 6/7 Passerelle et mineur de cette machine"
PHASE=auxiliaires
auxiliaires || fin "ARRET - version $VERSION installee, le validateur suit la chaine et vote, mais un service de cette machine ne va pas (voir ci-dessus) ; le validateur reste sur la nouvelle version ; relancer la meme commande apres avoir regarde" 4

echo "== 7/7 Fin"
PHASE=final
controle_final || fin "ECHEC - le validateur a passe ses verifications, puis au controle final $RAISON ; rien n'est remis automatiquement, a regarder maintenant : journalctl -u $SERVICE -n 80" 2
[ "$(git rev-parse HEAD)" = "$APRES" ] || fin "ECHEC - le code en place n'est pas la version demandee" 2
echo "hauteur $H0 -> $(etat height), $(etat validators) validateurs, $(etat peers) pairs"
garder_en_place
fin "REUSSI - version $VERSION ($(git rev-parse --short HEAD)), le validateur suit la chaine et vote$(comparaison_dite)" 0
