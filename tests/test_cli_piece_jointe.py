"""La ligne de commande joint une pièce unique (NFT) à un appel de contrat :
« regam contract-call --collection … --piece … » (règle CONTRACT_NFTS), et la même
chose imaginée par « regam contract --call ». Le marché d'exemple, de bout en bout, sur un
petit réseau. Author: Aziz Mernissi"""
import json
import os
import re

from test_cli import ROOT, free_base_port, get, procs, regam, start_node, wait_for  # noqa: F401

MARKET = os.path.join(ROOT, "docs", "exemples-rsvm", "marche-nft.rsc")
COUNTER = os.path.join(ROOT, "docs", "exemples-rsvm", "compteur.rsc")


def test_a_piece_joined_to_a_call_from_the_command_line(tmp_path, procs):
    net = str(tmp_path / "net")
    base = free_base_port(10)
    regam("init", "--dir", net, "--base-port", str(base), "--block-time-ms", "300")
    for i in range(1, 5):
        start_node(procs, os.path.join(net, f"node{i}"))
    rpc = base + 1
    url = f"http://127.0.0.1:{rpc}"
    wait_for(lambda: json.loads(get(rpc, "/status")[2])["height"] >= 3, timeout=60)
    faucet = os.path.join(net, "faucet.json")
    with open(faucet) as f:
        me = json.load(f)["address"]
    nonce = lambda: json.loads(get(rpc, f"/account/{me}")[2])["nonce"]                  # noqa: E731

    def done(*args):                       # one command that sends a transaction, and its block
        n = nonce()
        out = regam(*args, "--rpc", url, "--key", faucet).stdout
        wait_for(lambda: nonce() > n, timeout=60)
        return out

    out = done("collection-create", "--symbol", "ART", "--name", "Tableaux")
    cid = re.search(r"\b[0-9a-f]{64}\b", out).group(0)
    done("nft-mint", "--collection", cid, "--label", "Lever de soleil")
    done("nft-mint", "--collection", cid, "--label", "Nuit")
    regam("keygen", "--out", str(tmp_path / "autre.json"))
    with open(tmp_path / "autre.json") as f:
        other = json.load(f)["address"]
    done("nft-mint", "--collection", cid, "--to", other, "--label", "À un autre")
    out = done("contract-deploy", "--runtime", MARKET, "--gas", "1500000")
    market = re.search(r"adresse du contrat : (RG[0-9a-f]{72})", out).group(1)
    wait_for(lambda: get(rpc, f"/contract/{market}")[0] == 200, timeout=60)
    owner = lambda k: json.loads(get(rpc, f"/collection/{cid}/{k}")[2])["owner"]         # noqa: E731
    call = ("contract-call", "--rpc", url, "--key", faucet, "--to", market, "--script", MARKET)

    # what is refused before anything is signed, each with its reason
    for args, why in (
            (("--fn", "sell", "--params", "3rgc", "--piece", "1"), "--piece demande --collection"),
            (("--fn", "sell", "--params", "3rgc", "--collection", cid), "--collection demande --piece"),
            (("--fn", "sell", "--params", "3rgc", "--collection", cid, "--piece", "0"), "numérotées à partir de 1"),
            (("--fn", "sell", "--params", "3rgc", "--collection", cid, "--piece", "3"), "n'appartient pas à " + me),
            (("--fn", "sell", "--params", "3rgc", "--collection", cid, "--piece", "9"), ""),
            (("--fn", "withdraw", "--params", "1 1", "--collection", cid, "--piece", "1"), "n'accepte pas de pièce"),
            (("--fn", "sell", "--params", "3rgc", "--collection", cid, "--piece", "1", "--token", "ab" * 32,
              "--token-amount", "1"), ""),
    ):
        n = nonce()
        r = regam(*call, *args, check=False)
        assert r.returncode != 0 and why in r.stdout + r.stderr, (args, r.stdout + r.stderr)
        assert json.loads(get(rpc, f"/account/{me}")[2])["pending_nonce"] == n
    assert owner(1) == me and owner(2) == me

    # the reading first: the call imagined with the piece, nothing signed
    look = regam("contract", "--rpc", url, "--address", market, "--script", MARKET, "--fn", "sell",
                 "--params", "3rgc", "--from", me, "--collection", cid, "--piece", "1").stdout
    assert "appel (lecture seule) : succès" in look and owner(1) == me
    blind = regam("contract", "--rpc", url, "--address", market, "--script", MARKET, "--fn", "sell",
                  "--params", "3rgc", "--collection", cid, "--piece", "1", check=False)
    assert blind.returncode != 0 and "--collection demande --from" in blind.stdout + blind.stderr

    # sell the piece 1 for 3 RGC: it goes to the contract with the call
    out = done(*call[:1], "--to", market, "--script", MARKET, "--fn", "sell", "--params", "3rgc",
               "--collection", cid, "--piece", "1")
    assert "avec la pièce ART n° 1" in out and "revient si l'appel échoue" in out
    tx = re.search(r"transaction ([0-9a-f]{64})", out).group(1)
    wait_for(lambda: get(rpc, f"/receipt/{tx}")[0] == 200, timeout=60)
    assert json.loads(get(rpc, f"/receipt/{tx}")[2])["success"] is True
    assert owner(1) == market
    sent = [t for t in json.loads(get(rpc, f"/history/{me}")[2])["txs"] if t["kind"] == 18]
    assert len(sent) == 1 and sent[0]["joined_collection"] == cid and sent[0]["joined_piece"] == 1
    word = "0x" + cid
    price = regam("contract", "--rpc", url, "--address", market, "--script", MARKET, "--fn", "price_of",
                  "--params", f"{word} 1").stdout
    assert "soit 3 RGC si c'est un montant" in price

    # a price of zero with the piece 2: refused by the contract, the piece comes back
    out = done(*call[:1], "--to", market, "--script", MARKET, "--fn", "sell", "--params", "0",
               "--collection", cid, "--piece", "2")
    tx = re.search(r"transaction ([0-9a-f]{64})", out).group(1)
    wait_for(lambda: get(rpc, f"/receipt/{tx}")[0] == 200, timeout=60)
    assert json.loads(get(rpc, f"/receipt/{tx}")[2])["success"] is False and owner(2) == me

    # the seller takes the piece 1 back, with a plain call
    done(*call[:1], "--to", market, "--script", MARKET, "--fn", "withdraw", "--params", f"{word} 1")
    wait_for(lambda: owner(1) == me, timeout=60)

    # a contract with no function that takes a piece: the command refuses to send one there
    out = done("contract-deploy", "--runtime", COUNTER)
    counter = re.search(r"adresse du contrat : (RG[0-9a-f]{72})", out).group(1)
    r = regam("contract-call", "--rpc", url, "--key", faucet, "--to", counter, "--script", COUNTER,
              "--fn", "increment", "--collection", cid, "--piece", "2", check=False)
    assert r.returncode != 0 and "n'accepte pas de pièce" in r.stdout + r.stderr and owner(2) == me
