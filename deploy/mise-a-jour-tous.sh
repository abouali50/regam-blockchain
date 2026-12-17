#!/usr/bin/env bash
# REGAM Blockchain - met a jour tous les validateurs depuis un ordinateur, un par un.
#
#   bash deploy/mise-a-jour-tous.sh            derniere version de la branche main
#   bash deploy/mise-a-jour-tous.sh <commit>   une version precise (identifiant complet,
#                                              40 caracteres)
#
# La liste des serveurs est dans ~/.regam/serveurs.txt, une ligne par serveur :
#
#   paris    root@203.0.113.10
#   ovh      ubuntu@203.0.113.20
#
# (cree au premier lancement, a remplir). L'ordinateur doit pouvoir s'y connecter par
# cle SSH, sans mot de passe tape. Le meme commit est installe partout. Pour chaque
# serveur, quatre etapes separees, chacune verifiee :
#   1. git fetch dans /opt/regam ;
#   2. le commit existe bien sur ce serveur (git cat-file) ;
#   3. le script mise-a-jour.sh DE CE COMMIT est extrait dans un fichier temporaire, non
#      vide, puis lance ; il doit finir par « RESULTAT : REUSSI » ou « RESULTAT : DEJA A
#      JOUR » ET avec le code 0 (voir mise-a-jour.sh : quorum avant l'arret, version
#      chargee, reference, votes sur de nouveaux blocs, passerelle et mineur) ;
#   4. le code en place sur le serveur est bien ce commit.
# Au premier ecart, tout s'arrete : les serveurs suivants ne sont pas touches, et le
# succes general n'est jamais annonce.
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
if ! [[ "$COMMIT" =~ ^[0-9a-f]{40}$ ]]; then
  echo "version invalide : $COMMIT (attendu : l'identifiant complet du commit, 40 caracteres de 0 a 9 et a a f)" >&2
  exit 1
fi
echo "Version a installer : $COMMIT"
echo "Serveurs, dans l'ordre :"; echo "$SERVEURS" | sed 's/^/  /'
echo

JOURNAL="$(mktemp)"
trap 'rm -f "$JOURNAL"' EXIT
# Sur le serveur : root, ou sudo sans mot de passe tape.
PREFIXE="cd $CODE_DISTANT && S=\$([ \"\$(id -u)\" = 0 ] || echo 'sudo -n')"

arret() {
  echo
  echo "ARRET : $NOM - $1"
  echo "Les serveurs suivants n'ont pas ete touches. Aucun succes general n'est annonce."
  exit 1
}

N=0; TOTAL="$(echo "$SERVEURS" | wc -l | tr -d ' ')"
while read -r NOM CIBLE; do
  N=$((N + 1))
  echo "=================== $N/$TOTAL  $NOM  ($CIBLE)"

  echo "-- etape 1/4 : recuperation des versions (git fetch)"
  $SSH "$CIBLE" "$PREFIXE && \$S git fetch -q origin" < /dev/null \
    || arret "git fetch a echoue (connexion, droits ou depot) ; rien n'a ete change sur ce serveur"

  echo "-- etape 2/4 : la version $COMMIT existe sur ce serveur"
  $SSH "$CIBLE" "$PREFIXE && \$S git cat-file -e $COMMIT^{commit}" < /dev/null \
    || arret "la version $COMMIT est indisponible sur ce serveur (git cat-file) ; rien n'a ete change"

  echo "-- etape 3/4 : mise a jour (le script de cette version, lu dans git)"
  # Le script est extrait dans un fichier temporaire, verifie non vide, puis lance : une
  # extraction ratee ne peut plus passer pour un succes (code 93).
  DISTANT="$PREFIXE && T=\$(mktemp) && { \$S git show $COMMIT:deploy/mise-a-jour.sh > \$T && [ -s \$T ] || { rm -f \$T; exit 93; }; } && \$S bash \$T $COMMIT; c=\$?; rm -f \$T; exit \$c"
  set +e
  $SSH "$CIBLE" "$DISTANT" < /dev/null 2>&1 | tee "$JOURNAL"
  CODE_RETOUR="${PIPESTATUS[0]}"
  set -e
  RESULTAT="$(grep '^RESULTAT : ' "$JOURNAL" | tail -n 1 || true)"
  [ "$CODE_RETOUR" != 93 ] || arret "le script de la version $COMMIT n'a pas pu etre extrait sur ce serveur ; rien n'a ete lance"
  [ "$CODE_RETOUR" = 0 ] || arret "la mise a jour a fini avec le code $CODE_RETOUR (${RESULTAT:-aucune ligne RESULTAT})"
  case "$RESULTAT" in
    "RESULTAT : REUSSI"*|"RESULTAT : DEJA A JOUR"*) ;;
    *) arret "code 0, mais pas de ligne « RESULTAT : REUSSI » ni « RESULTAT : DEJA A JOUR » (${RESULTAT:-aucune ligne RESULTAT})" ;;
  esac

  echo "-- etape 4/4 : le code en place est bien la version demandee"
  EN_PLACE="$($SSH "$CIBLE" "$PREFIXE && \$S git rev-parse HEAD" < /dev/null)" \
    || arret "impossible de lire la version en place apres la mise a jour"
  [ "$EN_PLACE" = "$COMMIT" ] || arret "le code en place est $EN_PLACE, pas $COMMIT"
  echo "$NOM : $RESULTAT ; code en place $COMMIT"
  echo
done <<< "$SERVEURS"
echo "TOUS LES SERVEURS SONT A JOUR ($TOTAL sur $TOTAL), version $COMMIT"
