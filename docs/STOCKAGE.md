# Stockage : ne garder qu'une fois les signatures

Auteur : Aziz Mernissi

## Le problème

Le 31 décembre 2026, chaque copie du mainnet pesait environ 29 Go après 26 jours et grandissait
de 1,2 Go par jour (mesuré sur le validateur UK). La chaîne est pourtant presque vide : ce sont
les signatures post-quantiques. Un vote pèse 3 394 octets, dont 3 309 de signature ML-DSA-65, et
les votes qui rendent un bloc final étaient écrits **deux fois** :

- à côté du bloc, dans son certificat de finalité (`commit_cert`) ;
- dans le bloc suivant, qui porte les votes ayant finalisé son parent (`Block.votes`).

## La solution

Une base **compacte** ne garde que la seconde copie. Quand un bloc est écrit, le certificat du
bloc précédent est effacé dans la même transaction, seulement si le nouveau bloc le rend
vraiment ; quand on le demande, il est reconstitué. Le dernier bloc garde le sien.

Mesure (réseau local, 5 validateurs, 120 blocs vides) : 35,0 Ko par bloc avant, 17,7 Ko après,
soit **49 % de moins**.

Contre-épreuve : 130 blocs lus dans une base compacte par `deploy/rejeu-rust.sh`, puis rejoués par
l'implémentation Rust, qui a accepté chaque certificat et trouvé la même racine d'état.

## Ce qui ne change pas

- Les blocs, les transactions, la racine d'état, le protocole réseau. Il n'y a **pas de hauteur
  d'activation** : un nœud compact et un nœud ordinaire s'entendent.
- La vérification. Avant d'accepter un bloc, tout nœud contrôle déjà un par un les votes qu'il
  porte, leur quorum compris (`Blockchain._check_votes`). Un certificat reconstitué est revérifié
  par qui le reçoit, et au rejeu.
- **Une base existante reste ordinaire tant qu'elle n'est pas convertie.** Installer ce code ne
  modifie aucune base ; revenir à une version d'avant reste possible.

## Ce qui change

- Une version d'avant **ne sait pas lire une base compacte**. Pour y revenir : remettre l'ancienne
  base, ou refaire une base ordinaire avec `--complete`.
- Pour les blocs anciens, `signers` dans l'API donne les votes portés par le bloc suivant. Un vote
  mal signé, ou absent de ce bloc, que l'ancien certificat gardait dans ses octets, n'y est plus.
- Le certificat reconstitué peut contenir d'autres votes, ou d'un autre tour, que celui que ce
  nœud avait reçu : il est tout aussi valable.
- Si on supprime à la main les derniers blocs d'une base compacte, le nouveau dernier bloc n'a
  plus de certificat : il faut une copie de la base ou une resynchronisation.

## Convertir une base

    python3 -m regam base-compacte --de chain.db --vers chain.db.nouvelle

La base du nœud est seulement lue ; le nœud peut tourner. Chaque bloc copié est relu dans la
copie. Relancée, la commande ne copie que les blocs venus depuis. L'ordre à suivre, un serveur à
la fois :

1. première copie, nœud en marche (longue) ;
2. arrêter le nœud, relancer la commande (courte), qui doit finir par `RÉUSSI` ;
3. mettre de côté `chain.db`, `chain.db-wal` et `chain.db-shm`, donner à la copie le nom
   `chain.db` et le propriétaire du service, puis relancer le nœud ;
4. vérifier qu'il suit la chaîne et vote, et seulement alors effacer l'ancienne base.

Il faut de la place pour les deux bases pendant l'opération. Le script qui enchaîne ces étapes sur
un serveur **n'est pas encore écrit** : il le sera après la relecture de ce code.

## Ce qui reste

Même compacte, la chaîne grandit d'environ 0,6 Go par jour avec 5 validateurs, et davantage avec
un comité plus grand. Avant l'ouverture au public, il faudra aussi un élagage (ne pas garder tout
l'historique sur chaque validateur). Ce travail est séparé.
