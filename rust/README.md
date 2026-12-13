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
| 5 | Réseau chiffré, consensus, API | un nœud Rust observateur suit le mainnet | à faire |
| 6 | Le validateur | testnet d'abord, puis un seul validateur du mainnet | à faire |

Tant que l'étape 4c n'est pas prouvée sur tout le mainnet, aucun nœud Rust ne vote.

## Étapes 1 à 4c : `regam-core`

```bash
cd rust && cargo test --release          # contre les vecteurs du dépôt
python3 rust/vecteurs.py                 # refaire les vecteurs depuis le code Python
python3 rust/vecteurs_rsvm.py            # refaire les scénarios de la machine RSVM
python3 rust/vecteurs_regles.py          # refaire les chaînes et les transactions d'essai
python3 -m pytest tests/test_rust.py     # vecteurs neufs + signature Rust vérifiée par Python
```

### Les règles

`rust/vecteurs_regles.py` fait vivre cinq petits réseaux Python et note leur fichier
genesis, leurs règles et tous leurs blocs. `tests/regles.rs` repart du genesis, applique
chaque bloc (`Chain::apply`) et exige la racine d'état de chaque en-tête, la masse
monétaire, et la liste de ceux qui peuvent voter le bloc suivant. Les réseaux
couvrent : dépôts, retraits et leur libération, soldes bloqués du genesis, tickets des
deux versions, part des mineurs (plusieurs, un seul, aucun), tirage du comité quand il y a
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
encore vécu (les contrats, la version 2 du minage), que seules les chaînes d'essai
couvrent. Un nœud Rust ne vote toujours pas : il lui manque le réseau et le
consensus (étape 5), et il commencera par observer.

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
