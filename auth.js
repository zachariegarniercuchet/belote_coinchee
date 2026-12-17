(() => {
  "use strict";

  // ------------------------------------------------------------------
  // Comptes optionnels (Supabase) — le même fichier est utilisé par les
  // deux frontends (index.html servi par Flask et frontend-github-pages/).
  //
  // Règle du jeu : aucun compte n'est requis. Sans configuration
  // (window.BELOTE_SUPABASE vide) ou si la bibliothèque ne se charge pas,
  // ce script se tait et l'application reste exactement en mode invité.
  // Aucune clé secrète ici : la clé anon est publique, la protection des
  // données repose sur les politiques RLS de la base Supabase.
  // ------------------------------------------------------------------

  const SUPABASE_JS_URL =
    "https://cdn.jsdelivr.net/npm/@supabase/supabase-js@2/dist/umd/supabase.min.js";
  const cfg = window.BELOTE_SUPABASE || {};

  // API appelée par app.js pour enregistrer la fin d'une partie.
  const api = { enabled: false, session: null, recordGameEnd() {} };
  window.BeloteAuth = api;

  function byId(id) {
    return document.getElementById(id);
  }

  function escapeHtml(value) {
    return String(value === null || value === undefined ? "" : value)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function toast(message) {
    const el = byId("toast");
    if (!el) return;
    el.textContent = message;
    el.classList.remove("hidden");
    clearTimeout(toast._t);
    toast._t = setTimeout(() => el.classList.add("hidden"), 3200);
  }

  function loadScript(src) {
    return new Promise((resolve, reject) => {
      const script = document.createElement("script");
      script.src = src;
      script.async = true;
      script.onload = resolve;
      script.onerror = () => reject(new Error("script non chargé : " + src));
      document.head.appendChild(script);
    });
  }

  function hideAccountArea() {
    const area = byId("auth-area");
    if (area) area.classList.add("hidden");
    const dashboard = byId("home-account-dashboard");
    if (dashboard) dashboard.classList.add("hidden");
  }

  // Sans Supabase configuré, on ne montre strictement aucune trace de compte.
  if (!cfg.url || !cfg.anonKey) {
    hideAccountArea();
    return;
  }

  start().catch(error => {
    // Jamais au prix du jeu : on retombe en invité et on laisse une trace
    // dans la console pour déboguer.
    console.warn("[auth] comptes indisponibles :", error);
    hideAccountArea();
  });

  async function start() {
    if (!window.supabase || !window.supabase.createClient) {
      await loadScript(SUPABASE_JS_URL);
    }
    if (!window.supabase || !window.supabase.createClient) {
      throw new Error("supabase-js introuvable");
    }

    const client = window.supabase.createClient(cfg.url, cfg.anonKey, {
      persistSession: true,
      autoRefreshToken: true,
      detectSessionInUrl: true,
    });

    let session = null;
    let mode = "login";
    const attempts = new Map();   // game_id -> tentatives d'enregistrement
    const savedGames = new Set(); // game_id déjà enregistrés (anti-doublon)

    const MODES = {
      login: {
        title: "Connexion", tabs: true, name: false, email: true, password: true,
        emailLabel: "Email", passwordLabel: "Mot de passe",
        submit: "Se connecter", forgot: true, google: true,
        emailAuto: "email", passwordAuto: "current-password",
      },
      signup: {
        title: "Créer un compte", tabs: true, name: true, username: true, email: true, password: true,
        emailLabel: "Email", passwordLabel: "Mot de passe (6 caractères minimum)",
        usernameLabel: "Nom d'utilisateur", usernameAuto: "username",
        submit: "Créer mon compte", forgot: false, google: true,
        emailAuto: "email", passwordAuto: "new-password",
      },
      forgot: {
        title: "Mot de passe oublié", tabs: false, name: false, email: true, password: false,
        emailLabel: "Email du compte", passwordLabel: "",
        submit: "Recevoir le lien par email", forgot: false,
        emailAuto: "email", passwordAuto: "off",
      },
      recovery: {
        title: "Nouveau mot de passe", tabs: false, name: false, email: false, password: true,
        emailLabel: "", passwordLabel: "Nouveau mot de passe",
        submit: "Enregistrer le mot de passe", forgot: false,
        emailAuto: "off", passwordAuto: "new-password",
      },
    };

    const ERRORS_FR = [
      // Codes GoTrue (error_code) — traités avec les messages via humanError().
      ["invalid_credentials", "Email ou mot de passe incorrect."],
      ["user_already_exists", "Un compte existe déjà avec cette adresse email."],
      ["user_not_found", "Aucun compte n'est enregistré avec cette adresse email."],
      ["email_not_confirmed", "Email non confirmé : clique d'abord sur le lien reçu par email."],
      ["weak_password", "Le mot de passe doit contenir au moins 6 caractères."],
      ["email_rate_limit_exceeded", "Trop d'emails envoyés récemment : réessaie dans quelques minutes."],
      ["validation_failed", "Vérifie l'adresse email et le mot de passe."],
      // Messages repris tels quels lorsqu'aucun code n'accompagne l'erreur.
      ["Invalid login credentials", "Email ou mot de passe incorrect."],
      ["User already registered", "Un compte existe déjà avec cette adresse email."],
      ["User not found", "Aucun compte n'est enregistré avec cette adresse email."],
      ["Email not confirmed", "Email non confirmé : clique d'abord sur le lien reçu par email."],
      ["Password should be at least 6 characters", "Le mot de passe doit contenir au moins 6 caractères."],
      ["Signup requires a valid password", "Choisis un mot de passe d'au moins 6 caractères."],
      ["Unable to validate email address", "Cette adresse email n'est pas valide."],
      ["is invalid", "Cette adresse email n'est pas valide."],
      ["email rate limit exceeded", "Trop d'emails envoyés récemment : réessaie dans quelques minutes."],
      ["Invalid Refresh Token", "Session expirée : reconnecte-toi."],
      ["same password", "Choisis un mot de passe différent de l'ancien."],
      // Le trigger de création du joueur a heurté l'index unique du username.
      ["Database error saving new user", "Ce nom d'utilisateur est déjà pris."],
      // Table absente : PostgREST renvoie PGRST205 « Could not find the table… ».
      ["game_history", "Historique non installé : lance supabase/setup.sql (voir SUPABASE.md)."],
    ];

    function humanError(error) {
      const message = (error && error.message) || String(error || "");
      const code = (error && error.code) || "";
      if (/Failed to fetch|NetworkError|fetch failed|Load failed/i.test(message)) {
        return "Impossible de joindre le service de comptes (connexion internet ?).";
      }
      const haystack = message + " " + code;
      for (const [needle, answer] of ERRORS_FR) {
        if (haystack.indexOf(needle) !== -1) return answer;
      }
      return message || "Une erreur est survenue.";
    }

    function toggle(id, shown) {
      const el = byId(id);
      if (el) el.classList.toggle("hidden", !shown);
    }

    function clearMessages() {
      toggle("auth-error", false);
      toggle("auth-info", false);
    }

    function showError(text) {
      const el = byId("auth-error");
      if (el) {
        el.textContent = text;
        el.classList.remove("hidden");
      }
      toggle("auth-info", false);
    }

    function showInfo(text) {
      const el = byId("auth-info");
      if (el) {
        el.textContent = text;
        el.classList.remove("hidden");
      }
      toggle("auth-error", false);
    }

    // ----------------------------------------------------------------
    // Zone de compte sur l'écran d'accueil
    // ----------------------------------------------------------------
    function displayName() {
      const user = (session && session.user) || {};
      const meta = user.user_metadata || {};
      const raw = String(meta.username || meta.display_name || meta.full_name || user.email || "").trim();
      if (!raw) return "Connecté·e";
      return raw.indexOf("@") !== -1 ? raw.split("@")[0] : raw;
    }

    // ------------------------------------------------------------------
    // Identité anonyme : un identifiant stable généré une fois par
    // navigateur (localStorage). Il sert de player_id pour enregistrer les
    // parties des joueurs qui ne sont pas connectés. Il n'est lié à aucun
    // compte et ne permet pas de consulter un historique depuis un autre
    // appareil.
    // ------------------------------------------------------------------
    const ANON_STORAGE_KEY = "belote_anon_id";
    function getOrCreateAnonId() {
      let anonId = localStorage.getItem(ANON_STORAGE_KEY);
      if (!anonId) {
        anonId = "anon_" + crypto.randomUUID();
        try { localStorage.setItem(ANON_STORAGE_KEY, anonId); } catch (error) { /* ignore */ }
      }
      return anonId;
    }

    function prefillName(name) {
      const value = name.slice(0, 20);
      ["join-name", "create-name"].forEach(id => {
        const input = byId(id);
        if (input && !input.value.trim()) input.value = value;
      });
    }

    function renderAccount() {
      const area = byId("auth-area");
      if (!area) return;
      const dashboard = byId("home-account-dashboard");
      if (dashboard) dashboard.classList.remove("hidden");
      if (!session) {
        area.innerHTML =
          '<div class="auth-guest">' +
          '<span class="auth-guest-text">Déjà joueur ?</span>' +
          '<button type="button" id="btn-auth-open" class="auth-chip">Se connecter</button>' +
          '<button type="button" id="btn-auth-signup" class="auth-chip auth-chip-primary">Créer un compte</button>' +
          "</div>";
        area.classList.remove("hidden");
        const open = byId("btn-auth-open");
        if (open) open.onclick = () => openAuth("login");
        const signup = byId("btn-auth-signup");
        if (signup) signup.onclick = () => openAuth("signup");
        refreshHomeDashboard();
        return;
      }
      const label = displayName();
      const email = (session.user && session.user.email) || label;
      area.innerHTML =
        '<div class="auth-user-row">' +
        '<span class="auth-user-name" title="' + escapeHtml(email) + '">' + escapeHtml(label) + "</span>" +
        '<button type="button" id="btn-profile" class="auth-chip">Profil</button>' +
        '<button type="button" id="btn-history" class="auth-chip">Mes parties</button>' +
        '<button type="button" id="btn-logout" class="auth-chip">Déconnexion</button>' +
        "</div>";
      const profile = byId("btn-profile");
      if (profile) profile.onclick = openProfile;
      const history = byId("btn-history");
      if (history) history.onclick = openHistory;
      const logout = byId("btn-logout");
      if (logout) logout.onclick = signOut;
      prefillName(label);
      refreshHomeDashboard();
    }

    async function signOut() {
      const { error } = await client.auth.signOut();
      if (error) {
        toast(humanError(error));
        return;
      }
      toast("Déconnecté — tu joues en invité.");
    }

    // ----------------------------------------------------------------
    // Modale : connexion / inscription / mot de passe oublié / recovery
    // ----------------------------------------------------------------
    function setMode(next) {
      mode = MODES[next] ? next : "login";
      const m = MODES[mode];
      const title = byId("auth-title");
      if (title) title.textContent = m.title;
      toggle("auth-tabs", m.tabs);
      toggle("auth-name-row", m.name);
      toggle("auth-username-row", m.username);
      toggle("auth-email-row", m.email);
      toggle("auth-password-row", m.password);
      toggle("btn-auth-forgot", m.forgot);
      toggle("auth-google", Boolean(m.google && googleEnabled));
      const emailLabel = byId("auth-email-label");
      if (emailLabel) emailLabel.textContent = m.emailLabel;
      const passwordLabel = byId("auth-password-label");
      if (passwordLabel) passwordLabel.textContent = m.passwordLabel;
      const usernameLabel = byId("auth-username-label");
      if (usernameLabel) usernameLabel.textContent = m.usernameLabel || "Nom d'utilisateur";
      const username = byId("auth-username");
      if (username) username.setAttribute("autocomplete", m.usernameAuto || "username");
      const submit = byId("btn-auth-submit");
      if (submit) submit.textContent = m.submit;
      const email = byId("auth-email");
      if (email) email.setAttribute("autocomplete", m.emailAuto);
      const password = byId("auth-password");
      if (password) password.setAttribute("autocomplete", m.passwordAuto);
      document.querySelectorAll("#auth-tabs .auth-tab").forEach(button => {
        button.classList.toggle("active", button.dataset.mode === mode);
      });
      clearMessages();
    }

    function openAuth(next) {
      setMode(next);
      toggle("auth-overlay", true);
    }

    function closeAuth() {
      toggle("auth-overlay", false);
    }

    document.querySelectorAll("#auth-tabs .auth-tab").forEach(button => {
      button.addEventListener("click", () => setMode(button.dataset.mode));
    });
    const closeAuthButton = byId("btn-auth-close");
    if (closeAuthButton) closeAuthButton.addEventListener("click", closeAuth);
    const forgotButton = byId("btn-auth-forgot");
    if (forgotButton) forgotButton.addEventListener("click", () => setMode("forgot"));
    const authForm = byId("auth-form");
    if (authForm) {
      authForm.addEventListener("submit", event => {
        event.preventDefault();
        submitAuth();
      });
    }

    // Adresse de retour des liens email et de Google : la page actuelle, sans
    // paramètres (fonctionne aussi sous un sous-chemin, ex. GitHub Pages).
    function appUrl() {
      return window.location.origin + window.location.pathname;
    }

    // « Continuer avec Google » n'apparaît que si le fournisseur est activé
    // dans Supabase (Authentication → Sign In / Providers → Google).
    let googleEnabled = false;
    fetch(cfg.url.replace(/\/+$/, "") + "/auth/v1/settings", {
      headers: { apikey: cfg.anonKey },
    })
      .then(response => (response.ok ? response.json() : null))
      .then(settings => {
        googleEnabled = Boolean(settings && settings.external && settings.external.google);
        toggle("auth-google", Boolean(MODES[mode].google && googleEnabled));
      })
      .catch(() => { /* pas de bouton Google */ });

    const googleButton = byId("btn-auth-google");
    if (googleButton) {
      googleButton.addEventListener("click", async () => {
        clearMessages();
        const { error } = await client.auth.signInWithOAuth({
          provider: "google",
          options: { redirectTo: appUrl() },
        });
        if (error) showError(humanError(error));
      });
    }

    async function submitAuth() {
      const submit = byId("btn-auth-submit");
      const email = byId("auth-email").value.trim();
      const password = byId("auth-password").value;
      const name = byId("auth-name").value.trim().slice(0, 20);
      const username = byId("auth-username") ? byId("auth-username").value.trim().slice(0, 20) : "";
      clearMessages();

      if (MODES[mode].email && !email) {
        showError("Entre ton adresse email.");
        return;
      }
      if (MODES[mode].password && !password) {
        showError("Entre ton mot de passe.");
        return;
      }
      if (mode === "signup" && password.length < 6) {
        showError("Le mot de passe doit contenir au moins 6 caractères.");
        return;
      }
      if (mode === "signup" && MODES[mode].username && !username) {
        showError("Choisis un nom d'utilisateur.");
        return;
      }

      if (submit) {
        submit.disabled = true;
        submit.textContent = "…";
      }
      try {
        if (mode === "login") {
          // Connexion par email uniquement : aucun moyen de retrouver l'email
          // d'un compte à partir de son nom d'utilisateur.
          const { error } = await client.auth.signInWithPassword({
            email,
            password,
          });
          if (error) {
            showError(humanError(error));
            return;
          }
          closeAuth();
          toast("Connecté !");
        } else if (mode === "signup") {
          // Le nom d'utilisateur doit être unique (insensible à la casse) :
          // on le vérifie avant de créer le compte. La ligne players est
          // ensuite créée par un trigger de la base à partir des métadonnées
          // (fonctionne même si la confirmation email est activée) ; son
          // index unique gère les doubles inscriptions simultanées.
          if (MODES[mode].username) {
            const { data: available, error: lookupError } = await client
              .rpc("username_available", { p_username: username });
            if (lookupError) {
              console.warn("[auth] vérification du username impossible :", lookupError.message);
            } else if (available === false) {
              showError("Ce nom d'utilisateur est déjà pris.");
              return;
            }
          }

          const { data, error } = await client.auth.signUp({
            email,
            password,
            options: {
              emailRedirectTo: appUrl(),
              data: {
                display_name: name || email.split("@")[0],
                username: username || "",
              },
            },
          });
          if (error) {
            showError(humanError(error));
            return;
          }

          if (data && data.session) {
            closeAuth();
            toast("Compte créé, bienvenue " + (name || username || "") + " !");
          } else {
            setMode("login");
            byId("auth-email").value = email;
            showInfo("Presque ! Ouvre le lien de confirmation envoyé à " + email +
                     ", puis connecte-toi.");
          }
        } else if (mode === "forgot") {
          const { error } = await client.auth.resetPasswordForEmail(email, {
            redirectTo: appUrl(),
          });
          if (error) {
            showError(humanError(error));
            return;
          }
          setMode("login");
          byId("auth-email").value = email;
          showInfo("Si un compte existe pour " + email +
                   ", un lien de réinitialisation vient d'être envoyé.");
        } else if (mode === "recovery") {
          const { error } = await client.auth.updateUser({ password });
          if (error) {
            showError(humanError(error));
            return;
          }
          closeAuth();
          toast("Mot de passe modifié !");
        }
      } catch (error) {
        showError(humanError(error));
      } finally {
        if (submit) {
          submit.disabled = false;
          submit.textContent = MODES[mode].submit;
        }
      }
    }

    // ----------------------------------------------------------------
    // Historique des parties
    // ----------------------------------------------------------------
    function formatDate(iso) {
      try {
        return new Date(iso).toLocaleDateString("fr-FR", {
          day: "numeric",
          month: "short",
          year: "numeric",
        });
      } catch (error) {
        return "";
      }
    }

    function historyItem(row) {
      const outcome = (row.my_team === null || row.my_team === undefined)
        ? "Sur le plateau"
        : (Number(row.winner_team) === Number(row.my_team) ? "Victoire" : "Défaite");
      const outcomeClass = (row.my_team === null || row.my_team === undefined)
        ? ""
        : (Number(row.winner_team) === Number(row.my_team) ? "history-win" : "history-loss");
      const salon = row.room_code ? " · salon " + escapeHtml(row.room_code) : "";
      return (
        '<div class="history-item">' +
        "<div>" +
        '<div class="hist-when">' + escapeHtml(formatDate(row.played_at)) + salon + "</div>" +
        '<div class="hist-meta ' + outcomeClass + '">' + outcome + " · " +
        escapeHtml(row.donne_count || 0) + " donnes · " + escapeHtml(row.target_score || 0) + " pts</div>" +
        "</div>" +
        '<div class="hist-score" title="Équipe A – Équipe B">' +
        escapeHtml(row.score_a || 0) + " – " + escapeHtml(row.score_b || 0) +
        "</div>" +
        "</div>"
      );
    }

    function renderHistory(rows) {
      const stats = byId("history-stats");
      const list = byId("history-list");
      const decided = rows.filter(row => row.my_team !== null && row.my_team !== undefined);
      const wins = decided.filter(row => Number(row.winner_team) === Number(row.my_team)).length;
      if (stats) {
        stats.innerHTML =
          "<div><b>" + rows.length + "</b>parties</div>" +
          "<div><b>" + wins + "</b>victoires</div>" +
          "<div><b>" + (decided.length - wins) + "</b>défaites</div>";
      }
      if (!list) return;
      if (!rows.length) {
        list.innerHTML =
          '<p class="history-empty">Aucune partie enregistrée pour l\'instant. ' +
          "Ta prochaine partie terminée s'affichera ici, sur n'importe quel appareil.</p>";
        return;
      }
      list.innerHTML = rows.map(historyItem).join("");
    }

    // ----------------------------------------------------------------
    // Fiche de profil : statistiques agrégées sur toutes les parties du
    // compte connecté, plus l'historique. Jamais affichée en invité.
    // Les règles de score ne sont pas recalculées ici : on ne fait que
    // totaliser les résumés exacts enregistrés par le serveur.
    // ----------------------------------------------------------------
    function ensureProfileOverlay() {
      if (byId("profile-overlay")) return;
      const overlay = document.createElement("div");
      overlay.id = "profile-overlay";
      overlay.className = "overlay interactive hidden";
      overlay.innerHTML =
        '<div class="overlay-box profile-box" role="dialog" aria-modal="true" aria-labelledby="profile-title">' +
        '<h2 id="profile-title">Mon profil</h2>' +
        '<p id="profile-name" class="profile-name"></p>' +
        '<div id="profile-body"></div>' +
        '<button id="btn-profile-close" class="btn btn-primary" type="button">Fermer</button>' +
        "</div>";
      document.body.appendChild(overlay);
      const close = byId("btn-profile-close");
      if (close) close.onclick = () => toggle("profile-overlay", false);
      overlay.addEventListener("click", event => {
        if (event.target === overlay) toggle("profile-overlay", false);
      });
    }

    function pctText(part, whole) {
      if (!whole) return "—";
      return Math.round((part / whole) * 100) + " %";
    }

    function computeStats(rows) {
      const stats = {
        games: rows.length,
        decided: 0,
        wins: 0,
        losses: 0,
        pointsFor: 0,
        pointsAgainst: 0,
        targets: [],
        contracts: { deals: 0, success: 0, asDeclarer: { deals: 0, success: 0 }, byAmount: [] },
        coinches: { made: 0, madeWon: 0, suffered: 0, sufferedHeld: 0 },
        analysedDeals: 0,
      };
      const targets = new Map();
      const amounts = new Map();
      for (const row of rows) {
        const hasTeam = row.my_team !== null && row.my_team !== undefined;
        const myTeam = hasTeam ? Number(row.my_team) : null;
        if (hasTeam) {
          const target = Number(row.target_score) || 0;
          if (!targets.has(target)) targets.set(target, { target: target, games: 0, wins: 0 });
          const bucket = targets.get(target);
          const won = Number(row.winner_team) === myTeam;
          stats.decided += 1;
          if (won) stats.wins += 1; else stats.losses += 1;
          bucket.games += 1;
          if (won) bucket.wins += 1;
          stats.pointsFor += myTeam === 0 ? Number(row.score_a) || 0 : Number(row.score_b) || 0;
          stats.pointsAgainst += myTeam === 0 ? Number(row.score_b) || 0 : Number(row.score_a) || 0;
        }
        const summaries = Array.isArray(row.deal_summaries) ? row.deal_summaries : [];
        for (const deal of summaries) {
          if (!deal || deal.declarer_team === null || deal.declarer_team === undefined) continue;
          stats.analysedDeals += 1;
          const declarerTeam = Number(deal.declarer_team);
          const success = Boolean(deal.success);
          // Contrats pris par mon équipe (moi ou mon partenaire).
          if (myTeam !== null && declarerTeam === myTeam) {
            stats.contracts.deals += 1;
            if (success) stats.contracts.success += 1;
            const label = deal.capot ? "Capot" : String(deal.points);
            const amount = deal.capot ? 10000 : (Number(deal.points) || 0);
            if (!amounts.has(label)) {
              amounts.set(label, { label: label, amount: amount, deals: 0, success: 0 });
            }
            const bucket = amounts.get(label);
            bucket.deals += 1;
            if (success) bucket.success += 1;
          }
          // Contrats pris par moi-même (sous-ensemble des précédents).
          if (hasTeam && Number(deal.declarer_seat) === Number(row.my_seat)) {
            stats.contracts.asDeclarer.deals += 1;
            if (success) stats.contracts.asDeclarer.success += 1;
          }
          // Coinches : posées par mon équipe (réussies si le contrat chute)
          // ou subies (tenues si le contrat est réalisé).
          const coined = deal.coinche && deal.coinche !== "NONE";
          if (coined && myTeam !== null &&
              deal.coinche_by_team !== null && deal.coinche_by_team !== undefined) {
            if (Number(deal.coinche_by_team) === myTeam) {
              stats.coinches.made += 1;
              if (!success) stats.coinches.madeWon += 1;
            } else {
              stats.coinches.suffered += 1;
              if (success) stats.coinches.sufferedHeld += 1;
            }
          }
        }
      }
      stats.targets = Array.from(targets.values()).sort((a, b) => a.target - b.target);
      stats.contracts.byAmount = Array.from(amounts.values()).sort((a, b) => a.amount - b.amount);
      return stats;
    }

    function renderProfile(rows) {
      const body = byId("profile-body");
      if (!body) return;
      const stats = computeStats(rows);
      const diff = stats.pointsFor - stats.pointsAgainst;
      const signedDiff = (diff > 0 ? "+" : "") + diff;
      let html =
        '<div class="profile-kpis">' +
        '<div class="profile-kpi"><b>' + stats.games + "</b><span>parties</span></div>" +
        '<div class="profile-kpi"><b>' + stats.wins + "</b><span>victoires</span></div>" +
        '<div class="profile-kpi"><b>' + pctText(stats.wins, stats.decided) + "</b><span>taux de victoire</span></div>" +
        '<div class="profile-kpi"><b>' + stats.pointsFor + "</b><span>points marqués</span></div>" +
        '<div class="profile-kpi"><b>' + stats.pointsAgainst + "</b><span>points adverses</span></div>" +
        '<div class="profile-kpi"><b>' + signedDiff + "</b><span>différentiel</span></div>" +
        "</div>";

      html += '<div class="profile-section"><h3>Réussite des contrats</h3>';
      if (!stats.contracts.deals) {
        html += '<p class="history-empty">' + (stats.analysedDeals
          ? "Aucun contrat pris par ton équipe pour l'instant."
          : "Les statistiques de contrats démarreront avec les prochaines parties jouées.") + "</p>";
      } else {
        html += '<table class="profile-table"><thead><tr><th>Contrat</th><th>Pris</th><th>Réussis</th><th>%</th></tr></thead><tbody>';
        for (const bucket of stats.contracts.byAmount) {
          html += "<tr><td>" + escapeHtml(bucket.label) + "</td><td>" + bucket.deals +
            "</td><td>" + bucket.success + "</td><td>" + pctText(bucket.success, bucket.deals) + "</td></tr>";
        }
        html += '</tbody><tfoot><tr><td>Total</td><td>' + stats.contracts.deals + "</td><td>" +
          stats.contracts.success + "</td><td>" +
          pctText(stats.contracts.success, stats.contracts.deals) + "</td></tr></tfoot></table>";
        html += '<p class="profile-line">Comme preneur : <b>' + stats.contracts.asDeclarer.success +
          "</b> réussi(s) sur <b>" + stats.contracts.asDeclarer.deals + "</b> (" +
          pctText(stats.contracts.asDeclarer.success, stats.contracts.asDeclarer.deals) + ").</p>";
      }
      html += "</div>";

      html += '<div class="profile-section"><h3>Coinches</h3>' +
        '<p class="profile-line">Posées : <b>' + stats.coinches.made + "</b> · contrats fait chuter : <b>" +
        stats.coinches.madeWon + "</b></p>" +
        '<p class="profile-line">Subies : <b>' + stats.coinches.suffered + "</b> · contrats tenus : <b>" +
        stats.coinches.sufferedHeld + "</b></p>" +
        "</div>";

      html += '<div class="profile-section"><h3>Victoires par score cible</h3>';
      if (!stats.targets.length) {
        html += '<p class="history-empty">Aucune partie terminée pour l\'instant.</p>';
      } else {
        html += '<table class="profile-table"><thead><tr><th>Cible</th><th>Parties</th><th>Victoires</th><th>%</th></tr></thead><tbody>';
        for (const bucket of stats.targets) {
          html += "<tr><td>" + escapeHtml(bucket.target) + " pts</td><td>" + bucket.games +
            "</td><td>" + bucket.wins + "</td><td>" + pctText(bucket.wins, bucket.games) + "</td></tr>";
        }
        html += "</tbody></table>";
      }
      html += "</div>";

      html += '<div class="profile-section"><h3>Historique des parties</h3>';
      if (!rows.length) {
        html += '<p class="history-empty">Aucune partie enregistrée pour l\'instant. ' +
          "Ta prochaine partie terminée s'affichera ici, sur n'importe quel appareil.</p>";
      } else {
        const shown = rows.slice(0, 50);
        html += '<div class="history-list profile-history">' + shown.map(historyItem).join("") + "</div>";
        if (rows.length > shown.length) {
          html += '<p class="profile-line">Les ' + shown.length + " dernières parties sur " + rows.length + ".</p>";
        }
      }
      html += "</div>";
      body.innerHTML = html;
    }

    async function fetchGames(withSummaries) {
      const columns = "played_at,room_code,target_score,donne_count,score_a,score_b,winner_team,my_team,my_seat" +
        (withSummaries ? ",game_data->deal_summaries" : "");
      const pageSize = 500;
      const rows = [];
      for (let from = 0; from < 5000; from += pageSize) {
        const { data, error } = await client
          .from("game_history")
          .select(columns)
          .order("played_at", { ascending: false })
          .range(from, from + pageSize - 1);
        if (error) return { error: error };
        rows.push(...(data || []));
        if (!data || data.length < pageSize) break;
      }
      return { rows: rows };
    }

    let homeDashboardRequest = 0;
    async function refreshHomeDashboard() {
      const message = byId("home-account-message");
      const statsPanel = byId("home-account-stats");
      if (!message || !statsPanel) return;
      const request = ++homeDashboardRequest;
      if (!session) {
        message.textContent = "Connecte-toi pour retrouver tes résultats et tes statistiques sur tous tes appareils.";
        statsPanel.classList.add("hidden");
        return;
      }

      statsPanel.classList.add("hidden");
      message.textContent = "Chargement de tes statistiques…";
      const userId = session.user && session.user.id;
      let result;
      try {
        result = await fetchGames(true);
        if (result.error) {
          const detail = (result.error.message || "") + " " + (result.error.code || "");
          if (/deal_summaries|PGRST100|parse/i.test(detail)) result = await fetchGames(false);
        }
      } catch (error) {
        if (request === homeDashboardRequest && session && session.user.id === userId) {
          message.textContent = "Impossible de charger tes statistiques pour le moment.";
          console.warn("[auth] statistiques du tableau de bord indisponibles :", error);
        }
        return;
      }
      if (request !== homeDashboardRequest || !session || session.user.id !== userId) return;
      if (result.error) {
        message.textContent = humanError(result.error);
        return;
      }

      const stats = computeStats(result.rows || []);
      byId("home-stat-games").textContent = String(stats.games);
      byId("home-stat-wins").textContent = String(stats.wins);
      byId("home-stat-rate").textContent = pctText(stats.wins, stats.decided);
      const difference = stats.pointsFor - stats.pointsAgainst;
      byId("home-stat-difference").textContent =
        "Différentiel de points : " + (difference > 0 ? "+" : "") + difference;
      byId("home-stat-difference").classList.toggle("positive", difference > 0);
      byId("home-stat-difference").classList.toggle("negative", difference < 0);
      message.textContent = stats.games
        ? "Bienvenue, " + displayName() + " ! Voici ton bilan."
        : "Aucune partie terminée pour l’instant. Tes résultats apparaîtront ici.";
      statsPanel.classList.remove("hidden");
    }

    async function openProfile() {
      ensureProfileOverlay();
      const body = byId("profile-body");
      const nameEl = byId("profile-name");
      if (nameEl) nameEl.textContent = displayName();
      if (body) body.innerHTML = '<p class="history-empty">Chargement…</p>';
      toggle("profile-overlay", true);
      let result = await fetchGames(true);
      if (result.error) {
        // Repli si la sélection de chemin JSON n'est pas supportée : on
        // récupère quand même l'historique, sans les statistiques de contrats.
        const detail = (result.error.message || "") + " " + (result.error.code || "");
        if (/deal_summaries|PGRST100|parse/i.test(detail)) result = await fetchGames(false);
      }
      if (result.error) {
        if (body) body.innerHTML = '<p class="history-empty">' + escapeHtml(humanError(result.error)) + "</p>";
        return;
      }
      renderProfile(result.rows || []);
    }

    async function openHistory() {
      toggle("history-overlay", true);
      const stats = byId("history-stats");
      const list = byId("history-list");
      if (stats) stats.textContent = "Chargement…";
      if (list) list.innerHTML = "";
      const { data, error } = await client
        .from("game_history")
        .select("played_at, room_code, target_score, donne_count, score_a, score_b, winner_team, my_team")
        .order("played_at", { ascending: false })
        .limit(50);
      if (error) {
        if (stats) stats.textContent = "";
        if (list) {
          list.innerHTML =
            '<p class="history-empty">' + escapeHtml(humanError(error)) + "</p>";
        }
        return;
      }
      renderHistory(data || []);
    }

    const closeHistoryButton = byId("btn-history-close");
    if (closeHistoryButton) {
      closeHistoryButton.addEventListener("click", () => toggle("history-overlay", false));
    }

    // ----------------------------------------------------------------
    // Fin d'une partie : une ligne par partie et par identité (compte
    // connecté ou invité anonyme). Les 4 joueurs et le détail de chaque
    // donne sont enregistrés.
    // ----------------------------------------------------------------
    api.recordGameEnd = async function recordGameEnd(state) {
      if (!state || !state.game_over) return;
      const gameId = state.game_id;
      if (!gameId || savedGames.has(gameId)) return;
      if (state.winner_team === null || state.winner_team === undefined) return;

      const scores = state.cumulative_scores || {};
      const seat = state.your_seat;
      const seatNumber = Number.isInteger(seat) ? seat : null;

      // Identité du joueur qui enregistre : username si connecté, id
      // anonyme sinon.
      let playerId;
      let userId = null;
      if (session) {
        userId = session.user.id;
        const meta = session.user.user_metadata || {};
        // Jamais l'email : username, sinon l'id technique du compte.
        playerId = meta.username || String(session.user.id);
      } else {
        playerId = getOrCreateAnonId();
      }

      // Les 4 joueurs de la partie, avec leur nature (humain/bot) et leur
      // identité (username / id anonyme / id bot) quand connue.
      const botProfiles = state.bot_profiles || {};
      const seats = ["0", "1", "2", "3"];
      const seatNames = {};
      for (const s of seats) {
        seatNames[s] = String(state.seats_names && state.seats_names[s] || "");
      }

      // Détail complet de la partie (toutes les donnes, contrats, scores,
      // plis, etc.) — stocké en JSON dans game_data.
      const deals = state.completed_deals || [];
      // Résumés compacts des donnes terminées (résultat exact calculé par le
      // serveur) : la fiche de profil les lit sans télécharger mains et plis.
      const dealSummaries = deals
        .map(deal => (deal && deal.result) || null)
        .filter(Boolean);
      const gameData = {
        target_score: Number(state.target_score) || 0,
        donne_count: Number(state.donne_number) || 0,
        players: {},
        deals: deals,
        deal_summaries: dealSummaries,
      };
      for (const [s, name] of Object.entries(state.seats_names || {})) {
        const isBot = Object.prototype.hasOwnProperty.call(botProfiles, s);
        gameData.players[s] = {
          name: name,
          kind: isBot ? "bot" : "human",
          identity: isBot
            ? (botProfiles[s] && botProfiles[s].id) || null
            : (s === String(state.your_seat) ? playerId : null),
        };
      }

      const row = {
        user_id: userId,
        player_id: playerId,
        game_id: gameId,
        room_code: state.code || null,
        target_score: gameData.target_score,
        donne_count: gameData.donne_count,
        my_seat: seatNumber,
        my_team: seatNumber === null ? null : seatNumber % 2,
        host_player_id: seatNames["0"] || null,
        seat1: seatNames["0"] || null,
        seat2: seatNames["1"] || null,
        seat3: seatNames["2"] || null,
        seat4: seatNames["3"] || null,
        score_a: Number(scores["0"]) || 0,
        score_b: Number(scores["1"]) || 0,
        winner_team: Number(state.winner_team),
        game_data: gameData || null,
      };

      savedGames.add(gameId);
      const tries = (attempts.get(gameId) || 0) + 1;
      attempts.set(gameId, tries);
      const { error } = await client.from("game_history").insert(row);
      // 23505 : déjà enregistrée (contrainte unique player_id + game_id).
      if (!error || error.code === "23505") {
        if (!error && session) refreshHomeDashboard();
        return;
      }
      console.warn("[auth] partie non enregistrée :", error.message);
      // Deux ou trois diffusion sont émises en fin de partie : on autorise
      // une nouvelle tentative, sans boucle infinie en cas d'erreur RLS.
      if (tries < 3) savedGames.delete(gameId);
    };

    // Parties jouées en invité sur cet appareil : rattachées au compte dès la
    // connexion, puis l'id anonyme est oublié (les suivantes iront au compte).
    async function claimAnonymousGames() {
      let anonId = null;
      try { anonId = localStorage.getItem(ANON_STORAGE_KEY); } catch (error) { /* ignore */ }
      if (!anonId) return;
      const { error } = await client.rpc("claim_anonymous_games", { p_anon_id: anonId });
      if (error) {
        console.warn("[auth] parties invité non rattachées :", error.message);
        return;
      }
      try { localStorage.removeItem(ANON_STORAGE_KEY); } catch (error) { /* ignore */ }
    }

    // ----------------------------------------------------------------
    // Écoute de session
    // ----------------------------------------------------------------
    client.auth.onAuthStateChange((event, nextSession) => {
      session = nextSession || null;
      api.session = session;
      renderAccount();
      if (event === "SIGNED_IN" && session) claimAnonymousGames();
      if (event === "PASSWORD_RECOVERY") {
        setMode("recovery");
        toggle("auth-overlay", true);
      }
    });

    const { data } = await client.auth.getSession();
    session = data.session;
    api.session = session;
    api.computeStats = computeStats;
    api.enabled = true;
    renderAccount();
    const area = byId("auth-area");
    if (area) area.classList.remove("hidden");
  }
})();
