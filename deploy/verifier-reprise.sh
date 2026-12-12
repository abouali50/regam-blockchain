#!/usr/bin/env bash
# Mesure la reprise rapide (docs/REPRISE.md) sur une COPIE de la base de ce serveur :
# le nœud qui tourne n'est ni arrêté ni modifié, et rien n'est installé.
#
# 1) relit toute la chaîne avec la version donnée (comme aujourd'hui) et écrit un point
#    de reprise ; 2) redémarre depuis ce point ; 3) compare la pointe, la racine d'état,
#    le comité et les votes des deux démarrages, et affiche les deux durées.
# Le code de sortie n'est 0 que si les deux démarrages donnent exactement le même état.
#
#   cd /opt/regam && git fetch -q origin BRANCHE && git show FETCH_HEAD:deploy/verifier-reprise.sh | bash -s BRANCHE
#
# Auteur : Aziz Mernissi
set -euo pipefail

BRANCHE="${1:-main}"
NODE_HOME="${REGAM_HOME:-/var/lib/regam-validator}"
[ -f "$NODE_HOME/chain.db" ] || NODE_HOME=/var/lib/regam-public
[ -f "$NODE_HOME/chain.db" ] || { echo "aucune base chain.db trouvée (REGAM_HOME=... pour en désigner une)"; exit 1; }
GENESIS="$NODE_HOME/genesis.json"
[ -f "$GENESIS" ] || GENESIS="$(dirname "$NODE_HOME")/genesis.json"
[ -f "$GENESIS" ] || { echo "genesis.json introuvable à côté de $NODE_HOME"; exit 1; }

WORK="$(mktemp -d /tmp/regam-reprise.XXXXXX)"
trap 'rm -rf "$WORK"' EXIT
mkdir -p "$WORK/code"
git -C /opt/regam fetch -q origin "$BRANCHE"
GOT="$(git -C /opt/regam rev-parse FETCH_HEAD)"
git -C /opt/regam archive FETCH_HEAD | tar -x -C "$WORK/code"
echo "== version : $BRANCHE (${GOT:0:12})"
echo "== base : $NODE_HOME/chain.db ($(du -h "$NODE_HOME/chain.db" | cut -f1))"

echo "== copie de la base (le nœud continue de tourner)"
python3 -I - "$NODE_HOME/chain.db" "$WORK/chain.db" <<'PY'
import sqlite3, sys
src = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True)
dst = sqlite3.connect(sys.argv[2])
src.backup(dst)
dst.commit()
print("blocs copiés :", dst.execute("SELECT COALESCE(MAX(height), 0) FROM blocks").fetchone()[0])
PY

cd "$WORK/code"
python3 -I - "$GENESIS" "$WORK/chain.db" "$WORK/reprise.ckpt" <<'PY'
import os, sys, time
sys.path.insert(0, ".")
from regam.chain import Blockchain, Genesis
from regam.storage import SqliteStore

genesis = Genesis.from_json(open(sys.argv[1]).read())


def start():
    store = SqliteStore(sys.argv[2])
    t = time.time()
    chain = Blockchain(genesis, store, checkpoint_path=sys.argv[3])
    took = time.time() - t
    if not chain.resumed_at:
        chain.save_checkpoint()          # ce que fait un arrêt propre
    view = (chain.height, chain.tip_hash, chain.state.root(), chain.state._scalars(),
            chain.validators, chain.tip_validators, chain.tip_round,
            sorted(chain.tip_votes), chain.state.check_supply(), dict(chain.state.queue))
    out = (chain.resumed_at, chain.resume_note, took, view)
    store.close()
    return out


print("== 1/2 démarrage sans point de reprise : toute la chaîne (patience)")
from_1, note_1, slow, full = start()
print(f"   relu depuis le bloc 1 en {slow:.0f} s, point de reprise écrit au bloc {full[0]}"
      f" ({os.path.getsize(sys.argv[3]) / 1e6:.2f} Mo)")
print("== 2/2 démarrage depuis le point de reprise")
from_2, note_2, fast, quick = start()
print(f"   repris au bloc {from_2} en {fast:.1f} s" + (f" ({note_2})" if note_2 else ""))
problems = []
if from_1 != 0:
    problems.append("le premier démarrage aurait dû tout relire")
if from_2 != full[0]:
    problems.append(f"le point de reprise n'a pas servi : {note_2}")
if quick != full:
    problems.append("les deux démarrages ne donnent pas le même état")
if not full[8]:
    problems.append("masse monétaire incohérente")
print(f"pointe        : bloc {full[0]} {full[1].hex()}")
print(f"racine d'état : {full[2].hex()}")
if problems:
    print("ÉCHEC : " + " ; ".join(problems))
    sys.exit(1)
print(f"RÉUSSI : même pointe, même racine, même comité, mêmes votes ; "
      f"démarrage en {fast:.1f} s au lieu de {slow:.0f} s")
PY
