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


@pytest.mark.parametrize("name", ["testnet-rsvm.sh", "testnet-rsvm-https.sh", "https.sh", "passerelle.sh"])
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
