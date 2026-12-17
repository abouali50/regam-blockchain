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
#   1. verifie que cette machine porte un validateur et que son identite est lisible et
#      connue du comite (sinon il s'arrete sans rien changer : une machine sans validateur
#      est une passerelle observatrice, ce script ne la met pas a jour) ;
#   2. refuse de commencer si la chaine n'avance pas, ou si l'arret de ce validateur
#      laisserait moins que le quorum (plus des deux tiers des voix) : le quorum est
#      compte sur de NOUVEAUX blocs, produits apres le lancement du script, puis compte
#      de nouveau juste avant l'arret ;
#   3. installe la version demandee et verifie qu'elle se charge ; compare ses regles a
#      celles de l'ancienne version : a partir du premier bloc ou elles different,
#      l'ancienne version ne peut plus suivre la chaine ;
#   4. relance le validateur seul, attend qu'il ait relu la chaine (tant que le meme
#      programme tourne, c'est une relecture en cours, pas un echec) ;
#   5. verifie la version chargee, la genese, que la chaine avance, l'accord avec une
#      reference (un bloc commun : meme empreinte, meme racine d'etat), le siege au comite
#      et ses votes dans 10 NOUVEAUX blocs, tous posterieurs a sa reprise (votes tardifs
#      compris : ceux que porte le bloc suivant) ;
#   6. alors seulement, relance la passerelle et le mineur s'ils existent ici, un par un,
#      et verifie chacun (service actif ; la passerelle : meme version, meme genese, la
#      chaine avance) ;
#   7. si le validateur ne va pas, remet l'ancienne version et le dit, SAUF si l'ancienne
#      version ne connait pas une regle deja active (ou sur le point de l'etre) : elle ne
#      pourrait plus suivre la chaine ; la nouvelle reste alors en place et le script
#      s'arrete pour qu'on regarde.
# Si la version demandee est deja installee, rien n'est relance : le script fait les memes
# verifications (version chargee, genese, chaine, reference, comite, votes, services).
# Il finit toujours par une ligne RESULTAT : REUSSI, DEJA A JOUR, ARRET ou ECHEC.
# Code de sortie :
#   0  reussi, ou deja a jour et tout est verifie ;
#   1  echec : l'ancienne version est en place (ou rien n'a ete change) ;
#   2  echec, a regarder tout de suite : la nouvelle version reste (retour impossible) ;
#   3  arret : la version tourne et suit la chaine, mais le validateur est mis a l'ecart
#      (ou n'est plus au comite) : il ne vote pas encore ;
#   4  arret : le validateur est a jour et vote, mais la passerelle ou le mineur de cette
#      machine ne va pas (le validateur n'est pas touche) ;
#   5  arret : le validateur est a jour et vote, mais la comparaison avec une reference
#      n'a pas pu etre faite (aucune reference joignable) : rien n'est valide de ce cote.
# mise-a-jour-tous.sh s'arrete au premier code different de 0.
#
# Il ne remplace pas la verification sur une copie du mainnet (verifier-rejeu.sh),
# a faire une fois avant d'installer une version qui change les regles.
#
#   REGAM_RPC_PORT=26601     port de l'API locale du validateur
#   REGAM_FORCER=1           commence meme si la chaine n'avance pas ou si le quorum
#                            ne tiendrait pas (reparation) ; l'identite reste exigee
#   REGAM_REFERENCE="URL..." noeuds de reference pour comparer la chaine, essayes dans
#                            l'ordre (defaut : la passerelle publique ; « non » pour ne
#                            pas comparer, ce que le resultat dit alors)
#   REGAM_ATTENTE_API=s      attente maximale de la relecture (defaut : selon la hauteur)
#   REGAM_MARGE_RETOUR=n     blocs de marge avant une regle nouvelle : plus pres, pas de
#                            retour automatique a l'ancienne version (defaut : 1800)
#   REGAM_PUBLIC_RPC_PORT=p  port de l'API de la passerelle (defaut : celui de sa
#                            configuration, /var/lib/regam-public/config.json, sinon 26621)
# Auteur : Aziz Mernissi
set -euo pipefail

CIBLE="${1:-origin/main}"
RPC_PORT="${REGAM_RPC_PORT:-26601}"
RELANCE="${REGAM_RELANCE:-bash deploy/validator.sh}"      # remplace dans les essais
SERVICE="${REGAM_SERVICE:-regam-validator}"
CLE="${REGAM_VALIDATOR_DATA:-/var/lib/regam-validator}/key.json"
PUBLIC_CONFIG="${REGAM_PUBLIC_DATA:-/var/lib/regam-public}/config.json"
REFERENCES="${REGAM_REFERENCE:-https://blockchain.pay212.online}"
ATTENTE_BLOC="${REGAM_ATTENTE_BLOC:-90}"
ATTENTE_VOTE="${REGAM_ATTENTE_VOTE:-240}"                  # secondes : revoir ses votes
MARGE_RETOUR="${REGAM_MARGE_RETOUR:-1800}"                 # une epoque, environ une heure
PAUSE_SERVICE="${REGAM_PAUSE_SERVICE:-10}"                 # un service relance tient-il ?
AUXILIAIRES="regam-public regam-mineur"
DEBUT="$(date +%s)"

fin() { echo; echo "RESULTAT : $1"; exit "$2"; }
[ "${REGAM_ESSAI:-0}" = 1 ] || [ "$(id -u)" = 0 ] || { echo "lance ce script en root (ou avec sudo)" >&2; fin "ECHEC - droits insuffisants" 1; }
CODE="$(git rev-parse --show-toplevel 2>/dev/null)" || { echo "lance ce script depuis le dossier du code (cd /opt/regam)" >&2; fin "ECHEC - mauvais dossier" 1; }
cd "$CODE"

if [ -n "${REGAM_PUBLIC_RPC_PORT:-}" ]; then
  PUBLIC_PORT="$REGAM_PUBLIC_RPC_PORT"
else
  PUBLIC_PORT="$(python3 -c "import json, sys; print(int(json.load(open(sys.argv[1]))['rpc_port']))" "$PUBLIC_CONFIG" 2>/dev/null || echo 26621)"
fi

etat_de() { python3 - "$1" "$2" <<'PY' 2>/dev/null || echo ""
import json, sys, urllib.request
s = json.load(urllib.request.urlopen(f"http://127.0.0.1:{sys.argv[1]}/status", timeout=5))
print(s.get(sys.argv[2], ""))
PY
}
etat() { etat_de "$RPC_PORT" "$1"; }
hauteur_de() { local h; h="$(etat_de "$1" height)"; echo "${h:-0}"; }
hauteur() { hauteur_de "$RPC_PORT"; }
avance_de() {   # la hauteur lue sur le port $1 monte-t-elle en moins de $2 secondes ?
  local h0 h1 t=0; h0="$(hauteur_de "$1")"
  while [ "$t" -lt "$2" ]; do sleep 3; t=$((t + 3)); h1="$(hauteur_de "$1")"; [ "$h1" -gt "$h0" ] && return 0; done
  return 1
}
avance() { avance_de "$RPC_PORT" "$1"; }
pid_de() { systemctl show -p MainPID --value "$1" 2>/dev/null || echo 0; }
attendre_service() {
  # Le service $1 rouvre-t-il son API (port $2) ? Un noeud n'ouvre son API qu'apres avoir
  # relu sa chaine : depuis son point de reprise, quelques secondes ; depuis la genese,
  # environ 3 ms par bloc sur le serveur de Paris (454 039 blocs en 1 317 s, 16 decembre
  # 2026), plus sur un petit serveur. Tant que le meme programme tourne, c'est une
  # relecture en cours. Un echec : le service s'arrete, ou systemd le relance (un autre
  # programme), ou le delai est depasse.
  local t=0 pid0 pid
  sleep 2
  pid0="$(pid_de "$1")"
  while [ "$t" -lt "$ATTENTE_API" ]; do
    [ "$(hauteur_de "$2")" -gt 0 ] && return 0
    if ! systemctl is-active --quiet "$1" 2>/dev/null; then
      echo "le service $1 s'est arrete pendant la relecture"; return 1
    fi
    pid="$(pid_de "$1")"
    if [ "$pid" != "$pid0" ]; then
      echo "$1 a ete relance par systemd pendant la relecture (programme $pid0, puis $pid) : il est tombe"; return 1
    fi
    if [ "$t" -gt 0 ] && [ $((t % 60)) = 0 ]; then
      echo "$1 : relecture en cours, $((t / 60)) min (le meme programme tourne, $pid)"
    fi
    sleep 5; t=$((t + 5))
  done
  echo "$1 : relecture plus longue que $ATTENTE_API s"; return 1
}
attendre_api() { attendre_service "$SERVICE" "$RPC_PORT"; }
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

# Les verifications qui lisent l'API : l'identite, le quorum, la reference, les votes.
# Codes : 0 bon ; 1 non ; 3 mis a l'ecart ; 5 aucune reference joignable ; 6 erreur de CE
# validateur (son API ne repond pas), jamais confondue avec une reference absente.
controle() { python3 - "$RPC_PORT" "$@" <<'PY'
import json, sys, time, urllib.request

port, what, args = sys.argv[1], sys.argv[2], sys.argv[3:]
LOCAL = f"http://127.0.0.1:{port}"


class Local(Exception):
    """This validator's own API failed: never taken for a missing reference."""


def get(base, path, timeout=8):
    return json.load(urllib.request.urlopen(base + path, timeout=timeout))


def local(path):
    try:
        return get(LOCAL, path)
    except Exception as e:
        raise Local(f"{path} ({type(e).__name__})") from None


def quorum(total):               # regam/consensus.py : plus des deux tiers
    return total * 2 // 3 + 1


def committee():
    v = local("/validators")
    return ({x["address"]: int(x["votes"]) for x in v["validators"]},
            {x["address"]: x["until_epoch"] for x in v["excluded"]})


def signers(h):
    """Who signed block h, late votes included (a vote that came after the block was final
    is carried by the next block: /block shows both). Only read once block h+1 exists."""
    return set(local(f"/block/{h}")["signers"])


def short(a):
    return a[:14] + "..." if len(a) > 17 else a


def membre(me):
    # L'identite lue dans la cle est-elle connue du comite ? Au comite, ou mise a l'ecart
    # pour un temps (elle garde son siege) : oui. Sinon : non, rien ne sera change.
    seats, excluded = committee()
    if me in seats:
        print(f"identite : {short(me)}, au comite avec {seats[me]} voix")
        return 0
    if me in excluded:
        print(f"identite : {short(me)}, mise a l'ecart jusqu'a l'epoque {excluded[me]} : elle ne vote pas en ce moment")
        return 0
    print(f"identite : {short(me)} n'est pas au comite ({len(seats)} validateurs) ni mise a l'ecart : "
          "ce n'est pas la cle d'un validateur de cette chaine")
    return 1


def quorum_check(me, wait, label, observed=5):
    # Si ce validateur s'arrete maintenant, ceux qui votent gardent-ils le quorum ? Compte
    # sur `observed` NOUVEAUX blocs, produits apres le debut de ce controle (votes tardifs
    # compris) : un validateur vote s'il est dans au moins 4 de ces 5 blocs. Pondere par
    # les voix. Si le comite change pendant l'observation, elle recommence.
    for attempt in range(3):
        seats, _ = committee()
        start = int(local("/status")["height"])
        end = time.time() + wait
        while int(local("/status")["height"]) < start + observed + 1:
            if time.time() > end:
                print(f"{label} : la chaine n'a pas produit {observed} nouveaux blocs en {wait} s : "
                      "la participation des autres ne peut pas etre demontree")
                return 1
            time.sleep(2)
        blocks = range(start + 1, start + observed + 1)
        seen = [signers(h) for h in blocks]
        if committee()[0] != seats:
            print(f"{label} : le comite a change pendant l'observation : nouvelle observation")
            continue
        total, need = sum(seats.values()), quorum(sum(seats.values()))
        enough = -(-observed * 4 // 5)
        active = {a for a in seats if sum(a in s for s in seen) >= enough}
        others = sum(n for a, n in seats.items() if a in active and a != me)
        print(f"{label} : comite : {len(seats)} validateurs, {total} voix ; quorum : {need} voix")
        print(f"  nouveaux blocs {blocks[0]} a {blocks[-1]} : {len(active)} validateurs votent "
              f"(au moins {enough} sur {observed}) ; sans celui-ci : {others} voix")
        idle = sorted(short(a) for a in seats if a not in active)
        if idle:
            print("  ne votent pas en ce moment : " + ", ".join(idle))
        return 0 if others >= need else 1
    print(f"{label} : le comite change sans cesse : la participation ne peut pas etre demontree")
    return 1


def compare(ref):
    # La meme chaine que la reference : un bloc commun, meme empreinte, meme racine d'etat.
    # True : d'accord ; False : pas d'accord (ou ce validateur en retard de plus de 30
    # blocs apres 90 s) ; None : reference injoignable ou inutilisable, on essaie la suivante.
    # Une reference en retard (une passerelle qui relit sa chaine) n'est pas une faute de
    # ce validateur : seul le bloc commun compte alors.
    end = time.time() + 90
    while True:
        mine = local("/status")
        try:
            theirs = get(ref, "/status", timeout=10)
        except Exception as e:
            print(f"reference {ref} injoignable ({type(e).__name__})")
            return None
        if theirs.get("genesis_hash") != mine["genesis_hash"]:
            print(f"reference {ref} : autre chaine (genese differente) : inutilisable")
            return None
        gap = int(theirs["height"]) - int(mine["height"])
        if gap > 30 and time.time() < end:
            time.sleep(5)
            continue
        common = min(int(mine["height"]), int(theirs["height"])) - 2
        if common < 1:
            print(f"reference {ref} : pas encore de bloc commun : inutilisable")
            return None
        a = local(f"/block/{common}")
        try:
            b = get(ref, f"/block/{common}", timeout=10)
        except Exception as e:
            print(f"reference {ref} : bloc {common} illisible chez elle ({type(e).__name__}) : inutilisable")
            return None
        same = a["hash"] == b["hash"] and a["state_root"] == b["state_root"]
        print(f"reference {ref} : hauteur {theirs['height']} (ecart {gap:+d}) ; bloc {common} : "
              f"{'meme empreinte' if a['hash'] == b['hash'] else 'EMPREINTE DIFFERENTE'}, "
              f"{'meme racine d etat' if a['state_root'] == b['state_root'] else 'RACINE D ETAT DIFFERENTE'}")
        if gap > 30:
            print(f"ce validateur a {gap} blocs de retard sur la reference")
        elif gap < -30:
            print(f"la reference a {-gap} blocs de retard (elle relit peut-etre sa chaine) : seul le bloc commun compte")
        return same and gap <= 30


def votes(me, wait, start):
    # Le validateur revote-t-il ? Present dans au moins 8 de 10 blocs, tous posterieurs a
    # sa hauteur de reprise `start` (votes tardifs compris), dans le delai donne. Des
    # signatures plus anciennes ne prouvent rien. Mis a l'ecart ou hors du comite : 3.
    end = time.time() + wait
    while True:
        seats, excluded = committee()
        if me in excluded:
            print(f"le validateur est mis a l'ecart jusqu'a l'epoque {excluded[me]} (absence trop longue) : "
                  "il ne vote pas avant")
            return 3
        if me not in seats:
            print("le validateur n'est pas au comite : il ne vote pas")
            return 3
        height = int(local("/status")["height"])
        first = max(start + 1, height - 10)
        got = [me in signers(h) for h in range(first, height)]
        if len(got) >= 10 and sum(got) >= 8:
            print(f"hauteur de reprise {start} ; au comite avec {seats[me]} voix ; sa voix est dans {sum(got)} "
                  f"des 10 nouveaux blocs ({first} a {height - 1}, votes tardifs compris)")
            return 0
        if time.time() > end:
            if len(got) < 10:
                print(f"hauteur de reprise {start} : seulement {len(got)} nouveaux blocs apres {wait} s, il en "
                      "faut 10 : aucune preuve qu'il vote")
            else:
                print(f"hauteur de reprise {start} ; au comite avec {seats[me]} voix, mais sa voix n'est que dans "
                      f"{sum(got)} des 10 nouveaux blocs apres {wait} s")
            return 1
        time.sleep(3)


try:
    if what == "membre":
        sys.exit(membre(args[0]))
    if what == "quorum":
        sys.exit(quorum_check(args[0], int(args[1]), args[2]))
    if what == "votes":
        sys.exit(votes(args[0], int(args[1]), int(args[2])))
    if what == "reference":
        for ref in args:
            result = compare(ref)
            if result is None:
                continue
            if result:
                print(f"chaine comparee avec {ref} : d'accord")
                sys.exit(0)
            sys.exit(1)
        print("comparaison non realisee : aucune reference joignable ou utilisable (" + " ".join(args) + ")")
        sys.exit(5)
except Local as e:
    print(f"erreur locale : l'API de ce validateur ne repond pas a {e}")
    sys.exit(6)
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
validateur_ici() {
  systemctl is-enabled --quiet "$SERVICE" 2>/dev/null || systemctl is-active --quiet "$SERVICE" 2>/dev/null || [ -e "$CLE" ]
}
# Le quorum sans ce validateur, sur de nouveaux blocs ; 0 s'il tient.
quorum_tient() { controle quorum "$ADRESSE" "$ATTENTE_BLOC" "$1"; }

# Verifie le validateur qui tourne : 0 tout est prouve ; 1 non (RAISON dit pourquoi) ;
# 3 mis a l'ecart ; 5 tout est prouve sauf l'accord avec une reference (aucune joignable).
verifier() {
  local reprise="$1" quelle="$2" r v
  if [ -n "$GENESE" ] && [ "$(etat genesis_hash)" != "$GENESE" ]; then RAISON="la genese a change"; return 1; fi
  CHARGEE="$(etat version)"
  if [ "$CHARGEE" != "$VERSION" ]; then
    RAISON="le validateur ne tourne pas $quelle (il annonce « ${CHARGEE:-rien} », attendu $VERSION)"; return 1
  fi
  echo "version chargee : $CHARGEE ; genese : ${GENESE:0:16}..."
  avance "$ATTENTE_BLOC" || { RAISON="le validateur ne suit pas la chaine"; return 1; }
  r=0
  if [ "$REFERENCES" = non ]; then
    echo "pas de comparaison avec une reference (REGAM_REFERENCE=non)"
  else
    # shellcheck disable=SC2086
    controle reference $REFERENCES && r=0 || r=$?
    case "$r" in
      0|5) ;;
      6) RAISON="erreur locale pendant la comparaison avec la reference"; return 1 ;;
      *) RAISON="le validateur n'est pas d'accord avec la reference"; return 1 ;;
    esac
  fi
  controle votes "$ADRESSE" "$ATTENTE_VOTE" "$reprise" && v=0 || v=$?
  case "$v" in
    0) ;;
    3) return 3 ;;
    6) RAISON="erreur locale pendant la verification des votes"; return 1 ;;
    *) RAISON="le validateur ne vote pas"; return 1 ;;
  esac
  return "$r"
}

# La passerelle et le mineur de cette machine, un par un, apres le validateur.
# « relancer » : chacun est relance (le code a change) ; « verifier » : chacun est verifie
# et relance seulement s'il ne tourne pas ou s'il ne tourne pas la version du code en place
# (une passerelle ou un mineur ne vote pas : les relancer ne touche pas au quorum).
# Retourne 1 si l'un d'eux ne va pas ; chacun est dit a part.
auxiliaires() {
  local mode="$1" s bon=0
  for s in $AUXILIAIRES; do
    systemctl is-enabled --quiet "$s" 2>/dev/null || continue
    if [ "$mode" = verifier ] && aux_bon "$s" silence; then
      aux_bon "$s"; continue
    fi
    [ "$mode" = verifier ] && echo "$s ne tourne pas, ou pas avec la version du code en place : relance de $s seul (le validateur n'est pas touche)"
    if ! systemctl restart "$s" 2>/dev/null; then
      echo "$s ne redemarre pas (systemctl restart a echoue) : journalctl -u $s -n 50"; bon=1; continue
    fi
    sleep "$PAUSE_SERVICE"
    aux_bon "$s" || bon=1
  done
  return "$bon"
}
aux_bon() {   # $1 tourne-t-il comme il faut ? « silence » : rien n'est affiche
  local s="$1" dit="${2:-}" v g
  say() { [ -n "$dit" ] || echo "$*"; }
  if ! systemctl is-active --quiet "$s" 2>/dev/null; then
    say "$s ne tourne pas apres sa relance : journalctl -u $s -n 50"; return 1
  fi
  if [ "$s" != regam-public ]; then
    say "$s : actif"; return 0
  fi
  if [ -z "$dit" ]; then
    attendre_service "$s" "$PUBLIC_PORT" || { echo "passerelle $s : son API (port $PUBLIC_PORT) ne repond pas"; return 1; }
  elif [ "$(hauteur_de "$PUBLIC_PORT")" -le 0 ]; then
    return 1
  fi
  v="$(etat_de "$PUBLIC_PORT" version)"; g="$(etat_de "$PUBLIC_PORT" genesis_hash)"
  if [ "$v" != "$VERSION" ]; then say "$s annonce la version « ${v:-rien} », attendu $VERSION"; return 1; fi
  if [ -n "$GENESE" ] && [ "$g" != "$GENESE" ]; then say "$s n'est pas sur la meme chaine (genese ${g:0:16}...)"; return 1; fi
  [ -n "$dit" ] && return 0
  avance_de "$PUBLIC_PORT" "$ATTENTE_BLOC" || { echo "passerelle $s : la chaine n'avance pas chez elle"; return 1; }
  echo "passerelle $s : version $v, meme genese, hauteur $(hauteur_de "$PUBLIC_PORT"), la chaine avance"
}

echo "== 1/6 Cette machine et son validateur"
[ -z "$(git status --porcelain --untracked-files=no)" ] || { git status --short --untracked-files=no; fin "ECHEC - des fichiers du code ont ete modifies sur ce serveur" 1; }
AVANT="$(git rev-parse HEAD)"
git fetch -q origin
APRES="$(git rev-parse --verify -q "$CIBLE^{commit}")" || fin "ECHEC - version inconnue : $CIBLE" 1
if ! validateur_ici; then
  if systemctl is-enabled --quiet regam-public 2>/dev/null; then
    echo "cette machine n'a pas de validateur (service $SERVICE absent, pas de cle $CLE) :"
    echo "c'est une passerelle observatrice. Ce script ne met a jour que les validateurs."
  else
    echo "cette machine n'a pas de validateur REGAM (service $SERVICE absent, pas de cle $CLE)"
  fi
  fin "ECHEC - pas de validateur sur cette machine ; rien n'a ete change" 1
fi
ADRESSE="$(adresse)"
if [ -z "$ADRESSE" ]; then
  echo "la cle $CLE est absente ou illisible : sans l'identite du validateur, ni le quorum"
  echo "ni ses votes ne peuvent etre verifies (aucune donnee de la cle n'est affichee)"
  fin "ECHEC - identite du validateur illisible ; rien n'a ete change" 1
fi
GENESE="$(etat genesis_hash)"; VALIDATEURS="$(etat validators)"; H0="$(hauteur)"
echo "version installee : $(git rev-parse --short "$AVANT")   version demandee : $(git rev-parse --short "$APRES")"
echo "hauteur $H0, $VALIDATEURS validateurs"
if [ "$H0" -gt 0 ]; then
  controle membre "$ADRESSE" && M=0 || M=$?
  [ "$M" = 0 ] || fin "ECHEC - cette identite n'est pas au comite (ou l'API ne repond pas) ; rien n'a ete change" 1
elif [ "${REGAM_FORCER:-0}" = 1 ]; then
  echo "le validateur ne repond pas : son siege au comite sera verifie apres la relance"
fi
if [ -z "${REGAM_ATTENTE_API:-}" ]; then
  ATTENTE_API=$(( H0 * 9 / 1000 + 600 ))         # trois fois le temps mesure a Paris, plus 10 min
  [ "$ATTENTE_API" -ge 900 ] || ATTENTE_API=900
else
  ATTENTE_API="$REGAM_ATTENTE_API"
fi

if [ "$AVANT" = "$APRES" ]; then
  # Deja installee : rien n'est relance, tout est verifie comme apres une mise a jour.
  echo "== La version demandee est deja installee : verifications, sans rien relancer"
  [ "$H0" -gt 0 ] || fin "ECHEC - version deja installee, mais le validateur ne repond pas : journalctl -u $SERVICE -n 50" 1
  if ! VERSION="$(python3 -c 'import regam, regam.upgrades; print(regam.__version__)' 2>&1)"; then
    echo "$VERSION" | tail -5; fin "ECHEC - le code en place ne se charge pas" 1
  fi
  verifier "$(hauteur)" "la version du code en place" && V=0 || V=$?
  case "$V" in
    1) fin "ECHEC - version $VERSION deja installee, mais $RAISON ; rien n'a ete change : journalctl -u $SERVICE -n 50" 1 ;;
    3) fin "ARRET - version $VERSION deja installee et la chaine est suivie, mais ce validateur ne vote pas (voir ci-dessus) : ne pas mettre a jour le serveur suivant avant qu'il revote" 3 ;;
    5) fin "ARRET - version $VERSION deja installee, le validateur vote, mais la comparaison avec une reference n'a pas ete realisee (voir ci-dessus)" 5 ;;
  esac
  auxiliaires verifier || fin "ARRET - version $VERSION deja installee et le validateur vote, mais un service de cette machine ne va pas (voir ci-dessus)" 4
  fin "DEJA A JOUR - version $VERSION ($(git rev-parse --short HEAD)), le validateur suit la chaine et vote" 0
fi

echo "== 2/6 Avant l'arret : la chaine et le quorum"
git merge-base --is-ancestor "$AVANT" "$APRES" || fin "ECHEC - la version demandee n'est pas une suite de la version installee" 1
if [ "${REGAM_FORCER:-0}" != 1 ]; then
  [ "$H0" -gt 0 ] || fin "ECHEC - le validateur ne repond pas ; rien n'a ete change (REGAM_FORCER=1 pour reparer)" 1
  avance 30 || fin "ECHEC - la chaine n'avance pas : un autre validateur est peut-etre absent ; rien n'a ete change" 1
  quorum_tient "quorum avant la mise a jour" || fin "ECHEC - si ce validateur s'arrete, ceux qui votent n'ont plus le quorum (ou leur participation n'est pas demontree) : la chaine s'arreterait ; rien n'a ete change (REGAM_FORCER=1 pour passer outre)" 1
fi
# La hauteur ou en sera la chaine maintenant : au moins un bloc toutes les 2 s depuis le debut
# (les blocs durent 2,14 s en realite ; on surestime, par prudence).
hauteur_estimee() { local h; h="$(hauteur)"; local e=$(( H0 + ($(date +%s) - DEBUT) / 2 )); [ "$h" -gt "$e" ] && echo "$h" || echo "$e"; }

echo "== 3/6 Nouvelle version"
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
if [ "${REGAM_FORCER:-0}" != 1 ] && ! quorum_tient "quorum juste avant l'arret"; then
  git reset -q --hard "$AVANT"
  fin "ECHEC - juste avant l'arret, ceux qui votent n'ont plus le quorum sans ce validateur (ou leur participation n'est pas demontree) ; l'ancienne version est restee en place, rien n'a ete relance" 1
fi

revenir() {
  if ! retour_possible; then
    echo "== Pas de retour a l'ancienne version"
    echo "la chaine est au bloc $(hauteur_estimee) environ ; a partir du bloc $DIVERGE, l'ancienne version"
    echo "$(git rev-parse --short "$AVANT") ne pourrait plus suivre la chaine. La nouvelle reste en place."
    fin "ECHEC - $1 ; RETOUR IMPOSSIBLE, a regarder maintenant : journalctl -u $SERVICE -n 80" 2
  fi
  echo "== Retour a l'ancienne version"
  git reset -q --hard "$AVANT"
  if $RELANCE && attendre_api && avance "$ATTENTE_BLOC"; then
    fin "ECHEC - $1 ; l'ancienne version $(git rev-parse --short "$AVANT") est revenue et suit la chaine" 1
  fi
  fin "ECHEC - $1 ; le retour a l'ancienne version n'a pas suffi : journalctl -u $SERVICE -n 50" 2
}

echo "== 4/6 Relance du validateur"
$RELANCE || revenir "le validateur ne redemarre pas"

echo "== 5/6 Relecture de la chaine puis verifications (quelques secondes depuis le point de reprise ; sans lui, jusqu'a $((ATTENTE_API / 60)) min)"
attendre_api || revenir "le validateur ne rouvre pas son API"
REPRISE="$(hauteur)"
echo "API rouverte a la hauteur $REPRISE (hauteur de reprise)"
verifier "$REPRISE" "la nouvelle version" && V=0 || V=$?
case "$V" in
  1) revenir "$RAISON" ;;
  3) fin "ARRET - version $VERSION installee et la chaine est suivie, mais ce validateur ne vote pas (voir ci-dessus) : ne pas mettre a jour le serveur suivant avant qu'il revote ; passerelle et mineur pas encore relances" 3 ;;
  5) fin "ARRET - version $VERSION installee, le validateur suit la chaine et vote, mais la comparaison avec une reference n'a pas ete realisee (voir ci-dessus) : passerelle et mineur pas encore relances ; relancer la meme commande quand une reference repond" 5 ;;
esac

echo "== 6/6 Passerelle et mineur de cette machine"
auxiliaires relancer || fin "ARRET - version $VERSION installee, le validateur suit la chaine et vote, mais un service de cette machine ne va pas (voir ci-dessus) ; le validateur reste sur la nouvelle version" 4
[ "$(git rev-parse HEAD)" = "$APRES" ] || fin "ECHEC - le code en place n'est pas la version demandee" 1
H1="$(hauteur)"
echo "hauteur $H0 -> $H1, $(etat validators) validateurs, $(etat peers) pairs, jetons actifs : $(etat tokens)"
fin "REUSSI - version $VERSION ($(git rev-parse --short HEAD)), le validateur suit la chaine et vote" 0
