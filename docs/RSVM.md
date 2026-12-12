# REGAM Smart Virtual Machine (RSVM) — version 0

Auteur : Aziz Mernissi — décisions du 11 décembre 2026.

La RSVM est la machine virtuelle qui exécute les contrats intelligents sur REGAM
Blockchain. Un contrat est un programme inscrit dans l'état de la chaîne ; chaque nœud
l'exécute de la même manière, instruction par instruction, et en tire le même résultat.
Cette version 0, en Python, est **l'implémentation de référence** : elle fixe le jeu
d'instructions, le prix de chaque opération, la forme du stockage et les règles d'un
appel. La version 1, en Rust, devra donner exactement les mêmes résultats sur les mêmes
programmes ; la version Python restera son juge.

## Ce qui est décidé

| Point | Décision |
|---|---|
| Nom | REGAM Smart Virtual Machine, abrégée RSVM |
| Version 0 | Python, dans le dépôt (`regam/rsvm/`), avec tests ; sert de référence |
| Version 1 | Rust, pour les validateurs, quand le design est stable ; mêmes résultats que la v0 |
| Mainnet | **jamais** avant une longue période sur un réseau de test ; la règle `CONTRACTS` n'a pas de hauteur sur le mainnet (`upgrades.py`) |
| Post-quantique | l'instruction `PQVERIFY` vérifie une signature ML-DSA-65 (FIPS 204), celle de la chaîne |
| Réentrance | interdite par construction : un contrat en cours d'exécution ne peut pas être rappelé |
| Nombres | entiers non signés de 256 bits, jamais de virgule flottante |
| Gas | 1 unité de gas = 1 nano-REGAM ; au plus 2 000 000 de gas par transaction, 8 000 000 par bloc (v0) |

## Pourquoi une machine à nous

L'EVM d'Ethereum (reprise par BNB Chain) a dix ans. Sa force est son écosystème, pas sa
conception : elle hache avec Keccak, ses jetons sont des contrats que chaque auteur
réécrit, la réentrance y est possible et a coûté des centaines de millions, et rien n'y est
post-quantique. La RSVM garde ce qui est bon (pile, mémoire, stockage, gas, numérotation
des instructions là où le sens est le même, pour que tout développeur EVM s'y retrouve) et
change ce qui doit l'être :

- **Pas de réentrance.** Un appel vers un contrat déjà sur la pile d'appels répond 0, sans
  rien faire. L'attaque de The DAO (2016) est impossible, au lieu d'être laissée à la
  vigilance de chaque auteur.
- **Payer n'est pas appeler.** `TRANSFER` envoie des REGAM sans exécuter de code chez le
  destinataire.
- **Les jetons natifs sont dans la machine.** `TOKENBAL` et `TOKENSEND` lisent et déplacent
  les jetons de REGAM (`docs/JETONS.md`) ; un contrat n'a pas à réinventer un jeton.
- **Post-quantique.** `PQVERIFY` vérifie une signature ML-DSA-65 : portefeuilles à
  plusieurs signatures, ordres délégués, preuves de consentement, sans courbe elliptique.
- **Hachage de la chaîne.** `HASH` est BLAKE2b-256, comme partout dans REGAM.
- **Déterminisme strict.** Entiers seulement, pas d'heure réelle (seul l'horodatage du
  bloc), pas de hasard, pas de réseau, pas de fichiers.

## Architecture

```
regam/rsvm/
  opcodes.py     le jeu d'instructions et le gas de chacune
  machine.py     l'interpréteur : cadre d'exécution, pile, mémoire, appels
  host.py        ce que la machine voit de la chaîne (soldes, enregistrements, code),
                 avec le journal qui annule un appel qui échoue
  contracts.py   les contrats comme transactions : déploiement, appel, gas et frais
  assembler.py   texte → bytecode (.rasm) et bytecode → texte
```

Une transaction de contrat crée un **hôte** au-dessus de l'état de la chaîne. Tout ce que
le contrat écrit va dans une surcouche, avec un journal : un appel qui échoue ou qui
`REVERT` reprend ses propres écritures et rien d'autre ; seule une transaction qui se
termine bien est écrite dans l'état, en une fois. Avant cela, l'état n'a pas bougé : la
règle de `apply_tx` (une transaction refusée ne touche à rien) reste vraie.

### Le cadre d'exécution

| Élément | Règle |
|---|---|
| Mot | entier non signé de 256 bits ; une adresse, un hachage, une clé de stockage tiennent dans un mot |
| Pile | 1 024 mots au plus ; `DUP1..16`, `SWAP1..16` |
| Mémoire | octets, agrandie par mots de 32 octets ; l'agrandissement se paie (3 gas par mot, plus une part quadratique) |
| Stockage | clé de 32 octets → valeur de 32 octets, par contrat ; une valeur nulle ne laisse aucun enregistrement |
| Code | 24 576 octets au plus ; un saut ne peut atterrir que sur un `JUMPDEST` |
| Profondeur d'appel | 64 |
| Données d'appel | 4 096 octets au plus |

### Le stockage dans l'état

Le code et le stockage d'un contrat sont des enregistrements de l'état, dans le même arbre
de Merkle que les comptes et les jetons natifs, donc engagés dans la racine d'état de chaque
bloc :

| Enregistrement | Clé |
|---|---|
| code | `h("regam/rsvm-code", contrat)` |
| case de stockage | `h("regam/rsvm-st", contrat ‖ clé)` |

L'adresse d'un contrat est `h("regam/contract", déployeur ‖ nonce)` : unique, impossible à
choisir, et jamais confondue avec l'adresse d'une clé (autre étiquette de domaine).

## Les instructions

Numérotation de l'EVM là où le sens est identique ; les instructions propres à REGAM ont des
numéros que l'EVM n'utilise pas.

| Code | Nom | Pile (dépile → empile) | Gas | Sens |
|---|---|---|---|---|
| 00 | STOP | | 0 | fin normale, sans retour |
| 01 | ADD | a b → a+b | 3 | modulo 2²⁵⁶ |
| 02 | MUL | a b → a×b | 5 | |
| 03 | SUB | a b → a−b | 3 | |
| 04 | DIV | a b → a÷b | 5 | 0 si b = 0 |
| 06 | MOD | a b → a mod b | 5 | 0 si b = 0 |
| 08 | ADDMOD | a b m → (a+b) mod m | 8 | |
| 09 | MULMOD | a b m → (a×b) mod m | 8 | |
| 0A | EXP | a e → aᵉ | 10 + 50/octet de e | |
| 10 | LT | a b → a<b | 3 | |
| 11 | GT | a b → a>b | 3 | |
| 14 | EQ | a b → a=b | 3 | |
| 15 | ISZERO | a → a=0 | 3 | |
| 16 | AND | a b → a∧b | 3 | |
| 17 | OR | a b → a∨b | 3 | |
| 18 | XOR | a b → a⊕b | 3 | |
| 19 | NOT | a → ¬a | 3 | |
| 1A | BYTE | i x → octet i de x | 3 | compté depuis la gauche |
| 1B | SHL | s x → x≪s | 3 | |
| 1C | SHR | s x → x≫s | 3 | |
| 20 | HASH | off len → h | 30 + 6/mot | **BLAKE2b-256** de la mémoire |
| 30 | ADDRESS | → adresse du contrat | 2 | |
| 31 | BALANCE | a → solde de a | 400 | en nano-REGAM |
| 32 | ORIGIN | → expéditeur de la transaction | 2 | |
| 33 | CALLER | → appelant | 2 | |
| 34 | CALLVALUE | → REGAM reçus | 2 | |
| 35 | CALLDATALOAD | i → mot i des données | 3 | complété de zéros |
| 36 | CALLDATASIZE | → taille des données | 2 | |
| 37 | CALLDATACOPY | dst src len → | 3 + 3/mot | |
| 38 | CODESIZE | → taille du code | 2 | |
| 39 | CODECOPY | dst src len → | 3 + 3/mot | |
| 3D | RETURNDATASIZE | → taille du dernier retour | 2 | |
| 3E | RETURNDATACOPY | dst src len → | 3 + 3/mot | |
| 42 | TIMESTAMP | → horodatage du bloc (ms) | 2 | |
| 43 | HEIGHT | → hauteur du bloc | 2 | |
| 44 | EPOCH | → époque du bloc | 2 | **REGAM** |
| 46 | CHAINID | → identifiant de chaîne | 2 | |
| 47 | SELFBALANCE | → solde du contrat | 5 | |
| 50 | POP | a → | 2 | |
| 51 | MLOAD | off → mot | 3 | |
| 52 | MSTORE | off x → | 3 | |
| 53 | MSTORE8 | off x → | 3 | |
| 54 | SLOAD | clé → valeur | 200 | |
| 55 | SSTORE | clé valeur → | 20 000 (nouvelle case) / 5 000 (changement) / 200 (inchangée) | |
| 56 | JUMP | dest → | 8 | |
| 57 | JUMPI | dest cond → | 10 | |
| 58 | PC | → position | 2 | |
| 59 | MSIZE | → taille mémoire | 2 | |
| 5A | GAS | → gas restant | 2 | |
| 5B | JUMPDEST | | 1 | |
| 60–7F | PUSH1–PUSH32 | → constante | 3 | |
| 80–8F | DUP1–DUP16 | | 3 | |
| 90–9F | SWAP1–SWAP16 | | 3 | |
| A0–A4 | LOG0–LOG4 | off len [sujets] → | 375 + 375/sujet + 8/octet | événement |
| B0 | TRANSFER | à montant → 1/0 | 9 000 | **REGAM** : paie sans exécuter de code |
| B1 | PQVERIFY | pub_off pub_len msg_off msg_len sig_off sig_len → 1/0 | 50 000 | **REGAM** : ML-DSA-65 |
| B2 | TOKENBAL | jeton détenteur → solde | 400 | **REGAM** : jeton natif |
| B3 | TOKENSEND | jeton à montant → 1/0 | 10 000 | **REGAM** : jeton natif du contrat |
| F1 | CALL | gas à valeur in_off in_len out_off out_len → 1/0 | 700 (+ 9 000 avec valeur) | réentrance refusée |
| F3 | RETURN | off len → | 0 | |
| FD | REVERT | off len → | 0 | annule, rend le gas restant |

Une faute (pile vide, saut invalide, instruction inconnue, mémoire hors limites, gas
épuisé) arrête le cadre et **consomme tout son gas** ; un `REVERT` annule le cadre et
**garde le gas non utilisé**. Dans les deux cas la transaction est incluse et payée : seul ce
qu'elle a tenté est annulé.

Pour `CALL`, le gas transmis est au plus `gas demandé` et jamais plus de 63/64 du gas
restant : l'appelant garde toujours de quoi finir. Appeler une adresse sans code transfère
simplement la valeur.

## Les contrats comme transactions

Deux nouveaux genres de transactions, qui n'existent que là où la règle `CONTRACTS` est
active (`upgrades.py`) :

| Genre | `to` | `amount` | `payload` |
|---|---|---|---|
| `CONTRACT_DEPLOY` (15) | adresse zéro | dotation créditée au contrat | code d'init ‖ code du contrat ‖ arguments, chacun précédé de sa longueur |
| `CONTRACT_CALL` (16) | le contrat | REGAM envoyés avec l'appel | données d'appel |

Le **code d'init** s'exécute une fois, au déploiement, avec les arguments comme données
d'appel : il peut écrire le stockage initial. Le **code du contrat** est ce qui est
enregistré et répondra ensuite aux appels. S'il n'y a pas d'init, le contrat est enregistré
tel quel. Si l'init échoue ou annule, rien n'est enregistré ; la transaction est quand même
incluse et son gas payé.

### Gas et frais

REGAM a des frais fixes par transaction ; un contrat y ajoute le gas qu'il consomme, à
**1 nano-REGAM le gas** (un million de gas = 0,001 RGC). Le champ `fee` d'une transaction
signifie déjà « le plus que j'accepte de payer » : rien ne change de forme.

```
gas autorisé = (fee − frais du bloc) ÷ prix du gas, au plus 2 000 000
payé         = frais du bloc + gas utilisé × prix du gas   (jamais plus)
```

Le gas non utilisé ne coûte rien. La même part du total est détruite que pour n'importe
quels frais (50 % jusqu'à l'année 10). Un bloc n'accepte pas plus de 8 000 000 de gas de
contrats (v0, pour que cette référence en Python tienne dans 2 secondes ; la v1 Rust
relèvera ces plafonds).

Gas payé avant la première instruction : 21 000 + 16 par octet de payload ; un déploiement
ajoute 32 000 + 200 par octet de code enregistré.

### Ce qui est refusé avant d'exécuter

Comme pour toute transaction, tout ce qui peut être refusé l'est **avant** que quoi que ce
soit bouge : mauvais nonce, frais sous les frais du bloc, gas autorisé sous le gas de
départ, solde insuffisant pour `frais + gas autorisé + montant`, appel d'une adresse sans
contrat, bloc sans gas restant, payload trop grand. Une fois le code lancé, la transaction
est incluse quoi qu'il fasse.

### Reçus

Chaque transaction de contrat produit un reçu : succès ou non, gas utilisé, données de
retour, erreur, événements (`LOG`), adresse du contrat créé. Le nœud garde les 20 000
derniers pour l'API (`GET /receipt/<hash>`). En version 0 les reçus ne sont pas engagés
dans la racine d'état ; la v1 ajoutera une racine des reçus dans l'en-tête de bloc.

### Ordonnancement

Un contrat peut lire ou écrire n'importe quel compte : dans l'ordonnancement par vagues
(`executor.py`), une transaction de contrat est une **barrière**, exécutée après tout ce
qui la précède et avant tout ce qui la suit. Les contrats ne sont pas disponibles sur un
réseau à plusieurs shards (comme les jetons natifs).

## Essayer

Un programme s'écrit en assembleur `.rasm` : une instruction par ligne, `;` pour un
commentaire, `PUSH <nombre>` choisit la taille, `etiquette:` pose un `JUMPDEST`,
`PUSH @etiquette` en donne l'adresse.

```
; compteur : la case 0 augmente de 1 à chaque appel et renvoie sa valeur
PUSH 0
SLOAD
PUSH 1
ADD
PUSH 0
SSTORE
PUSH 0
SLOAD
PUSH 0
MSTORE
PUSH 32
PUSH 0
RETURN
```

Deux exemples complets sont dans `docs/exemples-rsvm/` : `compteur.rasm`, et un **coffre**
(`coffre-init.rasm` + `coffre.rasm`) où tout le monde peut déposer des REGAM et où seul le
propriétaire, fixé par le code d'init, peut retirer. Les tests les assemblent et les font
tourner, ils restent donc toujours justes.

Sans réseau, dans un bac à sable :

```
regam rsvm-assemble --source compteur.rasm
regam rsvm-run --code compteur.rasm --gas 100000
```

Sur un réseau où la règle `CONTRACTS` est active (tout réseau créé par `regam init` ; le
mainnet ne l'est pas) :

```
regam contract-deploy --rpc http://127.0.0.1:8545 --key ma-cle.json --runtime compteur.rasm --gas 300000
regam contract-call   --rpc http://127.0.0.1:8545 --key ma-cle.json --to RG… --gas 100000
regam contract        --rpc http://127.0.0.1:8545 --address RG… --call ""
```

### Un testnet RSVM sur un serveur

`deploy/testnet-rsvm.sh` installe sur un serveur Linux (root, systemd) un réseau d'essai de
4 validateurs avec les contrats actifs, et y déploie les deux exemples. Il vit entièrement à
côté du mainnet et ne le touche pas : code dans `/opt/regam-rsvm`, données dans
`/var/lib/regam-rsvm`, services `rsvm-node@1…4`, ports 27600 à 27607, commande `rsvm`. Il
refuse de tourner depuis `/opt/regam`.

```
git clone -b fonction/rsvm-v0 https://github.com/abouali50/regam-blockchain /opt/regam-rsvm
bash /opt/regam-rsvm/deploy/testnet-rsvm.sh
```

Ensuite : `rsvm status`, `rsvm contract --address RG… --call ""`,
`rsvm contract-call --key /var/lib/regam-rsvm/faucet.json --to RG… --gas 100000`.
Relancer le script après un `git pull` met le code à jour en gardant la chaîne d'essai ;
`RSVM_RESET=1` devant repart d'une nouvelle genèse.

API : `GET /contract/<adresse>`, `GET /contract/<adresse>/code`,
`GET /contract/<adresse>/storage/<clé>`, `GET /receipt/<hash>`,
`POST /contract/call {"to": "RG…", "data": "<hex>"}` (exécution en lecture seule, rien n'est
écrit, aucuns frais). `GET /status` dit si les contrats existent sur le réseau (`"contracts"`).

En Python :

```python
from regam.rsvm import assemble, Machine, MemoryHost, Message

host = MemoryHost()
host.set_code(b"\x01" * 32, assemble(open("compteur.rasm").read()))
host.flush()
r = Machine(host).call(Message(b"\x02" * 32, b"\x01" * 32, 0, b"", 100_000))
print(r.success, int.from_bytes(r.output, "big"), 100_000 - r.gas_left)
```

## Tests

`tests/test_rsvm.py` couvre chaque instruction, le gas, la mémoire, le stockage, les appels,
le refus de la réentrance, `TRANSFER`, `PQVERIFY` avec une vraie signature ML-DSA-65, les
jetons natifs, l'assembleur, le déterminisme, puis les contrats comme transactions (frais,
remboursement du gas, init, échecs, refus avant exécution, limite de gas du bloc, barrière
d'ordonnancement, bloc rejoué à l'identique par deux nœuds, réseau local de 4 validateurs).
`tests/test_rsvm_reseau.py` déploie et appelle un contrat sur un vrai réseau local par la
ligne de commande et l'API.

## Feuille de route

| Étape | Contenu |
|---|---|
| v0 (faite) | machine, hôte, transactions, assembleur, API, ligne de commande, tests |
| v0.1 | racine des reçus dans l'en-tête de bloc ; événements dans l'explorateur et l'historique ; `SIGNED` (lecture d'un champ signé des données d'appel) ; arithmétique signée si un besoin réel apparaît |
| v0.2 | un langage de haut niveau simple (REGAM Script) compilé vers le bytecode RSVM, avec un vérificateur de types ; outillage portefeuille (appeler un contrat depuis le portefeuille web) |
| réseau de test | ouverture des contrats sur un testnet public pendant plusieurs mois ; aucune hauteur sur le mainnet avant la fin de cette période et une relecture complète du code |
| v1 | réécriture de la machine en Rust pour les validateurs ; la v0 Python reste l'oracle : mêmes programmes, mêmes résultats, mêmes reçus ; plafonds de gas relevés |

## Limites de la version 0

- Les reçus et événements ne sont pas engagés dans la racine d'état : deux nœuds qui
  divergent sur un reçu ne le voient pas par le consensus (ils divergent alors aussi sur
  l'état, qui l'est).
- Pas de création de contrat par un contrat (`CREATE`), pas d'appel délégué
  (`DELEGATECALL`), pas d'arithmétique signée : volontairement, pour une surface minimale.
- Les plafonds de gas (2 M par transaction, 8 M par bloc) sont ceux d'une référence en
  Python.
- La vérification de la machine est faite par les tests et la relecture, pas encore par une
  preuve formelle.
