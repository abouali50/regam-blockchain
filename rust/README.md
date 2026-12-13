# REGAM v1 en Rust

Auteur : Aziz Mernissi

Le code Python (`regam/`) reste **la référence**. Le code Rust doit donner exactement les
mêmes octets et les mêmes empreintes ; aucune règle de la chaîne ne change pour lui.

## Le plan

| Étape | Ce qui est écrit en Rust | La preuve | État |
| --- | --- | --- | --- |
| 1 | Les bases : encodage, BLAKE2b, adresses, arbres de Merkle, signatures ML-DSA-65, transactions, blocs, votes | vecteurs produits par Python, signature Rust acceptée par Python | **fait** (`regam-core`) |
| 2 | Le puzzle Equihash et la graine du tirage | solutions croisées Rust / Python | à faire |
| 3 | La machine RSVM | mêmes reçus et même gas que Python | à faire |
| 4 | L'état et l'exécution des blocs | rejeu complet du mainnet, racine d'état identique à chaque bloc | à faire |
| 5 | Réseau chiffré, consensus, API | un nœud Rust observateur suit le mainnet | à faire |
| 6 | Le validateur | testnet d'abord, puis un seul validateur du mainnet | à faire |

Tant que l'étape 4 n'est pas prouvée sur tout le mainnet, aucun nœud Rust ne vote.

## Étape 1 : `regam-core`

```bash
cd rust && cargo test --release          # contre les vecteurs du dépôt
python3 rust/vecteurs.py                 # refaire les vecteurs depuis le code Python
python3 -m pytest tests/test_rust.py     # vecteurs neufs + signature Rust vérifiée par Python
```

Bibliothèques : `ml-dsa` (RustCrypto, FIPS 204, pur Rust) et `blake2b_simd`. `ml-dsa` n'a
pas encore été auditée de façon indépendante : son accord avec la bibliothèque de Python
(OpenSSL) est vérifié par les vecteurs, dans les deux sens, mais ce point est à revoir
avant qu'un nœud Rust ne signe des votes sur le mainnet.

Mesure du 13 décembre 2026 (un cœur, même machine) :

| | Python | Rust |
| --- | --- | --- |
| Décoder un bloc | 41 µs | 2,2 µs |
| Vérifier une signature | 169 µs | 114 µs |

La vérification des signatures gagne peu : Python la confie déjà à OpenSSL, écrit en C.
Le gain attendu de Rust est ailleurs : l'exécution des blocs et la machine RSVM (étapes 3
et 4), aujourd'hui en Python pur.
