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
| 4b | Les règles : transactions, époques, comité, jetons, pièces | mêmes racines que Python bloc après bloc | à faire |
| 4c | Le rejeu | rejeu complet du mainnet, racine d'état identique à chaque bloc | à faire |
| 5 | Réseau chiffré, consensus, API | un nœud Rust observateur suit le mainnet | à faire |
| 6 | Le validateur | testnet d'abord, puis un seul validateur du mainnet | à faire |

Tant que l'étape 4c n'est pas prouvée sur tout le mainnet, aucun nœud Rust ne vote.

## Étapes 1 à 4a : `regam-core`

```bash
cd rust && cargo test --release          # contre les vecteurs du dépôt
python3 rust/vecteurs.py                 # refaire les vecteurs depuis le code Python
python3 rust/vecteurs_rsvm.py            # refaire les scénarios de la machine RSVM
python3 -m pytest tests/test_rust.py     # vecteurs neufs + signature Rust vérifiée par Python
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

**Règle `CALL_TOKENS` (jetons joints à un appel, `docs/RSVM.md`) : pas encore en Rust.**
Cette règle date du 13 décembre 2026 (ses prix ont été décidés le même jour) ; elle est
absente du mainnet. La machine Rust applique le barème n° 1 : pour elle, comme pour la
machine Python là où la règle est éteinte, `TOKENID` (B4) et `TOKENVALUE` (B5) sont des
instructions invalides. Les scénarios ci-dessus tournent sans la règle, et le contrat du
pool (`pool.rsc`), qui les emploie, y échoue de la même façon des deux côtés. La machine
Rust devra reprendre la règle à l'identique, avec ses propres scénarios, avant qu'un nœud
Rust ne suive un réseau qui l'a.

Bibliothèques : `ml-dsa` (RustCrypto, FIPS 204, pur Rust) et `blake2b_simd`. `ml-dsa` n'a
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
