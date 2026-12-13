"""La commande `rsvm-essais` sur un vrai réseau local : les quatre contrats d'exemple
(séquestre, multisignature, vente de jetons, pool avec cadenas) déployés et employés par
de vraies transactions, avec tout ce qui doit réussir et tout ce qui doit être refusé.
C'est la commande que l'on lance sur un testnet pour voir les contrats vivre.
Author: Aziz Mernissi"""
import json
import os
import re

from test_cli import free_base_port, get, procs, regam, start_node, wait_for  # noqa: F401


def test_les_essais_reels_reussissent_tous_pool_compris(tmp_path, procs):
    net = str(tmp_path / "net")
    base = free_base_port(10)
    regam("init", "--dir", net, "--base-port", str(base), "--block-time-ms", "300")
    for i in range(1, 5):
        start_node(procs, os.path.join(net, f"node{i}"))
    rpc = base + 1
    url = f"http://127.0.0.1:{rpc}"
    wait_for(lambda: json.loads(get(rpc, "/status")[2])["height"] >= 2, timeout=60)
    out = regam("rsvm-essais", "--rpc", url, "--key", os.path.join(net, "faucet.json")).stdout
    assert "ÉCHEC" not in out, out
    done = re.search(r"Résultat : (\d+) vérification\(s\) réussie\(s\), (\d+) échec\(s\)", out)
    assert done and int(done.group(2)) == 0, out
    assert int(done.group(1)) == 47, out                  # 29 d'avant, 18 pour le pool
    assert "4. Pool avec cadenas" in out and "sauté" not in out
    for line in ("il revend la moitié, jetons joints à l'appel : une seule transaction",
                 "le créateur ne peut rien retirer avant la date",
                 "vendre sans joindre de jetons est refusé"):
        assert "OK      " + line in out, out
    pool = re.search(r"Pool       : (RG[0-9a-f]+)", out).group(1)
    info = json.loads(get(rpc, f"/contract/{pool}")[2])
    assert int(info["balance"]) > 5 * 10 ** 9             # les 5 RGC du créateur, et les frais restés
