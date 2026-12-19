# Les contrats sur le mainnet — version 0.9.3.2

Auteur : Aziz Mernissi

## Ce que change la 0.9.3.2

La 0.9.3.2 est la 0.9.3.1 installée sur le mainnet (révision R6, commit `0a781a1`),
plus trois hauteurs, et rien d'autre :

| Règle | Ce qu'elle ouvre | Bloc sur le mainnet |
|---|---|---|
| CONTRACTS | la RSVM : déployer et appeler un contrat | 1 247 401 |
| CONTRACT_RECEIPTS | la racine des reçus des contrats dans l'en-tête de chaque bloc | 1 247 401 |
| CALL_TOKENS | des jetons natifs joints à un appel de contrat | 1 247 401 |

Le bloc 1 247 401 ouvre l'époque 693. Au rythme mesuré le 16 décembre 2026
(2,14 s par bloc), il tombe vers le 5 janvier 2027. Les trois règles démarrent
ensemble, dans `regam/upgrades.py` et `rust/regam-core/src/rules.rs`.

Le code des contrats est déjà dans la 0.9.3.1 : seules les hauteurs changent.
Avant le bloc 1 247 401, la chaîne se comporte exactement comme avec la 0.9.3.1.
La preuve post-quantique de l'identité des nœuds (0.9.4, 0.9.5) n'en fait pas partie.

## Ce qui doit être fait avant le bloc

1. Relecture indépendante de la RSVM pour le mainnet (les relectures du
   12 décembre visaient sa fusion et le testnet).
2. Rejeu d'une copie du mainnet avec ce commit (`deploy/verifier-rejeu.sh`) :
   mêmes racines à chaque bloc qu'avec la 0.9.3.1.
3. Essai de la bascule sur un réseau d'essai : une chaîne qui démarre sans
   contrats et les active en cours de route, avec les mineurs et le portefeuille.
4. Accord d'Aziz Mernissi, puis les cinq validateurs et la passerelle publique mis
   à jour un par un avec `deploy/mise-a-jour.sh`, bien avant le bloc. Un nœud
   resté en 0.9.3.1 quitte la chaîne à ce bloc.

## Ce qu'il faut savoir

Une fois les contrats actifs, on ne revient pas en arrière sans arrêter et
relancer la chaîne. Un contrat mal écrit peut faire perdre de vrais RGC à ceux qui
l'utilisent : la RSVM garantit les règles d'exécution, pas la justesse d'un contrat.
Les prix du gas restent ceux du barème n° 1 (barème n° 2 avec CALL_TOKENS).
