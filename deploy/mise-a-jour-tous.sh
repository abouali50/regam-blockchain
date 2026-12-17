#!/usr/bin/env bash
# REGAM Blockchain - met a jour tous les validateurs depuis un ordinateur, un par un.
#
#   bash deploy/mise-a-jour-tous.sh            derniere version de la branche main
#   bash deploy/mise-a-jour-tous.sh <commit>   une version precise
#
# La liste des serveurs est dans ~/.regam/serveurs.txt, une ligne par serveur :
#
#   paris    root@203.0.113.10
#   ovh      ubuntu@203.0.113.20
#
# (cree au premier lancement, a remplir). L'ordinateur doit pouvoir s'y connecter par
# cle SSH, sans mot de passe tape. Le meme commit est installe partout. Chaque serveur
# doit avoir fini, suivre la chaine et voter de nouveau avant que le suivant commence (voir
# mise-a-jour.sh : quorum avant l'arret, version chargee, reference, votes recents) ; au
# premier echec ou arret, tout s'arrete : les serveurs suivants ne sont pas touches.
# Auteur : Aziz Mernissi
set -euo pipefail

DEPOT="${REGAM_DEPOT:-https://github.com/abouali50/regam-blockchain}"
LISTE="${REGAM_SERVEURS:-$HOME/.regam/serveurs.txt}"
CODE_DISTANT="${REGAM_CODE_DISTANT:-/opt/regam}"
SSH="${REGAM_SSH:-ssh -o BatchMode=yes -o ConnectTimeout=15 -o ServerAliveInterval=30}"

if [ ! -f "$LISTE" ]; then
  mkdir -p "$(dirname "$LISTE")"
  printf '# Un serveur par ligne : nom, puis utilisateur@adresse\n# paris  root@adresse-du-serveur\n' > "$LISTE"
  chmod 600 "$LISTE"
  echo "La liste des serveurs n'existait pas. Elle vient d'etre creee, vide :"
  echo "  $LISTE"
  echo "Ajoute une ligne par serveur, puis relance cette commande."
  exit 1
fi
SERVEURS="$(grep -v '^[[:space:]]*#' "$LISTE" | awk 'NF >= 2 {print $1 " " $2}')"
[ -n "$SERVEURS" ] || { echo "aucun serveur dans $LISTE" >&2; exit 1; }

COMMIT="${1:-}"
if [ -z "$COMMIT" ]; then
  COMMIT="$(git ls-remote "$DEPOT" refs/heads/main | cut -f1)"
  [ -n "$COMMIT" ] || { echo "impossible de lire la derniere version sur $DEPOT" >&2; exit 1; }
fi
case "$COMMIT" in *[!0-9a-f]*|"") echo "version invalide : $COMMIT (attendu : un identifiant de commit)" >&2; exit 1 ;; esac
echo "Version a installer : $COMMIT"
echo "Serveurs, dans l'ordre :"; echo "$SERVEURS" | sed 's/^/  /'
echo

N=0; TOTAL="$(echo "$SERVEURS" | wc -l | tr -d ' ')"
while read -r NOM CIBLE; do
  N=$((N + 1))
  echo "=================== $N/$TOTAL  $NOM  ($CIBLE)"
  # the script of the version being installed runs, read straight from git on the server
  DISTANT="cd $CODE_DISTANT && S=\$([ \"\$(id -u)\" = 0 ] || echo 'sudo -n') && \$S git fetch -q origin && \$S git show $COMMIT:deploy/mise-a-jour.sh | \$S bash -s -- $COMMIT"
  if ! $SSH "$CIBLE" "$DISTANT" < /dev/null; then
    echo
    echo "ARRET : $NOM n'a pas ete mis a jour correctement. Les serveurs suivants n'ont pas ete touches."
    exit 1
  fi
  echo
done <<< "$SERVEURS"
echo "TOUS LES SERVEURS SONT A JOUR ($TOTAL sur $TOTAL), version $COMMIT"
