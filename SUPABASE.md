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
`index.html`, `style.css`, `server.py`, `game_session.py`, `supabase/setup.sql`.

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

## Sécurité

- **Aucun mot de passe** n'est stocké par l'application : le hachage est fait
  par Supabase (bcrypt).
- La clé `anon` est publique par conception ; la protection vient des
  politiques RLS définies dans `supabase/setup.sql`. Une requête forcée depuis
  la console ne renvoie que les lignes de l'utilisateur connecté.
- Le serveur de jeu (`server.py`) n'a **aucune** clé Supabase et n'accède
  jamais à la base : il se contente de diffuser une clé publique. L'inscription
  est ouverte à tous (pas de liste d'invitation).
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
