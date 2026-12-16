#!/usr/bin/env bash
# REGAM Blockchain - essai multisite de la version 0.9.5, pilote depuis un ordinateur.
#
# Le plan, ce qui est mesure et ce qui arrete l'essai : docs/ESSAI-MULTISITE.md.
#
#   bash essai-multisite.sh releve       regarde les serveurs. Ne change rien.
#   bash essai-multisite.sh installer <commit>
#                                        installe le reseau d'essai sur les cinq serveurs, a
#                                        cote du mainnet, et le demarre (version d'avant) ;
#                                        <commit> : la version essayee, figee (40 chiffres)
#   bash essai-multisite.sh essai        l'essai entier, environ 50 minutes, puis le rapport
#   bash essai-multisite.sh essai 3      reprend l'essai a la phase 3
#   bash essai-multisite.sh etat         ou en est le reseau d'essai, et le mainnet
#   bash essai-multisite.sh rapport      refait le rapport a partir de ce qui a ete mesure
#   bash essai-multisite.sh nettoyer     enleve tout l'essai des cinq serveurs
#
# La liste des serveurs est celle des mises a jour : ~/.regam/serveurs.txt, un nom puis
# utilisateur@adresse par ligne, cinq lignes. L'ordinateur doit pouvoir s'y connecter par
# cle SSH, sans mot de passe tape.
#
# Rien ici ne modifie le validateur du mainnet d'un serveur : l'essai a son propre code
# (/opt/regam-essai), ses propres donnees (/var/lib/regam-essai), ses propres ports
# (28600, 28601, 28610, 28611) et un reseau a lui (autre genese, cles d'essai). Du
# mainnet, l'essai ne fait que lire si le validateur tourne et si sa hauteur avance ; s'il
# n'avance plus, le noeud d'essai du serveur est arrete et l'essai s'arrete.
#
# Ecrit pour le bash du Mac (3.2) comme pour celui de Linux.
# Auteur : Aziz Mernissi
set -euo pipefail

DEPOT="${REGAM_DEPOT:-https://github.com/abouali50/regam-blockchain}"
BRUT="${REGAM_BRUT:-https://raw.githubusercontent.com/abouali50/regam-blockchain}"
LISTE="${REGAM_SERVEURS:-$HOME/.regam/serveurs.txt}"
SSH="${REGAM_SSH:-ssh -o BatchMode=yes -o ConnectTimeout=15 -o ServerAliveInterval=30}"
DOSSIER="${REGAM_ESSAI_DOSSIER:-$HOME/.regam/essai-multisite}"
# The last version without the proof that follows the same rules of the chain as main.
AVANT_DEFAUT=997a32de344e14ed701914c670e5596ed49a40ee
BLOCS="${REGAM_ESSAI_BLOCS:-160}"            # blocks of a measure: more than one epoch
EPOQUE="${REGAM_ESSAI_EPOQUE:-150}"          # blocks of an epoch of the trial network
BLOC_MS="${REGAM_ESSAI_BLOC_MS:-0}"          # 0: the block time of the mainnet
PLUIE_S="${REGAM_ESSAI_PLUIE_S:-30}"
PLUIE_DEBIT="${REGAM_ESSAI_PLUIE_DEBIT:-60}"
PLUIE_BLOCS="${REGAM_ESSAI_PLUIE_BLOCS:-12}"
# Phase 5 (rains of handshakes) only on servers that carry no mainnet validator: a
# dedicated set, or the rehearsal on one machine. Never on the five validators (16 Dec. 2026).
PLUIES="${REGAM_ESSAI_PLUIES:-0}"
ATTENTE="${REGAM_ESSAI_ATTENTE:-240}"        # seconds a server may take to come back
TENIR="${REGAM_ESSAI_TENIR:-20}"             # seconds a refused server is watched without any peer
SERVEURS=5
DISTANT='${ESSAI_RACINE:-}/opt/regam-essai/outil/deploy/essai_multisite.py'
OUTIL_LOCAL="$DOSSIER/essai_multisite.py"
JOURNAL="$DOSSIER/transcription.txt"
INDICES="0 1 2 3 4"

dire()  { printf '%s\n' "$*" | tee -a "$JOURNAL"; }
titre() { printf '\n=================== %s\n' "$*" | tee -a "$JOURNAL"
          printf 'RESULTAT {"etape": "%s", "serveur": "ordinateur", "quand": %s}\n' "$*" "$(date +%s)" >> "$JOURNAL"; }
arret() {
  printf '\nARRET DE L ESSAI : %s\n' "$*" | tee -a "$JOURNAL" >&2
  printf 'Le reseau d essai est laisse tel quel. Pour voir : bash essai-multisite.sh etat\n' >&2
  printf 'Pour tout enlever des serveurs : bash essai-multisite.sh nettoyer\n' >&2
  exit 1
}

# The command sent to a server: root as it is, any other user through sudo.
distant() { printf '%s' 'S=$([ "$(id -u)" = 0 ] || echo "sudo -n"); $S env ESSAI_NOM='"$1"' python3 '"$2"; }
# sur <i> <action...>           the installed tool; nothing on its standard input
# sur_donnees <i> <action...>   the same, its standard input is the caller's
# sur_outil <i> <action...>     the tool sent with the command (before it is installed)
sur()         { local i=$1; shift; $SSH "${CIBLES[$i]}" "$(distant "${NOMS[$i]}" "$DISTANT") $*" < /dev/null; }
sur_donnees() { local i=$1; shift; $SSH "${CIBLES[$i]}" "$(distant "${NOMS[$i]}" "$DISTANT") $*"; }
sur_outil()   { local i=$1; shift; $SSH "${CIBLES[$i]}" "$(distant "${NOMS[$i]}" -) $*" < "$OUTIL_LOCAL"; }
# va <i> <action...>            run it, show and keep what it says, stop the trial if it fails
va() {
  local i=$1; shift
  if ! sur "$i" "$@" 2>&1 | tee -a "$JOURNAL"; then arret "${NOMS[$i]} : $*"; fi
}
partout() { local i; for i in $INDICES; do va "$i" "$@"; done; }
# retour <i> <nom>   wait until server i has all its peers again and has caught up with another server
retour() {
  local autre=0 h
  [ "$1" != 0 ] || autre=1
  h="$(hauteur $autre)"
  va "$1" attendre --nom "$2" --hauteur-min "$h" --delai "$ATTENTE"
}
# ensemble <indices> <action...>   the same action on several servers at the same time
ensemble() {
  local liste=$1 i pids="" rate=0; shift
  for i in $liste; do ( sur "$i" "$@" > "$TMP/par.$i" 2>&1 ) & pids="$pids $!"; done
  for i in $pids; do wait "$i" || rate=1; done
  for i in $liste; do tee -a "$JOURNAL" < "$TMP/par.$i"; done
  [ "$rate" = 0 ] || arret "$*"
}
hauteur() {
  local sortie
  sortie="$(sur "$1" hauteur 2>&1)" || arret "${NOMS[$1]} : son noeud d'essai ne repond pas"
  printf '%s\n' "$sortie" | sed -n 's/^HAUTEUR //p' | tail -1
}
# accord <nom> [indices]   do these servers follow the same chain, each with all the others?
accord() {
  local nom=$1 liste="${2:-$INDICES}" i n=0 premier=""
  local pids="" rate=0
  : > "$TMP/etats"
  # asked to all at the same moment: the chain moves while the answers come
  for i in $liste; do
    [ -n "$premier" ] || premier=$i
    ( sur "$i" etat > "$TMP/etat.$i" 2>&1 ) & pids="$pids $!"
    n=$((n + 1))
  done
  for i in $pids; do wait "$i" || rate=1; done
  for i in $liste; do cat "$TMP/etat.$i" >> "$TMP/etats"; done
  cat "$TMP/etats" >> "$JOURNAL"
  [ "$rate" = 0 ] || { grep -v '^RESULTAT ' "$TMP/etats" >&2; arret "un serveur ne donne pas son etat ($nom)"; }
  if ! sur_donnees "$premier" comparer --nom "$nom" --serveurs "$n" --pairs $((n - 1)) < "$TMP/etats" 2>&1 | tee -a "$JOURNAL"; then
    arret "les serveurs ne sont plus d'accord ($nom)"
  fi
}
# mesure <nom>   the same window of blocks, measured on every server at once
mesure() {
  local h; h="$(hauteur 0)"
  dire "mesure « $1 » : $BLOCS blocs a partir de la hauteur $((h + 4)) (patience)"
  ensemble "$INDICES" mesurer --nom "$1" --de $((h + 4)) --a $((h + 4 + BLOCS))
}
ramasser_fiches() {
  local i sortie
  : > "$DOSSIER/fiches.txt"
  for i in $INDICES; do
    sortie="$(sur "$i" fiche 2>&1)" || { printf '%s\n' "$sortie" | tee -a "$JOURNAL"; arret "${NOMS[$i]} ne donne pas sa fiche"; }
    printf '%s\n' "$sortie" | sed -n 's/^FICHE //p' >> "$DOSSIER/fiches.txt"
  done
  [ "$(wc -l < "$DOSSIER/fiches.txt" | tr -d ' ')" = "$SERVEURS" ] || arret "il manque des fiches"
  dire "les $SERVEURS fiches signees sont rassemblees"
}
# verifier <nom> <indices> [options]   regam pq --verifier on these servers, with what is expected
verifier() {
  local nom=$1 liste=$2 i; shift 2
  for i in $liste; do
    if ! sur_donnees "$i" verifier --nom "$nom" "$@" < "$DOSSIER/fiches.txt" 2>&1 | tee -a "$JOURNAL"; then
      arret "${NOMS[$i]} : verification des fiches ($nom)"
    fi
  done
}
fixer() {
  local liste=$1 i; shift
  for i in $liste; do
    if ! sur_donnees "$i" fixer "$@" < "$DOSSIER/fiches.txt" 2>&1 | tee -a "$JOURNAL"; then
      arret "${NOMS[$i]} : fixer les fiches"
    fi
  done
}
hotes() { local i out=""; for i in $INDICES; do out="$out,${CIBLES[$i]#*@}"; done; printf '%s' "${out#,}"; }
sauf() { local i out=""; for i in $INDICES; do [ "$i" = "$1" ] || out="$out $i"; done; printf '%s' "${out# }"; }

lire_serveurs() {
  if [ ! -f "$LISTE" ]; then
    mkdir -p "$(dirname "$LISTE")"
    printf '# Un serveur par ligne : nom, puis utilisateur@adresse\n# paris  root@adresse-du-serveur\n' > "$LISTE"
    chmod 600 "$LISTE"
    echo "La liste des serveurs n'existait pas. Elle vient d'etre creee, vide : $LISTE"
    echo "Ajoute une ligne par serveur (cinq lignes), puis relance cette commande."
    exit 1
  fi
  NOMS=(); CIBLES=()
  local nom cible
  while read -r nom cible; do
    NOMS[${#NOMS[@]}]="$nom"; CIBLES[${#CIBLES[@]}]="$cible"
  done <<EOF
$(grep -v '^[[:space:]]*#' "$LISTE" | awk 'NF >= 2 {print $1 " " $2}')
EOF
  if [ "${#NOMS[@]}" != "$SERVEURS" ]; then
    echo "La liste $LISTE a ${#NOMS[@]} serveur(s) : l'essai en demande exactement $SERVEURS." >&2
    exit 1
  fi
  for nom in "${NOMS[@]}"; do
    case "$nom" in *[!A-Za-z0-9._-]*) echo "nom de serveur invalide dans $LISTE : $nom" >&2; exit 1 ;; esac
  done
}
valeur() { sed -n "s/^$1=//p" "$DOSSIER/versions.txt" 2>/dev/null | tail -1; }
derniere_version() {
  local v=""
  if command -v git >/dev/null 2>&1; then v="$(git ls-remote "$DEPOT" refs/heads/main 2>/dev/null | cut -f1)"; fi
  if [ -z "$v" ]; then
    v="$(curl -fsSL "https://api.github.com/repos/abouali50/regam-blockchain/commits/main" 2>/dev/null \
         | sed -n 's/^  "sha": "\([0-9a-f]*\)".*/\1/p' | head -1)"
  fi
  [ -n "$v" ] || { echo "impossible de lire la derniere version sur $DEPOT" >&2; exit 1; }
  printf '%s' "$v"
}
prendre_outil() {   # <commit>
  if [ -n "${REGAM_ESSAI_OUTIL_FICHIER:-}" ]; then
    cp "$REGAM_ESSAI_OUTIL_FICHIER" "$OUTIL_LOCAL"
  else
    curl -fsSL "$BRUT/$1/deploy/essai_multisite.py" -o "$OUTIL_LOCAL" \
      || { echo "impossible de telecharger l'outil de l'essai (version $1)" >&2; exit 1; }
  fi
}
versions() {
  OUTIL="$(valeur OUTIL)"; AVANT="$(valeur AVANT)"; APRES="$(valeur APRES)"
  [ -n "$OUTIL" ] && [ -n "$AVANT" ] && [ -n "$APRES" ] && [ -f "$OUTIL_LOCAL" ] \
    || { echo "L'essai n'est pas installe : lance d'abord « bash essai-multisite.sh installer »." >&2; exit 1; }
  ADRESSES=()
  local i
  for i in $INDICES; do ADRESSES[$i]="$(valeur "ADRESSE_$i")"; done
}

cmd_releve() {
  local v i rate=0
  v="${REGAM_ESSAI_OUTIL:-$(derniere_version)}"
  prendre_outil "$v"
  echo "Releve des serveurs (lecture seule, rien n'est modifie)"
  for i in $INDICES; do
    echo "--- ${NOMS[$i]}  (${CIBLES[$i]})"
    sur_outil "$i" releve --adresse "${CIBLES[$i]#*@}" --autres "$(hotes)" 2>&1 | grep -v -e '^RESULTAT ' -e '^ADRESSE ' || rate=1
  done
  echo
  if [ "$rate" = 0 ]; then echo "Les $SERVEURS serveurs peuvent recevoir l'essai."
  else echo "Au moins un serveur ne peut pas recevoir l'essai : voir les lignes OBSTACLE ou les erreurs ci-dessus."; exit 1; fi
}

cmd_installer() {
  local i sortie adresses=""
  [ ! -f "$DOSSIER/versions.txt" ] || { echo "Un essai est deja installe. Pour repartir de zero : bash essai-multisite.sh nettoyer" >&2; exit 1; }
  OUTIL="${2:-${REGAM_ESSAI_OUTIL:-}}"
  case "$OUTIL" in
    ????????????????????????????????????????) ;;
    *) echo "Donne la version a essayer, figee : bash essai-multisite.sh installer <commit de 40 chiffres>" >&2; exit 1 ;;
  esac
  case "$OUTIL" in *[!0-9a-f]*) echo "version invalide : $OUTIL" >&2; exit 1 ;; esac
  AVANT="${REGAM_ESSAI_AVANT:-$AVANT_DEFAUT}"
  APRES="${REGAM_ESSAI_APRES:-$OUTIL}"
  prendre_outil "$OUTIL"
  : > "$JOURNAL"
  titre "Installation du reseau d'essai"
  dire "version d'avant : $AVANT"
  dire "version essayee : $APRES"
  ADRESSES=()
  for i in $INDICES; do
    sortie="$(sur_outil "$i" releve --adresse "${CIBLES[$i]#*@}" 2>&1)" \
      || { printf '%s\n' "$sortie" | grep -v '^RESULTAT ' >&2; echo "ARRET : ${NOMS[$i]} ne peut pas recevoir l'essai. Rien n'a ete installe." >&2; exit 1; }
    printf '%s\n' "$sortie" | tee -a "$JOURNAL" | grep -v -e '^RESULTAT ' -e '^ADRESSE '
    ADRESSES[$i]="$(printf '%s\n' "$sortie" | sed -n 's/^ADRESSE //p' | tail -1)"
    adresses="$adresses,${ADRESSES[$i]}"
  done
  { echo "OUTIL=$OUTIL"; echo "AVANT=$AVANT"; echo "APRES=$APRES"
    for i in $INDICES; do echo "ADRESSE_$i=${ADRESSES[$i]}"; done; } > "$DOSSIER/versions.txt"
  for i in $INDICES; do
    if ! sur_outil "$i" installer --depot "$DEPOT" --outil "$OUTIL" --avant "$AVANT" 2>&1 | tee -a "$JOURNAL"; then
      arret "${NOMS[$i]} : installation"
    fi
  done
  # the first server must also reach the port of the witness of the second (phase 5)
  local temoin="${ADRESSES[1]%:*}:$(( ${ADRESSES[1]##*:} + 10 ))" plus
  for i in $INDICES; do
    plus=""; [ "$i" != 0 ] || [ "$PLUIES" != 1 ] || plus="--temoin $temoin"
    if ! sur_outil "$i" joindre --adresses "${adresses#,}" --moi "${ADRESSES[$i]}" $plus 2>&1 | tee -a "$JOURNAL"; then
      arret "${NOMS[$i]} ne joint pas tous les autres serveurs"
    fi
  done
  if [ "$BLOC_MS" = 0 ]; then va 0 creer --adresses "${adresses#,}" --epoque "$EPOQUE"
  else va 0 creer --adresses "${adresses#,}" --epoque "$EPOQUE" --bloc-ms "$BLOC_MS"; fi
  for i in $INDICES; do
    if ! sur 0 emballer $((i + 1)) 2>> "$JOURNAL" | sur_donnees "$i" recevoir 2>&1 | tee -a "$JOURNAL"; then
      arret "${NOMS[$i]} n'a pas recu son noeud d'essai"
    fi
  done
  va 0 oublier-creation
  partout demarrer
  for i in $INDICES; do va "$i" attendre --nom depart --delai "$ATTENTE"; done
  accord depart
  partout mainnet
  dire ""
  dire "Le reseau d'essai tourne sur les $SERVEURS serveurs, avec la version d'avant."
  dire "Rien n'a change pour le mainnet. Suite : bash essai-multisite.sh essai"
}

phase_0() {
  titre "Phase 0 : mesure de reference (deux fois), tous les serveurs sur la version d'avant"
  accord reference
  mesure reference-1
  accord entre-references
  mesure reference-2
  accord apres-reference
  partout mainnet
}
phase_1() {
  local i
  titre "Phase 1 : mise a jour un serveur a la fois (reglage learn)"
  accord avant-mise-a-jour
  for i in $INDICES; do
    va "$i" version "$APRES"
    retour "$i" retour-apres-mise-a-jour
    accord "mise-a-jour-$((i + 1))-sur-$SERVEURS"
    va "$i" mainnet
  done
  mesure apres-mise-a-jour-learn
  accord apres-mise-a-jour
  partout fautes --nom apres-mise-a-jour
  partout mainnet
}
phase_2() {
  local i
  titre "Phase 2 : fiches signees, les vingt associations, avant et apres relance"
  accord avant-fiches
  ramasser_fiches
  verifier avant-fixation "$INDICES"
  fixer "$INDICES"
  verifier apres-fixation "$INDICES" --fixees
  for i in $INDICES; do
    va "$i" arreter
    va "$i" demarrer
    retour "$i" retour-apres-relance
    verifier apres-relance "$i" --fixees
  done
  accord apres-fiches
  partout mainnet
}
phase_3() {
  local i
  titre "Phase 3 : la preuve est exigee (pinned), un serveur a la fois"
  accord avant-pinned
  for i in $INDICES; do
    va "$i" mode pinned
    retour "$i" retour-apres-pinned
    accord "pinned-$((i + 1))-sur-$SERVEURS"
    va "$i" mainnet
  done
  mesure pinned
  accord apres-pinned
  verifier en-pinned "$INDICES" --fixees
  partout fautes --nom apres-pinned
  partout mainnet
}
phase_4() {
  local k=4 autres j
  autres="$(sauf $k)"
  titre "Phase 4 : incidents sur le serveur ${NOMS[$k]} (les autres en pinned)"
  accord avant-incidents

  titre "4a : interruption brutale du noeud, puis relance"
  va $k tuer
  va $k demarrer
  retour "$k" retour-apres-interruption
  verifier apres-interruption "$k" --fixees
  accord apres-interruption

  titre "4b : serveur perdu, restauration complete depuis la sauvegarde"
  va $k sauvegarder
  va $k effacer-noeud
  va $k restaurer
  va $k demarrer
  retour "$k" retour-apres-restauration
  verifier apres-restauration "$k" --fixees
  accord apres-restauration

  titre "4c : restauration SANS la cle post-quantique : les autres doivent le refuser"
  for j in $autres; do va "$j" repere; done
  va $k sauvegarder
  va $k effacer-noeud
  va $k restaurer --sans-cle-pq
  va $k demarrer
  va $k attendre --nom tenu-a-l-ecart-autre-cle --pairs-max 0 --tenir "$TENIR" --delai 120
  for j in $autres; do va "$j" attend-journal --motif autre-cle --delai 30; done
  va 0 attendre --nom chaine-a-quatre-pendant-le-refus --pairs 3 --blocs 5 --delai "$ATTENTE"
  accord a-quatre-autre-cle "$autres"
  va $k remettre-cle-pq
  retour "$k" retour-apres-remise-de-la-cle
  accord apres-remise-de-la-cle

  titre "4d : changement de cle voulu, puis fiche et --rotation sur les autres, sans les relancer"
  va $k nouvelle-cle
  va $k attendre --nom tenu-a-l-ecart-rotation --pairs-max 0 --tenir "$TENIR" --delai 120
  ramasser_fiches
  verifier rotation-avant "$autres" --differentes 1
  fixer "$autres" --rotation
  retour "$k" retour-apres-rotation
  verifier apres-rotation "$INDICES" --fixees
  va $k sauvegarder
  va $k demarrer
  retour "$k" retour-apres-sauvegarde
  accord apres-rotation

  titre "4e : retour a la version d'avant sur un serveur, les autres en pinned"
  for j in $autres; do va "$j" repere; done
  va $k version "$AVANT"
  va $k attendre --nom tenu-a-l-ecart-version-d-avant --pairs-max 0 --tenir "$TENIR" --delai 120
  for j in $autres; do va "$j" attend-journal --motif sans-preuve --delai 30; done
  va 0 attendre --nom chaine-a-quatre-pendant-le-retour-arriere --pairs 3 --blocs 5 --delai "$ATTENTE"
  accord a-quatre-version-d-avant "$autres"
  va $k version "$APRES"
  retour "$k" retour-apres-retour-arriere
  accord apres-incidents
  partout fautes --nom apres-incidents
  partout mainnet
}
# pluie <nom> <role mesure> <cible> <genre>   rain from server 0 while server 1 is measured
pluie() {
  local h; h="$(hauteur 1)"
  ( sur 1 mesurer --role "$2" --nom "pluie-$1-$4" --de $((h + 1)) --a $((h + 1 + PLUIE_BLOCS)) > "$TMP/mesure-pluie" 2>&1 ) &
  local pid=$!
  va 0 pluie --nom "$1-$4" --cible "$3" --genre "$4" --secondes "$PLUIE_S" --par-seconde "$PLUIE_DEBIT"
  wait "$pid" || { tee -a "$JOURNAL" < "$TMP/mesure-pluie"; arret "mesure pendant la pluie $1-$4"; }
  tee -a "$JOURNAL" < "$TMP/mesure-pluie"
}
phase_5() {
  local genre cible temoin h
  if [ "$PLUIES" != 1 ]; then
    titre "Phase 5 : pluies de poignees de main : NON FAITE sur ces serveurs (validateurs du mainnet)"
    return
  fi
  cible="${ADRESSES[1]}"
  temoin="${cible%:*}:$(( ${cible##*:} + 10 ))"
  titre "Phase 5 : pluies de poignees de main de ${NOMS[0]} vers ${NOMS[1]}"
  accord avant-pluies
  va 1 temoin-installer
  va 1 demarrer --role temoin
  h="$(hauteur 1)"
  va 1 attendre --role temoin --nom temoin-pret --pairs 1 --hauteur-min "$h" --delai "$ATTENTE"
  h="$(hauteur 1)"
  va 1 mesurer --nom pluie-calme --de $((h + 1)) --a $((h + 1 + PLUIE_BLOCS))
  dire "adresse exemptee : ${NOMS[0]} est un pair configure du validateur d'essai de ${NOMS[1]} (aucune limite)"
  for genre in preuve sans fausse inachevee; do pluie exemptee noeud "$cible" "$genre"; done
  dire "adresse non exemptee : pour le temoin de ${NOMS[1]}, ${NOMS[0]} est une adresse ordinaire (limitee, bannissable)"
  for genre in preuve sans fausse inachevee; do pluie non-exemptee temoin "$temoin" "$genre"; done
  va 1 arreter --role temoin
  accord apres-pluies
  partout fautes --nom apres-pluies
  partout mainnet
}
phase_6() {
  titre "Phase 6 : etat final"
  accord final
  verifier final "$INDICES" --fixees
  partout fautes --nom total
  partout mainnet
  titre "Essai termine"
}

cmd_rapport() {
  local sortie="$DOSSIER/rapport-essai-multisite.md"
  grep '^RESULTAT ' "$JOURNAL" | sur_donnees 0 rapport > "$sortie" || { echo "le rapport n'a pas pu etre fait" >&2; exit 1; }
  { echo; echo "Versions : avant $(valeur AVANT), essayee $(valeur APRES), outil $(valeur OUTIL)."; } >> "$sortie"
  echo
  echo "Rapport : $sortie"
  echo "Tout ce qui s'est affiche : $JOURNAL"
}
cmd_essai() {
  local depuis="${1:-0}" p
  case "$depuis" in [0-6]) ;; *) echo "phase inconnue : $depuis (0 a 6)" >&2; exit 1 ;; esac
  titre "Essai multisite, a partir de la phase $depuis ($(date '+%Y-%m-%d %H:%M:%S'))"
  for p in 0 1 2 3 4 5 6; do
    [ "$p" -lt "$depuis" ] || "phase_$p"
  done
  cmd_rapport
  echo
  echo "L'ESSAI EST ALLE AU BOUT. Le reseau d'essai tourne encore : bash essai-multisite.sh nettoyer"
}
cmd_etat() {
  local i
  for i in $INDICES; do sur "$i" etat 2>&1 | grep -v '^RESULTAT ' || echo "${NOMS[$i]} : pas de reponse"; done
}
cmd_nettoyer() {
  local i rate=0
  [ -f "$OUTIL_LOCAL" ] || prendre_outil "${REGAM_ESSAI_OUTIL:-$(derniere_version)}"
  for i in $INDICES; do
    sur_outil "$i" nettoyer 2>&1 | grep -v '^RESULTAT ' || rate=1
  done
  if [ "$rate" = 0 ]; then
    [ ! -f "$DOSSIER/versions.txt" ] || mv "$DOSSIER/versions.txt" "$DOSSIER/versions-$(date +%Y%m%d-%H%M%S).txt"
    echo; echo "L'essai est enleve des $SERVEURS serveurs. Le rapport et la transcription restent dans $DOSSIER"
  else
    echo; echo "Au moins un serveur n'a pas pu etre nettoye : voir ci-dessus, puis relance cette commande."; exit 1
  fi
}

principal() {
  local commande="${1:-}"
  case "$commande" in
    releve|installer|essai|etat|rapport|nettoyer) ;;
    *) sed -n '2,14p' "$0" 2>/dev/null | sed 's/^# \{0,1\}//'
       echo "commandes : releve, installer, essai [phase], etat, rapport, nettoyer"; exit 1 ;;
  esac
  mkdir -p "$DOSSIER"; chmod 700 "$DOSSIER"
  TMP="$(mktemp -d "${TMPDIR:-/tmp}/regam-essai.XXXXXX")"
  trap 'rm -rf "$TMP"' EXIT
  lire_serveurs
  case "$commande" in
    releve)    cmd_releve ;;
    installer) cmd_installer "$@" ;;
    essai)     versions; cmd_essai "${2:-0}" ;;
    etat)      versions; cmd_etat ;;
    rapport)   versions; cmd_rapport ;;
    nettoyer)  cmd_nettoyer ;;
  esac
}
# On one line with its exit: bash reads a script as it runs it, and must never read on.
principal "$@"; exit $?
