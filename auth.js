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

  // API appelée par app.js pour enregistrer la fin d'une partie et lire les
  // notes BeloElo (bots et compte connecté).
  const api = {
    enabled: false,
    session: null,
    recordGameEnd() {},
    getBotRating() { return null; },
    getHumanRating() { return null; },
    currentUserId() { return null; },
    listCustomDecks() {
      return Promise.resolve({ ok: false, unavailable: true, decks: [] });
    },
    saveCustomDeck() {
      return Promise.resolve({ ok: false, unavailable: true });
    },
    deleteCustomDeck() {
      return Promise.resolve({ ok: false, unavailable: true });
    },
  };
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

    // ----------------------------------------------------------------
    // Jeux de cartes personnalisés : persistés par compte dans Supabase.
    // RLS garantit qu'un compte ne lit et ne modifie que ses propres jeux.
    // ----------------------------------------------------------------
    function cloudDeckUserId() {
      return (session && session.user && session.user.id) || null;
    }

    api.listCustomDecks = async function listCustomDecks() {
      const userId = cloudDeckUserId();
      if (!userId) return { ok: false, unauthorized: true, decks: [] };
      try {
        const { data, error } = await client
          .from("custom_decks")
          .select("deck_key,name,cards")
          .order("created_at", { ascending: true });
        if (error) {
          return { ok: false, error: error.message || "lecture impossible", decks: [] };
        }
        const decks = [];
        (data || []).forEach(row => {
          if (!row || typeof row.deck_key !== "string") return;
          decks.push({
            id: row.deck_key,
            name: typeof row.name === "string" ? row.name : "",
            cards: row.cards && typeof row.cards === "object" && !Array.isArray(row.cards)
              ? row.cards : {},
          });
        });
        return { ok: true, decks: decks };
      } catch (error) {
        return { ok: false, error: "lecture impossible", decks: [] };
      }
    };

    api.saveCustomDeck = async function saveCustomDeck(deck) {
      const userId = cloudDeckUserId();
      if (!userId) return { ok: false, unauthorized: true };
      if (!deck || typeof deck.id !== "string" || !deck.id) {
        return { ok: false, error: "jeu invalide" };
      }
      try {
        const { error } = await client
          .from("custom_decks")
          .upsert({
            user_id: userId,
            deck_key: deck.id,
            name: typeof deck.name === "string" ? deck.name : "",
            cards: deck.cards && typeof deck.cards === "object" ? deck.cards : {},
          }, { onConflict: "user_id,deck_key" });
        if (error) {
          return { ok: false, error: error.message || "enregistrement impossible" };
        }
        return { ok: true };
      } catch (error) {
        return { ok: false, error: "enregistrement impossible" };
      }
    };

    api.deleteCustomDeck = async function deleteCustomDeck(deckId) {
      const userId = cloudDeckUserId();
      if (!userId) return { ok: false, unauthorized: true };
      if (typeof deckId !== "string" || !deckId) {
        return { ok: false, error: "jeu invalide" };
      }
      try {
        const { error } = await client
          .from("custom_decks")
          .delete()
          .eq("user_id", userId)
          .eq("deck_key", deckId);
        if (error) {
          return { ok: false, error: error.message || "suppression impossible" };
        }
        return { ok: true };
      } catch (error) {
        return { ok: false, error: "suppression impossible" };
      }
    };

    let mode = "login";
    const attempts = new Map();   // game_id -> tentatives d'enregistrement
    const savedGames = new Set(); // game_id déjà enregistrés (anti-doublon)

    // ----------------------------------------------------------------
    // BeloElo : cache des notes des bots (lecture publique) et de la
    // note du compte connecté (RLS : chacun ne lit que la sienne).
    // ----------------------------------------------------------------
    const botRatings = new Map(); // bot_id -> { rating, games }
    let humanRating = null;       // { rating, games } du compte connecté
    let humanRatingUserId = null;
    let humanRatingError = false;
    let humanRatingRequest = 0;
    let botRatingsRequested = false;

    function finiteNumber(value) {
      const number = Number(value);
      return Number.isFinite(number) ? number : null;
    }

    function formatRating(value) {
      const number = finiteNumber(value);
      return number === null ? "—" : number.toFixed(1);
    }

    function formatGames(games) {
      const number = Math.max(0, Math.round(Number(games) || 0));
      return number.toLocaleString("fr-FR") + (number > 1 ? " parties" : " partie");
    }

    function ratingEntryText(entry) {
      if (!entry) return "";
      return "BeloElo : " + formatRating(entry.rating) + " · " + formatGames(entry.games);
    }

    function dispatchBeloElo() {
      const bots = {};
      botRatings.forEach((value, key) => { bots[key] = Object.assign({}, value); });
      try {
        window.dispatchEvent(new CustomEvent("belote-beloelo-updated", {
          detail: {
            bots: bots,
            human: humanRating ? Object.assign({}, humanRating) : null,
          },
        }));
      } catch (error) { /* navigateur sans CustomEvent : sans conséquence */ }
    }

    function notifyAuthChanged() {
      try {
        window.dispatchEvent(new CustomEvent("belote-auth-changed", {
          detail: {
            userId: (session && session.user && session.user.id) || null,
          },
        }));
      } catch (error) { /* navigateur sans CustomEvent : sans conséquence */ }
    }

    async function fetchBotRatings() {
      if (botRatingsRequested) return;
      botRatingsRequested = true;
      try {
        const { data, error } = await client
          .from("beloelo_players")
          .select("bot_id,rating,games")
          .eq("kind", "bot");
        if (error) {
          botRatingsRequested = false;
          console.warn("[beloelo] notes des bots indisponibles :", error.message);
          return;
        }
        botRatings.clear();
        for (const row of data || []) {
          if (!row || !row.bot_id) continue;
          const rating = finiteNumber(row.rating);
          if (rating === null) continue;
          botRatings.set(String(row.bot_id), {
            rating: rating,
            games: Math.max(0, Number(row.games) || 0),
          });
        }
        dispatchBeloElo();
      } catch (error) {
        botRatingsRequested = false;
        console.warn("[beloelo] notes des bots indisponibles :", error);
      }
    }

    let homeEloHistoryRequest = 0;
    async function refreshHomeEloChart() {
      const chart = byId("home-elo-chart");
      const userId = session && session.user && session.user.id;
      const request = ++homeEloHistoryRequest;
      if (!chart || !userId) {
        if (chart) chart.innerHTML = "";
        return;
      }
      chart.innerHTML = '<p class="history-empty">Chargement de l’évolution BeloElo…</p>';
      try {
        const { data, error } = await client.rpc("beloelo_rating_history", {
          p_user_id: userId,
        });
        if (request !== homeEloHistoryRequest || !session || session.user.id !== userId) return;
        if (error) throw error;
        renderEloChart(chart, (Array.isArray(data) ? data : []).map(row => ({
          x: Number(row.game_count),
          y: Number(row.rating),
        })), {
          title: "Évolution de ton BeloElo",
          emptyText: "L’évolution apparaîtra après ta première partie cotée.",
          formatValue: value => Math.round(value).toLocaleString("fr-FR"),
        });
      } catch (error) {
        if (request !== homeEloHistoryRequest) return;
        chart.innerHTML = '<p class="history-empty">Évolution BeloElo indisponible.</p>';
        console.warn("[beloelo] historique de note indisponible :", error);
      }
    }

    function renderEloChart(container, points, options) {
      const opts = options || {};
      const data = (Array.isArray(points) ? points : []).filter(point =>
        Number.isFinite(point.x) && Number.isFinite(point.y)
      );
      if (!data.length) {
        container.innerHTML = '<p class="history-empty">' + escapeHtml(
          opts.emptyText || "Aucune évolution enregistrée pour l’instant."
        ) + "</p>";
        return;
      }

      const width = 640;
      const height = 220;
      const left = 46;
      const right = 18;
      const top = 18;
      const bottom = 34;
      const xMin = Math.min.apply(null, data.map(point => point.x));
      const xMax = Math.max.apply(null, data.map(point => point.x));
      let yMin = Math.min.apply(null, data.map(point => point.y));
      let yMax = Math.max.apply(null, data.map(point => point.y));
      const padding = Math.max((yMax - yMin) * 0.16, opts.padding || 10);
      yMin -= padding;
      yMax += padding;
      const xAt = value => left + (xMax === xMin ? 0.5 :
        (value - xMin) / (xMax - xMin)) * (width - left - right);
      const yAt = value => height - bottom -
        ((value - yMin) / (yMax - yMin)) * (height - top - bottom);
      const coords = data.map(point => xAt(point.x).toFixed(1) + "," + yAt(point.y).toFixed(1));
      const titleId = "elo-chart-" + (container.id || "data") + "-title";
      const formatValue = opts.formatValue || (value => value.toFixed(1));
      const lowLabel = escapeHtml(formatValue(Math.min.apply(null, data.map(point => point.y))));
      const highLabel = escapeHtml(formatValue(Math.max.apply(null, data.map(point => point.y))));
      const firstX = escapeHtml(String(xMin));
      const lastX = escapeHtml(String(xMax));
      container.innerHTML =
        '<svg class="elo-chart" viewBox="0 0 ' + width + " " + height +
        '" role="img" aria-labelledby="' + titleId + '">' +
          '<title id="' + titleId + '">' + escapeHtml(opts.title || "Évolution BeloElo") + "</title>" +
          '<line class="elo-chart-grid" x1="' + left + '" y1="' + top + '" x2="' + (width - right) +
            '" y2="' + top + '"></line>' +
          '<line class="elo-chart-grid" x1="' + left + '" y1="' + (height - bottom) + '" x2="' +
            (width - right) + '" y2="' + (height - bottom) + '"></line>' +
          '<text class="elo-chart-label" x="' + (left - 7) + '" y="' + (top + 4) + '" text-anchor="end">' +
            highLabel + "</text>" +
          '<text class="elo-chart-label" x="' + (left - 7) + '" y="' + (height - bottom + 4) +
            '" text-anchor="end">' + lowLabel + "</text>" +
          '<polyline class="elo-chart-line" points="' + coords.join(" ") + '"></polyline>' +
          data.map(point => '<circle class="elo-chart-point" cx="' + xAt(point.x).toFixed(1) +
            '" cy="' + yAt(point.y).toFixed(1) + '" r="3"></circle>').join("") +
          '<text class="elo-chart-label" x="' + left + '" y="' + (height - 8) + '">' + firstX + "</text>" +
          '<text class="elo-chart-label" x="' + (width - right) + '" y="' + (height - 8) +
            '" text-anchor="end">' + lastX + "</text>" +
        "</svg>";
    }

    async function fetchHumanRating() {
      const request = ++humanRatingRequest;
      if (!session || !session.user) {
        humanRating = null;
        humanRatingUserId = null;
        humanRatingError = false;
        renderHumanRating();
        dispatchBeloElo();
        return;
      }
      const userId = session.user.id;
      humanRatingError = false;
      try {
        const { data, error } = await client
          .from("beloelo_players")
          .select("rating,games")
          .eq("kind", "human")
          .eq("user_id", userId)
          .maybeSingle();
        if (request !== humanRatingRequest || !session || !session.user || session.user.id !== userId) return;
        if (error) {
          humanRatingError = true;
          renderHumanRating();
          console.warn("[beloelo] note du compte indisponible :", error.message);
          return;
        }
        const rating = data ? finiteNumber(data.rating) : null;
        humanRating = {
          rating: rating === null ? 1500 : rating,
          games: data ? Math.max(0, Number(data.games) || 0) : 0,
        };
        humanRatingUserId = userId;
        renderHumanRating();
        dispatchBeloElo();
      } catch (error) {
        if (request !== humanRatingRequest) return;
        humanRatingError = true;
        renderHumanRating();
        console.warn("[beloelo] note du compte indisponible :", error);
      }
    }

    function humanRatingLine() {
      if (!session) return "";
      if (humanRating) return ratingEntryText(humanRating);
      return humanRatingError ? "BeloElo indisponible" : "BeloElo : chargement…";
    }

    function beloEloSectionHtml(entry, options) {
      const opts = options || {};
      const prefix = opts.idPrefix || "profile-beloelo";
      const rating = entry ? formatRating(entry.rating) : "…";
      const games = entry
        ? formatGames(entry.games) + " jouée" + (entry.games > 1 ? "s" : "")
        : (opts.unavailable ? "Indisponible" : "Chargement…");
      return (
        '<div class="profile-section" id="' + prefix + '">' +
        '<h3>Classement BeloElo</h3>' +
        '<p class="profile-beloelo-line"><b id="' + prefix + '-rating">' + escapeHtml(rating) +
        '</b><span id="' + prefix + '-games">' + escapeHtml(games) + "</span></p>" +
        "</div>"
      );
    }

    function profileBeloEloHtml() {
      return beloEloSectionHtml(humanRating, { unavailable: humanRatingError });
    }

    function renderHumanRating() {
      const home = byId("home-beloelo");
      if (home) {
        if (!session) {
          home.textContent = "";
          home.classList.add("hidden");
        } else {
          home.textContent = humanRatingLine();
          home.classList.remove("hidden");
        }
      }
      const profileRating = byId("profile-beloelo-rating");
      const profileGames = byId("profile-beloelo-games");
      if (profileRating && profileGames && session) {
        profileRating.textContent = humanRating ? formatRating(humanRating.rating) : "…";
        profileGames.textContent = humanRating
          ? formatGames(humanRating.games) + " jouée" + (humanRating.games > 1 ? "s" : "")
          : (humanRatingError ? "Indisponible" : "Chargement…");
      }
    }

    function applyBeloEloResult(result) {
      if (!result || !result.applied) return;
      const ratings = result.ratings || {};
      const games = result.games || {};
      let changed = false;
      for (const key of Object.keys(ratings)) {
        const rating = finiteNumber(ratings[key]);
        if (rating === null) continue;
        const count = Math.max(0, Number(games[key]) || 0);
        if (key.indexOf("bot:") === 0) {
          botRatings.set(key.slice(4), { rating: rating, games: count });
          changed = true;
        } else if (key.indexOf("user:") === 0 && session && session.user &&
                   key === "user:" + session.user.id) {
          humanRating = { rating: rating, games: count };
          humanRatingUserId = session.user.id;
          humanRatingError = false;
          changed = true;
        }
      }
      if (changed) {
        renderHumanRating();
        dispatchBeloElo();
        refreshHomeEloChart();
      }
    }

    async function recordBeloElo(state, gameId, scores) {
      const botProfiles = state.bot_profiles || {};
      const accounts = state.seat_accounts || {};
      const mySeat = Number.isInteger(state.your_seat) ? state.your_seat : null;
      const currentUserId = (session && session.user && session.user.id) || null;
      const uuidPattern = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
      const participants = ["0", "1", "2", "3"].map(seatKey => {
        if (Object.prototype.hasOwnProperty.call(botProfiles, seatKey)) {
          const profile = botProfiles[seatKey] || {};
          if (profile.id) return { kind: "bot", bot_id: String(profile.id) };
          return { kind: "guest" };
        }
        let accountId = accounts[seatKey];
        // Repli si l'état ne contient pas encore seat_accounts : le siège
        // du joueur connecté lui appartient.
        if (!accountId && currentUserId && mySeat !== null && Number(seatKey) === mySeat) {
          accountId = currentUserId;
        }
        if (typeof accountId === "string" && uuidPattern.test(accountId)) {
          return { kind: "human", user_id: accountId.toLowerCase() };
        }
        return { kind: "guest" };
      });
      try {
        const { data, error } = await client.rpc("beloelo_apply_game", {
          p_game_id: gameId,
          p_participants: participants,
          p_score_a: Number(scores["0"]) || 0,
          p_score_b: Number(scores["1"]) || 0,
        });
        if (error) {
          console.warn("[beloelo] partie non classée :", error.message);
          return;
        }
        applyBeloEloResult(data);
      } catch (error) {
        console.warn("[beloelo] partie non classée :", error);
      }
    }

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

    function setAccountMenuOpen(open) {
      toggle("account-menu", open);
      const trigger = byId("btn-account-menu");
      if (trigger) trigger.setAttribute("aria-expanded", String(Boolean(open)));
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

    function avatarInitial(name) {
      const raw = String(name || "").trim();
      return raw ? raw.charAt(0).toUpperCase() : "?";
    }

    function avatarColor(name) {
      let hash = 0;
      for (const ch of String(name || "")) hash = ((hash << 5) - hash + ch.charCodeAt(0)) | 0;
      return "hsl(" + (Math.abs(hash) % 360) + ", 70%, 52%)";
    }

    function storedAvatar() {
      try { return localStorage.getItem("belote_avatar"); } catch (error) { return null; }
    }

    function avatarButton(id, name) {
      const stored = storedAvatar();
      const image = stored
        ? '<img id="' + id + '-img" class="auth-avatar-img" src="' + escapeHtml(stored) + '" alt="Avatar">'
        : '<span id="' + id + '-mark" class="auth-avatar-mark" aria-hidden="true">' + escapeHtml(avatarInitial(name)) + "</span>";
      return '<button type="button" id="' + id + '" class="auth-avatar" aria-label="Mon profil" title="Mon profil">' + image + "</button>";
    }

    function applyAvatar(id, name) {
      const btn = byId(id);
      const img = byId(id + "-img");
      const mark = byId(id + "-mark");
      const stored = storedAvatar();
      if (!btn) return;
      btn.style.backgroundColor = stored ? "" : avatarColor(name);
      if (img && mark) {
        if (stored) {
          img.src = stored;
          img.classList.remove("hidden");
          mark.classList.add("hidden");
        } else {
          mark.textContent = avatarInitial(name);
          mark.classList.remove("hidden");
          img.classList.add("hidden");
          img.src = "";
        }
      }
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
        if (input && !input.value.trim()) {
          input.value = value;
          input.dispatchEvent(new Event("input", { bubbles: true }));
        }
      });
    }

    function renderAccount() {
      const area = byId("auth-area");
      if (!area) return;
      const dashboard = byId("home-account-dashboard");
      if (dashboard) dashboard.classList.remove("hidden");
      const accountId = (session && session.user && session.user.id) || null;
      if (humanRatingUserId !== accountId) {
        humanRating = null;
        humanRatingUserId = accountId;
        humanRatingError = false;
      }
      renderHumanRating();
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
        refreshHomeEloChart();
        return;
      }
      const label = displayName();
      const email = (session.user && session.user.email) || label;
      area.innerHTML =
        '<div class="auth-user-row">' +
        avatarButton("btn-profile", label) +
        '<div class="auth-desktop-actions">' +
          '<button type="button" id="btn-friends" class="auth-chip">Amis</button>' +
          '<button type="button" id="btn-account-history" class="auth-chip">Historique</button>' +
          '<button type="button" id="btn-logout" class="auth-chip">Déconnexion</button>' +
        '</div>' +
        '<button type="button" id="btn-account-menu" class="auth-chip account-menu-trigger" aria-controls="account-menu" aria-expanded="false">Compte <span aria-hidden="true">▾</span></button>' +
        '<div id="account-menu" class="account-menu hidden" role="group" aria-label="Actions du compte">' +
          '<button type="button" class="account-menu-item" data-account-action="profile">Profil</button>' +
          '<button type="button" class="account-menu-item" data-account-action="friends">Amis</button>' +
          '<button type="button" class="account-menu-item" data-account-action="history">Historique</button>' +
          '<button type="button" class="account-menu-item" data-account-action="logout">Déconnexion</button>' +
        '</div>' +
        "</div>";
      const profile = byId("btn-profile");
      if (profile) profile.onclick = () => {
        setAccountMenuOpen(false);
        openProfile();
      };
      const friendsButton = byId("btn-friends");
      if (friendsButton) friendsButton.onclick = openFriends;
      const historyButton = byId("btn-account-history");
      if (historyButton) historyButton.onclick = openHistoryList;
      const logout = byId("btn-logout");
      if (logout) logout.onclick = signOut;
      const menuTrigger = byId("btn-account-menu");
      if (menuTrigger) menuTrigger.onclick = () => {
        setAccountMenuOpen(menuTrigger.getAttribute("aria-expanded") !== "true");
      };
      const accountMenu = byId("account-menu");
      if (accountMenu) {
        accountMenu.onclick = event => {
          const item = event.target.closest("[data-account-action]");
          if (!item) return;
          setAccountMenuOpen(false);
          const actions = {
            profile: openProfile,
            friends: openFriends,
            history: openHistoryList,
            logout: signOut,
          };
          const action = actions[item.getAttribute("data-account-action")];
          if (action) action();
        };
      }
      prefillName(label);
      fetchHumanRating();
      refreshHomeDashboard();
      refreshHomeEloChart();
      const dashboardTitle = byId("home-dashboard-title");
      if (dashboardTitle) {
        dashboardTitle.style.cursor = "pointer";
        dashboardTitle.title = "Voir le profil complet";
        dashboardTitle.role = "button";
        dashboardTitle.tabIndex = 0;
        dashboardTitle.onclick = openProfile;
        dashboardTitle.onkeydown = event => { if (event.key === "Enter") openProfile(); };
      }
      applyAvatar("btn-profile", label);
    }

    async function signOut() {
      const { error } = await client.auth.signOut();
      if (error) {
        toast(humanError(error));
        return;
      }
      toast("Déconnecté. Mode invité.");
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
      const id = row.id || row.game_id || "";
      return (
        '<button type="button" class="history-item history-clickable" data-history-id="' +
        escapeHtml(id) + '" title="Voir le détail de la partie">' +
        "<span class=\"hist-main\">" +
        '<span class="hist-when">' + escapeHtml(formatDate(row.played_at)) + salon + "</span>" +
        '<span class="hist-meta ' + outcomeClass + '">' + outcome + " · " +
        escapeHtml(row.donne_count || 0) + " donnes · " + escapeHtml(row.target_score || 0) + " pts</span>" +
        "</span>" +
        '<span class="hist-score" title="Équipe A – Équipe B">' +
        escapeHtml(row.score_a || 0) + " – " + escapeHtml(row.score_b || 0) +
        "</span>" +
        "</button>"
      );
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
        '<div class="profile-head">' +
        '<button type="button" id="profile-avatar" class="profile-avatar" aria-label="Avatar du profil" title="Changer l\'avatar">' +
        '<img id="profile-avatar-img" class="profile-avatar-img hidden" src="" alt="Avatar">' +
        '<span id="profile-avatar-mark" class="profile-avatar-mark" aria-hidden="true">👤</span>' +
        '</button>' +
        '<div class="profile-identity">' +
        '<h2 id="profile-title"></h2>' +
        '</div>' +
        '</div>' +
        '<div id="profile-avatar-pick" class="profile-avatar-pick hidden">' +
        '<label class="profile-avatar-label" for="profile-avatar-file">Changer l\'avatar</label>' +
        '<input type="file" id="profile-avatar-file" accept="image/*">' +
        '<p class="profile-avatar-hint">L’image reste sur cet appareil : elle n’est envoyée sur aucun serveur.</p>' +
        '</div>' +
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

    function statsHtml(stats, options) {
      const opts = options || {};
      const possessive = opts.possessive === "son" ? "son" : "ton";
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

      html += opts.beloeloHtml !== undefined ? opts.beloeloHtml : profileBeloEloHtml();

      html += '<div class="profile-section"><h3>Réussite des contrats</h3>';
      if (!stats.contracts.deals) {
        html += '<p class="history-empty">' + (stats.analysedDeals
          ? "Aucun contrat pris par " + possessive + " équipe pour l'instant."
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
      return html;
    }

    function renderProfile(rows) {
      const body = byId("profile-body");
      if (!body) return;
      body.innerHTML = statsHtml(computeStats(rows));
    }

    async function fetchGames(withSummaries) {
      const columns = "id,game_id,played_at,room_code,target_score,donne_count,score_a,score_b,winner_team,my_team,my_seat" +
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

    async function fetchGameDetail(id) {
      const { data, error } = await client
        .from("game_history")
        .select("id,game_id,played_at,room_code,target_score,donne_count,score_a,score_b," +
          "winner_team,my_team,my_seat,seat1,seat2,seat3,seat4,game_data")
        .eq("id", id)
        .maybeSingle();
      if (error) return { error: error };
      if (!data) return { error: { message: "Partie introuvable dans ton historique." } };
      if (typeof data.game_data === "string") {
        try { data.game_data = JSON.parse(data.game_data); } catch (error) { data.game_data = {}; }
      }
      return { row: data };
    }

    function renderHomeRecent(rows) {
      const block = byId("home-recent-games-block");
      const list = byId("home-recent-games");
      if (!block || !list) return;
      if (!rows.length) {
        list.innerHTML = "";
        block.classList.add("hidden");
        return;
      }
      list.innerHTML = rows.slice(0, 5).map(historyItem).join("");
      block.classList.remove("hidden");
    }

    // ----------------------------------------------------------------
    // Écran d'historique complet et détail d'une partie (enchères + plis)
    // ----------------------------------------------------------------
    let historyRequest = 0;
    let historyMode = "list";
    let historyReturnTo = "home";
    let historyListRows = null;
    let historyDetailRow = null;
    let historyDetailDealNumber = null;
    let historyDetailStep = 0;

    function ensureHistoryScreen() {
      if (byId("screen-history")) return;
      const section = document.createElement("section");
      section.id = "screen-history";
      section.className = "screen history-screen hidden";
      section.innerHTML =
        '<header class="site-header history-header">' +
          '<button type="button" id="btn-history-back" class="btn btn-ghost history-back">← Retour</button>' +
          '<div class="history-title-wrap">' +
            '<span class="brand-mark" aria-hidden="true">♠</span>' +
            '<div class="brand-copy">' +
              '<strong id="history-screen-title">Historique des parties</strong>' +
              '<small id="history-screen-subtitle"></small>' +
            "</div>" +
          "</div>" +
          '<span class="history-header-spacer" aria-hidden="true"></span>' +
        "</header>" +
        '<main class="history-main"><div id="history-view"></div></main>';
      document.body.appendChild(section);
      byId("btn-history-back").addEventListener("click", historyBack);
    }

    function setHistoryHeader(title, subtitle) {
      const titleEl = byId("history-screen-title");
      if (titleEl) titleEl.textContent = title;
      const sub = byId("history-screen-subtitle");
      if (sub) {
        sub.textContent = subtitle || "";
        sub.classList.toggle("hidden", !subtitle);
      }
    }

    function showHistoryScreen() {
      ensureHistoryScreen();
      const home = byId("screen-home");
      if (home) home.classList.add("hidden");
      byId("screen-history").classList.remove("hidden");
      window.scrollTo(0, 0);
    }

    function hideHistoryScreen() {
      const section = byId("screen-history");
      if (section) section.classList.add("hidden");
      const home = byId("screen-home");
      if (home) home.classList.remove("hidden");
      window.scrollTo(0, 0);
    }

    function historyBack() {
      historyRequest++;
      if (historyMode === "detail" && historyReturnTo === "list") {
        renderHistoryList();
        return;
      }
      hideHistoryScreen();
    }

    async function openHistoryList() {
      ensureHistoryScreen();
      const request = ++historyRequest;
      historyMode = "list";
      historyDetailRow = null;
      setHistoryHeader("Historique des parties", displayName());
      showHistoryScreen();
      const view = byId("history-view");
      view.innerHTML = '<p class="history-empty">Chargement de l\'historique…</p>';
      try {
        const result = await fetchGames(false);
        if (request !== historyRequest) return;
        if (result.error) {
          view.innerHTML = '<p class="history-empty">' + escapeHtml(humanError(result.error)) + "</p>";
          return;
        }
        historyListRows = result.rows || [];
        renderHistoryList();
      } catch (error) {
        if (request !== historyRequest) return;
        view.innerHTML = '<p class="history-empty">' + escapeHtml(humanError(error)) + "</p>";
        console.warn("[auth] historique indisponible :", error);
      }
    }

    function renderHistoryList() {
      historyMode = "list";
      historyDetailRow = null;
      setHistoryHeader("Historique des parties", displayName());
      const view = byId("history-view");
      if (!view) return;
      const rows = historyListRows || [];
      if (!rows.length) {
        view.innerHTML = '<p class="history-empty">Aucune partie enregistrée pour l\'instant. ' +
          "Ta prochaine partie terminée s'affichera ici, sur n'importe quel appareil.</p>";
      } else {
        view.innerHTML =
          '<p class="history-page-count">' + rows.length +
          (rows.length === 1 ? " partie enregistrée" : " parties enregistrées") + "</p>" +
          '<div class="history-list history-page-list">' + rows.map(historyItem).join("") + "</div>";
      }
      window.scrollTo(0, 0);
    }

    async function openGameDetail(id, returnTo) {
      if (!id) return;
      ensureHistoryScreen();
      const request = ++historyRequest;
      historyReturnTo = returnTo === "list" ? "list" : "home";
      historyMode = "detail";
      historyDetailRow = null;
      historyDetailDealNumber = null;
      historyDetailStep = 0;
      setHistoryHeader("Détail de la partie", "");
      showHistoryScreen();
      const view = byId("history-view");
      view.innerHTML = '<p class="history-empty">Chargement de la partie…</p>';
      try {
        const result = await fetchGameDetail(id);
        if (request !== historyRequest) return;
        if (result.error) {
          view.innerHTML = '<p class="history-empty">' + escapeHtml(humanError(result.error)) + "</p>";
          return;
        }
        historyDetailRow = result.row;
        renderGameDetail();
      } catch (error) {
        if (request !== historyRequest) return;
        view.innerHTML = '<p class="history-empty">' + escapeHtml(humanError(error)) + "</p>";
        console.warn("[auth] détail de partie indisponible :", error);
      }
    }

    function detailNames(row) {
      const gameData = (row && row.game_data) || {};
      const players = gameData.players || {};
      const names = {};
      ["0", "1", "2", "3"].forEach(seat => {
        const p = players[seat];
        names[seat] = (p && p.name) || row["seat" + (Number(seat) + 1)] ||
          ("Joueur " + (Number(seat) + 1));
      });
      return names;
    }

    function detailDeals(row) {
      const gameData = (row && row.game_data) || {};
      const deals = Array.isArray(gameData.deals) ? gameData.deals.slice() : [];
      return deals
        .filter(deal => deal && deal.contract && Array.isArray(deal.tricks))
        .sort((a, b) => Number(a.number) - Number(b.number));
    }

    function detailBidLabel(entry) {
      if (entry.label) return entry.label;
      switch (entry.type) {
        case "PASSE": return "Passe";
        case "COINCHE": return "Coinché";
        case "SURCOINCHE": return "Surcoinché";
        default: {
          const base = entry.is_capot ? "Capot" : String(entry.points ?? "");
          const suitSymbol = {
            PIQUE: "♠", COEUR: "♥", TREFLE: "♣", CARREAU: "♦",
            SANS_ATOUT: "SA", TOUT_ATOUT: "TA",
          }[entry.suit] || "";
          return (base + " " + (entry.symbol || suitSymbol)).trim();
        }
      }
    }

    function cumulativeScores(deals, upTo) {
      let a = 0;
      let b = 0;
      for (const deal of deals) {
        if (Number(deal.number) > upTo) break;
        const res = deal.result;
        if (!res || !res.scores) return null;
        a += Number(res.scores["0"]) || 0;
        b += Number(res.scores["1"]) || 0;
      }
      return [a, b];
    }

    function renderGameDetail() {
      const row = historyDetailRow;
      const view = byId("history-view");
      if (!row || !view) return;
      const names = detailNames(row);
      const deals = detailDeals(row);
      const mySeat = row.my_seat === null || row.my_seat === undefined ? null : Number(row.my_seat);
      const outcome = (row.my_team === null || row.my_team === undefined)
        ? "Sur le plateau"
        : (Number(row.winner_team) === Number(row.my_team) ? "Victoire" : "Défaite");
      const outcomeClass = (row.my_team === null || row.my_team === undefined)
        ? ""
        : (Number(row.winner_team) === Number(row.my_team) ? "history-win" : "history-loss");
      const person = seat => escapeHtml(names[String(seat)]) + (mySeat === seat ? " (toi)" : "");
      let html =
        '<section class="game-detail-summary">' +
          '<div class="detail-summary-head">' +
            '<div>' +
              '<h2 class="detail-title">Partie du ' + escapeHtml(formatDate(row.played_at)) + "</h2>" +
              '<p class="detail-meta">' +
                (row.room_code ? "Salon " + escapeHtml(row.room_code) + " · " : "") +
                escapeHtml(row.donne_count || deals.length || 0) + " donnes · objectif " +
                escapeHtml(row.target_score || 0) + " pts" +
              "</p>" +
            "</div>" +
            '<div class="detail-score ' + outcomeClass + '"><span>' + outcome + "</span><b>" +
              escapeHtml(row.score_a || 0) + " – " + escapeHtml(row.score_b || 0) + "</b></div>" +
          "</div>" +
          '<div class="detail-teams">' +
            '<div class="detail-team detail-team-a' + (Number(row.winner_team) === 0 ? " winner" : "") + '">' +
              "<span>Équipe A</span><strong>" + person(0) + " et " + person(2) + "</strong></div>" +
            '<div class="detail-team detail-team-b' + (Number(row.winner_team) === 1 ? " winner" : "") + '">' +
              "<span>Équipe B</span><strong>" + person(1) + " et " + person(3) + "</strong></div>" +
          "</div>" +
        "</section>";
      if (!deals.length) {
        html += '<p class="history-empty">Le détail des donnes n\'est pas disponible pour cette partie.</p>';
        view.innerHTML = html;
        window.scrollTo(0, 0);
        return;
      }
      if (!deals.some(deal => Number(deal.number) === Number(historyDetailDealNumber))) {
        historyDetailDealNumber = Number(deals[deals.length - 1].number);
        historyDetailStep = 0;
      }
      html +=
        '<label class="hand-review-picker detail-deal-picker" for="game-detail-deal">Manche ' +
          '<select id="game-detail-deal">' +
            deals.map(deal => '<option value="' + escapeHtml(deal.number) + '">Donne n°' +
              escapeHtml(deal.number) + "</option>").join("") +
          "</select>" +
        "</label>" +
        '<div id="game-detail-deal-view"></div>';
      view.innerHTML = html;
      const select = byId("game-detail-deal");
      select.value = String(historyDetailDealNumber);
      select.addEventListener("change", () => {
        historyDetailDealNumber = Number(select.value);
        historyDetailStep = 0;
        renderHistoryDeal();
      });
      renderHistoryDeal();
      window.scrollTo(0, 0);
    }

    function renderHistoryDeal() {
      const row = historyDetailRow;
      const container = byId("game-detail-deal-view");
      if (!row || !container) return;
      const deals = detailDeals(row);
      const deal = deals.find(item => Number(item.number) === Number(historyDetailDealNumber));
      if (!deal) return;
      const names = detailNames(row);
      const c = deal.contract || {};
      const res = deal.result || null;
      const coinche = c.coinche_state && c.coinche_state !== "NONE"
        ? (c.coinche_state === "SURCOINCHE" ? " · Surcoinché" : " · Coinché")
        : "";
      let html = '<section class="detail-deal-card">' +
        '<p class="detail-contract"><strong>Contrat :</strong> ' +
          escapeHtml((c.is_capot ? "Capot" : c.points) + " " + c.symbol) +
          " (" + escapeHtml(names[String(c.player)] || "") + ")" + escapeHtml(coinche) +
        "</p>";
      if (res) {
        const teamName = Number(res.declarer_team) === 0 ? "Équipe A" : "Équipe B";
        html += '<p class="detail-result ' + (res.success ? "success" : "failed") + '">' +
          (res.success ? "Contrat réussi" : "Contrat chuté") + " (" + teamName + ")" +
          " · Points de la donne : A " + escapeHtml(res.team_points ? res.team_points["0"] : "—") +
          " · B " + escapeHtml(res.team_points ? res.team_points["1"] : "—") +
          "</p>";
        const cumulative = cumulativeScores(deals, Number(deal.number));
        if (cumulative) {
          html += '<p class="detail-cumulative">Score cumulé après cette donne : <b>Équipe A ' +
            cumulative[0] + " – Équipe B " + cumulative[1] + "</b></p>";
        }
      }
      if (deal.claimed) {
        html += '<p class="detail-claimed">Fin tablée : les derniers plis sont résolus automatiquement.</p>';
      }
      html += "</section>";

      html += '<section class="detail-auction"><h3>Enchères</h3>';
      const bids = Array.isArray(deal.bidding_history) ? deal.bidding_history : [];
      if (bids.length) {
        if (deal.dealer !== null && deal.dealer !== undefined) {
          html += '<p class="detail-dealer">Donneur : ' + escapeHtml(names[String(deal.dealer)] || "") + "</p>";
        }
        html += '<ol class="bid-history">' + bids.map(entry => {
          const seat = Number(entry.seat);
          const type = String(entry.type || "").toLowerCase();
          return '<li class="bid-entry bid-' + escapeHtml(type) + '">' +
            '<span class="bid-seat">' + escapeHtml(names[String(seat)] || ("Joueur " + (seat + 1))) + "</span>" +
            '<span class="bid-label">' + escapeHtml(detailBidLabel(entry)) + "</span></li>";
        }).join("") + "</ol>";
      } else {
        html += '<p class="history-empty">Historique des enchères non enregistré pour cette partie ' +
          "(antérieure à son ajout).</p>";
      }
      html += "</section>";

      html += '<section class="detail-replay"><div id="history-replay"></div></section>';
      container.innerHTML = html;
      renderHistoryReplay(deal);
    }

    function renderHistoryReplay(deal) {
      const row = historyDetailRow;
      const container = byId("history-replay");
      if (!row || !deal || !container) return;
      const names = detailNames(row);
      const mySeat = row.my_seat === null || row.my_seat === undefined ? null : Number(row.my_seat);
      const viewer = Number.isInteger(mySeat) ? mySeat : 0;
      const c = deal.contract || {};
      const tricks = Array.isArray(deal.tricks) ? deal.tricks : [];
      const step = Math.max(0, Math.min(historyDetailStep, tricks.length));
      historyDetailStep = step;
      const currentTrick = step ? tricks[step - 1] : null;
      const tablePlays = currentTrick && Array.isArray(currentTrick.plays) ? currentTrick.plays : [];
      const playedIds = new Set(tricks.slice(0, step)
        .flatMap(trick => (trick.plays || []).map(play => play.card.id)));
      const points = step && currentTrick && currentTrick.team_points
        ? currentTrick.team_points : { "0": 0, "1": 0 };
      const counter = team => '<aside class="review-team-score" data-team="' + team +
        '" aria-label="Points de la donne, équipe ' + (team === 0 ? "A" : "B") + '">' +
        "<small>Équipe " + (team === 0 ? "A" : "B") + "</small><b>" +
        escapeHtml(points[String(team)] ?? 0) + "</b><small>points</small></aside>";
      const status = step === 0 ? "Mains de départ" :
        "Pli " + step + " / " + tricks.length + " · Remporté par " +
        (names[String(currentTrick.winner)] || "") + " · Équipe " +
        (Number(currentTrick.winner) % 2 === 0 ? "A" : "B");
      const symbols = { PIQUE: "♠", COEUR: "♥", TREFLE: "♣", CARREAU: "♦" };
      const ranks = { V: "J", D: "Q", R: "K" };
      const panels = [0, 1, 2, 3].map(seat => {
        const initialHand = (deal.hands && deal.hands[String(seat)]) || [];
        const hand = initialHand.filter(card => !playedIds.has(card.id));
        const suits = [...new Set([...initialHand.map(card => card.suit), ...Object.keys(symbols)])];
        const rows = suits.map(suit => {
          const cards = hand.filter(card => card.suit === suit);
          const red = suit === "COEUR" || suit === "CARREAU";
          return '<div class="review-suit' + (red ? " review-red" : "") +
            (suit === c.suit || c.suit === "TOUT_ATOUT" ? " review-trump" : "") + '">' +
            '<span class="review-symbol" title="' + suit + '">' + symbols[suit] + "</span>" +
            '<span class="review-ranks">' +
            (cards.length
              ? cards.map(card => "<span>" + escapeHtml(ranks[card.rank] || card.rank) + "</span>").join("")
              : '<span class="review-void">—</span>') + "</span></div>";
        }).join("");
        const panel = '<section class="review-hand" data-position="' + ((seat - viewer + 4) % 4) +
          '" data-team="' + (seat % 2) + '"><h3>' +
          escapeHtml(names[String(seat)] + (mySeat === seat ? " (toi)" : "")) + "</h3>" + rows + "</section>";
        return (seat - viewer + 4) % 4 === 2
          ? '<div class="review-north-row">' + counter(0) + panel + counter(1) + "</div>" : panel;
      }).join("");
      const centre = '<div class="review-trick" aria-label="Cartes du pli">' +
        tablePlays.map((play, index) => {
          const card = play.card || {};
          return '<div class="review-play' + (card.color === "red" ? " review-red" : "") +
            (play.seat === currentTrick.winner ? " review-winning" : "") +
            '" data-position="' + ((Number(play.seat) - viewer + 4) % 4) +
            '" title="' + escapeHtml(names[String(play.seat)] || "") + '"><small>' + (index + 1) +
            "</small><b>" + escapeHtml(ranks[card.rank] || card.rank || "") + "</b><span>" +
            escapeHtml(card.symbol || "") + "</span></div>";
        }).join("") +
        (tablePlays.length ? "" : "<small>Pli suivant pour voir<br>les cartes jouées</small>") + "</div>";
      container.innerHTML =
        '<div class="review-navigation detail-navigation">' +
          '<button type="button" id="history-step-prev" class="btn btn-small" aria-label="Pli précédent"' +
            (step === 0 ? " disabled" : "") + ">" +
            '<svg viewBox="0 0 24 24" aria-hidden="true" focusable="false">' +
            '<polyline points="15 5 8 12 15 19" /></svg></button>' +
          '<button type="button" id="history-step-next" class="btn btn-small" aria-label="Pli suivant"' +
            (step === tricks.length ? " disabled" : "") + ">" +
            '<svg viewBox="0 0 24 24" aria-hidden="true" focusable="false">' +
            '<polyline points="9 5 16 12 9 19" /></svg></button>' +
        "</div>" +
        '<p id="history-step-status" role="status">' + escapeHtml(status) + "</p>" +
        '<div class="hand-review-table review-replaying">' + panels +
          '<div class="review-centre">' + centre + "</div></div>" +
        '<p class="review-score-caption">Points de la donne · belotes et dix de der compris</p>';
      const prev = byId("history-step-prev");
      const next = byId("history-step-next");
      if (prev) prev.addEventListener("click", () => {
        historyDetailStep--;
        renderHistoryReplay(deal);
      });
      if (next) next.addEventListener("click", () => {
        historyDetailStep++;
        renderHistoryReplay(deal);
      });
    }

    let homeDashboardRequest = 0;
    async function refreshHomeDashboard() {
      const message = byId("home-account-message");
      const statsPanel = byId("home-account-stats");
      if (!message || !statsPanel) return;
      const request = ++homeDashboardRequest;
      if (!session) {
        message.textContent = "Connecte-toi pour enregistrer tes parties et les retrouver sur tous tes appareils.";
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
        ? "Statistiques de " + displayName() + "."
        : "Aucune partie terminée.";
      renderHomeRecent(result.rows || []);
      statsPanel.classList.remove("hidden");
    }

    function renderProfileAvatar() {
      const name = displayName();
      applyAvatar("profile-avatar", name);
      applyAvatar("btn-profile", name);
      const pick = byId("profile-avatar-pick");
      if (pick) pick.classList.add("hidden");
      const avatarBtn = byId("profile-avatar");
      if (avatarBtn) {
        avatarBtn.onclick = event => {
          event.stopPropagation();
          const pick = byId("profile-avatar-pick");
          if (pick) pick.classList.toggle("hidden");
        };
      }
      const file = byId("profile-avatar-file");
      if (file) {
        file.onchange = event => {
          const picked = event.target.files && event.target.files[0];
          if (!picked) return;
          if (!picked.type || !picked.type.startsWith("image/")) {
            toast("Sélectionne une image (PNG, JPEG, WEBP…).");
            return;
          }
          const reader = new FileReader();
          reader.onload = () => {
            try { localStorage.setItem("belote_avatar", reader.result); } catch (error) { /* stockage indisponible */ }
            renderProfileAvatar();
            file.value = "";
            const pick = byId("profile-avatar-pick");
            if (pick) pick.classList.add("hidden");
            toast("Avatar mis à jour.");
          };
          reader.onerror = () => toast("Impossible de lire l'image.");
          reader.readAsDataURL(picked);
        };
      }
    }

    async function openProfile() {
      ensureProfileOverlay();
      const body = byId("profile-body");
      const titleEl = byId("profile-title");
      if (titleEl) titleEl.textContent = displayName();
      renderProfileAvatar();
      if (body) body.innerHTML = '<p class="history-empty">Chargement…</p>';
      toggle("profile-overlay", true);
      try {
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
      } catch (error) {
        if (body) body.innerHTML = '<p class="history-empty">' + escapeHtml(humanError(error)) + "</p>";
        console.warn("[auth] profil indisponible :", error);
      }
    }

    // ----------------------------------------------------------------
    // Amis : recherche par nom d'utilisateur exact, demandes à accepter,
    // liste et fiche de statistiques agrégées. Tout passe par les RPC
    // Supabase ; aucune main ni partie d'un ami n'est téléchargée.
    // ----------------------------------------------------------------
    let friendSearchRequest = 0;
    let friendListRequest = 0;
    let friendDetailRequest = 0;
    let lastFriendSearch = "";
    let selectedFriend = null;
    let acceptedFriendIds = new Set();

    function ensureFriendsScreen() {
      if (byId("screen-friends")) return;
      const section = document.createElement("section");
      section.id = "screen-friends";
      section.className = "screen friends-screen hidden";
      section.innerHTML =
        '<header class="site-header history-header friends-page-header">' +
          '<button type="button" id="btn-friends-back" class="btn btn-ghost history-back">← Accueil</button>' +
          '<div class="history-title-wrap">' +
            '<span class="brand-mark" aria-hidden="true">♠</span>' +
            '<div class="brand-copy"><strong>Amis</strong><small>Statistiques et synergie de jeu</small></div>' +
          '</div>' +
          '<span class="history-header-spacer" aria-hidden="true"></span>' +
        '</header>' +
        '<main class="friends-page-layout">' +
          '<aside class="friend-directory">' +
            '<form id="friends-search-form" class="friends-search">' +
              '<input id="friends-search-input" type="text" maxlength="20" placeholder="Nom d’utilisateur exact" autocomplete="off" aria-label="Nom d’utilisateur exact" />' +
              '<button type="submit" id="friends-search-submit" class="btn btn-primary btn-small">Chercher</button>' +
            '</form>' +
            '<div id="friends-search-result" class="friends-search-result"></div>' +
            '<section class="friends-section"><h2>Demandes reçues</h2><div id="friends-requests"></div></section>' +
            '<section class="friends-section"><h2>Mes amis</h2><div id="friends-list"></div></section>' +
            '<section class="friends-section"><h2>Demandes envoyées</h2><div id="friends-sent"></div></section>' +
          '</aside>' +
          '<section class="friend-analysis">' +
            '<div id="friend-detail-empty" class="friend-detail-empty">' +
              '<span class="friend-empty-icon" aria-hidden="true">♧</span>' +
              '<h2>Choisis un ami</h2>' +
              '<p>Ses statistiques personnelles et vos résultats en équipe apparaîtront ici.</p>' +
            '</div>' +
            '<div id="friend-detail" class="hidden">' +
              '<header class="friend-detail-header">' +
                '<button type="button" id="btn-friends-list-back" class="btn btn-ghost friends-mobile-back">← Mes amis</button>' +
                '<span id="friend-detail-avatar" class="friend-avatar friend-detail-avatar" aria-hidden="true">?</span>' +
                '<div class="friend-detail-identity"><p class="eyebrow">Profil de l’ami</p><h1 id="friend-detail-name"></h1></div>' +
                '<button type="button" id="btn-friend-remove" class="friend-detail-remove" data-friend-action="remove" title="Retirer cet ami" aria-label="Retirer cet ami">Retirer</button>' +
              '</header>' +
              '<div class="friend-analysis-grid">' +
                '<section class="friend-analysis-panel">' +
                  '<h2>Statistiques personnelles</h2>' +
                  '<div id="friend-personal-stats"></div>' +
                  '<div class="elo-chart-block"><h3>Évolution BeloElo</h3><div id="friend-rating-chart" class="elo-chart-slot"></div></div>' +
                '</section>' +
                '<section class="friend-analysis-panel friend-shared-panel">' +
                  '<div class="friend-shared-heading"><h2>Vos statistiques communes</h2>' +
                    '<label for="friend-games-window">Période' +
                      '<select id="friend-games-window">' +
                        '<option value="10">10 dernières parties</option>' +
                        '<option value="20" selected>20 dernières parties</option>' +
                        '<option value="50">50 dernières parties</option>' +
                        '<option value="0">Toutes les parties</option>' +
                      '</select>' +
                    '</label>' +
                  '</div>' +
                  '<div id="friend-shared-stats"><p class="history-empty">Choisis un ami pour voir vos statistiques.</p></div>' +
                  '<div class="elo-chart-block"><h3>Évolution de la synergie BeloElo</h3>' +
                    '<p class="friend-chart-caption">Le bonus reflète les parties cotées jouées ensemble.</p>' +
                    '<div id="friend-pair-chart" class="elo-chart-slot"></div>' +
                  '</div>' +
                '</section>' +
              '</div>' +
            '</div>' +
          '</section>' +
        '</main>';
      document.body.appendChild(section);

      byId("btn-friends-back").addEventListener("click", closeFriends);
      byId("btn-friends-list-back").addEventListener("click", () => {
        section.classList.remove("friends-detail-active");
        window.scrollTo(0, 0);
      });
      byId("friends-search-form").addEventListener("submit", event => {
        event.preventDefault();
        searchFriend();
      });
      byId("friend-games-window").addEventListener("change", () => {
        if (selectedFriend) loadFriendPairStats(selectedFriend.userId, friendDetailRequest);
      });
      section.addEventListener("click", event => {
        const action = event.target.closest("[data-friend-action]");
        if (!action) return;
        event.preventDefault();
        const act = action.getAttribute("data-friend-action");
        if (act === "view") {
          selectedFriend = Object.assign({}, selectedFriend || {}, {
            userId: action.getAttribute("data-user-id"),
            username: action.getAttribute("data-username"),
            friendshipId: action.getAttribute("data-friendship-id")
          });
        }
        if (act === "remove" && !confirm("Retirer cet ami de votre liste ?")) return;
        handleFriendAction(
          act,
          action.getAttribute("data-friendship-id"),
          action.getAttribute("data-user-id"),
          action.getAttribute("data-username")
        );
      });
    }

    function showFriendsScreen() {
      ensureFriendsScreen();
      const home = byId("screen-home");
      const history = byId("screen-history");
      if (home) home.classList.add("hidden");
      if (history) history.classList.add("hidden");
      byId("screen-friends").classList.remove("hidden");
      window.scrollTo(0, 0);
    }

    function closeFriends() {
      friendDetailRequest++;
      const section = byId("screen-friends");
      const home = byId("screen-home");
      if (section) section.classList.add("hidden");
      if (home) home.classList.remove("hidden");
      window.scrollTo(0, 0);
    }

    async function openFriends() {
      ensureFriendsScreen();
      lastFriendSearch = "";
      const result = byId("friends-search-result");
      if (result) result.innerHTML = "";
      showFriendsScreen();
      await refreshFriends();
    }

    async function refreshFriends() {
      const requestsEl = byId("friends-requests");
      const listEl = byId("friends-list");
      const sentEl = byId("friends-sent");
      if (!requestsEl || !listEl || !sentEl) return;
      const request = ++friendListRequest;
      requestsEl.innerHTML = '<p class="history-empty">Chargement…</p>';
      listEl.innerHTML = "";
      sentEl.innerHTML = "";
      try {
        const { data, error } = await client.rpc("friends_list");
        if (request !== friendListRequest) return;
        if (error) throw error;
        renderFriends(Array.isArray(data) ? data : []);
      } catch (error) {
        if (request !== friendListRequest) return;
        requestsEl.innerHTML = '<p class="history-empty">' + escapeHtml(humanError(error)) + "</p>";
        console.warn("[friends] liste indisponible :", error);
      }
    }

    function friendItemHtml(row, kind) {
      const friendshipId = escapeHtml(row.friendship_id || "");
      const userId = escapeHtml(row.user_id || "");
      const username = row.username || "Joueur";
      const name = escapeHtml(username);
      const avatar =
        '<span class="friend-avatar" style="background:' + avatarColor(username) + '">' +
        escapeHtml(avatarInitial(username)) + "</span>";
      if (kind === "friend") {
        const active = selectedFriend && selectedFriend.userId === row.user_id;
        const activeClass = active ? " is-selected" : "";
        return '<div class="friend-item friend-entry' + activeClass + '">' +
          '<button type="button" class="friend-select" aria-pressed="' + Boolean(active) +
            '" data-friend-action="view" data-user-id="' + userId + '" data-username="' + name + '" data-friendship-id="' + friendshipId + '">' +
            avatar +
            '<span class="friend-summary"><span class="friend-name">' + name + "</span>" +
              friendCompatibilityHtml(row) + "</span>" +
          "</button>" +
        "</div>";
      }
      let actions;
      if (kind === "in") {
        actions =
          '<button type="button" class="btn btn-small btn-primary" data-friend-action="accept" data-friendship-id="' + friendshipId + '">Accepter</button>' +
          '<button type="button" class="btn btn-small" data-friend-action="decline" data-friendship-id="' + friendshipId + '">Refuser</button>';
      } else if (kind === "out") {
        actions =
          '<span class="friend-note">En attente</span>' +
          '<button type="button" class="btn btn-small" data-friend-action="cancel" data-friendship-id="' + friendshipId + '">Annuler</button>';
      }
      return '<div class="friend-item">' +
        avatar +
        '<span class="friend-summary"><span class="friend-name">' + name + "</span></span>" +
        '<span class="friend-actions">' + actions + '</span>' +
        '</div>';
    }

    function friendCompatibilityHtml(row) {
      const games = Math.max(0, Number(row.games_together) || 0);
      const wins = Math.min(games, Math.max(0, Number(row.wins_together) || 0));
      const pairGames = Math.max(0, Number(row.pair_games) || 0);
      const pairBonus = Number(row.pair_bonus);
      const teamRecord = games
        ? wins + "/" + games + " victoires ensemble"
        : "Pas encore de partie ensemble";
      const pairRecord = pairGames && Number.isFinite(pairBonus)
        ? "Synergie " + (pairBonus >= 0 ? "+" : "") + pairBonus.toFixed(1)
        : "Synergie à mesurer";
      return '<span class="friend-compatibility">' + escapeHtml(teamRecord + " · " + pairRecord) + "</span>";
    }

    function renderFriends(rows) {
      const requestsEl = byId("friends-requests");
      const listEl = byId("friends-list");
      const sentEl = byId("friends-sent");
      if (!requestsEl || !listEl || !sentEl) return;
      const incoming = rows.filter(row => row.status === "pending" && row.direction === "in");
      const outgoing = rows.filter(row => row.status === "pending" && row.direction === "out");
      const friends = rows.filter(row => row.status === "accepted");
      acceptedFriendIds = new Set(friends.map(row => String(row.user_id)));
      requestsEl.innerHTML = incoming.length
        ? incoming.map(row => friendItemHtml(row, "in")).join("")
        : '<p class="history-empty">Aucune demande reçue.</p>';
      listEl.innerHTML = friends.length
        ? friends.map(row => friendItemHtml(row, "friend")).join("")
        : '<p class="history-empty">Aucun ami pour l’instant. Cherche un nom d’utilisateur ci-dessus.</p>';
      sentEl.innerHTML = outgoing.length
        ? outgoing.map(row => friendItemHtml(row, "out")).join("")
        : '<p class="history-empty">Aucune demande envoyée.</p>';
      if (selectedFriend && !friends.some(row => row.user_id === selectedFriend.userId)) {
        selectedFriend = null;
        renderFriendDetailEmpty();
      }
    }

    async function searchFriend() {
      const input = byId("friends-search-input");
      const username = input ? input.value.trim().slice(0, 20) : "";
      const resultEl = byId("friends-search-result");
      if (!resultEl) return;
      if (!username) {
        resultEl.innerHTML = '<p class="history-empty">Entre un nom d’utilisateur.</p>';
        return;
      }
      lastFriendSearch = username;
      await runFriendSearch(username, false);
    }

    async function runFriendSearch(username, quiet) {
      const resultEl = byId("friends-search-result");
      if (!resultEl) return;
      const request = ++friendSearchRequest;
      if (!quiet) resultEl.innerHTML = '<p class="history-empty">Recherche…</p>';
      try {
        const { data, error } = await client.rpc("friends_search", { p_username: username });
        if (request !== friendSearchRequest) return;
        if (error) throw error;
        if (!data || !data.found) {
          resultEl.innerHTML = '<p class="history-empty">Aucun compte avec ce nom d’utilisateur.</p>';
          return;
        }
        if (data.self) {
          resultEl.innerHTML = '<p class="history-empty">C’est ton propre compte.</p>';
          return;
        }
        resultEl.innerHTML = friendSearchResultHtml(data);
      } catch (error) {
        if (request !== friendSearchRequest) return;
        resultEl.innerHTML = '<p class="history-empty">' + escapeHtml(humanError(error)) + "</p>";
        console.warn("[friends] recherche impossible :", error);
      }
    }

    function friendSearchResultHtml(data) {
      const username = data.username || "Joueur";
      const name = escapeHtml(username);
      const userId = escapeHtml(data.user_id || "");
      const friendshipId = escapeHtml(data.friendship_id || "");
      let actions;
      if (data.status === "friends") {
        actions = '<button type="button" class="btn btn-small btn-primary" data-friend-action="view" data-user-id="' + userId + '" data-username="' + name + '">Voir les statistiques</button>';
      } else if (data.status === "pending_out") {
        actions = '<span class="friend-note">Demande envoyée</span>' +
          '<button type="button" class="btn btn-small" data-friend-action="cancel" data-friendship-id="' + friendshipId + '">Annuler</button>';
      } else if (data.status === "pending_in") {
        actions = '<span class="friend-note">T’a envoyé une demande</span>' +
          '<button type="button" class="btn btn-small btn-primary" data-friend-action="accept" data-friendship-id="' + friendshipId + '">Accepter</button>' +
          '<button type="button" class="btn btn-small" data-friend-action="decline" data-friendship-id="' + friendshipId + '">Refuser</button>';
      } else {
        actions = '<button type="button" class="btn btn-small btn-primary" data-friend-action="add" data-username="' + name + '">Ajouter</button>';
      }
      return '<div class="friend-item friend-search-result">' +
        '<span class="friend-avatar" style="background:' + avatarColor(username) + '">' + escapeHtml(avatarInitial(username)) + '</span>' +
        '<span class="friend-name">' + name + '</span>' +
        '<span class="friend-actions">' + actions + '</span>' +
        '</div>';
    }

    async function handleFriendAction(action, friendshipId, userId, username) {
      if (!action) return;
      try {
        if (action === "view") {
          await openFriendProfile(userId, username);
          return;
        }
        if (action === "add") {
          const { data, error } = await client.rpc("friends_request", { p_username: username || "" });
          if (error) throw error;
          if (data && data.status === "pending_out") toast("Demande envoyée.");
          else if (data && data.status === "friends") toast("Ami ajouté !");
          else if (data && data.status === "not_found") toast("Aucun compte avec ce nom d’utilisateur.");
          else if (data && data.status === "self") toast("C’est ton propre compte.");
        } else if (action === "accept" || action === "decline") {
          const { data, error } = await client.rpc("friends_respond", {
            p_friendship_id: friendshipId,
            p_accept: action === "accept",
          });
          if (error) throw error;
          if (data && data.status === "accepted") toast("Ami ajouté !");
          else if (data && data.status === "declined") toast("Demande refusée.");
          else if (data && data.status === "not_found") toast("Cette demande n’existe plus.");
        } else if (action === "cancel" || action === "remove") {
          const { error } = await client.rpc("friends_remove", { p_friendship_id: friendshipId });
          if (error) throw error;
          if (action === "remove" && selectedFriend && selectedFriend.userId === userId) {
            selectedFriend = null;
            friendDetailRequest++;
            renderFriendDetailEmpty();
          }
          toast(action === "cancel" ? "Demande annulée." : "Ami retiré.");
        }
        await refreshFriends();
        if (lastFriendSearch) await runFriendSearch(lastFriendSearch, true);
      } catch (error) {
        toast(humanError(error));
        console.warn("[friends] action impossible :", error);
      }
    }

    function friendStatsToStats(data) {
      const contracts = data.contracts || {};
      const coinches = data.coinches || {};
      return {
        games: Number(data.games) || 0,
        decided: Number(data.decided) || 0,
        wins: Number(data.wins) || 0,
        losses: Number(data.losses) || 0,
        pointsFor: Number(data.points_for) || 0,
        pointsAgainst: Number(data.points_against) || 0,
        targets: (Array.isArray(data.targets) ? data.targets : []).map(row => ({
          target: Number(row.target) || 0,
          games: Number(row.games) || 0,
          wins: Number(row.wins) || 0,
        })),
        contracts: {
          deals: Number(contracts.deals) || 0,
          success: Number(contracts.success) || 0,
          asDeclarer: {
            deals: Number(contracts.as_declarer_deals) || 0,
            success: Number(contracts.as_declarer_success) || 0,
          },
          byAmount: (Array.isArray(contracts.by_amount) ? contracts.by_amount : []).map(row => ({
            label: row.label,
            amount: Number(row.amount) || 0,
            deals: Number(row.deals) || 0,
            success: Number(row.success) || 0,
          })),
        },
        coinches: {
          made: Number(coinches.made) || 0,
          madeWon: Number(coinches.made_won) || 0,
          suffered: Number(coinches.suffered) || 0,
          sufferedHeld: Number(coinches.suffered_held) || 0,
        },
        analysedDeals: Number(data.analysed_deals) || 0,
        beloelo: data.beloelo || null,
      };
    }

    function renderFriendDetailEmpty() {
      const empty = byId("friend-detail-empty");
      const detail = byId("friend-detail");
      const section = byId("screen-friends");
      if (empty) empty.classList.remove("hidden");
      if (detail) detail.classList.add("hidden");
      if (section) section.classList.remove("friends-detail-active");
    }

    async function loadFriendPairStats(userId, request) {
      const summary = byId("friend-shared-stats");
      const chart = byId("friend-pair-chart");
      const selector = byId("friend-games-window");
      if (!summary || !chart || !selector) return;
      summary.innerHTML = '<p class="history-empty">Chargement de vos statistiques…</p>';
      chart.innerHTML = "";
      try {
        const { data, error } = await client.rpc("friends_pair_stats", {
          p_friend_user_id: userId,
          p_last_n: Number(selector.value) || 0,
        });
        if (request !== friendDetailRequest) return;
        if (error) throw error;
        if (!data || data.error) {
          summary.innerHTML = '<p class="history-empty">Statistiques communes indisponibles.</p>';
          chart.innerHTML = '<p class="history-empty">Synergie indisponible.</p>';
          return;
        }
        const games = Math.max(0, Number(data.games) || 0);
        const wins = Math.min(games, Math.max(0, Number(data.wins) || 0));
        const bonus = Number(data.pair_bonus) || 0;
        const pairGames = Math.max(0, Number(data.pair_games) || 0);
        summary.innerHTML =
          '<div class="friend-shared-kpis">' +
            '<div><b>' + games + '</b><span>parties ensemble</span></div>' +
            '<div><b>' + wins + '</b><span>victoires</span></div>' +
            '<div><b>' + escapeHtml(pctText(wins, games)) + '</b><span>taux de victoire</span></div>' +
            '<div><b>' + (bonus >= 0 ? "+" : "") + bonus.toFixed(1) + '</b><span>synergie actuelle</span></div>' +
          '</div>' +
          '<p class="profile-line friend-shared-note">Synergie BeloElo mesurée sur ' +
            pairGames + (pairGames === 1 ? " partie cotée." : " parties cotées.") + "</p>";
        renderEloChart(chart, (Array.isArray(data.history) ? data.history : []).map(point => ({
          x: Number(point.games),
          y: Number(point.bonus),
        })), {
          title: "Évolution de la synergie BeloElo entre vous",
          emptyText: "La synergie apparaîtra après votre première partie cotée ensemble.",
          padding: 2,
          formatValue: value => (value > 0 ? "+" : "") + value.toFixed(1),
        });
      } catch (error) {
        if (request !== friendDetailRequest) return;
        summary.innerHTML = '<p class="history-empty">' + escapeHtml(humanError(error)) + "</p>";
        chart.innerHTML = "";
        console.warn("[friends] statistiques communes indisponibles :", error);
      }
    }

    async function openFriendProfile(userId, username) {
      if (!userId) return;
      ensureFriendsScreen();
      const friendId = String(userId);
      if (!acceptedFriendIds.has(friendId)) {
        await refreshFriends();
        if (!acceptedFriendIds.has(friendId)) {
          toast("Les statistiques sont réservées à tes amis.");
          return;
        }
      }
      const request = ++friendDetailRequest;
      selectedFriend = Object.assign({}, selectedFriend || {}, { userId: friendId, username: username || "Joueur" });
      showFriendsScreen();
      byId("screen-friends").classList.add("friends-detail-active");
      const empty = byId("friend-detail-empty");
      const detail = byId("friend-detail");
      const title = byId("friend-detail-name");
      const avatar = byId("friend-detail-avatar");
      const personal = byId("friend-personal-stats");
      const ratingChart = byId("friend-rating-chart");
      const shared = byId("friend-shared-stats");
      const pairChart = byId("friend-pair-chart");
      if (empty) empty.classList.add("hidden");
      if (detail) detail.classList.remove("hidden");
      if (title) title.textContent = selectedFriend.username;
      if (avatar) {
        avatar.textContent = avatarInitial(selectedFriend.username);
        avatar.style.backgroundColor = avatarColor(selectedFriend.username);
      }
      const btnRemove = byId("btn-friend-remove");
      if (btnRemove) {
        btnRemove.setAttribute("data-friendship-id", selectedFriend.friendshipId || "");
        btnRemove.setAttribute("data-user-id", selectedFriend.userId || "");
      }
      if (personal) personal.innerHTML = '<p class="history-empty">Chargement des statistiques…</p>';
      if (ratingChart) ratingChart.innerHTML = '<p class="history-empty">Chargement de l’évolution BeloElo…</p>';
      if (shared) shared.innerHTML = '<p class="history-empty">Chargement de vos statistiques…</p>';
      if (pairChart) pairChart.innerHTML = "";
      let requests;
      try {
        requests = await Promise.all([
          client.rpc("friends_stats", { p_user_id: userId }),
          client.rpc("beloelo_rating_history", { p_user_id: userId }),
        ]);
      } catch (error) {
        if (request !== friendDetailRequest) return;
        const message = escapeHtml(humanError(error));
        if (personal) personal.innerHTML = '<p class="history-empty">' + message + "</p>";
        if (ratingChart) ratingChart.innerHTML = '<p class="history-empty">Évolution BeloElo indisponible.</p>';
        console.warn("[friends] chargement du profil impossible :", error);
        await loadFriendPairStats(userId, request);
        return;
      }
      if (request !== friendDetailRequest) return;
      const statsResult = requests[0];
      if (statsResult.error) {
        if (personal) personal.innerHTML = '<p class="history-empty">' +
          escapeHtml(humanError(statsResult.error)) + "</p>";
        console.warn("[friends] profil indisponible :", statsResult.error);
      } else if (!statsResult.data || statsResult.data.error) {
        if (personal) personal.innerHTML = '<p class="history-empty">Tu dois être ami avec ce joueur pour voir son profil.</p>';
      } else {
        const stats = friendStatsToStats(statsResult.data);
        selectedFriend.username = statsResult.data.username || selectedFriend.username;
        if (title) title.textContent = selectedFriend.username;
        if (avatar) {
          avatar.textContent = avatarInitial(selectedFriend.username);
          avatar.style.backgroundColor = avatarColor(selectedFriend.username);
        }
        if (personal) personal.innerHTML = statsHtml(stats, {
          possessive: "son",
          beloeloHtml: beloEloSectionHtml(stats.beloelo, { idPrefix: "friend-beloelo" }),
        });
      }
      const ratingResult = requests[1];
      if (ratingResult.error) {
        if (ratingChart) ratingChart.innerHTML = '<p class="history-empty">Évolution BeloElo indisponible.</p>';
        console.warn("[friends] historique BeloElo indisponible :", ratingResult.error);
      } else if (ratingChart) {
        renderEloChart(ratingChart, (Array.isArray(ratingResult.data) ? ratingResult.data : []).map(row => ({
          x: Number(row.game_count),
          y: Number(row.rating),
        })), {
          title: "Évolution BeloElo de " + selectedFriend.username,
          emptyText: "L’évolution apparaîtra après sa première partie cotée.",
          formatValue: value => Math.round(value).toLocaleString("fr-FR"),
        });
      }
      await loadFriendPairStats(userId, request);
      renderFriendsSelection();
    }

    function renderFriendsSelection() {
      const listEl = byId("friends-list");
      if (!listEl) return;
      listEl.querySelectorAll(".friend-item").forEach(item => {
        const button = item.querySelector('[data-friend-action="view"]');
        const active = Boolean(button && selectedFriend &&
          button.getAttribute("data-user-id") === selectedFriend.userId);
        item.classList.toggle("is-selected", active);
        if (button) button.setAttribute("aria-pressed", String(active));
      });
    }

    // ----------------------------------------------------------------
    // Fin d'une partie : une ligne par partie et par identité (compte
    // connecté ou invité anonyme). Les 4 joueurs et le détail de chaque
    // donne sont enregistrés.
    // ----------------------------------------------------------------
    api.recordGameEnd = async function recordGameEnd(state) {
      if (!state || !state.game_over) return;
      // Partie d'entraînement : jamais d'historique, de statistiques ni de BeloElo.
      if (state.training_mode) return;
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

      // Classement BeloElo : lancé sans bloquer l'historique ; l'anti-doublon
      // de la fonction SQL repose sur game_id.
      recordBeloElo(state, gameId, scores);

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
    document.addEventListener("click", event => {
      const item = event.target.closest("[data-history-id]");
      if (!item) return;
      const id = item.getAttribute("data-history-id");
      if (!id) return;
      const historyScreen = byId("screen-history");
      const inHistory = historyScreen && !historyScreen.classList.contains("hidden");
      openGameDetail(id, inHistory ? "list" : "home");
    });
    document.addEventListener("click", event => {
      const area = byId("auth-area");
      if (area && !area.contains(event.target)) setAccountMenuOpen(false);
    });
    document.addEventListener("keydown", event => {
      if (event.key !== "Escape") return;
      setAccountMenuOpen(false);
      const friendsScreen = byId("screen-friends");
      if (friendsScreen && !friendsScreen.classList.contains("hidden")) {
        closeFriends();
        return;
      }
      const historyScreen = byId("screen-history");
      if (historyScreen && !historyScreen.classList.contains("hidden")) historyBack();
    });

    client.auth.onAuthStateChange((event, nextSession) => {
      session = nextSession || null;
      api.session = session;
      renderAccount();
      if (event === "SIGNED_IN" && session) claimAnonymousGames();
      if (event === "PASSWORD_RECOVERY") {
        setMode("recovery");
        toggle("auth-overlay", true);
      }
      notifyAuthChanged();
    });

    api.getBotRating = function getBotRating(botId) {
      const entry = botRatings.get(String(botId));
      return entry ? Object.assign({}, entry) : null;
    };
    api.getHumanRating = function getHumanRating() {
      return humanRating ? Object.assign({}, humanRating) : null;
    };
    api.currentUserId = function currentUserId() {
      return (session && session.user && session.user.id) || null;
    };

    const { data } = await client.auth.getSession();
    session = data.session;
    api.session = session;
    api.computeStats = computeStats;
    api.enabled = true;
    renderAccount();
    fetchBotRatings();
    notifyAuthChanged();
    const area = byId("auth-area");
    if (area) area.classList.remove("hidden");
  }
})();
