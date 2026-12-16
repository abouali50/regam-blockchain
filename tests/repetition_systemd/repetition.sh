#!/usr/bin/env bash
# Rehearsal of the multi-site trial on five machines that are NOT the mainnet servers:
# five Ubuntu 24.04 containers, each with systemd as its first process, its own address
# (172.30.0.11 to .15), its own users, its own nftables firewall, real systemd memory and
# CPU limits, and a stand-in mainnet validator run by systemd (mainnet_simule.py).
# The pilot (deploy/essai-multisite.sh) runs unchanged on this computer; only `ssh` is
# replaced by `docker exec` (ssh_docker.sh).
#
#   bash tests/repetition_systemd/repetition.sh preparer <image>   five machines
#   bash tests/repetition_systemd/repetition.sh releve <commit>     the read-only survey
#   bash tests/repetition_systemd/repetition.sh essai <commit>      the trial, full profile
#   bash tests/repetition_systemd/repetition.sh verifier            nothing left of the trial
#   bash tests/repetition_systemd/repetition.sh arreter             the machines removed
#
# <image>: Ubuntu 24.04 with systemd, git, nftables, iproute2, python3 and cryptography.
# Auteur : Aziz Mernissi
set -euo pipefail
ICI="$(cd "$(dirname "$0")" && pwd)"
RACINE="$(cd "$ICI/../.." && pwd)"
TRAVAIL="${REPETITION_DOSSIER:-$HOME/.regam/repetition-systemd}"
MACHINES="11 12 13 14 15"

preparer() {
  local image="$1" n
  mkdir -p "$TRAVAIL"
  rm -rf "$TRAVAIL/depot" && git clone -q --mirror "$RACINE" "$TRAVAIL/depot"
  docker network create --subnet 172.30.0.0/24 essai >/dev/null 2>&1 || true
  for n in $MACHINES; do
    docker rm -f "essai-$n" >/dev/null 2>&1 || true
    docker run -d --name "essai-$n" --hostname "srv$((n - 10))" --network essai --ip "172.30.0.$n" \
      --privileged --cgroupns=host -v /sys/fs/cgroup:/sys/fs/cgroup:rw --tmpfs /run --tmpfs /run/lock --tmpfs /tmp \
      -v "$TRAVAIL/depot:/depot:ro" -v "$ICI/mainnet_simule.py:/usr/local/sbin/mainnet_simule.py:ro" \
      "$image" /lib/systemd/systemd >/dev/null
    # each machine its own identity (an image copied five times has one machine-id: the
    # trial rightly refuses two lines that name the same machine)
    docker exec "essai-$n" sh -c 'cat /proc/sys/kernel/random/uuid | tr -d "-" > /etc/machine-id'
  done
  sleep 8
  for n in $MACHINES; do
    docker exec -i "essai-$n" bash -s <<'EOM'
set -e
for u in nginx redis-server; do systemctl disable --now "$u" >/dev/null 2>&1 || true; done
systemctl reset-failed
mkdir -p /opt/regam && cd /opt/regam && git init -q && git -c user.name=simule -c user.email=s@s commit -q --allow-empty -m mainnet
cat > /etc/systemd/system/regam-validator.service <<'EOU'
[Unit]
Description=Validateur du mainnet SIMULE (repetition de l'essai multisite)
[Service]
ExecStart=/usr/local/bin/python3 /usr/local/sbin/mainnet_simule.py
Restart=always
[Install]
WantedBy=multi-user.target
EOU
systemctl daemon-reload
systemctl enable --now regam-validator >/dev/null 2>&1
EOM
  done
  sleep 2
  for n in $MACHINES; do
    printf 'essai-%s (%s) : systemd %s, mainnet simule %s\n' "$n" "$(docker exec "essai-$n" hostname)" \
      "$(docker exec "essai-$n" systemctl is-system-running || true)" \
      "$(docker exec "essai-$n" systemctl is-active regam-validator || true)"
  done
  { echo "# cinq machines de la repetition (pas le mainnet)"; for n in $MACHINES; do echo "srv$((n - 10)) root@172.30.0.$n"; done; } \
    > "$TRAVAIL/serveurs.txt"
}

essai() {
  local commit="$1"
  git --git-dir="$TRAVAIL/depot" fetch -q --prune        # the copy the machines clone, up to date
  # the tool of that commit, taken from the repository (the repository may be private)
  git -C "$RACINE" show "$commit:deploy/essai_multisite.py" > "$TRAVAIL/outil-$commit.py"
  REGAM_SERVEURS="$TRAVAIL/serveurs.txt" REGAM_SSH="bash $ICI/ssh_docker.sh" REGAM_DEPOT=/depot \
    REGAM_ESSAI_DOSSIER="$TRAVAIL/ordinateur" REGAM_ESSAI_OUTIL="$commit" REGAM_ESSAI_OUTIL_FICHIER="$TRAVAIL/outil-$commit.py" \
    bash "$RACINE/deploy/essai-multisite.sh" "${COMMANDE:-essai}" ${COMMANDE:+} $([ "${COMMANDE:-essai}" = essai ] && echo "$commit")
}

verifier() {
  local n
  for n in $MACHINES; do
    docker exec "essai-$n" bash -c '
      echo "== $(hostname)"
      for p in /opt/regam-essai /var/lib/regam-essai /var/lib/regam-essai.inventaire.json /run/regam-essai.verrou \
               /etc/systemd/system/regam-essai.service /etc/systemd/system/regam-essai-gardien.service; do
        [ -e "$p" ] && echo "RESTE : $p"; done
      id regam-essai >/dev/null 2>&1 && echo "RESTE : utilisateur regam-essai"
      nft list table inet regam_essai >/dev/null 2>&1 && echo "RESTE : table nftables regam_essai"
      systemctl list-units --all --no-legend "regam-essai*" | grep . && echo "RESTE : services"
      pgrep -af "[e]ssai_multisite" && echo "RESTE : processus"
      echo "mainnet simule : $(systemctl is-active regam-validator)"' || true
  done
}

arreter() {
  local n
  for n in $MACHINES; do docker rm -f "essai-$n" >/dev/null 2>&1 || true; done
}

case "${1:-}" in
  preparer) preparer "${2:?image}" ;;
  essai) essai "${2:?commit}" ;;
  releve) COMMANDE=releve essai "${2:?commit}" ;;
  verifier) verifier ;;
  arreter) arreter ;;
  *) echo "commandes : preparer <image>, releve <commit>, essai <commit>, verifier, arreter" >&2; exit 1 ;;
esac
