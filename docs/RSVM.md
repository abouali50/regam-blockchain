# REGAM Smart Virtual Machine (RSVM) — version 0.2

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
| Mainnet | à partir du bloc 1 247 401, vers le 5 janvier 2027 (décision du 19 décembre 2026, `CONTRATS-MAINNET.md`) ; la première décision était d'attendre une longue période sur un réseau de test public |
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
- **Un appel peut porter des jetons** (règle `CALL_TOKENS`, 13 décembre 2026) :
  ils passent du signataire au contrat dans la transaction même de l'appel, et reviennent
  s'il échoue. Pas d'autorisation donnée d'avance à un contrat, donc pas d'autorisation
  oubliée qu'un contrat pourrait vider plus tard (le modèle « approve » d'Ethereum).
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

**Prix.** Les opérations lourdes (stockage, hachage, appels, événements, signatures) ont les
prix de l'EVM. Les instructions bon marché (arithmétique, pile, sauts, environnement) coûtent
**8 fois** leur prix EVM (`CHEAP_FACTOR = 8` dans `opcodes.py`). Décision du 12 décembre 2026,
après mesure sur un validateur du testnet (voir « Mesurer la charge ») : aux prix de l'EVM,
un bloc de 7,6 M de gas de ces instructions prenait 2,4 s à exécuter, plus que le temps de
bloc. La version Rust pourra ramener ce facteur vers 1 par une règle avec hauteur
d'activation ; le changer est un changement de consensus.

| Code | Nom | Pile (dépile → empile) | Gas | Sens |
|---|---|---|---|---|
| 00 | STOP | | 0 | fin normale, sans retour |
| 01 | ADD | a b → a+b | 24 | modulo 2²⁵⁶ |
| 02 | MUL | a b → a×b | 40 | |
| 03 | SUB | a b → a−b | 24 | |
| 04 | DIV | a b → a÷b | 40 | 0 si b = 0 |
| 06 | MOD | a b → a mod b | 40 | 0 si b = 0 |
| 08 | ADDMOD | a b m → (a+b) mod m | 64 | |
| 09 | MULMOD | a b m → (a×b) mod m | 64 | |
| 0A | EXP | a e → aᵉ | 80 + 50/octet de e | |
| 10 | LT | a b → a<b | 24 | |
| 11 | GT | a b → a>b | 24 | |
| 14 | EQ | a b → a=b | 24 | |
| 15 | ISZERO | a → a=0 | 24 | |
| 16 | AND | a b → a∧b | 24 | |
| 17 | OR | a b → a∨b | 24 | |
| 18 | XOR | a b → a⊕b | 24 | |
| 19 | NOT | a → ¬a | 24 | |
| 1A | BYTE | i x → octet i de x | 24 | compté depuis la gauche |
| 1B | SHL | s x → x≪s | 24 | |
| 1C | SHR | s x → x≫s | 24 | |
| 20 | HASH | off len → h | 30 + 6/mot | **BLAKE2b-256** de la mémoire |
| 30 | ADDRESS | → adresse du contrat | 16 | |
| 31 | BALANCE | a → solde de a | 400 | en nano-REGAM |
| 32 | ORIGIN | → expéditeur de la transaction | 16 | |
| 33 | CALLER | → appelant | 16 | |
| 34 | CALLVALUE | → REGAM reçus | 16 | |
| 35 | CALLDATALOAD | i → mot i des données | 24 | complété de zéros |
| 36 | CALLDATASIZE | → taille des données | 16 | |
| 37 | CALLDATACOPY | dst src len → | 24 + 3/mot | |
| 38 | CODESIZE | → taille du code | 16 | |
| 39 | CODECOPY | dst src len → | 24 + 3/mot | |
| 3D | RETURNDATASIZE | → taille du dernier retour | 16 | |
| 3E | RETURNDATACOPY | dst src len → | 24 + 3/mot | |
| 42 | TIMESTAMP | → horodatage du bloc (ms) | 16 | |
| 43 | HEIGHT | → hauteur du bloc | 16 | |
| 44 | EPOCH | → époque du bloc | 16 | **REGAM** |
| 46 | CHAINID | → identifiant de chaîne | 16 | |
| 47 | SELFBALANCE | → solde du contrat | 40 | |
| 50 | POP | a → | 16 | |
| 51 | MLOAD | off → mot | 24 | |
| 52 | MSTORE | off x → | 24 | |
| 53 | MSTORE8 | off x → | 24 | |
| 54 | SLOAD | clé → valeur | 200 | |
| 55 | SSTORE | clé valeur → | 20 000 (nouvelle case) / 5 000 (changement) / 200 (inchangée) | |
| 56 | JUMP | dest → | 64 | |
| 57 | JUMPI | dest cond → | 80 | |
| 58 | PC | → position | 16 | |
| 59 | MSIZE | → taille mémoire | 16 | |
| 5A | GAS | → gas restant | 16 | |
| 5B | JUMPDEST | | 8 | |
| 60–7F | PUSH1–PUSH32 | → constante | 24 | |
| 80–8F | DUP1–DUP16 | | 24 | |
| 90–9F | SWAP1–SWAP16 | | 24 | |
| A0–A4 | LOG0–LOG4 | off len [sujets] → | 375 + 375/sujet + 8/octet | événement |
| B0 | TRANSFER | à montant → 1/0 | 9 000 | **REGAM** : paie sans exécuter de code |
| B1 | PQVERIFY | pub_off pub_len msg_off msg_len sig_off sig_len → 1/0 | 50 000 | **REGAM** : ML-DSA-65 |
| B2 | TOKENBAL | jeton détenteur → solde | 400 | **REGAM** : jeton natif |
| B3 | TOKENSEND | jeton à montant → 1/0 | 10 000 | **REGAM** : jeton natif du contrat |
| B4 | TOKENID | → jeton joint à l'appel | 16 | **REGAM**, règle `CALL_TOKENS` : 0 si aucun jeton joint |
| B5 | TOKENVALUE | → unités jointes | 16 | **REGAM**, règle `CALL_TOKENS` : 0 si aucun jeton joint |
| B6 | NFTOWNER | collection numéro → propriétaire | 400 | **REGAM**, règle `CONTRACT_NFTS` : 0 si la pièce n'existe pas |
| B7 | NFTSEND | collection numéro à → 1/0 | 10 000 | **REGAM**, règle `CONTRACT_NFTS` : une pièce que le contrat possède |
| B8 | NFTID | → collection de la pièce jointe à l'appel | 16 | **REGAM**, règle `CONTRACT_NFTS` : 0 si aucune pièce jointe |
| B9 | NFTNUMBER | → numéro de la pièce jointe | 16 | **REGAM**, règle `CONTRACT_NFTS` : 0 si aucune pièce jointe |
| F1 | CALL | gas à valeur in_off in_len out_off out_len → 1/0 | 700 (+ 9 000 avec valeur) | réentrance refusée |
| F3 | RETURN | off len → | 0 | |
| FD | REVERT | off len → | 0 | annule, rend le gas restant |

Une faute (pile vide, saut invalide, instruction inconnue, mémoire hors limites, gas
épuisé) arrête le cadre et **consomme tout son gas** ; un `REVERT` annule le cadre et
**garde le gas non utilisé**. Dans les deux cas la transaction est incluse et payée : seul ce
qu'elle a tenté est annulé.

Pour `CALL`, le gas transmis est **exactement** `min(gas demandé, g − g ÷ 64)` où `g` est
le gas restant après le prix du `CALL` lui-même et de l'agrandissement de la mémoire, et `÷`
la division entière (arrondie vers le bas). Exemple : avec `g = 9 129`, l'appelant transmet
au plus `9 129 − 142 = 8 987`, et non `⌊63 × 9 129 ÷ 64⌋ = 8 986`. Cette formule est
normative : la version Rust doit la reproduire telle quelle, et la changer serait un
changement de consensus. La réserve garantie à l'appelant est exactement `g ÷ 64` : c'est à
lui de n'y placer que ce qu'elle peut payer (un `RETURN` oui, pas un `SSTORE`). Appeler une
adresse sans code transfère simplement la valeur.

## Les contrats comme transactions

Deux nouveaux genres de transactions, qui n'existent que là où la règle `CONTRACTS` est
active (`upgrades.py`). Un troisième, l'appel qui joint des jetons, demande en plus la règle
`CALL_TOKENS` : voir « Jetons joints à un appel » plus bas. Un quatrième, l'appel qui joint
une pièce unique, demande la règle `CONTRACT_NFTS` : voir « Pièces uniques dans les
contrats ».

| Genre | `to` | `amount` | `payload` |
|---|---|---|---|
| `CONTRACT_DEPLOY` (15) | adresse zéro | dotation créditée au contrat | code d'init ‖ code du contrat ‖ arguments, chacun précédé de sa longueur |
| `CONTRACT_CALL` (16) | le contrat | REGAM envoyés avec l'appel | données d'appel |

Le **code d'init** s'exécute une fois, au déploiement, avec les arguments comme données
d'appel : il peut écrire le stockage initial. Le **code du contrat** est ce qui est
enregistré et répondra ensuite aux appels. S'il n'y a pas d'init, le contrat est enregistré
tel quel. Si l'init échoue ou annule, rien n'est enregistré ; la transaction est quand même
incluse et son gas payé.

**Taille réellement déployable en v0.** Le code enregistré peut faire 24 576 octets au plus
(limite de l'état), mais le gas de départ d'un déploiement est `21 000 + 32 000 + 16 × octets
de payload + 200 × octets de code`, et une transaction ne peut pas dépasser 2 000 000 de gas :
sans init ni arguments, le plus grand code déployable est donc de **9 013 octets**
(`MAX_DEPLOYABLE_CODE_V0`). Un déploiement qui ne pourrait jamais payer son gas de départ est
refusé avant d'être signé (`contract_deploy`), puis par `check_static` s'il arrivait quand
même. La version Rust, avec un plafond de gas par transaction plus haut, rendra le reste de
la limite accessible sans changer aucun prix.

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

**Versions du barème.** L'ensemble des prix de `opcodes.py` forme le barème n° 1
(`GAS_SCHEDULE = 1`, montré par `GET /status` : `gas_schedule`), celui qu'apporte la règle
`CONTRACTS`. Un réseau qui a enregistré des contrats sous un barème ne peut plus en changer
un prix sur place : son historique cesserait de se rejouer (vérifié lors de la seconde
relecture de décembre 2026 : un ancien bloc de contrats est refusé après le passage au
facteur 8, d'où la nouvelle genèse du testnet privé). Tout changement ultérieur sera un
nouveau numéro de barème, sous une règle avec sa propre hauteur d'activation, la machine
gardant l'ancien barème pour les blocs d'avant.

### Ce qui est refusé avant d'exécuter

Comme pour toute transaction, tout ce qui peut être refusé l'est **avant** que quoi que ce
soit bouge : mauvais nonce, frais sous les frais du bloc, gas autorisé sous le gas de
départ, solde insuffisant pour `frais + gas autorisé + montant`, appel d'une adresse sans
contrat, bloc sans gas restant, payload trop grand. Une fois le code lancé, la transaction
est incluse quoi qu'il fasse.

## Jetons joints à un appel (règle `CALL_TOKENS`)

**Ajoutée le 13 décembre 2026 ; ses trois prix en gas ont été décidés le même jour par Aziz
Mernissi.** Sur le mainnet au bloc 1 247 401, avec `CONTRACTS` ; un réseau neuf (un testnet) l'a dès son
premier bloc.

### Le problème

Un contrat ne voit pas qui lui envoie des jetons : recevoir un jeton n'exécute aucun code.
Pour vendre des jetons à un pool, il fallait donc deux transactions (envoyer les jetons,
puis appeler le contrat), et entre les deux n'importe qui pouvait appeler le contrat le
premier et se faire payer à la place du vendeur (`docs/POOL.md`).

### La règle

Un troisième genre de transaction de contrat, qui n'existe que là où les règles `CONTRACTS`,
`TOKENS` et `CALL_TOKENS` sont actives toutes les trois :

| Genre | `to` | `amount` | `payload` |
|---|---|---|---|
| `CONTRACT_CALL_TOKEN` (17) | le contrat | REGAM envoyés avec l'appel | identifiant du jeton (32 octets) ‖ unités (8 octets, gros-boutiste, jamais zéro) ‖ données d'appel (4 096 octets au plus) |

1. **Avant d'exécuter**, en plus des refus d'un appel ordinaire : le jeton doit exister et
   le signataire doit détenir les unités (« unknown token », « insufficient token
   balance »). Une transaction refusée ici n'entre pas dans le bloc et ne coûte rien.
2. Les REGAM de l'appel passent au contrat, **puis les unités du jeton**, puis le code
   tourne.
3. Si le code échoue ou annule, les unités et les REGAM **reviennent au signataire** : c'est
   le même journal qui annule tout. La transaction est incluse et son gas payé.
4. Le contrat lit `TOKENID` (le jeton) et `TOKENVALUE` (les unités). Sans jeton joint, les
   deux valent 0.
5. **Seule une transaction joint des jetons.** Un contrat qui en appelle un autre (`CALL`)
   ne lui en transmet pas : le contrat appelé lit 0 et 0.

Un appel ne joint qu'un seul jeton. Aucun jeton ne se joint à un déploiement.

### Ce que ça coûte (barème n° 2)

Le barème n° 2 est le barème n° 1, **sans aucun prix changé**, plus trois prix nouveaux
(`GET /status` montre `gas_schedule` : 2 là où la règle s'applique, 1 ailleurs) :

| Prix | Gas | Pourquoi ce montant |
|---|---|---|
| `TOKENID`, `TOKENVALUE` | 16 chacune | elles lisent le cadre d'appel, comme `CALLVALUE` : même prix |
| Déplacement des jetons joints | 10 000, avant la première instruction | il écrit les deux mêmes soldes que `TOKENSEND` : même prix |

Le gas de départ d'un tel appel est donc `21 000 + 16 × octets de payload + 10 000` (le
payload compte ses 40 octets d'en-tête). **Ces trois prix ont été décidés par Aziz Mernissi le
13 décembre 2026.** Comme tout prix d'un barème, ils ne se changent plus sur place une fois des
blocs enregistrés : un changement serait un nouveau barème, sous une nouvelle règle.

### Sans la règle, rien ne change

Avant la hauteur de la règle (sur le mainnet, le bloc 1 247 401) :
la transaction 17 est une transaction inconnue, et les octets `B4` et `B5` sont des
instructions invalides, **exactement comme avant que la règle existe**. Vérifié de deux
façons. Le 13 décembre 2026, un scénario de 41 transactions (les six contrats d'exemple
d'alors, des contrats qui exécutent `B4` et `B5`, une transaction 17) a donné les mêmes
reçus, octet pour octet, et la même racine d'état avec le code d'avant la règle et avec ce
code, règle éteinte. Et `tests/test_jetons_joints.py` garde pour toujours la racine d'état
et les reçus qu'un petit scénario donnait avant la règle : un changement qui les
modifierait, règle éteinte, fait échouer les tests.

Un testnet déjà en marche qui n'est pas listé dans `upgrades.py` prend la règle depuis son
premier bloc. Il se relit tel quel si aucun de ses contrats n'a jamais exécuté les octets
`B4` ou `B5` (aucun contrat compilé par REGAM Script ne les contenait). Dans le doute, le
recréer (`RSVM_RESET=1`).

### Dans le langage, la ligne de commande et l'API

- REGAM Script : `token_payable`, `token_in`, `token_value` (`docs/REGAM-SCRIPT.md`).
- Ligne de commande : `contract-call … --token <identifiant> --token-amount <quantité>`,
  et les mêmes options sur `contract` pour une lecture seule. Avec `--script`, joindre des
  jetons à une fonction qui n'est pas `token_payable` est refusé avant tout envoi.
- API : `GET /status` donne `call_tokens` ; `POST /contract/call` accepte `token` et
  `token_amount` pour imaginer des jetons joints (l'appel échoue si `from` ne les détient
  pas).

### Ce qui reste à faire

- Relecture extérieure de cette règle. Les prix sont décidés ; sur le mainnet,
  la règle s'applique à partir du bloc 1 247 401 (`upgrades.py`).
- Les REGAM qu'un contrat paie (une vente au pool) n'apparaissent pas dans l'historique
  d'une adresse : ce n'est pas une transaction. Le solde est juste, le reçu dit combien.
- La version Rust (v1) devra reproduire cette règle à l'identique.

## Pièces uniques (NFT) dans les contrats (règle `CONTRACT_NFTS`)

**Écrite le 22 décembre 2026, à la demande d'Aziz Mernissi ; ses prix en gas ont été décidés
par lui le même jour.** Absente du mainnet ; un
réseau neuf (un testnet) l'a dès son premier bloc.

### Le problème

Les pièces uniques (`nfts.py`) existent sur la chaîne depuis la règle `TOKENS`, mais un
contrat ne pouvait rien en faire : ni savoir à qui est une pièce, ni en recevoir une en
sachant de qui, ni en donner une. Pas de vente de pièces, pas d'enchères, pas de séquestre.

### La règle

Elle ne s'applique que là où `CONTRACTS`, `TOKENS` et `CALL_TOKENS` s'appliquent aussi
(`State.nft_calls`). Elle ajoute quatre instructions et un genre de transaction.

| Instruction | Ce qu'elle fait |
|---|---|
| `NFTOWNER` | le propriétaire d'une pièce (collection, numéro) ; 0 si elle n'existe pas (jamais ajoutée, détruite, numéro zéro ou plus grand qu'un numéro de pièce) |
| `NFTSEND` | le contrat donne une pièce **qu'il possède** ; rend 1, ou 0 sans rien faire (pièce d'un autre, inexistante, destinataire zéro) |
| `NFTID`, `NFTNUMBER` | la pièce jointe à l'appel : sa collection et son numéro ; 0 et 0 sans pièce jointe |

| Genre | `to` | `amount` | `payload` |
|---|---|---|---|
| `CONTRACT_CALL_NFT` (18) | le contrat | REGAM envoyés avec l'appel | identifiant de la collection (32 octets) ‖ numéro de la pièce (8 octets, gros-boutiste, jamais zéro) ‖ données d'appel (4 096 octets au plus) |

1. **Avant d'exécuter**, en plus des refus d'un appel ordinaire : la pièce doit exister et
   appartenir au signataire (« unknown piece », « only the owner of a piece may join it to
   a call »). Une transaction refusée ici n'entre pas dans le bloc et ne coûte rien.
2. Les REGAM de l'appel passent au contrat, **puis la pièce**, puis le code tourne.
3. Si le code échoue ou annule, la pièce et les REGAM **reviennent au signataire**. La
   transaction est incluse et son gas payé.
4. **Seule une transaction joint une pièce**, une seule, et jamais avec des jetons. Un
   contrat qui en appelle un autre ne lui transmet rien.
5. Seul son propriétaire déplace une pièce, ici comme partout : un contrat ne peut ni
   prendre la pièce d'un autre, ni en créer, ni en détruire.

Dans la file d'attente d'un nœud, une pièce jointe à un appel est « prise » comme une pièce
donnée ou détruite : la même pièce n'attend pas deux fois. Et quand un bloc fait partir une
pièce de chez son propriétaire, ses autres demandes en attente sur cette pièce (donner,
détruire, joindre), qu'un nœud aurait prises sans le savoir, quittent la file : aucun bloc
ne pourrait plus les porter, et elles retiendraient pour rien son prochain numéro d'ordre
(relecture du 22 décembre 2026 ; hors consensus, vrai aussi sans la règle).

### Ce que ça coûte (barème n° 3)

Le barème n° 3 est le barème n° 2, **sans aucun prix changé**, plus (`GET /status` montre
`gas_schedule` : 3 là où la règle s'applique) :

| Prix | Gas | Pourquoi ce montant |
|---|---|---|
| `NFTOWNER` | 400 | une lecture de l'état, comme `TOKENBAL` : même prix |
| `NFTSEND` | 10 000 | une écriture de l'état, comme `TOKENSEND` : même prix |
| `NFTID`, `NFTNUMBER` | 16 chacune | elles lisent le cadre d'appel, comme `TOKENID` : même prix |
| Déplacement de la pièce jointe | 10 000, avant la première instruction | le même déplacement que `NFTSEND` : même prix |

**Ces prix ont été décidés par Aziz Mernissi le 22 décembre 2026**, les mêmes que pour les
jetons. Une fois des blocs enregistrés sous eux sur un
réseau qu'on garde, ils ne se changent plus sur place.

### Sans la règle, rien ne change

Avant la hauteur de la règle (et sur le mainnet, qui ne la programme pas) : la transaction
18 est une transaction inconnue, et les octets `B6` à `B9` sont des instructions invalides,
**exactement comme avant que la règle existe**. `tests/test_nft_contrats.py` garde la racine
d'état et les reçus qu'un petit scénario donnait avec le code d'avant la règle (commit
`022fd88`) : règle éteinte, ce code doit donner les mêmes, octet pour octet. Les six contrats
d'exemple d'avant se compilent vers le même code, octet pour octet.

Un testnet déjà en marche qui n'est pas listé dans `upgrades.py` prend la règle depuis son
premier bloc : dans le doute, le recréer (`RSVM_RESET=1`).

### Dans le langage, l'exemple et l'API

- REGAM Script : `nft_payable`, `nft_in`, `nft_number`, `nft_owner(c, n)`, `nft_send(c, n, à)`
  (`docs/REGAM-SCRIPT.md`). Dans un contrat qui a une fonction `nft_payable`, toutes les
  autres refusent une pièce jointe (« piece not accepted »), pour qu'elle ne reste pas
  bloquée dans le contrat.
- Exemple : `docs/exemples-rsvm/marche-nft.rsc`, un marché où chacun met sa pièce en vente à
  prix fixe ; l'achat donne la pièce à l'acheteur et les REGAM au vendeur dans la même
  transaction.
- API : `GET /status` donne `contract_nfts` ; une transaction 18 montre `joined_collection`
  et `joined_piece` ; `POST /contract/call` accepte `collection` et `piece` pour imaginer une
  pièce jointe ; `GET /assets` connaît une pièce reçue d'un contrat.
- Version Rust : la règle y est reproduite à l'identique (`rust/`), vérifiée par les
  vecteurs écrits par Python (machine, règles, file d'attente).

### La page « Marché NFT » du portefeuille

Sur un réseau qui a la règle, le portefeuille web montre un onglet **Marché NFT**. Il joue
le marché d'exemple (`docs/exemples-rsvm/marche-nft.rsc`) avec des boutons, sans numéro de
collection à coller :

- **En vente** : les pièces que le contrat détient, chacune avec son vendeur et son prix,
  et un bouton **Acheter** (ou **Retirer de la vente** pour ses propres pièces) ;
- **Mes pièces à vendre** : chaque pièce du portefeuille, une case pour le prix en RGC et
  un bouton **Mettre en vente**.

Un marché est un contrat que n'importe qui peut déployer. Son adresse est donnée une fois
(dans une case, ou par un lien `/portefeuille#/marche/<adresse>`) et le navigateur la
retient pour ce réseau. La page vérifie auprès du nœud que le code à cette adresse est
celui du marché d'exemple (son empreinte) : sinon elle ne propose rien et ne signe rien.
Le vendeur et le prix sont relus au moment du clic ; le contrat n'accepte que le prix
exact, donc un acheteur ne paie jamais plus que le prix affiché. Rien de tout cela ne
change une règle : la page lit `/assets`, `/contract` et `/contract/call`, et envoie les
mêmes transactions que l'onglet Contrats (`tests/test_marche_nft_page.py`).

### Ce qui reste à faire

- Relecture extérieure, puis essai sur le testnet RSVM. Les prix sont décidés.
- Portefeuille web, onglet Contrats : une fonction `nft_payable` montre la liste des pièces
  du portefeuille ; celle qu'on choisit est jointe à l'appel, après une confirmation qui dit
  qu'elle passe au contrat et revient si l'appel échoue (`tests/test_portefeuille_contrats.py`,
  le marché d'exemple dans un vrai navigateur).
- Ligne de commande : `regam contract-call --collection <identifiant> --piece <numéro>` joint
  une pièce à l'appel, et `regam contract --call … --from <adresse> --collection … --piece …`
  imagine le même appel sans rien signer. Avant d'envoyer, la commande refuse une pièce qui
  n'est pas au signataire, un numéro sous 1, des jetons joints en même temps, et (avec
  `--script`) une fonction qui n'est pas `nft_payable` (`tests/test_cli_piece_jointe.py`).
- Un contrat qui n'a aucune fonction `nft_payable` ne refuse pas de lui-même une pièce
  jointe : comme une pièce donnée par erreur à une adresse, elle y resterait. Le
  portefeuille ne propose donc de joindre une pièce qu'aux fonctions `nft_payable`.

### Ce que le nœud montre (hors consensus)

Rien de ceci n'entre dans un bloc, un reçu comparé ou une racine : ce sont des réponses du
nœud, pour les pages.

- **Portefeuille web**, onglet « Contrats » : une fonction `token_payable` montre deux
  champs, l'identifiant du jeton et la quantité jointe ; la page signe alors une
  transaction `CONTRACT_CALL_TOKEN`. Elle refuse de signer sur un réseau sans la règle.
- **Pools avec cadenas** : `GET /pools` (la page), `GET /pool/list` (la liste, d'après un
  index des pools tenu par le nœud) et `GET /pool/<adresse>` (la fiche) : contrat reconnu
  ou non, cadenas, liquidité, jeton, signaux (`docs/POOL.md`). Les boutons « Acheter » et
  « Vendre » de la fiche sont des liens vers le portefeuille, qui revérifie le pool, écrit
  le minimum accepté dans la transaction et demande avant de signer.
- **Explorateur et historique** : les genres 15, 16 et 17 sont nommés (« Déploiement de
  contrat », « Appel de contrat », « Appel de contrat avec jetons »), avec le contrat
  appelé et les REGAM envoyés. Pour le genre 17, `GET /block/…` et `GET /history/…`
  ajoutent `joined_token` et `joined_amount` ; `token` reste vide et `amount` reste les
  REGAM envoyés, comme pour tout appel.
- **Liste des jetons** (`GET /assets/<adresse>`) : un jeton reçu d'un contrat (un achat au
  pool) y entre. Le nœud note, à l'exécution, à qui un contrat a envoyé des jetons ; cette
  note n'est ni dans le reçu comparé ni dans sa racine, et un paiement annulé n'est pas
  noté.

### Reçus

Chaque transaction de contrat produit un reçu : succès ou non, gas utilisé, données de
retour, erreur, événements (`LOG`), adresse du contrat créé. Le nœud garde les 20 000
derniers pour l'API (`GET /receipt/<hash>`).

Les données de retour conservées dans un reçu sont **tronquées à 4 096 octets** ; le reçu
porte aussi `output_size` (la taille complète), `output_truncated` et `output_hash`
(BLAKE2b-256 de la totalité), rien n'est donc perdu pour la vérification.

Chaque reçu a une **forme canonique** (`Receipt.encode()`) : hachage de la transaction,
succès, gas utilisé, hachage et taille des données de retour, contrat créé, événements
(adresse, sujets, données). Le texte d'erreur n'en fait pas partie (c'est un message pour les
humains). `receipts_root()` calcule la racine de Merkle des reçus d'un bloc, dans l'ordre du
bloc. Chaque nœud la calcule à la validation finale de chaque bloc (un bloc sans contrat a la
racine vide) et la montre sur `GET /block/<hauteur>` (`receipts_root_rsvm`).

**Depuis la v0.1 (13 décembre 2026), la racine est écrite dans l'en-tête de bloc** (champ
`rsvm_root`), par la règle `CONTRACT_RECEIPTS` (`regam/upgrades.py`) :

- le proposeur écrit la racine des reçus de son bloc dans l'en-tête ; chaque validateur
  exécute le bloc, recalcule la racine et **refuse le bloc** si elle diffère (`contract
  receipts root mismatch`). Deux implémentations qui donneraient le même état mais des reçus
  différents (un événement en plus, d'autres données de retour) ne peuvent donc plus
  finaliser le même bloc : le consensus le voit ;
- la racine des reçus de contrats reste distincte de la racine des reçus inter-shards
  (`receipt_root`) ;
- avant la hauteur de la règle, l'en-tête n'a pas ce champ et il est codé **octet pour octet
  comme avant** : le hash de chaque ancien bloc est inchangé. Un bloc qui porterait le champ
  avant sa hauteur, ou qui ne le porterait pas après, est refusé avant toute exécution ;
- un nouveau réseau (testnet) l'applique dès le premier bloc ; **le mainnet l'applique
  à partir du bloc 1 247 401**, avec `CONTRACTS` ;
- `GET /block/<hauteur>` montre `rsvm_root` (la valeur de l'en-tête, `null` avant la règle),
  à côté de `receipts_root_rsvm` (la valeur calculée par ce nœud) ; `GET /status` dit si le
  prochain bloc doit la porter (`"contract_receipts"`).

Les vecteurs de référence des tests (`test_vecteurs_de_reference_*`) restent utiles pour
comparer les reçus complets d'une implémentation à l'autre, pas seulement leur racine.

### Ordonnancement

Un contrat peut lire ou écrire n'importe quel compte : dans l'ordonnancement par vagues
(`executor.py`), une transaction de contrat est une **barrière**, exécutée après tout ce
qui la précède et avant tout ce qui la suit. Les contrats ne sont pas disponibles sur un
réseau à plusieurs shards (comme les jetons natifs).

## Essayer

Le plus simple est d'écrire le contrat en **REGAM Script** (`docs/REGAM-SCRIPT.md`) : le
compilateur produit le code RSVM décrit ci-dessous. L'assembleur reste disponible.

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
mainnet à partir du bloc 1 247 401) :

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
git clone https://github.com/abouali50/regam-blockchain /opt/regam-rsvm
bash /opt/regam-rsvm/deploy/testnet-rsvm.sh
```

Ensuite : `rsvm status`, `rsvm contract --address RG… --call ""`,
`rsvm contract-call --key /var/lib/regam-rsvm/faucet.json --to RG… --gas 100000`.
Relancer le script après un `git pull` met le code à jour en gardant la chaîne d'essai ;
`RSVM_RESET=1` devant repart d'une nouvelle genèse. Une chaîne d'essai créée avant la v0.1
n'a pas la racine des reçus dans ses en-têtes : le script le détecte, ne touche à rien, et
demande de relancer avec `RSVM_RESET=1`.

**Le testnet en HTTPS.** Un portefeuille ne s'ouvre que sur une adresse sûre (https) :
ouvert par son adresse en chiffres, le testnet montre ses pages mais ne laisse ni acheter
ni vendre. `deploy/testnet-rsvm-https.sh <nom>` lui donne un nom et un certificat, comme
`deploy/passerelle.sh` pour le mainnet :

```
bash /opt/regam-rsvm/deploy/testnet-rsvm-https.sh testnet.exemple.com
```

- une **passerelle publique du testnet** : un nœud observateur sans clé
  (`/var/lib/regam-rsvm-public`, service `rsvm-public`, ports 27620 et 27621) qui sert
  l'explorateur, le portefeuille et les pools, et accepte les transactions déjà signées
  avec les limites d'une passerelle. Les quatre validateurs d'essai restent derrière ;
- le nom et le certificat par le Caddy du serveur, dans un fichier à part
  (`/etc/caddy/regam-rsvm.caddy`). Le site du mainnet (`/etc/caddy/regam.caddy`) n'est
  pas modifié, et son nom est refusé pour le testnet ;
- `deploy/testnet-rsvm.sh` relance ensuite la passerelle à chaque mise à jour, et la
  recrée sur la nouvelle chaîne après un `RSVM_RESET=1`.

Le nom doit d'abord pointer vers le serveur (enregistrement DNS de type A) ; le script le
vérifie et dit quoi ajouter sinon. Le déroulement complet (installation, HTTPS, mise à
jour, remise à zéro) a été répété avec de faux systemd, Caddy et DNS ; il n'a pas encore
tourné sur un vrai serveur.

API : `GET /pool/list`, `GET /pool/<adresse>` et ses devis (les pools avec cadenas, `docs/POOL.md`),
`GET /contract/<adresse>`, `GET /contract/<adresse>/code`,
`GET /contract/<adresse>/storage/<clé>`, `GET /receipt/<hash>`,
`POST /contract/call {"to": "RG…", "data": "<hex>"}` (exécution en lecture seule, rien n'est
écrit, aucuns frais). `GET /status` dit si les contrats existent sur le réseau (`"contracts"`).

**Contexte d'une exécution en lecture seule.** L'appel est imaginé dans le **bloc suivant** :
`HEIGHT` = hauteur du dernier bloc + 1, `EPOCH` = l'époque de cette hauteur, `TIMESTAMP` =
horodatage du dernier bloc + intervalle minimal entre deux blocs. La réponse donne les trois
(`context` : `height`, `epoch`, `timestamp_ms`) et la hauteur finale sur laquelle elle
repose (`committed_height`). Toutes les lectures viennent du **dernier bloc final** : une
proposition que le nœud est en train d'exécuter n'influence jamais la réponse. Un contrat qui
dépend de l'heure exacte peut donc répondre autrement dans sa vraie transaction : c'est
inhérent à toute simulation.

**Gas d'une exécution en lecture seule.** La réponse sépare `gas_used` (ce que la machine a
consommé), `gas_intrinsic` (ce qu'une transaction paie avant la première instruction :
21 000 + 16 par octet de données) et `gas_total`, leur somme : c'est `gas_total` qu'il faut
autoriser pour la vraie transaction. Le premier appel du compteur coûte 20 619 dans la
machine et 41 619 en transaction.

**Vérifier une signature post-quantique dans un contrat.** Une clé publique ML-DSA-65 fait
1 953 octets et une signature 3 309 : les deux ne tiennent pas dans les 4 096 octets de données
d'appel. La disposition réaliste est de **mettre la clé publique dans le code du contrat**
(après les instructions, lue par `CODECOPY`) et d'envoyer message et signature en données
d'appel (test `test_pqverify_dans_une_vraie_transaction`).

En Python :

```python
from regam.rsvm import assemble, Machine, MemoryHost, Message

host = MemoryHost()
host.set_code(b"\x01" * 32, assemble(open("compteur.rasm").read()))
host.flush()
r = Machine(host).call(Message(b"\x02" * 32, b"\x01" * 32, 0, b"", 100_000))
print(r.success, int.from_bytes(r.output, "big"), 100_000 - r.gas_left)
```

## Mesurer la charge

`regam rsvm-charge` envoie des blocs pleins de contrats et lit le temps que le nœud a mis à
exécuter chaque bloc (`exec_ms` sur `GET /block/<hauteur>`, une mesure locale du nœud, pas
une donnée de consensus) :

```
rsvm rsvm-charge --key /var/lib/regam-rsvm/faucet.json --tx 16 --mode boucle
```

Trois modes : `boucle` (le pire cas pour un interpréteur Python : 320 gas et dix instructions
par tour, aux prix ×8), `ecriture` (le pire cas pour l'état : un `SSTORE` sur une case neuve
par tour, 20 464 gas), `mixte`. L'outil crée ses expéditeurs, déploie ses deux contrats,
envoie les transactions, puis imprime bloc par bloc : transactions, gas, temps d'exécution,
intervalle avec le bloc précédent, la nature du bloc, et un verdict. Le temps d'exécution
d'un bloc plein doit rester nettement sous le temps de bloc (2 000 ms), avec une marge pour le
réseau et les votes.

Ce qui compte dans le verdict (seconde relecture, décembre 2026) : seuls les blocs de la
campagne entrent dans les chiffres, c'est-à-dire les blocs postérieurs à l'envoi qui portent
au moins une transaction de la campagne ; les blocs de préparation (alimentation des
expéditeurs, déploiements) sont affichés mais jamais comptés. Un bloc est **plein** quand
son gas de contrats atteint 90 % de `BLOCK_GAS_LIMIT` (`FULL_SHARE`, un choix de mesure, pas
un paramètre de consensus) ; les autres sont **partiels** et seulement affichés. Le verdict
(`tenable`, `juste`, `trop lent`) n'est rendu que si toutes les transactions ont un reçu,
toutes ont réussi et au moins un bloc plein a été mesuré par le nœud interrogé ; sinon la
campagne est déclarée **non concluante**, avec la raison.

**Première mesure (12 décembre 2026, réseau local de 4 nœuds sur 2 cœurs partagés, Python
3.12).** En mode `ecriture`, un bloc de 7,5 M de gas s'exécute en 10 à 16 ms : l'écriture
d'état est très bien payée par le gas. En mode `boucle`, un bloc de 7,6 M de gas prend 1,1 à
1,7 s, soit environ 220 ms par million de gas d'instructions bon marché : la chaîne passe de
2 s à 4,7 s par bloc tant que le flot dure.

**Mesure sur le testnet de Paris (12 décembre 2026, Hostinger KVM 8, un demi-cœur par nœud
sous systemd, aux prix de l'EVM).** Mode `boucle` : 2,3 à 2,4 s par bloc de 7,6 M de gas, soit
320 ms par million de gas, et la chaîne à 7 s par bloc pendant le flot (le proposeur exécute,
puis chaque validateur réexécute avant de voter). Verdict : trop lent. Les prix hérités de
l'EVM supposent un interpréteur cinquante à cent fois plus rapide que Python.

**Décision (Aziz Mernissi, 12 décembre 2026) :** les instructions bon marché coûtent 8 fois
leur prix EVM (`CHEAP_FACTOR = 8`) ; les opérations lourdes et les plafonds (8 M par bloc,
2 M par transaction) ne changent pas. Un bloc plein de `boucle` compte alors huit fois moins
d'instructions. Le testnet a été recréé à cette occasion (un changement de prix change
l'exécution des blocs qui contiennent des contrats).

**Mesure après la décision (même serveur, même outil, 12 décembre 2026) :** 253 à 351 ms par
bloc plein de 7,6 M de gas (46 ms par million au pire), intervalle entre blocs de 2,0 à 2,8 s
pendant le flot, 16 transactions sur 16 réussies. Verdict : tenable. L'intervalle dépasse
encore un peu 2 s sous charge continue parce que le proposeur exécute le bloc puis chaque
validateur le réexécute avant de voter : environ 0,3 s deux fois. C'est la marge que la
version Rust élargira ; pour le testnet, c'est acceptable. Cette mesure a été faite avec
l'ancien critère de « bloc plein » de l'outil (tout bloc portant un contrat) : elle est
remplacée par la suivante.

**Mesure avec les critères corrigés (12 décembre 2026, 15 h 20, même serveur, après la
seconde relecture) :** 16 transactions `boucle` sur 16 réussies, 4 blocs pleins (7 603 840
gas chacun, seuil 7 200 000), le bloc de déploiement classé « préparation » et exclu. Vu du
nœud interrogé : 291 à 323 ms par bloc plein, 306 ms en moyenne, 42,4 ms par million de gas,
verdict tenable. Vu des **quatre nœuds** (`GET /block/<h>` sur chacun) :

| Bloc | Nœud 1 | Nœud 2 | Nœud 3 | Nœud 4 | Racine des reçus RSVM |
|---|---|---|---|---|---|
| 3788 | 290 ms (validé) | 302 ms (validé) | 277 ms (validé) | 302 ms (construit) | `30a2f8ba2734612e…` |
| 3789 | 310 ms (validé) | 323 ms (validé) | 199 ms (construit) | 331 ms (validé) | `5c1ebb8b6b52b9d4…` |
| 3790 | 265 ms (construit) | 307 ms (validé) | 236 ms (validé) | 304 ms (validé) | `1452bf4eb8321c41…` |
| 3791 | 301 ms (validé) | 291 ms (construit) | 294 ms (validé) | 314 ms (validé) | `351633ad55e7c10c…` |

Les quatre nœuds donnent la même racine pour chaque bloc : mêmes reçus, pas seulement même
état. Le pire temps observé sur un nœud est 331 ms, soit un sixième du temps de bloc. Ces
chiffres valent pour ce serveur et cette version Python ; ils seront à refaire sur un testnet
public, sur plusieurs machines (non fait quand la hauteur sur le mainnet a été décidée).

## Tests

`tests/test_rsvm.py` couvre chaque instruction, le gas, la mémoire, le stockage, les appels
(formule exacte du gas transmis), le refus de la réentrance, `TRANSFER`, `PQVERIFY` avec une
vraie signature ML-DSA-65 (dans la machine et dans une vraie transaction), les jetons natifs,
l'assembleur, des **vecteurs de référence** (programmes fixes → sorties, gas, enregistrements,
reçu canonique et racine d'état fixés, l'oracle de la version Rust), puis les contrats comme
transactions (frais,
remboursement du gas, init, échecs, refus avant exécution, limite de gas du bloc, barrière
d'ordonnancement, bloc rejoué à l'identique par deux nœuds, réseau local de 4 validateurs).
`tests/test_rsvm_reseau.py` déploie et appelle un contrat sur un vrai réseau local par la
ligne de commande et l'API.

`tests/test_jetons_joints.py` (36 tests) couvre la règle `CALL_TOKENS` : la machine (les
jetons arrivent, reviennent si l'appel échoue, un contrat appelé n'en voit pas), la
transaction (sa forme, ce qui est refusé avant d'exécuter, le gas), le mempool, un réseau de
quatre nœuds, le langage, et l'absence de tout effet quand la règle est éteinte. Vingt-trois
fautes introduites exprès dans le code de la règle (jetons non rendus après un échec, règle
non exigée, solde non vérifié, déplacement gratuit, garde du langage oubliée…) sont toutes
détectées par ces tests. `tests/test_pool_reseau.py` joue une vente par la ligne de commande
sur un vrai réseau local.

## Feuille de route

| Étape | Contenu |
|---|---|
| v0 (faite) | machine, hôte, transactions, assembleur, API, ligne de commande, tests |
| v0.1 | **fait (13 décembre 2026)** : racine des reçus RSVM écrite dans l'en-tête de bloc (`rsvm_root`), vérifiée par chaque validateur, par la règle `CONTRACT_RECEIPTS` (testnet dès le premier bloc, mainnet au bloc 1 247 401). **Reste** : événements dans l'explorateur et l'historique ; nouvelle campagne de mesure avec les critères corrigés ; arithmétique signée si un besoin réel apparaît |
| v0.2 | **fait (13 décembre 2026)** : REGAM Script, un langage simple compilé vers le bytecode RSVM, avec vérification des types, arithmétique protégée contre les dépassements, fonctions `view` et `payable`, événements ; commande `regam script-compile`, déploiement et appel par nom (`docs/REGAM-SCRIPT.md`). **Reste** : outillage portefeuille (appeler un contrat depuis le portefeuille web), appels entre contrats depuis le langage |
| jetons joints | **fait (13 décembre 2026), prix décidés** : règle `CALL_TOKENS`, transaction `CONTRACT_CALL_TOKEN`, instructions `TOKENID` et `TOKENVALUE`, barème n° 2 ; `token_payable` dans REGAM Script ; vente au pool en une transaction (`docs/POOL.md`). portefeuille web, explorateur, historique et liste des jetons. **Reste** : relecture, machine Rust |
| réseau de test | ouverture des contrats sur un testnet public pendant plusieurs mois : **non fait**. La hauteur sur le mainnet (bloc 1 247 401) a été décidée avant, le 19 décembre 2026 (`CONTRATS-MAINNET.md`) |
| v1 | réécriture de la machine en Rust pour les validateurs ; la v0 Python reste l'oracle : mêmes programmes, mêmes résultats, mêmes reçus ; plafonds de gas relevés |

## Limites de la version 0

- La racine des reçus est engagée dans l'en-tête depuis la v0.1, mais seulement sur un réseau
  qui a la règle `CONTRACT_RECEIPTS` : un testnet, et le mainnet à partir du bloc 1 247 401.
- Les plafonds de gas (2 M par transaction, 8 M par bloc) ont été mesurés sur le testnet de
  Paris avec les critères corrigés, sur les quatre nœuds (199 à 331 ms par bloc plein,
  ci-dessus). Ce sont les chiffres d'un serveur et d'une version Python : à refaire sur un
  testnet public, sur plusieurs machines, avant toute activation.
- Le code réellement déployable en v0 est de 9 013 octets au plus (voir plus haut).
- Pas de création de contrat par un contrat (`CREATE`), pas d'appel délégué
  (`DELEGATECALL`), pas d'arithmétique signée : volontairement, pour une surface minimale.
- La vérification de la machine est faite par les tests et la relecture, pas encore par une
  preuve formelle.
