#!/usr/bin/env bash
# REGAM Blockchain - mises a jour de securite d'Ubuntu sur un serveur validateur.
#
#   bash deploy/mise-a-jour-systeme.sh
#
# Un serveur a la fois : la chaine continue tant que les trois autres validateurs
# tournent. Installe les mises a jour de securite (pas de changement de version
# d'Ubuntu), redemarre le validateur, verifie qu'il suit la chaine, et dit si un
# redemarrage du serveur est necessaire.
# Auteur : Aziz Mernissi
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "lance ce script en root" >&2; exit 1; }

height() { python3 -c "import json,urllib.request; print(json.load(urllib.request.urlopen('http://127.0.0.1:26601/status', timeout=5))['height'])" 2>/dev/null || echo 0; }

echo "== 1/3 Mises a jour de securite"
export DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=l
apt-get update -q
apt-get -y -q -o Dpkg::Options::=--force-confold upgrade

echo "== 2/3 Validateur"
for s in regam-validator regam-public; do
  systemctl is-enabled --quiet "$s" 2>/dev/null && systemctl restart "$s" && echo "$s redemarre"
done
# at start-up the node re-verifies the whole chain from its disk before it opens its
# API again: a few minutes on a long chain
echo "le validateur relit la chaine, quelques minutes..."
H1=0; for _ in $(seq 1 120); do H1="$(height)"; [ "$H1" -gt 0 ] && break; sleep 5; done
sleep 20; H2="$(height)"
if [ "$H2" -gt "$H1" ]; then
  echo "le validateur suit la chaine (hauteur $H1 -> $H2)"
else
  echo "ATTENTION : la hauteur n'avance pas ($H1 -> $H2) : journalctl -u regam-validator -n 50" >&2
fi

echo "== 3/3 Redemarrage du serveur"
if [ -f /var/run/reboot-required ]; then
  echo "Un redemarrage est necessaire (nouveau noyau). Quand tu es pret : reboot"
  echo "Le validateur repart tout seul au demarrage."
else
  echo "Pas besoin de redemarrer."
fi
