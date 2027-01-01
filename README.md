# Belote Coinchée — moteur de jeu

Implémentation en Python des règles officielles de la Belote Coinchée
(4 joueurs, 2 équipes), d'après le document *"Règles officielles de la
belote coinchée"* de la Fédération Française de Belote.

## Gate de publication

Chaque push qui modifie une référence demande une confirmation explicite du
commit dans un terminal interactif. Il peut déclencher un redéploiement Render,
qui redémarre le serveur et perd les parties stockées en mémoire. Entrée vide,
confirmation incorrecte ou commande non interactive : **push refusé**.

Activation locale (déjà faite dans le clone de travail actuel) :

```powershell
git config --local core.hooksPath .githooks
```

Les hooks Git ne s'activent pas automatiquement dans un nouveau clone.
Vérifier les hooks existants avant cette configuration pour conserver leurs
contrôles. Cette gate est un garde-fou local, pas une protection GitHub contre
un contournement volontaire. Ne pas la désactiver ni utiliser `--no-verify`.
Un assistant doit en plus demander un feu vert **juste avant chaque push** ;
une demande antérieure ou une validation du code ne vaut pas accord permanent.

## Ce qui est implémenté

- Distribution complète (mélange, coupe, distribution 3-2-3) — §3
- Enchères complètes : passe, enchère chiffrée (multiples de 10, ≥ 80),
  capot, coinche, surcoinche, avec toutes les règles de validité et de fin
  de tour d'enchères — §4
- Jeu de la carte avec **toutes** les règles d'obligation : fournir la
  couleur, couper si on ne peut pas fournir et que le partenaire n'est pas
  maître, monter (surcouper) si un adversaire a déjà coupé, l'exception du
  « ne pas pisser », et le cas où le partenaire est maître donnant liberté
  totale — §5.2
- Ordre et valeur des cartes à l'atout et hors atout — §6
- Belote / Rebelote (bonus de 20 points) — §7
- Dix de der et capot (bonus de 10 ou 100 points sur le dernier pli) — §9
- Calcul complet du score : contrat réussi/chuté, coinche (×2) et
  surcoinche (×4), transformation en 160/250 points en cas de coinche,
  arrondi à la dizaine la plus proche — §10
- Fin de partie au score cible, avec gestion de l'égalité et du cas
  particulier « belote uniquement » qui prolonge la partie — §10.4

## Ce qui n'est **volontairement pas** implémenté (à la demande du projet)

- Les **annonces** (Carré, Cent, Cinquante, Tierce) — §8. Le code est
  structuré pour qu'on puisse les ajouter facilement plus tard (un module
  `announces.py` viendrait s'insérer entre la distribution et le premier
  pli, et ajouterait ses bonus dans `scoring.compute_donne_score`).
- La variante **Sans Atout / Tout Atout** — §11.

## Simplification assumée

La Belote/Rebelote (§7) est normalement soumise à une annonce verbale au
moment de jouer le Roi puis la Dame d'atout. Pour un jeu numérique de
première version, le bonus est ici attribué **automatiquement** à l'équipe
qui détient les deux cartes en main de départ, sans exiger d'annonce
explicite. Facile à changer plus tard si vous voulez la règle stricte.

L'interface web affiche néanmoins automatiquement **« Belote ! »** puis
**« Rebelote ! »** dans une bulle près du joueur lorsqu'il pose les deux cartes
de sa paire roi–dame d'atout, dans un ordre ou dans l'autre. Ces bulles
accompagnent le jeu ; elles ne changent pas le calcul du bonus de 20 points.

## Structure du code

```
belote/
    cards.py        # Cartes, couleurs, valeurs, distribution
    bidding.py       # Enchères (BiddingState, Contract, BidAction)
    trick.py         # Cartes jouables (legal_cards) + résolution des plis
    claim.py         # Détection du tablage et résolution des plis restants
    scoring.py       # Calcul du score d'une donne
    player.py        # Interface abstraite Player (pour brancher humains ou IA)
    game.py          # Donne (une main) et Game (partie complète)
    bots/            # TOUS les bots : classic.py, spark*.py, registry.py (+ README.md)
    human_cli.py     # Joueur humain piloté au clavier (console)
cli.py               # Point d'entrée pour jouer en console
logo/                # Emblème du 10 de trèfle : originaux + icônes dérivées
tests/
    test_rules.py       # Tests manuels sur les règles délicates et le score
    test_autoplay.py    # Dernière carte jouée automatiquement sur le web
    test_claim.py       # Tablage : ordres légaux, scores, mains non révélées
    test_hand_order.py  # Tri des mains et passage à l'ordre d'atout
    test_lobby.py       # Parcours Socket.IO : sièges, bots, reconnexion
```

## Format JSON d'une partie

Le serveur conserve un export des donnes terminées dans la session de jeu.
L'événement Socket.IO `export_game` prend `{code, game_id}` et répond uniquement
au demandeur par un accusé de réception `{filename, game}` (ou `{error}`). Le
demandeur doit avoir rejoint ce salon. La donne en cours est toujours exclue.

Le document `game` utilise `format: "belote_coinchee.game"` et `schema_version: 1` :

- `game_id`, `started_at`, `exported_at` (dates UTC), `status` (`in_progress` ou
  `finished`), `target_score`, `time_control` (secondes, 0 = illimité),
  `teams`, `cumulative_scores` et `winner_team` décrivent la partie exportée.
- `deals` contient les donnes dans l'ordre, y compris les donnes annulées
  après quatre passes (`cancelled: true`, sans contrat ni résultat).
- Chaque donne conserve son numéro, son donneur, son premier joueur, les
  joueurs au début de la donne (`name`, `team`, `bot_id`, nul pour un humain),
  les quatre `initial_hands`, tout l'historique d'enchères, le contrat avec
  sa coinche/surcoinche, les annonces réelles de belote et le résultat détaillé.
- Les sièges vont de 0 à 3 ; les équipes 0 (A : 0/2) et 1 (B : 1/3).
  Les cartes sont identifiées comme `VALET_PIQUE`. Les modes sont les quatre
  couleurs, `SANS_ATOUT` et `TOUT_ATOUT`. Les clés d'objets JSON sont des chaînes.
- Chaque pli conserve les cartes dans l'ordre de jeu, son gagnant et ses
  points hors bonus. `resolved_by_claim: true` signale une résolution automatique
  après tablage : cet ordre de cartes n'est pas un choix des joueurs.
  `claim.from_trick` indique le premier pli ainsi résolu (numéroté de 1 à 8).
- `result` conserve les points des plis, les bonus, l'atteinte du contrat,
  les scores avant arrondi et les scores finaux. Le cumul exclut la donne en cours.

Ces données restent en mémoire tant que la session du salon existe ; elles ne
sont pas ajoutées à l'historique Supabase. Aucun jeton de connexion ni identifiant
Socket.IO n'est exporté. Un fichier contient les noms affichés à table et les
mains des donnes terminées, pour permettre leur analyse hors de l'application.

## Jouer une partie en console

```bash
python3 cli.py
```

Vous choisissez le nombre de joueurs humains (0 à 4) et le score cible ;
les places manquantes sont comblées par des bots. Les joueurs 0 et 2 sont
en équipe, ainsi que les joueurs 1 et 3.

## Jouer avec l'interface web

Les fichiers de l'interface web sont à la racine du projet : `server.py`,
`extensions.py`, `game_session.py`, `rooms.py`, `serialize.py`, `index.html`,
`app.js` et `style.css`. Le moteur de règles reste dans le dossier `belote/`.

Dans PowerShell, depuis ce dossier :

```powershell
python -m pip install -r requirements.txt
python server.py
```

Ouvrir ensuite `http://localhost:5000` sur l'ordinateur qui lance le serveur.
Pour jouer depuis un téléphone sur le même Wi-Fi, ouvrir l'adresse réseau
affichée par le serveur, par exemple `http://192.168.1.25:5000`.

Pour tester seul, prendre un siège, choisir les bots des sièges restés libres,
puis démarrer la partie : les sièges vides sont toujours complétés par les bots
sélectionnés. Pour jouer à plusieurs, chaque joueur ouvre l'adresse du serveur
et rejoint le même code de salon. Le terminal doit rester ouvert pendant la
partie.

Pour **observer quatre bots**, créer un salon, s'asseoir uniquement à la place
**Plateau (écran partagé)**, laisser les quatre sièges joueurs libres, choisir
les bots dans les sélecteurs du salon, puis démarrer. Le plateau affiche le jeu et attend un clic
sur le récapitulatif entre les donnes ; en cas de tablage, cliquer d'abord sur
**Voir les scores**.

À la fin d'une donne, **Voir les mains et les plis** affiche les quatre mains
initiales autour d'un carré, couleur par couleur et triées selon le contrat.
Le joueur reste en bas. Le sélecteur permet de revoir les donnes terminées
de cette partie, y compris depuis le bilan final ; **Retour aux scores**
ferme cette vue sans continuer la partie. Aucune main inachevée n'est révélée.
Les flèches **← / →** parcourent directement la donne, sans case à
cocher ni curseur : un clic affiche les quatre cartes numérotées dans l'ordre
de jeu, avec une aura dorée autour de la gagnante. Les mains se vident et
les points des équipes s'affichent à gauche et à droite du partenaire
(belotes et dix de der compris). Les fins tablées restent signalées.
Le récapitulatif se défile à la souris ou au doigt ; **Donne suivante**
valide une donne intermédiaire, sans fermeture en touchant sa barre de défilement.

**Exporter la partie (JSON)**, dans ce même récapitulatif et dans le bilan
final, télécharge toutes les donnes terminées de la partie : mains, enchères,
plis, joueurs/bots et scores. Tu peux partager ce fichier pour faire analyser
une partie, sans compte ni connexion Supabase. En cours de partie, le fichier
est partiel et exclut la donne en cours. Télécharge-le avant **Retour au salon** :
la session précédente est alors supprimée. Le fichier peut être lu hors de
l'application ; l'import d'une partie n'est pas proposé à ce stade.

Les enchères proposent aussi **SA (Sans Atout)** et **TA (Tout Atout)**,
avec les valeurs et obligations de la section 11 de `REGLES-DE-LA-BELOTE-COINCHEE.pdf` :
aucune coupe dans les deux modes ; en TA, monter dans la couleur demandée
est obligatoire, même sur le partenaire. En SA : ordre A–10–R–D–V–9–8–7,
as à 19 points, aucune belote. En TA : ordre V–9–A–10–R–D–8–7,
valeurs 13–9–6–5–3–2–0–0, aucune belote. Le groupe joue cette variante
sans belote TA ; le PDF, lui, autorise jusqu'à quatre paires (§11.3, page 7).
Le miroir de Neuro suit cette règle ; ses poids restent ceux appris avec
belotes TA, sans réentraînement.
Les deux modes totalisent 152 points de cartes, puis le dix de der habituel.
Le calcul existant des primes de contrat, coinche et surcoinche est conservé.
Les montants proposés vont jusqu'à 160 en SA/TA et 180 à une couleur,
puis Capot ; coinche et surcoinche restent possibles.
Les autres annonces (tierce, cinquante, cent, carré) restent hors périmètre.
Brooklyn v1 à v4 savent ouvrir et soutenir SA/TA : contrôles et cartes
récupérables, crédits du partenaire dépensés une seule fois.
Ces nouvelles heuristiques restent à calibrer ; les anciens résultats de
benchmark concernent uniquement le jeu antérieur à quatre contrats.

### Mode entraînement

Dans le salon, cocher **Mode entraînement** avant de démarrer la partie. Ces
parties restent hors historique : ni statistiques ni BeloElo, même avec un
compte connecté. Pendant la partie, chaque joueur humain dispose d'un bouton
`?` près de son marqueur (ou dans le panneau téléphone en mode manette) : il
est grisé hors de son tour, se remet à zéro après son coup et révèle au clic,
dans sa seule main, la ou les cartes de valeur double-dummy maximale. L'indice
est précalculé côté serveur et n'est envoyé qu'au joueur dont c'est le tour ;
les autres joueurs, le plateau partagé et les spectateurs ne le reçoivent
jamais. Le solveur C (`belote/dd/`) optimise les points de cartes restants
(dix de der inclus, belote exclue), ou le nombre de plis pour un capot. Les
bibliothèques Windows (`libcoinche_dd.dll`) et Linux (`libcoinche_dd.so`,
compatible glibc 2.17) sont versionnées dans `belote/dd/` ; Render n'a pas
d'étape de compilation à faire (voir `belote/dd/README.md`). Sans bibliothèque,
le bouton signale simplement que l'indice est indisponible.

En mode entraînement, le récapitulatif de chaque donne (y compris le bilan
final) propose aussi **Rejouer la manche** : la dernière donne est annulée
(score et historique de la partie), puis rejouée avec exactement les mêmes
cartes et le même donneur. Le bouton n'apparaît que pour les joueurs humains
et n'existe pas hors mode entraînement.

Après le ramassage de chacun des plis 3 à 7, chaque joueur humain répond à un
petit QCM privé qui met la partie en pause sans décompte de temps : comptage
des atouts ou d'une couleur, points des plis déjà joués (±10 au pli 3, ±5 aux
plis 4–5, exacts aux plis 6–7), meilleure carte restante (atout ou couleur
demandée) et déductions certaines sur le détenteur d'une carte ou du dernier
atout à partir des vides publics. Une seule question est posée par défaut ;
une seconde n'est ajoutée que si elle prolonge directement la première (même
atout, même couleur ou mêmes points). Les questions incertaines « À ton avis »
sont mises de côté pour l'instant. Le bouton **Passer** passe la question sans
afficher de correction. Les énoncés ne dépendent que des faits publics (plis
joués, belotes annoncées) ; la bonne réponse, l'explication et le bilan cumulé
ne sont jamais révélés pendant le jeu. Ils restent dans l'état privé du siège,
jamais dans l'état public, le plateau ou les spectateurs, et le bilan n'est
consultable qu'à la fin de la partie avec **Bilan du quiz** (bouton de fermeture
ou Échap). Rejouer une manche retire aussi ses questions du bilan. Reprise de
la partie une fois tous les humains revenus au jeu.

Si l'environnement `.venv` a déjà été préparé, double-cliquer sur
**`start-server.cmd`**, ou lancer cette commande PowerShell depuis la racine :

```powershell
.\start-server.cmd
```

Ouvrir `http://localhost:5000` sur ce PC, ou l'adresse Wi-Fi affichée dans le
terminal depuis l'iPhone connecté au même réseau. Arrêter le serveur avec
`Ctrl+C`. Cette version locale utilise directement les fichiers de la racine,
sans déploiement Render ni copie GitHub Pages.
Le lanceur fonctionne sans assistant et ne télécharge rien. Il utilise le
dossier du script, même si on le lance depuis un autre répertoire. La première
installation des dépendances nécessite Internet ; les comptes et certaines
ressources web peuvent aussi nécessiter une connexion pour jouer.

### Comptes optionnels

On peut jouer **en invité, sans compte**, comme avant : c'est le comportement
par défaut et il ne dépend de rien. Si les variables `SUPABASE_URL` et
`SUPABASE_ANON_KEY` sont renseignées (Render ou PowerShell local), les boutons
**Se connecter** et **Créer un compte** apparaissent en haut à droite :
inscription email + mot de passe, mot de passe oublié et prénom mémorisé.
Après connexion, le tableau de bord affiche les statistiques principales, les
5 dernières parties cliquables et un bouton **Voir tout l'historique** ; cet
écran dédié liste toutes les parties et permet de rouvrir chaque donne
(enchères, mains, 8 plis). **Profil** n'affiche plus que les statistiques
détaillées, consultables depuis n'importe quel appareil. Voir
[SUPABASE.md](SUPABASE.md) pour la mise en route (une requête SQL et deux
variables d'environnement) et le détail de ce qui est enregistré. Ajouter une
connexion Google plus tard est également décrit dans ce document.

Le jeu table automatiquement entre deux plis dans deux situations certaines :
une main ne contient plus que des atouts et personne d'autre n'a d'atout,
ou il n'y a plus d'atouts et toutes les cartes du joueur qui entame sont
maîtresses dans leur couleur. Les cartes restantes des quatre joueurs sont
alors révélées côte à côte auprès de leurs noms, et les plis restants sont
attribués avec le dix de der et le capot éventuel. **Voir les scores** permet
ensuite d'ouvrir le récapitulatif. Si un appareil occupe le siège plateau,
c'est sur cet appareil que les mains sont révélées.

Le dernier pli se joue automatiquement avec les quatre cartes d'un coup, sans annonce de
tablage : il faut au moins deux cartes restantes par joueur pour tabler.
Il reste visible une seconde de plus que les autres plis avant d'être ramassé.
Le récapitulatif de la dernière donne reste affiché jusqu'à validation,
avant l'annonce du vainqueur de la partie.

Les mains sont triées de la carte la plus forte à la plus faible. Une fois les
enchères terminées, les atouts passent dans l'ordre Valet, 9, As, 10, Roi,
Dame, 8, 7, avec une courte animation. Les groupes de couleurs alternent
rouge/noir autant que possible : pique, cœur, trèfle, carreau à quatre
couleurs, ou un sandwich de teintes à trois couleurs. Lorsqu'il ne reste plus
que deux couleurs, elles conservent leur ordre à l'écran.
Chaque joueur voit la table depuis sa place, avec son nom en bas et son
partenaire en face, quel que soit le siège choisi dans le salon.

Pour enchérir, choisir la couleur au-dessus du montant puis utiliser **− / +** :
80, 90… 160, 170, 180, puis **Capot**, selon les enchères encore autorisées.
Le montant reste affiché seul pour garder le panneau compact.

## Identité visuelle

Le logo de la plateforme est l'emblème monolinéaire du 10 de trèfle, rangé
dans `logo/` avec les autres variantes proposées. Il apparaît dans l'onglet du
navigateur et, sur iPhone/iPad, comme icône **« Sur l'écran d'accueil »**.

Les icônes utilisées par le navigateur sont générées à partir de l'emblème
officiel, recolorées aux couleurs du site (fond `#0a1420`, tracé `#d9a441`) :

| Fichier | Usage |
| --- | --- |
| `logo/favicon-32x32.png`, `logo/favicon-16x16.png` | Onglet du navigateur |
| `logo/apple-touch-icon.png` (180 × 180) | Écran d'accueil iOS |
| `logo/monoline-10-club.png` | Source d'origine (1254 × 1254), logo officiel |

Ces trois icônes dérivées sont dupliquées dans `frontend-github-pages/logo/`
pour la copie statique, et publiques côté Flask via la liste blanche
`ALLOWED_STATIC_FILES` dans `server.py`. Les originales ne sont pas servies.

Note : `apple-touch-icon` alimente l'icône du raccourci « Sur l'écran
d'accueil ». Un widget iOS véritablement natif demande une application, il
n'est pas accessible depuis un site web.

## Lancer les tests

```bash
python3 tests/test_rules.py
```

## Utiliser le moteur directement (pour vos futurs algorithmes)

```python
from belote import Game
from belote.bots import create_bot

players = {seat: create_bot("spark_v1" if seat % 2 == 0 else "spark_v3", seat)
           for seat in range(4)}
game = Game(players, target_score=1000)
winner_team = game.play_until_end()
print(game.cumulative_scores)
```

Tous les bots sont centralisés dans le package `belote/bots/`
(`BOT_REGISTRY`, `list_bots()`, `create_bot(bot_id, seat, name)`) : c'est la
seule chose à toucher pour brancher un nouveau bot — voir
`belote/bots/README.md`. Le catalogue actif regroupe de Belote, Brooklyn et
Neuro ; West (`random`) et Bohème (`heuristic`) sont archivés dans
`ARCHIVED_BOTS`, hors sélecteur et hors API. Sur le web, chaque siège vide du
lobby propose un sélecteur de bot (catalogue exposé sur `GET /api/bots`), et
la CLI propose aussi le choix du bot.

Pour brancher un algorithme, il suffit d'implémenter la classe abstraite
`belote.player.Player` :

```python
from belote.player import Player

class MonBot(Player):
    def choose_bid(self, hand, bidding_state, legal_actions):
        ...  # doit retourner une action parmi legal_actions

    def choose_card(self, hand, trick_state, legal_cards):
        ...  # doit retourner une carte parmi legal_cards
```

`bidding_state` et `trick_state` exposent tout l'état nécessaire (main des
autres joueurs non incluse, bien sûr) pour construire un algorithme de
décision : historique des enchères, plis déjà joués, atout, etc.

Chaque `DonneLog` (retourné par `Game.play_one_donne()`) contient
l'historique complet d'une main (mains initiales, enchères, plis, score)
si vous voulez générer des données d'entraînement.

## Prochaines étapes envisagées (hors périmètre de cette livraison)

- Algorithmes de jeu plus avancés (règles expertes, recherche, apprentissage).

Ce qui figure autrefois dans cette section est en place : les salons
rejoignables par code ou QR code, l'interface web multi-joueurs, les bots
choisis dans le lobby et le mode plateau partagé. Voir
[DEPLOY.md](DEPLOY.md) pour le déploiement (Render + GitHub Pages).
