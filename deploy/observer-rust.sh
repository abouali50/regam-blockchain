#!/usr/bin/env bash
# Un nœud RUST (rust/regam-noeud) se connecte au nœud Python de ce serveur, par le réseau
# chiffré, et suit la chaîne en direct pendant deux minutes. Il OBSERVE : il ne vote pas, ne
# propose pas, n'envoie aucune transaction, et n'a ni clé de validateur ni portefeuille.
#
# Le nœud qui tourne n'est ni arrêté ni modifié. Pour lui, c'est un pair de plus qui demande
# des blocs, comme n'importe quel nœud qui se synchronise. Le code Rust est placé et compilé
# à part, dans /opt/regam-rust.
#
# Pour chaque bloc reçu, Rust vérifie le certificat de finalité (les votes de plus des deux
# tiers du comité), chaque signature, chaque règle, puis exécute le bloc et compare la racine
# d'état obtenue à celle de l'en-tête. Un seul bloc refusé et il s'arrête en disant lequel.
#
# Pendant l'observation, le nœud Rust ouvre son API en lecture seule, sur ce serveur
# uniquement (127.0.0.1), et le script pose les mêmes questions aux deux nœuds : état de la
# chaîne, comité, comptes, derniers blocs. Les réponses doivent être les mêmes. Le nœud Rust
# n'accepte aucune transaction.
#
#   cd /opt/regam && git fetch -q origin main && git show FETCH_HEAD:deploy/observer-rust.sh | bash -s main
#
# Une autre chaîne que celle du validateur (le testnet RSVM, par exemple) : donner le
# dossier du nœud dans REGAM_HOME, devant « bash -s » :
#   ... | REGAM_HOME=/var/lib/regam-rsvm/node1 bash -s main
#
# Réglages (devant « bash -s », comme REGAM_HOME) :
#   REGAM_DUREE=120         durée de l'observation, en secondes
#   REGAM_DEPART=genese     partir du premier bloc (tous les blocs passent par le réseau)
#   REGAM_DEPART=reprise    partir du point de reprise du nœud (reprise.ckpt)
#       sans ce réglage : le genesis pour une chaîne courte, le point de reprise sinon
#   REGAM_REGLES=fichier    un réseau d'essai dont les règles ne démarrent pas toutes au bloc 1
#
# L'essai tourne en arrière-plan : fermer le terminal ne l'arrête pas.
#   Revoir le résultat :   tail -n 30 /var/log/regam-observateur-rust.log
#   Tout enlever ensuite : rm -rf /opt/regam-rust /var/log/regam-observateur-rust.log
#
# Auteur : Aziz Mernissi
set -euo pipefail

BRANCHE="${1:-main}"
CODE="${REGAM_CODE:-/opt/regam}"
TOOL="${REGAM_RUST_DIR:-/opt/regam-rust}"
LOG="${REGAM_OBSERVATEUR_LOG:-/var/log/regam-observateur-rust.log}"
DUREE="${REGAM_DUREE:-120}"
NODE_HOME="${REGAM_HOME:-/var/lib/regam-validator}"
[ -f "$NODE_HOME/chain.db" ] || NODE_HOME=/var/lib/regam-public
[ -f "$NODE_HOME/chain.db" ] || { echo "aucune base chain.db trouvée"; exit 1; }
GENESIS="$NODE_HOME/genesis.json"
[ -f "$GENESIS" ] || GENESIS="$(dirname "$NODE_HOME")/genesis.json"
[ -f "$GENESIS" ] || { echo "aucun fichier genesis.json trouvé"; exit 1; }
[ -f "$NODE_HOME/config.json" ] || { echo "aucun fichier config.json dans $NODE_HOME"; exit 1; }

# ------------------------------------------------------------------ lancement
if [ -z "${OBSERVATEUR_TRAVAIL:-}" ]; then
  if [ -f "$TOOL/pid-observateur" ] && kill -0 "$(cat "$TOOL/pid-observateur")" 2>/dev/null; then
    echo "== un essai tourne déjà : voici sa progression"
    PID="$(cat "$TOOL/pid-observateur")"
  else
    git -C "$CODE" fetch -q origin "$BRANCHE"
    GOT="$(git -C "$CODE" rev-parse FETCH_HEAD)"
    mkdir -p "$TOOL"
    rm -rf "$TOOL/code-observateur"
    mkdir "$TOOL/code-observateur"
    git -C "$CODE" archive FETCH_HEAD rust deploy/observer-rust.sh deploy/comparer-api-rust.py |
      tar -x -C "$TOOL/code-observateur"
    # Le journal est vidé ici, avant le lancement : l'affichage qui suit le trouve toujours,
    # et ne montre jamais la fin d'un essai précédent.
    : > "$LOG"
    OBSERVATEUR_TRAVAIL=1 OBSERVATEUR_VERSION="$BRANCHE (${GOT:0:12})" REGAM_HOME="$NODE_HOME" \
      setsid nohup bash "$TOOL/code-observateur/deploy/observer-rust.sh" "$BRANCHE" >> "$LOG" 2>&1 < /dev/null &
    PID=$!
    echo "$PID" > "$TOOL/pid-observateur"
  fi
  # suivre le journal jusqu'à la fin de l'essai ; fermer le terminal n'arrête que cet affichage
  tail --pid="$PID" -n +1 -f "$LOG" || true
  grep -q "^== terminé" "$LOG"
  exit $?
fi

# -------------------------------------------------------------------- travail
echo "== version : ${OBSERVATEUR_VERSION:-$BRANCHE}"

# Où le nœud écoute, et où il en est. Sa configuration et sa base sont seulement LUES.
read -r HOTE PORT HAUT API_PYTHON < <(python3 -I - "$NODE_HOME" <<'PY'
import json, sqlite3, sys

home = sys.argv[1]
cfg = json.load(open(f"{home}/config.json"))


def local(host):
    return "127.0.0.1" if host in ("0.0.0.0", "::", "") else host


db = sqlite3.connect(f"file:{home}/chain.db?mode=ro", uri=True)
api = f"{local(cfg.get('rpc_host', '127.0.0.1'))}:{int(cfg['rpc_port'])}" if cfg.get("rpc_port") else "-"
print(local(cfg.get("listen_host", "127.0.0.1")), int(cfg["p2p_port"]),
      db.execute("SELECT COALESCE(MAX(height), 0) FROM blocks").fetchone()[0], api)
PY
)
echo "== nœud observé : $NODE_HOME, à l'écoute sur $HOTE:$PORT, bloc $HAUT dans sa base"
if ! (exec 3<>"/dev/tcp/$HOTE/$PORT") 2>/dev/null; then
  echo "ÉCHEC : aucun nœud ne répond sur $HOTE:$PORT (le nœud de $NODE_HOME est-il en marche ?)"; exit 1
fi

recent() {   # ce cargo est-il assez récent pour le code (1.85 ou plus) ?
  local v
  v="$("$1" --version 2>/dev/null | awk '{print $2}')" || return 1
  [ -n "$v" ] || return 1
  [ "$(printf '%s\n1.85.0\n' "$v" | sort -V | head -n 1)" = "1.85.0" ]
}

# Le compilateur installé par ces scripts vit tout entier dans $TOOL : il ne se retrouve
# qu'avec ces deux variables.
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
  echo "== installation de l'éditeur de liens du système (paquets gcc et libc6-dev)"
  DEBIAN_FRONTEND=noninteractive apt-get install -y -q gcc libc6-dev >/dev/null
fi
if [ -z "$CARGO" ]; then
  echo "== installation du compilateur Rust dans $TOOL (une seule fois)"
  curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs |
    RUSTUP_HOME="$TOOL/rustup" CARGO_HOME="$TOOL/cargo" sh -s -- -y -q --profile minimal \
      --default-toolchain stable --no-modify-path >/dev/null
  CARGO="$TOOL/cargo/bin/cargo"
fi
if [ "$CARGO" = "$TOOL/cargo/bin/cargo" ]; then
  export RUSTUP_HOME="$TOOL/rustup" CARGO_HOME="$TOOL/cargo" PATH="$TOOL/cargo/bin:$PATH"
fi
echo "== compilateur : $("$CARGO" --version)"

echo "== compilation du nœud Rust (deux à trois minutes la première fois)"
# Les fichiers sortis de git portent la date de leur version, et cargo ne recompile que ce qui
# est plus récent que sa dernière compilation : ils sont datés de maintenant, pour que ce qui
# tourne soit toujours compilé depuis le code qui vient d'être pris.
find "$TOOL/code-observateur/rust" -name '*.rs' -exec touch {} +
(cd "$TOOL/code-observateur/rust" && CARGO_TARGET_DIR="$TOOL/target" nice -n 15 "$CARGO" build --release \
   --locked --quiet -p regam-noeud -j 2)
NOEUD="$TOOL/target/release/regam-noeud"

OPTIONS=(--duree "$DUREE" --api 127.0.0.1:0)      # l'API du nœud Rust : lecture seule, ce serveur seulement
[ -z "${REGAM_REGLES:-}" ] || OPTIONS+=(--regles "$REGAM_REGLES")
DEPART="${REGAM_DEPART:-}"
if [ -z "$DEPART" ]; then
  if [ "$HAUT" -gt 20000 ] && [ -f "$NODE_HOME/reprise.ckpt" ]; then DEPART=reprise; else DEPART=genese; fi
fi
if [ "$DEPART" = reprise ]; then
  [ -f "$NODE_HOME/reprise.ckpt" ] || { echo "ÉCHEC : pas de point de reprise dans $NODE_HOME"; exit 1; }
  cp "$NODE_HOME/reprise.ckpt" "$TOOL/reprise-observateur.ckpt"      # une copie : l'original n'est que lu
  OPTIONS+=(--reprise "$TOOL/reprise-observateur.ckpt")
  echo "== départ : le point de reprise du nœud (Rust le vérifie avec le bloc que le nœud lui donne)"
else
  echo "== départ : le genesis (les $HAUT blocs passent par le réseau, puis les nouveaux en direct)"
fi

echo "== observation pendant $DUREE secondes (une ligne par bloc reçu en direct)"
rm -f "$TOOL/resultat-observateur" "$TOOL/api-observateur"
set +e
nice -n 15 "$NOEUD" observe "$GENESIS" "$HOTE:$PORT" "${OPTIONS[@]}" > "$TOOL/resultat-observateur" 2>&1 &
OBSERVATEUR=$!
tail --pid="$OBSERVATEUR" -n +1 -f "$TOOL/resultat-observateur" &
SUIVI=$!
# Dès que le nœud Rust suit en direct : les mêmes questions aux deux nœuds.
API=2
for _ in $(seq 1 240); do
  grep -q "en direct" "$TOOL/resultat-observateur" && break
  kill -0 "$OBSERVATEUR" 2>/dev/null || break
  sleep 0.5
done
API_RUST="$(awk '/^api /{print $2; exit}' "$TOOL/resultat-observateur")"
if [ "$API_PYTHON" != "-" ] && [ -n "$API_RUST" ] && kill -0 "$OBSERVATEUR" 2>/dev/null; then
  python3 -I "$TOOL/code-observateur/deploy/comparer-api-rust.py" "http://$API_PYTHON" "http://$API_RUST" \
    > "$TOOL/api-observateur" 2>&1
  API=$?
fi
wait "$OBSERVATEUR"
STATUS=$?
wait "$SUIVI" 2>/dev/null
set -e
rm -f "$TOOL/reprise-observateur.ckpt"
if [ "$STATUS" != 0 ] || ! grep -q "^RÉUSSI" "$TOOL/resultat-observateur"; then
  echo "== l'observation n'a pas abouti : voir la ligne ÉCHEC ci-dessus"; exit 1
fi

# Le dernier bloc suivi par Rust est-il bien celui que le nœud a écrit dans sa base ?
read -r _ POINTE EMPREINTE < <(grep "^pointe " "$TOOL/resultat-observateur")
BASE="$(python3 -I - "$NODE_HOME/chain.db" "$POINTE" <<'PY' | "$NOEUD" empreinte
import sqlite3, sys

db = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True)
row = db.execute("SELECT block FROM blocks WHERE height = ?", (int(sys.argv[2]),)).fetchone()
sys.stdout.buffer.write(row[0] if row else b"")
PY
)" || BASE=""
if [ "$BASE" != "$POINTE $EMPREINTE" ]; then
  echo "ÉCHEC : le bloc $POINTE suivi par Rust n'est pas celui de la base du nœud"; exit 1
fi
echo "== Rust a suivi le nœud Python en direct jusqu'au bloc $POINTE, le même bloc que dans sa base"
if [ -s "$TOOL/api-observateur" ]; then
  sed 's/^/== /' "$TOOL/api-observateur"
else
  echo "== API : pas de comparaison (le nœud Python n'a pas d'API joignable sur ce serveur)"
fi
if [ "$API" = 1 ]; then
  echo "ÉCHEC : le nœud Rust et le nœud Python ne répondent pas la même chose"; exit 1
fi
echo "== terminé"
