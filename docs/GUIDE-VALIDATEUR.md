# Devenir validateur REGAM

Auteur : Aziz Mernissi

Les validateurs proposent et signent les blocs, toutes les 2 secondes. Plus ils sont
nombreux et tenus par des personnes différentes, plus la chaîne est solide : elle avance tant
que plus des deux tiers des voix sont en ligne.

## Ce qu'il faut

- **Un serveur** (VPS) toujours allumé : 2 processeurs, 4 Go de mémoire au moins,
  Ubuntu 24.04, le port **26600/tcp** ouvert. Un hébergeur et un pays différents de ceux des
  validateurs existants rendent la chaîne plus robuste.
- **10 000 RGC** pour avoir 10 voix (une voix par tranche de 1 000 RGC, 1 000 au minimum).
- **L'invitation du réseau**, envoyée par l'équipe REGAM sur demande à
  **contact@pay212.online** (programme des premiers validateurs : candidatures jusqu'au
  30 juin 2027). Le code est public sur GitHub.

## Installation (une commande à la fois, en root)

1. Récupérer le code dans `/opt/regam` :

   ```bash
   git clone https://github.com/abouali50/regam-blockchain /opt/regam
   ```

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
- **Mettre à jour** quand l'équipe l'annonce : `cd /opt/regam && git pull --ff-only && bash deploy/validator.sh`.
  Ne jamais mettre à jour plusieurs validateurs en même temps.
- **Ne jamais copier** `/var/lib/regam-validator/key.json` sur un autre serveur qui tourne :
  deux machines avec la même clé signeraient deux fois, et le dépôt serait confisqué.
- **Sauvegarder trois fichiers** de `/var/lib/regam-validator` : `key.json`, `node_key.json`
  et, à partir de la version 0.9.5, `node_pq_key.json` (créé au premier démarrage avec
  cette version). Sans ce dernier, un serveur réinstallé serait refusé par les autres
  nœuds : voir [AUTHENTIFICATION-PQ.md](AUTHENTIFICATION-PQ.md).
- **La preuve post-quantique de l'identité des nœuds ne protège pas toute seule.** Après
  la mise à jour, les validateurs sont en `learn` : tout fonctionne comme avant, sans
  protection de plus. La protection demande deux gestes de l'équipe, décrits dans
  [AUTHENTIFICATION-PQ.md](AUTHENTIFICATION-PQ.md) : vérifier et fixer les empreintes des
  cinq validateurs d'après leurs fiches signées (`regam pq --verifier`, `--fixer`), puis
  régler chaque validateur sur `pinned`. Ne le faites que lorsque l'équipe l'annonce.
