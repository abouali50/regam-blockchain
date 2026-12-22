# Devenir validateur REGAM

Auteur : Aziz Mernissi

Les validateurs proposent et signent les blocs, toutes les 2 secondes. Plus ils sont
nombreux et tenus par des personnes différentes, plus la chaîne est solide : elle avance tant
que plus des deux tiers des voix sont en ligne.

## Ce qu'il faut

- **Un serveur** (VPS) toujours allumé : 2 processeurs, 4 Go de mémoire au moins,
  Ubuntu 24.04, le port **26600/tcp** ouvert. Un hébergeur et un pays différents de ceux des
  validateurs existants rendent la chaîne plus robuste.
- **10 000 RGC** pour avoir 10 voix. La règle est simple et elle est dans la chaîne : une
  voix par tranche de 1 000 RGC bloqués en dépôt, 1 000 RGC au minimum, 100 voix au plus par
  validateur. Personne ne distribue les voix : c'est le dépôt qui les donne.
- **L'invitation du réseau**, envoyée par l'équipe REGAM sur demande à
  **contact@pay212.online** (programme des premiers validateurs : candidatures jusqu'au
  30 juin 2027). Le code est public sur GitHub.

## Installation (une commande à la fois, en root)

1. Récupérer le code dans `/opt/regam`, **à la version du mainnet** :

   ```bash
   git clone https://github.com/abouali50/regam-blockchain /opt/regam
   cd /opt/regam && git fetch origin mainnet/0.9.3.2 && git checkout 459feb5ff5d30152030f378f55365ab931aa1d95
   ```

   Le mainnet tourne en **0.9.3.2** (commit `459feb5`, depuis le 19 décembre 2026). La
   branche `main` est la version en préparation : elle n'est pas celle du mainnet et ne
   s'installe pas sur un validateur. Quand le mainnet change de version, cette ligne change.

2. Créer la clé du validateur, **sur le serveur lui-même** (elle n'en sort jamais) :

   ```bash
   cd /opt/regam && bash deploy/validator.sh candidature <IP_DU_SERVEUR> <nom>
   ```

3. Rejoindre le réseau en marche avec l'invitation reçue :

   ```bash
   bash deploy/validator.sh rejoindre "<invitation>"
   ```

   Le nœud rattrape la chaîne (quelques minutes) et affiche **l'adresse du validateur**.
4. Envoyer les REGAM sur cette adresse, puis bloquer le dépôt :

   ```bash
   regam stake --key /var/lib/regam-validator/key.json --amount 10000
   ```

5. Le nœud envoie lui-même son ticket de minage. Il **siège au comité à la fin de l'heure**.
   Vérifier :

   ```bash
   regam status | head -1
   ```

## Tenir son validateur

- **Le garder en ligne** : un membre qui ne vote pas est écarté du comité pour un temps (sans
  amende). Un validateur qui signe deux blocs différents à la même hauteur perd son dépôt.
- **Mettre à jour** quand l'équipe l'annonce, avec le script prévu pour cela et le commit
  annoncé : voir [MISE-A-JOUR.md](MISE-A-JOUR.md). **Jamais `git pull` dans `/opt/regam`** :
  cela installerait la version en préparation, pas celle du mainnet. Le script refuse
  d'arrêter un validateur si la chaîne n'a pas le quorum sans lui.
- **Une version qui change les règles a une hauteur de départ**, annoncée à l'avance. Un
  validateur qui n'a pas la version à ce bloc quitte la chaîne à ce bloc. Répondez à
  l'annonce quand votre mise à jour est faite : l'équipe ne fixe une hauteur que lorsque
  les validateurs qui portent plus des deux tiers des voix ont confirmé.
- **Ne jamais copier** `/var/lib/regam-validator/key.json` sur un autre serveur qui tourne :
  deux machines avec la même clé signeraient deux fois, et le dépôt serait confisqué.
- **Sauvegarder deux fichiers** de `/var/lib/regam-validator` : `key.json` et `node_key.json`.

### Plus tard, avec la version 0.9.5 (pas encore sur le mainnet)

Ce qui suit ne concerne pas la version 0.9.3.2 du mainnet. Ne le faites que lorsque
l'équipe l'annonce.

- **Un troisième fichier à sauvegarder** : `node_pq_key.json`, créé au premier démarrage
  avec la version 0.9.5. Sans lui, un serveur réinstallé serait refusé par les autres
  nœuds : voir [AUTHENTIFICATION-PQ.md](AUTHENTIFICATION-PQ.md).
- **La preuve post-quantique de l'identité des nœuds ne protège pas toute seule.** Après
  la mise à jour, les validateurs sont en `learn` : tout fonctionne comme avant, sans
  protection de plus. La protection demande deux gestes de l'équipe, décrits dans
  [AUTHENTIFICATION-PQ.md](AUTHENTIFICATION-PQ.md) : vérifier et fixer les empreintes des
  cinq validateurs d'après leurs fiches signées (`regam pq --verifier`, `--fixer`), puis
  régler chaque validateur sur `pinned`. Ne le faites que lorsque l'équipe l'annonce.

## Combien de voix, et pourquoi cela compte

La chaîne avance tant que plus des deux tiers des voix votent. Elle s'arrête si plus d'un
tiers manque. Au 22 décembre 2026 : cinq validateurs de 10 voix, tenus par l'équipe REGAM
(50 voix, il en faut 34).

Chaque validateur de plus ajoute ses voix au total. Deux conséquences simples :

- **un validateur absent pèse sur tous** : gardez le vôtre en ligne, et prévenez avant un
  arrêt prévu ;
- **l'ouverture se fait par petits pas** : d'abord un ou deux validateurs extérieurs, puis
  davantage, une fois que chacun a tenu plusieurs semaines sans incident. Cela s'essaie
  d'abord sur le réseau d'essai.

Un membre absent trop longtemps est écarté du comité pour un temps, sans amende, et la
chaîne reprend sans lui ([RELANCE.md](RELANCE.md) décrit le cas où elle s'est arrêtée).
