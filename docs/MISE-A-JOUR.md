# Mettre à jour les validateurs

Auteur : Aziz Mernissi

Deux commandes. La première met à jour **un** serveur. La seconde met à jour **tous**
les serveurs depuis un ordinateur, l'un après l'autre.

## Règle de sécurité

Un seul serveur à la fois. La chaîne avance tant que plus des deux tiers des voix
votent : avec cinq validateurs de 10 voix (50 voix, quorum 34), un seul peut être
arrêté (il en reste 40) ; avec deux arrêtés, il en reste 30 et la chaîne s'arrête. Les
deux commandes respectent cette règle toutes seules : la première refuse de commencer si
la chaîne n'avance pas, ou si les validateurs qui votent en ce moment, sans celui-ci,
n'ont pas le quorum (compté en voix, d'après les signatures des 20 derniers blocs) ; la
seconde attend qu'un serveur suive la chaîne **et vote de nouveau** avant de toucher au
suivant.

Une version qui change les règles de la chaîne se vérifie d'abord sur une copie du
mainnet (`deploy/verifier-rejeu.sh`). Ces commandes ne remplacent pas cette vérification.

## Un serveur

Sur le serveur, en root (avec `sudo` devant `bash` si l'utilisateur n'est pas root) :

```
cd /opt/regam && git fetch -q origin && git show origin/main:deploy/mise-a-jour.sh | bash -s
```

Pour une version précise (le même commit sur tous les serveurs), le commit à la place de
`origin/main`, et une seconde fois après `-s --` :

```
cd /opt/regam && git fetch -q origin && git show <commit>:deploy/mise-a-jour.sh | bash -s -- <commit>
```

Ce que le script vérifie, dans l'ordre :

1. **Avant d'arrêter quoi que ce soit** : la chaîne avance ; sans ce validateur, ceux qui
   votent en ce moment gardent le quorum.
2. **La nouvelle version se charge**, et ses règles sont comparées à celles de l'ancienne :
   le script affiche le premier bloc où elles diffèrent.
3. **La relecture de la chaîne** au redémarrage : quelques secondes depuis le point de
   reprise ; sans lui, toute la chaîne (454 039 blocs en 1 317 s à Paris le 16 décembre
   2026, plus sur un petit serveur). Le script attend tant que **le même programme**
   tourne : c'est une relecture en cours, pas un échec. Il conclut à l'échec si le service
   s'arrête, si systemd le relance (le programme est tombé), ou au-delà d'un délai qui
   suit la hauteur : trois fois le temps mesuré à Paris, plus dix minutes (environ
   1 h 50 à 700 000 blocs).
4. **Après la relance** : la version que le nœud annonce (`/status`) est celle installée ;
   la genèse n'a pas changé ; la chaîne avance ; elle est la même que celle de la
   passerelle publique (même empreinte et même racine d'état à un bloc commun, au plus 30
   blocs de retard ; une passerelle injoignable ou elle-même en train de relire n'est pas
   une faute) ; le validateur est au comité et sa voix est dans au moins 8 des 10 derniers
   blocs, votes tardifs compris (ceux que porte le bloc suivant).

La dernière ligne affichée dit le résultat :

- `RESULTAT : REUSSI` : la nouvelle version tourne, le validateur suit la chaîne et vote ;
- `RESULTAT : DEJA A JOUR` : rien à faire, rien n'a été relancé ;
- `RESULTAT : ECHEC` (code 1) : la raison est écrite, et l'ancienne version a été remise ;
- `RESULTAT : ECHEC ... RETOUR IMPOSSIBLE` (code 2) : quelque chose ne va pas, mais
  l'ancienne version ne pourrait plus suivre la chaîne, parce qu'une règle qu'elle ne
  connaît pas est active, ou le sera dans moins de 1 800 blocs (environ une heure). La
  nouvelle version reste en place. À regarder tout de suite (`journalctl -u
  regam-validator -n 80`) ; ne rien mettre à jour d'autre avant ;
- `RESULTAT : ARRET` (code 3) : la nouvelle version tourne et suit la chaîne, mais le
  validateur ne vote pas : il a été mis à l'écart pour une absence trop longue (pendant une
  relecture complète, par exemple), ou n'est pas au comité. On attend qu'il revote avant le
  serveur suivant.

**Pas de retour à une version qui ne suit plus la chaîne.** Exemple : la 0.9.3.1 partage le
pool selon le dépôt à partir du bloc 682 201. Installée avant le bloc 680 400 environ, un
échec remet la 0.9.3. Après, plus de retour automatique : la 0.9.3 paierait le pool par
ticket au bloc 682 201 et quitterait la chaîne.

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

Ou, pour une version précise :

```
curl -fsSL https://raw.githubusercontent.com/abouali50/regam-blockchain/main/deploy/mise-a-jour-tous.sh | bash -s -- <commit>
```

Le même commit est installé partout. Au premier échec ou arrêt, tout s'arrête : les
serveurs suivants ne sont pas touchés.
