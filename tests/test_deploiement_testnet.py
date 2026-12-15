"""Les scripts du testnet RSVM (deploy/) : ils se lisent sans erreur, et ce qu'ils
installent pour le testnet ne porte jamais le nom d'un fichier du mainnet.
Le déroulement complet (installation, HTTPS, mise à jour, remise à zéro) a été répété
avec de faux systemd, Caddy et DNS ; ici, ce qui se vérifie sans serveur.
Author: Aziz Mernissi"""
import os
import re
import subprocess

import pytest

DEPLOY = os.path.join(os.path.dirname(__file__), "..", "deploy")


def text(name: str) -> str:
    with open(os.path.join(DEPLOY, name), encoding="utf-8") as f:
        return f.read()


@pytest.mark.parametrize("name", ["testnet-rsvm.sh", "testnet-rsvm-https.sh", "https.sh", "passerelle.sh",
                                  "testnet-robinet.sh", "valider-rust-testnet.sh"])
def test_the_script_parses(name):
    done = subprocess.run(["bash", "-n", os.path.join(DEPLOY, name)], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr


def test_the_test_network_never_takes_a_file_of_the_mainnet():
    https, gateway, update = text("testnet-rsvm-https.sh"), text("passerelle.sh"), text("testnet-rsvm.sh")
    # le site du mainnet garde son fichier par défaut ; le testnet donne le sien
    assert 'EXTRAIT="${REGAM_CADDY_EXTRAIT:-/etc/caddy/regam.caddy}"' in text("https.sh")
    assert "EXTRAIT=/etc/caddy/regam-rsvm.caddy" in https
    assert 'REGAM_CADDY_EXTRAIT="$EXTRAIT" bash "$CODE_DIR/deploy/https.sh"' in https
    # dossier, service et ports : ceux du testnet, pas ceux de la passerelle du mainnet
    mainnet = {"dir": re.search(r"^DATA_DIR=(\S+)", gateway, re.M).group(1),
               "unit": re.search(r"^UNIT=(\S+)", gateway, re.M).group(1),
               "ports": re.findall(r"_PORT:-(\d+)\}", gateway)}
    assert mainnet == {"dir": "/var/lib/regam-public", "unit": "/etc/systemd/system/regam-public.service",
                       "ports": ["26620", "26621"]}
    for script in (https, update):
        assert mainnet["unit"] not in script and "systemctl restart regam-" not in script
        assert "/var/lib/regam-rsvm-public" in script and "/etc/systemd/system/rsvm-public.service" in script
        assert re.findall(r"RSVM_PUBLIC_(?:P2P|RPC)_PORT:-(\d+)\}", script) == ["27620", "27621"]
    # le script refuse le dossier et le code du mainnet, et le nom de sa page
    assert "/var/lib/regam-public|/var/lib/regam|/var/lib/regam-validator) die" in https
    assert '[ "$CODE_DIR" != /opt/regam ] || die' in https
    assert "est deja celui de la page du mainnet" in https


def test_a_reset_takes_the_gateway_with_it():
    """Une remise à zéro change la genèse : la passerelle de l'ancienne chaîne est effacée
    avec elle, puis recréée pour la nouvelle, sinon elle resterait sur une chaîne morte."""
    update = text("testnet-rsvm.sh")
    reset = update[update.index('if [ "${RSVM_RESET:-0}" = 1 ]'):]
    reset = reset[:reset.index("\nfi\n")]
    assert "systemctl stop rsvm-public" in reset and 'rm -rf "$PUBLIC_DIR"' in reset
    assert reset.index('rm -rf "$PUBLIC_DIR"') < reset.index('rm -rf "$DATA_DIR"')
    after = update[update.index('if [ -f "$PUBLIC_UNIT" ]; then\n  if [ ! -e "$PUBLIC_DIR/config.json" ]'):]
    assert "python3 -m regam passerelle" in after[:400] and "systemctl restart rsvm-public" in after[:900]


def site(post_plus: str = "") -> str:
    """Le fichier du site que deploy/https.sh écrit, par la même substitution que lui."""
    https = text("https.sh")
    assert '-e "s#@POST_PLUS@#${POST_PLUS:+ $POST_PLUS}#g"' in https
    done = subprocess.run(
        ["bash", "-c", 'POST_PLUS="$1"; sed -e "s#@DOMAIN@#nom.exemple.com#g" -e "s#@PORT@#27621#g" '
                       '-e "s#@POST_PLUS@#${POST_PLUS:+ $POST_PLUS}#g" "$2"', "-", post_plus,
         os.path.join(DEPLOY, "caddy", "regam.caddy.in")], capture_output=True, text=True, check=True)
    return done.stdout


def test_only_the_site_of_the_test_network_lets_the_tap_through():
    """La demande au robinet d'essai (POST /faucet) ne passe que par le site du testnet.
    Le site du mainnet reste, à l'octet près, celui d'avant le robinet."""
    mainnet, testnet = site(), site("/faucet")
    assert "@" not in mainnet.replace("@transaction", "").replace("@ecriture", "")
    assert re.findall(r"^\s*path (.+)$", mainnet, re.M) == ["/tx /contract/call"]
    assert re.findall(r"^\s*path (.+)$", testnet, re.M) == ["/tx /contract/call /faucet"]
    assert "faucet" not in mainnet and testnet.replace(" /faucet", "") == mainnet
    assert 'respond "lecture seule" 403' in testnet          # toute autre écriture reste refusée
    https, rsvm, tap = text("https.sh"), text("testnet-rsvm-https.sh"), text("testnet-robinet.sh")
    assert 'POST_PLUS="${REGAM_HTTPS_POST_PLUS:-}"' in https           # rien par défaut
    # le fichier du site du mainnet ne reçoit jamais d'écriture en plus, même demandée
    assert '[ "$EXTRAIT" != /etc/caddy/regam.caddy ] \\\n    || die' in https
    assert "grep -Eq '^/[a-z0-9_-]+( /[a-z0-9_-]+)*$' || die" in https  # rien d'autre qu'un chemin simple
    for script in (rsvm, tap):
        assert "REGAM_HTTPS_POST_PLUS=/faucet" in script and "EXTRAIT=/etc/caddy/regam-rsvm.caddy" in script
    assert "REGAM_HTTPS_POST_PLUS" not in text("passerelle.sh")            # le mainnet ne le demande pas


def test_the_tap_script_keeps_away_from_the_mainnet():
    tap = text("testnet-robinet.sh")
    assert '[ "$CODE_DIR" != /opt/regam ] || die' in tap
    assert tap.count("/var/lib/regam-public|/var/lib/regam|/var/lib/regam-validator) die") == 2   # ses deux dossiers
    assert "systemctl restart rsvm-public" in tap and "restart regam-" not in tap
    assert "/etc/caddy/regam.caddy" not in tap and "/var/lib/regam-public/" not in tap
    # une clé à part : jamais la clé de la monnaie d'essai du réseau dans la configuration du nœud
    assert 'KEY="$DATA_DIR/robinet.json"' in tap and 'chmod 600 "$KEY"' in tap
    config = tap[tap.index('step "3/5'):tap.index('step "4/5')]
    assert '"$KEY"' in config and "faucet.json" not in config
    # un réseau réel : refusé avant que quoi que ce soit ne soit écrit
    real = tap.index("Faucet.allowed_on(")
    assert real < tap.index('step "1/5') and "il n'aura jamais de robinet. Rien n'a ete modifie." in tap
    # les nombres donnés sur la ligne de commande : des entiers, rien d'autre
    assert "grep -Eq '^[1-9][0-9]{0,6}$'" in tap
    assert tap.index('whole "$n" || die') < tap.index('step "1/5')
    # après une remise à zéro, la mise à jour dit de rouvrir le robinet
    update = text("testnet-rsvm.sh")
    assert "TAP_LOST=1" in update and "Pour le rouvrir : bash deploy/testnet-robinet.sh" in update


def test_a_test_chain_never_keeps_the_number_of_the_mainnet():
    """Ce qui est signé sur un réseau vaut sur tout réseau du même numéro : une chaîne
    d'essai qui porte celui du mainnet doit repartir avec le sien, et n'a pas de robinet."""
    update, tap = text("testnet-rsvm.sh"), text("testnet-robinet.sh")
    # la mise à jour : refusée avant que quoi que ce soit ne soit relancé, avec la marche à suivre
    refuse = update.index('own_number "$DATA_DIR/genesis.json" || die')
    assert refuse < update.index('compatible "$DATA_DIR/genesis.json" || die') < update.index('step "4/6')
    said = update[refuse:update.index("\n", refuse)]
    assert "porte le numero de reseau du mainnet" in said and "RSVM_RESET=1" in said
    assert "Rien n'a ete modifie." in said
    assert "from regam.upgrades import reserved_number" in update
    # une nouvelle chaîne d'essai laisse la commande tirer son numéro : elle n'en impose aucun
    init = update[update.index("python3 -m regam init"):]
    assert "--chain-id" not in init[:init.index("\n", init.index("\n") + 1)]
    assert "Numero du reseau : %s" in update
    # le robinet : jamais sur un tel réseau, et le script dit quoi faire
    assert "Faucet.allowed_on(chain.genesis_hash, chain.params.chain_id)" in tap
    case = tap[tap.index('case "$KIND" in'):tap.index('step "1/5')]
    assert "4) die" in case and "porte le numero de reseau du mainnet" in case
    assert "RSVM_RESET=1 bash deploy/testnet-rsvm.sh" in case and "*) die" in case
    assert case.count("Rien n'a ete modifie.") == 2
