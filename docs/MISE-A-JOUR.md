# Mettre à jour les validateurs

Auteur : Aziz Mernissi

Deux commandes. La première met à jour **un** serveur. La seconde met à jour **tous**
les serveurs depuis un ordinateur, l'un après l'autre.

## Règle de sécurité

Un seul serveur à la fois. La chaîne avance tant que plus des deux tiers des voix
votent : avec cinq validateurs de 10 voix (50 voix, quorum 34), un seul peut être
arrêté (il en reste 40) ; avec deux arrêtés, il en reste 30 et la chaîne s'arrête. Les
deux commandes respectent cette règle toutes seules : la première refuse de commencer si
la chaîne n'avance pas, ou si les validateurs qui votent, sans celui-ci, n'ont pas le
quorum (compté en voix sur **de nouveaux blocs**, produits après le lancement du script,
puis compté de nouveau **juste avant l'arrêt**) ; la seconde attend qu'un serveur suive
la chaîne **et vote de nouveau** avant de toucher au suivant.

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

1. **Cette machine porte un validateur** (service `regam-validator` ou sa clé). Sinon il
   s'arrête sans rien changer : une machine qui n'a qu'une passerelle est une passerelle
   observatrice, ce script ne la met pas à jour. **L'identité du validateur est lisible**
   (sa clé `/var/lib/regam-validator/key.json`) et **connue du comité** (au comité, ou
   mise à l'écart pour un temps) ; sinon, rien n'est changé. Seule l'adresse publique est
   affichée, jamais la clé.
2. **Avant d'arrêter quoi que ce soit** : la chaîne avance ; sans ce validateur, ceux qui
   votent gardent le quorum. Un validateur « vote » s'il est dans au moins 4 des 5
   nouveaux blocs observés (votes tardifs compris). Si le comité change pendant
   l'observation, elle recommence. Si la chaîne ne produit pas ces blocs à temps, la
   participation n'est pas démontrée : refus.
3. **La nouvelle version se charge**, et ses règles sont comparées à celles de l'ancienne :
   le script affiche le premier bloc où elles diffèrent. Puis **le quorum est compté de
   nouveau, juste avant l'arrêt** ; s'il ne tient plus, l'ancienne version reste et rien
   n'est relancé.
4. **La relance du validateur seul**, puis **la relecture de la chaîne** : quelques
   secondes depuis le point de reprise ; sans lui, toute la chaîne (454 039 blocs en
   1 317 s à Paris le 16 décembre 2026, plus sur un petit serveur). Le script attend tant
   que **le même programme** tourne : c'est une relecture en cours, pas un échec. Il
   conclut à l'échec si le service s'arrête, si systemd le relance (le programme est
   tombé), ou au-delà d'un délai qui suit la hauteur : trois fois le temps mesuré à
   Paris, plus dix minutes (environ 1 h 50 à 700 000 blocs).
5. **Après la relance** : la version que le nœud annonce (`/status`) est celle installée ;
   la genèse n'a pas changé ; la chaîne avance ; elle est la même que celle d'une
   référence (même empreinte et même racine d'état à un bloc commun, au plus 30 blocs de
   retard) ; le validateur est au comité et **sa voix est dans au moins 8 de 10 nouveaux
   blocs, tous postérieurs à sa hauteur de reprise** (votes tardifs compris : ceux que
   porte le bloc suivant). Des signatures d'avant la relance ne comptent pas.
6. **Alors seulement**, la passerelle publique (`regam-public`) et le mineur
   (`regam-mineur`), s'ils sont installés sur ce serveur, sont relancés un par un et
   vérifiés : le service tourne ; la passerelle annonce la même version et la même genèse,
   et la chaîne avance chez elle (son port est lu dans
   `/var/lib/regam-public/config.json`). Si l'un d'eux ne va pas, le validateur, lui, est
   gardé sur la nouvelle version.

**La comparaison avec une référence.** Par défaut, la passerelle publique
`https://blockchain.pay212.online`. On peut en donner plusieurs, essayées dans l'ordre
(une de secours) :

```
cd /opt/regam && git fetch -q origin && git show <commit>:deploy/mise-a-jour.sh | REGAM_REFERENCE="https://blockchain.pay212.online https://autre-noeud.exemple" bash -s -- <commit>
```

Une erreur de **ce** validateur (son API ne répond pas pendant la comparaison) est un
échec, jamais prise pour une référence absente. Une référence injoignable, sur une autre
chaîne, ou qui ne donne pas le bloc commun est sautée : on essaie la suivante. Si aucune
ne sert, la comparaison n'est **pas réalisée**, et le résultat le dit (code 5) : rien
n'est validé de ce côté.

**Déjà à jour.** Si la version demandée est déjà installée, rien n'est relancé, mais tout
est vérifié comme après une mise à jour : version chargée, genèse, chaîne, référence,
comité, votes sur 10 nouveaux blocs, passerelle et mineur. Seul un service auxiliaire
qui ne tourne pas, ou pas avec la version du code en place, est relancé (lui seul : une
passerelle ou un mineur ne vote pas). Un validateur encore mis à l'écart reste un arrêt
(code 3), à chaque nouveau lancement.

La dernière ligne affichée dit le résultat :

- `RESULTAT : REUSSI` (code 0) : la nouvelle version tourne, le validateur suit la chaîne
  et vote, la passerelle et le mineur aussi ;
- `RESULTAT : DEJA A JOUR` (code 0) : rien à installer, et tout a été vérifié ;
- `RESULTAT : ECHEC` (code 1) : la raison est écrite ; l'ancienne version a été remise
  (ou rien n'a été changé) ;
- `RESULTAT : ECHEC ... RETOUR IMPOSSIBLE` (code 2) : quelque chose ne va pas, mais
  l'ancienne version ne pourrait plus suivre la chaîne, parce qu'une règle qu'elle ne
  connaît pas est active, ou le sera dans moins de 1 800 blocs (environ une heure). La
  nouvelle version reste en place. À regarder tout de suite (`journalctl -u
  regam-validator -n 80`) ; ne rien mettre à jour d'autre avant ;
- `RESULTAT : ARRET` (code 3) : la version tourne et suit la chaîne, mais le validateur
  ne vote pas : il a été mis à l'écart pour une absence trop longue (pendant une relecture
  complète, par exemple), ou n'est plus au comité. On attend qu'il revote, puis on relance
  la même commande, avant le serveur suivant ;
- `RESULTAT : ARRET` (code 4) : le validateur est à jour et vote, mais la passerelle ou le
  mineur de ce serveur ne va pas (la ligne au-dessus dit lequel et pourquoi). Le
  validateur n'est pas touché. Après avoir regardé (`journalctl -u regam-public -n 50`),
  relancer la même commande ;
- `RESULTAT : ARRET` (code 5) : le validateur est à jour et vote, mais aucune référence
  n'a répondu : la comparaison n'a pas été faite. Relancer la même commande quand une
  référence répond (ou avec `REGAM_REFERENCE` qui en donne une autre).

**Pas de retour à une version qui ne suit plus la chaîne.** Exemple : la 0.9.3.1 partage le
pool selon le dépôt à partir du bloc 682 201. Installée avant le bloc 680 400 environ, un
échec remet la 0.9.3. Après, plus de retour automatique : la 0.9.3 paierait le pool par
ticket au bloc 682 201 et quitterait la chaîne.

## Tous les serveurs

Sur l'ordinateur, une seule fois, écrire la liste des serveurs dans
`~/.regam/serveurs.txt` : un nom, puis `utilisateur@adresse`, un serveur par ligne.
L'ordinateur doit pouvoir se connecter à chacun par clé SSH.

Puis, à chaque mise à jour, **le script de la version installée**, avec l'identifiant
complet du commit (40 caractères) aux deux endroits :

```
curl -fsSL https://raw.githubusercontent.com/abouali50/regam-blockchain/<commit>/deploy/mise-a-jour-tous.sh | bash -s -- <commit>
```

(Le script de la branche `main` sert pour la dernière version de `main` :
`curl -fsSL https://raw.githubusercontent.com/abouali50/regam-blockchain/main/deploy/mise-a-jour-tous.sh | bash`.)

Pour chaque serveur, quatre étapes séparées, chacune vérifiée : `git fetch` ; le commit
existe sur le serveur (`git cat-file`) ; le script `mise-a-jour.sh` **de ce commit** est
extrait dans un fichier temporaire non vide, puis lancé, et doit finir par `RESULTAT :
REUSSI` ou `RESULTAT : DEJA A JOUR` **et** le code 0 ; enfin le code en place sur le
serveur est bien ce commit. Au premier écart, tout s'arrête : les serveurs suivants ne
sont pas touchés, et « TOUS LES SERVEURS SONT A JOUR » n'est jamais affiché.
