# Reprise rapide : le point de reprise

Auteur : Aziz Mernissi

## Le problème

Un nœud qui démarre relisait et revérifiait toute la chaîne depuis le bloc 1. Le
10 décembre 2026, à 210 000 blocs, un validateur mettait 6 à 10 minutes à repartir ; le
réseau ajoute environ 43 000 blocs par jour, l'attente grandissait d'une minute par jour, et
pendant ce temps le validateur manquait au comité. Chaque redémarrage Ubuntu, chaque mise à
jour du code coûtait cette absence.

## La solution

Toutes les 300 blocs (dix minutes) et à l'arrêt propre, le nœud écrit à côté de sa base un
fichier `reprise.ckpt` : une image de son état à un bloc final. Au démarrage, il la charge et
ne relit que les blocs venus après : quelques secondes au lieu de la chaîne entière, quelle
que soit sa longueur. L'image précédente est gardée (`reprise.ckpt.precedent`) et sert de
secours si la plus récente est refusée.

Rien ne change dans les règles du réseau : ni les blocs, ni les transactions, ni la racine
d'état. Un nœud avec point de reprise et un nœud sans s'entendent exactement comme avant. Il
n'y a donc **pas de hauteur d'activation** : chaque serveur peut être mis à jour quand on
veut, un à la fois.

## Ce que contient l'image

- l'état : comptes, file de libération des dépôts retirés, enregistrements (jetons, pièces,
  code et stockage des contrats), les seize compteurs (masse, brûlé, créé, pool des
  mineurs, graine, comité, tickets, candidats, échanges entre shards) ;
- ce que la chaîne sait de sa pointe : le comité qui a voté le dernier bloc, ses clés, le
  tour ; les votes eux-mêmes sont relus depuis le certificat du bloc sur le disque ;
- la hauteur et le hash du bloc où l'image a été prise, l'empreinte de la genèse, et un
  condensé BLAKE2b-256 de tout le contenu.

Format binaire (`regam/checkpoint.py`, `FORMAT = 1`), écriture atomique : fichier temporaire,
`fsync`, renommage. Une coupure pendant l'écriture laisse l'image précédente intacte. Avec
quelques milliers de comptes, l'image pèse quelques dizaines de kilo-octets et s'écrit en
quelques millisecondes.

## Ce qui est vérifié avant d'utiliser une image

Une image n'est **jamais crue sur parole**. Elle est utilisée seulement si :

1. son condensé est bon (un fichier abîmé est refusé) ;
2. elle vient de ce réseau (empreinte de genèse, shard) ;
3. sa hauteur existe sur le disque et le bloc à cette hauteur a le hash qu'elle annonce ;
4. l'index des adresses (historique) est au moins à sa hauteur, sinon la relecture seule
   peut combler le trou dans l'ordre ;
5. l'état qu'elle reconstruit, une fois l'arbre de Merkle recalculé, donne exactement la
   **racine d'état écrite dans l'en-tête de ce bloc**, celle que les validateurs ont signée ;
6. la masse monétaire tombe juste (`check_supply`) ;
7. la file de libération correspond, compte par compte, aux retraits en cours, sans hauteur
   déjà passée : c'est la seule partie de l'état que la racine ne couvre pas ;
8. le certificat de finalité du bloc est valide avec le comité enregistré (c'est là que les
   votes de la pointe sont relus).

Si un seul contrôle échoue, l'image est écartée, l'image précédente est essayée, et à défaut
le nœud relit toute la chaîne comme avant. Les blocs venus **après** l'image sont toujours
réexécutés et revérifiés en entier.

## Ce qui n'est plus fait à chaque démarrage

Les blocs antérieurs à l'image ne sont plus revérifiés à chaque démarrage. Ils restent sur le
disque et sont toujours servis aux autres nœuds. Pour les revérifier tous :

- sur une copie, sans arrêter le nœud : `deploy/verifier-rejeu.sh` ;
- au démarrage du nœud lui-même : variable d'environnement `REGAM_REPLAY_ALL=1` (l'image est
  ignorée, une nouvelle est écrite en chemin).

Les reçus de contrats, les racines de reçus et les mesures d'exécution des blocs antérieurs à
l'image ne sont pas reconstruits : ce sont des commodités de l'API, pas la chaîne.

## Dans le journal du nœud

Au démarrage, l'une de ces lignes :

- `reprise rapide : état repris au bloc N, X bloc(s) relu(s) en T s`
- `chaîne relue depuis la genèse : Y bloc(s) en T s` (première fois, ou aucune image)
- `point de reprise ignoré (raison) : relecture complète`
- `point de reprise le plus récent ignoré (raison)` puis la reprise sur l'image de secours

## Cas particuliers

- Premier démarrage avec cette version : aucune image, le nœud relit tout une dernière fois
  en écrivant une image toutes les 300 blocs, puis repart vite.
- Un nœud arrêté brutalement (coupure) : l'image la plus récente a au plus dix minutes ; les
  blocs suivants sont relus.
- Réseau à plusieurs shards (simulateur seulement) : pas d'image, relecture complète.
- Retour à une version plus ancienne du code : elle ne connaît pas `reprise.ckpt` et
  l'ignore sans erreur.

## Mesurer sur un serveur, sans risque

`deploy/verifier-reprise.sh` travaille sur une **copie** de la base du nœud (le nœud continue
de tourner) : il relit tout une fois, écrit une image, redémarre depuis l'image, et compare
les deux résultats (pointe, racine d'état, compteurs, comité, votes, file de libération) et
les deux durées. Le code de sortie n'est 0 que si tout est identique.

```
cd /opt/regam && git fetch -q origin main && git show FETCH_HEAD:deploy/verifier-reprise.sh | bash -s main
```

## Mesures

Chaîne d'essai de 612 blocs (4 validateurs, transferts, jeton, contrat, tickets, retrait de
dépôt) : relecture complète 0,50 s ; reprise depuis l'image du bloc 600 puis relecture des 12
derniers blocs 0,01 s ; image de 17 Ko.

Mainnet, 12 décembre 2026, copie de la base du validateur de Paris (Hostinger KVM 8) avec le
script ci-dessus : 284 077 blocs, 6,3 Go ; relecture complète **179 s**, reprise depuis
l'image **0,0 s** ; même pointe (bloc 284 077), même racine d'état, même comité, mêmes votes ;
image de 40 Ko.
