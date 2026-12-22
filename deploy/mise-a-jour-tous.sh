#!/usr/bin/env bash
# REGAM Blockchain - met a jour tous les validateurs depuis un ordinateur, un par un.
#
# Ce script est d'abord telecharge dans un fichier, verifie (empreinte SHA-256 donnee
# avec la version), puis lance avec l'identifiant complet du commit (40 caracteres) :
#
#   bash mise-a-jour-tous.sh <commit>
#
# Il n'y a pas de version par defaut. La liste des serveurs est dans
# ~/.regam/serveurs.txt, une ligne par serveur, exactement deux mots :
#
#   paris    root@203.0.113.10
#   ovh      ubuntu@203.0.113.20
#
# (creee au premier lancement, a remplir). L'ordinateur doit pouvoir s'y connecter par
# cle SSH, sans mot de passe tape. Le meme commit est installe partout.
#
# 1. La liste : chaque ligne a un nom et une destination ; pas de nom ni de destination
#    en double ; autant de serveurs que de validateurs attendus (5 par defaut).
# 2. L'inventaire, en lecture seule, AVANT toute mise a jour : sur chaque serveur, le
#    script de ce commit est extrait, verifie (non vide, meme empreinte git que dans le
#    commit, syntaxe), puis lu en mode --identite. Il faut autant d'identites DISTINCTES
#    que de serveurs (deux noms pour une meme machine donnent la meme identite), TOUTES
#    avec un siege actif au comite (une identite mise a l'ecart, absente du comite, ou
#    dont le processus ne valide pas arrete tout), toutes sur la genese attendue.
# 3. Puis, serveur apres serveur : git fetch ; le commit existe ; le script est extrait et
#    verifie ; il est lance (REGAM_LOT=1 : sans contournement possible) ; il doit finir
#    par UNE seule ligne « RESULTAT : REUSSI » ou « RESULTAT : DEJA A JOUR », la derniere,
#    ET le code 0, et son journal doit etre ecrit sans erreur ; le code en place doit etre
#    ce commit ; l'inventaire est refait sur TOUS les serveurs (memes identites, toutes
#    au comite et actives) ; enfin la chaine de ce serveur est comparee a celle d'un
#    AUTRE serveur (meme genese, au plus 30 blocs d'ecart, un bloc commun : meme
#    empreinte, meme racine d'etat). Chaque lecture par SSH est verifiee (code de sortie
#    de la commande distante) avant que ses valeurs servent.
# Au premier ecart, tout s'arrete : les serveurs suivants ne sont pas touches, et le
# succes general n'est jamais annonce. Un seul lot a la fois sur cet ordinateur (verrou
# ~/.regam/lot.verrou), une seule mise a jour a la fois sur chaque serveur.
# Si la connexion coupe pendant une mise a jour, celle-ci va au bout sur le serveur
# (journal : /var/log/regam/mise-a-jour.log) ; ce script s'arrete et le dit.
#
#   REGAM_VALIDATEURS_ATTENDUS=5   nombre de validateurs (et de serveurs) du lot
#   REGAM_GENESE=<empreinte>       genese attendue (defaut : celle du mainnet)
# Auteur : Aziz Mernissi
set -euo pipefail

MAINNET=0568fed9d5d2378f056064cd9a5ba1a59536f775bf0b273016557c9d8ff16bcd
LISTE="${REGAM_SERVEURS:-$HOME/.regam/serveurs.txt}"
CODE_DISTANT="${REGAM_CODE_DISTANT:-/opt/regam}"
SSH="${REGAM_SSH:-ssh -o BatchMode=yes -o ConnectTimeout=15 -o ServerAliveInterval=30}"
ATTENDUS="${REGAM_VALIDATEURS_ATTENDUS:-5}"
GENESE="${REGAM_GENESE:-$MAINNET}"
VERROU_LOT="${REGAM_VERROU_LOT:-$HOME/.regam/lot.verrou}"

arret() {
  echo
  echo "ARRET : ${NOM:-lot} - $1"
  echo "Les serveurs suivants n'ont pas ete touches. Aucun succes general n'est annonce."
  exit 1
}

if [ ! -f "$LISTE" ]; then
  mkdir -p "$(dirname "$LISTE")"
  printf '# Un serveur par ligne : nom, puis utilisateur@adresse\n# paris  root@adresse-du-serveur\n' > "$LISTE"
  chmod 600 "$LISTE"
  echo "La liste des serveurs n'existait pas. Elle vient d'etre creee, vide :"
  echo "  $LISTE"
  echo "Ajoute une ligne par serveur, puis relance cette commande."
  exit 1
fi

COMMIT="${1:-}"
[[ "$COMMIT" =~ ^[0-9a-f]{40}$ ]] \
  || { echo "version invalide : « $COMMIT » (attendu : l'identifiant complet du commit, 40 caracteres de 0 a 9 et a a f ; pas de version par defaut)" >&2; exit 1; }
[[ "$ATTENDUS" =~ ^[0-9]+$ ]] && [ "$ATTENDUS" -ge 2 ] || { echo "REGAM_VALIDATEURS_ATTENDUS doit etre un nombre d'au moins 2" >&2; exit 1; }
[ "${REGAM_FORCER:-0}" != 1 ] || { echo "REGAM_FORCER est interdit pour un lot" >&2; exit 1; }
[ "${REGAM_REFERENCE:-}" != non ] || { echo "REGAM_REFERENCE=non est interdit pour un lot" >&2; exit 1; }

# --- 1. la liste, lue strictement ---
NOMS=(); CIBLES=(); N=0
while IFS= read -r LIGNE || [ -n "$LIGNE" ]; do
  N=$((N + 1))
  LIGNE="${LIGNE%%#*}"
  read -r -a MOTS <<< "$LIGNE" || true
  [ "${#MOTS[@]}" -gt 0 ] || continue
  [ "${#MOTS[@]}" = 2 ] || arret "ligne $N de $LISTE : il faut exactement un nom et une destination (« $LIGNE »)"
  for i in "${!NOMS[@]}"; do
    [ "${NOMS[$i]}" != "${MOTS[0]}" ] || arret "ligne $N de $LISTE : le nom ${MOTS[0]} est deja utilise"
    [ "$(tr '[:upper:]' '[:lower:]' <<< "${CIBLES[$i]}")" != "$(tr '[:upper:]' '[:lower:]' <<< "${MOTS[1]}")" ] \
      || arret "ligne $N de $LISTE : la destination ${MOTS[1]} est deja celle de ${NOMS[$i]}"
  done
  NOMS+=("${MOTS[0]}"); CIBLES+=("${MOTS[1]}")
done < "$LISTE"
TOTAL="${#NOMS[@]}"
[ "$TOTAL" -gt 0 ] || { echo "aucun serveur dans $LISTE" >&2; exit 1; }
[ "$TOTAL" = "$ATTENDUS" ] || arret "$TOTAL serveurs dans $LISTE, $ATTENDUS validateurs attendus"

# --- un seul lot a la fois sur cet ordinateur ---
mkdir -p "$(dirname "$VERROU_LOT")"
mkdir "$VERROU_LOT" 2>/dev/null \
  || { echo "un autre lot tourne deja sur cet ordinateur (verrou $VERROU_LOT) ; s'il a ete coupe, verifier puis supprimer ce dossier" >&2; exit 1; }
JOURNAL="$(mktemp)"
trap 'rm -f "$JOURNAL"; rmdir "$VERROU_LOT" 2>/dev/null || true' EXIT

echo "Version a installer : $COMMIT"
echo "Genese attendue     : $GENESE"
echo "Serveurs, dans l'ordre :"
for i in "${!NOMS[@]}"; do echo "  ${NOMS[$i]}  ${CIBLES[$i]}"; done
echo

# Sur le serveur : root, ou sudo sans mot de passe tape.
PREFIXE="cd $CODE_DISTANT && S=\$([ \"\$(id -u)\" = 0 ] || echo 'sudo -n')"
# Le script du commit, extrait dans un fichier, verifie (non vide, meme objet git que
# dans le commit, syntaxe), puis lance avec $1 ; code 93 si l'extraction ne va pas.
lancer_distant() {
  echo "$PREFIXE && T=\$(mktemp) && { \$S git show $COMMIT:deploy/mise-a-jour.sh > \$T && [ -s \$T ] && [ \"\$(\$S git hash-object \$T)\" = \"\$(\$S git rev-parse $COMMIT:deploy/mise-a-jour.sh)\" ] && bash -n \$T || { rm -f \$T; exit 93; }; } && \$S env REGAM_LOT=1 REGAM_REFERENCE=lot REGAM_GENESE=$GENESE bash \$T $1; c=\$?; rm -f \$T; exit \$c"
}
preparer_distant() {   # git fetch, puis le commit existe
  $SSH "$1" "$PREFIXE && \$S git fetch -q origin" < /dev/null \
    || arret "git fetch a echoue (connexion, droits ou depot) ; rien n'a ete change sur ce serveur"
  $SSH "$1" "$PREFIXE && \$S git cat-file -e $COMMIT^{commit}" < /dev/null \
    || arret "la version $COMMIT est indisponible sur ce serveur (git cat-file) ; rien n'a ete change"
}
# Lecture seule de l'API du validateur d'un serveur : « hauteur genese » ou, avec un
# numero de bloc, « empreinte racine ». Code 1 si une valeur manque ; le code de SSH
# (255 : connexion) sinon.
api_distant() {
  $SSH "$1" "python3 - \${REGAM_RPC_PORT:-26601} ${2:-}" <<'PY'
import json, sys, urllib.request
port, block = sys.argv[1], (sys.argv[2] if len(sys.argv) > 2 else "")
def get(path):
    return json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=10))
if block:
    b = get(f"/block/{block}")
    values = [b.get("hash"), b.get("state_root")]
else:
    s = get("/status")
    values = [s.get("height"), s.get("genesis_hash")]
if not all(isinstance(v, (str, int)) and not isinstance(v, bool) and str(v) for v in values):
    sys.exit(1)
print(*values)
PY
}
# Les deux valeurs que donne api_distant ($1 destination, $2 bloc ou rien, $3 nom),
# dans LU1 et LU2. Le code de la commande distante est verifie AVANT que ses valeurs
# servent : une ligne complete suivie d'un echec (connexion coupee : 255) n'est pas lue.
lire_distant() {
  local out c
  set +e
  out="$(api_distant "$1" "${2:-}" < /dev/null)"; c=$?
  set -e
  [ "$c" = 0 ] || arret "lecture de l'API du validateur de $3 impossible (code $c${2:+, bloc $2}) : rien n'est compare"
  LU1=""; LU2=""; RESTE=""
  # exactement une ligne, de deux valeurs (sans wc -l, dont la sortie differe sur macOS)
  case "$out" in ""|*$'\n'*) arret "reponse inattendue de l'API du validateur de $3 : une ligne de deux valeurs attendue (« $out »)" ;; esac
  read -r LU1 LU2 RESTE <<< "$out" && [ -n "$LU1" ] && [ -n "$LU2" ] && [ -z "$RESTE" ] \
    || arret "reponse inattendue de l'API du validateur de $3 : une ligne de deux valeurs attendue (« $out »)"
}
# La chaine du serveur $1 est-elle celle du serveur $2 ?
comparer_serveurs() {
  local a="$1" b="$2" ha ga hb gb essai commun xa ra xb rb
  for essai in 1 2 3; do
    lire_distant "$a" "" "${NOMS[$K]}"; ha="$LU1"; ga="$LU2"
    lire_distant "$b" "" "${NOMS[$J]} (serveur de comparaison)"; hb="$LU1"; gb="$LU2"
    [[ "$ha" =~ ^[0-9]+$ && "$hb" =~ ^[0-9]+$ ]] || arret "hauteur illisible (${ha:-?}, ${hb:-?})"
    [ "$ga" = "$GENESE" ] && [ "$gb" = "$GENESE" ] || arret "genese inattendue (${ga:0:16}..., ${gb:0:16}...)"
    [ $(( ha > hb ? ha - hb : hb - ha )) -le 30 ] && break
    [ "$essai" = 3 ] && arret "${NOMS[$K]} (hauteur $ha) et ${NOMS[$J]} (hauteur $hb) ont plus de 30 blocs d'ecart"
    sleep 10
  done
  commun=$(( (ha < hb ? ha : hb) - 2 ))
  [ "$commun" -ge 1 ] || arret "pas encore de bloc commun"
  lire_distant "$a" "$commun" "${NOMS[$K]}"; xa="$LU1"; ra="$LU2"
  lire_distant "$b" "$commun" "${NOMS[$J]}"; xb="$LU1"; rb="$LU2"
  if [ "$xa" != "$xb" ] || [ "$ra" != "$rb" ]; then
    arret "la chaine de ${NOMS[$K]} n'est pas celle de ${NOMS[$J]} au bloc $commun (empreinte ${xa:0:16}... / ${xb:0:16}..., racine ${ra:0:16}... / ${rb:0:16}...)"
  fi
  echo "chaine comparee avec ${NOMS[$J]} : bloc $commun, meme empreinte, meme racine d'etat (hauteurs $ha et $hb)"
}

# --- 2. l'inventaire, en lecture seule ---
# Sur chaque serveur, l'identite de son validateur : un siege actif au comite (le mode
# --identite ne rend 0 que dans ce cas), la genese attendue ; toutes distinctes ; apres
# le premier inventaire, les memes identites qu'au premier.
ADRESSES=(); INVENTAIRE_FAIT=0
inventaire() {
  local k j sortie code ligne adresse siege vues=()
  for k in "${!NOMS[@]}"; do
    NOM="${NOMS[$k]}"
    preparer_distant "${CIBLES[$k]}"
    set +e
    sortie="$($SSH "${CIBLES[$k]}" "$(lancer_distant --identite)" < /dev/null 2>&1)"; code=$?
    set -e
    [ "$code" != 93 ] || arret "le script de la version $COMMIT n'a pas pu etre extrait ou verifie sur ce serveur"
    ligne="$(grep '^IDENTITE ' <<< "$sortie" | tail -n 1 || true)"
    adresse="$(sed -n 's/^IDENTITE adresse=\([^ ]*\) .*/\1/p' <<< "$ligne")"
    siege="$(sed -n 's/.* siege=\([^ ]*\) .*/\1/p' <<< "$ligne")"
    if [ "$code" != 0 ] || [ -z "$adresse" ] || [ "$siege" != comite ]; then
      echo "$sortie" | tail -n 8
      arret "pas de siege actif au comite pour ce validateur, ou identite non etablie (siege ${siege:-?}, code $code) : les $TOTAL validateurs doivent avoir un siege et voter"
    fi
    j=0
    while [ "$j" -lt "$k" ]; do
      [ "${vues[$j]}" != "$adresse" ] \
        || arret "meme identite que ${NOMS[$j]} (${adresse:0:14}...) : deux lignes de la liste designent la meme machine"
      j=$((j + 1))
    done
    vues[$k]="$adresse"
    if [ "$INVENTAIRE_FAIT" = 1 ] && [ "${ADRESSES[$k]}" != "$adresse" ]; then
      arret "l'identite de ce validateur a change depuis le premier inventaire (${ADRESSES[$k]:0:14}..., maintenant ${adresse:0:14}...)"
    fi
    echo "  $NOM : ${adresse:0:14}...  siege $siege"
  done
  ADRESSES=("${vues[@]}"); INVENTAIRE_FAIT=1
  echo "  $TOTAL identites distinctes, toutes avec un siege actif au comite, toutes sur la genese attendue"
}
echo "=================== Inventaire (lecture seule, rien n'est change)"
inventaire
echo

# --- 3. les mises a jour, un serveur apres l'autre ---
for K in "${!NOMS[@]}"; do
  NOM="${NOMS[$K]}"; CIBLE="${CIBLES[$K]}"
  J=0; [ "$K" != 0 ] || J=1                      # le serveur de comparaison
  echo "=================== $((K + 1))/$TOTAL  $NOM  ($CIBLE)"
  echo "-- etape 1/5 : recuperation des versions et presence du commit"
  preparer_distant "$CIBLE"
  echo "-- etape 2/5 : mise a jour (le script de cette version, extrait et verifie)"
  : > "$JOURNAL"
  set +e
  $SSH "$CIBLE" "$(lancer_distant "$COMMIT")" < /dev/null 2>&1 | tee "$JOURNAL"
  CODES=("${PIPESTATUS[@]}")
  set -e
  [ "${CODES[1]}" = 0 ] || arret "le journal local n'a pas pu etre ecrit (tee : code ${CODES[1]}) ; resultat non verifiable"
  [ "${CODES[0]}" != 93 ] || arret "le script de la version $COMMIT n'a pas pu etre extrait ou verifie sur ce serveur ; rien n'a ete lance"
  [ "${CODES[0]}" != 255 ] || arret "connexion perdue ou refusee : si la mise a jour avait commence, elle va au bout sur le serveur (journal /var/log/regam/mise-a-jour.log)"
  NB="$(grep -c '^RESULTAT : ' "$JOURNAL" || true)"
  DERNIERE="$(grep -v '^[[:space:]]*$' "$JOURNAL" | tail -n 1 || true)"
  [ "$NB" = 1 ] || arret "$NB lignes RESULTAT au lieu d'une (code ${CODES[0]})"
  [[ "$DERNIERE" == "RESULTAT : "* ]] || arret "la ligne RESULTAT n'est pas la derniere (derniere ligne : « $DERNIERE »)"
  [ "${CODES[0]}" = 0 ] || arret "la mise a jour a fini avec le code ${CODES[0]} ($DERNIERE)"
  case "$DERNIERE" in
    "RESULTAT : REUSSI"*|"RESULTAT : DEJA A JOUR"*) ;;
    *) arret "code 0, mais ni REUSSI ni DEJA A JOUR ($DERNIERE)" ;;
  esac
  echo "-- etape 3/5 : le code en place est bien la version demandee"
  EN_PLACE="$($SSH "$CIBLE" "$PREFIXE && \$S git rev-parse HEAD" < /dev/null)" \
    || arret "impossible de lire la version en place apres la mise a jour"
  [ "$EN_PLACE" = "$COMMIT" ] || arret "le code en place est $EN_PLACE, pas $COMMIT"
  echo "-- etape 4/5 : l'inventaire de nouveau, sur tous les serveurs (memes identites, toutes au comite et actives)"
  inventaire
  NOM="${NOMS[$K]}"
  echo "-- etape 5/5 : la chaine comparee avec un autre serveur"
  comparer_serveurs "$CIBLE" "${CIBLES[$J]}"
  echo "$NOM : $DERNIERE ; code en place $COMMIT"
  echo
done
echo "TOUS LES SERVEURS SONT A JOUR ($TOTAL sur $TOTAL), version $COMMIT"
