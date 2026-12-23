# Solveur double-dummy

Sources C reprises du dépôt `formalisme_coinche` (`src/csolver/dd.c` et
`ddlib.c`), avec le support des contrats Sans Atout (mode 4) et Tout Atout
(mode 5).

La bibliothèque partagée est chargée par `ctypes` (`solver.py`). Elle doit être
compilée pour la plateforme du serveur :

```powershell
# Windows (développement local)
python -m ziglang cc -O3 -shared -o belote/dd/libcoinche_dd.dll belote/dd/ddlib.c
```

```bash
# Linux (Render, via le buildCommand de render.yaml)
python -m ziglang cc -O3 -shared -fPIC -o belote/dd/libcoinche_dd.so belote/dd/ddlib.c
```

Le solveur n'a pas besoin de NumPy. En cas d'absence de la bibliothèque, le mode
entraînement reste jouable mais le bouton d'indice signale que l'aide est
indisponible.
