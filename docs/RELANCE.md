# Relancer une chaîne bloquée

Auteur : Aziz Mernissi · décidé le 13 décembre 2026

## Le problème

Un bloc n'est final qu'avec plus des deux tiers des voix du comité. Si un tiers des voix ou
plus cesse de voter **pour de bon** (serveur perdu, clé perdue), plus aucun bloc n'est
final. L'époque ne se termine jamais, le comité n'est jamais renouvelé, et la mise à
l'écart automatique d'un membre silencieux ne joue pas non plus, puisqu'elle compte des
blocs. **La chaîne s'arrête et ne repart pas toute seule** (white paper, chapitres 4 et 10).

Avec 4 validateurs de 10 voix chacun, cela arrive dès que **2 validateurs** sont perdus.

## Le principe

Les opérateurs des nœuds décident, hors de la chaîne, quels membres sont perdus. Ils
publient une version du code qui les inscrit dans `regam/upgrades.py` (`RECOVERIES`), avec
la hauteur du premier bloc qui n'a pas pu être finalisé. Quand un nœud qui fait tourner
cette version arrive au bloc précédent, il **met ces membres à l'écart** :

- exactement comme un membre qui ne vote plus : **aucune amende, dépôt intact** ;
- pour un nombre d'époques fixé par les opérateurs (720 = environ 30 jours) ;
- au même bloc pour tous les nœuds : ils gardent tous le même état ;
- jamais tout le comité : une liste qui écarterait tout le monde n'est pas appliquée.

Les membres restants votent alors ce bloc et les suivants : la chaîne repart. Un nœud qui
ne fait pas tourner la version reste arrêté à cette hauteur. Un membre écarté peut revenir
à la fin de sa mise à l'écart, avec un ticket de minage, comme n'importe quel candidat.

La liste est **vide** sur tous les réseaux : rien n'a jamais été bloqué.

## La procédure

**1. Constater.** La hauteur ne monte plus (`regam status`, l'explorateur). Avant tout,
**essayer de faire revenir les validateurs** : redémarrer leur serveur, leur service, vérifier
leur réseau et leur horloge. La relance n'est faite que si leur perte est **définitive**.

**2. Préparer l'entrée** sur un validateur restant :

```
regam relance-preparer --absents "RG… RG…"
```

La commande ne change rien : elle affiche la hauteur bloquée, le comité, et l'entrée exacte
à ajouter dans `regam/upgrades.py` (adresses, hauteur, durée de mise à l'écart). Elle prévient
si les absents ont moins d'un tiers des voix : dans ce cas, la chaîne ne devrait pas être
bloquée par eux, et il faut chercher une autre panne.

**3. Publier la version.** L'entrée est ajoutée dans `RECOVERIES`, relue, fusionnée dans
`main`, et tous les opérateurs en sont informés.

**4. Mettre à jour chaque validateur restant**, un par un :

```
cd /opt/regam && git pull --ff-only origin main && bash deploy/validator.sh
```

La chaîne repart dès que les validateurs restants qui ont plus des deux tiers des voix
restantes font tourner la version.

## Ce qui est vérifié

`tests/test_relance.py` : deux validateurs sur quatre disparaissent, la chaîne s'arrête ;
avec la relance, les deux autres finalisent de nouveau des blocs, les dépôts des absents sont
intacts, un nœud qui relit la chaîne avec la même version retrouve le même état, et un nœud
sans la version refuse le bloc voté par la moitié du comité. Essayé aussi sur un vrai réseau
de 4 nœuds : arrêt de 2 nœuds, chaîne bloquée au bloc 3, relance, la chaîne reprend.

## Pourquoi pas automatique

Une chaîne qui changerait son comité toute seule sans bloc final pourrait se diviser en deux :
deux moitiés du réseau coupées l'une de l'autre se relanceraient chacune de leur côté. La
décision humaine, publiée dans le code, garantit une seule chaîne. C'est la pratique des
réseaux du même type (Cosmos, par exemple, relance une chaîne arrêtée par une mise à jour
coordonnée des validateurs).
