# Solveur double-dummy

Sources C reprises du dépôt `formalisme_coinche` (`src/csolver/dd.c` et
`ddlib.c`), avec le support des contrats Sans Atout (mode 4) et Tout Atout
(mode 5). Le mode `tricks_only` (capot) maximise le nombre de plis au lieu des
points de cartes ; le dix de der reste inclus dans le décompte normal et la
belote est toujours exclue.

La bibliothèque partagée est chargée par `ctypes` (`solver.py`). Les deux
binaires utilisés en production sont versionnés dans ce dossier : la DLL
Windows (`libcoinche_dd.dll`) et la bibliothèque Linux
(`libcoinche_dd.so`, cross-compilée pour `x86_64-linux-gnu.2.17`, donc
compatible avec Render sans étape de compilation).

Pour les reconstruire après une modification de `dd.c` ou `ddlib.c` :

```powershell
# Windows (développement local)
python -m ziglang cc -O3 -shared -o belote/dd/libcoinche_dd.dll belote/dd/ddlib.c

# Linux depuis Windows (binaire versionné, compatible glibc 2.17+)
python -m ziglang cc -target x86_64-linux-gnu.2.17 -O3 -shared -fPIC -o belote/dd/libcoinche_dd.so belote/dd/ddlib.c
```

```bash
# Linux natif
python -m ziglang cc -O3 -shared -fPIC -o belote/dd/libcoinche_dd.so belote/dd/ddlib.c
```

Le chemin de la bibliothèque peut être surchargé par `BELOTE_DDLIB` (ou
`COINCHE_DDLIB`). Le solveur n'a pas besoin de NumPy. En cas d'absence de la
bibliothèque, le mode entraînement reste jouable mais le bouton d'indice signale
que l'aide est indisponible et le serveur journalise l'erreur.
