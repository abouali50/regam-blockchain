# REGAM v1 en Rust

Auteur : Aziz Mernissi

Le code Python (`regam/`) reste **la référence**. Le code Rust doit donner exactement les
mêmes octets et les mêmes empreintes ; aucune règle de la chaîne ne change pour lui.

## Le plan

| Étape | Ce qui est écrit en Rust | La preuve | État |
| --- | --- | --- | --- |
| 1 | Les bases : encodage, BLAKE2b, adresses, arbres de Merkle, signatures ML-DSA-65, transactions, blocs, votes | vecteurs produits par Python, signature Rust acceptée par Python | **fait** (`regam-core`) |
| 2 | Le puzzle Equihash et la graine du tirage (`polw`, `beacon`) | preuves de Python vérifiées par Rust, preuves et valeurs de Rust acceptées par Python | **fait** |
| 3 | La machine RSVM (`rsvm`) | mêmes reçus, octet pour octet, et même état que Python : contrats d'exemple, cas écrits à la main, programmes tirés au hasard | **fait** |
| 4a | L'état et sa racine (`state`), lecture d'un point de reprise (`checkpoint`) | la racine d'état d'un bloc retrouvée depuis le point de reprise d'un nœud Python | **fait** |
| 4b | Les règles : transactions, époques, comité, jetons, pièces, contrats (`exec`, `chain`, `genesis`) | des chaînes entières rejouées depuis leur genesis : même racine d'état à chaque bloc ; des milliers de transactions acceptées ou refusées comme Python, avec le même motif | **fait** |
| 4c | Le rejeu : certificat de finalité de chaque bloc, votes portés par le bloc suivant, relance d'une chaîne arrêtée (`consensus`, `Chain::commit_block`, `outil rejoue`) | les chaînes d'essai rejouées avec leurs certificats ; blocs et certificats abîmés refusés comme Python ; **le mainnet rejoué en entier, blocs 1 à 328 567, sans un écart** (13 décembre 2026) | **fait** |
| 5a | Le réseau : transport chiffré hybride, messages pair à pair, un nœud qui observe (`regam-noeud`) | mêmes octets que Python pour le transport ; poignée de main en direct dans les deux sens ; un nœud Rust suit un réseau de nœuds Python, bloc après bloc ; **le nœud Rust a suivi le mainnet en direct** (13 décembre 2026) | **fait** |
| 5b | La file des transactions (`regam-core/src/mempool.rs`) et l'API du nœud (`regam-noeud`) | tout ce qui est présenté à la file d'un nœud Python, rejoué par Rust : mêmes acceptations, mêmes refus mot pour mot, même ordre de sortie ; mêmes réponses de l'API qu'un nœud Python, octet pour octet | **fait** ; les deux API comparées sur le testnet de Paris et sur le mainnet (13 décembre 2026) |
| 5c | Le consensus : proposer et voter. Premier temps : ce que répond un validateur (`regam-core/src/validator.rs`). Deuxième temps : les tours et leurs délais (`regam-core/src/driver.rs`), puis le nœud qui vote (`regam-noeud/src/service.rs`) | tout ce qu'on demande à un validateur Python, rejoué par Rust avec la même clé : mêmes votes, mêmes blocs proposés octet pour octet, même état, mêmes fichiers de signature ; tout ce qui arrive au pilote des tours d'un nœud Python, rejoué par Rust aux mêmes instants : mêmes votes et propositions émis, mêmes délais armés, même état ; un validateur Rust et des validateurs Python en direct sur un réseau local : blocs proposés par Rust rendus finals par Python, votes de Rust dans les certificats, arrêt brutal et retour sans double vote | premier temps **fait** ; deuxième temps **fait** : les tours dans la bibliothèque, puis un nœud Rust qui vote avec des validateurs Python **sur un réseau local seulement** ; troisième temps, le testnet : **fait**. Écrit et répété sur une machine (`deploy/valider-rust-testnet.sh`), puis essayé sur le testnet du serveur de Paris le 15 décembre 2026 : trois heures au comité, 1 132 blocs proposés et rendus finals par les validateurs Python, aucun double vote. Le mainnet n'a pas été touché |
| 6 | Le validateur | testnet d'abord, puis un seul validateur du mainnet | commencée : la mesure est écrite, le second essai sur le testnet est fait (15 décembre 2026) et le retard du vote est expliqué (plus bas) ; deux corrections sont écrites (une signature n'est plus vérifiée deux fois ; l'état n'est plus copié en entier à chaque bloc) ; le troisième essai est fait (16 décembre 2026) : sa voix est dans 63 % des certificats, contre 38 % ; le validateur comme service est écrit (`deploy/valider-rust-testnet.sh service`). Restent : le service installé sur le testnet de Paris et observé, puis, sur décision et avec un plan écrit, un seul validateur du mainnet |

L'étape 4c est prouvée sur tout le mainnet. Aucun nœud Rust ne vote pour autant : celui de
l'étape 5a observe, il n'a ni clé de validateur ni portefeuille. Le vote n'arrive qu'à
l'étape 5c, et sur le testnet d'abord. De la 5c sont écrits : les règles du vote, les tours
et leurs délais, et un nœud qui vote. Ce nœud n'a voté que sur des réseaux d'essai dont
tous les nœuds sont sur une même machine : il refuse le mainnet, tout réseau qui porte son
numéro, et tout pair qui n'est pas sur la machine. Il a voté trois heures sur le testnet
RSVM du serveur de Paris, le 15 décembre 2026, pour un essai : il y est arrêté. Aucun nœud
Rust ne vote sur le mainnet.

## Étapes 1 à 4c : `regam-core`

```bash
cd rust && cargo test --release          # contre les vecteurs du dépôt
python3 rust/vecteurs.py                 # refaire les vecteurs depuis le code Python
python3 rust/vecteurs_rsvm.py            # refaire les scénarios de la machine RSVM
python3 rust/vecteurs_regles.py          # refaire les chaînes et les transactions d'essai
python3 rust/vecteurs_reseau.py          # refaire les vecteurs du transport chiffré
python3 rust/vecteurs_file.py            # refaire les vecteurs de la file des transactions
python3 rust/vecteurs_vote.py            # refaire ce qu'on demande à un validateur
python3 rust/vecteurs_tours.py           # refaire les tours du consensus et leurs délais
python3 -m pytest tests/test_rust.py     # vecteurs neufs + signature Rust vérifiée par Python
python3 -m pytest tests/test_rust_reseau.py   # le nœud Rust en direct avec des nœuds Python
python3 -m pytest tests/test_rust_validateur.py   # un validateur Rust avec des validateurs Python
python3 -m pytest tests/test_rust_mesure.py   # où passent les votes d'un validateur Rust (étape 6)
```

### Les règles

`rust/vecteurs_regles.py` fait vivre cinq petits réseaux Python et note leur fichier
genesis, leurs règles et tous leurs blocs. `tests/regles.rs` repart du genesis, applique
chaque bloc (`Chain::apply`) et exige la racine d'état de chaque en-tête, la masse
monétaire, et la liste de ceux qui peuvent voter le bloc suivant. Les réseaux
couvrent : dépôts, retraits et leur libération, soldes bloqués du genesis, tickets des
deux versions, part des mineurs (plusieurs, un seul, aucun ; à parts égales, puis selon le
dépôt à partir d'une hauteur, règle `DEPOSIT_SHARES`, sans le plafond des voix), tirage du comité quand il y a
plus de candidats que de sièges, comité reconduit faute de candidats (et ramené au dépôt
restant), membre mis à l'écart puis revenu, limite du tiers, double vote confisqué,
jetons, pièces uniques, contrats et leur racine de reçus, jetons joints à un appel (la
transaction de sorte 17 : avant la règle, sous la règle, et sous la règle sans celle des
jetons), frais qui montent quand les
blocs sont pleins, récompense divisée par deux, réserve épuisée, fin du brûlage des
frais, règles et frais de création qui changent en cours de route.

À plusieurs hauteurs s'ajoutent des transactions d'essai, bonnes ou mauvaises (chaque
sorte de transaction, puis la même tordue dans tous les sens). Pour chacune, Python dit
si elle est acceptée (part des frais du proposeur, racine d'état obtenue, reçu du
contrat) ou refusée, et pourquoi. Rust doit dire la même chose, **avec le même motif mot
pour mot** : les deux codes font donc les mêmes vérifications dans le même ordre. Une
transaction refusée ne doit rien avoir changé à l'état. Les règles de l'état sont essayées
aussi sur ce que les contrôles de forme refusent déjà (dans un bloc, ils passent toujours
d'abord) : même verdict attendu.

Le 13 décembre 2026 : 6 graines, 588 blocs et 267 000 transactions d'essai, aucun écart.
23 règles changées une par une dans le code Rust (une borne, un `<` devenu `<=`, une
étiquette de hachage…) : les 23 font échouer le test.

Ce que le cœur Rust ne fait pas encore :

- les réseaux à plusieurs fragments : Rust refuse un genesis qui en demande plus d'un ;
- pas de journal : un bloc refusé après exécution arrête la chaîne Rust, il n'est pas
  annulé. Exécuter une proposition puis la retirer vient avec le nœud (étape 5).

Trois précautions prises ici :

- les calculs du cœur sont compilés avec la détection des dépassements
  (`overflow-checks`) : un dépassement arrête le nœud, il ne donne jamais un faux nombre ;
- les espaces refusés au bord d'un nom (jeton, collection, pièce) sont écrits en toutes
  lettres dans `assets.rs`, ils ne dépendent pas des tables Unicode du langage ;
- les hauteurs d'activation du mainnet sont écrites dans `rules.rs` et comparées par le
  test à celles de `regam/upgrades.py` : changer l'un sans l'autre fait échouer le test.

### Le rejeu (étape 4c)

`Chain::commit_block` prend un bloc **et son certificat de finalité**, comme le nœud Python
quand il relit sa base : le certificat d'abord (des votes de plus des deux tiers des voix
du comité, chacun signé par un membre, pour ce bloc, à ce tour), puis les votes du bloc
précédent que le bloc porte (rien d'autre, aucun en double, tous du même tour, assez pour
être un certificat), puis les contrôles et l'exécution de l'étape 4b. La relance d'une
chaîne arrêtée (`RECOVERIES`, `docs/RELANCE.md`) est reprise aussi : elle change l'état.

Les essais : les cinq chaînes de `vecteurs_regles.py` sont rejouées avec leurs certificats
(et une seconde fois sans, les votes étant alors tous vérifiés par leur signature) ; une
chaîne arrêtée par la moitié de son comité ne repart en Rust qu'avec la relance listée ;
un bloc et son certificat sont abîmés de 27 façons (une seule voix, un autre tour, un autre
bloc, des signataires inconnus, une signature fausse, un vote en double, le vote d'un
absent, un proposeur étranger…) et Rust en dit ce que Python en dit, mot pour mot.
14 règles de cette partie changées une par une : 12 font échouer le test, les 2 autres ne
changent rien au résultat (un vote en double ne compte déjà qu'une fois, un inconnu n'a
déjà pas de clé).

`outil rejoue <genesis.json>` lit sur son entrée les blocs et leurs certificats, tels que
le nœud Python les garde, et les rejoue depuis le genesis (ou depuis un point de reprise,
`--reprise`). **Sur un serveur**, `deploy/rejeu-rust.sh` fait tout : il lit la base du
nœud sans l'arrêter ni la modifier, compile le code Rust à part dans `/opt/regam-rust`,
rejoue toute la chaîne et dit `RÉUSSI` ou le bloc où Rust et Python divergent.

```bash
cd /opt/regam && git fetch -q origin main && git show FETCH_HEAD:deploy/rejeu-rust.sh | bash -s main
```

**Le rejeu du mainnet, 13 décembre 2026.** Lancé sur le validateur de Paris, qui a
continué de tourner : Rust a rejoué les blocs 1 à 328 567 depuis le genesis, soit chaque
certificat de finalité, chaque vote, chaque signature, chaque ticket de minage (puzzle de
16 Mio), chaque règle, et retrouvé la racine d'état de chaque en-tête. 1 138 transactions,
352 secondes sur un cœur (environ 930 blocs par seconde), aucun écart.

| | Rejoué par Rust | Affiché par l'explorateur du mainnet |
| --- | --- | --- |
| Empreinte du réseau | `0568fed9…8ff16bcd` | `0568fed9…8ff16bcd` |
| Bloc 328 567 | `8096a60b…eafb332a` | `8096a60b…eafb332a` |
| Racine d'état | `c55a537f…3bfbf4e1` | `c55a537f…3bfbf4e1` |

Le même rejeu a été refait le soir même après l'ajout de la règle `CALL_TOKENS` au code
Rust, pour vérifier que ce changement n'avait rien dérangé : blocs 1 à 329 892, 1 152
transactions, 303 secondes, pointe `746807dd…a327ebf7` et racine d'état `926db6a7…2a9ca04a`
identiques à celles de l'explorateur. Ce rejeu se refait en une commande après chaque
changement du code Rust.

C'était la preuve attendue de l'étape 4. Elle dit que Rust applique les mêmes règles que
Python sur tout ce que le mainnet a vécu jusqu'ici ; elle ne dit rien de ce qu'il n'a pas
encore vécu (les contrats, la version 2 du minage, qui commence au bloc 523 801), que
seules les chaînes d'essai couvrent. Un nœud Rust ne vote toujours pas : il lui manque le consensus (étape 5c), et
il commence par observer (étape 5a).

**Le testnet RSVM de Paris, 13 décembre 2026.** Le même script, lancé sur la chaîne
d'essai du serveur (`REGAM_HOME=/var/lib/regam-rsvm/node1`), où toutes les règles sont
actives depuis le premier bloc : empreinte du réseau `d5279a21…ebab02c6`, 6 425 blocs,
58 transactions, 6 secondes, pointe `b6fc7ea2…03837fd2`, aucun écart. C'est la première
chaîne d'un serveur, et non d'un essai local, où Rust applique aussi les règles que le
mainnet n'a pas encore activées. La part de contrats parmi ces 58 transactions n'a pas été
comptée.

`outil genese <genesis.json>` lit le fichier genesis d'un nœud Python et affiche
l'empreinte du réseau et ses règles : pour le mainnet, l'empreinte doit être
`0568fed9…8ff16bcd`.

```bash
cd rust && cargo run --release --example outil -- genese genesis.json
```

### L'état

`outil racine <reprise.ckpt>` lit le point de reprise qu'un validateur Python écrit toutes les
300 blocs (`/var/lib/regam-validator/reprise.ckpt`), reconstruit l'état et affiche sa racine :
elle doit être celle de l'en-tête du bloc, visible dans l'explorateur. Le fichier ne contient
que l'état public de la chaîne, aucune clé privée.

```bash
cd rust && cargo run --release --example outil -- racine reprise.ckpt
```

### La machine RSVM

`rust/vecteurs_rsvm.py` fait tourner la machine Python sur des scénarios et note, pour chaque
transaction, le reçu exact et l'empreinte de l'état obtenu ; `tests/rsvm.rs` exige les mêmes
de la machine Rust. Trois sources : les contrats d'exemple (toutes leurs fonctions,
arguments et appelants au hasard, données d'appel coupées, gas insuffisant), des cas écrits à
la main (signature post-quantique, appels imbriqués, ré-entrée refusée, 70 contrats en
chaîne, déploiements qui échouent), et des programmes tirés au hasard instruction par
instruction. Le 13 décembre 2026 : plus de 100 000 transactions tirées avec trois graines
différentes, toutes les instructions exécutées, aucun écart. Un prix de gas changé d'une
unité dans le code Rust fait échouer le test.

**Règle `CALL_TOKENS` (jetons joints à un appel, `docs/RSVM.md`) : reprise en Rust.**
La machine Rust a les deux instructions `TOKENID` (B4) et `TOKENVALUE` (B5), valides
seulement là où la règle s'applique (ailleurs elles restent invalides, comme avant), le
déplacement des jetons joints avant la première instruction et leur retour si l'appel
échoue, et le prix de ce déplacement (barème n° 2 : le n° 1, sans un prix changé, plus ces
trois prix-là). La moitié des scénarios ci-dessus tourne sous la règle, avec des appels qui
joignent des jetons détenus ou non, l'autre moitié sans elle. Ces trois prix ont été
décidés le 13 décembre 2026 ; la règle n'a de hauteur sur aucun réseau qui doit durer, et
elle est absente du mainnet.

**Règle `CONTRACT_NFTS` (pièces uniques dans les contrats, `docs/RSVM.md`) : reprise en Rust.**
La machine Rust a les quatre instructions `NFTOWNER` (B6), `NFTSEND` (B7), `NFTID` (B8) et
`NFTNUMBER` (B9), valides seulement là où la règle s'applique, la transaction de sorte 18
(un appel qui joint une pièce : elle passe au contrat avant la première instruction et
revient si l'appel échoue), ses refus avant d'exécuter et dans la file d'attente, et les
prix du barème n° 3 (le n° 2, sans un prix changé, plus ceux-là). Les vecteurs écrits par
Python la couvrent aux trois étages : la machine (`vecteurs_rsvm.py` : un scénario écrit à
la main sous la règle et sans elle, le marché d'exemple, des programmes tirés au hasard),
les règles (`vecteurs_regles.py` : une chaîne où la règle vaut dès le début, une où elle
démarre au bloc 16, et des milliers de transactions d'essai de sorte 18) et la file
(`vecteurs_file.py`). Écrite le 22 décembre 2026 ; prix décidés le même jour ; absente du
mainnet.

Bibliothèques : `ml-dsa` (RustCrypto, FIPS 204, pur Rust), `blake2b_simd`, `scrypt`
(le puzzle de la version 1) et `serde_json` (le fichier genesis). `ml-dsa` n'a
pas encore été auditée de façon indépendante : son accord avec la bibliothèque de Python
(OpenSSL) est vérifié par les vecteurs, dans les deux sens, mais ce point est à revoir
avant qu'un nœud Rust ne signe des votes sur le mainnet.

Mesure du 13 décembre 2026 (un cœur, même machine) :

| | Python | Rust |
| --- | --- | --- |
| Décoder un bloc | 41 µs | 2,2 µs |
| Vérifier une signature | 169 µs | 114 µs |
| Résoudre le puzzle Equihash du mainnet | 0,9 s | 0,13 s |
| Vérifier une preuve Equihash | 23 µs | 5,5 µs |
| Machine RSVM : 8 M de gas d'instructions bon marché (un bloc plein) | 194 ms | 2,1 ms |

La vérification des signatures gagne peu : Python la confie déjà à OpenSSL, écrit en C.
Le gain attendu de Rust est ailleurs : l'exécution des blocs et la machine RSVM (étapes 3
et 4), aujourd'hui en Python pur.

Un mineur plus rapide ne gagne rien de plus : la règle reste un ticket par identité et par
époque. Résoudre plus vite sert seulement à consommer moins.

La machine Rust est environ 90 fois plus rapide sur les instructions bon marché. C'est ce
qui permettra, plus tard et par une règle avec son bloc d'activation, de revoir le facteur 8
appliqué à leur prix et le plafond de gas par transaction. Aucun prix ne change ici : le
barème numéro 1 est repris à l'identique.

## Étape 5a : `regam-noeud`, le réseau

Un second paquet Rust, `rust/regam-noeud`, parle le protocole des nœuds Python
(`regam/noise.py`, `regam/p2p.py`) :

- **le transport chiffré** (`noise.rs`) : la poignée de main
  `Noise_XXhfs_25519+MLKEM768_ChaChaPoly_BLAKE2b`, hybride post-quantique. Les clés de
  session mêlent un secret X25519 et un secret ML-KEM-768 ; chaque côté prouve sa clé de
  nœud, et une seconde clé, ML-DSA-65, par une signature liée à la poignée
  de main (`pqauth.rs`, même preuve que `regam/pqauth.py` ; ce qu'elle garantit dépend du
  réglage `--pq` et de la vérification des empreintes : voir
  `docs/AUTHENTIFICATION-PQ.md`) ; l'empreinte du genesis est liée à la poignée de main, si
  bien qu'un nœud d'un autre réseau ne peut pas la terminer. Rien de cryptographique n'est inventé : X25519
  (`x25519-dalek`), ML-KEM-768 (`ml-kem`), ChaCha20-Poly1305 (`chacha20poly1305`), BLAKE2b ;
- **les enregistrements et les messages** (`wire.rs`) : enregistrements chiffrés de 64 Kio
  au plus, messages de 32 Mio au plus, les neuf types de messages du protocole ;
- **un observateur** (`observer.rs`, commande `regam-noeud observe`) : il se connecte à un
  nœud, dit où il en est, demande les blocs qui lui manquent et reçoit les nouveaux à mesure
  qu'ils deviennent finals. Chaque bloc passe par `Chain::commit_block` de `regam-core` :
  certificat de finalité, votes, signatures, règles, racine d'état. Un seul bloc refusé et il
  s'arrête en disant lequel et pourquoi.

L'observateur ne vote pas, ne propose pas, ne relaie rien et n'envoie aucune transaction. Il
n'a ni clé de validateur ni portefeuille ; sa clé de nœud est tirée au hasard à chaque
lancement. Pour le nœud Python, c'est un pair qui se synchronise.

```bash
cd rust && cargo run --release -p regam-noeud -- observe genesis.json 127.0.0.1:26600 --duree 60
```

Il part du genesis, ou du point de reprise d'un nœud (`--reprise reprise.ckpt`) : il demande
alors au pair le bloc de ce point, et n'accepte le point que si son état donne la racine de
cet en-tête et si le certificat de finalité du bloc est valide. C'est ainsi qu'il rejoint le
mainnet sans faire passer 330 000 blocs par le réseau.

### Ce qui le prouve

- **Les mêmes octets que Python**, sur des vecteurs écrits par le code Python
  (`rust/vecteurs_reseau.py`) : dérivation de clés, chiffrement d'un sens de trafic, poignée
  de main classique entière (rien d'aléatoire une fois les clés données, donc comparable
  octet pour octet), découpage d'un message en enregistrements, messages de l'observateur.
- **La poignée de main hybride en direct, dans les deux sens** (elle tire de l'aléa des
  deux côtés, elle ne se compare donc qu'en la faisant) : Rust appelle un nœud Python,
  Python appelle un nœud Rust, puis des messages de toutes tailles.
- **Un réseau de quatre validateurs Python** qui produit des blocs avec des transactions :
  le nœud Rust rattrape la chaîne depuis le genesis, puis reçoit trente blocs en direct ; sa
  pointe et sa racine d'état sont celles du nœud Python. La même chose depuis un point de
  reprise.
- **Ce qu'il refuse** : un pair qui n'a pas la clé attendue, un autre réseau, un point de
  reprise modifié d'un octet, un bloc dont le certificat n'a qu'un vote (il garde les blocs
  d'avant et s'arrête là), un pair qui se dit d'un autre réseau, un premier message qui
  n'est pas le bon. Un pair qui annonce des blocs et n'en donne aucun est redemandé toutes
  les trois secondes, pas plus.
- **40 mutations** du code du réseau (une règle changée à la fois : le compteur du
  chiffrement, la liaison au genesis, l'ordre des clés, le contrôle du certificat, etc.) :
  les 40 font échouer les tests, 25 par les vecteurs et les essais Rust, 15 par les essais
  en direct avec Python.

### Sur les serveurs, 13 décembre 2026

Le script ci-dessous, lancé sur le serveur de Paris. Les deux nœuds Python observés ont
continué de tourner.

| | Testnet RSVM | Mainnet |
| --- | --- | --- |
| Départ | le genesis | le point de reprise du validateur, bloc 330 900 |
| Blocs reçus par le réseau chiffré et vérifiés | 7 457 | 313 |
| Dont reçus en direct | 56 | 54 |
| Dernier bloc | 7 457, `afacd47c…77d89fec` | 331 213, `03214ef2…51571483` |
| Racine d'état | `cdcad17e…8f6c717b` | `b0c33b7a…50fadccd` |
| Validateurs | 4 | 5 |
| Entre l'heure d'un bloc et son arrivée, au plus | 0,1 s | 0,4 s |

Dans les deux cas le dernier bloc suivi par Rust est celui de la base du nœud Python
(comparaison faite par le script). Pour le mainnet, l'explorateur public affiche la même
empreinte et la même racine d'état au bloc 331 213.

Sur le mainnet, les blocs en direct allaient de 331 160 à 331 213 : le changement d'époque
(dernier bloc d'une époque : 331 200) est donc tombé pendant l'observation, et des blocs
portant des transactions aussi. Sur le testnet, où toutes les règles sont actives, les
blocs en direct qui ont été relevés étaient vides ; ses transactions étaient dans la partie
rattrapée.

Les certificats relevés sur le mainnet portaient 4 votes (40 voix, le quorum est de 34).
L'explorateur affiche 5 signataires pour le bloc 331 213 : il y ajoute le vote arrivé après
la finalité, que le bloc suivant porte.

Ce que cela ne dit pas : deux minutes d'observation ne sont pas des jours. Un nœud qui doit
tenir longtemps (reconnexion, plusieurs pairs, état sur disque) reste à écrire.

### L'essayer sur un serveur

`deploy/observer-rust.sh` fait suivre au nœud Rust, pendant deux minutes, le nœud Python du
serveur. Ce nœud n'est ni arrêté ni modifié ; sa configuration et sa base sont seulement
lues. À la fin, le script compare le dernier bloc suivi par Rust à celui de la base du nœud.

```bash
cd /opt/regam && git fetch -q origin main && git show FETCH_HEAD:deploy/observer-rust.sh | bash -s main
```

Sur une chaîne longue il part du point de reprise du nœud, sinon du genesis
(`REGAM_DEPART=genese` ou `reprise` pour choisir). Le testnet :
`REGAM_HOME=/var/lib/regam-rsvm/node1` devant `bash -s`.

### Ce que ce nœud ne fait pas encore

- Il garde tout l'état en mémoire et n'écrit rien sur disque : chaque lancement repart du
  genesis ou d'un point de reprise, et il ne connaît que les blocs reçus depuis.
- Il parle à un seul pair, qu'on lui désigne ; il n'en cherche pas d'autres et n'accepte
  aucune connexion entrante.
- Il n'a pas de consensus (étape 5c) : il ne propose pas et ne vote pas.

## Étape 5b : la file des transactions et l'API

### La file (`regam-core/src/mempool.rs`)

La file d'attente des transactions du nœud Python (`regam/mempool.py`), reprise contrôle par
contrôle, dans le même ordre et avec les mêmes mots : numéro d'ordre déjà utilisé ou trop
loin, frais sous les frais courants, solde dépassé par tout ce que le compte a déjà en
attente, jeton, pièce ou dépôt demandés deux fois, appel d'un contrat qui n'existe pas,
ticket d'une autre époque ou faux, remplacement qui ne paie pas plus, signature fausse, file
pleine. La sortie vers un bloc suit la même règle : premier arrivé, premier servi, chaque
compte dans l'ordre de ses numéros.

Cette file ne décide rien de la chaîne : un bloc est vérifié en entier, d'où qu'il vienne.
Elle décide de ce qu'un nœud garde et de ce qu'un validateur proposera (étape 5c) ; c'est
pour cela qu'elle doit dire la même chose que celle de Python.

**Ce qui le prouve.** `rust/vecteurs_file.py` fait vivre deux réseaux Python (l'un avec
toutes les règles et les tickets version 2, l'autre comme le mainnet d'aujourd'hui) et note
tout ce qui est présenté à la file d'un nœud, avec sa réponse ; à chaque bloc il y ajoute des
transactions faites pour être refusées. Une seconde file de dix places reçoit les mêmes et
déborde. Rust rejoue le tout (`tests/file.rs`) : dans le jeu du dépôt, 2 670 transactions
présentées à deux files, 55 motifs de refus différents, puis après chacun des 30 blocs ce
qui reste en file, l'ordre de sortie et le prochain numéro de chaque compte. Les essais
croisés refont un jeu neuf à chaque lancement.

51 mutations de la file (un contrôle retiré, affaibli ou déplacé à la fois) : les 51 font
échouer l'essai sur le jeu du dépôt. Six passaient d'abord inaperçues (les frais de création
dans le coût d'une transaction, une pièce détruite puis donnée, des unités détruites ou
jointes à un appel qui attend, la place gardée par un remplacement, un compte sous
calendrier de déblocage, un ticket qui attend déjà) : les vecteurs ont été complétés
jusqu'à ce qu'aucune ne passe.

Deux refus de la file Python ne sont pas dans les vecteurs, faute de pouvoir être provoqués :
le compte d'un autre fragment (le code Rust ne connaît qu'un fragment) et le jeton qui
dépasserait la plus grande quantité possible (2^128 − 1 unités).

### L'API (`regam-noeud/src/api.rs`)

Le nœud Rust répond aux mêmes questions qu'un nœud Python (`regam/rpc.py`), avec les mêmes
champs dans le même ordre et le même texte :

| Route | Réponse |
| --- | --- |
| `GET /status` | où en est la chaîne |
| `GET /account/<adresse>` | solde, numéro d'ordre, dépôt, retraits en cours |
| `GET /validators` | le comité, les membres mis à l'écart |
| `GET /mining/<adresse>` | ce qu'il faut à un mineur pour son ticket |
| `GET /block/<hauteur>` (aussi `/h/`, `/bloc/`) | un bloc que le nœud détient |
| `GET /peers` | à qui le nœud est relié |
| `POST /tx` | une transaction signée ; refusé (403) sauf si le nœud est lancé avec `--tx oui` |

```bash
cd rust && cargo run --release -p regam-noeud -- observe genesis.json 127.0.0.1:26600 --api 127.0.0.1:26700
```

Les transactions que le pair annonce entrent dans la file du nœud Rust si elle les accepte.
Avec `--tx oui`, une transaction donnée à l'API entre dans la file puis est remise au pair,
qui la diffuse : elle arrive dans un bloc comme si elle avait été donnée à un nœud Python.
Sans cette option, le nœud ne fait que lire ; c'est ainsi que le script de serveur le lance.

**Ce qui le prouve** (`tests/test_rust_reseau.py`). Un réseau de quatre validateurs Python
et un nœud Rust qui en suit un : une transaction donnée au nœud Rust est incluse par les
validateurs ; puis la chaîne est arrêtée, et les mêmes questions sont posées aux deux nœuds.
Comptes, minage, comité, refus : mêmes octets, en-têtes HTTP compris. État de la chaîne et
tous les blocs depuis le premier : mêmes champs, mêmes valeurs, sauf ce qui dépend du nœud
(s'il est validateur, ses pairs, les durées qu'il mesure). Une transaction donnée à l'un est
entendue de l'autre, et les deux files comptent la même chose. Un second essai pose les
questions d'un mineur sur le dernier bloc d'une époque, quand la graine du puzzle change.

34 mutations de l'API et de ce qui l'alimente (un champ faux, une transaction non remise au
pair, une file non nettoyée après un bloc…) : les 34 font échouer ces essais.

Ce que l'API Python a et que celle-ci n'a pas encore : jetons, collections, contrats, pools,
historique d'une adresse, appel d'un contrat en lecture, pages du portefeuille et de
l'explorateur. Ces routes répondent « not available on this node yet » (501), jamais une
réponse inventée. Pas de limite de débit par client non plus : cette API n'est à ouvrir que
sur le serveur lui-même (127.0.0.1), pas sur Internet.

### Sur un serveur

`deploy/observer-rust.sh` (plus haut) fait maintenant les deux : pendant que le nœud Rust
suit le nœud Python, il ouvre son API en lecture seule sur le serveur, et
`deploy/comparer-api-rust.py` pose aux deux nœuds les mêmes questions (état, comité, comptes
et minage des validateurs et des comptes vus dans les derniers blocs, trente derniers
blocs). La chaîne avance pendant ce temps : une série de questions ne compte que si les deux
nœuds étaient au même bloc au début et à la fin.

Chaque valeur que les deux nœuds donnent doit être la même. Un champ qu'un seul des deux
donne est listé à part, sans être compté comme un écart : le nœud Rust répond comme la
dernière version du nœud Python, et un serveur peut faire tourner une version plus ancienne.

Deux champs d'un bloc dépendent du nœud qui répond, et ne font plus crier l'outil à tort
(15 décembre 2026, trouvé en répétant l'essai du testnet avec des nœuds Python relancés
juste avant) :

- la racine des reçus qu'un nœud calcule en exécutant le bloc : un nœud Python relancé ne
  l'a pas pour les blocs d'avant sa reprise, il répond « rien », et le nœud Rust, qui a
  tout relu, la donne. Elle n'est comparée que si les deux nœuds la donnent ; la racine
  inscrite dans l'en-tête, elle, l'est toujours ;
- les signataires : chaque nœud garde le certificat qu'il a formé lui-même, avec les
  premiers votes qui lui ont fait un quorum. Deux nœuds peuvent relever des signataires
  différents pour un même bloc. Ces blocs sont dits à part, sans être comptés comme des
  écarts, et sans cacher une autre différence dans le même bloc.

Sans cela, « etat » de `deploy/valider-rust-testnet.sh` pouvait dire « ÉCHEC » pour un
essai qui se passe bien. Quatre cas de plus dans l'essai de cet outil
(`tests/test_rust_reseau.py`).

**Testnet RSVM de Paris, 13 décembre 2026.** 9 685 blocs suivis depuis le genesis, dont 55
en direct ; 42 réponses comparées au bloc 9 631, les mêmes octets pour les deux nœuds. Aucune
transaction n'a circulé pendant l'essai : la file du nœud Rust n'y a rien reçu.

**Mainnet, le même soir, premier essai.** Le suivi a réussi, et la comparaison a annoncé des
écarts qui n'en étaient pas. Le validateur du mainnet tourne avec le code Python d'avant la
règle `CONTRACT_RECEIPTS` (la passerelle publique le montre : pas de champ `rsvm_root` dans
un bloc, pas de `polw2` dans l'état). Son API a donc moins de champs que celle de Rust, et le
comparateur comptait un champ absent comme une différence. Dans ce que le terminal a montré,
les valeurs étaient les mêmes des deux côtés.

Le comparateur a été corrigé comme dit plus haut, puis la situation du mainnet a été
répétée en local : quatre validateurs lancés avec le code Python du 12 décembre, un nœud
Rust qui les suit (les règles plus récentes données comme inactives), 48 réponses comparées :
les mêmes valeurs dans tous les champs communs, et sept champs que cette version de Python
ne donne pas (`block.rsvm_root`, `mining.onion`, `mining.puzzle.algorithm`,
`mining.puzzle.version`, `status.call_tokens`, `status.contract_receipts`, `status.polw2`).

**Mainnet, second essai, 13 décembre 2026.** Départ au point de reprise du validateur (bloc
333 600), 177 blocs reçus et vérifiés, dont 54 en direct, jusqu'au bloc 333 777
(`03ea296a…2bce200c`, racine d'état `87fc331b…22ae0621`, les mêmes dans la base du validateur
et dans l'explorateur public). 44 réponses comparées au bloc 333 724 : les mêmes valeurs dans
tous les champs que les deux nœuds donnent, et les sept champs ci-dessus absents du côté
Python, comme dans la répétition.

Ce que ces essais sur serveur ne disent pas : les blocs en direct étaient vides et aucune
transaction n'a circulé pendant les deux observations, et l'API du nœud Rust y était en
lecture seule. La file des transactions et l'envoi d'une transaction par le nœud Rust ne
sont donc prouvés que par les essais locaux.

## Étape 5c, premier temps : ce que répond un validateur

L'étape 5c se fait en trois temps. Le premier est fait : les règles du vote, comparées à
celles de Python, sans réseau et sans serveur. Le deuxième est un nœud Rust qui vote avec
des validateurs Python sur un réseau local : il est fait, en deux parties (les deux
sections suivantes). Le troisième est un essai sur le testnet de Paris avec une clé du
testnet : il est fait lui aussi, le 15 décembre 2026 (« Étape 5c, troisième temps », plus
bas). Jamais le mainnet à cette étape.

### Ce qui est écrit

`regam-core/src/validator.rs` reprend la partie « consensus » de `regam/node.py` : ce qu'un
validateur répond quand on lui montre quelque chose.

| On lui montre | Il répond | Fonction |
| --- | --- | --- |
| son tour de proposer | un bloc neuf, ou le bloc qui a déjà réuni un quorum avec les votes qui le prouvent ; rien s'il a déjà proposé un autre bloc pour ce tour | `propose` |
| une proposition | son vote pour le bloc, ou pour aucun bloc ; rien si la proposition n'est pas signée par le proposeur du tour | `check_proposal`, `on_proposal` |
| un quorum de votes pour un bloc | il s'attache au bloc, garde le bloc et ces votes sur disque, s'engage | `on_polka` |
| un bloc et son certificat | le bloc devient la pointe, ou le refus dit si c'est le certificat ou le bloc qui est faux | `on_commit` |
| le vote d'un autre | il le note ; un second vote différent du même validateur pour la même étape devient une preuve, mise dans le prochain bloc qu'il propose | `observe_vote` |
| un délai écoulé | son vote pour aucun bloc | `sign_nil` |

Les quatre règles sont celles de Python : voter pour une proposition valide sauf si on est
attaché à un autre bloc ; s'attacher au bloc qui réunit un quorum ; ne se détacher que sur
la preuve d'un quorum plus récent pour un autre bloc ; ne jamais signer deux votes
différents pour la même hauteur, le même tour et la même étape. Redemandé, le validateur
redonne son premier vote.

Ce qu'il a signé et le bloc auquel il est attaché sont écrits sur disque avant que le vote
ne parte, dans les deux fichiers du nœud Python et au même format : le fichier de
signature est le même texte au caractère près, le fichier du bloc les mêmes octets. Un
validateur qui passerait d'un programme à l'autre garderait donc sa mémoire.

Autour, dans le reste de la bibliothèque : composer un bloc (`Chain::build_block`),
l'exécuter à part sans toucher à l'état tant qu'il n'est pas final
(`Chain::execute_pending`, `Chain::finalize`), garder un vote arrivé après la fin du bloc
(`Chain::add_tip_vote`), désigner le proposeur d'un tour (`select_proposer`), la
proposition et sa signature (`Proposal`, `proposal_hash`).

Ce qui n'était pas écrit à ce premier temps : les tours et leurs délais
(`regam/driver.py`) et l'envoi des propositions et des votes sur le réseau, venus depuis
(les deux sections suivantes).

### Ce qui le prouve

`rust/vecteurs_vote.py` fait vivre deux réseaux Python de quatre validateurs : l'un avec
toutes les règles (30 blocs), l'autre comme le mainnet d'aujourd'hui, sans contrats et
avec les tickets version 1 (12 blocs). Le premier validateur de chacun est le témoin : tout
ce qu'on lui demande est noté avec sa réponse, et après chaque demande son état et le
contenu de ses deux fichiers. Le réseau ne fait pas que des blocs sans histoire :

- des tours sans proposition, des engagements perdus, un bloc qui revient à un tour
  suivant avec sa preuve, proposé par le témoin ou par un autre ;
- le témoin attaché seul à un bloc que les autres quittent : cinq preuves qui ne doivent
  pas le détacher (trop peu de votes, un quorum du tour même, un quorum du tour de son
  verrou, les votes d'un autre bloc, ceux d'un autre tour), puis la bonne ;
- des propositions qui ne méritent aucun vote : autre hauteur, autre proposeur, nom de
  l'un et signature de l'autre, signature faite pour une autre preuve ou un autre tour ;
- un bloc daté une milliseconde trop loin (refusé) et un à la limite exacte (accepté), un
  bloc qui ne s'exécute pas, un bloc au bon titre et au contenu changé ;
- un proposeur qui propose deux blocs pour un tour ; un quorum qui arrive après le délai ;
- des certificats qui ne prouvent rien : trop peu de votes, un autre tour, des votes à la
  place d'engagements, un autre bloc, le bloc précédent ; deux validateurs sur trois ;
- dix-sept redémarrages : après un vote, après un engagement, après une proposition,
  après la fin du bloc ;
- onze fois le fichier du bloc changé sous lui : coupé, allongé, effacé, d'un autre tour,
  d'une autre hauteur, d'un autre bloc, avec trop peu de votes, et deux fois remis en état ;
- un double vote : la preuve gardée, remplacée à sa place, composée dans un bloc parmi
  dix-neuf autres qui ne valent rien, puis punie ; un vote arrivé après la fin de son bloc ;
- plus de tickets et de transactions en attente qu'un bloc n'en porte ; un bloc composé
  avec une horloge en retard ; les blocs manqués par le témoin absent, puis rattrapés ;
- une époque entière où le témoin n'a pas de siège : il suit, et ne signe rien.

Rust rejoue le tout avec la clé du témoin (`tests/vote.rs`). Dans le jeu du dépôt :
822 demandes, 451 votes, 103 transactions, 42 blocs. À chaque ligne il
doit répondre la même chose, et après chaque ligne dix-huit éléments sont comparés : la
pointe et son tour, les votes qui la portent, le comité, le bloc tenu et son tour, le bloc
gardé avec ses votes, tout ce qui est signé, les preuves, la file, le bloc en attente, et
le contenu des deux fichiers. Les blocs que le témoin propose ou compose sont comparés
octet pour octet à ceux de Python.

`tests/test_rust.py` refait un jeu neuf à chaque lancement, avec une autre graine, et le
donne à Rust. Quarante autres graines ont été essayées à la main, sans un écart.

**Les essais sont-ils assez durs ?** 89 règles du code Rust ont été changées une par une
(une borne décalée, un contrôle retiré, un fichier écrit trop tard, un champ non comparé) :
les essais doivent alors échouer. Les 89 changements sont attrapés par le jeu du dépôt. Les
premiers passages en avaient laissé passer dix ; chacun a montré un cas que le jeu ne
contenait pas (par exemple un quorum pour un autre bloc dans le tour même du verrou, ou un
compte déjà puni qui garde une part de son dépôt), et le cas a été ajouté.

### Le disque refuse d'écrire : un défaut du nœud Python, corrigé

En écrivant cette partie, un défaut est apparu dans le nœud Python. Si le disque refusait
d'écrire, la première demande levait une erreur ; redemandé pour la même étape, le nœud
donnait le vote alors que rien n'était sur le disque (vérifié : le second appel renvoyait
un vote, le fichier n'existait pas). S'il redémarrait à ce moment, il avait oublié ce vote
et pouvait en signer un autre. Il en allait de même pour un bloc proposé une seconde fois.

Corrigé le 14 décembre 2026 dans `regam/node.py`, et le code Rust suit la même règle : tant
que l'écriture échoue, le validateur ne donne ni vote ni proposition, autant de fois qu'on
le lui demande ; quand le disque revient, il écrit d'abord, puis donne. Si seul le bloc
auquel il s'attache ne peut pas être gardé, il ne s'engage pas. Le nœud ne lève plus
d'erreur : il reste relié aux autres, suit la chaîne tant que sa base de blocs peut
s'écrire, et le dit une fois dans son journal (« ALERTE : l'état de signature ne s'écrit
pas sur le disque »), puis une fois quand l'écriture reprend.

`tests/test_signature_sur_disque.py` : sept essais, qui échouent tous sur le nœud d'avant
la correction. Un vote, une proposition, un bloc proposé de nouveau, un engagement, le
bloc seul impossible à garder, un réseau de quatre validateurs qui continue sans celui
dont le disque refuse puis le reprend, et quatre vrais nœuds sur le réseau local. Côté
Rust : `rien_n_est_signe_qui_ne_soit_d_abord_sur_le_disque` et, dans le rejeu, un quorum
montré alors qu'un dossier occupe la place du fichier du bloc. Onze changements faits à la
main dans la correction (neuf en Python, deux en Rust) sont tous attrapés.

Une limite : après un échec d'écriture, un bloc neuf que le validateur voulait proposer
est perdu pour ce tour (le tour passe au suivant par son délai). C'est sans danger, et
pareil dans les deux programmes.

Cette correction ne change rien sur les serveurs tant qu'ils ne sont pas mis à jour.

### Ce que ce premier temps ne dit pas

- Les signatures du témoin ne sont pas comparées : Python tire un aléa, Rust non. Celles
  de Rust sont vérifiées avec la clé publique du témoin.
- Rien n'a tourné sur un réseau : ni délais, ni messages perdus ou en retard, ni deux
  validateurs Rust ensemble. C'est le deuxième temps (les délais et les messages perdus :
  section suivante, sur une horloge simulée).
- Dans le réseau « toutes les règles », un double vote prend la moitié du dépôt, et non
  tout comme sur le mainnet, pour que « déjà puni » et « plus rien à prendre » soient deux
  refus distincts. Dans l'autre, un bloc porte au plus trois tickets. Ce sont des
  réglages des genesis d'essai ; aucune règle du mainnet n'est concernée.
- Le plafond de dix mille votes dans le fichier du bloc n'est pas essayé.

## Étape 5c, deuxième temps, première partie : les tours et leurs délais

Le premier temps dit ce qu'un validateur répond. Celui-ci dit **quand** : à quel moment il
propose, combien de temps il attend une proposition ou un accord, quand il passe au tour
suivant, quand un bloc est final. C'est le rôle de `regam/driver.py` dans le nœud Python.

Le deuxième temps a deux parties. Celle-ci est dans la bibliothèque et se prouve sans
réseau. L'autre est le nœud qui vote pour de bon avec des validateurs Python sur un réseau
local (section suivante).

### Ce qui est écrit

`regam-core/src/driver.rs` reprend `regam/driver.py`. Il ne lit ni horloge ni réseau :
celui qui le fait tourner lui donne l'heure à chaque appel, lui remet ce qui arrive, lui
demande l'heure de son prochain délai, et envoie ce qu'il dépose dans `out`. Le même code
tourne ainsi sur une horloge simulée (les essais) ou sur une vraie (le nœud, plus tard).

| On lui remet | Fonction | Il peut en sortir |
| --- | --- | --- |
| une proposition reçue | `on_proposal` | son vote ; « à faire suivre » ou non |
| un vote reçu | `on_vote` | son engagement, un bloc final ; « à faire suivre » ou non |
| un délai échu | `ring` | sa proposition, son vote pour aucun bloc, le tour suivant |
| des blocs finals reçus en rattrapage | `on_blocks` | le nombre de blocs pris, le motif du refus |
| rien depuis un moment | `regossip` | sa proposition et tous les votes du bloc en cours, renvoyés |

Quatre délais, les mêmes que Python, au bit près de leur heure :

| Délai | Durée | À l'échéance |
| --- | --- | --- |
| son tour de proposer | la pause entre deux blocs, comptée depuis le dernier bloc final (tour 0), sinon tout de suite | il propose |
| pas de proposition | la pause, plus l'attente d'une proposition, allongée de moitié à chaque tour | il vote pour aucun bloc |
| votes partagés | une attente fixe, armée quand les votes reçus font un quorum sans qu'un bloc l'ait à lui seul | il s'engage pour aucun bloc |
| engagements partagés | une attente fixe, armée quand les engagements reçus font un quorum sans qu'un bloc l'ait à lui seul | tour suivant |

Les règles reprises : un bloc est final dès que plus des deux tiers des voix s'y sont
engagées, à n'importe quel tour ; quand plus d'un tiers des voix est déjà dans un tour plus
avancé, le nœud le rejoint ; une seule proposition par tour ; rien n'est gardé d'un tour
à plus de 64 tours du sien ; un délai d'un tour passé ou d'un bloc passé ne fait rien.

La mémoire des blocs proposés est bornée comme dans le nœud Python : deux blocs au plus
sous un même identifiant, et un budget d'octets pour tous ceux d'une hauteur (64 Mio).
Quand le budget est atteint, les tours passés cèdent la place, puis, pour le tour en
cours seulement, les tours à venir les plus lointains. Deux blocs restent toujours : celui
que le nœud a exécuté pour le voter, et celui auquel il est attaché.

Deux retouches dans `validator.rs` : celui qui signe est maintenant un trait (`Signer`),
la clé en mémoire n'étant qu'une façon de signer parmi d'autres ; et le validateur garde,
à côté du bloc auquel il est attaché, les octets de ce bloc.

### Ce qui le prouve

`rust/vecteurs_tours.py` fait tourner de vrais pilotes Python sur une horloge simulée,
reliés par un réseau simulé qui retarde, perd et mélange les messages. Tout ce qui arrive
au pilote d'un des nœuds, le témoin, est noté avec l'heure exacte, et tout ce qui en sort ;
après chaque ligne, son état. Six chaînes :

- **« égal »** : quatre validateurs de même poids, toutes les règles, un ennui par bloc :
  le proposeur coupé du réseau, tous les messages lents et dans le désordre, les
  engagements perdus, le témoin coupé pendant un bloc puis pendant plusieurs (il rattrape),
  le témoin redémarré au milieu d'un bloc, puis après des tours ratés, la proposition qui
  n'arrive jamais au témoin, ou après son délai, l'horloge d'un proposeur en avance de neuf
  secondes, le témoin que personne n'entend, des messages qu'un pilote doit laisser (autre
  hauteur, tour trop lointain, signataire inconnu, genre de vote inconnu). Le témoin seul
  voit un quorum, s'attache au bloc, et le propose de nouveau au tour suivant avec les votes
  qui le prouvent. Un validateur signe deux votes pour la même étape : la preuve est dans
  les mains du témoin, puis dans un bloc ;
- **« inégal »** : poids 5, 10, 7 et 3, les règles du mainnet d'aujourd'hui ;
- **« plafond »** : le témoin seul, et une main qui lui écrit chaque proposition et chaque
  vote. La mémoire des blocs est remplie jusqu'à son plafond (abaissé à quelques blocs pour
  l'essai, à la même ligne dans les deux programmes) : un troisième bloc sous un même
  identifiant (refusé), un tour à 64 tours du sien (pris) puis à 65 (refusé), les tours passés qui cèdent, le bloc tenu qui reste quoi
  qu'il arrive, trois redémarrages, un faux bloc sous le bon identifiant, les engagements
  qui arrivent avant le bloc, un délai de votes partagés qui sonne après l'accord ;
- **« poids »** : poids 5, 13, 12 et 6. Sur 36 voix, un quorum est 25 et un tiers 12 :
  exactement un tiers ne suffit pas à faire rejoindre un tour, exactement un quorum
  suffit à s'attacher et à rendre un bloc final ; le témoin redémarre et retrouve sa
  propre proposition avant son tour, il ne propose pas une seconde fois ;
- **« spectateur »** : le témoin n'a pas de siège (poids des autres : 5, 12, 12 et 6, soit
  35 voix). Il suit les tours, rend les blocs finals, et ne signe jamais rien. Une voix de
  plus qu'un tiers le fait changer de tour ; le dernier délai d'un tour qu'il a quitté ne
  le fait pas reculer ;
- **« disque »** (ajoutée avec la correction du vote redemandé, à la fin de cette page) :
  le témoin seul parmi quatre validateurs de même poids. Son disque refuse ce qu'il signe,
  puis le reprend : le vote qu'il avait décidé pendant la panne part au retour du disque,
  redemandé à chaque période, et jamais un autre.

Rust reçoit les mêmes choses aux mêmes heures (`tests/tours.rs`). Dans le jeu du dépôt :
977 lignes, 499 votes, 163 transactions, 62 blocs, 68 délais qui sonnent, 7 redémarrages,
166 redemandes, 14 changements d'état du disque. À chaque ligne, ce qui sort du pilote doit être identique,
dans l'ordre, octet pour octet ; puis trente-deux éléments sont comparés : hauteur, tour,
étape, tours qui ont une proposition, votes et engagements de chaque tour dans leur ordre
d'arrivée, blocs gardés et leur tour, octets gardés, blocs refusés, délais armés avec leur
heure au bit près, la pointe, le comité, le bloc tenu, tout ce qui est signé, les preuves,
la file, le contenu des deux fichiers de signature, et s'il reste un verrou à redemander.
Deux contrôles s'ajoutent : un
délai ne sonne pas un instant avant son heure (essayé au plus petit pas d'horloge avant),
et entre deux lignes rien n'est échu que Python n'ait sonné.

Pour que les octets se comparent, le témoin Rust signe ici avec les signatures que le
témoin Python a faites (elles sont dans le fichier, chacune vérifiée avec sa clé
publique) : Python tire un aléa en signant. La signature de Rust est essayée au premier
temps.

À cause de cet aléa, une même graine ne redonne pas deux fois le même réseau. Le
générateur vérifie donc que le jeu qu'il écrit pour le dépôt contient bien chacun des
soixante et un cas attendus, et refuse de l'écrire sinon. `tests/test_rust.py` refait un
jeu neuf à chaque lancement et le donne à Rust. Soixante-dix autres graines ont été
essayées à la main au fil de l'écriture, les trente dernières sur la version du dépôt,
sans un écart. Soixante de plus après l'ajout de la chaîne « disque », sans un écart non
plus.

**Les essais sont-ils assez durs ?** 106 règles de `driver.rs` ont été changées une par
une (une borne décalée, un contrôle retiré, un délai armé deux fois, un ordre inversé) ;
les dix dernières sont celles du vote redemandé. 93 font échouer l'essai sur le jeu du
dépôt. Les 13 autres ne changent rien de visible, et voici pourquoi :

| Changement | Pourquoi rien ne change |
| --- | --- |
| la pause comptée depuis maintenant et non depuis le dernier bloc final | un bloc neuf commence toujours à l'instant même où le précédent est final |
| un délai d'un autre bloc pris pour celui du bloc en cours | tous les délais sont annulés à chaque nouveau bloc |
| le délai « pas de proposition » accepté hors de son étape | le vote vérifie lui-même l'étape |
| après un engagement pour aucun bloc, les votes ne sont pas recomptés | émettre l'engagement les recompte déjà ; un nœud sans siège n'a rien de neuf à compter |
| une proposition d'un autre bloc acceptée par le pilote | le validateur la refuse juste après |
| dernier recours du budget : autre ordre, pas d'arrêt, tour en cours chassé (3 changements) | à ce point il reste au plus un bloc ordinaire, celui du tour en cours |
| le bloc déjà exécuté n'est pas essayé le premier | cela n'épargne que du travail ; un bloc refusé est oublié dès que le bon est final |
| un quorum d'engagements pour aucun bloc traité comme un bloc | aucun bloc ne porte cet identifiant |
| le pilote continue sur un tour qui n'est plus le sien après s'être engagé | les tables de votes sont vides après un nouveau bloc |
| un certificat refusé condamne le bloc | impossible par les entrées du pilote : chaque vote compté a été vérifié à son arrivée |
| le budget des blocs gardés n'est pas contrôlé après un verrou redemandé | la première demande a déjà exécuté le bloc et pris le verrou en mémoire : la seconde ne change rien à ce qui doit rester |

Les passages d'avant en avaient laissé passer vingt-neuf autres. Vingt-sept montraient un
cas que le jeu ne contenait pas ; deux, un cas que le hasard du réseau n'amenait pas à
chaque fois. Tous ont été ajoutés aux chaînes écrites à la main : « plafond », « poids » et
« spectateur » viennent de là.

Ce que le hasard décide encore : sur les 93 changements attrapés, 92 le sont par les
quatre chaînes écrites à la main seules (ces trois-là et « disque »), dont le déroulement
est écrit d'avance. Le dernier (l'heure du dernier
bloc non notée après un rattrapage) a besoin d'un rattrapage en plein réseau ; le
générateur exige qu'il y en ait un dans le jeu du dépôt.

### Ce que cette partie ne dit pas

- Dans ces essais rien ne tourne sur un vrai réseau ni sur une vraie horloge : un pilote
  Rust parmi des pilotes Python, et deux pilotes Rust ensemble, c'est la section suivante.
- Le réseau simulé imite ce que le service du nœud Python fait d'un message (une seule
  fois au pilote, puis aux autres). Le service lui-même, ses connexions et son rattrapage
  ne sont pas dans cet essai.
- Les durées sont celles de l'essai (pause d'une seconde, deux secondes pour proposer).
  Ce sont des réglages du nœud, pas des règles de la chaîne.
- Le budget de 64 Mio n'est pas atteint pour de bon : le plafond est abaissé pour l'essai.
- Les réglages des genesis d'essai (époques de dix blocs, comité de trois au moins) ne
  touchent aucune règle du mainnet.

## Étape 5c, deuxième temps, seconde partie : un nœud Rust qui vote, sur un réseau local

Le nœud Rust prend un siège de validateur parmi des validateurs Python : il propose des
blocs, il vote, il mine son ticket. **Sur un réseau d'essai qui ne quitte pas la machine,
et nulle part ailleurs.** Aucun serveur n'a été touché.

### Ce qui est écrit

`regam-noeud/src/service.rs` reprend `regam/service.py` : la chaîne, le pilote des tours et
plusieurs pairs, reliés. Ce que le nœud fait d'un message : une fois au pilote, puis aux
autres pairs s'il était neuf et valide.

- **Plusieurs pairs.** Il appelle ceux qu'on lui nomme (`--pair`), les rappelle toutes les
  secondes s'ils tombent, et accepte des connexions (`--ecoute`). Pour chaque pair, un fil
  écoute et un autre envoie : un pair lent ne retient personne, et il est écarté quand
  trop de messages l'attendent.
- **Ce qu'il fait suivre.** Seulement ce qu'il a vérifié. Un pair qui envoie un vote, une
  proposition ou une transaction dont la signature est fausse sous la clé de son auteur
  est écarté ; un message seulement en retard ou inutile ne l'est pas.
- **Le rattrapage.** Il demande les blocs qui lui manquent au pair le plus avancé, vérifie
  le certificat de chacun, et donne les siens à qui les demande.
- **Le ticket de minage**, à chaque époque, dans les deux versions (celle du mainnet
  d'aujourd'hui et celle de la règle `POLW2`) : sans lui un validateur perd son siège.

Avant de signer quoi que ce soit, le nœud s'en tient à trois choses :

1. **Il rattrape d'abord.** Tant qu'un pair est plus avancé que lui, il suit et ne signe rien.
2. **Il lit son fichier de signature à ce moment-là seulement**, contre la chaîne qu'il a
   rattrapée. Un fichier illisible arrête le nœud.
3. **Si le fichier dit qu'il a déjà signé plus loin que la chaîne qu'il voit, il continue
   de suivre.** Il ne signe pas avec une partie de sa mémoire hors d'atteinte.

Ce nœud garde la chaîne en mémoire : après un arrêt il la relit depuis le genesis chez ses
pairs. Ces trois règles font que ce qu'il avait signé avant l'arrêt le lie toujours après.

Où il refuse de voter, avant d'avoir rien signé :

| Refus | Pourquoi |
| --- | --- |
| le mainnet, et tout réseau qui porte son numéro (7342) | un vote signé pour le numéro d'un réseau réel est un vote sur ce réseau (`docs/NUMERO-DE-RESEAU.md`). Les numéros réservés sont dans `regam-core/src/rules.rs`, les mêmes que `regam/upgrades.py` |
| un pair qui n'est pas sur la machine, une écoute ailleurs que sur `127.0.0.1` | à cette étape il ne vote que sur un réseau local |
| une clé sans dossier (`--cle` sans `--dossier`) | ce qu'il signe est écrit sur disque avant de partir : il lui faut l'endroit |

```bash
cd rust && cargo build --release -p regam-noeud
target/release/regam-noeud valide genesis.json --pair 127.0.0.1:26656 --pair 127.0.0.1:26657 \
    --cle cle-essai.json --dossier /tmp/validateur-rust
```

Sans `--cle`, le nœud suit par plusieurs pairs et ne signe jamais. Le fichier de clé et le
fichier de signature (`sign_state.json`) sont ceux d'un nœud Python, au même format.
**Une clé, un seul programme à la fois** : deux nœuds lancés avec la même clé, Python ou
Rust, signeraient chacun de leur côté. Rien dans les fichiers ne l'empêche.

**La preuve post-quantique de son identité** (`docs/AUTHENTIFICATION-PQ.md`). Avec
`--dossier`, le nœud y garde sa clé ML-DSA de réseau (`node_pq_key.json`) et ce qu'il a
retenu de ses pairs (`pq_pins.json`), aux mêmes formats qu'un nœud Python. Il affiche
`cle_pq <empreinte> mode <réglage>` au démarrage. `--pq learn|pinned|required` dit quoi
faire d'un pair sans preuve (`learn` par défaut) ; `--pq non` le fait se conduire comme un
nœud d'avant, sans clé ; `--pq-pair <clé de nœud>=<empreinte>` fixe l'empreinte d'un pair.
Un pair refusé est écrit dans le journal avec la raison (un refus entrant : une fois par
raison toutes les dix minutes).

Depuis la 0.9.5, le nœud Rust suit les mêmes règles que le nœud Python, lues dans les
mêmes vecteurs : la table d'admission (`pqauth::decide`), le fichier `pq_pins.json`
(format 2, mêmes octets lus, refusés et écrits, même verrou `pq_pins.json.lock`, relu
avant chaque décision), les pairs donnés par `--pair clé@hôte:port` toujours retenus
quelle que soit la limite des 4 096 empreintes apprises, et la poignée de main hybride
complète rejouée octet pour octet dans les deux rôles (`tests/hybride.rs`). Ce qui lui
manque : la commande de l'opérateur (`regam pq` ne lit pas un dossier Rust) et le carnet
d'adresses. `--pq learn` ne protège de rien : il sert aux essais avec des nœuds d'avant.

Autour, dans la bibliothèque : la recherche du ticket qu'on peut arrêter quand l'époque
change (`polw::solve`, `polw::solve2_until`), la transaction du ticket
(`Transaction::ticket`), jusqu'où va le fichier de signature (`validator::signed_up_to`),
les numéros de réseau réservés (`rules::NETWORK_NUMBERS`). Dans le nœud : une connexion
qui se sépare en un côté qui écoute et un côté qui envoie (`Link::split`).

### Ce qui le prouve

`tests/test_rust_validateur.py` lance de vrais nœuds Python (`NodeService`) et le
programme Rust sur la machine, reliés par le réseau chiffré. Douze essais, le dernier
ajouté avec la correction du vote redemandé (à la fin de cette page), en deux variantes :

| Essai | Ce qu'il montre |
| --- | --- |
| trois validateurs Python et un Rust | Rust rattrape, prend son siège, propose des blocs que les Python rendent finals (certains portent des transactions), ses engagements sont dans leurs certificats, il mine son ticket à chaque époque, et les quatre ont la même chaîne, bloc pour bloc |
| les règles du mainnet d'aujourd'hui | le même siège sans contrats et avec le ticket de première version |
| quatre sièges, deux Python éveillés | aucun bloc sans la voix de Rust : la chaîne avance quand il est là, s'arrête quand on le tue, repart quand il revient avec son fichier de signature, au bloc même où il avait été tué |
| le fichier de signature fixe un vote | il dit que Rust a voté « aucun bloc » au premier tour du bloc en cours ; un validateur sans mémoire voterait le bloc proposé ; celui-ci redonne son premier vote, le tour échoue, le bloc est final à un tour suivant |
| le fichier va plus loin que la chaîne | il suit et ne signe rien ; le fichier reste tel quel. Fichier illisible : le nœud s'arrête sans avoir signé |
| les refus | chaque numéro de réseau réservé de `regam/upgrades.py`, des pairs d'une autre machine, une écoute sur toutes les adresses, une clé sans dossier |
| deux Rust et deux Python | un Python appelle un Rust, un Rust appelle l'autre ; un Python s'arrête : les deux Rust et le dernier Python continuent, chaque certificat porte les deux voix Rust ; un nœud Python qui ne connaît qu'un nœud Rust reçoit de lui toute la chaîne, puis la suit |
| sans clé, et sans minage | le nœud sans clé suit et ne signe rien ; le validateur qui ne mine pas perd son siège aux époques suivantes, continue de suivre et ne signe plus |
| un pair qui forge un vote | des votes inutiles mais honnêtes ne lui valent rien ; un vote au nom d'un validateur sous la signature d'une autre clé le fait écarter |
| un bloc sans son certificat | refusé, le pair écarté ; les mêmes blocs avec leurs certificats sont pris |
| le disque refuse d'écrire | Rust le dit, ne signe rien, les trois Python continuent sans lui ; le disque revient, il signe de nouveau au bloc suivant |
| le disque refuse, et sa voix est nécessaire | quatre sièges, deux Python et Rust : la chaîne attend tant que le disque de Rust refuse (son état de signature, ou seulement le bloc auquel il s'attache) ; le disque revient, elle repart seule, sans qu'on redémarre rien, et chaque certificat porte de nouveau la voix de Rust |

Dans chaque essai, à la fin : aucun nœud Python ne tient deux votes différents du
validateur Rust pour une même étape, aucun bloc ne porte de preuve de double vote, son
dépôt est entier.

**Les essais sont-ils assez durs ?** Douze règles du nœud ont été retirées ou abîmées une
par une (voter sur un réseau au numéro du mainnet, parler à une autre machine, voter avant
d'avoir rattrapé, voter sans lire son fichier, voter alors que le fichier va plus loin,
signer dès le départ, garder un pair qui forge un vote, garder un pair qui donne un bloc
sans certificat, ne rien faire suivre, ne donner aucun bloc, ne pas miner, envoyer un vote
à la signature abîmée) : chaque fois un essai échoue. Une treizième depuis la correction du
vote redemandé (ne jamais redemander) : les deux variantes du dernier essai échouent.

**Une course de trois minutes** (à la main, hors de la suite) : deux validateurs Rust et
deux Python, un bloc toutes les 50 ms, des transferts en continu. 2 462 blocs, proposés
par chacun à tour de rôle (623 et 605 par les Python, 641 et 593 par les Rust), 3 676
transactions, 123 époques et autant de tickets minés par chaque nœud Rust. Les deux nœuds
Rust finissent sur le même bloc que les Python. Aucun pair écarté, aucune faute relevée
par les nœuds Python dans ce que Rust leur envoie, aucun double vote. La suite, elle, a été
lancée douze fois de rang : un seul échec, dû à un seuil de l'essai trop serré, corrigé.

### Un second défaut du nœud Python, trouvé ici, corrigé depuis

Quand le disque refuse d'écrire, le validateur ne donne pas son vote (c'est la correction du
14 décembre). Mais le pilote des tours ne le lui redemandait pas dans le même tour : il
avait déjà noté l'étape comme faite. Si les autres validateurs avaient le quorum sans lui,
rien ne se voyait, il revotait au bloc suivant. Si sa voix était nécessaire, **la chaîne
attendait, et continuait d'attendre après le retour du disque**, jusqu'à ce qu'on redémarre
ce nœud.

Vérifié sur des nœuds Python seuls : quatre sièges, trois validateurs éveillés, le disque
de l'un refusé pendant une seconde et demie puis rendu. Six secondes après, la chaîne était
au même bloc, le nœud au tour 0, son vote jamais parti. Le pilote Rust faisait de même,
puisqu'il suit Python ligne à ligne.

Ce n'était pas un danger pour ce qui est signé : aucun vote ne partait sans être écrit.
C'était un arrêt possible, que le redémarrage du nœud levait. Corrigé le 14 décembre 2026
dans les deux programmes, dans une branche à part : voir « Le vote redemandé quand le
disque revient », à la fin de cette page.

### Ce que cette partie ne dit pas

- **Aucun serveur.** Le nœud n'a voté que sur cette machine, avec des clés tirées pour
  l'essai. Le testnet de Paris est le troisième temps.
- **Le testnet devra porter son propre numéro.** Le nœud Rust refuse le numéro 7342 ; un
  testnet créé avant le 14 décembre 2026 le porte encore (`docs/NUMERO-DE-RESEAU.md`).
- **Pas de base de blocs.** La chaîne est en mémoire : chaque lancement la relit depuis le
  genesis chez ses pairs, et le nœud ne donne aux autres que les 2 000 derniers blocs.
- **Pas de recherche de pairs, pas de garde.** Il ne parle qu'aux pairs qu'on lui nomme. Il
  n'a ni les limites de débit ni le bannissement du nœud Python (`regam/guard.py`) : un pair
  écarté peut rappeler. Suffisant sur une machine, pas sur un réseau ouvert.
- **Les durées sont celles des essais** (un bloc toutes les 50 ms). Les délais sont des
  réglages (`--delais`), pas des règles. Sans ce réglage, depuis le troisième temps, le nœud
  prend ceux d'un nœud Python lancé par `regam node` sur le même réseau.
- **Un arrêt brutal seulement.** Le nœud s'arrête à la fin de sa durée ou quand on le tue ;
  ce qu'il a signé est déjà sur disque dans les deux cas.
- Le refus du mainnet par son empreinte ne peut pas être essayé sans son fichier genesis,
  qui n'est pas dans le dépôt ; le refus par son numéro, qui le couvre aussi, l'est.

## Étape 5c, troisième temps : un validateur Rust sur le testnet

Le troisième temps met le nœud Rust qui vote sur le testnet RSVM d'un serveur, à côté de
ses quatre validateurs Python. **Ce qui est fait ici : le script, sa répétition sur une
machine, puis l'essai sur le serveur de Paris, le 15 décembre 2026.** Sur ce serveur, seul
le testnet a été touché : jamais le mainnet, qui y tourne aussi.

### Ce qui change par rapport au deuxième temps

Dans les essais du deuxième temps, le validateur Rust a son siège dans le genesis. Sur un
testnet qui tourne, il n'y en a pas pour lui : il doit **entrer** au comité comme n'importe
quel nouveau validateur. Des RGC d'essai, un dépôt, un ticket miné en candidat, puis le
tirage au début de l'époque suivante.

Le programme n'a presque pas changé. Les validateurs du testnet de Paris écoutent tous sur
`127.0.0.1` : le nœud Rust garde donc ses refus du deuxième temps (le mainnet, tout réseau
qui porte son numéro, tout pair qui n'est pas sur la machine). Une seule chose a été
corrigée dans `regam-noeud/src/main.rs` :

- **Les délais sans `--delais`.** Le nœud prenait ceux de la bibliothèque : une proposition
  attendue 2 secondes. Un nœud Python lancé par `regam node` l'attend deux fois la durée
  d'un bloc, 2 secondes au moins : 4 secondes sur le testnet de Paris et sur le mainnet.
  Le validateur Rust aurait renoncé à une proposition lente avant les validateurs Python
  avec lesquels il siège. Il prend maintenant les mêmes délais qu'eux, et les écrit au
  démarrage (ligne `delais`).

### Le script

`deploy/valider-rust-testnet.sh`, lancé depuis le code du testnet :

```bash
cd /opt/regam-rsvm && git pull --ff-only origin main && bash deploy/valider-rust-testnet.sh
```

1. il compile le nœud dans `/opt/regam-rust`, sans rien écrire dans le code ;
2. il crée une clé d'essai dans `/var/lib/regam-rsvm-rust` (ou garde celle qui y est) ;
3. il lui envoie 10 005 RGC d'essai depuis le fonds d'essai du testnet (`faucet.json`) et
   bloque un dépôt de 10 000, celui d'un validateur du testnet ;
4. il lance le nœud en arrière-plan pour trois heures, sous le compte `regam` des nœuds du
   testnet, avec les quatre validateurs Python comme pairs et son API en lecture seule ;
5. il attend que le nœud ait rattrapé la chaîne et commence à voter.

Le nœud mine alors son ticket et entre au comité au début de l'époque suivante.

| Commande | Ce qu'elle fait |
| --- | --- |
| `bash deploy/valider-rust-testnet.sh etat` | où en est l'essai : ce que dit le nœud Rust, puis ce que les validateurs Python en gardent (siège, ticket, dépôt, blocs qu'il a proposés et qu'ils ont rendus finals, certificats qui portent sa voix, preuve de double vote), puis les mêmes questions aux deux API (`deploy/comparer-api-rust.py`) |
| `… arreter` | arrête le nœud ; son dépôt et son fichier de signature restent |
| `… retirer` | arrête le nœud ; le dépôt d'un membre du comité garantit ses voix et ne se retire pas tant qu'il siège ; une fois le siège quitté (au début de l'époque suivante, faute de ticket), la même commande retire le dépôt. Un validateur mis à l'écart pour absence n'a plus de voix, mais reste inscrit au comité jusqu'à la fin de l'époque : la commande le dit, et se relance à l'époque suivante |

Ce que le script refuse, avant toute clé et toute transaction : les dossiers du mainnet
(`/var/lib/regam`, `/var/lib/regam-validator`, `/var/lib/regam-public`), le code du mainnet
(`/opt/regam`), un dossier qui serait celui d'un autre nœud, une chaîne d'essai qui porte le
numéro d'un réseau réel. Et un second lancement tant que le nœud tourne : une clé, un seul
programme à la fois.

Les quatre validateurs Python ont 10 voix chacun, le validateur Rust 10 : à eux quatre ils
gardent 40 voix sur 50, plus des deux tiers. La chaîne d'essai n'attend jamais le nœud Rust.

### Ce qui le prouve, sur une machine

- `tests/test_rust_validateur.py`, un essai de plus : quatre validateurs Python, et un nœud
  Rust dont la clé n'a pas de siège dans le genesis. Sans dépôt il suit, ne mine aucun
  ticket, n'est dans aucun certificat. Après un envoi et un dépôt passés par des nœuds
  Python, il mine son ticket, est tiré au comité à l'époque suivante, propose des blocs que
  les Python rendent finals, a sa voix dans leurs certificats. Tué puis relancé, il revient
  au même siège avec son fichier de signature. À l'époque d'après il siège encore. À la
  fin : aucun double vote, dépôt entier. **L'essai est-il assez dur ?** Le ticket envoyé
  sans se porter candidat (une règle abîmée exprès) : l'essai échoue, le nœud n'entre
  jamais au comité.
- `tests/test_rust_validateur.py`, les délais : sans `--delais`, ceux de `regam node`
  (2 secondes de bloc : `2,4,1,1,1`).
- `tests/test_rust_testnet.py` : **le script lui-même**, sur un réseau d'essai créé par
  `regam init` et dont les quatre validateurs sont lancés par `regam node`, comme sur le
  serveur. Le script compile, crée la clé, prend le dépôt, lance le nœud ; un second
  lancement ne lance rien ; `etat` finit par dire « siège, propose et vote, sans double
  vote » et les deux API répondent la même chose ; `arreter`, puis `retirer` qui attend que
  le siège soit quitté, puis rend le dépôt. Les refus sont essayés un par un.

### L'essai sur le serveur de Paris, 15 décembre 2026

Le testnet RSVM du serveur de Paris : numéro de réseau 517750193, quatre validateurs Python
de 10 voix, des blocs de 2 secondes, des époques de 1 800 blocs (une heure). Le script a
été lancé tel quel, par la ligne donnée plus haut.

| Heure | Bloc | Ce qui s'est passé |
| --- | --- | --- |
| 08:25 | 40 014 | le script compile (cargo 1.100.1), crée la clé d'essai, lui envoie 10 005 RGC d'essai, bloque le dépôt de 10 000 et lance le nœud |
| 08:27 | 40 055 | toute la chaîne relue chez ses pairs en une minute et demie environ : « vote actif ». Le ticket de l'époque 22 est miné peu après |
| vers 09:13 | 41 401 | début de l'époque 23 : le nœud Rust entre au comité, 10 voix sur 50, cinq validateurs |
| 09:26 | 41 776 à 41 805 | arrêté exprès (`arreter`) et relancé aussitôt, alors qu'il siège : il relit la chaîne, retrouve son fichier de signature, reprend son siège |
| vers 10:15, 11:16, 12:18 | 43 201, 45 001, 46 801 | trois changements d'époque passés au comité, un ticket miné à chacune |
| 12:26 | 47 040 | fin de l'essai : au bout de ses trois heures le nœud s'arrête seul et écrit « RÉUSSI » |
| dix minutes plus tard | | silencieux depuis 300 blocs, il est mis à l'écart pour absence par le testnet, sans amende : quatre validateurs de nouveau |
| 13:37 | après 48 601 | l'époque finie, `retirer` retire le dépôt |

Ce que les validateurs Python en gardent (`etat`), et ce que le nœud Rust a écrit en
s'arrêtant :

| Ce qui est compté | Valeur |
| --- | --- |
| blocs pendant lesquels il a eu son siège | 5 640, du bloc 41 401 au bloc 47 040, sur les époques 23 à 26 |
| blocs proposés par le nœud Rust et rendus finals par les validateurs Python | 1 132, un sur cinq : sa part, 10 voix sur 50 |
| son second lancement, du bloc 41 805 à la fin | 5 236 blocs rendus finals par le nœud, dont 1 061 proposés par lui ; 10 474 votes, deux par bloc ; 3 tickets ; aucun pair écarté |
| preuve de double vote contre lui | aucune, arrêt et relance compris |
| son dépôt | entier ; une seule mise à l'écart pour absence, celle qui suit son arrêt |
| les mêmes questions aux deux API | 42 puis 44 réponses comparées à quatre moments (blocs 40 199, 40 231, 40 267 et 43 555) : les mêmes pour le nœud Python et le nœud Rust |

Le mainnet, sur le même serveur, n'a rien vu de cet essai : ni ses dossiers, ni son code,
ni ses clés.

**Ce que l'essai a montré d'inattendu : son vote arrive souvent le dernier.** Un nœud
garde, pour chaque bloc, le certificat fait des premiers votes qui lui ont donné le
quorum : quatre voix sur cinq ici. Chez chacun des quatre validateurs Python, sur les
5 640 blocs :

| Base lue | Certificats qui portent la voix du nœud Rust | Ceux qui portent la voix de chacun des trois autres validateurs Python |
| --- | --- | --- |
| nœud 1 | 1 891 | 5 001 à 5 022 |
| nœud 2 | 1 764 | 4 978 à 5 141 |
| nœud 3 | 1 836 | 4 950 à 5 107 |
| nœud 4 | 1 777 | 5 025 à 5 087 |

Un tiers pour le nœud Rust, neuf sur dix pour un validateur Python. Le serveur était au
repos (charge de 0,23 pour 8 processeurs). Sur une machine de travail, même montage et
même script, c'est l'inverse : la voix du nœud Rust est dans 84 à 96 % des certificats,
sur trois essais, avec des blocs de 1 puis de 2 secondes.

Ce qui a été écarté : la vitesse de signature (signer 0,54 ms et vérifier 0,13 ms pour
Rust, 0,74 et 0,15 pour Python, sur la même machine), les écritures forcées sur le disque
avant un vote (trois fichiers par bloc dans les deux programmes, comptés sur des nœuds en
marche), la durée d'un bloc. **La cause n'est pas établie.** Une piste, non prouvée : dans
le nœud Rust chaque message passe par trois fils (celui qui écoute, la boucle, celui qui
envoie), dans le nœud Python par un seul ; sur un serveur au repos, réveiller un fil coûte
plus que sur une machine occupée.

Ce retard n'a rien coûté ici. Quatre voix sur cinq suffisent ; le vote arrivé cinquième
est porté par le bloc suivant, et c'est ce que compte la règle d'absence : aucune mise à
l'écart tant que le nœud tournait. Sur le mainnet, les validateurs sont sur cinq serveurs
éloignés, et c'est la distance qui décide de l'ordre d'arrivée. Il reste à mesurer, avec
des heures dans le journal du nœud, avant l'étape 6.

**Et une réponse à corriger : le retrait refusé.** Une fois le nœud mis à l'écart, un
validateur Python répond qu'il ne siège plus, mais la chaîne le garde inscrit au comité
jusqu'à la fin de l'époque, et son dépôt avec. `retirer` a donc tenté le retrait, refusé
par la chaîne, en anglais et sans explication. La commande dit maintenant ce qui se
passe et quand la relancer. Une demi-heure plus tard, à l'époque suivante, le retrait est
passé.

### Ce que cette partie ne dit pas

- **Un seul essai, sur un seul serveur.** Les cinq nœuds étaient sur la même machine,
  reliés par elle seule : rien n'est dit d'un validateur Rust relié à des validateurs
  éloignés. Trois heures, des blocs presque tous vides, aucune panne provoquée sur le
  serveur autre que l'arrêt et la relance du nœud.
- **Pourquoi son vote arrive le dernier sur ce serveur n'est pas expliqué** (plus haut).
- **Le nœud relit toute la chaîne à chaque lancement** et la garde en mémoire : une minute
  et demie environ pour 40 000 blocs ce jour-là. Ce temps grandit avec la chaîne ; le
  script attend quinze minutes avant de renoncer.
- **Un essai, pas un service.** Le nœud s'arrête au bout de la durée donnée et ne redémarre
  pas seul après une panne du serveur. Le validateur installé comme un service est l'étape 6.
- **Les limites du deuxième temps tiennent toujours** : pas de base de blocs, pas de
  recherche de pairs, pas de garde contre un pair abusif.

## Le vote redemandé quand le disque revient

14 décembre 2026. C'est la correction du second défaut décrit plus haut : un validateur
dont le disque avait refusé d'écrire ne redonnait son vote qu'au bloc suivant, ou jamais
si le bloc en cours avait besoin de sa voix. **Aucun serveur n'a été touché.**

### Ce qui est écrit

Le nœud Python d'abord, puisque c'est lui la référence ; Rust ensuite, ligne à ligne.

| Python | Rust | Ce que cela fait |
| --- | --- | --- |
| `Node.owed` (`regam/node.py`) | `Validator::owed` (`validator.rs`) | rend le vote que le validateur a déjà décidé pour cette étape du bloc en cours, après l'avoir écrit sur le disque. Rien s'il n'a rien décidé ; rien tant que le disque refuse. Jamais une décision nouvelle |
| `ConsensusDriver.retry` (`regam/driver.py`) | `Driver::retry` (`driver.rs`) | pour le tour en cours seulement : redemande le vote, puis l'engagement, s'ils manquent dans ses tables. Si c'est le bloc auquel il s'attache qui n'a pas pu être gardé, redemande le verrou lui-même, avec le même bloc et les mêmes votes |
| `NodeService._tick` (`regam/service.py`) | `Service::tick` (`regam-noeud/src/service.rs`) | appelle `retry` à chaque période, celle des messages d'état |

Le vote dû part donc au plus une période après le retour du disque, dans le tour même où
il avait été décidé. Quand rien n'est dû, il ne se passe rien.

Ce que la correction ne fait pas, exprès :

- **rien pour un tour quitté.** Ce qui était dû à ce tour ne sert plus. Le validateur reste
  attaché au bloc qu'il avait retenu ;
- **pas de proposition redemandée.** Un bloc neuf qu'il devait proposer pendant la panne
  est perdu pour ce tour, qui passe au suivant par son délai (limite déjà notée au premier
  temps) ;
- **rien avant l'étape.** Un validateur redémarré qui avait déjà voté redonne son vote à
  son étape, comme avant, pas plus tôt.

Aucune règle de la chaîne ne change : ni ce qu'est un vote, ni ce qui rend un bloc final.
Un nœud corrigé et un nœud qui ne l'est pas travaillent ensemble.

### Ce qui le prouve

**Avant et après, sur des nœuds Python seuls** (quatre sièges, trois validateurs éveillés,
le disque de l'un refusé une seconde et demie puis rendu). Avant : six secondes après, la
chaîne est au même bloc, le dixième. Après, sur trois lancements : elle est entre le 23e
et le 33e bloc, six secondes après le retour du disque.

**`tests/test_signature_sur_disque.py`** : dix essais de plus, dix-sept en tout. Les dix
échouent sur le nœud d'avant la correction ; les sept anciens y passent toujours.

| Essai | Ce qu'il montre |
| --- | --- |
| ce qu'un validateur doit | ce qu'il a décidé, et rien d'autre : rien pour une étape où il n'a rien décidé, rien tant que le disque refuse, le même vote autant de fois qu'on le demande |
| le vote pour un bloc, le vote pour aucun bloc, l'engagement pour aucun bloc | décidés pendant que le disque refuse, ils partent quand il revient, une seule fois |
| l'engagement pour un bloc | seul le bloc ne pouvait pas être gardé : le verrou est redemandé, l'engagement part |
| ce qui était dû à un tour | n'est pas donné au tour suivant ; un verrou dû n'y est pas redemandé |
| redemander ne fait jamais un vote | un pilote à qui rien n'est dû ne sort rien, à aucune étape |
| un vote donné avant un redémarrage | n'est pas envoyé avant son étape |
| quatre vrais nœuds sur le réseau local, trois éveillés | la chaîne attend tant que le disque de l'un refuse (tout, puis seulement le bloc auquel il s'attache), et repart seule quand il revient. Sur le nœud d'avant, cet essai s'arrête sur « le réseau n'avance plus » : c'est le défaut lui-même |

Onze changements faits à la main dans la correction Python (redemander avant l'étape,
décider au lieu de redonner, ne plus redemander le vote, l'engagement ou le verrou, noter
un verrou dû sans refus du disque, le garder après l'avoir donné ou d'un tour à l'autre,
redonner à chaque période, ne jamais appeler `retry` depuis le service) : tous attrapés.

**Rust contre Python, ligne à ligne.** Une sixième chaîne, « disque », dans
`rust/vecteurs_tours.py` : le témoin seul, une main qui lui écrit chaque proposition et
chaque vote, et son disque qu'on lui retire et qu'on lui rend. Huit scènes :

| Scène | Ce que le témoin fait |
| --- | --- |
| le vote pour un bloc | décidé pendant la panne, rien ne part aux deux premières redemandes ; le disque revient, il part, une fois |
| le vote dû apporte le quorum | son vote pour aucun bloc fait le quorum : son engagement part dans le même souffle |
| l'engagement pour aucun bloc | le quorum arrive pendant la panne ; l'engagement part au retour du disque |
| le verrou dû | seul le bloc est refusé : son vote est parti, pas son engagement ; le verrou est redemandé |
| l'engagement décidé | le bloc est gardé, l'état de signature refusé : l'engagement est décidé, et dû |
| un tour quitté | un vote et un verrou étaient dus ; les autres passent au tour suivant : rien n'est redemandé, il reste attaché au bloc |
| sa propre proposition | perdue pour le tour, qui continue sans bloc ; elle n'est pas redemandée |
| un vote donné avant un redémarrage | n'est pas « dû » : rien avant son étape |

Rust rejoue ces lignes (`tests/tours.rs`) : une ligne « retry » à chaque période dans les
six chaînes (166 en tout, dont la plupart ne doivent rien faire sortir), une ligne « disk »
quand le disque change d'état (un dossier posé à la place du fichier que le nœud écrit
avant de le renommer, dans les deux programmes). L'état comparé après chaque ligne a un
élément de plus : un verrou reste-t-il à redemander. `tests/vote.rs` ajoute
`ce_qu_un_validateur_doit_est_ce_qu_il_a_decide_et_rien_d_autre` ; un validateur Rust qui
déciderait « aucun bloc » quand on lui redemande une étape où il n'a rien décidé le fait
échouer.

Dix règles de plus changées une par une dans `driver.rs` (elles sont dans les 106 de la
première partie) : neuf font échouer l'essai. La dixième, le budget des blocs gardés non
contrôlé après un verrou redemandé, ne change rien de visible : la première demande a déjà
exécuté le bloc et pris le verrou en mémoire, la seconde ne change rien à ce qui doit
rester.

**Sur un vrai réseau local** (`tests/test_rust_validateur.py`) : quatre sièges, deux
validateurs Python et le validateur Rust, donc aucun bloc sans sa voix. Son disque refuse
(son état de signature dans une variante, seulement le bloc auquel il s'attache dans
l'autre) : la chaîne attend. On retire l'obstacle : la chaîne repart d'elle-même, le
programme Rust n'a pas été relancé, et chaque certificat qui suit porte sa voix. Aucun
nœud Python ne tient deux votes différents de ce validateur pour une même étape. Si le
service Rust n'appelle plus `retry`, les deux variantes échouent : la chaîne ne repart pas.

### Ce que cette correction ne dit pas

- **Aucun serveur.** Les cinq validateurs du mainnet tournent avec le nœud Python d'avant.
  Ils auront la correction à leur prochaine mise à jour, et rien ne presse : il faut que le
  disque d'un validateur refuse d'écrire et, au même moment, que sa voix soit nécessaire.
- **La période est un réglage** (`gossip`), pas une règle : c'est le temps le plus long
  entre le retour du disque et le départ du vote.
- **La proposition perdue reste perdue** pour son tour.
- Si la base de blocs elle-même ne peut plus s'écrire, le nœud ne suit plus la chaîne :
  ce n'est pas ce défaut, et ce n'est pas corrigé ici.

## Étape 6, première partie : mesurer où passent les votes du nœud Rust

L'essai du 15 décembre a laissé une question. Sur le serveur de Paris, la voix du nœud
Rust n'était que dans un tiers des certificats, contre neuf sur dix pour un validateur
Python : son engagement arrivait le plus souvent après les quatre autres. Avant
d'installer un validateur Rust comme un service, il faut savoir pourquoi.

Cette partie n'apporte que l'outil de mesure. Elle ne corrige rien, ne change rien à ce
que fait le nœud, et ne touche à aucun serveur.

### Ce qui est écrit

**Une option du nœud : `regam-noeud valide --mesure <fichier>`.** Le nœud ajoute au
fichier une ligne par bloc qu'il rend final, en 21 colonnes séparées par des tabulations.
Les temps sont en microsecondes, comptés depuis la proposition du bloc : son arrivée chez
ce nœud, ou son départ quand c'est lui qui propose.

| Colonnes | Ce qu'elles disent |
| --- | --- |
| `bloc`, `tour`, `propose` | le bloc, le tour où il est devenu final, et s'il était proposé par ce nœud |
| `proposition_attente` | le temps que la proposition a attendu entre le fil qui écoute et la boucle du nœud |
| `vote`, `vote_disque`, `votes_recus_avant` | quand son vote part, le temps passé sur le disque avant, et combien de votes des autres étaient déjà reçus |
| `engagement_declencheur`, `engagement_attente` | ce que son engagement attendait en dernier, son propre vote ou le dernier vote des autres qu'il lui fallait : quand il l'a eu, et le temps que ce vote a attendu avant la boucle |
| `engagement`, `engagement_disque`, `engagements_recus_avant` | quand son engagement part, le temps passé sur le disque depuis son vote, et combien d'engagements des autres étaient déjà reçus |
| `final` | quand le bloc est final chez lui |
| `attente_reception_max`, `_somme`, `_nombre` | pour les propositions et les votes reçus pendant ce bloc : l'attente entre le fil qui écoute et la boucle |
| `attente_envoi_max`, `_somme`, `_nombre` | pour ceux qu'il envoie : l'attente entre la boucle et le fil qui envoie, écriture sur le réseau comprise |
| `votes_recus`, `engagements_recus` | l'arrivée du premier exemplaire du vote, puis de l'engagement, de chaque autre validateur |

Un bloc où ce nœud n'a pas voté (il suit sans clé, ou il ne vote pas encore) a sa ligne,
avec des cases vides. Un second lancement continue dans le même fichier.

Sans l'option, rien n'est noté. Avec elle, le nœud lit l'horloge à quelques endroits et
ajoute une ligne par bloc, sans attendre le disque : il vote, propose et signe comme
avant. Les essais en direct le vérifient : même chaîne que les validateurs Python, aucune
faute relevée.

**Un outil qui lit ce fichier : `deploy/lire-mesure-rust.py`.** Il ne touche à aucun
nœud. Il dit en quelques lignes : combien de votes des autres étaient là quand ceux du
nœud partent ; le temps entre la proposition et son vote, partagé en trois (l'attente
avant la boucle, le calcul, le disque) ; le temps entre le dernier vote qu'il attendait
et son engagement, partagé de la même façon ; à côté, l'arrivée des engagements des
autres, comptée depuis ce même instant ; l'arrivée des votes des autres, du premier au
dernier ; les attentes entre les fils. Les blocs devenus finals après le premier tour et
ceux où le nœud n'a pas donné ses deux votes sont comptés à part.

**Le script d'essai** (`deploy/valider-rust-testnet.sh`) : `REGAM_MESURE=1` devant la
commande allume la mesure, dans `mesure.tsv`, dans le dossier de l'essai ; `etat` en donne
le résumé. Un autre dossier d'essai (`REGAM_VALIDATEUR_RUST=...`) a maintenant son propre
journal : ce que `etat` dit d'un essai ne se lit plus dans le journal d'un autre.

### Ce qui le prouve

`tests/test_rust_mesure.py`, dix essais, et un essai dans le code Rust :

- **L'outil, sur un fichier écrit à la main**, dont la réponse est calculée à la main,
  ligne pour ligne. Les lignes coupées par un arrêt et celles qui ne se lisent pas sont
  sautées ; `--depuis` et `--jusqu-a` gardent les blocs demandés ; ce qu'il ne comprend
  pas est refusé.
- **Trois validateurs Python et un validateur Rust qui mesure**, lancé deux fois : autant
  de lignes que de blocs rendus finals par le nœud ; les colonnes que l'outil attend,
  écrites une seule fois ; les blocs qu'il a proposés marqués, et seulement ceux-là ; son
  vote avant son engagement, son engagement avant le bloc final ; le temps de disque de
  l'engagement tient entre ses deux votes ; les votes comptés « déjà reçus » avaient tous
  été lus avant ; deux votes des autres lus avant son engagement, deux engagements lus
  avant le bloc final ; ce que son engagement attendait en dernier est son propre vote ou
  un vote des autres qu'il a noté. Et à la fin : la même chaîne que les validateurs
  Python, sa voix dans les certificats, aucun double vote, aucune faute.
- **Un validateur absent sur quatre** : les blocs dont il devait être le proposeur
  deviennent finals à un tour suivant, et la ligne porte ce tour, le même que dans le
  certificat gardé par un validateur Python. Un nœud Rust sans clé, à côté, note chaque
  bloc sans aucun vote à lui.
- **Sans l'option**, aucun fichier. Un fichier impossible à écrire arrête le nœud avant
  toute signature.
- **Dans le code Rust** (`service::tests`) : ce que l'engagement attendait en dernier,
  cas par cas, avec des heures écrites à la main.

Quatorze fautes mises à la main dans le code de la mesure (une colonne échangée, un
fichier vidé au second lancement, des votes comptés deux fois, une heure fausse, le
premier vote pris pour le dernier...) : huit arrêtées par les premiers essais, les six
autres par les essais ajoutés pour elles.
L'essai du script (`tests/test_rust_testnet.py`) tourne maintenant avec `REGAM_MESURE=1`
et vérifie que `etat` donne le résumé.

### Sur une machine de travail

Même montage que sur le serveur : quatre validateurs Python lancés par `regam node`, le
validateur Rust installé par le script, des blocs d'une seconde, 156 blocs où il a voté. La
voix du nœud Rust est dans 92 à 93 % des certificats, comme aux essais précédents sur
cette machine. Ce que dit la mesure (la moitié du temps en moins de, en millisecondes) :

| | |
| --- | --- |
| Quand son vote part, votes des autres déjà reçus | aucun, 156 fois sur 156 |
| Quand son engagement part, engagements des autres déjà reçus | aucun, 99 fois sur 100 |
| Depuis la proposition : son vote, son engagement, le bloc final | 5,78 ; 15,33 ; 21,95 |
| De la proposition à son vote : attente avant la boucle, calcul, disque | 0,04 ; 3,37 ; 1,85 |
| Du dernier vote attendu à son engagement : attente avant la boucle, calcul, disque | 0,04 ; 2,68 ; 3,00 |
| Après ce dernier vote, son engagement part | 7,20 plus tard |
| Après ce dernier vote, les engagements des autres arrivent | 8,19 ; 10,20 ; 12,43 plus tard |
| Arrivée des votes des quatre autres, depuis la proposition | 4,50 ; 5,62 ; 7,49 ; 9,97 |
| Attente entre le fil qui écoute et la boucle, en moyenne | 1,66 |
| Attente entre la boucle et le fil qui envoie, en moyenne | 0,43 |

La ligne à lire en premier est « après ce dernier vote » : sur une seule horloge, elle
dit qui s'engage le plus vite. Ici l'engagement du nœud Rust part 7,20 ms après, et le
premier engagement d'un validateur Python lui arrive 8,19 ms après : il les devance, et
sa voix est dans neuf certificats sur dix. Sur le
serveur de Paris, cette ligne dira s'il est en retard, et la ligne au-dessus dira où :
attente, calcul ou disque.

Cette machine n'a que deux processeurs pour cinq nœuds ; le serveur de Paris en a huit,
au repos. Les deux machines ne se comparent pas : **ces chiffres ne disent rien du
serveur.** Ils montrent seulement que l'outil répond à la question posée.

### Une chose trouvée en relisant le code : le nœud Rust copie tout l'état à chaque bloc

Pour vérifier un bloc proposé, le nœud Python exécute le bloc sur son état et tient un
journal de ce qu'il change (`regam/state.py`). Le nœud Rust, lui, copie l'état entier
(`Chain::execute_pending` et `Chain::build_block`, dans `regam-core/src/chain.rs`), puis
exécute le bloc sur la copie. Le résultat est le même, octet pour octet. Le temps ne
l'est pas. Mesuré sur cette machine, pour une copie :

| Comptes dans l'état | Temps d'une copie |
| --- | --- |
| aucun | 0,30 ms (l'arbre de l'état à lui seul : 4 Mo) |
| 200 | 0,37 ms |
| 2 000 | 1,5 ms |
| 20 000 | 20 ms |

Le nombre de comptes du testnet de Paris n'a pas été relevé. S'il est petit, c'est un
tiers de milliseconde par bloc, compté dans la part « calcul » de la mesure : rien ne dit
que cela explique l'essai de Paris. Mais ce temps grandit avec le nombre de comptes, et
celui du nœud Python ne grandit pas : **à corriger avant tout validateur Rust sur le
mainnet**, quelle que soit la réponse du second essai.

### Ce que cette partie ne dit pas

- **La cause du retard sur le serveur de Paris n'est toujours pas établie.** Il faut un
  second essai sur le testnet, mesure allumée. La clé du premier essai est écartée du
  comité pour un jour : le second essai prend un autre dossier, donc une autre clé.
- **La mesure est prise chez le nœud Rust seulement.** Des validateurs Python, elle ne
  voit que l'arrivée de leurs votes. Elle dit si le nœud Rust vote après eux, et où il
  passe son temps ; elle ne dit pas où ils passent le leur.
- **Entre la boucle et le fil qui envoie**, l'attente comprend l'écriture sur le réseau.
  Ce que le message devient ensuite (le trajet, puis le nœud Python qui le reçoit) n'est
  pas mesuré.
- **Aucun serveur n'a été touché**, et aucun nœud Rust ne vote sur le mainnet.

## Étape 6, deuxième partie : le second essai, ce qu'il explique, et une première correction

### Le second essai sur le serveur de Paris, 15 décembre 2026

Même testnet RSVM que le matin (numéro 517750193, quatre validateurs Python, blocs de
2 secondes), une clé d'essai neuve dans un autre dossier, la mesure allumée
(`REGAM_MESURE=1`). Le mainnet, sur le même serveur, n'a pas été touché.

- 15 h 53 : lancement ; le nœud relit la chaîne et vote à partir du bloc 52 878.
- Bloc 54 001, vers 16 h 30 : il entre au comité avec 10 voix sur 50.
- 17 h 30, bloc 55 734 : **1 734 blocs avec ses deux votes**, dont 378 proposés par lui et
  rendus finals par les validateurs Python. Aucune preuve de double vote, dépôt entier,
  44 réponses de l'API comparées et identiques.
- Sa voix est dans **658 certificats sur 1 734, soit 38 %**. Le matin : un tiers.

Ce que dit la mesure sur ces 1 734 blocs (la moitié du temps en moins de, en ms) :

| | |
| --- | --- |
| Depuis la proposition : son vote, son engagement, le bloc final | 11,33 ; 30,96 ; 36,59 |
| Arrivée des votes des quatre autres, depuis la proposition | 6,59 ; 8,16 ; 9,79 ; 12,15 |
| De la proposition à son vote : attente avant la boucle, calcul, disque | 0,13 ; 4,07 ; 6,49 |
| Du dernier vote attendu à son engagement : attente avant la boucle, calcul, disque | 0,00 ; 5,27 ; 12,32 |
| Après ce dernier vote, son engagement part | 18,29 plus tard |
| Après ce dernier vote, les engagements des autres arrivent | 12,72 ; 14,73 ; 16,71 plus tard |
| Écriture sur le disque avant le vote : la moitié du temps, neuf fois sur dix | 6,71 ; 14,14 |
| Écriture sur le disque avant l'engagement : la moitié du temps, neuf fois sur dix | 12,32 ; 24,44 |
| Attente entre le fil qui écoute et la boucle, en moyenne | 7,88 |
| Attente entre la boucle et le fil qui envoie, en moyenne | 0,70 |

### Ce que cela explique

**Le nœud Rust est en retard de quelques millisecondes, et cela suffit.** Son vote part le
quatrième sur cinq. Son engagement part 18,29 ms après le dernier vote qu'il attendait ;
ceux des trois validateurs Python les plus rapides lui sont déjà arrivés, à 12,72, 14,73 et
16,71 ms. Un validateur Python garde les quatre premiers engagements : celui du nœud Rust
est le cinquième près de deux fois sur trois.

**Ce n'est pas l'attente entre les fils**, la piste du matin : 0,13 ms pour la proposition,
0,00 pour le vote attendu. L'attente moyenne de 7,88 ms entre le fil qui écoute et la
boucle en est une conséquence : les messages attendent pendant que la boucle écrit sur le
disque.

**Le disque d'abord.** Sur ces 18,29 ms, 12,32 sont deux fichiers écrits et forcés sur le
disque avant de signer (le bloc verrouillé, puis l'état de signature) ; avant le vote,
6,49 ms pour un fichier. Mesuré le même jour sur ce serveur, à part, par un petit
programme qui écrit de la même façon (ext4, `/dev/sda1`) :

| Façon d'écrire | La moitié du temps | Neuf fois sur dix |
| --- | --- | --- |
| Un fichier refait (un vote, aujourd'hui) | 3,9 ms | 6,1 ms |
| Deux fichiers refaits l'un après l'autre (un engagement, aujourd'hui) | 8,1 ms | 13,1 ms |
| Deux fichiers refaits ensemble | 7,2 ms | 10,8 ms |
| Un fichier réécrit sur place | 1,1 ms | 2,9 ms |

Seul sur ce disque, écrire prend donc 3,9 et 8,1 ms ; pendant l'essai, 6,5 et 12,3 ms. Les
cinq nœuds du testnet écrivent sur le même disque au même instant. C'est l'explication la
plus probable de cet écart ; elle n'est pas prouvée. Sur la machine de travail, le même
fichier s'écrit en 1 à 2 ms : c'est pourquoi le retard ne s'y voyait pas.

**Le calcul ensuite** : 4,07 ms avant le vote, 5,27 ms avant l'engagement. En relisant le
code, une partie est du travail fait deux fois (ci-dessous).

**Sans conséquence ici.** Aucun double vote ; un engagement arrivé cinquième est porté par
le bloc suivant, et c'est ce que compte la règle d'absence. Sur le mainnet, chaque
validateur a son serveur et son disque, et c'est la distance entre serveurs qui décide de
l'ordre d'arrivée.

### La première correction : une signature n'est vérifiée qu'une fois

Le nœud Rust vérifiait plusieurs fois la même signature : celle d'un vote à son arrivée
(`service.rs`), puis quand le tour le compte (`validator.rs`), puis dans le certificat du
bloc, puis dans le bloc suivant, qui porte ces votes ; celle d'une proposition deux fois ;
celle d'une transaction à l'entrée de la file, puis dans son bloc.

`crypto::verify` retient maintenant les signatures déjà trouvées bonnes, sous l'empreinte
de **la clé, du message et de la signature ensemble**. Une signature revue n'est pas
recalculée. Seules les signatures bonnes sont retenues ; une signature fausse est
recalculée, et refusée, à chaque fois. La mémoire est bornée (200 000 signatures, 6 Mo),
puis repart de zéro. La réponse de `verify` est la même qu'avant, dans tous les cas : seul
le temps change. Le nœud dit à la fin d'un essai combien de signatures il a reçues et
combien il connaissait déjà (ligne `signatures`).

Ce qui le prouve :

- `tests/signatures.rs`, un programme à part pour que ses comptes soient les siens : la
  première fois la signature est vérifiée, les suivantes elle est reconnue ; un bit changé
  dans la signature, un autre message, un message plus court ou plus long, une autre clé :
  refusés, et refusés encore quand on redemande ; ce qui n'a pas la forme d'une clé ou
  d'une signature est refusé avant toute mémoire.
- Dans `crypto.rs` : la mémoire ne dépasse pas sa borne.
- Sept fautes mises à la main (signature retenue sans la clé, sans le message, sans la
  signature ; refus retenu comme un accord ; mémoire jamais vidée...) : toutes arrêtées.
- Tous les vecteurs écrits par Python passent toujours : le nœud accepte et refuse les
  mêmes choses.

Mesuré sur la machine de travail, sur un réseau de quatre validateurs : 24 signatures
demandées par bloc, dont 14 déjà connues ; il n'en calcule plus que 10. Même montage que
plus haut (quatre validateurs Python, le validateur Rust installé par le script, blocs
d'une seconde), avant et après :

| La moitié du temps en moins de (ms) | Avant | Après |
| --- | --- | --- |
| Calcul avant son vote | 2,93 à 3,37 | 2,33 |
| Calcul avant son engagement | 2,68 | 1,42 |
| Après le dernier vote attendu, son engagement part | 7,20 plus tard | 4,59 plus tard |

Ces chiffres sont ceux de la machine de travail. Ce que la correction donne sur le serveur
de Paris reste à mesurer, par un troisième essai.

### Ce que cette partie ne dit pas

- **Le gain sur le serveur n'est pas mesuré.** Il faut gagner 2 à 6 ms sur l'engagement
  pour rejoindre les validateurs Python ; la correction en donne environ 2,5 sur la
  machine de travail.
- **Le nœud Rust copie toujours tout l'état à chaque bloc** (première partie). C'est la
  prochaine correction, nécessaire avant tout validateur Rust sur le mainnet.
- **L'écriture sur le disque n'est pas changée.** Réécrire sur place prendrait 1,1 ms au
  lieu de 3,9 sur ce serveur, pour le nœud Rust comme pour le nœud Python. Mais ces
  fichiers sont ce qui empêche le double vote : cela se décide à part, avec un plan écrit.
- **Un point à étudier avec ce plan**, dans les deux programmes : le fichier est forcé sur
  le disque avant d'être renommé, mais le renommage lui-même ne l'est pas. Après une
  coupure de courant, l'ancien fichier pourrait revenir. Un arrêt du programme seul ne le
  fait pas revenir. Rien de tel n'a été observé.
- **Le testnet de Paris doit être recréé avant le troisième essai** : la règle
  `DEPOSIT_SHARES` a été ajoutée entre-temps, et un réseau d'essai applique une règle
  nouvelle depuis son premier bloc. Le script le dit et refuse de lancer le nœud avant.

## Étape 6, troisième partie : l'état n'est plus copié en entier à chaque bloc

### Le défaut

Pour vérifier un bloc proposé, un nœud l'exécute sur une copie de l'état et garde cette
copie jusqu'à ce que le bloc soit final (`Chain::execute_pending` ; le proposeur fait de
même dans `Chain::build_block`). Le nœud Rust copiait **tout** : chaque compte avec sa clé
publique, chaque enregistrement, l'arbre de l'état. Ce temps grandissait avec le nombre de
comptes (première partie). Le nœud Python, lui, tient un journal de ce que le bloc change.

### Ce qui est écrit

**`regam-core/src/layered.rs` : des tables peu chères à copier.** Une table a une base, et
au-dessus ce qui a été écrit ou retiré depuis. Une copie partage la base et ne copie que
ce qui est au-dessus. Une base n'est jamais modifiée tant qu'elle est partagée. Une table
seule à tenir sa base y écrit directement, comme une table ordinaire.

**`state.rs`** : les comptes, les enregistrements, les compartiments et les nœuds de
l'arbre sont de telles tables. `State::settle` range dans les tables ce qui attendait
au-dessus ; `chain.rs` l'appelle quand un bloc devient final et avant chaque copie.

Un bloc coûte maintenant ce qu'il touche, pas ce que l'état contient. Ce que l'état
répond ne change pas : mêmes comptes, mêmes racines, octet pour octet. Le nœud Python
n'est pas modifié.

### Ce qui le prouve

- **Toutes les chaînes écrites par Python donnent toujours la même racine d'état à chaque
  bloc**, par les deux chemins : le bloc exécuté sur une copie (ce que fait un
  validateur) et le bloc exécuté sur l'état lui-même (ce que fait un rejeu). Les images
  d'état, les votes et les tours passent sans que leurs vecteurs soient refaits.
- **Une table de `layered.rs` répond comme une table ordinaire** qui aurait reçu les
  mêmes écritures : des milliers d'écritures tirées au hasard, comparées une à une, par
  les deux façons d'écrire (au-dessus d'une base partagée, et directement dans une base
  tenue seule). Une copie et sa source vont chacune leur chemin sans se voir. Une base
  partagée ne bouge pas. Beaucoup de changements au-dessus d'une base partagée ne
  s'entassent pas : la base est copiée une fois. Les mêmes essais pour les nœuds de l'arbre.
- **Rien ne reste au-dessus des tables une fois un bloc final** : vérifié après chaque
  bloc de chaque chaîne (`tests/regles.rs`) et après chaque bloc rendu final par un
  validateur (`tests/vote.rs`). C'est ce qui garde la copie suivante peu chère.
- **Dix-huit fautes mises à la main** (une entrée retirée qui réapparaît, un compte
  compté deux fois, un changement perdu en rangeant, un état jamais rangé...) : dix-sept
  arrêtées par ces essais, la dix-huitième après un essai ajouté pour elle.
- En direct : les 68 essais Python qui font tourner le nœud Rust passent (réseaux avec
  des validateurs Python, rejeu, images d'état, script d'essai).

### Ce que cela donne

Le travail d'un bloc sur l'état (copier, changer cinq comptes, prendre la racine), sur la
machine de travail, les mêmes racines avant et après :

| Comptes dans l'état | Avant | Après |
| --- | --- | --- |
| aucun | 0,30 ms | 0,005 ms |
| 200 | 0,38 ms | 0,03 ms |
| 2 000 | 0,81 ms | 0,03 ms |
| 20 000 | 8,8 ms | 0,03 ms |
| 200 000 | 130 ms | 0,04 ms |

Le rejeu d'une chaîne (le bloc exécuté sur l'état lui-même) garde sa vitesse : 0,03 ms
par bloc avant comme après.

Même montage que dans les deux premières parties (quatre validateurs Python, le
validateur Rust installé par le script, blocs d'une seconde), la moitié du temps en moins
de :

| | Au départ | Signatures vérifiées une fois | Et état non copié |
| --- | --- | --- | --- |
| Calcul avant son vote | 2,93 à 3,37 ms | 2,33 à 2,40 ms | 1,54 ms |
| Son vote part, après la proposition | 5,50 à 5,78 ms | 4,28 à 4,39 ms | 3,34 ms |

Ces chiffres sont ceux de la machine de travail. Le serveur de Paris reste à mesurer, par
le troisième essai.

### Ce que cette partie ne dit pas

- **La file des retraits et les listes de l'époque** (tickets, candidats, comité) sont
  encore copiées en entier. Elles grandissent avec les retraits en cours et avec les
  mineurs de l'heure, pas avec le nombre de comptes ; un ticket pèse 32 octets dans cette
  liste. À revoir si les mineurs se comptent un jour par dizaines de milliers.
- **L'écriture sur le disque n'est pas changée** (deuxième partie) : c'est toujours la
  plus grosse part du temps avant un vote.
- **Aucun serveur n'a été touché.**

Avec cette branche, une assertion d'un essai existant est rendue juste : l'essai de la
bascule vers le minage version 2 exigeait que l'engagement du nœud Rust soit dans le
certificat de deux blocs précis. Quand il arrive quatrième sur quatre, il est porté par le
bloc suivant, ce que l'essai accepte maintenant. Il avait échoué une fois sur quatre
lancements pour cette seule raison.

## Étape 6, quatrième partie : le troisième essai sur le serveur de Paris, 16 décembre 2026

Le testnet RSVM recréé le matin avec le code de `main` (numéro 613445444, quatre
validateurs Python, blocs de 2 secondes), une clé d'essai neuve (`/var/lib/regam-rsvm-rust3`),
la mesure allumée. Le nœud Rust porte les deux corrections des deuxième et troisième parties.
Le mainnet, sur le même serveur, n'a pas été touché.

- 14 h 43 : lancement ; le nœud relit la chaîne et vote à partir du bloc 537.
- Bloc 1 801, vers 15 h 25 : il entre au comité avec 10 voix sur 50.
- 16 h 36, bloc 3 812, époque 2 : depuis le bloc 536, **391 blocs proposés par lui et rendus
  finals par les validateurs Python** ; tickets de minage des époques 0, 1 et 2 ; aucune
  preuve de double vote ; dépôt entier ; 44 réponses de l'API comparées au bloc 3 812, les
  mêmes pour le nœud Python et le nœud Rust.
- Sa voix est dans **1 275 certificats** sur les 2 011 blocs où il avait ses deux votes,
  **soit 63 %**. Premier essai : un tiers ; deuxième : 38 %.

Ce que dit la mesure, comparée au deuxième essai (la moitié du temps en moins de, en ms) :

| | 15 décembre | 16 décembre |
| --- | --- | --- |
| Depuis la proposition : son vote, son engagement, le bloc final | 11,33 ; 30,96 ; 36,59 | 10,77 ; 30,78 ; 35,65 |
| Arrivée des votes des quatre autres, depuis la proposition | 6,59 ; 8,16 ; 9,79 ; 12,15 | 7,09 ; 9,01 ; 10,97 ; 13,58 |
| De la proposition à son vote : attente avant la boucle, **calcul**, disque | 0,13 ; **4,07** ; 6,49 | 0,16 ; **3,00** ; 6,69 |
| Du dernier vote attendu à son engagement : attente, **calcul**, disque | 0,00 ; **5,27** ; 12,32 | 0,06 ; **3,29** ; 13,37 |
| Après ce dernier vote, son engagement part | 18,29 plus tard | 17,69 plus tard |
| Après ce dernier vote, les engagements des autres arrivent | 12,72 ; 14,73 ; 16,71 plus tard | 14,63 ; 17,12 ; 19,55 plus tard |
| Écriture sur le disque avant le vote : la moitié du temps, neuf fois sur dix | 6,71 ; 14,14 | 6,92 ; 14,54 |
| Écriture sur le disque avant l'engagement : la moitié du temps, neuf fois sur dix | 12,32 ; 24,44 | 13,37 ; 28,70 |
| Attente entre le fil qui écoute et la boucle, en moyenne | 7,88 | 5,50 |
| Attente entre la boucle et le fil qui envoie, en moyenne | 0,70 | 0,73 |

### Ce que cela dit

- **Les deux corrections se voient sur le serveur** : le calcul avant le vote baisse de
  1,07 ms, celui avant l'engagement de 1,98 ms.
- **Son engagement n'arrive plus le dernier** : il part 17,69 ms après le dernier vote
  attendu, avant le troisième engagement Python (19,55 ms). Un validateur Python garde les
  quatre premiers engagements : celui du nœud Rust en est presque deux fois sur trois.
- **Une partie du gain n'est pas de lui** : ce jour-là, les engagements des validateurs
  Python arrivent environ 2 ms plus tard qu'au deuxième essai. La cause n'est pas connue.
- **Le disque est maintenant presque toute la différence** : 6,7 ms avant le vote, 13,4 ms
  avant l'engagement, la moitié du temps. Ce sont les fichiers qui empêchent le double
  vote ; les changer se décide à part, avec un plan écrit (deuxième partie).
- **Sans conséquence pour la chaîne**, comme aux essais précédents : un engagement arrivé
  après les quatre premiers est porté par le bloc suivant.

## Étape 6, cinquième partie : le validateur Rust comme service

Le nœud des essais s'arrête de lui-même au bout de `REGAM_DUREE` secondes et ne repart pas
après une panne ou un redémarrage du serveur. Un validateur doit tourner sans fin et
repartir seul, comme les validateurs Python (`rsvm-node@N`, `regam-validator`).

### Ce qui est écrit

**Le nœud (`regam-noeud/src/main.rs`)** :

- `--duree 0` : pas de fin à lui ; il s'arrête quand on le lui demande.
- **SIGTERM** (`systemctl stop`, `kill`) et **SIGINT** (Ctrl+C) : il finit l'étape en
  cours, raccroche, écrit `arrêt demandé : le nœud s'arrête proprement`, puis où il
  s'arrête, comme à la fin d'un essai. Coupé net, il ne signe rien deux fois non plus : ce
  qu'il signe est sur le disque avant de partir.
- **Un seul nœud par dossier.** Ce qu'un validateur a signé est dans son dossier : deux
  programmes avec la même clé, chacun lisant le fichier puis allant son chemin, pourraient
  voter deux fois. Le nœud prend un verrou sur `<dossier>/noeud.lock` avant de lire quoi
  que ce soit, et le garde tant qu'il tourne. Un second nœud sur le même dossier refuse de
  démarrer, sans avoir rien lu ni signé. Le système rend le verrou à la fin du programme,
  même tué : il ne reste jamais derrière lui. Jusqu'ici, seul le fichier `pid` du script
  empêchait deux lancements ; avec un service, systemd lance aussi.

**Le service (`deploy/rsvm-rust.service`)**, écrit par le script, jamais à la main : le
compte `regam`, jamais root ; écriture dans son dossier seulement, rien d'autre ; relancé
5 secondes après une panne ; démarré avec le serveur, après les validateurs Python ;
un cœur au plus, pour que le calcul du ticket de minage ne retarde pas ses votes, et
1 Go de mémoire. Son journal est celui de systemd : `journalctl -u rsvm-rust`.

**Le script (`deploy/valider-rust-testnet.sh service`)** : prépare ce qui manque
(compilation, clé, dépôt), comme pour un essai ; arrête l'essai lancé à la main sur le même
dossier, s'il tourne, pour que le service prenne le relais avec la même clé ; copie le
programme compilé à part (`/opt/regam-rust/regam-noeud-service`), remplacé d'un seul coup,
jamais réécrit sous un programme qui tourne ; écrit le service, le démarre, attend qu'il
vote. Relancée après `git pull`, la même commande met le service à jour : le nœud
s'arrête proprement, puis repart sur le nouveau code. Un seul service par serveur :
un second dossier est refusé tant que le premier a le sien. `etat` dit s'il tourne comme
service et combien de fois systemd l'a relancé après une panne ; `arreter` l'arrête et le
retire ; `lancer` refuse un dossier qui a un service installé, même arrêté.

### Ce qui le prouve

- `tests/test_rust_validateur.py`, sur un réseau local avec trois validateurs Python : le
  nœud lancé avec `--duree 0` vote ; un second nœud sur le même dossier est refusé avant
  d'avoir rien lu, le premier continue ; SIGTERM, puis SIGINT : arrêt propre, code 0 ;
  relancé, puis tué, puis relancé : il revote chaque fois ; aucun double vote. Sans le
  verrou, l'essai échoue : le second nœud démarre avec la même clé (vérifié en le retirant
  à la main).
- `tests/test_rust_testnet.py`, le script entier sur une machine, avec à la place de
  systemd un petit programme qui lit le fichier du service, lance sa ligne `ExecStart` et
  envoie SIGTERM à l'arrêt : le service s'installe, siège, propose et vote ; `lancer` ne
  lance rien à côté ; un second `service` l'arrête proprement et le relance ; tué puis
  relancé, il revote sans double vote ; un second dossier est refusé ; `arreter` le
  retire ; le dépôt revient comme après un essai. `systemd-analyze verify` ne trouve rien
  à redire au fichier du service.

### Ce que cette partie ne dit pas

- **Rien n'est installé sur le serveur.** La suite : sur le testnet de Paris, une
  commande, puis le laisser tourner un jour ou deux et lire `etat`.
- **Le mainnet n'est pas concerné.** Le nœud Rust refuse toujours le numéro d'un réseau
  réel et tout pair hors de la machine. Un validateur Rust sur le mainnet demandera un
  plan écrit, une relecture et une décision à part.
- **Le nœud Python n'a pas ce verrou** : deux `regam node` sur un même dossier ne sont
  arrêtés que par systemd, qui ne lance qu'un service par dossier. À étudier à part.
- **L'écriture sur le disque n'est pas changée** (quatrième partie).
