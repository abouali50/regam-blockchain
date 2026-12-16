# Le pool des mineurs partagé selon le dépôt

Auteur : Aziz Mernissi · 15 décembre 2026 · règle `DEPOSIT_SHARES` (`regam/upgrades.py`)

**État : programmée sur le mainnet au bloc 682 201**, premier bloc de l'époque 379, le
mardi 22 décembre 2026 vers 12 h 40 UTC au rythme de la chaîne (2,14 s par bloc, mesuré le
16 décembre ; l'heure réelle peut varier d'une heure). Décision d'Aziz Mernissi du
16 décembre 2026. Le premier pool partagé selon le dépôt est celui de l'époque 378, payé à
ce bloc. Avant ce bloc, chaque ticket garde sa part égale.

## Ce qui a été constaté

Le 15 décembre 2026, sur le mainnet, un mineur a créé cinq portefeuilles sur le même
ordinateur, avec 1 000 RGC en dépôt dans chacun. Il a touché cinq parts du pool à chaque
heure, là où un mineur honnête en touche une.

Ce n'est pas une faute du programme : la règle d'aujourd'hui donne **une part égale à
chaque ticket**, et un ticket par adresse. La chaîne ne voit que des adresses. Elle ne
voit ni la personne, ni l'ordinateur, ni l'adresse IP. Le livre blanc le dit au chapitre
10 : le puzzle léger seul ne protège pas des fausses identités, cela repose sur le dépôt.

Aucune pièce n'est créée en trop. Le pool d'une heure est le même, quel que soit le
nombre de tickets : celui qui multiplie les portefeuilles prend la part des autres.

## Pourquoi pas un blocage par adresse IP

- La chaîne ne connaît pas les adresses IP. Seule une passerelle les voit, et un mineur
  peut passer par un autre nœud ou par un VPN.
- Deux personnes honnêtes sous le même toit ont la même adresse IP : elles seraient
  bloquées à tort.

## La règle

À la fin d'une époque, chaque ticket compte **une part par tranche entière de dépôt
minimum (1 000 RGC) encore bloquée** chez son auteur.

- Cinq adresses de 1 000 RGC gagnent exactement ce que gagne une adresse de 5 000 RGC.
  Diviser son dépôt ne rapporte plus rien, à personne.
- **Aucun plafond par adresse**, exprès : un plafond est justement ce qu'on contourne en
  divisant. (Les voix du comité, elles, restent plafonnées à 100 par adresse.)
- Le dépôt compté est celui qui est **bloqué au moment où l'époque est payée**, au premier
  bloc de l'époque suivante. Un dépôt augmenté après le ticket compte en entier. Un dépôt
  dont le retrait est demandé ne compte plus, même s'il n'est pas encore rendu.
- Un ticket dont l'auteur n'a plus le dépôt minimum à ce moment-là n'a aucune part.
- Ce que la division laisse reste dans le pool pour l'époque suivante, comme avant.

Ce qui ne change pas : il faut toujours le dépôt minimum, le puzzle et les frais pour
envoyer un ticket ; il y a toujours un ticket par adresse et par époque ; le pool reçoit
toujours la moitié de la récompense de chaque bloc ; les candidats au comité et le tirage
ne changent pas.

### Un exemple

Le pool d'une heure sur le mainnet : 1 800 blocs × 4,7565 RGC, soit environ 8 561 RGC.
Trois mineurs envoient leurs tickets dans l'heure :

| Mineur | Dépôt en tout | Parts égales (aujourd'hui) | Selon le dépôt |
| --- | --- | --- | --- |
| Alice, 1 adresse | 1 000 RGC | 1 part sur 7 : environ 1 223 RGC | 1 part sur 11 : environ 778 RGC |
| Brahim, 5 adresses de 1 000 RGC | 5 000 RGC | 5 parts sur 7 : environ 6 115 RGC | 5 parts sur 11 : environ 3 892 RGC |
| Chama, 1 adresse de 5 000 RGC | 5 000 RGC | 1 part sur 7 : environ 1 223 RGC | 5 parts sur 11 : environ 3 892 RGC |

Avec les parts égales, Brahim gagne cinq fois plus que Chama pour le même dépôt. Selon le
dépôt, ils gagnent la même chose.

## Ce que cette règle ne fait pas

- **Elle n'interdit pas plusieurs portefeuilles.** Rien ne peut l'interdire sur une chaîne
  ouverte. Elle les rend inutiles.
- **Celui qui dépose plus gagne plus**, comme sur les chaînes à preuve d'enjeu. Le livre
  blanc promet « une part égale du pool pour chaque ticket » (chapitre 4) : cette phrase
  est à corriger le jour où un bloc est choisi pour le mainnet.
- Les deux autres voies ont été écartées le 15 décembre 2026. Une liste de personnes
  vérifiées interdirait vraiment, mais il faudrait une autorité qui tienne la liste. Un
  dépôt minimum plus élevé freinerait sans rien interdire.

## Sur le mainnet

**Bloc 682 201.** Il est écrit dans `regam/upgrades.py` et dans
`rust/regam-core/src/rules.rs`, après le passage au minage version 2 (bloc 523 801,
vendredi 18 décembre) : une seule règle change à la fois.

**La version à installer : 0.9.3.1.** Les validateurs tournent aujourd'hui avec la 0.9.3.
La branche principale porte aussi la preuve post-quantique de l'identité des nœuds
(0.9.4, 0.9.5), qui n'est pas qualifiée pour le mainnet. La 0.9.3.1 est donc la 0.9.3,
plus cette règle (déjà dans le code, fusionnée le 15 décembre) et son bloc, et rien
d'autre : branche `mainnet/0.9.3.1`, partie du commit `997a32de`, la dernière version
sans la preuve post-quantique. La branche principale porte le même bloc : une version
qui en sortira plus tard suivra la même chaîne.

Avant le bloc, dans cet ordre :

1. une relecture indépendante de la version 0.9.3.1 ;
2. vérifier cette version sur une copie du mainnet (`deploy/verifier-rejeu.sh`) : tous les
   blocs déjà écrits doivent se relire à l'identique, puisque la règle ne joue qu'à partir
   du bloc 682 201 ;
3. après le passage au minage version 2 du vendredi 18 décembre, mettre à jour les cinq
   validateurs et la passerelle, un serveur à la fois (`docs/MISE-A-JOUR.md`), avec le
   commit de la 0.9.3.1. Au moins quatre validateurs sur cinq doivent l'avoir avant le
   bloc : un validateur resté en 0.9.3 paierait le pool par ticket et quitterait la
   chaîne à ce bloc.

Les mineurs n'ont rien à télécharger : le ticket ne change pas. La page du portefeuille
lit la règle dans `/status` et dit d'elle-même, à partir du bloc, que le pool est partagé
selon le dépôt.

## Sur un réseau d'essai

Un réseau qui n'est pas listé dans `upgrades.py` applique toutes les règles depuis son
premier bloc. Un réseau d'essai **déjà en marche** ne peut donc pas prendre cette version
en gardant sa chaîne : ses anciens blocs ont été payés à parts égales. Il faut le recréer
(`RSVM_RESET=1 bash deploy/testnet-rsvm.sh`), comme pour chaque règle ajoutée jusqu'ici.

## Ce qui le prouve

- `tests/test_parts_depot.py` : la division, tranche par tranche ; cinq adresses d'un
  dépôt gagnent ce que gagne une adresse de cinq dépôts ; aucun plafond ; un dépôt en
  cours de retrait ne compte pas ; la bascule à une hauteur sur un réseau en marche ; un
  réseau listé sans la règle (le mainnet d'aujourd'hui) garde ses parts égales.
- Le code Rust (`rust/regam-core/src/exec.rs`) applique la même règle. Les chaînes d'essai
  écrites par Python (`rust/vecteurs_regles.py`) sont rejouées par Rust, bloc par bloc,
  avec la même racine d'état : une chaîne sous la règle depuis le premier bloc, une chaîne
  qui bascule en route, une chaîne aux règles du mainnet d'aujourd'hui.
- Des fautes mises à la main dans les deux programmes (règle jamais appliquée, appliquée
  un bloc trop tard, parts plafonnées, dépôt en cours de retrait compté, tranche entamée
  comptée, reste de la division perdu) sont arrêtées par ces essais.
