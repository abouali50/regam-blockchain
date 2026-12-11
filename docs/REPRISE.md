# Redémarrage rapide : les points de reprise

Auteur : Aziz Mernissi

## Le problème

Un nœud qui démarre relit et revérifie toute la chaîne depuis le bloc 1. Le
10 décembre 2026, à 210 000 blocs, un validateur mettait 6 à 10 minutes à repartir.
Le réseau ajoute environ 43 000 blocs par jour : l'attente grandit d'une minute par jour.

## La solution

Environ une fois par heure (tous les 1 800 blocs), le nœud écrit dans sa propre base
`chain.db` une copie complète de son état : c'est un **point de reprise**. Il garde les
deux derniers. Au démarrage, il charge le plus récent et ne relit que les blocs venus
après : quelques secondes au lieu de plusieurs minutes, quelle que soit la longueur de
la chaîne.

Rien ne change dans les règles du réseau : ni les blocs, ni les transactions, ni la
racine d'état. Un nœud avec points de reprise et un nœud sans s'entendent exactement
comme avant. Il n'y a donc **pas de hauteur d'activation** : chaque serveur peut être
mis à jour quand on veut, un à la fois.

## Ce qui est vérifié avant d'utiliser un point de reprise

Un point de reprise n'est jamais cru sur parole. Il est utilisé seulement si :

1. sa somme de contrôle est bonne (un fichier abîmé est refusé) ;
2. il vient de ce réseau (empreinte de genèse) et du bloc que la base contient à cette
   hauteur (empreinte du bloc) ;
3. l'état qu'il reconstruit donne exactement la **racine d'état écrite dans ce bloc**,
   celle que les validateurs ont signée : comptes, jetons, comité, tickets, compteurs ;
4. le certificat de finalité de ce bloc est valide avec le comité enregistré ;
5. la masse monétaire est cohérente ;
6. chaque retrait de dépôt en cours figure dans la file qui le libérera (c'est la seule
   partie de l'état que la racine ne couvre pas).

Si un seul contrôle échoue, le point est écarté, le précédent est essayé, et à défaut le
nœud relit toute la chaîne comme avant. Les blocs venus après le point de reprise sont
toujours réexécutés et revérifiés en entier.

## Ce qui n'est plus fait à chaque démarrage

Les blocs **antérieurs** au point de reprise ne sont plus revérifiés à chaque démarrage.
Ils restent sur le disque et sont toujours servis aux autres nœuds. Pour les revérifier
tous quand on le souhaite :

- sur une copie, sans arrêter le nœud : `deploy/verifier-rejeu.sh` ;
- au démarrage du nœud lui-même : variable d'environnement `REGAM_REPLAY_ALL=1`.

## Cas particuliers

- Premier démarrage avec cette version : aucun point n'existe, le nœud relit tout une
  dernière fois, puis en écrit un.
- Index d'historique en retard sur le point de reprise : relecture complète, pour que
  l'index soit comblé dans l'ordre.
- Réseau à plusieurs fragments (simulateur) : toujours relecture complète.
- Retour à une version plus ancienne : elle ignore la table `checkpoints`, sans erreur.

## Dans les journaux

Au démarrage, le nœud écrit l'une de ces lignes :

- `reprise au bloc #N : X blocs relus au lieu de Y`
- `toute la chaîne relue : Y blocs`
- `point de reprise écarté (bloc N: raison)`

## Limite connue

Un point de reprise contient tous les comptes. Avec quelques milliers de comptes,
l'écrire prend quelques millisecondes. Avec des millions de comptes il faudra écrire
seulement ce qui a changé ; ce n'est pas nécessaire aujourd'hui.

## Vérifier sur un serveur, sans risque

`deploy/verifier-reprise.sh` travaille sur une copie de la base. Il relit tout une fois,
écrit un point de reprise, redémarre depuis ce point, et compare les deux résultats et
les deux durées.
