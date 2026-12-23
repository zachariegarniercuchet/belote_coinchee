# Solveur double-dummy

Sources C reprises du dépôt `formalisme_coinche` (`src/csolver/dd.c` et
`ddlib.c`), avec le support des contrats Sans Atout (mode 4) et Tout Atout
(mode 5). Le mode `tricks_only` (capot) maximise le nombre de plis au lieu des
points de cartes ; le dix de der reste inclus dans le décompte normal et la
belote est toujours exclue.

La bibliothèque partagée est chargée par `ctypes` (`solver.py`). Elle doit être
compilée pour la plateforme du serveur :

```powershell
# Windows (développement local, DLL versionnée dans ce dossier)
python -m ziglang cc -O3 -shared -o belote/dd/libcoinche_dd.dll belote/dd/ddlib.c
```

```bash
# Linux (Render, via le buildCommand de render.yaml, fichier ignoré par Git)
python -m ziglang cc -O3 -shared -fPIC -o belote/dd/libcoinche_dd.so belote/dd/ddlib.c
```

Le chemin de la bibliothèque peut être surchargé par `BELOTE_DDLIB` (ou
`COINCHE_DDLIB`). Le solveur n'a pas besoin de NumPy. En cas d'absence de la
bibliothèque, le mode entraînement reste jouable mais le bouton d'indice signale
que l'aide est indisponible.
