"""deploy/essai-marche-nft.py : le marché de pièces uniques joué de bout en bout sur un
petit réseau local, comme sur le testnet RSVM. Author: Aziz Mernissi"""
import json
import os
import subprocess
import sys

from test_cli import ROOT, free_base_port, get, procs, regam, start_node, wait_for  # noqa: F401

SCRIPT = os.path.join(ROOT, "deploy", "essai-marche-nft.py")


def _play(*args):
    return subprocess.run([sys.executable, SCRIPT, *args], cwd=ROOT, capture_output=True, text=True, timeout=300)


def test_le_marche_de_pieces_joue_sur_un_reseau(tmp_path, procs):
    net = str(tmp_path / "net")
    base = free_base_port(10)
    regam("init", "--dir", net, "--base-port", str(base), "--block-time-ms", "300")
    for i in range(1, 5):
        start_node(procs, os.path.join(net, f"node{i}"))
    rpc = base + 1
    wait_for(lambda: json.loads(get(rpc, "/status")[2])["height"] >= 3, timeout=60)
    faucet = os.path.join(net, "faucet.json")
    for _ in range(2):                              # deux fois de suite : une collection neuve à chaque fois
        out = _play("--rpc", f"http://127.0.0.1:{rpc}", "--key", faucet)
        assert out.returncode == 0, out.stdout + out.stderr
        assert "RÉUSSI : le marché de pièces uniques fonctionne sur ce testnet" in out.stdout
        for line in ("la pièce est passée au contrat", "la pièce est à l'acheteur",
                     "le vendeur a reçu exactement 5 RGC", "le contrat ne garde aucun RGC",
                     "la pièce 2 est revenue au vendeur", "la pièce 2 est toujours au vendeur"):
            assert "vérifié : " + line in out.stdout, out.stdout
        assert out.stdout.count("comme attendu") == 3 and "ÉCHEC" not in out.stdout


def test_l_essai_refuse_le_mainnet_et_un_reseau_sans_la_regle(tmp_path):
    """Lu dans le script : deux refus avant toute transaction."""
    with open(SCRIPT, encoding="utf-8") as f:
        source = f.read()
    refuse, first_tx = source.index("REFUSÉ : ceci est le mainnet"), source.index('api("/tx"')
    assert "MAINNET = 7342" in source and "if cid == MAINNET" in source
    assert source.index("REFUSÉ : ce réseau n'a pas les pièces uniques") < source.index("KeyPair.from_seed")
    assert refuse < source.index("KeyPair.from_seed") and 'api("/tx"' in source and first_tx > 0


def test_une_piece_mise_en_vente_pour_essayer_le_bouton_acheter(tmp_path, procs):
    import re
    net = str(tmp_path / "net")
    base = free_base_port(10)
    regam("init", "--dir", net, "--base-port", str(base), "--block-time-ms", "300")
    for i in range(1, 5):
        start_node(procs, os.path.join(net, f"node{i}"))
    rpc = base + 1
    url = f"http://127.0.0.1:{rpc}"
    wait_for(lambda: json.loads(get(rpc, "/status")[2])["height"] >= 3, timeout=60)
    faucet = os.path.join(net, "faucet.json")
    out = _play("--rpc", url, "--key", faucet).stdout
    coll = re.search(r"Collection : ([0-9a-f]{64})", out).group(1)
    market = re.search(r"Marché     : (RG[0-9a-f]{72})", out).group(1)
    sale = os.path.join(ROOT, "deploy", "essai-vente-nft.py")
    done = subprocess.run([sys.executable, sale, "--rpc", url, "--key", faucet, "--market", market,
                           "--collection", coll, "--price", "4"], cwd=ROOT, capture_output=True, text=True, timeout=200)
    assert done.returncode == 0 and "RÉUSSI : la pièce n° 3 est en vente au prix de 4 RGC" in done.stdout, done.stdout + done.stderr
    assert json.loads(get(rpc, f"/collection/{coll}/3")[2])["owner"] == market
    with open(sale, encoding="utf-8") as f:
        source = f.read()
    assert source.index("REFUSÉ : ceci est le mainnet") < source.index("KeyPair.from_seed")
