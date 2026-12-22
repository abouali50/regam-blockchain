#!/usr/bin/env bash
# REGAM Blockchain - un validateur par serveur, avec des cles creees sur ce serveur.
#
# Version 0.9. Chaque serveur validateur cree lui-meme sa cle : elle ne quitte
# jamais la machine. Seule une "candidature" publique (cle publique, identite
# reseau, adresse, le tout signe) est envoyee au coordinateur, qui cree la genese.
#
#   1) Sur chaque serveur validateur :
#        bash deploy/validator.sh candidature [adresse IP publique] [nom]
#      -> affiche une ligne "regam-candidat:..." a envoyer au coordinateur.
#
#   2) Chez le coordinateur (un ordinateur, de preference hors ligne pour les fonds) :
#        python3 -m regam init --dir mainnet --candidatures candidatures.txt
#      -> affiche la commande de l'etape 3, avec l'invitation.
#
#   3) Sur chaque serveur validateur :
#        bash deploy/validator.sh demarrer <invitation>
#      -> installe le service regam-validator et le demarre.
#
#   Entrer plus tard dans un reseau deja lance (apres "candidature") :
#        bash deploy/validator.sh rejoindre <invitation|URL>
#      -> le noeud suit la chaine ; il entre au comite apres un depot (regam stake)
#         et le ticket de minage qu'il envoie lui-meme, a la fin de l'epoque.
#
#   Partager sans recopier (les cles post-quantiques font des lignes tres longues) :
#        bash deploy/validator.sh partager            sert la candidature sur le port P2P
#        bash deploy/validator.sh partager <fichier>  sert un autre fichier (l'invitation)
#      L'autre machine utilise l'adresse http://IP:26600 a la place de la ligne :
#      dans candidatures.txt, ou apres "demarrer".
#
#   Sans argument : met a jour un validateur deja installe (apres "git pull").
#   En deux temps, comme le fait deploy/mise-a-jour.sh : « preparer » fait tout ce qui
#   precede la relance (dependances, utilisateur, unite systemd, rechargement de systemd)
#   sans arreter le validateur ; « relancer » ne fait que le redemarrer et verifier qu'il
#   tourne. Le quorum se verifie entre les deux, au plus pres de l'arret.
#
#   REGAM_P2P_PORT=26600 REGAM_RPC_PORT=26601   ports (defaut ci-contre)
#   REGAM_VALIDATOR_DATA=/var/lib/regam-validator  dossier du validateur
set -euo pipefail

CODE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DATA_DIR="${REGAM_VALIDATOR_DATA:-/var/lib/regam-validator}"
P2P_PORT="${REGAM_P2P_PORT:-26600}"
RPC_PORT="${REGAM_RPC_PORT:-26601}"
RUN_USER=regam
UNIT=/etc/systemd/system/regam-validator.service
ACTION="${1:-}"

step() { printf '\n== %s\n' "$*"; }
die()  { printf '\nERREUR : %s\n' "$*" >&2; exit 1; }
regam() { (cd "$CODE_DIR" && python3 -m regam "$@"); }
height() { regam status --rpc "http://127.0.0.1:$RPC_PORT" 2>/dev/null | sed -n 's/^hauteur \([0-9]*\).*/\1/p'; }

[ "$(id -u)" = 0 ] || die "lance ce script en root"
command -v systemctl >/dev/null || die "systemd est requis"
command -v python3 >/dev/null || die "python3 est absent"
python3 -c 'import sys; sys.exit(sys.version_info < (3, 10))' \
  || die "Python 3.10 ou plus recent est requis (trouve : $(python3 -V 2>&1))"
case "$CODE_DIR" in /root/*|/home/*) die "place le code hors de /root et /home (par exemple /opt/regam)";; esac

prepare() {
  # REGAM est post-quantique : ML-DSA et ML-KEM demandent cryptography 48 ou plus,
  # plus recent que le paquet du systeme ; pip l'installe avec sa propre OpenSSL.
  local CHECK='from cryptography.hazmat.primitives.asymmetric import mldsa, mlkem; mldsa.MLDSA65PrivateKey.generate(); mlkem.MLKEM768PrivateKey.generate()'
  if ! python3 -c "$CHECK" 2>/dev/null; then
    if ! python3 -m pip --version >/dev/null 2>&1; then
      if command -v apt-get >/dev/null; then
        export DEBIAN_FRONTEND=noninteractive
        apt-get update -qq
        apt-get install -y -qq python3-pip
      elif command -v dnf >/dev/null; then
        dnf install -y -q python3-pip
      else
        die "installe pip pour python3 puis relance"
      fi
    fi
    python3 -m pip install -q --upgrade --ignore-installed --break-system-packages 'cryptography>=48' \
      || python3 -m pip install -q --upgrade 'cryptography>=48' \
      || die "impossible d'installer cryptography 48 ou plus"
    python3 -c "$CHECK" || die "cryptography est installe mais ML-DSA / ML-KEM restent indisponibles"
  fi
  python3 -c 'import cryptography; print("cryptography", cryptography.__version__, "- post-quantique ok")'
  id "$RUN_USER" >/dev/null 2>&1 \
    || useradd --system --no-create-home --home-dir "$DATA_DIR" --shell /usr/sbin/nologin "$RUN_USER"
}

open_port() {
  if command -v ufw >/dev/null && grep -q "Status: active" <<< "$(ufw status 2>/dev/null)"; then
    ufw allow "$P2P_PORT/tcp" >/dev/null && echo "pare-feu ufw : port $P2P_PORT ouvert"
  elif command -v firewall-cmd >/dev/null && firewall-cmd --state >/dev/null 2>&1; then
    firewall-cmd -q --permanent --add-port="$P2P_PORT/tcp" && firewall-cmd -q --reload
    echo "pare-feu firewalld : port $P2P_PORT ouvert"
  else
    echo "aucun pare-feu actif detecte : verifie chez l'hebergeur que le port $P2P_PORT/tcp est ouvert"
  fi
}

install_unit() {     # tout sauf l'arret : le validateur qui tourne n'est pas touche
  sed -e "s#@CODE_DIR@#$CODE_DIR#g" -e "s#@DATA_DIR@#$DATA_DIR#g" \
      "$CODE_DIR/deploy/regam-validator.service" > "$UNIT"
  cat > /usr/local/bin/regam <<WRAP
#!/bin/sh
# Raccourci : "regam status", "regam balance RG...", "regam stake ..."
export REGAM_RPC="\${REGAM_RPC:-http://127.0.0.1:$RPC_PORT}"
cd "$CODE_DIR" && exec python3 -m regam "\$@"
WRAP
  chmod 755 /usr/local/bin/regam
  chown -R "$RUN_USER:$RUN_USER" "$DATA_DIR"
  chmod 700 "$DATA_DIR"
  systemctl daemon-reload
  systemctl enable -q regam-validator
}

install_service() {
  install_unit
  systemctl restart regam-validator
}

case "$ACTION" in
  candidature)
    HOST="${2:-$( (ip -4 route get 1.1.1.1 2>/dev/null || true) | sed -n 's/.* src \([0-9.]*\).*/\1/p' | head -1)}"
    NAME="${3:-$(hostname -s 2>/dev/null || echo validateur)}"
    [ -n "$HOST" ] || die "adresse IP publique introuvable : bash deploy/validator.sh candidature <IP>"
    step "1/2 Preparation"
    prepare
    echo "ok"
    step "2/2 Cles du validateur (creees ici, elles ne quittent pas ce serveur)"
    regam candidate --home "$DATA_DIR" --host "$HOST" --name "$NAME" \
      --p2p-port "$P2P_PORT" --rpc-port "$RPC_PORT"
    chown -R "$RUN_USER:$RUN_USER" "$DATA_DIR"
    chmod 700 "$DATA_DIR"
    echo
    echo "La candidature est longue (cles post-quantiques). Pour la donner au coordinateur"
    echo "sans la recopier : bash deploy/validator.sh partager"
    ;;
  partager)
    # Serves the public candidature (or, with a file, an invitation) on the P2P port
    # until Ctrl+C: the other machine reads it with the address printed below.
    FILE="${2:-$DATA_DIR/candidature.txt}"
    [ -e "$FILE" ] || die "rien a partager : $FILE est absent"
    systemctl is-active --quiet regam-validator && die "le validateur tourne deja sur le port $P2P_PORT"
    open_port
    regam share --file "$FILE" --port "$P2P_PORT" \
      --host "$( (ip -4 route get 1.1.1.1 2>/dev/null || true) | sed -n 's/.* src \([0-9.]*\).*/\1/p' | head -1)"
    ;;
  demarrer|rejoindre)
    TOKEN="${2:-}"
    [ -n "$TOKEN" ] || die "colle l'invitation : bash deploy/validator.sh $ACTION <invitation>"
    [ -e "$DATA_DIR/key.json" ] || die "pas de cle ici : commence par 'bash deploy/validator.sh candidature'"
    step "1/3 Genese et pairs"
    if [ "$ACTION" = rejoindre ]; then
      regam join --home "$DATA_DIR" --token "$TOKEN" --late
    else
      regam join --home "$DATA_DIR" --token "$TOKEN"
    fi
    step "2/3 Pare-feu"
    open_port
    step "3/3 Service regam-validator"
    install_service
    sleep 3
    systemctl is-active --quiet regam-validator || die "le service ne demarre pas : journalctl -u regam-validator -n 50"
    echo "validateur demarre. Suivre : journalctl -u regam-validator -f"
    if [ "$ACTION" = rejoindre ]; then
      echo "Le noeud rattrape la chaine. Prochaine etape : recevoir des REGAM, puis"
      echo "  regam stake --key $DATA_DIR/key.json --amount <montant>"
    else
      echo "La chaine avance quand plus des deux tiers des voix sont en ligne."
    fi
    H="$(height)"; echo "hauteur actuelle : ${H:-0}"
    ;;
  "")
    [ -e "$DATA_DIR/genesis.json" ] || die "aucun validateur installe ici (voir l'aide en tete de ce script)"
    step "Mise a jour du validateur"
    prepare
    install_service
    sleep 3
    systemctl is-active --quiet regam-validator || die "le service ne redemarre pas : journalctl -u regam-validator -n 50"
    echo "validateur relance, hauteur ${H:-$(height)}"
    ;;
  preparer)
    [ -e "$DATA_DIR/genesis.json" ] || die "aucun validateur installe ici (voir l'aide en tete de ce script)"
    step "Preparation de la relance (le validateur continue de tourner)"
    prepare
    install_unit
    echo "pret a relancer"
    ;;
  relancer)
    [ -e "$DATA_DIR/genesis.json" ] || die "aucun validateur installe ici (voir l'aide en tete de ce script)"
    systemctl restart regam-validator
    sleep 3
    systemctl is-active --quiet regam-validator || die "le service ne redemarre pas : journalctl -u regam-validator -n 50"
    echo "validateur relance"
    ;;
  *)
    die "action inconnue '$ACTION' : candidature, partager, demarrer, rejoindre, preparer, relancer, ou rien pour mettre a jour"
    ;;
esac
