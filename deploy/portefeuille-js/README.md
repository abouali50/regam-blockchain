# Bibliothèque cryptographique du portefeuille

Le portefeuille (page `/portefeuille` d'un nœud) signe dans le navigateur avec
ML-DSA-65, hache avec BLAKE2b et résout le puzzle de minage avec scrypt, comme la chaîne. Il embarque `regam/vendor/regam_pq.js`,
fait à partir de bibliothèques auditées et sous licence MIT (Paul Miller) :

```bash
npm install @noble/post-quantum@0.7.1 @noble/hashes@2.5.0 esbuild
npx esbuild entry.mjs --bundle --minify --format=iife --global-name=RegamPQ \
    --target=es2020 --outfile=regam_pq.js
```

puis l'en-tête de licence est remis en tête du fichier. Le test `tests/test_portefeuille.py`
vérifie qu'une clé et une signature faites par ce fichier sont acceptées par la chaîne.

Auteur : Aziz Mernissi
