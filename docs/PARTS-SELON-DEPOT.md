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
  blanc le dit (chapitre 4) depuis le choix du bloc du mainnet.
- Les deux autres voies ont été écartées le 15 décembre 2026. Une liste de personnes
  vérifiées interdirait vraiment, mais il faudrait une autorité qui tienne la liste. Un
  dépôt minimum plus élevé freinerait sans rien interdire.

## Ce que cela change pour les validateurs

Les validateurs minent eux aussi un ticket par époque, avec leur dépôt de validateur. Sur
le mainnet, en décembre 2026, chacun des cinq a 10 000 RGC en dépôt : selon le dépôt, chacun
compte pour 10 parts. Avec les huit autres tickets d'une heure ordinaire, à 1 000 RGC
chacun (un exemple, les dépôts réels varient) :

| | Parts égales (avant le bloc 682 201) | Selon le dépôt (à partir du bloc) |
| --- | --- | --- |
| Les cinq validateurs, du pool des mineurs | 5 parts sur 13 : 38,46 % | 50 parts sur 58 : 86,21 % |
| Les huit autres mineurs, du pool des mineurs | 8 parts sur 13 : 61,54 % | 8 parts sur 58 : 13,79 % |
| Un mineur à 1 000 RGC, par heure (pool d'environ 8 560 RGC) | environ 660 RGC | environ 150 RGC |

La moitié de la récompense de chaque bloc va déjà à son proposeur, un validateur. Dans cet
exemple, les cinq validateurs reçoivent donc ensemble environ 93 % de l'émission des blocs
(hors frais), contre environ 69 % avec les parts égales.

**Conséquence connue et acceptée** par Aziz Mernissi le 16 décembre 2026, au moment de
choisir le bloc, puis confirmée par la relecture indépendante du 17 décembre : la règle
reste telle quelle. Elle change si les dépôts changent : un mineur qui dépose plus reçoit
plus, un validateur qui retire une partie de son dépôt reçoit moins.

## Les comptes sanctionnés

Un double vote prouvé confisque le dépôt et marque l'identité (`jailed`). Avec
`slash_bps` à 10 000, valeur par défaut du programme, tout le dépôt, bloqué ou en cours de
retrait, est détruit. Ce que fait le code aujourd'hui :

- **elle ne peut plus miner** : la chaîne refuse tout nouveau ticket de cette identité,
  même si elle dépose de nouveau ;
- **elle peut déposer de nouveau** : la chaîne ne refuse pas une transaction de dépôt
  (`STAKE`) d'une identité sanctionnée ;
- **un ticket envoyé avant la sanction**, dans la même époque, reste enregistré. Il ne
  reçoit rien si l'identité n'a plus de dépôt quand l'époque est payée. **Mais si elle
  dépose de nouveau avant le bloc qui paie l'époque, ce ticket est payé selon ce nouveau
  dépôt**, comme celui de n'importe qui (une part par tranche de 1 000 RGC). Un dépôt
  placé **dans** le bloc qui paie l'époque arrive trop tard pour elle : l'époque est
  close avant les transactions de ce bloc. Avec les parts égales (avant le bloc 682 201),
  ce ticket recevait une part comme les autres ;
- sur un réseau qui ne confisquerait qu'une partie du dépôt (un `slash_bps` plus petit),
  le dépôt restant compterait, comme pour tout le monde.

Aucune règle n'a été changée sur ce point (relectures du 17 décembre). Ces comportements
sont écrits et vérifiés par `tests/test_parts_depot.py`, dont
`test_a_barred_identity_that_deposits_again_is_paid_on_its_earlier_ticket` (un pool de
900 RGC et des dépôts de 1, 2 et 5 tranches : sans nouveau dépôt, 300, 600 et 0 RGC ; avec
un nouveau dépôt de 3 tranches, 150, 300 et 450 RGC) et
`test_at_the_epoch_boundary_a_new_deposit_counts_only_before_the_payment_block` (cinq
validateurs en mémoire, de vrais tickets, la preuve de double vote dans un bloc, le dépôt
avant le bloc de paiement ou dedans).

**Ce comportement est celui qui est proposé à l'installation.** Aziz Mernissi l'accepte ou
non ; aucune décision économique supplémentaire n'est prise sans lui.

**Option non appliquée, à décider séparément par Aziz Mernissi** : exclure du paiement
les tickets des comptes sanctionnés (`jailed`), même avec un nouveau dépôt. Ce serait une
règle de consensus supplémentaire : tous les validateurs devraient l'appliquer au même
bloc, avec sa propre hauteur d'activation, sa propre relecture et son propre rejeu.

**À vérifier avant l'installation : `slash_bps` dans la genèse officielle du mainnet.**
La valeur de 10 000 est celle du programme ; la genèse du mainnet porte ses propres
paramètres. Pour lier la valeur au fichier, l'empreinte de la genèse et `slash_bps` sont
calculés **à partir du même objet**, celui que le nœud construit au démarrage, sur une
copie du fichier, hors ligne, sans rien changer :

```
python3 deploy/lire-genese.py <copie de /var/lib/regam-validator/genesis.json>
```

Il doit afficher l'empreinte `0568fed9d5d2378f056064cd9a5ba1a59536f775bf0b273016557c9d8ff16bcd`,
la valeur de `slash_bps`, et si elle est écrite dans le fichier ou prise du programme.

## Sur le mainnet

**Bloc 682 201.** Il est écrit dans `regam/upgrades.py` et dans
`rust/regam-core/src/rules.rs`, après le passage au minage version 2 (bloc 523 801,
vendredi 18 décembre) : une seule règle change à la fois.

**La version à installer : 0.9.3.1.** Les validateurs tournent aujourd'hui avec la 0.9.3.
La branche principale porte aussi la preuve post-quantique de l'identité des nœuds
(0.9.4, 0.9.5), qui n'est pas qualifiée pour le mainnet. La 0.9.3.1 est donc la 0.9.3,
plus cette règle (déjà dans le code, fusionnée le 15 décembre) et son bloc, et rien
d'autre : partie du commit `997a32de`, la dernière version sans la preuve post-quantique.
Le candidat en relecture est sur la branche `mainnet/0.9.3.1-r4` (quatrième révision, le
17 décembre : scripts de mise à jour corrigés ; les règles et le bloc n'ont pas changé
depuis la branche `mainnet/0.9.3.1`). La branche principale porte le même bloc : une version
qui en sortira plus tard suivra la même chaîne.

Avant le bloc, dans cet ordre :

1. une relecture indépendante de la version 0.9.3.1 et de ses scripts de mise à jour ;
2. vérifier cette version sur une copie du mainnet (`deploy/verifier-rejeu.sh`) : tous les
   blocs déjà écrits doivent se relire à l'identique, puisque la règle ne joue qu'à partir
   du bloc 682 201 ;
3. lire `slash_bps` dans la genèse officielle du mainnet, avec `deploy/lire-genese.py`
   sur une copie du fichier (partie « Les comptes sanctionnés ») ;
4. après le passage au minage version 2 du vendredi 18 décembre, mettre à jour les cinq
   validateurs et la passerelle, un serveur à la fois (`docs/MISE-A-JOUR.md`), avec le
   commit de la 0.9.3.1. Au moins quatre validateurs sur cinq doivent l'avoir avant le
   bloc : un validateur resté en 0.9.3 paierait le pool par ticket et quitterait la
   chaîne à ce bloc.

Les mineurs n'ont rien à télécharger : le ticket ne change pas.

**Ce que disent le nœud et la page du portefeuille.** `/status` répond pour le **bloc
suivant** : `deposit_shares` vaut `false` jusqu'à la hauteur 682 199, `true` à partir de la
hauteur 682 200 (le bloc suivant, 682 201, applique la règle). Tant que la règle n'est pas
en vigueur, `deposit_shares_from` donne le bloc où elle le sera (682 201) ; ensuite,
`null`. La vue « Miner » du portefeuille relit `/status` chaque minute tant qu'elle est
ouverte : avant le bloc, elle annonce que le pool de l'époque 378, payé à ce bloc, sera le
premier partagé selon le dépôt ; après, elle dit la règle en vigueur ; si le réseau ne
répond pas, elle ne dit aucune règle.

## Sur un réseau d'essai

Un réseau qui n'est pas listé dans `upgrades.py` applique toutes les règles depuis son
premier bloc. Un réseau d'essai **déjà en marche** ne peut donc pas prendre cette version
en gardant sa chaîne : ses anciens blocs ont été payés à parts égales. Il faut le recréer
(`RSVM_RESET=1 bash deploy/testnet-rsvm.sh`), comme pour chaque règle ajoutée jusqu'ici.

## Ce qui le prouve

- `tests/test_parts_depot.py` : la division, tranche par tranche ; cinq adresses d'un
  dépôt gagnent ce que gagne une adresse de cinq dépôts ; aucun plafond ; un dépôt en
  cours de retrait ne compte pas ; la bascule à une hauteur sur un réseau en marche ; un
  réseau listé sans la règle garde ses parts égales ; le bloc du mainnet ; ce que dit
  `/status` autour de la hauteur ; les comptes sanctionnés, avec et sans nouveau dépôt.
- `tests/test_concordance_regles.py` : la table du mainnet de `regam/upgrades.py` et celle
  de `rust/regam-core/src/rules.rs` disent la même chose (règles, hauteurs, numéro du
  réseau, frais de création), lue directement dans le fichier Rust.
- `tests/test_portefeuille.py` : une vue « Miner » ouverte avant la bascule, puis après,
  puis sans réseau, dans un vrai navigateur.
- Le code Rust (`rust/regam-core/src/exec.rs`) applique la même règle. Les chaînes d'essai
  écrites par Python (`rust/vecteurs_regles.py`) sont rejouées par Rust, bloc par bloc,
  avec la même racine d'état : une chaîne sous la règle depuis le premier bloc, une chaîne
  qui bascule en route, une chaîne aux règles du mainnet d'aujourd'hui.
- Des fautes mises à la main dans les deux programmes (règle jamais appliquée, appliquée
  un bloc trop tard, parts plafonnées, dépôt en cours de retrait compté, tranche entamée
  comptée, reste de la division perdu) sont arrêtées par ces essais.
