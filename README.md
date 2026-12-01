# REGAM Blockchain

Blockchain Proof-of-Stake à finalité immédiate, écrite de zéro en Python.
Version 0.4.1 — le protocole complet, le réseau pair-à-pair chiffré et l'API RPC tournent et sont
testés sur un testnet local de 4 nœuds (voir « Limites » pour ce qui manque avant un mainnet).

Auteur : Aziz Mernissi

- Monnaie native : **REGAM Coin (RGC)**, 8 décimales, offre plafonnée à 1 000 000 000 RGC
- `chain_id` : 7342
- 1 dépendance : `cryptography` (Ed25519) ; Python 3.10 ou plus récent

## Démarrage

```bash
pip install cryptography pytest
pip install noiseprotocol   # facultatif : test croisé du chiffrement avec une 2e implémentation
python -m pytest            # 32 tests (dont 7 sur de vrais nœuds TCP en localhost)
python -m regam demo        # 4 validateurs simulés : transferts, panne, double-signature punie
python -m regam bench       # mesure de débit
python -m regam keygen      # nouvelle paire de clés
```

## Lancer un testnet

```bash
python -m regam init --dir testnet            # genèse, 4 clés de validateurs, faucet
python -m regam node --home testnet/node1     # un terminal par nœud (node1 … node4)
python -m regam status
python -m regam send --key testnet/faucet.json --to RG… --amount 250.5
python -m regam balance RG…
```

Un bloc est finalisé chaque seconde (`block_interval` dans `config.json`). Chaque nœud a son
dossier : `key.json` (clé du validateur), `node_key.json` (identité réseau), `config.json`,
`chain.db` (blocs), `sign_state.json` (ce que le validateur a déjà signé). Sans `key.json`,
le nœud est un simple observateur.

## Installer sur un serveur

Une seule commande, en root, sur un serveur Linux avec systemd (Ubuntu, Debian…) :

```bash
command -v git >/dev/null || apt-get install -y git
( [ -d /opt/regam/.git ] && git -C /opt/regam pull --ff-only || git clone https://github.com/abouali50/regam-blockchain.git /opt/regam ) && bash /opt/regam/deploy/install-vps.sh
```

Le script `deploy/install-vps.sh` :

- crée un utilisateur système `regam` sans droits, et le réseau dans `/var/lib/regam`
  (genèse, 4 validateurs, faucet) ;
- lance les 4 nœuds comme services `regam-node@1` … `regam-node@4`, relancés au redémarrage du
  serveur, isolés (écriture limitée à `/var/lib/regam`) et plafonnés en mémoire et en CPU ;
- ouvre les ports P2P et celui de la page d'état si un pare-feu est actif ;
- vérifie que la chaîne avance, puis affiche l'adresse de la page en direct.

Relancer la même commande met le code à jour en gardant la chaîne. Avec `REGAM_RESET=1` devant
`bash`, la chaîne est effacée et une nouvelle genèse est créée.

Ensuite, sur le serveur :

```bash
regam status
regam send --key /var/lib/regam/faucet.json --to RG… --amount 12,5
journalctl -u regam-node@1 -f
```

**Page d'état.** Le nœud 1 sert une page en direct (hauteur, validateurs, derniers blocs) sur
`http://<IP du serveur>:26601/`. Ce nœud est en lecture seule : il refuse les transactions,
qui passent par l'API locale des autres nœuds.

**Faire rejoindre une autre machine** (nœud observateur, à travers Internet). Sur le serveur
du réseau, `regam invite` affiche une invitation (une longue ligne). Puis, selon la machine :

```bash
bash /opt/regam/deploy/join-server.sh <invitation>           # autre serveur, en root
python3 -m regam join --home ~/regam-node --token <invitation>   # ordinateur
python3 -m regam node --home ~/regam-node
```

`deploy/join-server.sh` installe le nœud comme service `regam-observer`, isolé et plafonné
comme les validateurs. Le nœud observateur suit la chaîne et vérifie chaque bloc ; il n'ouvre
aucun port vers l'extérieur, il se connecte lui-même au réseau. L'invitation contient la genèse
et les pairs épinglés à leur clé réseau, aucune clé privée.

Les montants s'écrivent à la française : `100`, `12,5` ou `1 040 030 RGC`.

## Protocole réseau chiffré

Toute communication entre nœuds passe par un protocole propre à REGAM, construit sur le
*Noise Protocol Framework* (`Noise_XX_25519_ChaChaPoly_BLAKE2b`), la base de WireGuard et de
Lightning. Aucune primitive cryptographique n'est inventée ici.

| Propriété | Comment |
|---|---|
| Confidentialité | ChaCha20-Poly1305 sur chaque enregistrement ; un test relaie une connexion par un proxy espion et vérifie que ni la transaction, ni son mémo, ni les adresses n'apparaissent |
| Intégrité | Un seul bit modifié, un enregistrement rejoué ou réordonné : la connexion est coupée |
| Authentification mutuelle | Chaque nœud prouve qu'il possède sa clé réseau (X25519, `node_key.json`) |
| Anti-interception | Pairs épinglés `cléréseau@hôte:port` dans `config.json` : un serveur qui répond avec une autre clé est refusé |
| Confidentialité persistante | Clés de session issues de clés jetables : voler une clé de nœud plus tard ne déchiffre pas le trafic enregistré |
| Séparation des réseaux | Le hash de genèse est lié à la poignée de main : un nœud d'une autre chaîne ne peut pas la terminer |
| Réseau fermé (option) | `allowed_peers` : liste des clés réseau autorisées à se connecter |

L'implémentation est vérifiée par un test d'interopérabilité avec le paquet indépendant
`noiseprotocol`, dans les deux rôles. Le chiffrement protège le lien ; le registre, lui,
reste protégé par les signatures vérifiées à l'arrivée de chaque message.

API RPC (HTTP JSON) : `GET /status`, `GET /account/<adresse>`, `GET /validators`,
`GET /block/<hauteur>`, `POST /tx {"tx": "<hex>"}`.

## Ce que la chaîne reprend des blockchains existantes — et ce qu'elle corrige

| Problème connu | Où | Réponse de REGAM |
|---|---|---|
| Minage énergivore, 10 min par bloc, confirmations probabilistes | Bitcoin (PoW) | Proof-of-Stake BFT : un bloc est **final** dès que plus de 2/3 de la mise l'a signé. Pas de fork, pas d'attente de « 6 confirmations ». |
| Réorganisations de chaîne, attaque des 51 % | PoW, PoS à chaîne la plus longue | Impossible de finaliser deux blocs à la même hauteur tant que moins de 1/3 de la mise triche (règles de verrouillage Tendermint). |
| Frais imprévisibles, enchères au premier prix | Bitcoin, Ethereum avant 2021 | Frais de base calculés par le protocole (±12,5 % max par bloc selon le remplissage) et **brûlés** ; pourboire séparé pour le proposeur (modèle EIP-1559). |
| Exécution sur un seul cœur | Ethereum | Chaque transaction déclare les comptes touchés ; le bloc est découpé en vagues sans conflit, exécutables en parallèle (idée de Solana / Aptos). |
| Racine d'état recalculée sur tout l'état | chaînes naïves | Arbre de Merkle à 65 536 compartiments mis à jour seulement pour les comptes modifiés. |
| Malléabilité des transactions | Bitcoin avant SegWit | L'identifiant d'une transaction ne dépend pas de la signature ; signatures Ed25519 déterministes. |
| Rejeu d'une transaction sur une autre chaîne | Ethereum / Ethereum Classic 2016 | `chain_id` dans chaque signature + nonce strictement séquentiel par compte. |
| Deux listes de transactions pour une même racine | Bitcoin CVE-2012-2459 | Merkle avec séparation feuille/nœud, jamais de duplication du dernier élément. |
| Fonds envoyés à une adresse mal tapée | Bitcoin, Ethereum | Adresse avec somme de contrôle de 4 octets, vérifiée avant toute signature. |
| Comptes vides qui gonflent l'état | Ethereum 2016 | Les comptes vides sont supprimés automatiquement. |
| Spam du mempool | toutes | Contrôles bon marché avant la vérification de signature, file bornée par compte, éviction du moins offrant, remplacement seulement avec +10 % de pourboire. |
| « Rien à perdre » en PoS, attaques longue portée | premiers PoS | Double-signature prouvée sur la chaîne : 10 % de la mise brûlée et validateur exclu ; la mise reste saisissable pendant toute la période de retrait. |
| Arrêts de réseau par surcharge | Solana | Taille de bloc bornée, frais de base qui montent sous la charge. |
| Inflation sans limite | plusieurs | Plafond d'offre vérifié à chaque émission ; les frais de base brûlés réduisent l'offre. |
| Erreurs d'arrondi | applications en flottants | Uniquement des entiers ; l'égalité « somme des comptes = offre totale » est testée. |

## Architecture

```
regam/
  config.py       paramètres de la chaîne (hachés dans le bloc de genèse)
  codec.py        encodage binaire déterministe
  crypto.py       BLAKE2b-256, Ed25519, adresses, arbres de Merkle
  transaction.py  transfert, mise (stake), retrait de mise (unstake)
  state.py        comptes, staking, racine d'état incrémentale, journal d'annulation
  executor.py     planification en vagues sans conflit
  block.py        bloc, vote, certificat de finalité, proposition
  consensus.py    quorum 2/3, choix du proposeur pondéré par la mise
  chain.py        genèse, construction / validation / validation finale des blocs
  mempool.py      transactions en attente
  storage.py      stockage SQLite (bloc + certificat), relecture complète au démarrage
  node.py         un nœud : règles de vote du validateur, preuves de double-signature
  driver.py       consensus sur réseau réel : tours, délais, rattrapage de tour
  noise.py        canal chiffré et authentifié (Noise XX)
  p2p.py          protocole réseau : poignée de main, enregistrements chiffrés, trames
  service.py      nœud complet : gossip, synchronisation des blocs, câblage P2P/RPC
  rpc.py          API HTTP JSON
  webpage.py      page d'état en direct servie par le nœud
  network.py      réseau simulé dans un processus (démo, benchmark, tests rapides)
deploy/           installation sur serveur (script + service systemd)
tests/            32 tests
```

Vie d'un bloc : le proposeur du tour (tiré au sort selon la mise) assemble le bloc →
chaque validateur l'exécute et vérifie la racine d'état → **prevote** → à 2/3 de prevotes
les validateurs se verrouillent sur le bloc et envoient un **precommit** → à 2/3 de
precommits le bloc est final et stocké avec son certificat. Si le proposeur est absent,
le tour suivant désigne un autre proposeur.

## Mesures

Machine de test : 2 cœurs, Python 3.13, 20 000 transferts signés, blocs de 5 000 transactions.

| Mesure | Résultat |
|---|---|
| Débit d'un nœud, de l'admission à la finalité | ≈ 14 900 tx/s |
| Validation complète d'un bloc de 5 000 tx (4 validateurs, un processus) | ≈ 200 ms |
| Finalité d'un petit bloc (4 validateurs, sans latence réseau) | 7 à 10 ms |
| Transactions exécutables en même temps (par vague) | ≈ 50 |

Le goulot est la vérification des signatures (≈ 9 000 par seconde et par cœur) ; elle est
répartie sur tous les cœurs, donc le débit monte avec la machine. Ces chiffres n'incluent
pas la latence d'un vrai réseau : entre machines réelles, la finalité sera de l'ordre de la
seconde.

## Limites actuelles

- **Réseau testé en localhost seulement** (4 nœuds, panne, redémarrage, perte de quorum,
  synchronisation d'un nouveau nœud). Pas encore essayé entre machines distantes.
- Le script d'installation a été essayé de bout en bout sans systemd réel : le fichier de
  service est validé par `systemd-analyze`, mais son premier vrai lancement se fait sur le serveur.
- Les 4 validateurs installés par le script sont sur une seule machine : c'est un banc d'essai,
  pas une décentralisation.
- **Pas de protection contre la saturation** : nombre de connexions borné (64), mais pas de
  limitation de débit ni de bannissement par pair. Un pare-feu reste nécessaire.
- **Pairs fixes** (pas de découverte automatique). Un observateur du réseau voit quels nœuds
  se parlent et le volume échangé, pas le contenu.
- Le protocole chiffré suit la spécification Noise et interopère avec une implémentation de
  référence, mais **n'a pas été audité**.
- **Clés en clair sur disque** (`key.json`, droits 600) ; API sans authentification ni
  limitation de débit : n'ouvrir à Internet qu'un nœud en lecture seule (`rpc_allow_tx: false`).
- Des blocs vides sont produits en continu (et la récompense de bloc émise).
- **Python** : le planificateur parallèle est implémenté et testé, mais les vagues
  s'exécutent l'une après l'autre ; le gain multi-cœur sur l'exécution demande un portage
  du chemin critique en Rust.
- **Pas de contrats intelligents**, pas encore de couche cachée (Hidden Layer) : le champ
  `data` des transactions lui est réservé.
- Le proposeur est connu un bloc à l'avance (pas de VRF) ; un proposeur qui publie deux
  blocs n'est pas encore puni ; un validateur exclu ne peut pas revenir.
- Redémarrage = relecture de toute la chaîne (pas d'instantanés d'état).
- **Aucun audit de sécurité.** Ne pas y placer de valeur réelle en l'état.

Un point de conception à connaître : aucune chaîne n'a « tous les avantages ». Le choix fait
ici — finalité immédiate — a un prix : si plus de 1/3 de la mise est hors ligne, la chaîne
s'arrête au lieu de forker, et le nombre de validateurs se compte en centaines, pas en
dizaines de milliers.

## Suite proposée

1. Testnet sur plusieurs machines (VPS) ; limitation de débit, découverte de pairs
2. Explorateur de blocs web, portefeuille (staking inclus)
3. Hidden Layer au niveau transaction
4. VRF pour le choix du proposeur, instantanés d'état
5. Machine virtuelle de contrats (WASM)
6. Portage Rust du chemin critique, puis audit externe avant tout mainnet
