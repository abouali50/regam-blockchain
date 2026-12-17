#!/usr/bin/env bash
# REGAM Blockchain - mise a jour d'un serveur validateur en une seule commande.
#
# Le script de la version a installer est extrait dans un fichier, verifie, puis lance
# (jamais « git show ... | bash » : une extraction ratee donnerait une entree vide, et
# bash rendrait 0 sans rien faire) :
#
#   cd /opt/regam && git fetch -q origin \
#     && git show <commit>:deploy/mise-a-jour.sh > /root/mise-a-jour.sh \
#     && [ "$(git hash-object /root/mise-a-jour.sh)" = "$(git rev-parse <commit>:deploy/mise-a-jour.sh)" ] \
#     && bash -n /root/mise-a-jour.sh && bash /root/mise-a-jour.sh <commit>
#
# <commit> : l'identifiant complet (40 caracteres). Il n'y a pas de version par defaut.
# mise-a-jour-tous.sh fait tout cela depuis un ordinateur, serveur par serveur.
#
# Un serveur a la fois. Le script :
#   1. verifie que cette machine porte un validateur (unite systemd activee), que son
#      identite est lisible (sa cle), que le service utilise bien cette cle, que le
#      processus se dit validateur exactement quand cette identite est au comite, et
#      que le noeud est sur la genese attendue (le mainnet par defaut) ;
#   2. refuse de commencer si la chaine n'avance pas, ou si l'arret de ce validateur
#      laisserait moins que le quorum (plus des deux tiers des voix) : compte sur 5
#      NOUVEAUX blocs, avec les votes que la chaine a elle-meme verifies et comptes
#      (counted_signers), pondere par les voix ; le dernier bloc examine doit aussi
#      garder le quorum sans ce validateur, et l'observation doit etre fraiche ;
#   3. installe la version demandee, verifie qu'elle se charge, compare ses regles a
#      celles de l'ancienne, prepare la relance (dependances, unite systemd) SANS
#      arreter le validateur, puis compte le quorum de nouveau, juste avant l'arret ;
#   4. relance le validateur seul, attend qu'il ait relu la chaine puis rattrape la
#      hauteur d'avant l'arret ;
#   5. verifie la version chargee, la genese, le role, que la chaine avance, l'accord
#      avec une reference recente, independante et complete, et ses votes dans 10
#      NOUVEAUX blocs, tous posterieurs a une hauteur de reprise lue et validee ;
#   6. alors seulement, relance la passerelle et le mineur, un par un, et controle
#      chacun (nouveau processus, service actif ; la passerelle : meme version, meme
#      genese, sa chaine avance) ;
#   7. controle le validateur une derniere fois, sur de nouveaux blocs ;
#   8. si le validateur ne va pas avant l'etape 6, remet l'ancienne version, SAUF si
#      l'ancienne ne pourrait plus suivre la chaine (une regle qu'elle ne connait pas
#      est active ou proche), ou si le validateur tourne et que son nouvel arret ferait
#      perdre le quorum : la nouvelle version reste alors, et le script s'arrete.
# Si la version demandee est deja installee, rien n'est relance pour le validateur : le
# script fait les memes verifications ; il relance seulement la passerelle ou le mineur
# qui attendent une relance apres un arret (codes 3, 4, 5), ou qui ne vont pas.
# Une mise a jour coupee entre l'installation du code et la relance reprend ou elle en
# etait au lancement suivant. Une connexion SSH perdue n'arrete pas le script : il va au
# bout, et tout est ecrit dans son journal (/var/log/regam/mise-a-jour.log).
#
# Il finit toujours par une ligne RESULTAT : REUSSI, DEJA A JOUR, ARRET ou ECHEC.
# Code de sortie :
#   0  reussi, ou deja a jour et tout est verifie ;
#   1  echec : l'ancienne version est en place (ou rien n'a ete change) ;
#   2  echec, a regarder tout de suite : la nouvelle version reste (retour impossible ou
#      refuse pour garder le quorum), ou le validateur ne va plus au controle final ;
#   3  arret : la version tourne et suit la chaine, mais le validateur est mis a l'ecart
#      (ou n'est plus au comite) : il ne vote pas encore ;
#   4  arret : le validateur est a jour et vote, mais la passerelle ou le mineur de cette
#      machine ne va pas (le validateur n'est pas touche) ;
#   5  arret : le validateur est a jour et vote, mais aucune reference utilisable
#      (joignable, recente, independante, complete) : la comparaison n'est pas faite.
# mise-a-jour-tous.sh s'arrete au premier code different de 0.
#
# Il ne remplace pas la verification sur une copie du mainnet (verifier-rejeu.sh),
# a faire une fois avant d'installer une version qui change les regles.
#
#   bash mise-a-jour.sh --identite   lecture seule : l'identite de ce validateur, son
#                                    siege, sa genese (pour l'inventaire du lot)
#   REGAM_RPC_PORT=26601     port de l'API locale du validateur
#   REGAM_FORCER=1           commence meme si la chaine n'avance pas ou si le quorum ne
#                            tiendrait pas (reparation) ; jamais dans un lot ; l'identite
#                            et la genese restent exigees
#   REGAM_REFERENCE="URL..." noeuds de reference, essayes dans l'ordre (defaut : la
#                            passerelle publique) ; « non » : pas de comparaison, jamais
#                            dans un lot ; « lot » : la comparaison est faite par
#                            mise-a-jour-tous.sh, entre deux serveurs
#   REGAM_GENESE=<empreinte> la genese attendue (defaut : celle du mainnet)
#   REGAM_ATTENTE_API=s      attente maximale de la relecture (defaut : selon la hauteur)
#   REGAM_MARGE_RETOUR=n     blocs de marge avant une regle nouvelle : plus pres, pas de
#                            retour automatique a l'ancienne version (defaut : 1800)
#   REGAM_PUBLIC_RPC_PORT=p  port de l'API de la passerelle (defaut : celui de sa
#                            configuration, /var/lib/regam-public/config.json, sinon 26621)
# Auteur : Aziz Mernissi
set -euo pipefail
export PYTHONDONTWRITEBYTECODE=1          # jamais un fichier .pyc d'une autre version

MAINNET=0568fed9d5d2378f056064cd9a5ba1a59536f775bf0b273016557c9d8ff16bcd
ESSAI="${REGAM_ESSAI:-0}"                 # essais isoles seulement (tests/test_mise_a_jour.py)
essai() { [ "$ESSAI" = 1 ]; }
MODE=maj
case "${1:-}" in
  --identite) MODE=identite; CIBLE="" ;;
  *) CIBLE="${1:-}" ;;
esac
LOT="${REGAM_LOT:-0}"
RPC_PORT="${REGAM_RPC_PORT:-26601}"
SERVICE=regam-validator
DONNEES="${REGAM_VALIDATOR_DATA:-/var/lib/regam-validator}"
CLE="$DONNEES/key.json"
PUBLIC_CONFIG="${REGAM_PUBLIC_DATA:-/var/lib/regam-public}/config.json"
REFERENCES="${REGAM_REFERENCE:-https://blockchain.pay212.online}"
GENESE="${REGAM_GENESE:-$MAINNET}"
ATTENTE_BLOC="${REGAM_ATTENTE_BLOC:-90}"
ATTENTE_VOTE="${REGAM_ATTENTE_VOTE:-240}"                  # secondes : revoir ses votes
MARGE_RETOUR="${REGAM_MARGE_RETOUR:-1800}"                 # une epoque, environ une heure
PAUSE_SERVICE="${REGAM_PAUSE_SERVICE:-10}"                 # un service relance tient-il ?
ATTENTE_REF="${REGAM_ATTENTE_REFERENCE:-90}"               # une reference a plus de 30 blocs
VERROU="${REGAM_VERROU:-/run/lock/regam-mise-a-jour.lock}"
JOURNAL="${REGAM_JOURNAL:-/var/log/regam/mise-a-jour.log}"
PREPARER="bash deploy/validator.sh preparer"               # tout sauf l'arret
RELANCE="bash deploy/validator.sh relancer"                # l'arret et le redemarrage
if essai; then
  PREPARER="${REGAM_PREPARER:-$PREPARER}"
  RELANCE="${REGAM_RELANCE:-$RELANCE}"
fi
AUXILIAIRES="regam-public regam-mineur"
DEBUT="$(date +%s)"
PHASE=avant
PREPARE_FAIT=0

fin() {
  trap '' INT TERM
  echo; echo "RESULTAT : $1"; exit "$2"
}

if [ "$MODE" = maj ]; then
  # Une connexion perdue (SIGHUP) n'arrete pas une mise a jour a moitie faite : le
  # script va au bout ; tout est aussi ecrit dans le journal du serveur.
  trap '' HUP
  mkdir -p "$(dirname "$JOURNAL")" 2>/dev/null || true
  exec > >(tee -p -a "$JOURNAL") 2>&1
  echo "== $(date -u '+%Y-%m-%d %H:%M:%S UTC') mise-a-jour.sh ${CIBLE:-?}"
fi

[ "$MODE" = identite ] || [[ "$CIBLE" =~ ^[0-9a-f]{40}$ ]] \
  || fin "ECHEC - version a installer : l'identifiant complet du commit (40 caracteres) est exige, pas « ${CIBLE} »" 1
essai || [ "$(id -u)" = 0 ] || { echo "lance ce script en root (ou avec sudo)" >&2; fin "ECHEC - droits insuffisants" 1; }
CODE="$(git rev-parse --show-toplevel 2>/dev/null)" || { echo "lance ce script depuis le dossier du code (cd /opt/regam)" >&2; fin "ECHEC - mauvais dossier" 1; }
cd "$CODE"
GITDIR="$(git rev-parse --absolute-git-dir)"
EN_COURS="$GITDIR/regam-maj-en-cours"            # code installe, validateur pas encore relance
EN_ATTENTE="$GITDIR/regam-maj-auxiliaires"       # « commit service » a relancer

if [ "$MODE" = maj ]; then
  if [ "$LOT" = 1 ]; then
    [ "${REGAM_FORCER:-0}" != 1 ] || fin "ECHEC - REGAM_FORCER est interdit dans une mise a jour du lot" 1
    [ "$REFERENCES" != non ] || fin "ECHEC - REGAM_REFERENCE=non est interdit dans une mise a jour du lot" 1
  else
    [ "$REFERENCES" != lot ] || fin "ECHEC - REGAM_REFERENCE=lot ne sert qu'a mise-a-jour-tous.sh" 1
  fi
  command -v flock >/dev/null || fin "ECHEC - flock est absent (paquet util-linux)" 1
  exec 9>"$VERROU" || fin "ECHEC - verrou $VERROU impossible a ouvrir" 1
  flock -n 9 || fin "ECHEC - une autre mise a jour tourne deja sur cette machine ; rien n'a ete change" 1
fi

if [ -n "${REGAM_PUBLIC_RPC_PORT:-}" ]; then
  PUBLIC_PORT="$REGAM_PUBLIC_RPC_PORT"
else
  PUBLIC_PORT="$(python3 -c "import json, sys; print(int(json.load(open(sys.argv[1]))['rpc_port']))" "$PUBLIC_CONFIG" 2>/dev/null || echo 26621)"
fi

# --- lectures : une lecture ratee n'est jamais prise pour une valeur (ni 0, ni vide) ---
lire() {   # port champ : la valeur du champ de /status ; code 1 si l'API ou le champ manque
  python3 - "$1" "$2" <<'PY' 2>/dev/null
import json, sys, urllib.request
s = json.load(urllib.request.urlopen(f"http://127.0.0.1:{sys.argv[1]}/status", timeout=5))
v = s[sys.argv[2]]
print(json.dumps(v) if isinstance(v, bool) or v is None else v)
PY
}
lire_sur() {   # la meme lecture, trois essais avant de conclure qu'elle est impossible
  local i v
  for i in 1 2 3; do
    if v="$(lire "$1" "$2")"; then echo "$v"; return 0; fi
    [ "$i" = 3 ] || sleep 2
  done
  return 1
}
hauteur_de() {   # une hauteur valide (entier positif), ou code 1
  local h; h="$(lire "$1" height)" || return 1
  [[ "$h" =~ ^[0-9]+$ ]] && [ "$h" -gt 0 ] || return 1
  echo "$h"
}
hauteur_sure() {  # trois essais avant de conclure qu'elle est illisible
  local i h
  for i in 1 2 3; do
    if h="$(hauteur_de "${1:-$RPC_PORT}")"; then echo "$h"; return 0; fi
    [ "$i" = 3 ] || sleep 2
  done
  return 1
}
avance_de() {   # deux hauteurs valides, la seconde plus haute, en moins de $2 secondes
  local h0 h1 t=0
  h0="$(hauteur_sure "$1")" || return 1
  while [ "$t" -lt "$2" ]; do
    sleep 3; t=$((t + 3))
    if h1="$(hauteur_de "$1")" && [ "$h1" -gt "$h0" ]; then return 0; fi
  done
  return 1
}
avance() { avance_de "$RPC_PORT" "$1"; }
etat() { lire "$RPC_PORT" "$1" || echo ""; }    # pour l'affichage seulement
pid_de() {
  local p; p="$(systemctl show -p MainPID --value "$1" 2>/dev/null)" || return 1
  [[ "$p" =~ ^[0-9]+$ ]] || return 1
  echo "$p"
}
# L'etat d'une unite systemd : « absente », « desactivee » ou « activee ». Une lecture
# ratee de systemd n'est jamais prise pour une unite absente : code 1.
unite() {
  local out
  out="$(systemctl show -p LoadState -p UnitFileState "$1" 2>/dev/null)" || return 1
  case "$out" in
    *LoadState=not-found*) echo absente ;;
    *LoadState=loaded*) case "$out" in *UnitFileState=enabled*) echo activee ;; *) echo desactivee ;; esac ;;
    *) return 1 ;;
  esac
}
# Le service du validateur utilise-t-il bien le dossier de la cle lue ici ?
lien_service() {
  local cmd; cmd="$(systemctl show -p ExecStart --value "$SERVICE" 2>/dev/null)" || return 1
  case "$cmd" in *"--home $DONNEES "*|*"--home $DONNEES") return 0 ;; esac
  return 1
}
attendre_service() {
  # Le service $1 rouvre-t-il son API (port $2) ? Un noeud n'ouvre son API qu'apres avoir
  # relu sa chaine : depuis son point de reprise, quelques secondes ; depuis la genese,
  # environ 3 ms par bloc sur le serveur de Paris (454 039 blocs en 1 317 s, 16 decembre
  # 2026), plus sur un petit serveur. Tant que le meme programme tourne, c'est une
  # relecture en cours. Un echec : le service s'arrete, ou systemd le relance (un autre
  # programme), ou le delai est depasse.
  local t=0 pid0 pid
  sleep 2
  pid0="$(pid_de "$1" || echo "?")"
  while [ "$t" -lt "$ATTENTE_API" ]; do
    hauteur_de "$2" >/dev/null && return 0
    if ! systemctl is-active --quiet "$1" 2>/dev/null; then
      echo "le service $1 s'est arrete pendant la relecture"; return 1
    fi
    pid="$(pid_de "$1" || echo "?")"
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
# Les hauteurs d'activation des regles d'une version, pour la genese attendue :
# « regle=hauteur » separees par des espaces ; « ? » si la table est illisible. La
# version est lue dans git, a part, sans toucher au code en place.
regles_de() {
  local tmp out
  tmp="$(mktemp -d)"
  if git archive "$1" regam 2>/dev/null | tar -x -C "$tmp" 2>/dev/null; then
    out="$(cd "$tmp" && python3 -B - "$GENESE" <<'PY' 2>/dev/null
import sys
from regam.upgrades import activation_heights
table = activation_heights(bytes.fromhex(sys.argv[1]))
print(" ".join(f"{rule}={height}" for rule, height in sorted(table.items())))
PY
)" || out="?"
  else
    out="?"
  fi
  rm -rf "$tmp"
  echo "${out:-?}"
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

# Les verifications qui lisent l'API. Codes : 0 bon ; 1 non ; 3 mis a l'ecart (ou plus
# au comite apres la relance) ; 5 aucune reference utilisable ; 6 erreur de CE
# validateur (son API ne repond pas, ou mal), jamais confondue avec une reference absente ;
# 7 identite inconnue du comite ; 8 role du processus incoherent avec l'identite.
controle() { python3 - "$RPC_PORT" "$@" <<'PY'
import json, sys, time, urllib.request

port, what, args = sys.argv[1], sys.argv[2], sys.argv[3:]
LOCAL = f"http://127.0.0.1:{port}"
USED = set()                      # « counted » ou « signers » : la source des votes lus


class Local(Exception):
    """This validator's own API failed or answered badly: never taken for a missing reference."""


def get(base, path, timeout=8):
    return json.load(urllib.request.urlopen(base + path, timeout=timeout))


def local(path, need=()):
    last = None
    for attempt in range(3):
        try:
            data = get(LOCAL, path)
            missing = [k for k in need if k not in data]
            if missing:
                raise KeyError(",".join(missing))
            return data
        except Exception as e:     # noqa: BLE001 - toute erreur locale se dit comme telle
            last = e
            if attempt < 2:
                time.sleep(1)
    raise Local(f"{path} ({type(last).__name__}: {last})")


def positive(value, what):
    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
        raise Local(f"{what} (hauteur invalide : {value!r})")
    return value


def status():
    s = local("/status", ("height", "genesis_hash", "is_validator"))
    positive(s["height"], "/status")
    return s


def height():
    return positive(local("/status", ("height",))["height"], "/status")


def committee():
    v = local("/validators", ("validators", "excluded"))
    seats = {x["address"]: int(x["votes"]) for x in v["validators"]}
    if not seats:
        raise Local("/validators (comite vide)")
    return seats, {x["address"]: x["until_epoch"] for x in v["excluded"]}


def signers(h):
    """The votes the chain itself checked and counted for block h (counted_signers: those
    the next block carries). A node without that field (an older version) gives only the
    stored certificate, which may hold votes its check left out: said in the output."""
    b = local(f"/block/{h}", ("signers",))
    if "counted_signers" in b:
        USED.add("counted")
        return set(b["counted_signers"])
    USED.add("signers")
    return set(b["signers"])


def source():
    if USED == {"counted"}:
        return "votes comptes par la chaine"
    return "ATTENTION : votes lus dans le certificat brut (signers), ce noeud ne donne pas counted_signers"


def quorum(total):               # regam/consensus.py : plus des deux tiers
    return total * 2 // 3 + 1


def short(a):
    return a[:14] + "..." if len(a) > 17 else a


def role(me, seats, st):
    """'' when the process says it validates exactly when this identity has a seat."""
    if me in seats and st["is_validator"] is not True:
        return ("cette identite est au comite, mais le processus repond is_validator=false : "
                "il ne tient pas cette cle ou ne valide pas")
    if me not in seats and st["is_validator"] is True:
        return "le processus se dit validateur, mais cette identite n'est pas au comite : il tient une autre cle"
    return ""


def membre(me, genesis):
    st = status()
    if st["genesis_hash"] != genesis:
        print(f"ce noeud est sur la genese {st['genesis_hash'][:16]}..., pas sur la genese attendue {genesis[:16]}...")
        return 7
    seats, excluded = committee()
    if me not in seats and me not in excluded:
        print(f"identite : {short(me)} n'est pas au comite ({len(seats)} validateurs) ni mise a l'ecart : "
              "ce n'est pas la cle d'un validateur de cette chaine")
        return 7
    r = role(me, seats, st)
    if r:
        print(f"identite : {short(me)} ; {r}")
        return 8
    if me in excluded:
        print(f"identite : {short(me)}, mise a l'ecart jusqu'a l'epoque {excluded[me]} : elle ne vote pas en ce moment")
        return 3
    print(f"identite : {short(me)}, au comite avec {seats[me]} voix ; le processus valide (is_validator)")
    return 0


def quorum_check(me, wait, label, mode, observed=5):
    # Si ce validateur s'arrete maintenant, ceux qui votent gardent-ils le quorum ? Compte
    # sur `observed` NOUVEAUX blocs, produits apres le debut de ce controle, avec les votes
    # que la chaine a comptes (le bloc suivant de chacun est connu). Un validateur vote
    # s'il est dans au moins 4 de ces 5 blocs ; sans celui-ci, ils doivent avoir le quorum,
    # pondere par les voix. Le DERNIER bloc examine doit aussi l'avoir sans celui-ci : un
    # pair qui vient de s'arreter n'y est plus. L'observation doit etre fraiche (la pointe
    # au plus 3 blocs plus loin) et le comite le meme du debut a la fin ; sinon elle
    # recommence (trois fois au plus). Modes « arret-comite » et « arret-ecart » (le siege
    # au debut de la mise a jour) : le siege et le role sont aussi verifies, et une
    # identite qui a quitte le comite depuis le debut n'est pas arretee ; mode « retour » :
    # seul le quorum compte.
    for attempt in range(1, 4):
        seats, excluded = committee()
        st = status()
        if mode.startswith("arret"):
            if me not in seats and (mode == "arret-comite" or me not in excluded):
                print(f"{label} : cette identite n'est plus au comite depuis le debut de la mise a jour : "
                      "rien ne sera arrete")
                return 7
            r = role(me, seats, st)
            if r:
                print(f"{label} : {r}")
                return 8
        start = st["height"]
        end = time.time() + wait
        while height() < start + observed + 1:
            if time.time() > end:
                print(f"{label} : la chaine n'a pas produit {observed} nouveaux blocs en {wait} s : "
                      "la participation des autres ne peut pas etre demontree")
                return 1
            time.sleep(2)
        blocks = list(range(start + 1, start + observed + 1))
        seen = [signers(h) for h in blocks]
        seats2, excluded2 = committee()
        st2 = status()
        if (seats2, excluded2) != (seats, excluded):
            print(f"{label} : le comite a change pendant l'observation : nouvelle observation")
            continue
        if mode.startswith("arret") and role(me, seats2, st2):
            print(f"{label} : {role(me, seats2, st2)}")
            return 8
        tip = st2["height"]
        total, need = sum(seats.values()), quorum(sum(seats.values()))
        enough = -(-observed * 4 // 5)
        active = {a for a in seats if sum(a in s for s in seen) >= enough}
        others = sum(n for a, n in seats.items() if a in active and a != me)
        weights = [sum(n for a, n in seats.items() if a in s and a != me) for s in seen]
        print(f"{label} : comite : {len(seats)} validateurs, {total} voix ; quorum : {need} voix")
        print(f"  nouveaux blocs {blocks[0]} a {blocks[-1]} : {len(active)} validateurs votent "
              f"(au moins {enough} sur {observed}) ; sans celui-ci : {others} voix")
        print(f"  voix sans celui-ci, bloc par bloc : {weights} ; pointe {tip} ({source()})")
        idle = sorted(short(a) for a in seats if a not in active)
        if idle:
            print("  ne votent pas en ce moment : " + ", ".join(idle))
        if tip > blocks[-1] + 3:
            print(f"  la pointe ({tip}) a depasse de plus de 3 blocs le dernier bloc examine : "
                  "observation trop ancienne, nouvelle observation")
            continue
        if others < need:
            return 1
        if weights[-1] < need:
            gone = sorted(short(a) for a in seats if a != me and a not in seen[-1])
            print(f"  le dernier bloc examine ({blocks[-1]}) n'a que {weights[-1]} voix sans celui-ci "
                  f"(absents : {', '.join(gone)}) : nouvelle observation")
            if attempt == 3:
                return 1
            continue
        print(f"  decision a la hauteur {tip} : le quorum tient sans celui-ci")
        return 0
    print(f"{label} : pas d'observation fraiche et stable en trois essais : le quorum n'est pas demontre")
    return 1


def compare(ref, genesis, own, wait):
    # Une reference utilisable : joignable, sur la genese attendue, independante (ce n'est
    # pas un noeud de cette machine), recente (au plus 30 blocs d'ecart apres `wait`
    # secondes d'attente, 90 par defaut) et complete. Alors un bloc commun : meme empreinte, meme racine d'etat.
    # True : d'accord ; False : divergence verifiee, ou ce validateur en retard ; None :
    # reference inutilisable, on essaie la suivante.
    try:
        theirs = get(ref, "/peers", timeout=10)
        node_id = theirs["node_id"]
    except Exception as e:      # noqa: BLE001
        print(f"reference {ref} : independance non demontree (/peers : {type(e).__name__}) : inutilisable")
        return None
    if node_id in own:
        print(f"reference {ref} : c'est un noeud de cette machine (meme identite reseau) : pas independante")
        return None
    end = time.time() + wait
    while True:
        mine = status()
        if mine["genesis_hash"] != genesis:
            raise Local("/status (genese inattendue)")
        try:
            theirs = get(ref, "/status", timeout=10)
            their_height, their_genesis = theirs["height"], theirs["genesis_hash"]
        except Exception as e:  # noqa: BLE001
            print(f"reference {ref} injoignable ou reponse incomplete ({type(e).__name__})")
            return None
        if not isinstance(their_height, int) or isinstance(their_height, bool) or their_height <= 0:
            print(f"reference {ref} : hauteur invalide ({their_height!r}) : inutilisable")
            return None
        if their_genesis != genesis:
            print(f"reference {ref} : autre chaine (genese differente) : inutilisable")
            return None
        gap = their_height - mine["height"]
        if abs(gap) > 30 and time.time() < end:
            time.sleep(5)
            continue
        if gap < -30:
            print(f"reference {ref} : {-gap} blocs de retard : perimee, inutilisable")
            return None
        if gap > 30:
            print(f"ce validateur a {gap} blocs de retard sur la reference {ref}")
            return False
        common = min(mine["height"], their_height) - 2
        if common < 1:
            print(f"reference {ref} : pas encore de bloc commun : inutilisable")
            return None
        a = local(f"/block/{common}", ("hash", "state_root"))
        if not (isinstance(a["hash"], str) and a["hash"] and isinstance(a["state_root"], str) and a["state_root"]):
            raise Local(f"/block/{common} (empreinte ou racine d'etat vide)")
        try:
            b = get(ref, f"/block/{common}", timeout=10)
            b_hash, b_root = b["hash"], b["state_root"]
        except Exception as e:  # noqa: BLE001
            print(f"reference {ref} : bloc {common} illisible ou incomplet chez elle ({type(e).__name__}) : inutilisable")
            return None
        if not (isinstance(b_hash, str) and b_hash and isinstance(b_root, str) and b_root):
            print(f"reference {ref} : bloc {common} sans empreinte ou sans racine d'etat : inutilisable")
            return None
        same = a["hash"] == b_hash and a["state_root"] == b_root
        print(f"reference {ref} : hauteur {their_height} (ecart {gap:+d}) ; bloc {common} : "
              f"{'meme empreinte' if a['hash'] == b_hash else 'EMPREINTE DIFFERENTE'}, "
              f"{'meme racine d etat' if a['state_root'] == b_root else 'RACINE D ETAT DIFFERENTE'}")
        return same


def votes(me, wait, start):
    # Le validateur revote-t-il ? Present dans au moins 8 de 10 blocs, tous posterieurs a
    # la hauteur de reprise `start` (lue et validee avant), avec les votes que la chaine a
    # comptes. Des signatures plus anciennes ne prouvent rien. Mis a l'ecart ou hors du
    # comite : 3. Le processus doit se dire validateur (role).
    positive(start, "hauteur de reprise")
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
        st = status()
        r = role(me, seats, st)
        if r:
            print(r)
            return 8
        tip = st["height"]
        first = max(start + 1, tip - 10)
        got = [me in signers(h) for h in range(first, tip)]
        if len(got) >= 10 and sum(got) >= 8:
            print(f"hauteur de reprise {start} ; au comite avec {seats[me]} voix ; sa voix est dans {sum(got)} "
                  f"des 10 nouveaux blocs ({first} a {tip - 1}, votes tardifs compris ; {source()})")
            return 0
        if time.time() > end:
            if len(got) < 10:
                print(f"hauteur de reprise {start} : seulement {len(got)} nouveaux blocs apres {wait} s, il en "
                      "faut 10 : aucune preuve qu'il vote")
            else:
                print(f"hauteur de reprise {start} ; au comite avec {seats[me]} voix, mais sa voix n'est que dans "
                      f"{sum(got)} des 10 nouveaux blocs apres {wait} s ({source()})")
            return 1
        time.sleep(3)


def own_ids(ports):
    """The network identities of the nodes of this machine (validator, gateway)."""
    ids = set()
    for p in ports:
        try:
            ids.add(get(f"http://127.0.0.1:{p}", "/peers", timeout=5)["node_id"])
        except Exception:       # noqa: BLE001 - un noeud absent de cette machine
            pass
    return ids


try:
    if what == "membre":
        sys.exit(membre(args[0], args[1]))
    if what == "quorum":
        sys.exit(quorum_check(args[0], int(args[1]), args[2], args[3]))
    if what == "votes":
        sys.exit(votes(args[0], int(args[1]), int(args[2])))
    if what == "reference":
        genesis, public_port, wait, refs = args[0], args[1], int(args[2]), args[3:]
        own = own_ids([port, public_port])
        if not own:
            raise Local("/peers (identite reseau de ce validateur illisible)")
        for ref in refs:
            result = compare(ref, genesis, own, wait)
            if result is None:
                continue
            if result:
                print(f"chaine comparee avec {ref} : d'accord")
                sys.exit(0)
            sys.exit(1)
        print("comparaison non realisee : aucune reference utilisable (" + " ".join(refs) + ")")
        sys.exit(5)
except Local as e:
    print(f"erreur locale : l'API de ce validateur ne repond pas, ou mal, a {e}")
    sys.exit(6)
PY
}
# L'adresse de ce validateur, lue dans sa cle (seule l'adresse publique est affichee).
adresse() {
  if essai && [ -n "${REGAM_ADRESSE:-}" ]; then echo "$REGAM_ADRESSE"; return; fi
  [ -r "$CLE" ] || { echo ""; return; }
  python3 -B - "$CLE" <<'PY' 2>/dev/null || echo ""
import json, sys
from regam.crypto import KeyPair, format_address
print(format_address(KeyPair.from_seed(bytes.fromhex(json.load(open(sys.argv[1]))["private_key"])).address))
PY
}
quorum_tient() { controle quorum "$ADRESSE" "$ATTENTE_BLOC" "$1" "${2:-arret-$SIEGE0}"; }

# La machine, l'identite, le lien entre la cle et le service. Sort du script (ECHEC,
# code 1) si l'un manque ; rien n'a encore ete change.
identite() {
  local u
  u="$(unite "$SERVICE")" || fin "ECHEC - lecture de systemd impossible ($SERVICE) ; rien n'a ete change" 1
  if [ "$u" = absente ] && [ ! -e "$CLE" ]; then
    if [ "$(unite regam-public || echo ?)" = activee ]; then
      echo "cette machine n'a pas de validateur (service $SERVICE absent, pas de cle $CLE) :"
      echo "c'est une passerelle observatrice. Ce script ne met a jour que les validateurs."
    else
      echo "cette machine n'a pas de validateur REGAM (service $SERVICE absent, pas de cle $CLE)"
    fi
    fin "ECHEC - pas de validateur sur cette machine ; rien n'a ete change" 1
  fi
  [ "$u" = activee ] || fin "ECHEC - le service $SERVICE est $u sur cette machine ; rien n'a ete change" 1
  ADRESSE="$(adresse)"
  if [ -z "$ADRESSE" ]; then
    echo "la cle $CLE est absente ou illisible : sans l'identite du validateur, ni le quorum"
    echo "ni ses votes ne peuvent etre verifies (aucune donnee de la cle n'est affichee)"
    fin "ECHEC - identite du validateur illisible ; rien n'a ete change" 1
  fi
  lien_service || fin "ECHEC - le service $SERVICE n'utilise pas le dossier $DONNEES de la cle lue ici ; rien n'a ete change" 1
}

echo "== 1/7 Cette machine et son validateur"
identite
if [ "$MODE" = identite ]; then
  # Lecture seule, pour l'inventaire de mise-a-jour-tous.sh : une ligne, rien d'autre.
  G="$(lire_sur "$RPC_PORT" genesis_hash)" || { echo "IDENTITE ERREUR api"; exit 1; }
  [ "$G" = "$GENESE" ] || { echo "IDENTITE ERREUR genese $G"; exit 1; }
  if controle membre "$ADRESSE" "$GENESE" >/dev/null; then
    SIEGE=comite
  else
    case "$?" in 3) SIEGE=ecart ;; 7) SIEGE=absent ;; 8) SIEGE=role ;; *) SIEGE=erreur ;; esac
  fi
  echo "IDENTITE adresse=$ADRESSE siege=$SIEGE version=$(etat version) hauteur=$(etat height) commit=$(git rev-parse HEAD)"
  [ "$SIEGE" = comite ] || [ "$SIEGE" = ecart ]
  exit $?
fi

[ -z "$(git status --porcelain --untracked-files=no)" ] || { git status --short --untracked-files=no; fin "ECHEC - des fichiers du code ont ete modifies sur ce serveur" 1; }
AVANT="$(git rev-parse HEAD)"
git fetch -q origin || fin "ECHEC - git fetch a echoue ; rien n'a ete change" 1
APRES="$(git rev-parse --verify -q "$CIBLE^{commit}")" || fin "ECHEC - version inconnue : $CIBLE" 1
H0="$(hauteur_sure)" || H0=0
SIEGE0=comite
echo "version installee : $(git rev-parse --short "$AVANT")   version demandee : $(git rev-parse --short "$APRES")"
echo "hauteur $H0, $(etat validators) validateurs"
if [ "$H0" -gt 0 ]; then
  G0="$(lire_sur "$RPC_PORT" genesis_hash)" || fin "ECHEC - la genese de ce validateur est illisible (son API ne repond pas) ; rien n'a ete change" 1
  [ "$G0" = "$GENESE" ] || fin "ECHEC - ce validateur n'est pas sur la genese attendue ($GENESE) ; rien n'a ete change" 1
  controle membre "$ADRESSE" "$GENESE" && M=0 || M=$?
  case "$M" in
    0) SIEGE0=comite ;;
    3) SIEGE0=ecart ;;
    8) fin "ECHEC - le role du processus ne correspond pas a cette identite (voir ci-dessus) ; rien n'a ete change" 1 ;;
    *) fin "ECHEC - cette identite n'est pas au comite (ou l'API ne repond pas) ; rien n'a ete change" 1 ;;
  esac
elif [ "${REGAM_FORCER:-0}" = 1 ]; then
  echo "le validateur ne repond pas : sa genese et son siege seront verifies apres la relance"
fi
if [ -z "${REGAM_ATTENTE_API:-}" ]; then
  ATTENTE_API=$(( H0 * 9 / 1000 + 600 ))         # trois fois le temps mesure a Paris, plus 10 min
  [ "$ATTENTE_API" -ge 900 ] || ATTENTE_API=900
else
  ATTENTE_API="$REGAM_ATTENTE_API"
fi

# Une mise a jour coupee entre l'installation du code et la relance (le fichier
# EN_COURS dit d'ou elle venait) : elle reprend la ou elle en etait.
REPRISE_MAJ=0
if [ -f "$EN_COURS" ]; then
  read -r EC_AVANT EC_APRES < "$EN_COURS" || true
  if [ "${EC_APRES:-}" = "$AVANT" ] && [ "$AVANT" = "$APRES" ]; then
    EC_VERSION="$(lire_sur "$RPC_PORT" version)" \
      || fin "ECHEC - une mise a jour vers ce commit a ete coupee, et la version que tourne le validateur est illisible : relancer quand son API repond ; rien n'a ete change" 1
    if [ "$EC_VERSION" != "$(python3 -B -c 'import regam; print(regam.__version__)' 2>/dev/null)" ]; then
      echo "reprise : une mise a jour de $(git rev-parse --short "$EC_AVANT") vers $(git rev-parse --short "$APRES") a ete coupee avant la relance"
      AVANT="$EC_AVANT"; REPRISE_MAJ=1
    else
      rm -f "$EN_COURS"           # coupee apres la relance : tout est verifie ci-dessous
    fi
  elif [ "${EC_AVANT:-}" = "$AVANT" ] || [ "${EC_APRES:-}" = "$AVANT" ]; then
    rm -f "$EN_COURS"
  else
    fin "ECHEC - etat de mise a jour incoherent ($EN_COURS : ${EC_AVANT:-?} vers ${EC_APRES:-?}, code en place $AVANT) : a regarder" 1
  fi
fi

# Les relances de la passerelle et du mineur qui attendent, par commit.
en_attente() { [ -f "$EN_ATTENTE" ] && grep -qx "$(git rev-parse HEAD) $1" "$EN_ATTENTE"; }
noter_attente() {
  local s
  : > "$EN_ATTENTE.tmp"
  for s in $AUXILIAIRES; do
    if [ "$(unite "$s" || echo ?)" = activee ]; then echo "$1 $s" >> "$EN_ATTENTE.tmp"; fi
  done
  mv "$EN_ATTENTE.tmp" "$EN_ATTENTE"
}
retirer_attente() {
  [ -f "$EN_ATTENTE" ] || return 0
  grep -vx "$(git rev-parse HEAD) $1" "$EN_ATTENTE" > "$EN_ATTENTE.tmp" || true
  mv "$EN_ATTENTE.tmp" "$EN_ATTENTE"
}

# Verifie le validateur qui tourne : 0 tout est prouve ; 1 non (RAISON dit pourquoi) ;
# 3 mis a l'ecart ; 5 tout est prouve sauf l'accord avec une reference.
verifier() {
  local reprise="$1" quelle="$2" r v g
  g="$(lire_sur "$RPC_PORT" genesis_hash)" || { RAISON="l'API du validateur ne repond pas"; return 1; }
  [ "$g" = "$GENESE" ] || { RAISON="la genese n'est pas celle attendue"; return 1; }
  CHARGEE="$(lire_sur "$RPC_PORT" version || echo "")"
  if [ "$CHARGEE" != "$VERSION" ]; then
    RAISON="le validateur ne tourne pas $quelle (il annonce « ${CHARGEE:-rien} », attendu $VERSION)"; return 1
  fi
  echo "version chargee : $CHARGEE ; genese : ${GENESE:0:16}..."
  avance "$ATTENTE_BLOC" || { RAISON="le validateur ne suit pas la chaine"; return 1; }
  r=0
  case "$REFERENCES" in
    non) echo "pas de comparaison avec une reference (REGAM_REFERENCE=non)" ;;
    lot) echo "comparaison de chaine : faite par mise-a-jour-tous.sh, entre deux serveurs" ;;
    *)
      # shellcheck disable=SC2086
      controle reference "$GENESE" "$PUBLIC_PORT" "$ATTENTE_REF" $REFERENCES && r=0 || r=$?
      case "$r" in
        0|5) ;;
        6) RAISON="erreur locale pendant la comparaison avec la reference"; return 1 ;;
        *) RAISON="le validateur n'est pas d'accord avec la reference"; return 1 ;;
      esac ;;
  esac
  controle votes "$ADRESSE" "$ATTENTE_VOTE" "$reprise" && v=0 || v=$?
  case "$v" in
    0) ;;
    3) return 3 ;;
    6) RAISON="erreur locale pendant la verification des votes"; return 1 ;;
    8) RAISON="le processus relance ne valide pas avec cette identite"; return 1 ;;
    *) RAISON="le validateur ne vote pas"; return 1 ;;
  esac
  return "$r"
}

# Le dernier controle du validateur, apres la passerelle et le mineur : il tourne, avec
# la bonne version, sa chaine avance et il vote dans 10 nouveaux blocs.
controle_final() {
  local h v
  echo "== Controle final du validateur, apres la passerelle et le mineur"
  h="$(hauteur_sure)" || { RAISON="l'API du validateur ne repond plus"; return 1; }
  v="$(lire_sur "$RPC_PORT" version || echo "")"
  [ "$v" = "$VERSION" ] || { RAISON="le validateur annonce « ${v:-rien} », attendu $VERSION"; return 1; }
  avance "$ATTENTE_BLOC" || { RAISON="le validateur ne suit plus la chaine"; return 1; }
  controle votes "$ADRESSE" "$ATTENTE_VOTE" "$h" && v=0 || v=$?
  [ "$v" = 0 ] || { RAISON="le validateur ne vote plus"; return 1; }
}

# La passerelle et le mineur de cette machine, un par un, apres le validateur. Un service
# qui attend une relance pour ce commit est relance ; un autre est controle, et relance
# seulement s'il ne va pas. Chaque relance doit donner un nouveau processus qui tient.
# Retourne 1 si l'un d'eux ne va pas ; chacun est dit a part.
auxiliaires() {
  local s u bon=0
  for s in $AUXILIAIRES; do
    if ! u="$(unite "$s")"; then
      echo "$s : lecture de systemd impossible"; bon=1; continue
    fi
    if [ "$u" != activee ]; then echo "$s : $u sur cette machine, rien a faire"; continue; fi
    if en_attente "$s"; then
      echo "$s attend sa relance pour cette version"
      relancer_aux "$s" || bon=1
    elif aux_bon "$s"; then
      :
    else
      echo "$s ne va pas : relance de $s seul (le validateur n'est pas touche)"
      relancer_aux "$s" || bon=1
    fi
  done
  return "$bon"
}
relancer_aux() {
  local s="$1" p0 p1 p2
  p0="$(pid_de "$s" || echo 0)"
  if ! systemctl restart "$s" 2>/dev/null; then
    echo "$s ne redemarre pas (systemctl restart a echoue) : journalctl -u $s -n 50"; return 1
  fi
  sleep "$PAUSE_SERVICE"
  p1="$(pid_de "$s" || echo 0)"
  if [ "$p1" = 0 ] || [ "$p1" = "$p0" ]; then
    echo "$s : pas de nouveau processus apres la relance (avant $p0, apres $p1)"; return 1
  fi
  aux_bon "$s" || return 1
  p2="$(pid_de "$s" || echo 0)"
  if [ "$p2" != "$p1" ]; then
    echo "$s : le processus a change pendant le controle ($p1 puis $p2) : il redemarre en boucle"; return 1
  fi
  retirer_attente "$s"
}
aux_bon() {   # $1 tourne-t-il comme il faut ?
  local s="$1" v g
  if ! systemctl is-active --quiet "$s" 2>/dev/null; then
    echo "$s ne tourne pas : journalctl -u $s -n 50"; return 1
  fi
  if [ "$s" != regam-public ]; then
    echo "$s : actif (processus $(pid_de "$s" || echo ?))"; return 0
  fi
  attendre_service "$s" "$PUBLIC_PORT" || { echo "passerelle $s : son API (port $PUBLIC_PORT) ne repond pas"; return 1; }
  v="$(lire_sur "$PUBLIC_PORT" version || echo "")"; g="$(lire_sur "$PUBLIC_PORT" genesis_hash || echo "")"
  if [ "$v" != "$VERSION" ]; then echo "$s annonce la version « ${v:-rien} », attendu $VERSION"; return 1; fi
  if [ "$g" != "$GENESE" ]; then echo "$s n'est pas sur la genese attendue (${g:0:16}...)"; return 1; fi
  avance_de "$PUBLIC_PORT" "$ATTENTE_BLOC" || { echo "passerelle $s : la chaine n'avance pas chez elle"; return 1; }
  echo "passerelle $s : version $v, meme genese, hauteur $(hauteur_de "$PUBLIC_PORT" || echo ?), la chaine avance"
}
comparaison_dite() { case "$REFERENCES" in lot) echo " ; comparaison de chaine : par le lot" ;; non) echo " ; sans comparaison de chaine" ;; esac; }

if [ "$AVANT" = "$APRES" ] && [ "$REPRISE_MAJ" = 0 ]; then
  # Deja installee : le validateur n'est pas relance, tout est verifie comme apres une
  # mise a jour ; une passerelle ou un mineur qui attend sa relance la recoit.
  echo "== La version demandee est deja installee : verifications, sans relancer le validateur"
  [ "$H0" -gt 0 ] || fin "ECHEC - version deja installee, mais le validateur ne repond pas : journalctl -u $SERVICE -n 50" 1
  if ! VERSION="$(python3 -B -c 'import regam, regam.upgrades; print(regam.__version__)' 2>&1)"; then
    echo "$VERSION" | tail -5; fin "ECHEC - le code en place ne se charge pas" 1
  fi
  START="$(hauteur_sure)" || fin "ECHEC - version $VERSION deja installee, mais la hauteur du validateur est illisible ; rien n'a ete change" 1
  verifier "$START" "la version du code en place" && V=0 || V=$?
  case "$V" in
    1) fin "ECHEC - version $VERSION deja installee, mais $RAISON ; rien n'a ete change : journalctl -u $SERVICE -n 50" 1 ;;
    3) fin "ARRET - version $VERSION deja installee et la chaine est suivie, mais ce validateur ne vote pas (voir ci-dessus) : ne pas mettre a jour le serveur suivant avant qu'il revote" 3 ;;
    5) fin "ARRET - version $VERSION deja installee, le validateur vote, mais aucune reference utilisable : la comparaison n'a pas ete realisee (voir ci-dessus)" 5 ;;
  esac
  auxiliaires || fin "ARRET - version $VERSION deja installee et le validateur vote, mais un service de cette machine ne va pas (voir ci-dessus)" 4
  controle_final || fin "ECHEC - version $VERSION deja installee, mais au controle final $RAISON : journalctl -u $SERVICE -n 50" 1
  rm -f "$EN_COURS"
  fin "DEJA A JOUR - version $VERSION ($(git rev-parse --short HEAD)), le validateur suit la chaine et vote$(comparaison_dite)" 0
fi

echo "== 2/7 Avant l'arret : la chaine et le quorum"
git merge-base --is-ancestor "$AVANT" "$APRES" || fin "ECHEC - la version demandee n'est pas une suite de la version installee" 1
if [ "${REGAM_FORCER:-0}" != 1 ]; then
  [ "$H0" -gt 0 ] || fin "ECHEC - le validateur ne repond pas ; rien n'a ete change (REGAM_FORCER=1 pour reparer)" 1
  avance 30 || fin "ECHEC - la chaine n'avance pas : un autre validateur est peut-etre absent ; rien n'a ete change" 1
  quorum_tient "quorum avant la mise a jour" || fin "ECHEC - si ce validateur s'arrete, ceux qui votent n'ont plus le quorum (ou ce n'est pas demontre, ou son identite ou son role ne vont pas) : la chaine s'arreterait ; rien n'a ete change (REGAM_FORCER=1 pour passer outre, hors lot)" 1
fi
# La hauteur ou en sera la chaine maintenant : au moins un bloc toutes les 2 s depuis le debut
# (les blocs durent 2,14 s en realite ; on surestime, par prudence).
hauteur_estimee() { local h e=$(( H0 + ($(date +%s) - DEBUT) / 2 )); h="$(hauteur_de "$RPC_PORT" || echo 0)"; [ "$h" -gt "$e" ] && echo "$h" || echo "$e"; }

# Remet l'ancienne version (avant la relance : rien n'a ete arrete).
annuler() {
  git reset -q --hard "$AVANT"
  if [ "$PREPARE_FAIT" = 1 ]; then $PREPARER >/dev/null 2>&1 || echo "ATTENTION : la preparation de l'ancienne version a echoue (unite systemd) : a regarder"; fi
  rm -f "$EN_COURS"
}
interrompu() {
  trap '' INT TERM
  case "$PHASE" in
    avant) fin "ECHEC - interrompu avant tout changement ; rien n'a ete change" 1 ;;
    code) echo "interruption : remise de l'ancienne version (rien n'a ete relance)"; annuler
          fin "ECHEC - interrompu avant la relance ; l'ancienne version est remise, rien n'a ete relance" 1 ;;
    *) fin "ECHEC - interrompu pendant ou apres la relance du validateur (etape : $PHASE) : verifications non terminees ; relancer la meme commande, qui verifiera tout (journal : $JOURNAL)" 2 ;;
  esac
}
trap interrompu INT TERM

echo "== 3/7 Nouvelle version"
REGLES_AVANT="$(regles_de "$AVANT")"
PHASE=code
if [ "$REPRISE_MAJ" = 0 ]; then
  echo "$AVANT $APRES" > "$EN_COURS"
  git merge -q --ff-only "$APRES" || { annuler; fin "ECHEC - git merge a echoue ; l'ancienne version est restee en place" 1; }
fi
if ! VERSION="$(python3 -B -c 'import regam, regam.upgrades; print(regam.__version__)' 2>&1)"; then
  echo "$VERSION" | tail -5
  annuler
  fin "ECHEC - la nouvelle version ne se charge pas ; l'ancienne est restee en place, rien n'a ete relance" 1
fi
echo "code $(git rev-parse --short HEAD), version $VERSION"
REGLES_APRES="$(regles_de "$APRES")"
DIVERGE="$(divergence "$REGLES_AVANT" "$REGLES_APRES")"
if [ -n "$DIVERGE" ]; then
  echo "regles : la nouvelle version change la chaine a partir du bloc $DIVERGE ; avant ce bloc, les deux versions suivent la meme chaine"
  echo "         (ancienne : $REGLES_AVANT)"
  echo "         (nouvelle : $REGLES_APRES)"
fi
retour_possible() {   # l'ancienne version pourrait-elle encore suivre la chaine ?
  [ -z "$DIVERGE" ] || [ $(( $(hauteur_estimee) + MARGE_RETOUR )) -lt "$DIVERGE" ]
}
echo "preparation de la relance (le validateur continue de tourner)"
PREPARE_FAIT=1
if ! $PREPARER; then
  annuler
  fin "ECHEC - la preparation de la relance a echoue ; l'ancienne version est remise, rien n'a ete relance" 1
fi
if [ "${REGAM_FORCER:-0}" != 1 ] && ! quorum_tient "quorum juste avant l'arret"; then
  annuler
  fin "ECHEC - juste avant l'arret, ceux qui votent n'ont plus le quorum sans ce validateur (ou ce n'est pas demontre, ou son identite ou son role ont change) ; l'ancienne version est restee en place, rien n'a ete relance" 1
fi
H_ARRET="$(hauteur_sure)" || H_ARRET="$H0"

revenir() {
  PHASE=retour
  if ! retour_possible; then
    echo "== Pas de retour a l'ancienne version"
    echo "la chaine est au bloc $(hauteur_estimee) environ ; a partir du bloc $DIVERGE, l'ancienne version"
    echo "$(git rev-parse --short "$AVANT") ne pourrait plus suivre la chaine. La nouvelle reste en place."
    fin "ECHEC - $1 ; RETOUR IMPOSSIBLE, a regarder maintenant : journalctl -u $SERVICE -n 80" 2
  fi
  # Le validateur tourne-t-il encore ? Alors l'arreter de nouveau retire sa voix : le
  # quorum des autres est verifie d'abord, comme avant l'arret.
  if systemctl is-active --quiet "$SERVICE" 2>/dev/null && hauteur_de "$RPC_PORT" >/dev/null; then
    echo "== Avant le retour : le validateur tourne, le quorum des autres est verifie de nouveau"
    if ! quorum_tient "quorum avant le retour" retour; then
      fin "ECHEC - $1 ; RETOUR REFUSE : sans ce validateur, ceux qui votent n'auraient plus le quorum (ou ce n'est pas demontre) ; la nouvelle version reste en place, a regarder maintenant : journalctl -u $SERVICE -n 80" 2
    fi
  else
    echo "le validateur ne tourne pas (ou son API ne repond pas) : le retour ne retire aucune voix"
  fi
  echo "== Retour a l'ancienne version"
  git reset -q --hard "$AVANT"
  rm -f "$EN_ATTENTE"
  if $PREPARER && $RELANCE && attendre_api && avance "$ATTENTE_BLOC"; then
    fin "ECHEC - $1 ; l'ancienne version $(git rev-parse --short "$AVANT") est revenue et suit la chaine" 1
  fi
  fin "ECHEC - $1 ; le retour a l'ancienne version n'a pas suffi : journalctl -u $SERVICE -n 50" 2
}

echo "== 4/7 Relance du validateur (hauteur avant l'arret : $H_ARRET)"
PHASE=relance
if ! $RELANCE; then
  rm -f "$EN_COURS"; revenir "le validateur ne redemarre pas"
fi
rm -f "$EN_COURS"
noter_attente "$APRES"

echo "== 5/7 Relecture de la chaine puis verifications (quelques secondes depuis le point de reprise ; sans lui, jusqu'a $((ATTENTE_API / 60)) min)"
PHASE=verification
attendre_api || revenir "le validateur ne rouvre pas son API"
# Le rattrapage : une hauteur valide au moins egale a celle d'avant l'arret, puis la
# hauteur de reprise est lue a la pointe ; les votes se comptent apres elle.
T=0
while :; do
  if H="$(hauteur_de "$RPC_PORT")" && [ "$H" -ge "$H_ARRET" ]; then break; fi
  [ "$T" -lt "$ATTENTE_BLOC" ] || revenir "le validateur ne rattrape pas la hauteur d'avant l'arret ($H_ARRET)"
  sleep 3; T=$((T + 3))
done
REPRISE="$(hauteur_sure)" || revenir "la hauteur du validateur est illisible apres sa relance"
echo "API rouverte ; hauteur de reprise $REPRISE (au moins $H_ARRET, la hauteur d'avant l'arret)"
verifier "$REPRISE" "la nouvelle version" && V=0 || V=$?
case "$V" in
  1) revenir "$RAISON" ;;
  3) fin "ARRET - version $VERSION installee et la chaine est suivie, mais ce validateur ne vote pas (voir ci-dessus) : ne pas mettre a jour le serveur suivant avant qu'il revote ; passerelle et mineur pas encore relances (ils le seront au lancement suivant)" 3 ;;
  5) fin "ARRET - version $VERSION installee, le validateur suit la chaine et vote, mais aucune reference utilisable : la comparaison n'a pas ete realisee (voir ci-dessus) ; passerelle et mineur pas encore relances ; relancer la meme commande quand une reference repond" 5 ;;
esac

echo "== 6/7 Passerelle et mineur de cette machine"
PHASE=auxiliaires
auxiliaires || fin "ARRET - version $VERSION installee, le validateur suit la chaine et vote, mais un service de cette machine ne va pas (voir ci-dessus) ; le validateur reste sur la nouvelle version ; relancer la meme commande apres avoir regarde" 4

echo "== 7/7 Fin"
PHASE=final
controle_final || fin "ECHEC - le validateur a passe ses verifications, puis au controle final $RAISON ; rien n'est remis automatiquement, a regarder maintenant : journalctl -u $SERVICE -n 80" 2
[ "$(git rev-parse HEAD)" = "$APRES" ] || fin "ECHEC - le code en place n'est pas la version demandee" 2
echo "hauteur $H0 -> $(etat height), $(etat validators) validateurs, $(etat peers) pairs"
fin "REUSSI - version $VERSION ($(git rev-parse --short HEAD)), le validateur suit la chaine et vote$(comparaison_dite)" 0
