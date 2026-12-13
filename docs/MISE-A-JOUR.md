# Mettre à jour les validateurs

Auteur : Aziz Mernissi

Deux commandes. La première met à jour **un** serveur. La seconde met à jour **tous**
les serveurs depuis un ordinateur, l'un après l'autre.

## Règle de sécurité

Un seul serveur à la fois. La chaîne avance tant que plus des deux tiers des voix sont
en ligne : avec quatre validateurs, un seul peut être arrêté. Les deux commandes
respectent cette règle toutes seules : elles refusent de commencer si la chaîne
n'avance pas, et la seconde attend qu'un serveur suive de nouveau la chaîne avant de
toucher au suivant.

Une version qui change les règles de la chaîne se vérifie d'abord sur une copie du
mainnet (`deploy/verifier-rejeu.sh`). Ces commandes ne remplacent pas cette vérification.

## Un serveur

Sur le serveur, en root (avec `sudo` devant `bash` si l'utilisateur n'est pas root) :

```
cd /opt/regam && git fetch -q origin && git show origin/main:deploy/mise-a-jour.sh | bash -s
```

La dernière ligne affichée dit le résultat :

- `RESULTAT : REUSSI` : la nouvelle version tourne et le validateur suit la chaîne ;
- `RESULTAT : DEJA A JOUR` : rien à faire, rien n'a été relancé ;
- `RESULTAT : ECHEC` : la raison est écrite, et l'ancienne version a été remise.

Le script relance aussi la passerelle publique (`regam-public`) et le mineur
(`regam-mineur`) quand ils sont installés sur ce serveur.

## Tous les serveurs

Sur l'ordinateur, une seule fois, écrire la liste des serveurs dans
`~/.regam/serveurs.txt` : un nom, puis `utilisateur@adresse`, un serveur par ligne.
L'ordinateur doit pouvoir se connecter à chacun par clé SSH.

Puis, à chaque mise à jour :

```
curl -fsSL https://raw.githubusercontent.com/abouali50/regam-blockchain/main/deploy/mise-a-jour-tous.sh | bash
```

Le même commit est installé partout. Au premier échec, tout s'arrête : les serveurs
suivants ne sont pas touchés.
