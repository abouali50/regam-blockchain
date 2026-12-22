# Miner des REGAM

Auteur : Aziz Mernissi

Le minage REGAM est **léger** : un ordinateur ordinaire suffit, il ne chauffe pas et ne
consomme presque rien. Chaque mineur résout **un** puzzle par heure (une époque) ; résoudre
plus vite ou avec plus de machines ne rapporte pas plus. La moitié de chaque bloc va au pool
des mineurs, partagé entre les tickets de l'heure.

> **Plusieurs portefeuilles ne rapportent rien de plus.** À partir du bloc 682 201 (mardi
> 22 décembre 2026, vers 12 h 40 UTC), le pool est partagé selon le dépôt : une part par
> tranche de 1 000 RGC bloqués. Cinq portefeuilles de 1 000 RGC gagnent ce que gagne un
> seul portefeuille de 5 000 RGC. Avant ce bloc, chaque ticket a une part égale. Rien à
> télécharger : le mineur et le ticket ne changent pas (`docs/PARTS-SELON-DEPOT.md`).

> **Avant le vendredi 18 décembre 2026 : télécharge le mineur de nouveau.** À partir du
> bloc 523 801, le minage passe à la version 2 (`docs/MINAGE-V2.md`). Le mineur téléchargé
> avant le 15 décembre s'arrête à ce bloc. La version 0.9.3 mine avant et après : remplace
> l'ancien fichier par le nouveau, ta clé et ton dépôt ne changent pas. La première ligne
> du mineur affiche sa version. Si tu mines depuis le portefeuille en ligne, il n'y a rien
> à installer : recharge la page une fois, le 17 ou le 18 décembre, avant ce bloc.

## Ce qu'il faut

1. **Un portefeuille** : `https://blockchain.pay212.online/portefeuille`, pour avoir une
   adresse et recevoir des REGAM.
2. **1 000 RGC** pour le dépôt. Ils restent à toi : le dépôt se retire quand tu arrêtes de
   miner (ils reviennent après le délai de retrait).
3. **Le mineur** : le fichier de ton système, à télécharger ici :
   `https://github.com/abouali50/regam-blockchain/releases/latest`
   (`regam-mineur-windows.exe`, `regam-mineur-mac` ou `regam-mineur-linux`), ou la commande
   `regam mineur` si Python est installé.

### Premier lancement sur Mac

Le fichier n'est pas encore signé avec un compte développeur Apple : macOS le bloque et
propose de le mettre à la corbeille (« Move to Trash »). Réponds « Done » (Terminé), puis,
dans le Terminal :

```bash
cd ~/Downloads && xattr -c regam-mineur-mac && chmod +x regam-mineur-mac && ./regam-mineur-mac
```

`xattr -c` retire le blocage de ce fichier seulement, `chmod +x` lui donne le droit de
s'exécuter. Le mineur du 15 décembre 2026 au matin (0.9.2) ne joignait pas le réseau sur
Mac (`CERTIFICATE_VERIFY_FAILED`) : prends la version 0.9.3 ou une suivante.

### Premier lancement sur Linux

```bash
cd ~/Downloads && chmod +x regam-mineur-linux && ./regam-mineur-linux
```

### Premier lancement sur Windows

Si SmartScreen s'affiche : « Informations complémentaires » → « Exécuter quand même ».

## Lancer le mineur

Double-clique sur `regam-mineur` (ou tape `regam mineur`). La première fois il :

1. crée **sa propre clé** sur ton ordinateur (`.regam/mineur.json` dans ton dossier
   personnel) et affiche l'**adresse du mineur** ;
2. attend que des REGAM arrivent sur cette adresse : envoie-lui **1 000 RGC et un peu
   plus** (quelques REGAM pour les frais) depuis ton portefeuille ;
3. te demande s'il peut **bloquer les 1 000 RGC en dépôt** : réponds `o` ;
4. puis, à chaque heure, résout le puzzle (quelques secondes) et envoie son ticket. La part
   du pool arrive à la fin de l'heure sur l'adresse du mineur.

Laisse la fenêtre ouverte : le mineur tourne tant qu'elle l'est. Une coupure d'Internet ne
l'arrête pas, il attend et réessaie.

## Miner depuis un téléphone (iPhone, Android) ou sans rien installer

Le portefeuille en ligne sait miner : `https://blockchain.pay212.online/portefeuille`,
onglet **Miner**. Il marche sur iPhone, Android et tout ordinateur, sans logiciel.

1. Crée ton portefeuille dans la page (ou ouvre-le) et note ta clé sur papier.
2. Reçois **1 000 RGC et un peu plus** sur ton adresse, puis onglet **Dépôt** : bloque 1 000.
3. Onglet **Miner** : appuie sur **Miner le ticket de cette heure**. Le puzzle prend de
   quelques secondes à une minute ; le ticket part tout seul.
4. Reviens une fois par heure, ou coche « Miner tout seul » et laisse la page ouverte :
   sur un ordinateur elle mine alors même cachée ; un téléphone, lui, met en veille une
   page qui n'est plus à l'écran. Le choix est retenu : après ton mot de passe, le minage
   reprend seul.

La part du pool est la même qu'avec le logiciel : un ticket par heure et par identité.

## Sécurité

- **Fais une copie de la clé du mineur** (`.regam/mineur.json`) : sans elle, les REGAM de
  l'adresse du mineur sont perdus. Ne la donne jamais à personne.
- Télécharge le mineur seulement depuis l'adresse officielle donnée par REGAM.
- Personne de l'équipe REGAM ne te demandera jamais ta clé ni ton mot de passe.

## Questions

- **Combien je gagne ?** Le pool de chaque heure (environ 4,76 RGC par bloc de 2 secondes,
  soit près de 8 500 RGC par heure aujourd'hui) divisé par le nombre de tickets de l'heure.
  La récompense est divisée par deux tous les deux ans.
- **Plusieurs ordinateurs ?** Chaque identité a un ticket par heure ; une deuxième identité
  demande un deuxième dépôt de 1 000 RGC.
- **Arrêter ?** Ferme la fenêtre. Pour récupérer le dépôt : onglet « Dépôt » du portefeuille
  (si la clé du mineur y est ouverte) ou `regam unstake`.
