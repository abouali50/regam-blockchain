"""Le numéro de réseau (Params.chain_id) : il est dans chaque signature, et c'est lui seul
qui distingue un réseau d'un autre. Ce qui est signé pour un réseau vaut sur tout réseau
qui porte le même numéro. Donc : un nouveau réseau tire le sien (`regam init`), celui du
mainnet est réservé, et un réseau qui le porterait quand même n'est pas ouvert aux
visiteurs (regam/upgrades.py, NETWORK_NUMBERS ; docs/NUMERO-DE-RESEAU.md).
Author: Aziz Mernissi
"""
from __future__ import annotations

import json
import os
import re

import pytest

from regam import UNIT, KeyPair
from regam.config import Params
from regam.crypto import format_address, parse_address
from regam.mempool import Mempool, MempoolError
from regam.network import LocalNetwork
from regam.chain import BlockError
from regam.state import apply_tx
from regam.transaction import Transaction, TxError, transfer
from regam.upgrades import (ACTIVATIONS, FRESH_NUMBER_BELOW, FRESH_NUMBER_FROM, NETWORK_NUMBERS, NUMBER_MAX,
                            fresh_number, reserved_number, shares_a_real_number)
import regam.upgrades as upgrades

from test_cli import free_base_port, get, procs, regam, start_node, wait_for  # noqa: F401

MAINNET = "0568fed9d5d2378f056064cd9a5ba1a59536f775bf0b273016557c9d8ff16bcd"
T0 = 1_700_000_000_000


def small(chain_id: int) -> Params:
    return Params(chain_id=chain_id, epoch_blocks=5, committee_min=4, max_block_txs=100, puzzle_log_n=4,
                  puzzle_r=1, puzzle_bits=2, unbonding_blocks=7)


# ============================================================== les numéros réservés
def test_chaque_reseau_reel_a_son_numero_et_le_garde():
    assert set(NETWORK_NUMBERS) == set(ACTIVATIONS)              # tout réseau listé, et lui seul
    assert NETWORK_NUMBERS[MAINNET] == 7342
    assert len(set(NETWORK_NUMBERS.values())) == len(NETWORK_NUMBERS)
    assert all(1 <= n <= NUMBER_MAX for n in NETWORK_NUMBERS.values()) and NUMBER_MAX == 2 ** 32 - 1
    assert reserved_number(7342) and not reserved_number(7343) and not reserved_number(1)
    # le mainnet lui-même n'est pas « un réseau qui emprunte un numéro »
    assert shares_a_real_number(bytes.fromhex(MAINNET), 7342) is False
    assert shares_a_real_number(bytes(32), 7342) is True         # un autre réseau, le même numéro
    assert shares_a_real_number(bytes(32), 7343) is False


def test_le_numero_d_un_nouveau_reseau_est_tire_loin_des_numeros_reserves(monkeypatch):
    seen = {fresh_number() for _ in range(200)}
    assert len(seen) == 200                                      # au hasard : jamais deux fois le même ici
    assert all(FRESH_NUMBER_FROM <= n < FRESH_NUMBER_BELOW for n in seen)
    assert FRESH_NUMBER_BELOW <= 2 ** 31 and FRESH_NUMBER_FROM > max(NETWORK_NUMBERS.values())
    # les bornes du tirage
    assert fresh_number(lambda below: 0) == FRESH_NUMBER_FROM
    assert fresh_number(lambda below: below - 1) == FRESH_NUMBER_BELOW - 1
    asked = []
    fresh_number(lambda below: asked.append(below) or 0)
    assert asked == [FRESH_NUMBER_BELOW - FRESH_NUMBER_FROM]
    # un numéro réservé tombé au tirage est tiré de nouveau
    monkeypatch.setitem(upgrades.NETWORK_NUMBERS, "aa" * 32, FRESH_NUMBER_FROM + 5)
    draws = iter([5, 5, 9])
    assert fresh_number(lambda below: next(draws)) == FRESH_NUMBER_FROM + 9


# ============================================================== pourquoi : le rejeu
def test_ce_qui_est_signe_pour_un_reseau_ne_vaut_pas_sur_un_reseau_d_un_autre_numero():
    me, friend = KeyPair.generate(), KeyPair.generate()
    nets = {}
    for name, number in (("essai", 734_200_001), ("autre", 734_200_002), ("jumeau", 734_200_001)):
        p = small(number)
        nets[name] = LocalNetwork.create([10 * p.min_deposit] * 4, {me.address: 100 * UNIT}, p,
                                         timestamp_ms=T0, liquid=10 * UNIT)[0]
    p = small(734_200_001)
    tx = transfer(me, friend.address, 30 * UNIT, 0, p.base_fee * p.max_fee_multiplier, p.chain_id)
    nets["essai"].nodes[0].submit_tx(tx)                         # sur son réseau : acceptée
    # la même transaction, octet pour octet, présentée à un réseau d'un autre numéro : refusée
    again = Transaction.decode(tx.encode())
    with pytest.raises(MempoolError, match="wrong chain id"):
        nets["autre"].nodes[0].submit_tx(again)
    assert len(nets["autre"].nodes[0].mempool) == 0
    # le danger que le numéro écarte : un réseau qui porte le MÊME numéro l'accepte, et la paie
    twin = nets["jumeau"]
    twin.nodes[0].submit_tx(Transaction.decode(tx.encode()))
    for node in twin.nodes[1:]:
        node.submit_tx(Transaction.decode(tx.encode()))
    twin.mine()
    twin.step()
    assert twin.nodes[0].chain.state.committed(friend.address).balance == 30 * UNIT


def test_ni_le_mempool_ni_un_bloc_ne_prennent_ce_qui_vient_d_un_autre_reseau():
    """Même un validateur malhonnête ne fait pas passer la transaction d'un autre réseau :
    le mempool la refuse, l'exécution d'un bloc aussi, et un bloc ou un vote d'un autre
    réseau ne sont pas ceux de celui-ci."""
    me = KeyPair.generate()
    p, other = small(734_200_001), small(734_200_002)
    net = LocalNetwork.create([10 * p.min_deposit] * 4, {me.address: 100 * UNIT}, p, timestamp_ms=T0, liquid=10 * UNIT)[0]
    there = LocalNetwork.create([10 * other.min_deposit] * 4, {me.address: 100 * UNIT}, other, timestamp_ms=T0, liquid=10 * UNIT)[0]
    foreign = transfer(me, KeyPair.generate().address, UNIT, 0, other.base_fee * other.max_fee_multiplier, other.chain_id)
    chain = net.nodes[0].chain
    with pytest.raises(MempoolError, match="wrong chain id"):
        Mempool(chain).add(foreign)
    before = chain.state.committed(me.address).balance
    with pytest.raises(TxError, match="wrong chain id"):
        apply_tx(chain.state, foreign, chain.next_base_fee(), chain.height + 1)
    assert chain.state.committed(me.address).balance == before
    # un bloc entier de l'autre réseau : refusé dès son en-tête
    there.mine()
    block, commit = there.step()
    assert block.header.chain_id == other.chain_id
    with pytest.raises(BlockError, match="wrong chain id"):
        chain._check_static(block)
    with pytest.raises(BlockError):                              # et ses signatures ne sont pas celles d'ici
        chain.commit_block(block, commit)
    assert chain.height == 0


# ============================================================== la commande qui crée un réseau
def number_in(directory: str) -> int:
    with open(os.path.join(directory, "genesis.json")) as f:
        return json.load(f)["params"]["chain_id"]


def test_la_commande_donne_a_chaque_reseau_son_propre_numero(tmp_path):
    numbers = []
    for i in range(3):
        net = str(tmp_path / f"net{i}")
        out = regam("init", "--dir", net, "--validators", "1").stdout
        number = number_in(net)
        said = re.search(r"Numéro de ce réseau : (\d+)\. Il est dans chaque signature", out)
        assert said and int(said.group(1)) == number
        assert FRESH_NUMBER_FROM <= number < FRESH_NUMBER_BELOW and not reserved_number(number)
        numbers.append(number)
    assert len(set(numbers)) == 3
    # un numéro choisi
    net = str(tmp_path / "choisi")
    assert "Numéro de ce réseau : 555." in regam("init", "--dir", net, "--validators", "1", "--chain-id", "555").stdout
    assert number_in(net) == 555
    net = str(tmp_path / "grand")
    regam("init", "--dir", net, "--validators", "1", "--chain-id", str(NUMBER_MAX))
    assert number_in(net) == NUMBER_MAX


def test_la_commande_refuse_le_numero_du_mainnet_avant_de_rien_ecrire(tmp_path):
    net = str(tmp_path / "net")
    done = regam("init", "--dir", net, "--validators", "1", "--chain-id", "7342", check=False)
    assert done.returncode != 0 and not os.path.exists(net)
    said = done.stdout + done.stderr
    assert "le numéro 7342 est celui du mainnet REGAM" in said and "Rien n'a été créé" in said
    for bad in ("0", "-5", str(NUMBER_MAX + 1)):
        done = regam("init", "--dir", net, "--validators", "1", "--chain-id", bad, check=False)
        assert done.returncode != 0 and not os.path.exists(net), bad
        assert "numéro de réseau refusé" in done.stdout + done.stderr
    done = regam("init", "--dir", net, "--validators", "1", "--chain-id", "sept", check=False)
    assert done.returncode != 0 and not os.path.exists(net)


def test_le_noeud_et_le_portefeuille_signent_pour_le_numero_de_leur_reseau(tmp_path, procs):
    """Rien dans la chaîne des outils ne suppose 7342 : le nœud annonce le numéro de sa
    genèse, la page du portefeuille signe pour lui, et un envoi par la commande arrive."""
    net = str(tmp_path / "net")
    base = free_base_port(4)
    regam("init", "--dir", net, "--validators", "1", "--base-port", str(base), "--block-time-ms", "300")
    number = number_in(net)
    start_node(procs, os.path.join(net, "node1"))
    rpc = base + 1
    wait_for(lambda: json.loads(get(rpc, "/status")[2])["height"] >= 2, timeout=60)
    assert json.loads(get(rpc, "/status")[2])["chain_id"] == number != 7342
    page = get(rpc, "/portefeuille")[2]
    assert f"const CHAIN_ID = {number};" in page and "const CHAIN_ID = 7342;" not in page
    dest = format_address(KeyPair.generate().address)
    regam("send", "--rpc", f"http://127.0.0.1:{rpc}", "--key", os.path.join(net, "faucet.json"),
          "--to", dest, "--amount", "3")
    wait_for(lambda: json.loads(get(rpc, f"/account/{dest}")[2])["balance"] == str(3 * UNIT), timeout=60)
    # une transaction signée pour le numéro du mainnet est refusée par ce réseau
    key = KeyPair.generate()
    status = json.loads(get(rpc, "/status")[2])
    foreign = transfer(key, parse_address(dest), UNIT, 0, 2 * int(status["base_fee"]), 7342)
    code, _, body = get(rpc, "/tx", {"tx": foreign.encode().hex()})
    assert code == 400 and "wrong chain id" in body
