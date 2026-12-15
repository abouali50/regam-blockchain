#!/usr/bin/env bash
# Rejoue toute la chaîne de ce serveur avec une autre version du code, sur une
# COPIE de la base : le nœud qui tourne n'est ni arrêté ni modifié.
#
# Chaque bloc est revérifié (certificat, transactions, racine d'état). Si la
# nouvelle version refuse un bloc déjà finalisé, le script dit lequel et pourquoi :
# il faudrait alors une hauteur d'activation (regam/upgrades.py) avant ce bloc.
#
# Le code de sortie n'est 0 que si tout concorde : chaque bloc accepté, pointe et
# racine d'état identiques à celles enregistrées sur la copie, masse monétaire
# cohérente, et (si COMMIT est donné) la version exacte attendue.
#
#   cd /opt/regam && git fetch -q origin BRANCHE && git show FETCH_HEAD:deploy/verifier-rejeu.sh | bash -s BRANCHE [COMMIT]
set -euo pipefail

BRANCHE="${1:-securite/relecture-2026-12-08}"
COMMIT="${2:-}"
NODE_HOME="${REGAM_HOME:-/var/lib/regam-validator}"
[ -f "$NODE_HOME/chain.db" ] || NODE_HOME=/var/lib/regam-public
[ -f "$NODE_HOME/chain.db" ] || { echo "aucune base chain.db trouvée"; exit 1; }
GENESIS="$NODE_HOME/genesis.json"
[ -f "$GENESIS" ] || GENESIS="$(dirname "$NODE_HOME")/genesis.json"

# La copie va dans /tmp : jamais si elle risque de remplir le disque du nœud qui tourne.
TAILLE_KO=$(( $(du -kc "$NODE_HOME"/chain.db* | tail -1 | cut -f1) ))
BESOIN_KO=$(( TAILLE_KO * 12 / 10 + 1048576 ))               # la base, 20 % de marge et 1 Go
LIBRE_KO="$(df -Pk /tmp | awk 'NR == 2 {print $4}')"
if [ "$LIBRE_KO" -lt "$BESOIN_KO" ]; then
  echo "ÉCHEC : pas assez de place dans /tmp pour copier la base : il faut $((BESOIN_KO / 1048576)) Go libres, il y en a $((LIBRE_KO / 1048576)). Rien n'a été copié, le nœud n'a pas été touché."
  exit 1
fi
echo "== base : $NODE_HOME/chain.db ($((TAILLE_KO / 1024)) Mo), place libre dans /tmp : $((LIBRE_KO / 1048576)) Go"

WORK="$(mktemp -d /tmp/regam-rejeu.XXXXXX)"
trap 'rm -rf "$WORK"' EXIT
mkdir -p "$WORK/code"
git -C /opt/regam fetch -q origin "$BRANCHE"
GOT="$(git -C /opt/regam rev-parse FETCH_HEAD)"
if [ -n "$COMMIT" ] && [ "${GOT#"$COMMIT"}" = "$GOT" ]; then
  echo "ÉCHEC : la branche est au commit ${GOT:0:12}, pas à $COMMIT attendu"; exit 1
fi
git -C /opt/regam archive FETCH_HEAD | tar -x -C "$WORK/code"
echo "== version : $BRANCHE (${GOT:0:12})"

echo "== copie de la base (le nœud continue de tourner)"
python3 -I - "$NODE_HOME/chain.db" "$WORK/chain.db" <<'PY'
import sqlite3, sys
src = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True)
dst = sqlite3.connect(sys.argv[2])
src.backup(dst)
dst.execute("DROP TABLE IF EXISTS addr_tx")          # l'index est reconstruit au rejeu
dst.execute("DELETE FROM meta WHERE key = 'indexed_to'")
dst.commit()
print("blocs copiés :", dst.execute("SELECT COALESCE(MAX(height), 0) FROM blocks").fetchone()[0])
PY

echo "== rejeu de toute la chaîne (plusieurs minutes)"
cd "$WORK/code"
python3 -I - "$GENESIS" "$WORK/chain.db" <<'PY'
import sys, time
sys.path.insert(0, ".")
from regam.block import Block
from regam.chain import Blockchain, Genesis
from regam.storage import SqliteStore
from regam.transaction import UNSTAKE
from regam.upgrades import activation_heights

genesis = Genesis.from_json(open(sys.argv[1]).read())
store = SqliteStore(sys.argv[2])
top = store.height()
unstakes = 0
for height in range(1, top + 1):
    unstakes += sum(1 for tx in Block.decode(store.get(height)[0]).txs if tx.kind == UNSTAKE)
start = time.time()
try:
    chain = Blockchain(genesis, store)
except Exception as e:
    print(f"ÉCHEC : la nouvelle version refuse un bloc déjà finalisé : {e}")
    sys.exit(1)
recorded = Block.decode(store.get(top)[0]).header if top else None
problems = []
if chain.height != top:
    problems.append(f"{chain.height} blocs rejoués sur {top}")
if recorded is not None and chain.tip_hash != recorded.hash:
    problems.append("la pointe rejouée n'est pas le dernier bloc enregistré")
if recorded is not None and chain.state.root() != recorded.state_root:
    problems.append("la racine d'état rejouée n'est pas celle du dernier bloc enregistré")
if not chain.state.check_supply():
    problems.append("masse monétaire incohérente")
print(f"empreinte de genèse : {chain.genesis_hash.hex()}")
print(f"règles nouvelles     : {activation_heights(chain.genesis_hash)}")
print(f"retraits de dépôt dans l'historique : {unstakes}")
print(f"pointe               : bloc {chain.height} {chain.tip_hash.hex()}")
print(f"racine d'état        : {chain.state.root().hex()}")
if problems:
    print("ÉCHEC : " + " ; ".join(problems))
    sys.exit(1)
print(f"RÉUSSI : {chain.height} blocs rejoués sur {top} en {time.time() - start:.0f} s, pointe et "
      "racine identiques à la copie, masse monétaire cohérente")
PY
