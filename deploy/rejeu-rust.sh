#!/usr/bin/env bash
# Rejoue toute la chaîne de ce serveur avec le code RUST (rust/), depuis le genesis.
# Le nœud qui tourne n'est ni arrêté ni modifié : sa base est seulement LUE, et le
# code Rust est placé et compilé à part, dans /opt/regam-rust.
#
# Pour chaque bloc, Rust vérifie le certificat de finalité (les votes de plus des deux
# tiers du comité), les votes du bloc précédent qu'il porte, chaque signature, chaque
# règle, puis l'exécute et compare la racine d'état obtenue à celle de l'en-tête. Si
# Rust et Python divergent sur un seul bloc, le script dit lequel et pourquoi.
#
#   cd /opt/regam && git fetch -q origin main && git show FETCH_HEAD:deploy/rejeu-rust.sh | bash -s main
#
# Une autre chaîne que celle du validateur (le testnet RSVM, par exemple) : donner le
# dossier du nœud dans REGAM_HOME, devant « bash -s » :
#   ... | REGAM_HOME=/var/lib/regam-rsvm/node1 bash -s main
#
# Le rejeu tourne en arrière-plan : fermer le terminal ne l'arrête pas.
#   Revoir le résultat :   tail -n 25 /var/log/regam-rejeu-rust.log
#   Tout enlever ensuite : rm -rf /opt/regam-rust /var/log/regam-rejeu-rust.log
#
# La première fois, le script installe le compilateur Rust dans /opt/regam-rust
# (rustup, rien hors de ce dossier) et, s'il manque, l'éditeur de liens du système
# (paquets gcc et libc6-dev). Les fois suivantes, il les réutilise.
#
# Auteur : Aziz Mernissi
set -euo pipefail

BRANCHE="${1:-main}"
CODE="${REGAM_CODE:-/opt/regam}"
TOOL="${REGAM_RUST_DIR:-/opt/regam-rust}"
LOG="${REGAM_REJEU_LOG:-/var/log/regam-rejeu-rust.log}"
NODE_HOME="${REGAM_HOME:-/var/lib/regam-validator}"
[ -f "$NODE_HOME/chain.db" ] || NODE_HOME=/var/lib/regam-public
[ -f "$NODE_HOME/chain.db" ] || { echo "aucune base chain.db trouvée"; exit 1; }
GENESIS="$NODE_HOME/genesis.json"
[ -f "$GENESIS" ] || GENESIS="$(dirname "$NODE_HOME")/genesis.json"
[ -f "$GENESIS" ] || { echo "aucun fichier genesis.json trouvé"; exit 1; }

# ------------------------------------------------------------------ lancement
if [ -z "${REJEU_TRAVAIL:-}" ]; then
  if [ -f "$TOOL/pid" ] && kill -0 "$(cat "$TOOL/pid")" 2>/dev/null; then
    echo "== un rejeu tourne déjà : voici sa progression"
    PID="$(cat "$TOOL/pid")"
  else
    git -C "$CODE" fetch -q origin "$BRANCHE"
    GOT="$(git -C "$CODE" rev-parse FETCH_HEAD)"
    mkdir -p "$TOOL"
    rm -rf "$TOOL/code"
    mkdir "$TOOL/code"
    git -C "$CODE" archive FETCH_HEAD rust deploy/rejeu-rust.sh | tar -x -C "$TOOL/code"
    # Le journal est vidé ici, avant le lancement : l'affichage qui suit le trouve toujours,
    # et ne montre jamais la fin d'un essai précédent.
    : > "$LOG"
    REJEU_TRAVAIL=1 REJEU_VERSION="$BRANCHE (${GOT:0:12})" REGAM_HOME="$NODE_HOME" \
      setsid nohup bash "$TOOL/code/deploy/rejeu-rust.sh" "$BRANCHE" >> "$LOG" 2>&1 < /dev/null &
    PID=$!
    echo "$PID" > "$TOOL/pid"
  fi
  # suivre le journal jusqu'à la fin du rejeu ; fermer le terminal n'arrête que cet affichage
  tail --pid="$PID" -n +1 -f "$LOG" || true
  grep -q "^RÉUSSI" "$LOG"
  exit $?
fi

# -------------------------------------------------------------------- travail
echo "== version : ${REJEU_VERSION:-$BRANCHE}"
echo "== base lue : $NODE_HOME/chain.db (le nœud continue de tourner)"

recent() {   # ce cargo est-il assez récent pour le code (1.85 ou plus) ?
  local v
  v="$("$1" --version 2>/dev/null | awk '{print $2}')" || return 1
  [ -n "$v" ] || return 1
  [ "$(printf '%s\n1.85.0\n' "$v" | sort -V | head -n 1)" = "1.85.0" ]
}

# Le compilateur installé par ce script vit tout entier dans $TOOL : il ne se retrouve
# qu'avec ces deux variables (sans elles, il était réinstallé à chaque lancement).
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

echo "== compilation du code Rust (une à deux minutes la première fois)"
# Les fichiers sortis de git portent la date de leur version, et cargo ne recompile que ce qui
# est plus récent que sa dernière compilation : ils sont datés de maintenant, pour que ce qui
# tourne soit toujours compilé depuis le code qui vient d'être pris.
find "$TOOL/code/rust" -name '*.rs' -exec touch {} +
(cd "$TOOL/code/rust" && CARGO_TARGET_DIR="$TOOL/target" nice -n 15 "$CARGO" build --release --locked \
   --quiet --example outil -j 2)
OUTIL="$TOOL/target/release/examples/outil"

echo "== empreinte du réseau, calculée par Rust depuis $GENESIS"
REGLES=()
if [ -n "${REGAM_REGLES:-}" ]; then
  REGLES=(--regles "$REGAM_REGLES")       # un réseau d'essai dont les règles sont données à part
else
  "$OUTIL" genese "$GENESIS" | sed 's/^/   /'
fi

echo "== rejeu de toute la chaîne par Rust (plusieurs minutes ; une ligne toutes les 20 secondes)"
rm -f "$TOOL/haut" "$TOOL/resultat"
set +e
nice -n 15 python3 -I - "$NODE_HOME/chain.db" "$TOOL/haut" <<'PY' | nice -n 15 "$OUTIL" rejoue "$GENESIS" "${REGLES[@]}" | tee "$TOOL/resultat"
import sqlite3, sys

# The live database is only read, in small independent queries: the node keeps writing.
db = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True)
top = db.execute("SELECT COALESCE(MAX(height), 0) FROM blocks").fetchone()[0]
with open(sys.argv[2], "w") as f:
    f.write(str(top))
out, height = sys.stdout.buffer, 0
try:
    while height < top:
        rows = db.execute("SELECT height, block, commit_cert FROM blocks WHERE height > ? AND height <= ? "
                          "ORDER BY height LIMIT 200", (height, top)).fetchall()
        if not rows or rows[0][0] != height + 1:
            sys.exit(f"la base n'a pas le bloc {height + 1}")
        for h, block, commit in rows:
            if h != height + 1:
                sys.exit(f"la base n'a pas le bloc {height + 1}")
            out.write(len(block).to_bytes(4, "big"))
            out.write(block)
            out.write(len(commit).to_bytes(4, "big"))
            out.write(commit)
            height = h
    out.flush()
except BrokenPipeError:
    pass            # Rust s'est arrêté sur un bloc refusé : il a déjà dit lequel
PY
STATUS=("${PIPESTATUS[@]}")
set -e

TOP="$(cat "$TOOL/haut" 2>/dev/null || echo 0)"
if [ "${STATUS[0]}" != 0 ] && ! grep -q "^ÉCHEC" "$TOOL/resultat"; then
  echo "ÉCHEC : la lecture de la base s'est arrêtée avant la fin"; exit 1
fi
if [ "${STATUS[1]}" != 0 ] || ! grep -q "^RÉUSSI" "$TOOL/resultat"; then
  echo "== Rust et Python ne sont pas d'accord sur cette chaîne : voir la ligne ÉCHEC ci-dessus"; exit 1
fi
if ! grep -q "^pointe $TOP " "$TOOL/resultat"; then
  echo "ÉCHEC : Rust n'a pas rejoué jusqu'au bloc $TOP lu dans la base"; exit 1
fi
echo "== terminé : les $TOP blocs de ce serveur donnent en Rust la même chaîne qu'en Python"
