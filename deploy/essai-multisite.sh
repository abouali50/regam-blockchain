#!/usr/bin/env bash
# REGAM Blockchain - essai multisite de la version 0.9.5, pilote depuis un ordinateur (version 4).
#
# Le plan, ce qui est mesure et ce qui arrete l'essai : docs/ESSAI-MULTISITE.md.
#
#   bash essai-multisite.sh releve       regarde les serveurs. Ne change rien, ne nettoie rien.
#   bash essai-multisite.sh essai <commit>
#                                        une tentative entiere, une heure et demie environ :
#                                        installe, mesure, provoque les incidents, enleve tout,
#                                        verifie que chaque serveur est revenu a son etat
#                                        d'avant, puis donne le verdict. <commit> : la version
#                                        essayee (40 chiffres), qui est aussi celle de ce pilote.
#   bash essai-multisite.sh etat         ou en est la tentative en cours, et le mainnet
#   bash essai-multisite.sh rapport      refait le rapport de la derniere tentative
#   bash essai-multisite.sh nettoyer [<tentative>]
#                                        enleve des cinq serveurs ce qui reste d'une tentative,
#                                        avec l'outil de CETTE tentative (jamais celui de main)
#
# Code de sortie de « essai » et « rapport » : 0 REUSSI, 1 ECHEC, 2 INCOMPLET.
#
# La liste des serveurs : ~/.regam/serveurs.txt, un nom puis utilisateur@adresse par ligne,
# cinq lignes, dans l'ordre de l'essai. L'ordinateur s'y connecte par cle SSH.
#
# Rien ici ne modifie le validateur du mainnet d'un serveur : l'essai a son propre code
# (/opt/regam-essai), ses propres donnees (/var/lib/regam-essai), ses deux ports (28600,
# 28601, filtres pour n'accepter que les quatre autres serveurs) et un reseau a lui. Sur
# chaque serveur un gardien arrete le noeud d'essai si le validateur du mainnet n'est plus
# ce qu'il doit etre, si la memoire ou le disque manquent, ou si cet ordinateur se tait plus
# de dix minutes. Aucun test de charge sur ces serveurs.
#
# Ecrit pour le bash du Mac (3.2) comme pour celui de Linux.
# Auteur : Aziz Mernissi
set -euo pipefail

DEPOT="${REGAM_DEPOT:-https://github.com/abouali50/regam-blockchain}"
BRUT="${REGAM_BRUT:-https://raw.githubusercontent.com/abouali50/regam-blockchain}"
LISTE="${REGAM_SERVEURS:-$HOME/.regam/serveurs.txt}"
SSH="${REGAM_SSH:-ssh -o BatchMode=yes -o ConnectTimeout=15 -o ServerAliveInterval=30 -o ServerAliveCountMax=4}"
DOSSIER="${REGAM_ESSAI_DOSSIER:-$HOME/.regam/essai-multisite}"
# The last version without the proof that follows the same rules of the chain as main.
AVANT_DEFAUT=997a32de344e14ed701914c670e5596ed49a40ee
BLOCS="${REGAM_ESSAI_BLOCS:-160}"            # blocks of a measure: more than one epoch
EPOQUE="${REGAM_ESSAI_EPOQUE:-150}"          # blocks of an epoch of the trial network
BLOC_MS="${REGAM_ESSAI_BLOC_MS:-0}"          # 0: the block time of the mainnet
ATTENTE="${REGAM_ESSAI_ATTENTE:-240}"        # seconds a server may take to come back
TENIR="${REGAM_ESSAI_TENIR:-20}"             # seconds a refused server is watched, without a break, without any peer
BATTEMENT_S="${REGAM_ESSAI_BATTEMENT_S:-60}" # the presence signal sent to every watchdog
BLOQUE_S="${REGAM_ESSAI_BLOQUE_S:-2400}"     # a pilot that has not moved on for longer is blocked: no more signal
JUSQUA="${REGAM_ESSAI_JUSQUA:-6}"            # rehearsal only: stop after this phase, leave all in place
SERVEURS=5
DISTANT='${ESSAI_RACINE:-}/opt/regam-essai/outil/deploy/essai_multisite.py'
INDICES="0 1 2 3 4"
TENTATIVE=""
PHASE=""
BATTEUR=""
INSTALLE=0
ICI=""                                       # the folder of the attempt on this computer
OUTIL_LOCAL=""
JOURNAL=/dev/null
PILOTE=$$

dire()  { printf '%s\n' "$*" | tee -a "$JOURNAL"; }
avance() { [ -z "${TMP:-}" ] || : > "$TMP/avance"; }
# etape <texte>: a step of the attempt, in the transcription the report is made from
etape() {
  avance
  printf '\n=================== %s\n' "$*" | tee -a "$JOURNAL"
  printf 'RESULTAT {"etape": "%s", "serveur": "ordinateur", "tentative": "%s", "phase": "%s", "quand": %s}\n' \
    "$(printf '%s' "$1" | tr 'A-Z' 'a-z' | sed 's/ :.*//')" "$TENTATIVE" "$PHASE" "$(date +%s)" >> "$JOURNAL"
}
empreinte() { if command -v sha256sum >/dev/null 2>&1; then sha256sum "$1" | cut -d' ' -f1; else shasum -a 256 "$1" | cut -d' ' -f1; fi; }
json_texte() { printf '%s' "$1" | sed 's/\\/\\\\/g; s/"/\\"/g'; }
age() { local t; t="$(stat -c %Y "$1" 2>/dev/null || stat -f %m "$1" 2>/dev/null || echo 0)"; echo $(( $(date +%s) - t )); }

# The command sent to a server: root as it is, any other user through sudo. Every result
# it writes carries the attempt and the phase; every change it makes is refused if the
# attempt is not the one installed there.
distant() {
  printf '%s' 'S=$([ "$(id -u)" = 0 ] || echo "sudo -n"); $S env ESSAI_NOM='"$1"' ESSAI_TENTATIVE='"$TENTATIVE"' ESSAI_PHASE='"$PHASE"' python3 '"$2"
}
# sur <i> <action...>           the installed tool; nothing on its standard input
# sur_donnees <i> <action...>   the same, its standard input is the caller's
# sur_outil <i> <action...>     the tool of THIS attempt, sent with the command
sur()         { local i=$1; shift; avance; $SSH "${CIBLES[$i]}" "$(distant "${NOMS[$i]}" "$DISTANT") $*" < /dev/null; }
sur_donnees() { local i=$1; shift; avance; $SSH "${CIBLES[$i]}" "$(distant "${NOMS[$i]}" "$DISTANT") $*"; }
sur_outil()   { local i=$1; shift; avance; $SSH "${CIBLES[$i]}" "$(distant "${NOMS[$i]}" -) $*" < "$OUTIL_LOCAL"; }

# --- the presence signal: only this pilot renews it, while it is alive and moving on.
# Each send is checked; three failed rounds in a row for a server stop the attempt.
battre_une_fois() {
  local i p pids="" rate=0
  for i in $INDICES; do
    ( $SSH "${CIBLES[$i]}" "$(distant "${NOMS[$i]}" "$DISTANT") battement" < /dev/null 2>/dev/null | grep -q '^BATTEMENT ok' ) &
    pids="$pids $!"
  done
  i=0
  for p in $pids; do
    if wait "$p"; then printf '0' > "$TMP/echecs.$i"
    else printf '%s' $(( $(cat "$TMP/echecs.$i" 2>/dev/null || echo 0) + 1 )) > "$TMP/echecs.$i"; rate=1; fi
    i=$((i + 1))
  done
  return $rate
}
battre() {
  local i
  if ! battre_une_fois; then
    for i in $INDICES; do [ "$(cat "$TMP/echecs.$i")" = 0 ] || printf 'premier signal refuse par %s\n' "${NOMS[$i]}" >> "$TMP/battement-rompu"; done
    return 1
  fi
  (
    trap - INT TERM EXIT
    while sleep "$BATTEMENT_S"; do
      kill -0 "$PILOTE" 2>/dev/null || exit 0                    # the pilot is gone: no more signal
      [ "$(age "$TMP/avance")" -le "$BLOQUE_S" ] || exit 0       # the pilot is blocked: the watchdogs will stop the trial
      battre_une_fois || true
      for i in $INDICES; do
        if [ "$(cat "$TMP/echecs.$i" 2>/dev/null || echo 0)" -ge 3 ]; then
          printf 'le signal de presence n arrive plus a %s (trois fois de suite)\n' "${NOMS[$i]}" > "$TMP/battement-rompu"
          kill -TERM "$PILOTE" 2>/dev/null
          exit 0
        fi
      done
    done
  ) > /dev/null 2>&1 &
  BATTEUR=$!
}
taire() { [ -z "$BATTEUR" ] || { kill "$BATTEUR" 2>/dev/null || true; wait "$BATTEUR" 2>/dev/null || true; BATTEUR=""; }; }

# arret <why> [operateur]: the attempt stops. If it installed anything, the signal stops,
# everything of THIS attempt is removed from the five servers and checked, and the report
# says ECHEC (or INCOMPLET when the operator stopped it). Before any install: nothing to do.
arret() {
  local why="$1" op="${2:-}"
  trap - INT TERM
  [ ! -f "${TMP:-/nonexistent}/battement-rompu" ] || why="$why ; $(tr '\n' ' ' < "$TMP/battement-rompu")"
  printf '\nARRET DE L ESSAI : %s\n' "$why" | tee -a "$JOURNAL" >&2
  printf 'RESULTAT {"interruption": {"raison": "%s", "operateur": %s}, "serveur": "ordinateur", "tentative": "%s", "phase": "%s", "quand": %s}\n' \
    "$(json_texte "$why")" "$([ -n "$op" ] && echo true || echo false)" "$TENTATIVE" "$PHASE" "$(date +%s)" >> "$JOURNAL"
  taire
  # what this pilot still has running (a measure, a wait) stops with it
  for p in $(jobs -p); do kill "$p" 2>/dev/null || true; done
  if [ "$INSTALLE" != 1 ]; then
    printf 'Rien n a ete installe : rien a enlever.\n' >&2
    exit 1
  fi
  if [ "${REGAM_ESSAI_GARDER:-0}" = 1 ]; then
    printf 'Le reseau d essai est laisse en place (REGAM_ESSAI_GARDER=1). Pour tout enlever : bash essai-multisite.sh nettoyer %s\n' "$TENTATIVE" >&2
    exit 1
  fi
  printf 'Tout ce qui est de cette tentative est enleve des serveurs.\n' >&2
  PHASE=nettoyage
  if nettoyer_partout; then rm -f "$DOSSIER/courante"
  else printf 'AU MOINS UN SERVEUR N EST PAS REVENU A SON ETAT D AVANT L ESSAI, OU SON MAINNET EST EN ALERTE : voir ci-dessus, puis : bash essai-multisite.sh nettoyer %s\n' "$TENTATIVE" >&2; fi
  mainnet_final || true
  local code=0
  faire_rapport || code=$?
  [ "$code" != 0 ] || code=1
  exit "$code"
}
# va <i> <action...>            run it, show and keep what it says, stop the trial if it fails
va() {
  local i=$1; shift
  if ! sur "$i" "$@" 2>&1 | tee -a "$JOURNAL"; then arret "${NOMS[$i]} : $*"; fi
}
partout() { local i; for i in $INDICES; do va "$i" "$@"; done; }
# ensemble <indices> <action...>   the same action on several servers at the same time
ensemble() {
  local liste=$1 i pids="" rate=0; shift
  for i in $liste; do sur "$i" "$@" > "$TMP/par.$i" 2>&1 & pids="$pids $!"; done
  for i in $pids; do wait "$i" || rate=1; done
  for i in $liste; do tee -a "$JOURNAL" < "$TMP/par.$i"; done
  [ "$rate" = 0 ] || arret "$*"
}
# mainnet_partout: the five mainnet validators read at the same moment, then compared
mainnet_partout() {
  local i pids="" rate=0
  for i in $INDICES; do sur "$i" mainnet > "$TMP/mainnet.$i" 2>&1 & pids="$pids $!"; done
  for i in $pids; do wait "$i" || rate=1; done
  : > "$TMP/mainnets"
  for i in $INDICES; do tee -a "$JOURNAL" < "$TMP/mainnet.$i" | grep -v '^RESULTAT ' || true; cat "$TMP/mainnet.$i" >> "$TMP/mainnets"; done
  [ "$rate" = 0 ] || arret "un validateur du mainnet n'est pas ce qu'il doit etre"
  if ! sur_donnees 0 comparer-mainnet < "$TMP/mainnets" 2>&1 | tee -a "$JOURNAL"; then
    arret "les validateurs du mainnet ne sont pas d'accord entre eux"
  fi
}
# hauteur <i>: the height of the trial node of server i (called as h="$(hauteur i)" || arret ...)
hauteur() {
  local sortie
  sortie="$(sur "$1" hauteur 2>&1)" || return 1
  printf '%s\n' "$sortie" | sed -n 's/^HAUTEUR //p' | tail -1
}
# retour <i> <nom>: from the first stop of its node, server i has all its peers again, has
# caught up with another server and keeps both (at most ATTENTE seconds)
retour() {
  local autre=0 h
  [ "$1" != 0 ] || autre=1
  h="$(hauteur $autre)" || arret "${NOMS[$autre]} : son noeud d'essai ne repond pas"
  va "$1" attendre --nom "$2" --hauteur-min "$h" --delai "$ATTENTE"
}
# a_quatre <nom>: seen from the first server, the chain goes on with its three other peers
a_quatre() {
  local h; h="$(hauteur 0)" || arret "${NOMS[0]} : son noeud d'essai ne repond pas"
  va 0 attendre --nom "$1" --pairs 3 --hauteur-min $((h + 5)) --delai "$ATTENTE"
}
# accord <nom> [indices] [--participation]   same chain, each linked to exactly its expected peers
accord() {
  local nom=$1 liste="${2:-$INDICES}" plus="${3:-}" i n=0 premier="" pids="" rate=0
  : > "$TMP/etats"
  for i in $liste; do
    [ -n "$premier" ] || premier=$i
    sur "$i" etat --pour "$nom" > "$TMP/etat.$i" 2>&1 & pids="$pids $!"
    n=$((n + 1))
  done
  for i in $pids; do wait "$i" || rate=1; done
  for i in $liste; do cat "$TMP/etat.$i" >> "$TMP/etats"; done
  cat "$TMP/etats" >> "$JOURNAL"
  [ "$rate" = 0 ] || { grep -v '^RESULTAT ' "$TMP/etats" >&2; arret "un serveur ne donne pas son etat ($nom)"; }
  if ! sur_donnees "$premier" comparer --nom "$nom" --serveurs "$n" --comite "$COMITE" $plus < "$TMP/etats" 2>&1 | tee -a "$JOURNAL"; then
    arret "les serveurs ne sont plus d'accord ($nom)"
  fi
}
# mesure <nom>   the same window of blocks, measured on every server at once
mesure() {
  local h; h="$(hauteur 0)" || arret "${NOMS[0]} : son noeud d'essai ne repond pas"
  dire "mesure « $1 » : $BLOCS blocs a partir de la hauteur $((h + 4)) (patience)"
  ensemble "$INDICES" mesurer --nom "$1" --de $((h + 4)) --a $((h + 4 + BLOCS))
}
ramasser_fiches() {
  local i sortie
  : > "$ICI/fiches.txt"
  for i in $INDICES; do
    sortie="$(sur "$i" fiche 2>&1)" || { printf '%s\n' "$sortie" | tee -a "$JOURNAL"; arret "${NOMS[$i]} ne donne pas sa fiche"; }
    printf '%s\n' "$sortie" | sed -n 's/^FICHE //p' >> "$ICI/fiches.txt"
  done
  [ "$(wc -l < "$ICI/fiches.txt" | tr -d ' ')" = "$SERVEURS" ] || arret "il manque des fiches"
  dire "les $SERVEURS fiches signees sont rassemblees"
}
# verifier <nom> <indices> [options]   regam pq --verifier on these servers, with exactly what is expected
verifier() {
  local nom=$1 liste=$2 i; shift 2
  for i in $liste; do
    if ! sur_donnees "$i" verifier --nom "$nom" "$@" < "$ICI/fiches.txt" 2>&1 | tee -a "$JOURNAL"; then
      arret "${NOMS[$i]} : verification des fiches ($nom)"
    fi
  done
}
fixer() {
  local liste=$1 i; shift
  for i in $liste; do
    if ! sur_donnees "$i" fixer "$@" < "$ICI/fiches.txt" 2>&1 | tee -a "$JOURNAL"; then
      arret "${NOMS[$i]} : fixer les fiches"
    fi
  done
}
# the five machines are still the five frozen at the start, in the same order
identites() {
  local i vu
  for i in $INDICES; do
    vu="$(sur "$i" identite 2>/dev/null | sed -n 's/^IDENTITE //p' | tail -1)"
    [ "$vu" = "${IDENTITES[$i]}" ] || arret "${NOMS[$i]} n'est plus la machine du debut de la tentative (identite $vu)"
  done
}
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
  [ "$(printf '%s\n' "${NOMS[@]}" | sort -u | wc -l | tr -d ' ')" = "$SERVEURS" ] || { echo "deux serveurs ont le meme nom dans $LISTE" >&2; exit 1; }
}
# verrou: one command of this pilot that changes something at a time on this computer
verrou() {
  if ! mkdir "$DOSSIER/verrou" 2>/dev/null; then
    local autre; autre="$(cat "$DOSSIER/verrou/pid" 2>/dev/null || echo 0)"
    if [ "$autre" != 0 ] && kill -0 "$autre" 2>/dev/null; then
      echo "Une autre commande de l'essai tourne deja sur cet ordinateur (processus $autre)." >&2; exit 1
    fi
    rm -rf "$DOSSIER/verrou"; mkdir "$DOSSIER/verrou"
  fi
  printf '%s' "$$" > "$DOSSIER/verrou/pid"
}
prendre_outil() {   # <commit> <file>
  if [ -n "${REGAM_ESSAI_OUTIL_FICHIER:-}" ]; then
    cp "$REGAM_ESSAI_OUTIL_FICHIER" "$2"
  else
    curl -fsSL "$BRUT/$1/deploy/essai_multisite.py" -o "$2" \
      || { echo "impossible de telecharger l'outil de l'essai (version $1)" >&2; exit 1; }
  fi
}
quarante() {
  case "$1" in ????????????????????????????????????????) ;; *) return 1 ;; esac
  case "$1" in *[!0-9a-f]*) return 1 ;; esac
}
# ouvrir <tentative>: the folder of an attempt on this computer, its own tool, its transcription
ouvrir() {
  TENTATIVE="$1"
  case "$TENTATIVE" in ""|*[!0-9a-z-]*) echo "tentative invalide : $TENTATIVE" >&2; exit 1 ;; esac
  ICI="$DOSSIER/tentatives/$TENTATIVE"
  OUTIL_LOCAL="$ICI/essai_multisite.py"
  JOURNAL="$ICI/transcription.txt"
  [ -f "$OUTIL_LOCAL" ] || { echo "l'outil de la tentative $TENTATIVE n'est pas sur cet ordinateur ($OUTIL_LOCAL) : rien n'est fait" >&2; exit 1; }
}

cmd_releve() {
  local v i rate=0
  v="${REGAM_ESSAI_OUTIL:-}"
  quarante "$v" || { echo "Donne la version de l'outil a utiliser : REGAM_ESSAI_OUTIL=<commit de 40 chiffres>" >&2; exit 1; }
  OUTIL_LOCAL="$TMP/essai_multisite.py"
  prendre_outil "$v" "$OUTIL_LOCAL"
  echo "Releve des serveurs (lecture seule, rien n'est modifie)"
  for i in $INDICES; do
    echo "--- ${NOMS[$i]}  (${CIBLES[$i]})"
    sur_outil "$i" releve --adresse "${CIBLES[$i]#*@}" 2>&1 | grep -v -e '^RESULTAT ' -e '^ADRESSE ' -e '^IDENTITE ' || rate=1
  done
  echo
  if [ "$rate" = 0 ]; then echo "Les $SERVEURS serveurs peuvent recevoir l'essai."
  else echo "Au moins un serveur ne peut pas recevoir l'essai : voir les lignes OBSTACLE ou les erreurs ci-dessus."; exit 1; fi
}

installer() {
  local i j sortie adresses="" serveurs="" pilote attendu sources
  PHASE=installation
  etape "Installation du reseau d'essai"
  dire "tentative : $TENTATIVE"
  dire "outil et pilote : $OUTIL ; version d'avant : $AVANT ; version essayee : $APRES"
  ADRESSES=(); IDENTITES=()
  for i in $INDICES; do
    sortie="$(sur_outil "$i" releve --adresse "${CIBLES[$i]#*@}" 2>&1)" \
      || { printf '%s\n' "$sortie" | tee -a "$JOURNAL" | grep -v '^RESULTAT ' >&2
           echo "ARRET : ${NOMS[$i]} ne peut pas recevoir l'essai. Rien n'a ete installe." >&2; exit 1; }
    printf '%s\n' "$sortie" | tee -a "$JOURNAL" | grep -v -e '^RESULTAT ' -e '^ADRESSE ' -e '^IDENTITE '
    ADRESSES[$i]="$(printf '%s\n' "$sortie" | sed -n 's/^ADRESSE //p' | tail -1)"
    IDENTITES[$i]="$(printf '%s\n' "$sortie" | sed -n 's/^IDENTITE //p' | tail -1)"
    adresses="$adresses,${ADRESSES[$i]}"
    serveurs="$serveurs,{\"nom\": \"${NOMS[$i]}\", \"adresse\": \"${ADRESSES[$i]}\", \"identite\": \"${IDENTITES[$i]}\"}"
  done
  [ "$(printf '%s\n' "${IDENTITES[@]}" | sort -u | wc -l | tr -d ' ')" = "$SERVEURS" ] \
    || { echo "ARRET : deux lignes de $LISTE designent la meme machine. Rien n'a ete installe." >&2; exit 1; }
  pilote="$(empreinte "$0")"
  printf 'RESULTAT {"debut": {"tentative": "%s", "pilote": "%s", "outil": "%s", "avant": "%s", "apres": "%s", "blocs": %s, "tenir": %s, "epoque": %s, "serveurs": [%s]}, "serveur": "ordinateur", "tentative": "%s", "phase": "%s", "quand": %s}\n' \
    "$TENTATIVE" "$pilote" "$OUTIL" "$AVANT" "$APRES" "$BLOCS" "$TENIR" "$EPOQUE" "${serveurs#,}" "$TENTATIVE" "$PHASE" "$(date +%s)" >> "$JOURNAL"
  { echo "TENTATIVE=$TENTATIVE"; echo "OUTIL=$OUTIL"; echo "AVANT=$AVANT"; echo "APRES=$APRES"
    for i in $INDICES; do echo "IDENTITE_$i=${IDENTITES[$i]}"; done; } > "$ICI/versions.txt"
  printf '%s' "$TENTATIVE" > "$DOSSIER/courante"
  INSTALLE=1
  for i in $INDICES; do
    sources=""
    for j in $INDICES; do [ "$j" = "$i" ] || sources="$sources,${ADRESSES[$j]%:*}"; done
    if ! sur_outil "$i" installer --depot "$DEPOT" --outil "$OUTIL" --avant "$AVANT" --apres "$APRES" \
           --adresse "${ADRESSES[$i]%:*}" --sources "${sources#,}" 2>&1 | tee -a "$JOURNAL"; then
      arret "${NOMS[$i]} : installation"
    fi
  done
  # this pilot is the one of the frozen version
  attendu="$(sur 0 empreinte-pilote 2>/dev/null | sed -n 's/^PILOTE //p' | tail -1)"
  [ "$attendu" = "$pilote" ] || arret "ce pilote n'est pas celui de la version $OUTIL (empreinte $pilote, attendue $attendu)"
  battre || arret "le signal de presence n'arrive pas"
  partout gardien-demarrer
  for i in $INDICES; do
    if ! sur "$i" joindre --adresses "${adresses#,}" --moi "${ADRESSES[$i]}" 2>&1 | tee -a "$JOURNAL"; then
      arret "${NOMS[$i]} : port d'essai des autres injoignable, ou filtrage du sien pas en vigueur"
    fi
  done
  if [ "$BLOC_MS" = 0 ]; then sortie="$(sur 0 creer --adresses "${adresses#,}" --epoque "$EPOQUE" 2>&1)" || { printf '%s\n' "$sortie" | tee -a "$JOURNAL"; arret "creer le reseau d'essai"; }
  else sortie="$(sur 0 creer --adresses "${adresses#,}" --epoque "$EPOQUE" --bloc-ms "$BLOC_MS" 2>&1)" || { printf '%s\n' "$sortie" | tee -a "$JOURNAL"; arret "creer le reseau d'essai"; }; fi
  printf '%s\n' "$sortie" | tee -a "$JOURNAL" | grep -v -e '^RESULTAT ' -e '^COMITE ' || true
  COMITE="$(printf '%s\n' "$sortie" | sed -n 's/^COMITE //p' | tail -1)"
  [ -n "$COMITE" ] || arret "le comite du reseau d'essai est inconnu"
  for i in $INDICES; do
    if ! sur 0 emballer $((i + 1)) 2>> "$JOURNAL" | sur_donnees "$i" recevoir 2>&1 | tee -a "$JOURNAL"; then
      arret "${NOMS[$i]} n'a pas recu son noeud d'essai"
    fi
  done
  va 0 oublier-creation
  partout demarrer
  for i in $INDICES; do va "$i" attendre --nom depart --delai "$ATTENTE"; done
  partout limites
  accord depart
  mainnet_partout
  dire "Le reseau d'essai tourne sur les $SERVEURS serveurs, avec la version d'avant."
}

phase_0() {
  PHASE=0; identites
  etape "Phase 0 : mesure de reference (deux fois), tous les serveurs sur la version d'avant"
  accord reference
  mesure reference-1
  accord entre-references
  mesure reference-2
  accord apres-reference "$INDICES" --participation
  mainnet_partout
}
phase_1() {
  local i
  PHASE=1; identites
  etape "Phase 1 : mise a jour un serveur a la fois (reglage learn)"
  accord avant-mise-a-jour
  for i in $INDICES; do
    va "$i" version "$APRES"
    retour "$i" retour-apres-mise-a-jour
    accord "mise-a-jour-$((i + 1))-sur-$SERVEURS"
    va "$i" mainnet
  done
  mesure apres-mise-a-jour-learn
  accord apres-mise-a-jour "$INDICES" --participation
  partout fautes --nom apres-mise-a-jour
  mainnet_partout
}
phase_2() {
  local i
  PHASE=2; identites
  etape "Phase 2 : fiches signees, les vingt associations, avant et apres relance"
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
  mainnet_partout
}
phase_3() {
  local i
  PHASE=3; identites
  etape "Phase 3 : la preuve est exigee (pinned), un serveur a la fois"
  accord avant-pinned
  for i in $INDICES; do
    va "$i" mode pinned
    retour "$i" retour-apres-pinned
    accord "pinned-$((i + 1))-sur-$SERVEURS"
    va "$i" mainnet
  done
  mesure pinned
  accord apres-pinned "$INDICES" --participation
  verifier en-pinned "$INDICES" --fixees
  partout fautes --nom apres-pinned
  mainnet_partout
}
# rendre_cle <k>: the restored node caught up as an observer; its validator key comes back
# only with the same recent final block from each of the four others, chosen above the
# height the restored node gives (its last height signed, and enough blocks since)
rendre_cle() {
  local k=$1 h j b blocs="" seuil debut
  seuil="$(sur "$k" seuil-reprise 2>/dev/null | sed -n 's/^SEUIL //p' | tail -1)"
  [ -n "$seuil" ] || arret "${NOMS[$k]} ne donne pas la hauteur a depasser avant de rendre sa cle"
  debut=$(date +%s)
  while :; do
    h="$(hauteur 0)" || arret "${NOMS[0]} : son noeud d'essai ne repond pas"
    [ "$h" -lt $((seuil + 2)) ] || break
    [ $(( $(date +%s) - debut )) -lt "$ATTENTE" ] || arret "la chaine n'a pas atteint la hauteur $seuil en $ATTENTE s"
    sleep 2
  done
  h=$((h - 2))
  for j in $(sauf "$k"); do
    b="$(sur "$j" bloc --hauteur "$h" 2>/dev/null | sed -n 's/^BLOC //p' | tail -1)"
    [ -n "$b" ] || arret "${NOMS[$j]} ne donne pas son bloc $h"
    blocs="$blocs --bloc $b"
  done
  va "$k" reprendre-signature --hauteur-min "$h" $blocs
  retour "$k" retour-apres-reprise-de-signature
}
phase_4() {
  local k=4 autres j
  autres="$(sauf $k)"
  PHASE=4a; identites
  etape "Phase 4a : interruption brutale du noeud de ${NOMS[$k]}, puis relance"
  accord avant-incidents
  va $k tuer
  va $k demarrer
  retour "$k" retour-apres-interruption
  verifier apres-interruption "$k" --fixees
  accord apres-interruption

  PHASE=4b
  etape "Phase 4b : serveur perdu, restauration depuis la sauvegarde, sans signer avant d'avoir rattrape"
  va $k sauvegarder
  va $k effacer-noeud
  va $k restaurer
  va $k demarrer
  retour "$k" retour-en-observateur
  rendre_cle $k
  verifier apres-restauration "$k" --fixees
  accord apres-restauration

  PHASE=4c
  etape "Phase 4c : restauration SANS la cle post-quantique : les autres doivent le refuser"
  for j in $autres; do va "$j" repere; done
  va $k sauvegarder
  va $k effacer-noeud
  va $k restaurer --sans-cle-pq
  va $k demarrer
  va $k attendre --isole --nom tenu-a-l-ecart-autre-cle --tenir "$TENIR" --delai 180
  for j in $autres; do va "$j" attend-journal --motif autre-cle --delai 30; done
  a_quatre chaine-a-quatre-pendant-le-refus
  accord a-quatre-autre-cle "$autres"
  va $k remettre-cle-pq
  retour "$k" retour-apres-remise-de-la-cle
  rendre_cle $k
  accord apres-remise-de-la-cle

  PHASE=4d
  etape "Phase 4d : changement de cle voulu, puis fiche et --rotation sur les autres, sans les relancer"
  va $k nouvelle-cle
  va $k attendre --isole --nom tenu-a-l-ecart-rotation --tenir "$TENIR" --delai 180
  ramasser_fiches
  verifier rotation-avant "$autres" --differentes 1
  fixer "$autres" --rotation
  retour "$k" retour-apres-rotation
  verifier apres-rotation "$INDICES" --fixees
  accord apres-rotation

  PHASE=4e
  etape "Phase 4e : retour a la version d'avant sur ${NOMS[$k]}, les autres en pinned"
  for j in $autres; do va "$j" repere; done
  va $k version "$AVANT"
  va $k attendre --isole --nom tenu-a-l-ecart-version-d-avant --tenir "$TENIR" --delai 180
  for j in $autres; do va "$j" attend-journal --motif sans-preuve --delai 30; done
  a_quatre chaine-a-quatre-pendant-le-retour-arriere
  accord a-quatre-version-d-avant "$autres"
  va $k version "$APRES"
  retour "$k" retour-apres-retour-arriere
  accord apres-incidents
  partout fautes --nom apres-incidents
  mainnet_partout
}
phase_6() {
  PHASE=6; identites
  etape "Phase 6 : etat final"
  accord final "$INDICES" --participation
  verifier final "$INDICES" --fixees
  partout fautes --nom total
  mainnet_partout
  etape "Essai termine"
}

# nettoyer_partout: removes the trial from the five servers; on each, the tool then reads its
# mainnet validator again (service, role, network, genesis, peers, progress). Any anomaly fails
# and is shown as an alert; the verdict also compares the five readings with each other.
nettoyer_partout() {
  local i rate=0
  : > "$TMP/nettoyage.txt"
  for i in $INDICES; do
    sur_outil "$i" nettoyer 2>&1 | tee -a "$JOURNAL" "$TMP/nettoyage.txt" | grep -v '^RESULTAT ' || rate=1
  done
  if grep -q 'ALERTE MAINNET' "$TMP/nettoyage.txt"; then
    printf '\n!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!\n' >&2
    printf '!!! ALERTE MAINNET : apres le nettoyage, au moins un validateur du mainnet n est pas\n' >&2
    printf '!!! ce qu il doit etre (voir les lignes ALERTE MAINNET ci-dessus). A regarder TOUT DE SUITE.\n' >&2
    printf '!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!\n\n' >&2
    rate=1
  fi
  return $rate
}
# mainnet_final: after the clean-up, the five mainnet validators read again at the same
# moment (tool of this attempt, sent with the command: nothing of the trial is left there),
# then compared with each other. Any anomaly: a loud alert and a failure.
mainnet_final() {
  local i pids="" rate=0 fichier
  PHASE=final
  for i in $INDICES; do sur_outil "$i" controle-mainnet > "$TMP/final.$i" 2>&1 & pids="$pids $!"; done
  for i in $pids; do wait "$i" || rate=1; done
  : > "$TMP/finals"
  for i in $INDICES; do tee -a "$JOURNAL" < "$TMP/final.$i" | grep -v '^RESULTAT ' || true; cat "$TMP/final.$i" >> "$TMP/finals"; done
  fichier="/tmp/regam-essai-mainnet-$TENTATIVE.txt"
  if $SSH "${CIBLES[0]}" "env ESSAI_NOM=${NOMS[0]} sh -c 'umask 077; cat > $fichier'" < "$TMP/finals"; then
    sur_outil 0 comparer-mainnet --fichier "$fichier" 2>&1 | tee -a "$JOURNAL" | grep -v '^RESULTAT ' || rate=1
    $SSH "${CIBLES[0]}" "env ESSAI_NOM=${NOMS[0]} rm -f $fichier" < /dev/null || true
  else rate=1; fi
  if [ "$rate" != 0 ]; then
    printf '\n!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!\n' >&2
    printf '!!! ALERTE MAINNET : apres le nettoyage, les cinq validateurs du mainnet ne sont pas tous\n' >&2
    printf '!!! ce qu ils doivent etre, ou pas d accord entre eux. A regarder TOUT DE SUITE.\n' >&2
    printf '!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!\n\n' >&2
  fi
  return $rate
}
# faire_rapport: the verdict of the LAST attempt, from its transcription; exit code 0/1/2
faire_rapport() {
  local sortie="$ICI/rapport-essai-multisite.md" code=0 fichier
  fichier="/tmp/regam-essai-rapport-$TENTATIVE.txt"
  grep '^RESULTAT ' "$JOURNAL" > "$TMP/resultats.txt" || true
  $SSH "${CIBLES[0]}" "env ESSAI_NOM=${NOMS[0]} sh -c 'umask 077; cat > $fichier'" < "$TMP/resultats.txt" \
    || { echo "le rapport n'a pas pu etre fait" >&2; return 1; }
  sur_outil 0 rapport --fichier "$fichier" > "$sortie" || code=$?
  $SSH "${CIBLES[0]}" "env ESSAI_NOM=${NOMS[0]} rm -f $fichier" < /dev/null || true
  case "$code" in 0|1|2) ;; *) echo "le rapport n'a pas pu etre fait" >&2; return 1 ;; esac
  cp "$sortie" "$DOSSIER/rapport-essai-multisite.md"
  echo
  sed -n 's/^\*\*Verdict de l.essai : \(.*\)\*\*$/VERDICT : \1/p' "$sortie"
  echo "Rapport : $sortie"
  echo "Tout ce qui s'est affiche : $JOURNAL"
  return $code
}

cmd_essai() {
  local p code
  APRES="${1:-${REGAM_ESSAI_APRES:-}}"
  quarante "$APRES" || { echo "Donne la version a essayer, figee : bash essai-multisite.sh essai <commit de 40 chiffres>" >&2; exit 1; }
  OUTIL="${REGAM_ESSAI_OUTIL:-$APRES}"; AVANT="${REGAM_ESSAI_AVANT:-$AVANT_DEFAUT}"
  quarante "$OUTIL" && quarante "$AVANT" || { echo "versions invalides" >&2; exit 1; }
  case "$JUSQUA" in 0|1|2|3|4|6) ;; *) echo "REGAM_ESSAI_JUSQUA : 0 a 4, ou 6" >&2; exit 1 ;; esac
  [ ! -f "$DOSSIER/courante" ] || { echo "La tentative $(cat "$DOSSIER/courante") est encore en place. D'abord : bash essai-multisite.sh nettoyer" >&2; exit 1; }
  TENTATIVE="$(date -u +%Y%m%d-%H%M%S)-$$"
  ICI="$DOSSIER/tentatives/$TENTATIVE"
  mkdir -p "$ICI"; chmod 700 "$ICI"
  OUTIL_LOCAL="$ICI/essai_multisite.py"
  JOURNAL="$ICI/transcription.txt"
  prendre_outil "$OUTIL" "$OUTIL_LOCAL"
  : > "$JOURNAL"
  trap 'arret "interrompu sur cet ordinateur" operateur' INT
  trap 'arret "pilote arrete (signal)"' TERM
  installer
  for p in 0 1 2 3 4 6; do
    "phase_$p"
    if [ "$p" = "$JUSQUA" ] && [ "$p" != 6 ]; then
      dire "Arret demande apres la phase $p (REGAM_ESSAI_JUSQUA) : l'essai reste en place, le signal de presence s'arrete."
      taire
      exit 2
    fi
  done
  taire
  trap - INT TERM
  PHASE=nettoyage
  etape "Nettoyage des cinq serveurs"
  if nettoyer_partout; then rm -f "$DOSSIER/courante"
  else dire "AU MOINS UN SERVEUR N'EST PAS REVENU A SON ETAT D'AVANT L'ESSAI, OU SON MAINNET EST EN ALERTE : voir ci-dessus"; fi
  etape "Controle final des cinq validateurs du mainnet"
  mainnet_final || true
  code=0; faire_rapport || code=$?
  exit "$code"
}
cmd_rapport() {
  local code=0 t
  t="${1:-$(cat "$DOSSIER/courante" 2>/dev/null || ls -t "$DOSSIER/tentatives" 2>/dev/null | head -1)}"
  [ -n "$t" ] || { echo "Aucune tentative sur cet ordinateur." >&2; exit 1; }
  ouvrir "$t"
  faire_rapport || code=$?
  exit "$code"
}
cmd_etat() {
  local i
  [ -f "$DOSSIER/courante" ] || { echo "Aucune tentative en place."; return 0; }
  ouvrir "$(cat "$DOSSIER/courante")"
  for i in $INDICES; do sur "$i" etat 2>&1 | grep -v '^RESULTAT ' || echo "${NOMS[$i]} : pas de reponse"; done
}
cmd_nettoyer() {
  local t="${1:-$(cat "$DOSSIER/courante" 2>/dev/null || true)}"
  if [ -z "$t" ]; then
    echo "Aucune tentative en place sur cet ordinateur. Pour une tentative precise : bash essai-multisite.sh nettoyer <tentative>" >&2
    exit 1
  fi
  ouvrir "$t"
  PHASE=nettoyage
  local net=0 fin=0
  nettoyer_partout || net=1
  mainnet_final || fin=1                        # the five read again, even if a clean-up failed
  if [ "$net" = 0 ] && [ "$fin" = 0 ]; then
    [ "$(cat "$DOSSIER/courante" 2>/dev/null)" != "$t" ] || rm -f "$DOSSIER/courante"
    echo; echo "La tentative $t est enlevee des $SERVEURS serveurs ; chacun est revenu a son etat d'avant l'essai et son validateur du mainnet a ete reverifie."
  else
    echo; echo "Au moins un serveur n'a pas pu etre nettoye : voir ci-dessus." >&2; exit 1
  fi
}

principal() {
  local commande="${1:-}"
  case "$commande" in
    releve|essai|etat|rapport|nettoyer) ;;
    *) sed -n '2,21p' "$0" 2>/dev/null | sed 's/^# \{0,1\}//'
       echo "commandes : releve, essai <commit>, etat, rapport, nettoyer [<tentative>]"; exit 1 ;;
  esac
  mkdir -p "$DOSSIER/tentatives"; chmod 700 "$DOSSIER"
  TMP="$(mktemp -d "${TMPDIR:-/tmp}/regam-essai.XXXXXX")"
  avance
  case "$commande" in
    essai|nettoyer) verrou ;;
  esac
  trap 'taire; rm -rf "$TMP"; [ "$(cat "$DOSSIER/verrou/pid" 2>/dev/null)" != "$$" ] || rm -rf "$DOSSIER/verrou"' EXIT
  lire_serveurs
  case "$commande" in
    releve)    cmd_releve ;;
    essai)     cmd_essai "${2:-}" ;;
    etat)      cmd_etat ;;
    rapport)   cmd_rapport "${2:-}" ;;
    nettoyer)  cmd_nettoyer "${2:-}" ;;
  esac
}
# On one line with its exit: bash reads a script as it runs it, and must never read on.
principal "$@"; exit $?
