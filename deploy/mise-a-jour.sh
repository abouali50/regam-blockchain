#!/usr/bin/env bash
# REGAM Blockchain - mise a jour d'un serveur validateur en une seule commande.
#
#   cd /opt/regam && git fetch -q origin && git show origin/main:deploy/mise-a-jour.sh | bash -s
#
# ou, pour une version precise (le meme commit sur tous les serveurs) :
#
#   cd /opt/regam && git fetch -q origin && git show <commit>:deploy/mise-a-jour.sh | bash -s -- <commit>
#
# Un serveur a la fois. Le script :
#   1. refuse de commencer si la chaine n'avance pas, ou si l'arret de ce validateur
#      laisserait moins que le quorum (plus des deux tiers des voix) aux validateurs
#      qui votent en ce moment ;
#   2. installe la version demandee et verifie qu'elle se charge ; compare ses regles a
#      celles de l'ancienne version : a partir du premier bloc ou elles different,
#      l'ancienne version ne peut plus suivre la chaine ;
#   3. relance le validateur, puis la passerelle et le mineur s'ils existent ici ;
#   4. attend que le validateur ait relu la chaine : vite depuis son point de reprise,
#      longtemps depuis la genese ; tant que le meme programme tourne, c'est une relecture
#      en cours, pas un echec ;
#   5. verifie la version chargee, la genese, que la chaine avance, l'accord avec une
#      reference (pointe, bloc, racine d'etat), le siege au comite et ses votes recents
#      (votes tardifs compris : ceux que porte le bloc suivant) ;
#   6. si quelque chose ne va pas, remet l'ancienne version et le dit, SAUF si l'ancienne
#      version ne connait pas une regle deja active (ou sur le point de l'etre) : elle ne
#      pourrait plus suivre la chaine ; la nouvelle reste alors en place et le script
#      s'arrete pour qu'on regarde.
# Il finit toujours par une ligne RESULTAT : REUSSI, DEJA A JOUR, ARRET ou ECHEC.
# Code de sortie : 0 reussi ; 1 echec, l'ancienne version en place ; 2 echec, a regarder
# tout de suite ; 3 arret, la nouvelle version tourne mais le validateur ne vote pas encore.
# mise-a-jour-tous.sh s'arrete au premier code different de 0.
#
# Il ne remplace pas la verification sur une copie du mainnet (verifier-rejeu.sh),
# a faire une fois avant d'installer une version qui change les regles.
#
#   REGAM_RPC_PORT=26601     port de l'API locale du validateur
#   REGAM_FORCER=1           commence meme si la chaine n'avance pas ou si le quorum
#                            ne tiendrait pas (reparation)
#   REGAM_REFERENCE=URL      noeud de reference pour comparer la chaine (defaut : la
#                            passerelle publique ; « non » pour ne pas comparer)
#   REGAM_ATTENTE_API=s      attente maximale de la relecture (defaut : selon la hauteur)
#   REGAM_MARGE_RETOUR=n     blocs de marge avant une regle nouvelle : plus pres, pas de
#                            retour automatique a l'ancienne version (defaut : 1800)
# Auteur : Aziz Mernissi
set -euo pipefail

CIBLE="${1:-origin/main}"
RPC_PORT="${REGAM_RPC_PORT:-26601}"
RELANCE="${REGAM_RELANCE:-bash deploy/validator.sh}"      # remplace dans les essais
SERVICE="${REGAM_SERVICE:-regam-validator}"
CLE="${REGAM_VALIDATOR_DATA:-/var/lib/regam-validator}/key.json"
REFERENCE="${REGAM_REFERENCE:-https://blockchain.pay212.online}"
ATTENTE_BLOC="${REGAM_ATTENTE_BLOC:-90}"
ATTENTE_VOTE="${REGAM_ATTENTE_VOTE:-240}"                  # secondes : revoir ses votes
MARGE_RETOUR="${REGAM_MARGE_RETOUR:-1800}"                 # une epoque, environ une heure
DEBUT="$(date +%s)"

fin() { echo; echo "RESULTAT : $1"; exit "$2"; }
[ "${REGAM_ESSAI:-0}" = 1 ] || [ "$(id -u)" = 0 ] || { echo "lance ce script en root (ou avec sudo)" >&2; fin "ECHEC - droits insuffisants" 1; }
CODE="$(git rev-parse --show-toplevel 2>/dev/null)" || { echo "lance ce script depuis le dossier du code (cd /opt/regam)" >&2; fin "ECHEC - mauvais dossier" 1; }
cd "$CODE"

etat() { python3 - "$RPC_PORT" "$1" <<'PY' 2>/dev/null || echo ""
import json, sys, urllib.request
s = json.load(urllib.request.urlopen(f"http://127.0.0.1:{sys.argv[1]}/status", timeout=5))
print(s.get(sys.argv[2], ""))
PY
}
hauteur() { local h; h="$(etat height)"; echo "${h:-0}"; }
avance() {   # la hauteur monte-t-elle en moins de $1 secondes ?
  local h0 h1 t=0; h0="$(hauteur)"
  while [ "$t" -lt "$1" ]; do sleep 3; t=$((t + 3)); h1="$(hauteur)"; [ "$h1" -gt "$h0" ] && return 0; done
  return 1
}
pid_validateur() { systemctl show -p MainPID --value "$SERVICE" 2>/dev/null || echo 0; }
attendre_api() {
  # La relecture n'ouvre l'API qu'a la fin : depuis le point de reprise, quelques secondes ;
  # depuis la genese, environ 3 ms par bloc sur le serveur de Paris (454 039 blocs en
  # 1 317 s, 16 decembre 2026), plus sur un petit serveur. Tant que le meme programme
  # tourne, c'est une relecture en cours. Un echec : le service s'arrete, ou systemd le
  # relance (un autre programme), ou le delai est depasse.
  local t=0 pid0 pid
  sleep 2
  pid0="$(pid_validateur)"
  while [ "$t" -lt "$ATTENTE_API" ]; do
    [ "$(hauteur)" -gt 0 ] && return 0
    if ! systemctl is-active --quiet "$SERVICE" 2>/dev/null; then
      echo "le service $SERVICE s'est arrete pendant la relecture"; return 1
    fi
    pid="$(pid_validateur)"
    if [ "$pid" != "$pid0" ]; then
      echo "le validateur a ete relance par systemd pendant la relecture (programme $pid0, puis $pid) : il est tombe"; return 1
    fi
    if [ "$t" -gt 0 ] && [ $((t % 60)) = 0 ]; then
      echo "relecture en cours : $((t / 60)) min (le meme programme tourne, $pid)"
    fi
    sleep 5; t=$((t + 5))
  done
  echo "relecture plus longue que $ATTENTE_API s"; return 1
}
relancer() {
  $RELANCE || return 1
  local s
  for s in regam-public regam-mineur; do
    if systemctl is-enabled --quiet "$s" 2>/dev/null; then systemctl restart "$s" && echo "$s relance"; fi
  done
}
# Les hauteurs d'activation des regles de la version en place, pour la genese de cette
# chaine : « regle=hauteur » separees par des espaces.
regles() { python3 - "$1" <<'PY' 2>/dev/null || echo "?"
import sys
from regam.upgrades import activation_heights
table = activation_heights(bytes.fromhex(sys.argv[1]))
print(" ".join(f"{rule}={height}" for rule, height in sorted(table.items())))
PY
}
# Le premier bloc ou deux tables different : l'une applique une regle, l'autre pas.
# Rien si elles sont identiques ; « 1 » si l'une des deux est illisible (prudence).
divergence() { python3 - "$1" "$2" <<'PY'
import sys
def table(text):
    return dict(item.split("=") for item in text.split()) if text != "?" else None
old, new = table(sys.argv[1]), table(sys.argv[2])
if old is None or new is None:
    print(1)
else:
    differ = [min(int(old.get(r, 1 << 62)), int(new.get(r, 1 << 62)))
              for r in set(old) | set(new) if old.get(r) != new.get(r)]
    print(min(differ) if differ else "")
PY
}

# Les verifications qui lisent l'API : le quorum, la reference, les votes.
controle() { python3 - "$RPC_PORT" "$@" <<'PY'
import json, sys, time, urllib.request

port, what, args = sys.argv[1], sys.argv[2], sys.argv[3:]
LOCAL = f"http://127.0.0.1:{port}"
WINDOW = 20                      # blocs regardes

def get(base, path, timeout=8):
    return json.load(urllib.request.urlopen(base + path, timeout=timeout))

def quorum(total):               # regam/consensus.py : plus des deux tiers
    return total * 2 // 3 + 1

def recent_signers(base, height):
    """Who signed each of the last WINDOW final blocks, late votes included (a vote that
    came after the block was final is carried by the next block: /block shows both)."""
    seen = []
    for h in range(max(1, height - WINDOW), height):
        seen.append(set(get(base, f"/block/{h}")["signers"]))
    return seen

if what == "quorum":
    # Si ce validateur s'arrete pour la mise a jour, ceux qui votent en ce moment
    # gardent-ils le quorum ? Un validateur « vote en ce moment » s'il signe au moins
    # la moitie des WINDOW derniers blocs.
    me = args[0]
    st = get(LOCAL, "/status")
    committee = {v["address"]: v["votes"] for v in get(LOCAL, "/validators")["validators"]}
    total, need = sum(committee.values()), quorum(sum(committee.values()))
    seen = recent_signers(LOCAL, st["height"])
    active = {a for a in committee if sum(a in s for s in seen) * 2 >= len(seen)}
    others = sum(n for a, n in committee.items() if a in active and a != me)
    print(f"comite : {len(committee)} validateurs, {total} voix ; quorum : {need} voix")
    print(f"validateurs qui votent en ce moment : {len(active)} ; sans celui-ci : {others} voix")
    idle = sorted(a[:14] + "..." for a in committee if a not in active)
    if idle:
        print("ne votent pas en ce moment : " + ", ".join(idle))
    sys.exit(0 if others >= need else 1)

if what == "reference":
    # La meme chaine que la reference : un bloc commun, meme empreinte, meme racine d'etat.
    # Une reference en retard (une passerelle qui relit sa chaine, sur ce meme serveur)
    # n'est pas une faute de ce validateur : seul le bloc commun compte alors. Ce
    # validateur en retard de plus de 30 blocs, apres 90 s pour rattraper : echec.
    ref, end = args[0], time.time() + 90
    while True:
        try:
            theirs = get(ref, "/status", timeout=10)
            mine = get(LOCAL, "/status")
            if theirs.get("genesis_hash") != mine["genesis_hash"]:
                print(f"la reference {ref} n'est pas sur la meme chaine (genese differente)")
                sys.exit(1)
            gap = int(theirs["height"]) - mine["height"]
            if gap > 30 and time.time() < end:
                time.sleep(5)
                continue
            common = min(mine["height"], int(theirs["height"])) - 2
            if common < 1:
                print("pas encore de bloc commun : comparaison sautee")
                sys.exit(0)
            a, b = get(LOCAL, f"/block/{common}"), get(ref, f"/block/{common}", timeout=10)
        except SystemExit:
            raise
        except Exception as e:
            print(f"reference {ref} injoignable ({type(e).__name__}) : comparaison sautee")
            sys.exit(0)
        same = a["hash"] == b["hash"] and a["state_root"] == b["state_root"]
        print(f"reference {ref} : hauteur {theirs['height']} (ecart {gap:+d}) ; bloc {common} : "
              f"{'meme empreinte' if a['hash'] == b['hash'] else 'EMPREINTE DIFFERENTE'}, "
              f"{'meme racine d etat' if a['state_root'] == b['state_root'] else 'RACINE D ETAT DIFFERENTE'}")
        if gap > 30:
            print(f"ce validateur a {gap} blocs de retard sur la reference")
        elif gap < -30:
            print(f"la reference a {-gap} blocs de retard (elle relit peut-etre sa chaine) : seul le bloc commun compte")
        sys.exit(0 if same and gap <= 30 else 1)

if what == "votes":
    # Le validateur revote-t-il ? Present dans au moins 8 des 10 derniers blocs finals
    # (votes tardifs compris), dans le delai donne. Mis a l'ecart : code 3.
    me, wait = args[0], int(args[1])
    end = time.time() + wait
    while True:
        excluded = {e["address"]: e["until_epoch"] for e in get(LOCAL, "/validators")["excluded"]}
        committee = {v["address"]: v["votes"] for v in get(LOCAL, "/validators")["validators"]}
        if me in excluded:
            print(f"le validateur est mis a l'ecart jusqu'a l'epoque {excluded[me]} (absence trop longue) : "
                  "il ne vote pas avant")
            sys.exit(3)
        if me not in committee:
            print("le validateur n'est pas au comite : il ne vote pas")
            sys.exit(3)
        height = get(LOCAL, "/status")["height"]
        last = [me in get(LOCAL, f"/block/{h}")["signers"] for h in range(max(1, height - 10), height)]
        if len(last) >= 10 and sum(last) >= 8:
            print(f"au comite avec {committee[me]} voix ; sa voix est dans {sum(last)} des 10 derniers blocs "
                  "(votes tardifs compris)")
            sys.exit(0)
        if time.time() > end:
            print(f"au comite avec {committee[me]} voix, mais sa voix n'est que dans {sum(last)} des "
                  f"{len(last)} derniers blocs apres {wait} s")
            sys.exit(1)
        time.sleep(5)
PY
}
# L'adresse de ce validateur, lue dans sa cle (seule l'adresse publique est affichee).
adresse() {
  [ -n "${REGAM_ADRESSE:-}" ] && { echo "$REGAM_ADRESSE"; return; }
  [ -r "$CLE" ] || { echo ""; return; }
  python3 - "$CLE" <<'PY' 2>/dev/null || echo ""
import json, sys
from regam.crypto import KeyPair, format_address
print(format_address(KeyPair.from_seed(bytes.fromhex(json.load(open(sys.argv[1]))["private_key"])).address))
PY
}

echo "== 1/5 Etat avant la mise a jour"
[ -z "$(git status --porcelain --untracked-files=no)" ] || { git status --short --untracked-files=no; fin "ECHEC - des fichiers du code ont ete modifies sur ce serveur" 1; }
AVANT="$(git rev-parse HEAD)"
git fetch -q origin
APRES="$(git rev-parse --verify -q "$CIBLE^{commit}")" || fin "ECHEC - version inconnue : $CIBLE" 1
GENESE="$(etat genesis_hash)"; VALIDATEURS="$(etat validators)"; H0="$(hauteur)"
echo "version installee : $(git rev-parse --short "$AVANT")   version demandee : $(git rev-parse --short "$APRES")"
echo "hauteur $H0, $VALIDATEURS validateurs"
if [ "$AVANT" = "$APRES" ]; then
  avance 30 && fin "DEJA A JOUR - version $(git rev-parse --short "$AVANT"), la chaine avance" 0
  fin "DEJA A JOUR - mais la chaine n'avance pas : journalctl -u $SERVICE -n 50" 1
fi
git merge-base --is-ancestor "$AVANT" "$APRES" || fin "ECHEC - la version demandee n'est pas une suite de la version installee" 1
ADRESSE="$(adresse)"
if [ "${REGAM_FORCER:-0}" != 1 ]; then
  [ "$H0" -gt 0 ] || fin "ECHEC - le validateur ne repond pas ; rien n'a ete change (REGAM_FORCER=1 pour reparer)" 1
  avance 30 || fin "ECHEC - la chaine n'avance pas : un autre validateur est peut-etre absent ; rien n'a ete change" 1
  if [ -n "$ADRESSE" ]; then
    controle quorum "$ADRESSE" || fin "ECHEC - si ce validateur s'arrete, ceux qui votent n'ont plus le quorum : la chaine s'arreterait ; rien n'a ete change (REGAM_FORCER=1 pour passer outre)" 1
  else
    echo "pas de cle de validateur lisible ici ($CLE) : quorum et votes non verifies"
  fi
fi
# La hauteur ou en sera la chaine maintenant : au moins un bloc toutes les 2 s depuis le debut
# (les blocs durent 2,14 s en realite ; on surestime, par prudence).
hauteur_estimee() { local h; h="$(hauteur)"; local e=$(( H0 + ($(date +%s) - DEBUT) / 2 )); [ "$h" -gt "$e" ] && echo "$h" || echo "$e"; }
if [ -z "${REGAM_ATTENTE_API:-}" ]; then
  ATTENTE_API=$(( H0 * 9 / 1000 + 600 ))         # trois fois le temps mesure a Paris, plus 10 min
  [ "$ATTENTE_API" -ge 900 ] || ATTENTE_API=900
else
  ATTENTE_API="$REGAM_ATTENTE_API"
fi

echo "== 2/5 Nouvelle version"
REGLES_AVANT="$([ -n "$GENESE" ] && regles "$GENESE" || echo "?")"
git merge -q --ff-only "$APRES"
if ! VERSION="$(python3 -c 'import regam, regam.upgrades; print(regam.__version__)' 2>&1)"; then
  echo "$VERSION" | tail -5
  git reset -q --hard "$AVANT"
  fin "ECHEC - la nouvelle version ne se charge pas ; l'ancienne est restee en place, rien n'a ete relance" 1
fi
echo "code $(git rev-parse --short HEAD), version $VERSION"
REGLES_APRES="$([ -n "$GENESE" ] && regles "$GENESE" || echo "?")"
DIVERGE="$(divergence "$REGLES_AVANT" "$REGLES_APRES")"
if [ -n "$DIVERGE" ]; then
  echo "regles : la nouvelle version change la chaine a partir du bloc $DIVERGE ; avant ce bloc, les deux versions suivent la meme chaine"
  echo "         (ancienne : $REGLES_AVANT)"
  echo "         (nouvelle : $REGLES_APRES)"
fi
retour_possible() {   # l'ancienne version pourrait-elle encore suivre la chaine ?
  [ -z "$DIVERGE" ] || [ $(( $(hauteur_estimee) + MARGE_RETOUR )) -lt "$DIVERGE" ]
}

revenir() {
  if ! retour_possible; then
    echo "== Pas de retour a l'ancienne version"
    echo "la chaine est au bloc $(hauteur_estimee) environ ; a partir du bloc $DIVERGE, l'ancienne version"
    echo "$(git rev-parse --short "$AVANT") ne pourrait plus suivre la chaine. La nouvelle reste en place."
    fin "ECHEC - $1 ; RETOUR IMPOSSIBLE, a regarder maintenant : journalctl -u $SERVICE -n 80" 2
  fi
  echo "== Retour a l'ancienne version"
  git reset -q --hard "$AVANT"
  if relancer && attendre_api && avance "$ATTENTE_BLOC"; then
    fin "ECHEC - $1 ; l'ancienne version $(git rev-parse --short "$AVANT") est revenue et suit la chaine" 1
  fi
  fin "ECHEC - $1 ; le retour a l'ancienne version n'a pas suffi : journalctl -u $SERVICE -n 50" 2
}

echo "== 3/5 Relance"
relancer || revenir "le validateur ne redemarre pas"

echo "== 4/5 Relecture de la chaine (quelques secondes depuis le point de reprise ; sans lui, jusqu'a $((ATTENTE_API / 60)) min)"
attendre_api || revenir "le validateur ne rouvre pas son API"

echo "== 5/5 Verifications"
[ -z "$GENESE" ] || [ "$(etat genesis_hash)" = "$GENESE" ] || revenir "la genese a change"
CHARGEE="$(etat version)"
[ "$CHARGEE" = "$VERSION" ] || revenir "le validateur ne tourne pas la nouvelle version (il annonce « ${CHARGEE:-rien} », attendu $VERSION)"
echo "version chargee : $CHARGEE"
avance "$ATTENTE_BLOC" || revenir "le validateur ne suit pas la chaine"
if [ "$REFERENCE" != non ]; then
  controle reference "$REFERENCE" || revenir "le validateur n'est pas d'accord avec la reference $REFERENCE"
fi
if [ -n "$ADRESSE" ]; then
  set +e; controle votes "$ADRESSE" "$ATTENTE_VOTE"; VOTE=$?; set -e
  if [ "$VOTE" = 3 ]; then
    fin "ARRET - version $VERSION installee et la chaine est suivie, mais ce validateur ne vote pas (voir ci-dessus) : ne pas mettre a jour le serveur suivant avant qu'il revote" 3
  fi
  [ "$VOTE" = 0 ] || revenir "le validateur ne vote pas"
fi
H1="$(hauteur)"
echo "hauteur $H0 -> $H1, $(etat validators) validateurs, $(etat peers) pairs, jetons actifs : $(etat tokens)"
fin "REUSSI - version $VERSION ($(git rev-parse --short HEAD)), le validateur suit la chaine${ADRESSE:+ et vote}" 0
