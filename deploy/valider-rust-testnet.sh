#!/usr/bin/env bash
# REGAM Blockchain - un validateur RUST (rust/regam-noeud) sur le testnet RSVM de ce serveur.
# Troisieme temps de l'etape 5c et etape 6 (le service) de la v1 en Rust (rust/README.md). JAMAIS LE MAINNET.
#
#   cd /opt/regam-rsvm && git pull --ff-only origin main && bash deploy/valider-rust-testnet.sh
#       prepare et lance l'essai : une cle d'essai, son depot pris sur le fonds d'essai du
#       testnet, puis le noeud Rust, qui rattrape la chaine, mine son ticket, entre au comite
#       a l'epoque suivante, propose et vote avec les validateurs Python
#   bash deploy/valider-rust-testnet.sh service
#       etape 6 : le meme validateur Rust comme service systemd (rsvm-rust), sans limite de
#       duree : il repart seul apres une panne ou un redemarrage du serveur. Prepare ce qui
#       manque (compilation, cle, depot) ; un essai lance a la main sur le meme dossier est
#       arrete et le service prend le relais. Relancee apres « git pull », la commande met le
#       service a jour (le noeud recompile, puis redemarre). Journal : journalctl -u rsvm-rust
#   bash deploy/valider-rust-testnet.sh etat
#       ou en est l'essai : siege, blocs proposes, votes, double vote, reponses de l'API
#   bash deploy/valider-rust-testnet.sh arreter
#       arrete le noeud Rust, et retire le service s'il y en a un (son depot et son fichier
#       de signature restent)
#   bash deploy/valider-rust-testnet.sh retirer
#       arrete le noeud Rust ; une fois le siege quitte (au debut de l'epoque suivante),
#       la meme commande retire son depot (rendu apres le delai de retrait)
#
# Ce que le script touche : son dossier (/var/lib/regam-rsvm-rust), le compilateur et le
# programme compile (/opt/regam-rust), son journal (/var/log/regam-validateur-rust.log), et
# deux ou trois transactions sur le testnet (un envoi, un depot, puis les tickets que le
# noeud mine). Les validateurs Python du testnet ne sont ni arretes ni modifies : pour eux,
# c'est un pair de plus, puis un cinquieme membre du comite. Ils gardent a eux quatre plus
# des deux tiers des voix : la chaine d'essai n'attend jamais le noeud Rust.
#
# Le noeud Rust refuse de lui-meme le mainnet, tout reseau qui porte son numero, et tout
# pair qui n'est pas sur cette machine. Le script refuse en plus le dossier et le code du
# mainnet. Une cle, un seul programme a la fois : il refuse de lancer un second noeud.
#
# Reglages (devant « bash ») :
#   REGAM_DUREE=10800      duree de l'essai en secondes (defaut : trois heures, soit le temps
#                          d'entrer au comite a la fin de l'epoque et d'y sieger deux epoques)
#   REGAM_DEPOT=10000      le depot, en RGC d'essai (defaut : celui d'un validateur du testnet)
#   REGAM_MESURE=1         noter ou passent ses votes (etape 6) : le noeud ecrit une ligne par
#                          bloc dans mesure.tsv, dans son dossier, et « etat » en donne le
#                          resume (deploy/lire-mesure-rust.py). Ne change rien a ce qu'il fait
#   REGAM_VALIDATEUR_RUST=/var/lib/regam-rsvm-rust   le dossier de l'essai : un autre dossier
#                          donne une autre cle et un autre journal, /var/log/regam-validateur-
#                          <nom du dossier>.log (a redonner devant chaque commande)
#   REGAM_VALIDATEUR_LOG=...   le journal, s'il doit etre ailleurs (pas pour le service :
#                          son journal est celui de systemd)
# Un seul service rsvm-rust par serveur, donc un seul dossier a la fois en service.
#
# Pour les essais du depot seulement : REGAM_SYSTEMCTL, REGAM_JOURNALCTL, REGAM_UNIT_DIR.
#
# Auteur : Aziz Mernissi
set -euo pipefail

ACTION="${1:-lancer}"
CODE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DATA_DIR="${RSVM_DATA:-/var/lib/regam-rsvm}"
HOME_RUST="${REGAM_VALIDATEUR_RUST:-/var/lib/regam-rsvm-rust}"
TOOL="${REGAM_RUST_DIR:-/opt/regam-rust}"
# Un autre dossier d'essai a son journal a lui : « etat » n'y lit que ses propres lancements.
if [ "$HOME_RUST" = /var/lib/regam-rsvm-rust ]; then LOG_DEFAUT=/var/log/regam-validateur-rust.log
else LOG_DEFAUT="/var/log/regam-validateur-$(basename "$HOME_RUST").log"; fi
LOG="${REGAM_VALIDATEUR_LOG:-$LOG_DEFAUT}"
DUREE="${REGAM_DUREE:-10800}"
DEPOT="${REGAM_DEPOT:-10000}"
MESURE="$HOME_RUST/mesure.tsv"
RUN_USER=regam
NOEUD="$TOOL/target-validateur/release/regam-noeud"
# Le service : un seul par serveur. Son programme est une copie a lui, remplacee d'un seul
# coup a chaque mise a jour, jamais reecrite pendant qu'il tourne.
SERVICE=rsvm-rust
SYSTEMCTL="${REGAM_SYSTEMCTL:-systemctl}"
JOURNALCTL="${REGAM_JOURNALCTL:-journalctl}"
UNIT="${REGAM_UNIT_DIR:-/etc/systemd/system}/$SERVICE.service"
SERVICE_BIN="$TOOL/regam-noeud-service"

step() { printf '\n== %s\n' "$*"; }
die()  { printf '\nERREUR : %s\n' "$*" >&2; exit 1; }
regam() { (cd "$CODE_DIR" && python3 -m regam "$@"); }

case "$ACTION" in lancer|service|etat|arreter|retirer) ;; *) die "action inconnue : $ACTION (lancer, service, etat, arreter, retirer)";; esac
# Hors d'un serveur (les essais du depot) : RSVM_SANS_ROOT=1 fait tout tourner sous le compte courant.
if [ "${RSVM_SANS_ROOT:-0}" != 1 ]; then
  [ "$(id -u)" = 0 ] || die "lance ce script en root"
else
  RUN_USER="$(id -un)"
fi
command -v python3 >/dev/null || die "python3 est absent"
[ "$CODE_DIR" != /opt/regam ] || die "ce script ne doit pas tourner depuis le code du mainnet (/opt/regam) : le testnet RSVM a le sien, /opt/regam-rsvm"
case "$DATA_DIR" in /var/lib/regam|/var/lib/regam/*|/var/lib/regam-validator|/var/lib/regam-validator/*|/var/lib/regam-public|/var/lib/regam-public/*)
  die "ce dossier est celui du mainnet : un validateur Rust ne s'essaie que sur le testnet RSVM";; esac
case "$HOME_RUST" in /var/lib/regam|/var/lib/regam/*|/var/lib/regam-validator|/var/lib/regam-validator/*|"$DATA_DIR"|"$DATA_DIR"/*)
  die "le dossier du validateur Rust doit etre a lui seul, hors des dossiers des autres noeuds";; esac
[ -f "$DATA_DIR/genesis.json" ] || die "aucun testnet RSVM dans $DATA_DIR : lance d'abord deploy/testnet-rsvm.sh"
[ -d "$CODE_DIR/rust/regam-noeud" ] || die "ce code n'a pas le noeud Rust : dans $CODE_DIR, lance 'git pull --ff-only origin main' puis relance"
# Le numero du reseau est dans chaque signature : celui d'un reseau reel est refuse ici,
# avant toute cle et toute transaction (le noeud Rust le refuse aussi, de son cote).
(cd "$CODE_DIR" && python3 -c "
import json, sys
from regam.upgrades import reserved_number
sys.exit(1 if reserved_number(json.load(open(sys.argv[1]))['params']['chain_id']) else 0)" "$DATA_DIR/genesis.json") \
  || die "cette chaine d'essai porte le numero d'un reseau reel : rien n'y sera signe. Recree le testnet (RSVM_RESET=1 bash deploy/testnet-rsvm.sh). Rien n'a ete modifie."

# Les noeuds Python du testnet : ou les appeler, et par quel noeud passent les transactions.
# Leurs fichiers sont seulement LUS.
eval "$(python3 -I - "$DATA_DIR" <<'PY'
import json, os, re, sys

pairs, tx, first = [], "", ""
homes = [name for name in os.listdir(sys.argv[1]) if re.fullmatch(r"node[0-9]+", name)]
for home in (os.path.join(sys.argv[1], name) for name in sorted(homes, key=lambda name: int(name[4:]))):
    try:
        cfg = json.load(open(os.path.join(home, "config.json")))
        key = json.load(open(os.path.join(home, "node_key.json")))["public_key"]
    except (OSError, ValueError, KeyError):
        continue
    if cfg.get("listen_host", "127.0.0.1") not in ("127.0.0.1", "0.0.0.0", "::", ""):
        continue
    pairs.append(f"127.0.0.1:{int(cfg['p2p_port'])}@{key}")
    first = first or home
    if cfg.get("rpc_allow_tx", True) and not tx:
        tx = f"http://127.0.0.1:{int(cfg['rpc_port'])}"
print("PAIRS=(" + " ".join(pairs) + ")")
print(f"TX_RPC={tx}")
print(f"FIRST_NODE={first}")
PY
)"
[ "${#PAIRS[@]}" -ge 1 ] || die "aucun noeud du testnet trouve dans $DATA_DIR"
[ -n "$TX_RPC" ] || die "aucun noeud du testnet n'accepte les transactions"

account() {   # un champ du compte du validateur Rust, lu sur un noeud Python
  python3 -I - "$TX_RPC" "$1" "$2" <<'PY'
import json, sys, urllib.request
try:
    with urllib.request.urlopen(f"{sys.argv[1]}/account/{sys.argv[2]}", timeout=10) as r:
        print(json.load(r)[sys.argv[3]])
except Exception:
    print("")
PY
}
units()   { (cd "$CODE_DIR" && python3 -c "import sys; from regam import UNIT; print(int(sys.argv[1]) * UNIT)" "$1"); }
manual_up() {   # le noeud Rust de cet essai, lance a la main, tourne-t-il ?
  [ -f "$HOME_RUST/pid" ] || return 1
  local pid; pid="$(cat "$HOME_RUST/pid")"
  [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null && tr '\0' ' ' < "/proc/$pid/cmdline" 2>/dev/null | grep -q "regam-noeud valide"
}
service_home() { sed -n 's/^# REGAM_VALIDATEUR_RUST=//p' "$UNIT" 2>/dev/null | head -n 1; }
is_service()   { [ -f "$UNIT" ] && [ "$(service_home)" = "$HOME_RUST" ]; }   # le service est-il celui de ce dossier ?
service_up()   { is_service && "$SYSTEMCTL" is-active --quiet "$SERVICE" 2>/dev/null; }
running()      { manual_up || service_up; }   # le noeud Rust de cet essai tourne-t-il, d'une facon ou de l'autre ?
# Ce que le noeud a ecrit. Comme service : ce que systemd en garde depuis son dernier depart
# (une panne et une relance par systemd font un nouveau depart) ; sinon, son journal.
log_text() {
  if is_service; then
    local id; id="$("$SYSTEMCTL" show -p InvocationID --value "$SERVICE" 2>/dev/null || true)"
    if [ -n "$id" ]; then "$JOURNALCTL" "_SYSTEMD_INVOCATION_ID=$id" -o cat --no-pager 2>/dev/null || true
    else "$JOURNALCTL" -u "$SERVICE" -o cat --no-pager -n 5000 2>/dev/null || true; fi
  else
    cat "$LOG" 2>/dev/null || true
  fi
}
stop_manual() {
  local pid; pid="$(cat "$HOME_RUST/pid")"
  kill "$pid" 2>/dev/null || true                # SIGTERM : il finit l'etape en cours et dit ou il s'arrete
  for _ in $(seq 1 20); do kill -0 "$pid" 2>/dev/null || break; sleep 0.5; done
  kill -9 "$pid" 2>/dev/null || true
  rm -f "$HOME_RUST/pid"
}
stop_node() {
  local done=0
  if manual_up; then stop_manual; echo "noeud Rust arrete"; done=1; fi
  rm -f "$HOME_RUST/pid"
  if is_service; then
    "$SYSTEMCTL" disable --now -q "$SERVICE" 2>/dev/null || "$SYSTEMCTL" stop "$SERVICE" 2>/dev/null || true
    rm -f "$UNIT"
    "$SYSTEMCTL" daemon-reload 2>/dev/null || true
    echo "service $SERVICE arrete et retire : il ne repart plus, meme au redemarrage du serveur"
    done=1
  fi
  [ "$done" = 1 ] || echo "le noeud Rust ne tournait pas"
}

# ------------------------------------------------------------------------ etat
etat() {
  [ -f "$HOME_RUST/key.json" ] || die "aucun essai prepare ici ($HOME_RUST) : lance d'abord le script sans rien derriere"
  local addr since api_rust api_python
  addr="$(python3 -I -c "import json,sys; print(json.load(open(sys.argv[1]))['address'])" "$HOME_RUST/key.json")"
  since="$(cat "$HOME_RUST/depuis" 2>/dev/null || echo 1)"
  step "Le noeud Rust"
  if service_up; then
    echo "en marche comme service $SERVICE : il repart seul apres une panne ou un redemarrage du serveur"
    echo "relances par systemd apres une panne : $("$SYSTEMCTL" show -p NRestarts --value "$SERVICE" 2>/dev/null || echo '?') (journal : journalctl -u $SERVICE)"
  elif is_service; then
    echo "ARRETE : le service $SERVICE est installe mais ne tourne pas (journal : journalctl -u $SERVICE)"
  elif manual_up; then echo "en marche (journal : $LOG)"
  else echo "ARRETE (journal : $LOG)"; fi
  log_text | grep -E "^(delais|numero|validateur|vote actif|ticket de minage|le fichier de signature|ALERTE|l'état de signature|ÉCHEC|RÉUSSI|arrêt demandé|pointe|vote_actif|finals|votes|tickets|ecartes|signatures)" | tail -n 14 || true
  step "Ce que les validateurs Python en disent (adresse $addr)"
  (cd "$CODE_DIR" && python3 - "$TX_RPC" "$addr" "$FIRST_NODE/chain.db" "$since" "$(units "$DEPOT")" <<'PY'
import json, sqlite3, sys, urllib.request
from regam import UNIT
from regam.block import Block, Commit
from regam.crypto import parse_address

rpc, text, db_path, since, deposit = sys.argv[1], sys.argv[2], sys.argv[3], int(sys.argv[4]), int(sys.argv[5])
me = parse_address(text)


def get(path):
    with urllib.request.urlopen(rpc + path, timeout=10) as r:
        return json.load(r)


acc, status = get(f"/account/{text}"), get("/status")
print(f"hauteur {status['height']}, époque {status['epoch']}, {status['validators']} validateurs")
print(f"siège au comité : {'OUI' if acc['in_committee'] else 'non'} ({acc['votes']} voix) ; "
      f"ticket de cette époque : {'oui' if acc['has_ticket'] else 'non'}")
# A double vote confiscates the deposit and jails the validator. Being put aside for a
# while is something else: what happens to a member that stops voting (300 blocks in a
# row), with no fine. It is expected once the trial has ended and the node is stopped.
leaving = sum(int(u["amount"]) for u in acc["unbonding"])
whole = int(acc["deposit"]) + leaving == deposit and not acc["jailed"]
print(f"dépôt : {int(acc['deposit']) / UNIT:g} RGC d'essai"
      + (f", et {leaving / UNIT:g} en cours de retrait" if leaving else "")
      + (" ; entier" if whole else f" ; ENTAMÉ (confisqué : {acc['jailed']})"))
if acc["exclusions"]:
    print(f"mises à l'écart pour absence : {acc['exclusions']} (sans amende ; attendu seulement quand le nœud Rust est arrêté "
          "et garde son siège)")
db = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
blocks = mine = signed = 0
proofs = []
for height, raw_block, raw_commit in db.execute(
        "SELECT height, block, commit_cert FROM blocks WHERE height >= ? ORDER BY height", (since,)):
    block, commit = Block.decode(raw_block), Commit.decode(raw_commit)
    blocks += 1
    mine += block.header.proposer == me
    signed += me in {v.validator for v in commit.votes}
    proofs += [height for e in block.evidence if e.vote_a.validator == me]
print(f"depuis le bloc {since} : {blocks} blocs, dont {mine} proposés par le nœud Rust et rendus finals "
      f"par les validateurs Python ; sa voix est dans {signed} certificats")
print("preuve de double vote contre lui : " + (f"OUI, aux blocs {proofs}" if proofs else "aucune"))
if proofs or not whole:
    print("VERDICT : ÉCHEC, voir les lignes ci-dessus")
    sys.exit(1)
if mine >= 3 and signed >= 3:
    print("VERDICT : le validateur Rust " + ("siège, propose et vote" if acc["in_committee"] else "a siégé, proposé et voté")
          + ", sans double vote")
else:
    print("VERDICT : pas encore (le siège s'obtient au début de l'époque qui suit le premier ticket ; relancer « etat » plus tard)")
PY
  ) || return 1
  api_rust="$(log_text | awk '/^api /{a=$2} END{print a}')"
  api_python="${TX_RPC#http://}"
  if running && [ -n "$api_rust" ] && log_text | grep -q "^vote actif"; then
    step "Les memes questions aux deux noeuds (deploy/comparer-api-rust.py)"
    local same=0
    python3 -I "$CODE_DIR/deploy/comparer-api-rust.py" "http://$api_python" "http://$api_rust" || same=$?
    if [ "$same" = 1 ]; then
      echo "ÉCHEC : le noeud Rust et le noeud Python ne repondent pas la meme chose"; return 1
    elif [ "$same" != 0 ]; then
      # la chaine a avance pendant chaque serie de questions : rien n'a ete compare, rien n'est faux
      echo "API : pas de comparaison cette fois (aucune serie de questions sur un bloc stable) ; relancer « etat »"
    fi
  fi
  if [ -s "$MESURE" ]; then
    step "Ou passent ses votes (deploy/lire-mesure-rust.py, fichier $MESURE)"
    python3 -I "$CODE_DIR/deploy/lire-mesure-rust.py" "$MESURE" || true
  fi
}

case "$ACTION" in
  etat)    etat; exit $?;;
  arreter) stop_node; echo "Son depot et son fichier de signature restent dans $HOME_RUST. Relancer : bash deploy/valider-rust-testnet.sh"; exit 0;;
  retirer)
    [ -f "$HOME_RUST/key.json" ] || die "aucun essai prepare ici ($HOME_RUST)"
    stop_node
    ADDR="$(python3 -I -c "import json,sys; print(json.load(open(sys.argv[1]))['address'])" "$HOME_RUST/key.json")"
    HELD="$(account "$ADDR" deposit)"
    # Le depot d'un membre du comite garantit ses voix : la chaine ne le rend qu'une fois
    # le siege quitte. Arrete, le noeud ne mine plus de ticket : il n'est plus tire au
    # debut de l'epoque suivante.
    if [ "$(account "$ADDR" in_committee)" = True ]; then
      echo "Le validateur Rust siege encore au comite : son depot garantit ses voix et ne peut pas etre retire maintenant."
      echo "Arrete, il ne mine plus de ticket et quitte le comite au debut de la prochaine epoque (une heure au plus)."
      echo "Relancer ensuite : bash deploy/valider-rust-testnet.sh retirer"
      exit 0
    fi
    if [ -n "$HELD" ] && [ "$HELD" != 0 ]; then
      AMOUNT="$(cd "$CODE_DIR" && python3 -c "import sys; from regam import UNIT; print(int(sys.argv[1]) // UNIT)" "$HELD")"
      if ! OUT="$(regam unstake --rpc "$TX_RPC" --key "$HOME_RUST/key.json" --amount "$AMOUNT" 2>&1)"; then
        printf '%s\n' "$OUT"
        # Mis a l'ecart pour absence, un validateur n'a plus de voix (le noeud repond qu'il ne
        # siege plus), mais il reste inscrit au comite de l'epoque : la chaine garde son depot
        # jusqu'a la fin de celle-ci. Vu sur le testnet de Paris le 15 decembre 2026.
        if printf '%s' "$OUT" | grep -q "backs the votes of a committee member"; then
          echo "Le testnet garde encore ce depot : mis a l'ecart pour absence, le validateur Rust n'a plus de voix, mais il reste inscrit au comite jusqu'a la fin de l'epoque en cours."
          echo "Rien n'a ete modifie. Relancer au debut de la prochaine epoque (une heure au plus) : bash deploy/valider-rust-testnet.sh retirer"
          exit 0
        fi
        exit 1
      fi
      printf '%s\n' "$OUT"
      echo "depot retire : il sera rendu au compte apres le delai de retrait"
    else
      echo "aucun depot a retirer"
    fi
    echo "Le dossier $HOME_RUST est garde : son fichier de signature lie cette cle tant que le depot n'est pas rendu."
    exit 0;;
esac

# --------------------------------------------------------------- lancer, service
if [ "$ACTION" = lancer ]; then
  if running; then
    echo "== le noeud Rust de cet essai tourne deja (une cle, un seul programme a la fois) : voici ou il en est"
    etat; exit $?
  fi
  # installe comme service mais arrete : systemd pourrait le relancer a cote d'un essai a la main
  ! is_service || die "ce dossier a un service $SERVICE installe : le relancer par « bash deploy/valider-rust-testnet.sh service », ou le retirer par « arreter ». Rien n'a ete modifie."
else
  command -v "$SYSTEMCTL" >/dev/null 2>&1 || die "systemd est requis pour installer le service"
  if [ -f "$UNIT" ] && [ "$(service_home)" != "$HOME_RUST" ]; then
    die "le service $SERVICE est deja celui d'un autre dossier ($(service_home)) : un seul validateur Rust en service par serveur. Le retirer d'abord : REGAM_VALIDATEUR_RUST=$(service_home) bash deploy/valider-rust-testnet.sh arreter. Rien n'a ete modifie."
  fi
fi

# Les validateurs du testnet doivent connaitre toutes les regles de ce code. Un reseau
# d'essai applique chaque regle depuis son premier bloc : si ses validateurs tournent avec
# une version d'avant une regle, le noeud Rust compile ici ne calculerait pas la meme chaine
# qu'eux. Dit ici, avant toute cle et toute transaction.
MISSING="$(cd "$CODE_DIR" && python3 - "$TX_RPC" <<'PY'
import json, sys, urllib.request
from regam.upgrades import MANDATE_LOCK, RULES
try:
    with urllib.request.urlopen(sys.argv[1] + "/status", timeout=10) as r:
        status = json.load(r)
except Exception:
    sys.exit(0)                      # the node does not answer: said further down
print(" ".join(rule for rule in RULES if rule != MANDATE_LOCK and rule not in status))
PY
)"
[ -z "$MISSING" ] || die "les validateurs de ce testnet tournent avec une version d'avant la regle « $MISSING » : un noeud Rust compile depuis ce code ne suivrait pas leur chaine. Recree d'abord le testnet avec ce code (RSVM_RESET=1 bash deploy/testnet-rsvm.sh), puis relance. Rien n'a ete modifie."

step "1/5 Compilation du noeud Rust (deux a trois minutes la premiere fois)"
recent() {   # ce cargo est-il assez recent pour le code (1.85 ou plus) ?
  local v
  v="$("$1" --version 2>/dev/null | awk '{print $2}')" || return 1
  [ -n "$v" ] || return 1
  [ "$(printf '%s\n1.85.0\n' "$v" | sort -V | head -n 1)" = "1.85.0" ]
}
mkdir -p "$TOOL"
# Le compilateur installe par ces scripts vit tout entier dans $TOOL (le meme que celui de
# deploy/observer-rust.sh) : il ne se retrouve qu'avec ces deux variables.
CARGO=""
if [ -n "${REGAM_CARGO:-}" ] && [ -x "$REGAM_CARGO" ] && recent "$REGAM_CARGO"; then
  CARGO="$REGAM_CARGO"
elif [ -x "$TOOL/cargo/bin/cargo" ] &&
     RUSTUP_HOME="$TOOL/rustup" CARGO_HOME="$TOOL/cargo" recent "$TOOL/cargo/bin/cargo"; then
  CARGO="$TOOL/cargo/bin/cargo"
elif command -v cargo >/dev/null 2>&1 && recent "$(command -v cargo)"; then
  CARGO="$(command -v cargo)"
fi
if ! command -v cc >/dev/null 2>&1; then
  echo "installation de l'editeur de liens du systeme (paquets gcc et libc6-dev)"
  DEBIAN_FRONTEND=noninteractive apt-get install -y -q gcc libc6-dev >/dev/null
fi
if [ -z "$CARGO" ]; then
  echo "installation du compilateur Rust dans $TOOL (une seule fois)"
  curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs |
    RUSTUP_HOME="$TOOL/rustup" CARGO_HOME="$TOOL/cargo" sh -s -- -y -q --profile minimal \
      --default-toolchain stable --no-modify-path >/dev/null
  CARGO="$TOOL/cargo/bin/cargo"
fi
if [ "$CARGO" = "$TOOL/cargo/bin/cargo" ]; then
  export RUSTUP_HOME="$TOOL/rustup" CARGO_HOME="$TOOL/cargo" PATH="$TOOL/cargo/bin:$PATH"
fi
echo "compilateur : $("$CARGO" --version)"
# Le code est copie avant d'etre compile : rien n'est ecrit dans $CODE_DIR, et ce qui tourne
# est toujours compile depuis le code qui vient d'etre pris.
rm -rf "$TOOL/code-validateur"
mkdir "$TOOL/code-validateur"
cp -r "$CODE_DIR/rust" "$TOOL/code-validateur/rust"
rm -rf "$TOOL/code-validateur/rust/target"
find "$TOOL/code-validateur/rust" -name '*.rs' -exec touch {} +
(cd "$TOOL/code-validateur/rust" && CARGO_TARGET_DIR="$TOOL/target-validateur" nice -n 15 "$CARGO" build --release \
   --locked --quiet -p regam-noeud -j 2)
[ -x "$NOEUD" ] || die "le noeud Rust n'a pas ete compile"
echo "ok"

step "2/5 La cle d'essai du validateur Rust"
mkdir -p "$HOME_RUST"
chmod 700 "$HOME_RUST"
if [ ! -f "$HOME_RUST/key.json" ]; then
  regam keygen --out "$HOME_RUST/key.json" >/dev/null
  chmod 600 "$HOME_RUST/key.json"
  echo "cle creee : $HOME_RUST/key.json (une cle d'essai, pour ce testnet seulement)"
else
  echo "cle existante gardee : $HOME_RUST/key.json"
fi
cp "$DATA_DIR/genesis.json" "$HOME_RUST/genesis.json"
ADDR="$(python3 -I -c "import json,sys; print(json.load(open(sys.argv[1]))['address'])" "$HOME_RUST/key.json")"
echo "adresse : $ADDR"

step "3/5 Le depot : $DEPOT RGC d'essai, pris sur le fonds d'essai du testnet"
WANT="$(units "$DEPOT")"
HELD="$(account "$ADDR" deposit)"
[ -n "$HELD" ] || die "le noeud du testnet ne repond pas sur $TX_RPC (le testnet est-il en marche ?)"
wait_for() {   # attend qu'un champ du compte atteigne une valeur (les transactions passent en quelques blocs)
  local field="$1" target="$2" got
  for _ in $(seq 1 90); do
    got="$(account "$ADDR" "$field")"
    if [ -n "$got" ] && python3 -c "import sys; sys.exit(0 if int(sys.argv[1]) >= int(sys.argv[2]) else 1)" "$got" "$target"; then return 0; fi
    sleep 1
  done
  return 1
}
if python3 -c "import sys; sys.exit(0 if int(sys.argv[1]) >= int(sys.argv[2]) else 1)" "$HELD" "$WANT"; then
  echo "depot deja en place"
else
  [ "$HELD" = 0 ] || die "ce compte a deja un depot d'un autre montant ($HELD) : retire-le d'abord (bash deploy/valider-rust-testnet.sh retirer) ou donne le meme REGAM_DEPOT"
  FAUCET="$DATA_DIR/faucet.json"
  [ -f "$FAUCET" ] || die "le fonds d'essai du testnet est introuvable ($FAUCET)"
  BAL="$(account "$ADDR" balance)"
  NEED="$(units $((DEPOT + 5)))"          # le depot, et de quoi payer les frais des tickets
  if ! python3 -c "import sys; sys.exit(0 if int(sys.argv[1]) >= int(sys.argv[2]) else 1)" "$BAL" "$NEED"; then
    regam send --rpc "$TX_RPC" --key "$FAUCET" --to "$ADDR" --amount "$((DEPOT + 5))"
    wait_for balance "$NEED" || die "les RGC d'essai ne sont pas arrives sur le compte (voir la ligne ci-dessus)"
  fi
  regam stake --rpc "$TX_RPC" --key "$HOME_RUST/key.json" --amount "$DEPOT"
  wait_for deposit "$WANT" || die "le depot n'a pas ete pris par la chaine (voir la ligne ci-dessus)"
  echo "depot en place"
fi

HEIGHT="$(python3 -I -c "
import json, sys, urllib.request
print(json.load(urllib.request.urlopen(sys.argv[1] + '/status', timeout=10))['height'])" "$TX_RPC")"
[ -f "$HOME_RUST/depuis" ] || echo "$HEIGHT" > "$HOME_RUST/depuis"     # d'ou « etat » compte ses blocs et ses votes

# ------------------------------------------------------------------ service
if [ "$ACTION" = service ]; then
  step "4/5 Le service $SERVICE : le noeud Rust sans limite de duree, qui repart seul"
  if manual_up; then                               # une cle, un seul programme a la fois
    stop_manual
    echo "l'essai lance a la main sur ce dossier est arrete : le service prend le relais, avec la meme cle"
  fi
  # remplace d'un seul coup : le programme qui tourne n'est jamais reecrit sous lui
  cp "$NOEUD" "$SERVICE_BIN.nouveau"
  chmod 755 "$SERVICE_BIN.nouveau"
  mv -f "$SERVICE_BIN.nouveau" "$SERVICE_BIN"
  ARGS=("$SERVICE_BIN" valide "$HOME_RUST/genesis.json")
  for pair in "${PAIRS[@]}"; do ARGS+=(--pair "$pair"); done
  ARGS+=(--cle "$HOME_RUST/key.json" --dossier "$HOME_RUST" --duree 0 --api 127.0.0.1:0)
  if [ "${REGAM_MESURE:-0}" = 1 ]; then ARGS+=(--mesure "$MESURE"); fi
  for arg in "${ARGS[@]}"; do      # une ligne de commande de systemd, ecrite par sed : rien qu'ils interpretent
    case "$arg" in *[[:space:]%\$\\\"\'\&#]*) die "chemin ou pair inattendu pour un service : $arg";; esac
  done
  if [ "${RSVM_SANS_ROOT:-0}" != 1 ]; then         # sous le compte des noeuds du testnet, jamais en root
    id "$RUN_USER" >/dev/null 2>&1 || die "l'utilisateur systeme '$RUN_USER' du testnet est absent : lance d'abord deploy/testnet-rsvm.sh"
    chown -R "$RUN_USER:$RUN_USER" "$HOME_RUST"
  fi
  mkdir -p "$(dirname "$UNIT")"
  sed -e "s#@HOME_RUST@#$HOME_RUST#g" -e "s#@RUN_USER@#$RUN_USER#g" -e "s#@EXEC@#${ARGS[*]}#" \
      "$CODE_DIR/deploy/rsvm-rust.service" > "$UNIT.nouveau"
  mv -f "$UNIT.nouveau" "$UNIT"
  "$SYSTEMCTL" daemon-reload
  "$SYSTEMCTL" enable -q "$SERVICE"
  "$SYSTEMCTL" restart "$SERVICE"                  # la premiere fois : demarre ; ensuite : la mise a jour
  echo "service installe et demarre ($UNIT), au demarrage du serveur aussi"

  step "5/5 Rattrapage de la chaine (le noeud ne signe rien avant d'avoir tout relu)"
  for i in $(seq 1 900); do
    if log_text | grep -q "^vote actif"; then break; fi
    if ! service_up; then
      sleep 2
      log_text | tail -n 20
      die "le service $SERVICE s'est arrete avant de voter (voir les lignes ci-dessus ; journalctl -u $SERVICE). Il n'est pas retire : « arreter » le retire."
    fi
    if [ $((i % 15)) = 0 ]; then                    # ou il en est, quatre fois par minute
      log_text | grep "^rattrapage" | tail -n 1 || true
    fi
    sleep 1
  done
  log_text | grep -q "^vote actif" || die "le noeud Rust n'a pas fini de rattraper la chaine en 15 minutes : le service continue, relance « bash deploy/valider-rust-testnet.sh etat » plus tard"
  log_text | grep -E "^(delais|numero|validateur|vote actif)" || true

  printf '\n==================================================================\n'
  printf ' VALIDATEUR RUST INSTALLE COMME SERVICE SUR LE TESTNET RSVM (%s)\n' "$SERVICE"
  printf ' Adresse : %s\n' "$ADDR"
  printf ' Sans limite de duree. Il repart seul apres une panne, et au redemarrage du serveur.\n'
  printf ' S il n a pas encore de siege, il l obtient au debut de la prochaine epoque.\n'
  printf ' Ou il en est  : bash deploy/valider-rust-testnet.sh etat\n'
  printf ' Son journal   : journalctl -u %s -n 50\n' "$SERVICE"
  printf ' L arreter et retirer le service : bash deploy/valider-rust-testnet.sh arreter\n'
  printf ' Le mainnet (/opt/regam, /var/lib/regam-validator) n a pas ete touche.\n'
  printf '==================================================================\n'
  exit 0
fi

# ------------------------------------------------------------------- lancer
step "4/5 Lancement du noeud Rust (essai de $DUREE secondes, en arriere-plan)"
ARGS=("$NOEUD" valide "$HOME_RUST/genesis.json")
for pair in "${PAIRS[@]}"; do ARGS+=(--pair "$pair"); done
ARGS+=(--cle "$HOME_RUST/key.json" --dossier "$HOME_RUST" --duree "$DUREE" --api 127.0.0.1:0)
if [ "${REGAM_MESURE:-0}" = 1 ]; then ARGS+=(--mesure "$MESURE"); fi
AS=()
if [ "${RSVM_SANS_ROOT:-0}" != 1 ]; then          # sur le serveur : sous le compte des noeuds du testnet, jamais en root
  id "$RUN_USER" >/dev/null 2>&1 || die "l'utilisateur systeme '$RUN_USER' du testnet est absent : lance d'abord deploy/testnet-rsvm.sh"
  chown -R "$RUN_USER:$RUN_USER" "$HOME_RUST"
  AS=(setpriv --reuid "$RUN_USER" --regid "$RUN_USER" --init-groups)
fi
touch "$LOG"
START=$(( $(wc -l < "$LOG") + 1 ))              # ce que ce lancement ecrit commence a cette ligne du journal
printf '\n== lancement du %s, testnet au bloc %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$HEIGHT" >> "$LOG"
setsid nohup nice -n 5 "${AS[@]}" "${ARGS[@]}" >> "$LOG" 2>&1 < /dev/null &
echo "$!" > "$HOME_RUST/pid"
echo "lance (journal : $LOG)"

step "5/5 Rattrapage de la chaine (le noeud ne signe rien avant d'avoir tout relu)"
for i in $(seq 1 900); do
  if tail -n +"$START" "$LOG" | grep -q "^vote actif"; then break; fi
  if ! running; then
    tail -n 20 "$LOG"
    die "le noeud Rust s'est arrete avant de voter (voir les lignes ci-dessus). Rien d'autre n'a ete modifie."
  fi
  if [ $((i % 15)) = 0 ]; then                  # ou il en est, quatre fois par minute
    tail -n +"$START" "$LOG" | grep "^rattrapage" | tail -n 1 || true
  fi
  sleep 1
done
tail -n +"$START" "$LOG" | grep -q "^vote actif" || die "le noeud Rust n'a pas fini de rattraper la chaine en 15 minutes : il continue en arriere-plan, relance « bash deploy/valider-rust-testnet.sh etat » plus tard"
tail -n +"$START" "$LOG" | grep -E "^(delais|numero|validateur|vote actif)" || true

printf '\n==================================================================\n'
printf ' VALIDATEUR RUST LANCE SUR LE TESTNET RSVM (essai de %s secondes)\n' "$DUREE"
printf ' Adresse : %s\n' "$ADDR"
printf ' Il mine maintenant son ticket. Il entre au comite au debut de la prochaine epoque\n'
printf ' (une epoque dure une heure), puis propose et vote avec les validateurs Python.\n'
printf ' Ou il en est  : bash deploy/valider-rust-testnet.sh etat\n'
printf ' L arreter     : bash deploy/valider-rust-testnet.sh arreter\n'
printf ' A la fin de l essai le noeud s arrete seul. Sans ticket, il quitte le comite au debut\n'
printf ' de l epoque suivante ; son depot se retire alors par :\n'
printf '                 bash deploy/valider-rust-testnet.sh retirer\n'
printf ' Le mainnet (/opt/regam, /var/lib/regam-validator) n a pas ete touche.\n'
printf '==================================================================\n'
