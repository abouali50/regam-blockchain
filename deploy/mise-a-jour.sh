#!/usr/bin/env bash
# REGAM Blockchain - mise a jour d'un serveur validateur en une seule commande.
#
#   cd /opt/regam && git fetch -q origin && git show origin/main:deploy/mise-a-jour.sh | bash -s
#
# ou, pour une version precise (le meme commit sur tous les serveurs) :
#
#   cd /opt/regam && git fetch -q origin && git show <commit>:deploy/mise-a-jour.sh | bash -s -- <commit>
#
# Un serveur a la fois. Le script :
#   1. refuse de commencer si la chaine n'avance pas (un validateur est deja absent) ;
#   2. installe la version demandee et verifie qu'elle se charge ;
#   3. relance le validateur, puis la passerelle et le mineur s'ils existent ici ;
#   4. attend que le validateur ait relu la chaine et verifie qu'il la suit ;
#   5. si quelque chose ne va pas, remet l'ancienne version et le dit.
# Il finit toujours par une ligne RESULTAT : REUSSI, DEJA A JOUR ou ECHEC.
#
# Il ne remplace pas la verification sur une copie du mainnet (verifier-rejeu.sh),
# a faire une fois avant d'installer une version qui change les regles.
#
#   REGAM_RPC_PORT=26601     port de l'API locale du validateur
#   REGAM_FORCER=1           commence meme si la chaine n'avance pas (reparation)
# Auteur : Aziz Mernissi
set -euo pipefail

CIBLE="${1:-origin/main}"
RPC_PORT="${REGAM_RPC_PORT:-26601}"
RELANCE="${REGAM_RELANCE:-bash deploy/validator.sh}"      # remplace dans les essais
ATTENTE_API="${REGAM_ATTENTE_API:-900}"                    # secondes : relecture de la chaine
ATTENTE_BLOC="${REGAM_ATTENTE_BLOC:-90}"

fin() { echo; echo "RESULTAT : $1"; exit "$2"; }
[ "${REGAM_ESSAI:-0}" = 1 ] || [ "$(id -u)" = 0 ] || { echo "lance ce script en root (ou avec sudo)" >&2; fin "ECHEC - droits insuffisants" 1; }
CODE="$(git rev-parse --show-toplevel 2>/dev/null)" || { echo "lance ce script depuis le dossier du code (cd /opt/regam)" >&2; fin "ECHEC - mauvais dossier" 1; }
cd "$CODE"

etat() { python3 - "$RPC_PORT" "$1" <<'PY' 2>/dev/null || echo ""
import json, sys, urllib.request
s = json.load(urllib.request.urlopen(f"http://127.0.0.1:{sys.argv[1]}/status", timeout=5))
print(s.get(sys.argv[2], ""))
PY
}
hauteur() { local h; h="$(etat height)"; echo "${h:-0}"; }
avance() {   # la hauteur monte-t-elle en moins de $1 secondes ?
  local h0 h1 t=0; h0="$(hauteur)"
  while [ "$t" -lt "$1" ]; do sleep 3; t=$((t + 3)); h1="$(hauteur)"; [ "$h1" -gt "$h0" ] && return 0; done
  return 1
}
attendre_api() {
  local t=0
  while [ "$t" -lt "$ATTENTE_API" ]; do [ "$(hauteur)" -gt 0 ] && return 0; sleep 5; t=$((t + 5)); done
  return 1
}
relancer() {
  $RELANCE || return 1
  local s
  for s in regam-public regam-mineur; do
    if systemctl is-enabled --quiet "$s" 2>/dev/null; then systemctl restart "$s" && echo "$s relance"; fi
  done
}

echo "== 1/5 Etat avant la mise a jour"
[ -z "$(git status --porcelain --untracked-files=no)" ] || { git status --short --untracked-files=no; fin "ECHEC - des fichiers du code ont ete modifies sur ce serveur" 1; }
AVANT="$(git rev-parse HEAD)"
git fetch -q origin
APRES="$(git rev-parse --verify -q "$CIBLE^{commit}")" || fin "ECHEC - version inconnue : $CIBLE" 1
GENESE="$(etat genesis_hash)"; VALIDATEURS="$(etat validators)"; H0="$(hauteur)"
echo "version installee : $(git rev-parse --short "$AVANT")   version demandee : $(git rev-parse --short "$APRES")"
echo "hauteur $H0, $VALIDATEURS validateurs"
if [ "$AVANT" = "$APRES" ]; then
  avance 30 && fin "DEJA A JOUR - version $(git rev-parse --short "$AVANT"), la chaine avance" 0
  fin "DEJA A JOUR - mais la chaine n'avance pas : journalctl -u regam-validator -n 50" 1
fi
git merge-base --is-ancestor "$AVANT" "$APRES" || fin "ECHEC - la version demandee n'est pas une suite de la version installee" 1
if [ "${REGAM_FORCER:-0}" != 1 ]; then
  [ "$H0" -gt 0 ] || fin "ECHEC - le validateur ne repond pas ; rien n'a ete change (REGAM_FORCER=1 pour reparer)" 1
  avance 30 || fin "ECHEC - la chaine n'avance pas : un autre validateur est peut-etre absent ; rien n'a ete change" 1
fi

echo "== 2/5 Nouvelle version"
git merge -q --ff-only "$APRES"
if ! VERSION="$(python3 -c 'import regam, regam.upgrades; print(regam.__version__)' 2>&1)"; then
  echo "$VERSION" | tail -5
  git reset -q --hard "$AVANT"
  fin "ECHEC - la nouvelle version ne se charge pas ; l'ancienne est restee en place, rien n'a ete relance" 1
fi
echo "code $(git rev-parse --short HEAD), version $VERSION"

revenir() {
  echo "== Retour a l'ancienne version"
  git reset -q --hard "$AVANT"
  if relancer && attendre_api && avance "$ATTENTE_BLOC"; then
    fin "ECHEC - $1 ; l'ancienne version $(git rev-parse --short "$AVANT") est revenue et suit la chaine" 1
  fi
  fin "ECHEC - $1 ; le retour a l'ancienne version n'a pas suffi : journalctl -u regam-validator -n 50" 2
}

echo "== 3/5 Relance"
relancer || revenir "le validateur ne redemarre pas"

echo "== 4/5 Relecture de la chaine (quelques minutes sur une longue chaine)"
attendre_api || revenir "le validateur ne rouvre pas son API"

echo "== 5/5 Verifications"
[ -z "$GENESE" ] || [ "$(etat genesis_hash)" = "$GENESE" ] || revenir "la genese a change"
avance "$ATTENTE_BLOC" || revenir "le validateur ne suit pas la chaine"
H1="$(hauteur)"
echo "hauteur $H0 -> $H1, $(etat validators) validateurs, $(etat peers) pairs, jetons actifs : $(etat tokens)"
fin "REUSSI - version $VERSION ($(git rev-parse --short HEAD)), le validateur suit la chaine" 0
