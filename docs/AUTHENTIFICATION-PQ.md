# Preuve post-quantique de l'identité des nœuds

Auteur : Aziz Mernissi

Version 0.9.4. Code : `regam/pqauth.py` (Python), `rust/regam-noeud/src/pqauth.rs` (Rust).

## Le problème

Deux nœuds REGAM se parlent par un lien chiffré (`regam/noise.py`). Ce lien protège déjà
le **contenu** contre un ordinateur quantique : ses clés de session mêlent X25519 et
ML-KEM-768.

Il restait un point faible, écrit au chapitre 17 du white paper : un nœud prouvait
**qui il est** avec une seule clé, sa clé de nœud X25519 (`node_key.json`). Un ordinateur
quantique retrouverait la clé privée X25519 à partir de la clé publique, et la clé
publique d'un nœud est connue de tous. Il pourrait alors se faire passer pour ce nœud
pendant une connexion en direct.

Ce que cet attaquant ne pouvait déjà pas faire, et ne peut toujours pas : lire le trafic,
ni fabriquer un bloc, un vote ou une transaction. Chacun est signé en ML-DSA-65 et vérifié
à l'arrivée, quel que soit le lien par lequel il arrive.

## Ce que la version 0.9.4 ajoute

Chaque nœud a maintenant **deux** clés pour le réseau :

| Clé | Fichier | Rôle |
| --- | --- | --- |
| X25519 | `node_key.json` | le nom du nœud sur le réseau (`clé@hôte:port`), inchangé |
| ML-DSA-65 | `node_pq_key.json` | la seconde preuve, créée toute seule au premier démarrage |

Pour se faire passer pour un nœud, il faut maintenant casser **les deux**. C'est le même
principe que pour le chiffrement du lien : hybride, un algorithme classique et un
algorithme post-quantique ensemble. ML-DSA-65 (NIST FIPS 204) est l'algorithme que la
chaîne utilise déjà pour les transactions et les votes. Rien de cryptographique n'est
inventé ici.

La clé `node_pq_key.json` ne signe que des poignées de main. Elle ne porte aucun RGC et
ne vote pas.

## La preuve

Dans le message de la poignée de main où il envoie sa clé X25519, un nœud ajoute :

```
version (1 octet, 0x01) | clé publique ML-DSA-65 (1 953 octets) | signature (3 309 octets)
```

soit 5 263 octets, chiffrés comme le reste du message. La signature porte sur trois
choses :

1. l'empreinte de **tout ce qui a été échangé dans cette poignée de main** : les clés
   jetables des deux côtés, le chiffré ML-KEM, le réseau (genèse) ;
2. le **rôle** du signataire : celui qui appelle ou celui qui répond ;
3. sa **clé X25519**.

Conséquences : une preuve enregistrée dans une connexion ne sert dans aucune autre, et un
intermédiaire qui change un seul octet fait signer deux empreintes différentes aux deux
côtés.

Une preuve abîmée (mauvaise taille, mauvaise version, signature fausse) fait échouer la
poignée de main. Elle n'est jamais comptée comme « pas de preuve ».

## Ce qu'un nœud retient

Un nœud retient avec quelle clé ML-DSA chaque clé de nœud s'est présentée : son
**empreinte** (32 octets), dans `pq_pins.json`. Il la retient pour les nœuds qu'il a
choisi de joindre : ses pairs de `config.json`, ceux de `allowed_peers`, ceux de son
carnet d'adresses. Un inconnu qui se connecte une fois est vérifié, pas retenu.

Ensuite, un pair qui se présente sous cette clé de nœud avec **une autre** clé ML-DSA est
refusé, quel que soit le réglage.

L'opérateur peut aussi écrire lui-même les empreintes dans `config.json` :

```
"pq_pins": { "<clé de nœud du pair>": "<empreinte>" }
```

Ce qui est écrit là l'emporte sur ce que le nœud apprend, et le nœud n'y touche jamais.

## Les trois réglages

Le réglage `pq_auth` de `config.json` dit quoi faire d'un pair qui ne montre **aucune**
preuve (un nœud d'une version d'avant) :

| `pq_auth` | Un pair sans preuve est… | Pour quand |
| --- | --- | --- |
| `learn` (par défaut) | accepté ; une ligne dans le journal s'il en montrait une avant | pendant la mise à jour du réseau |
| `pinned` | refusé s'il a déjà montré une preuve ; accepté sinon | quand tous les validateurs sont à jour |
| `required` | refusé, qui qu'il soit | un réseau où tous les nœuds sont à jour |

Avec `learn`, un attaquant qui aurait la clé X25519 d'un nœud peut encore se présenter
**sans** preuve, comme un vieux nœud : la protection n'est complète qu'à partir de
`pinned`. C'est pour cela que la mise en service se fait en deux temps.

## Anciens et nouveaux nœuds ensemble

Un nœud d'une version d'avant n'envoie pas de preuve et ignore celle qu'il reçoit. Les
anciens et les nouveaux nœuds se connectent donc entre eux comme avant, dans les deux
sens. Mettre à jour les serveurs un par un n'arrête pas la chaîne et ne demande aucun
bloc d'activation : ce changement ne touche pas aux règles de la chaîne.

## Sur les serveurs

### 1. Mettre à jour les validateurs

Avec la commande habituelle ([MISE-A-JOUR.md](MISE-A-JOUR.md)), un serveur à la fois.
Rien d'autre à faire : au redémarrage, le nœud crée `node_pq_key.json`, reste en `learn`
et retient les clés de ses pairs à mesure qu'ils sont mis à jour.

### 2. Sauvegarder la nouvelle clé

`node_pq_key.json` se sauvegarde avec `key.json` et `node_key.json`. Sans elle, un
serveur réinstallé se présenterait avec une autre clé et serait refusé par les autres
(voir « Clé perdue »).

### 3. Vérifier

Sur chaque serveur :

```
cd /opt/regam && python3 -m regam pq --home /var/lib/regam-validator
```

La commande affiche l'empreinte de ce nœud, son réglage, et pour chaque pair de
`config.json` l'empreinte retenue. Quand tous les serveurs sont à jour, elle finit par
« … connu(s), 0 pas encore ». L'empreinte qu'un serveur affiche pour un pair doit être
celle que ce pair affiche pour lui-même.

### 4. Exiger la preuve

Quand tous les validateurs sont à jour et vérifiés, un serveur à la fois :

```
cd /opt/regam && python3 -m regam pq --home /var/lib/regam-validator --mode pinned
```

puis relancer le validateur (`systemctl restart regam-validator`) et vérifier que la
chaîne avance avant de passer au serveur suivant. La commande refuse, sans rien modifier,
tant qu'un pair de `config.json` n'a pas montré sa clé.

`--mode learn` revient en arrière de la même façon.

## Cas particuliers

**Un serveur remis sur une version d'avant.** Si les autres sont en `learn`, il est
accepté ; leur journal dit « il ne prouve plus la clé post-quantique qu'il prouvait
avant ». Si les autres sont en `pinned`, ils le refusent et continuent sans lui : il faut
le remettre à jour (il retrouve la même clé, son dossier n'a pas changé) ou repasser les
autres en `learn`. Tant que la version de retour possible est une version d'avant la
0.9.4, rester en `learn`.

**Clé perdue.** Un serveur qui a perdu `node_pq_key.json` en crée une autre au
démarrage. Les autres le refusent : « il prouve une autre clé post-quantique ». Soit on
remet le fichier depuis la sauvegarde, soit on dit à chacun des autres serveurs de
l'oublier, sans les relancer :

```
cd /opt/regam && python3 -m regam pq --home /var/lib/regam-validator --oublier <clé de nœud du serveur>
```

Le nœud retient alors la clé que ce serveur montrera à sa prochaine connexion. Cette
commande dit au nœud de faire de nouveau confiance à la première clé venue pour ce
serveur : ne la lancer que quand on sait pourquoi la clé a changé.

**Empreinte écrite dans `config.json`.** Pour la changer : la retirer de `pq_pins`, puis
relancer le nœud.

**Fichier illisible.** Si `pq_pins.json` ou `node_pq_key.json` est abîmé, le nœud ne
démarre pas et le dit en une ligne. Il n'oublie pas en silence qui est qui, et il ne
remplace pas sa clé en silence : c'est l'opérateur qui répare le fichier, le remet depuis
la sauvegarde ou le retire.

## Nœud Rust

Le nœud Rust (`rust/regam-noeud`) fait la même preuve et la vérifie de la même façon ; les
deux implémentations se vérifient l'une l'autre. Options de `regam-noeud valide` :

```
--pq learn|pinned|required|non     (non : comme un nœud d'avant, sans clé)
--pq-pair <clé de nœud>=<empreinte>
```

Sa clé et ce qu'il retient sont dans son dossier (`--dossier`), sous les mêmes noms de
fichiers. Il lit `pq_pins.json` au démarrage seulement ; `regam-noeud observe` prend une
clé neuve à chaque lancement et ne retient rien.

## Ce qui a été vérifié

- La preuve : liée à la poignée de main, au rôle et à la clé de nœud ; tout ce qui n'est
  pas une preuve valide est refusé (`tests/test_pqauth.py`, `rust/regam-noeud/tests/reseau.rs`).
- Python et Rust : mêmes octets signés, preuves de l'un vérifiées par l'autre, sur des
  vecteurs et sur de vraies connexions (`tests/test_rust_reseau.py`,
  `tests/test_rust_validateur.py`).
- L'attaquant visé : un nœud qui a la clé X25519 d'un autre, avec une autre clé ML-DSA
  ou sans preuve, dans les trois réglages.
- La mise à jour d'un réseau qui tourne (`tests/test_bascule_pq.py`) : cinq validateurs,
  de vrais processus. Ceux « d'avant » tournent avec le code exact des validateurs du
  mainnet du 15 décembre 2026 (étiquette `mineur-v0.9.2`). Mise à jour un par un, chaîne
  jamais arrêtée ; passage en `pinned` un par un ; retour à la version d'avant, en
  `learn` puis en `pinned` ; clé perdue, puis `--oublier`.
- Chaque contrôle de sécurité a été retiré exprès, un à la fois, dans les deux
  implémentations : à chaque fois un test échoue.
- Une fois, à la main : le nœud Rust d'avant et le nouveau, face à des nœuds Python
  d'avant et nouveaux, dans les quatre combinaisons.

## Ce qui ne l'a pas été

- **Aucun serveur réel.** Tous les essais ont eu lieu sur une seule machine. Rien n'a été
  installé sur le mainnet ni sur le testnet de Paris.
- **Pas d'audit extérieur**, ni de relecture par une autre personne à ce jour.
- La durée d'une poignée de main avec la preuve n'a pas été mesurée entre serveurs
  éloignés. La preuve ajoute environ 5 Ko par côté et une signature ML-DSA à faire et à
  vérifier, une fois par connexion.

## Limites

- **La première rencontre repose sur la confiance.** Le nœud retient la clé ML-DSA qu'un
  pair montre la première fois. Un attaquant qui aurait déjà la clé X25519 de ce pair ce
  jour-là pourrait faire retenir la sienne. Aujourd'hui il faudrait pour cela un
  ordinateur quantique qui n'existe pas. Pour ne pas en dépendre : écrire les empreintes
  dans `pq_pins`, après les avoir lues sur chaque serveur.
- **Un serveur volé reste un serveur volé.** Celui qui lit le dossier d'un nœud a ses
  deux clés. Cette preuve protège contre le calcul d'une clé, pas contre son vol.
- En `learn` et en `pinned`, un nœud inconnu sans preuve est accepté, comme avant : le
  réseau reste ouvert aux nœuds d'avant. Un réseau fermé se règle avec `allowed_peers`
  et `required`.
- `--oublier` et `pq_pins.json` ne sont protégés que par les droits du dossier du nœud.
