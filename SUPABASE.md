# Comptes optionnels (Supabase)

L'application se joue **sans aucun compte** : c'est le mode par défaut, il ne
change jamais par rapport à aujourd'hui. Un joueur qui le souhaite peut
cependant se connecter ou créer un compte (email + mot de passe) pour que ses
parties terminées soient conservées et retrouvées depuis n'importe quel
appareil.

- **Invité** : il ouvre l'app, entre son prénom, joue. Chaque partie terminée
  est enregistrée sous un id anonyme (`anon_<uuid>`, gardé dans le navigateur),
  en écriture seule : personne ne peut relire ces lignes. S'il se connecte plus
  tard sur le même appareil, ces parties sont rattachées à son compte. Si
  Supabase est en panne, le jeu continue normalement.
- **Connecté** : boutons **Se connecter** / **Créer un compte** en haut à
  droite de l'accueil, puis **Profil** et **Déconnexion**. Le prénom est
  pré-rempli ; les statistiques principales et les 5 dernières parties
  apparaissent sur l'accueil, avec un bouton vers l'écran **Historique**.
  La fiche **Profil** ne contient plus que les statistiques détaillées ;
  l'historique complet est consultable sur son écran dédié.

Fichiers concernés : `auth.js` (identique dans les deux frontends),
`index.html`, `style.css`, `app.js`, `server.py`, `rooms.py`, `game_session.py`,
`belote/beloelo.py`, `belote/bots/registry.py`, `supabase/setup.sql`.

---

## 1. Récupérer les clés du projet

Dans Supabase : **Project Settings → API**

- **Project URL** → variable `SUPABASE_URL`
- **anon / publishable key** → variable `SUPABASE_ANON_KEY`

Ces deux valeurs sont **publiques** : elles peuvent figurer dans le code du
navigateur. La clé `service_role` (secrète) ne doit **jamais** quitter la
console Supabase.

Puis dans **Authentication → Sign In / Providers** :

- **Email** : activé (c'est le cas par défaut).
- **Confirm email** :
  - *activé* (recommandé en production) : après l'inscription, un lien de
    confirmation arrive par email. L'interface affiche alors
    « Presque ! Ouvre le lien de confirmation… » puis bascule sur Connexion.
  - *désactivé* (choix actuel du projet, le 19 octobre 2026) : l'inscription
    connecte directement, sans lien email — plus fluide, mais n'importe qui
    peut déclarer une adresse qu'il ne possède pas.

> **Limite d'emails du service intégré** : le SMTP fourni par Supabase
> (plan gratuit) n'envoie que quelques messages par heure ; au-delà,
> l'inscription affiche « Trop d'emails envoyés récemment : réessaie dans
> quelques minutes ». Pour une vraie utilisation à plusieurs, brancher un SMTP
> gratuit (**Authentication → SMTP Settings** : Resend, Brevo, Mailgun, SendGrid
> — 30 secondes de réglage) : confirmations, mots de passe oubliés et
> invitations n'auront plus cette limite basse.

Dans **Authentication → URL configuration** :

- **Site URL** : l'adresse principale de l'app (ex.
  `https://belote-coinchee.onrender.com`).
- **Redirect URLs** : ajouter **chaque** origine qui doit pouvoir recevoir les
  liens de confirmation et de mot de passe oublié :
  `https://belote-coinchee.onrender.com` et
  `https://zachariegarniercuchet.github.io` (sans chemin).
  Sans cela, les liens email sont refusés.

## 2. Créer la table d'historique

**SQL Editor → New query** → coller le contenu de `supabase/setup.sql` →
**Run**. Une seule fois.

Ce script (identique à `supabase/migrations/20261216120000_accounts_and_game_history.sql`,
déjà appliqué au projet le 16 décembre 2026) crée :

- `players` : username unique (insensible à la casse, sert de pseudo) et lien
  vers `auth.users` — rempli par un trigger à l'inscription. **Aucun email**
  hors de `auth.users`, que l'API n'expose jamais ;
- `game_history` : une ligne par partie terminée et par joueur humain qui
  l'enregistre (compte connecté ou invité anonyme), avec **RLS** : un compte
  ne lit que ses lignes, un invité ne peut qu'insérer ;
- les fonctions `username_available` (inscription) et
  `claim_anonymous_games` (rattachement des parties invité).

La migration `20261216130000_private_emails.sql` a ensuite retiré la connexion
par nom d'utilisateur : on se connecte **par email + mot de passe ou avec
Google**, et personne ne peut retrouver l'email d'un compte.

La migration `20261221120000_beloelo_ratings.sql` (`beloelo_ratings`, appliquée
au projet le 21 décembre 2026) ajoute le classement BeloElo décrit ci-dessous.
`supabase/setup.sql` contient aussi ces tables, politiques RLS et fonctions
(idempotent).

La migration `20261221140000_friendships.sql` (appliquée au projet le
21 décembre 2026) ajoute les amis décrits plus bas. Elle recrée aussi
`public.players` de façon idempotente si elle manque (elle avait disparu de la
base courante, où seuls deux comptes Google sans pseudo existaient) et
`supabase/setup.sql` contient le même bloc amis.

La migration `20261221211910_google_profiles_friend_metrics.sql` crée un pseudo
recherchable à partir des métadonnées Google (avec suffixe si le pseudo est déjà
pris), et enrichit `friends_list()` avec les résultats en équipe et la synergie
BeloElo, uniquement pour les amitiés acceptées. Elle ne stocke ni n'expose
l'adresse email.

La migration `20261221223000_beloelo_history_and_friend_stats.sql` (appliquée
au projet le 21 décembre 2026) ajoute les instantanés
`beloelo_player_history` et `beloelo_pair_history`. Les notes existantes
constituent seulement le premier point connu : les parties antérieures à cette
migration ne peuvent pas être reconstituées. Les courbes commencent donc à ce
point, puis enregistrent chaque partie cotée suivante. `supabase/setup.sql`
contient les mêmes tables, triggers et RPC.

La migration `20261230160440_custom_decks.sql` (appliquée au projet le
30 décembre 2026) crée `custom_decks` pour les jeux de cartes personnalisés du
mode entraînement. Chaque compte ne lit, crée, modifie et supprime que ses
propres jeux (RLS par `auth.uid()`), avec un plafond de 20 jeux et une
validation serveur des identifiants, noms et images (trigger). Un invité garde
ses jeux dans le navigateur (`localStorage`) ; à la première connexion, ses
jeux locaux sont versés dans son compte. `supabase/setup.sql` contient le même
bloc.

## 3. Brancher le backend Render

Dans Render → le service → **Environment**, ajouter :

| Variable | Valeur |
| --- | --- |
| `SUPABASE_URL` | `https://<votre-projet>.supabase.co` |
| `SUPABASE_ANON_KEY` | la clé anon du projet |

Ces deux clés sont déjà déclarées (vides) dans `render.yaml` : il suffit de
les renseigner dans le tableau de bord, puis de redéployer. Le serveur les
injecte dans la page (`window.BELOTE_SUPABASE`) ; sans elles, la page reste
exactement en mode invité.

## 4. Brancher la copie GitHub Pages (si elle est utilisée)

Dans `frontend-github-pages/index.html`, compléter le bloc de configuration :

```js
window.BELOTE_SUPABASE = {
  url: "https://<votre-projet>.supabase.co",
  anonKey: "votre-cle-anon"
};
```

Laisser `""` partout conserve le mode invité pur.

> Point d'attention connu : les requêtes HTTP de cette copie (QR code, info de
> salon) sont relatives à l'origine du frontend. Seul Socket.IO utilise
> `window.BELOTE_BACKEND_URL`. Avec des origines différentes, Supabase reste
> indépendant de ce réglage, mais les deux autres types de requêtes doivent
> être vérifiés.

## 5. Tester en local

```powershell
$env:SUPABASE_URL = "https://<votre-projet>.supabase.co"
$env:SUPABASE_ANON_KEY = "votre-cle-anon"
.\.venv\Scripts\python.exe -B server.py
```

Ouvrir `http://localhost:5000` : les boutons **Se connecter** et **Créer un
compte** apparaissent en haut à droite de l'accueil. Les statistiques sont
chargées après connexion. Penser à ajouter
`http://localhost:5000` aux *Redirect URLs* de Supabase si l'on veut tester la
confirmation par email en local.

Vérifications automatisées :

```powershell
.\.venv\Scripts\python.exe -B -m unittest discover -s tests -p test_supabase_config.py
.\.venv\Scripts\python.exe -B -m unittest discover -s tests -p test_beloelo.py
node --check auth.js
```

## Ce qui est enregistré

| | Invité | Connecté |
| --- | --- | --- |
| Jouer, créer/rejoindre un salon | oui | oui |
| Prénom mémorisé d'une visite à l'autre | non | oui (et réutilisé comme prénom de jeu) |
| Parties terminées enregistrées | oui (anonymes, non consultables) | oui — écran **Historique** |
| Parties invité rattachées au compte à la connexion | — | oui (même appareil) |
| Compte consultable depuis un autre appareil | — | oui |

Une ligne est écrite à la fin de chaque partie (`game_id` unique par partie,
anti-doublon) : date, salon, score cible, nombre de donnes, scores des équipes
A/B, vainqueur, siège et équipe du joueur, prénoms des quatre joueurs.
`game_data.deals` conserve le détail de chaque donne terminée : le donneur et
le premier joueur, l'historique complet des enchères (`bidding_history` avec
siège, libellé, type, montant, couleur/mode, Capot), le contrat avec son état
de coinche, les mains initiales triées, les 8 plis avec les cartes jouées, les
points cumulés et le résumé exact du résultat. Les parties enregistrées avant
l'ajout de l'historique des enchères n'affichent pas celles-ci dans le détail.

## Fiche de profil, statistiques et historique

Le bouton **Profil** n'apparaît que pour un compte connecté (jamais en invité).
Il ouvre une fiche calculée sur **toutes** les parties du compte, avec les
seules statistiques détaillées (plus d'historique dans cette fiche) :

- parties jouées, victoires, taux de victoire ;
- points marqués, points adverses et différentiel (somme des scores finaux des
  deux équipes sur les parties terminées) ;
- victoires par score cible (500, 1000, 1500, 2000…) ;
- réussite des contrats pris par mon équipe, par montant (80 à 180, Capot),
  avec la part comme preneur (moi seul au contrat) ;
- coinches posées (et nombre de contrats fait chuter) et subies (et nombre de
  contrats tenus).

Sur l'accueil, le tableau de bord affiche les statistiques principales puis les
5 dernières parties ; chaque ligne est cliquable. Le bouton
**Voir tout l'historique** ouvre l'écran dédié, qui liste toutes les parties du
compte (chaque ligne est cliquable). Le détail d'une partie permet de choisir
une manche (donne), d'afficher l'historique des enchères, le contrat et le
résultat de la donne, puis de rejouer les 8 plis comme dans le récapitulatif
(mains restantes et cartes jouées, navigation pli par pli). Aucune règle de
score n'est recalculée dans `auth.js` : il affiche les résumés et les scores
enregistrés par le serveur.

À la fin de chaque donne, le serveur ajoute à `completed_deals` un résumé
`result` calculé par `belote/scoring.py` (`_deal_result_summary` dans
`game_session.py`) : déclarant, équipe preneuse, montant, capot, état de
coinche et équipe qui l'a posée, contrat réussi ou chuté, points de la donne,
score final des deux équipes, plis gagnés. `auth.js` en recopie la liste dans
`game_data.deal_summaries` ; la fiche lit ce champ sans télécharger les mains
ni les plis. L'écran **Historique** charge `game_data` uniquement à l'ouverture
d'une partie. Aucune migration n'est nécessaire (`game_data` est du JSONB).

Les parties enregistrées **avant** l'ajout de ce résumé comptent pour les
parties, victoires, points et scores cibles, mais pas pour les statistiques de
contrats ni de coinches. Celles enregistrées avant l'ajout de
`bidding_history` dans `completed_deals` restent consultables (mains et plis)
mais signalent que l'historique des enchères n'a pas été enregistré.

## Classement BeloElo

Le classement BeloElo (référence : `formalisme_coinche/docs/beloelo/beloelo.tex`)
est persisté dans Supabase pour les **bots** et les **comptes humains connectés**.
Les invités restent non classés : ils jouent avec une note transitoire de 1500,
sans ligne en base ni bonus de paire enregistré, tandis que les joueurs
persistants de la même partie sont bien mis à jour.

### Formules et paramètres

- Note d'équipe : `R_team = moyenne(R_i, R_j) + max(0, b_ij)` où `b_ij` est le
  bonus de synergie de la paire (clé triée `player_a <= player_b`).
- Résultat attendu : `E = 1 / (1 + 10^(-(R_A - R_B) / 400))`.
- Marge : `m = |score_A - score_B| / (score_A + score_B)` (0 si 0–0).
- Mise à jour : `R_i += K_i * m * (W - E)` (`W = 1`, `0.5` ou `0` selon le
  score) ; le bonus de paire reçoit la moyenne des gains des deux joueurs de
  l'équipe.
- Planning `K` (« slides ») : `200` pour les parties 1–29, `100` pour 30–99,
  `50` à partir de 100 (bornes testées sur le nombre de parties **déjà**
  jouées).

### Base de données

- `beloelo_players` : une ligne par joueur classé, `player_key` = `bot:<id>` ou
  `user:<uuid>`, avec `kind`, `bot_id`/`user_id`, `rating`, `games`,
  `updated_at`. Les comptes humains démarrent à 1500 (0 partie).
- `beloelo_pairs` : bonus et nombre de parties par paire de joueurs persistants.
- `beloelo_games` : journal des `game_id` déjà appliqués (anti-doublon).
- Les bots sont initialisés avec les notes de la simulation de 20 000 parties
  par bot (`formalisme_coinche/experiments/results/beloelo/final_ranking.csv`) :
  `spark` 968,14 ; `spark_v1` 1066,51 ; `spark_v2` 1128,93 ; `spark_v3` 1173,91 ;
  `brooklyn_v1` 1121,97 ; `brooklyn_v2` 1053,91 ; `brooklyn_v3` 1269,53 ;
  `brooklyn_v4` 1164,53 ; `brooklyn_v5` 1142,53 ; `neuro_v1` 1392,54 ;
  `neuro_v2` 1475,45 ; `neuro_v3` 2120,20 ; archivés `heuristic` 941,57 et
  `random` -575,05. La même table `BELOELO_DEFAULTS` de
  `belote/bots/registry.py` sert de repli d'affichage hors Supabase.

La fonction RPC `beloelo_apply_game(p_game_id, p_participants, p_score_a, p_score_b)`
(`security definer`) applique une partie en une transaction :

- `p_participants` contient 4 objets dans l'ordre des sièges (`kind` :
  `"bot"`, `"human"` ou `"guest"` ; `bot_id` ou `user_id` selon le cas) ;
  les sièges 0 et 2 forment l'équipe A, 1 et 3 l'équipe B ;
- si la partie contient au moins un compte humain, l'appelant `auth.uid()` doit
  être l'un de ces comptes (sinon erreur `42501`) ; un appel anonyme est accepté
  uniquement quand aucun compte humain ne participe (partie bots/invités) ;
- un même bot présent sur plusieurs sièges (y compris dans les deux équipes)
  voit ses changements agrégés, ne compte qu'une partie jouée et voit ses
  paires enregistrées par clé `(min, max)` sans erreur ;
- un `game_id` déjà appliqué renvoie `applied: false` et des cartes vides ;
- retourne `applied`, `ratings`, `changes`, `games` (clés `bot:<id>` et
  `user:<uuid>`, les invités étant omis).

Sécurité RLS : les bots sont lisibles par `anon` et `authenticated` ; un compte
authentifié peut en plus lire uniquement sa propre ligne humaine. Les écritures
directes sur les trois tables sont révoquées : seules les fonctions
`security definer` autorisées (`beloelo_apply_game` pour `anon, authenticated`)
modifient les notes. Les tables `beloelo_pairs` et `beloelo_games` ne sont pas
lisibles par les clients.

### Application (frontend et serveur)

- À la connexion ou prise de siège, `app.js` transmet l'UUID du compte
  (`user_id`) au serveur ; il est conservé sur `Seat`/`sid_info` et exposé dans
  l'état de jeu (`seat_accounts`) pour les parties en cours, sans exposer
  l'email. Une connexion/déconnexion en cours de partie met à jour le siège via
  `take_seat` (`belote-auth-changed`).
- À la fin de la partie, `auth.js` appelle `beloelo_apply_game` avec le
  `game_id`, les 4 participants (bots via `bot_profiles`, humains via
  `seat_accounts`, sinon invité) et les scores cumulés A/B. L'appel est lancé
  sans bloquer l'enregistrement de l'historique ; une erreur RPC est seulement
  journalisée dans la console.
- Les notes des bots sont affichées dans le sélecteur de bot, le résumé du bot,
  la fiche d'information et les notes par défaut du serveur ; la note humaine
  apparaît sur le tableau de bord d'accueil et dans le profil. Après le RPC,
  le cache local est mis à jour et l'événement `belote-beloelo-updated`
  rafraîchit l'affichage.
- `beloelo_player_history` enregistre une note par nombre de parties pour les
  comptes humains et les bots. `beloelo_pair_history` conserve le bonus cumulé
  de chaque paire persistante. L'accès aux tables est révoqué ; les courbes
  passent par des fonctions `security definer` qui vérifient l'UID appelant.
- Tests ciblés : `tests/test_beloelo.py` (formules, valeurs par défaut, API
  bots, propagation `user_id`/`seat_accounts`, reprises de siège).

## Amis

Le bouton **Amis** n'apparaît que pour un compte connecté. Sur téléphone,
**Compte** regroupe le profil, les amis, l'historique et la déconnexion ; sur
écran large, Amis, Historique et Déconnexion restent visibles dans l'en-tête.
La page Amis (créée par `auth.js`, commune aux deux frontends) permet de :

- **chercher un joueur par nom d'utilisateur exact** (insensible à la casse) ;
  aucun annuaire ni recherche partielle n'est exposé, donc on ne découvre un
  compte qu'en connaissant déjà son pseudo ;
- **envoyer une demande d'ami** ; le destinataire la voit dans « Demandes
  reçues » et peut l'accepter ou la refuser. Deux demandes réciproques
  s'acceptent automatiquement. Une demande envoyée peut être annulée, un ami
  retiré ;
- ouvrir la **fiche d'un ami** : BeloElo et courbe personnelle, parties,
  victoires, taux de victoire,
  points marqués/adverses, différentiel, réussite des contrats par montant et
  comme preneur, coinches posées/subies et victoires par score cible. Ces
  statistiques sont agrégées côté base ; aucune partie, main, ni reprise de
  donnes d'un ami n'est téléchargée (contrairement à son propre historique).
- voir les résultats d'équipe et l'évolution de la synergie BeloElo de la paire,
  filtrés sur les 10, 20, 50 ou toutes les parties communes. Les statistiques
  de l'accueil affichent aussi la courbe personnelle ; les cinq parties récentes
  sont compactes et l'historique complet est dans le menu Compte.

Google fournit bien un UID Supabase Auth ; le problème venait de l'absence de
ligne de profil recherchable. `public.players` associe maintenant ce vrai UID
à un pseudo unique (les comptes Google utilisent le nom fourni par Google,
tronqué à 20 caractères et suffixé en cas de doublon). Ce n'est pas une
seconde identité de connexion : BeloElo garde sa propre ligne de classement
dans `beloelo_players`.

Modèle et fonctions (migration `20261221140000_friendships.sql`, appliquée au
projet le 21 décembre 2026 ; même SQL dans `supabase/setup.sql`) :

- `friendships` : `requester_id`, `addressee_id`, `status` (`pending` ou
  `accepted`), `created_at`, `responded_at`, contrainte anti-soi et index
  unique sur la paire non ordonnée (une seule relation par paire, quel que
  soit le sens). RLS : lecture seule par les deux comptes concernés ; écritures
  directes révoquées, tout passe par les RPC ;
- `friends_search(p_username)` → `{found, self, user_id, username, status,
  friendship_id}` avec `status` parmi `none`, `pending_out`, `pending_in`,
  `friends` ;
- `friends_list()` → demandes reçues/envoyées et amis avec `friendship_id`,
  `user_id`, `username`, `status`, `direction` (`in`/`out`), `created_at`,
  `games_together`, `wins_together`, `pair_bonus` et `pair_games` (indicateurs
  de paire renseignés seulement pour les amis acceptés) ;
- `friends_request(p_username)` → `pending_out`, `friends`, `self` ou
  `not_found` (accepte automatiquement une demande réciproque déjà reçue) ;
- `friends_respond(p_friendship_id, p_accept)` → `accepted`, `declined` ou
  `not_found` (seul le destinataire d'une demande en attente peut répondre) ;
- `friends_remove(p_friendship_id)` → booléen (ami ou demande de l'appelant) ;
- `friends_stats(p_user_id)` → statistiques agrégées calculées depuis
  `game_history` et `beloelo_players` (mêmes règles que `computeStats`) ;
  renvoie `{"error":"forbidden"}` sans amitié acceptée (ou pour soi-même).
- `beloelo_rating_history(p_user_id)` → points de courbe personnelle ; le
  compte peut lire sa courbe et celle d'un ami accepté seulement.
- `friends_pair_stats(p_friend_user_id, p_last_n)` → parties/victoires jouées
  ensemble et historique de synergie, avec `p_last_n` limité à `10`, `20`, `50`
  ou `0` (toutes). Une paire non amie, une fenêtre invalide ou un appel invité
  ne reçoit aucune statistique.

Toutes ces fonctions sont `security definer`, révoquées pour `public` et
`anon`, exécutables seulement par `authenticated`. Elles vérifient
`auth.uid()`. Aucune clé secrète n'est utilisée côté client.

## Sécurité

- **Aucun mot de passe** n'est stocké par l'application : le hachage est fait
  par Supabase (bcrypt).
- La clé `anon` est publique par conception ; la protection vient des
  politiques RLS définies dans `supabase/setup.sql`. Une requête forcée depuis
  la console ne renvoie que les lignes de l'utilisateur connecté.
- Le serveur de jeu (`server.py`) n'a **aucune** clé Supabase et n'accède
  jamais à la base : il se contente de diffuser une clé publique. L'inscription
  est ouverte à tous (pas de liste d'invitation).
- Pour BeloElo, le serveur relaie l'UUID de compte fourni par le client sans
  pouvoir vérifier le JWT (pas de clé serveur) ; la fonction SQL vérifie
  seulement que l'appelant `auth.uid()` fait partie des comptes humains
  participants. Un client malveillant pourrait donc usurper l'UUID d'un autre
  joueur pour l'inscrire à une partie : à durcir côté serveur si le classement
  devient compétitif.
- Le jeu reste jouable si Supabase est injoignable : `auth.js` retombe en mode
  invité et trace simplement l'erreur dans la console.

## Activer « Continuer avec Google »

L'interface est prête : le bouton apparaît **automatiquement** dès que le
fournisseur Google est activé dans Supabase (auth.js lit
`/auth/v1/settings`). Rien à redéployer.

1. **Google Cloud Console → APIs & Services → OAuth consent screen** : type
   *External*, nom de l'app, email de support. Puis **Credentials → Create
   credentials → OAuth client ID → Web application**, avec comme *Authorized
   redirect URI* : `https://rluiqgmrchewlyipioze.supabase.co/auth/v1/callback`.
2. **Supabase → Authentication → Sign In / Providers → Google** : activer,
   coller le *Client ID* et le *Client Secret*, **Save**.
3. **Authentication → URL configuration → Redirect URLs** : ajouter
   `https://zachariegarniercuchet.github.io/**`,
   `https://belote-coinchee.onrender.com/**` et `http://localhost:5000/**`
   (les liens de retour gardent le chemin de la page, ex. `/belote_choinchee/`).

Un compte Google n'a pas de nom d'utilisateur : son historique est rattaché à
son `user_id`, son prénom vient de Google.

## Dépannage

| Message / symptôme | Cause |
| --- | --- |
| Aucun bouton **Connexion** | Variables non renseignées (mode invité voulu), ou `auth.js` absent de la page. |
| « Impossible de joindre le service de comptes » | Mauvaise `SUPABASE_URL`, clé invalide, ou connexion réseau. |
| « Trop d'emails envoyés récemment » | Limite horaire du SMTP intégré à Supabase : brancher un SMTP (voir étape 1) ou réessayer plus tard. |
| « Cette adresse email n'est pas valide » | Format incorrect, ou domaine sans enregistrement MX (un `.test` ou une adresse fictive est refusée à l'envoi). |
| « Historique non installé : lance supabase/setup.sql » | Le SQL n'a pas été exécuté, ou dans un autre projet. |
| « Email non confirmé » | Confirmation activée : cliquer sur le lien reçu. Voir **Authentication → Logs** si le mail n'arrive pas. |
| Lien de confirmation / réinitialisation refusé | Origine absente des **Redirect URLs** (étape 1). |
| Aucune partie dans l'écran **Historique** | Le joueur était invité, ou la partie n'est pas terminée (une ligne est écrite à la fin de la partie uniquement). |
