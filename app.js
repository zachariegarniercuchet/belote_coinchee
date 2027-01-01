(() => {
  "use strict";

  // Si ce fichier est servi directement par le serveur Flask (dev local ou
  // Render sert aussi le front), on se connecte a la meme origine : io().
  // Si ce fichier est servi ailleurs (ex. GitHub Pages) et doit appeler un
  // backend distant, definissez window.BELOTE_BACKEND_URL avant de charger
  // ce script, ex. :
  //   <script>window.BELOTE_BACKEND_URL = "https://votre-app.onrender.com";</script>
  const BACKEND_URL = window.BELOTE_BACKEND_URL || "";
  const socket = BACKEND_URL ? io(BACKEND_URL) : io();

  // Chemins HTTP vers le backend : identiques a l'origine quand BACKEND_URL
  // est vide (serveur Flask), prefixes par le backend distant sinon (GitHub
  // Pages), sans quoi le QR code et le lien du salon renverraient 404.
  function backendUrl(path) {
    return BACKEND_URL.replace(/\/+$/, "") + path;
  }

  let roomCode = null;
  let myName = null;
  let mySeatChosen = null; // 0-3 ou "board", mémorisé pour se rasseoir après reconnexion

  // Identité d'onglet et salon en cours.
  // iOS met Safari en veille sans recharger la page ni fermer la WebSocket :
  // le serveur garde alors l'ancien sid du siège un moment. Le jeton permet
  // de reprendre la place quand même, et le salon mémorisé permet de rejoindre
  // à nouveau après un rechargement d'onglet au lieu de retomber sur l'accueil.
  const TOKEN_KEY = "belote_token";
  const ROOM_KEY = "belote_room";

  function clientToken() {
    try {
      let token = sessionStorage.getItem(TOKEN_KEY);
      if (!token) {
        token = (window.crypto && window.crypto.randomUUID)
          ? window.crypto.randomUUID()
          : Date.now().toString(36) + Math.random().toString(36).slice(2);
        sessionStorage.setItem(TOKEN_KEY, token);
      }
      return token;
    } catch (err) {
      return ""; // stockage indisponible : reprise par prénom seulement
    }
  }

  // UUID du compte Supabase connecté (null pour un invité ou si auth.js n'est
  // pas configuré). Transmis au serveur pour associer le siège au classement
  // BeloElo sans jamais exposer l'email.
  function currentUserId() {
    const auth = window.BeloteAuth;
    if (!auth) return null;
    const fromSession = auth.session && auth.session.user && auth.session.user.id;
    if (fromSession) return fromSession;
    if (typeof auth.currentUserId === "function") return auth.currentUserId() || null;
    return null;
  }

  // Connexion ou déconnexion pendant une partie : met à jour le siège tenu
  // par ce joueur auprès du serveur, sans quitter l'écran de jeu.
  function syncAccountToServer() {
    if (!roomCode || !myName) return;
    if (mySeatChosen === null || mySeatChosen === "spectator") return;
    socket.emit("take_seat", {
      code: roomCode,
      seat: mySeatChosen,
      token: clientToken(),
      user_id: currentUserId(),
    });
  }
  window.addEventListener("belote-auth-changed", syncAccountToServer);
  window.addEventListener("belote-auth-changed", () => { syncDecksWithCloud(); });

  function rememberRoom() {
    try {
      if (roomCode && myName) {
        sessionStorage.setItem(ROOM_KEY, JSON.stringify({ code: roomCode, name: myName }));
      }
    } catch (err) { /* ignore */ }
  }

  function forgetRoom() {
    try { sessionStorage.removeItem(ROOM_KEY); } catch (err) { /* ignore */ }
    renderHomeResume();
  }

  function renderHomeResume() {
    const panel = document.getElementById("home-resume");
    const message = document.getElementById("home-resume-message");
    if (!panel || !message) return;
    if (!roomCode || !myName) {
      panel.classList.add("hidden");
      return;
    }
    message.textContent = "Connexion à la table " + roomCode + " (" + myName + ")…";
    panel.classList.remove("hidden");
  }

  // Reprise après rechargement : l'onglet retrouve son salon et son prénom.
  try {
    const savedRoom = JSON.parse(sessionStorage.getItem(ROOM_KEY) || "null");
    if (savedRoom && savedRoom.code && savedRoom.name) {
      roomCode = savedRoom.code;
      myName = savedRoom.name;
    }
  } catch (err) { /* stockage illisible : on reste sur l'accueil */ }
  renderHomeResume();
  let lastLobbyState = null;
  let lastRenderedState = null;
  let lastStateGameId = null;
  let lastStateSeq = -1;
  let dismissedDonneNumber = null;
  let recapState = null;
  let recapDonneNumber = null;
  let handReviewState = null;
  let handReviewStep = 0;
  let lastTrickAnimationKey = null;
  let dismissedClaimDonneNumber = null;
  // Vrai après un départ forcé (temps total écoulé) : on reste dans le salon
  // plutôt que de retomber sur un écran de jeu sans main ni mise à jour.
  let seatLost = false;
  // Écart heure serveur - heure navigateur (secondes), pour afficher les
  // décomptes sans dépendre de l'horloge de l'appareil.
  let clockOffset = 0;
  // Mode entraînement : indice de meilleure carte, privé et révélé uniquement
  // après un clic du joueur au trait. La clé du tour remet l'affichage à zéro
  // dès que la position publique change.
  let trainingHintKey = null;
  let trainingHintRevealed = false;
  let trainingHintButton = null;
  // Quiz QCM du mode entraînement : la sélection reste locale jusqu'à la
  // validation ; le serveur seul enregistre la réponse, sans la corriger en
  // cours de jeu. Le bilan cumulé n'est consultable qu'à la fin de la partie.
  let trainingQuizDraft = { key: null, option: null };
  let trainingQuizFocusKey = null;
  let trainingQuizRecapOpen = false;

  // Jeux de cartes personnalisés : dans le compte Supabase connecté, ou dans
  // ce navigateur (localStorage) en invité ; partagés dans un salon
  // d'entraînement par son créateur.
  const DECKS_KEY = "belote_custom_decks_v1";
  const DECKS_USER_KEY_PREFIX = "belote_custom_decks_v1_user_";
  const DECKS_MIGRATED_KEY_PREFIX = "belote_custom_decks_v1_migrated_";
  const DECK_MAX_COUNT = 20;
  const DECK_MAX_NAME = 30;
  const DECK_MAX_CARD_NAME = 24;
  const DECK_MAX_IMAGE_CHARS = 30000;
  const DECK_IMAGE_RE = /^data:image\/(?:png|jpeg|webp|gif);base64,[A-Za-z0-9+/]+={0,2}$/;
  const DECK_ID_RE = /^[A-Za-z0-9_-]{1,48}$/;
  const DECK_RANKS = [
    { key: "AS", short: "A", label: "As" },
    { key: "ROI", short: "R", label: "Roi" },
    { key: "DAME", short: "D", label: "Dame" },
    { key: "VALET", short: "V", label: "Valet" },
    { key: "DIX", short: "10", label: "10" },
    { key: "NEUF", short: "9", label: "9" },
    { key: "HUIT", short: "8", label: "8" },
    { key: "SEPT", short: "7", label: "7" },
  ];
  const DECK_SUITS = [
    { key: "PIQUE", label: "Pique", symbol: "♠", color: "black" },
    { key: "COEUR", label: "Cœur", symbol: "♥", color: "red" },
    { key: "TREFLE", label: "Trèfle", symbol: "♣", color: "black" },
    { key: "CARREAU", label: "Carreau", symbol: "♦", color: "red" },
  ];
  const VALID_CARD_IDS = new Set();
  DECK_SUITS.forEach(suit => DECK_RANKS.forEach(rank => {
    VALID_CARD_IDS.add(rank.key + "_" + suit.key);
  }));
  const MINI_GAME_SECONDS = 30;
  const MINI_GAME_LABELS = {
    names: "Carte → nom",
    reverse: "Carte personnalisée → carte normale",
    duel: "Duel à l'atout",
  };
  const MINI_DUEL_DELAY = 750;
  const MINI_TRUMP_ORDER = ["VALET", "NEUF", "AS", "DIX", "ROI", "DAME", "HUIT", "SEPT"];
  const MINI_NORMAL_ORDER = ["AS", "DIX", "ROI", "DAME", "VALET", "NEUF", "HUIT", "SEPT"];
  let localDecks = loadLocalDecks();
  let cloudDecksUserId = null;
  let cloudDecksSync = null;
  let cloudDecksSyncUserId = null;
  let cloudDecksRequestSeq = 0;
  let deckEditor = { deck: null, originalId: null, dirty: false };
  let deckReturnScreen = "screen-home";
  let roomDecks = [];
  let roomDecksCode = null;
  let deckRenderVersion = 0;
  let lastDeckPushKey = null;
  let activeDeck = null;
  let activeDeckHints = false;
  let miniGame = null;
  let miniGameDeckId = null;
  let miniGameSeq = 0;

  // Bulles d'annonce (enchères / coinche) : elles restent affichées tant que
  // dure la phase d'enchères (la nouvelle annonce d'un joueur remplace la
  // précédente), puis disparaissent une fois la phase terminée.
  const bidBubbleState = { donne: null, count: 0, clearedForPhase: false };
  const beloteBubbleState = { donne: null, count: 0, timers: new Map() };

  // Formulaire d'enchère (popup centrale) : on choisit couleur + montant,
  // puis on valide avec "Confirmer". Mémorisé entre deux state_update.
  const bidFormState = { key: null, suit: null, points: null, isCapot: false };
  const redealAnimation = { key: null, layer: null, timer: null };

  // Snapshot once: game states and announcements never resize/reposition this panel.
  const initialBidViewport = { width: window.innerWidth, height: window.innerHeight };
  const initialBidPanel = document.getElementById("bid-controls");
  const compactBidPanel = initialBidViewport.height < 640;
  initialBidPanel.classList.toggle("bid-compact", compactBidPanel);
  initialBidPanel.style.setProperty("--bid-fixed-left", initialBidViewport.width / 2 + "px");
  initialBidPanel.style.setProperty("--bid-fixed-top", initialBidViewport.height / 2 + "px");
  initialBidPanel.style.setProperty("--bid-fixed-width", Math.min(264, Math.max(212, initialBidViewport.width - 32)) + "px");
  initialBidPanel.style.setProperty("--bid-fixed-height", (compactBidPanel
    ? Math.min(118, Math.max(80, initialBidViewport.height - 208)) : 150) + "px");

  // Tenir compte du plateau réellement disponible, y compris en paysage.
  const tableFelt = document.querySelector(".table-felt");
  if (typeof window.ResizeObserver === "function") {
    new window.ResizeObserver(([entry]) => {
      const { width, height } = entry.contentRect;
      if (width > 0 && height > 0) {
        const cardWidth = Math.max(24, Math.min(62, width * .11, height * .14));
        tableFelt.style.setProperty("--played-card-w", cardWidth + "px");
      }
    }).observe(tableFelt);
  }
  // ------------------------------------------------------------------
  // Navigation entre écrans
  // ------------------------------------------------------------------
  function showScreen(id) {
    document.querySelectorAll(".screen").forEach(s => s.classList.add("hidden"));
    document.getElementById(id).classList.remove("hidden");
  }

  function showToast(message) {
    const el = document.getElementById("toast");
    el.textContent = message;
    el.classList.remove("hidden");
    clearTimeout(showToast._t);
    showToast._t = setTimeout(() => el.classList.add("hidden"), 3200);
  }

  // ------------------------------------------------------------------
  // Écran accueil
  // ------------------------------------------------------------------
  document.querySelectorAll(".tab-btn").forEach(btn => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".tab-btn").forEach(b => b.classList.remove("active"));
      btn.classList.add("active");
      document.querySelectorAll(".tab-panel").forEach(p => p.classList.add("hidden"));
      document.getElementById("tab-" + btn.dataset.tab).classList.remove("hidden");
    });
  });

  document.getElementById("btn-create").addEventListener("click", () => {
    const name = document.getElementById("create-name").value.trim();
    if (!name) { showToast("Entre ton prénom."); return; }
    myName = name;
    const picked = document.querySelector('input[name="room-visibility"]:checked');
    socket.emit("create_room", {
      name,
      visibility: picked ? picked.value : "public",
      token: clientToken(),
      user_id: currentUserId(),
    });
  });

  // ------------------------------------------------------------------
  // Annuaire des salons publics
  // ------------------------------------------------------------------
  function requestPublicRooms() {
    socket.emit("list_public_rooms", {});
  }

  function playerName() {
    const input = document.getElementById("join-name");
    return input ? input.value.trim() : "";
  }

  function syncPublicJoinButtons() {
    const enabled = !!playerName();
    document.querySelectorAll(".public-room-join").forEach(button => {
      button.disabled = !enabled;
    });
  }

  function joinPublicRoom(code) {
    const name = playerName();
    if (!name) { showToast("Entre ton prénom."); return; }
    myName = name;
    roomCode = code;
    socket.emit("join_lobby", { code, name, token: clientToken(), user_id: currentUserId() });
  }

  function renderPublicRooms(rooms) {
    const wrap = document.getElementById("public-rooms");
    const empty = document.getElementById("public-empty");
    const list = Array.isArray(rooms) ? rooms : [];
    empty.classList.toggle("hidden", list.length > 0);
    wrap.innerHTML = "";
    const labels = {
      waiting: "En attente de joueurs",
      playing: "Partie en cours",
      finished: "Partie terminée",
    };
    list.forEach(room => {
      const row = document.createElement("div");
      row.className = "public-room";
      const code = document.createElement("span");
      code.className = "public-room-code";
      code.textContent = room.code;
      const phase = document.createElement("span");
      phase.className = "public-room-phase " + (room.phase || "waiting");
      phase.textContent = labels[room.phase] || labels.waiting;
      const meta = document.createElement("span");
      meta.className = "public-room-meta";
      meta.textContent = room.player_count + "/4 joueurs · " + room.target_score + " pts" +
        (room.created_by ? " · par " + room.created_by : "") +
        (room.spectator_count ? " · " + room.spectator_count + " spectateur" +
          (room.spectator_count > 1 ? "s" : "") : "");
      const join = document.createElement("button");
      join.type = "button";
      join.className = "public-room-join";
      join.textContent = "Rejoindre";
      join.setAttribute("aria-label", "Rejoindre le salon " + room.code);
      join.disabled = !playerName();
      join.onclick = () => joinPublicRoom(room.code);
      row.append(code, phase, meta, join);
      wrap.appendChild(row);
    });
  }

  ["input", "change"].forEach(ev =>
    document.getElementById("join-name").addEventListener(ev, syncPublicJoinButtons));

  document.getElementById("btn-join").addEventListener("click", () => {
    const name = document.getElementById("join-name").value.trim();
    const code = document.getElementById("join-code").value.trim().toUpperCase();
    if (!name) { showToast("Entre ton prénom."); return; }
    if (code.length < 4) { showToast("Entre le code du salon (4 caractères)."); return; }
    myName = name;
    roomCode = code;
    socket.emit("join_lobby", { code, name, token: clientToken(), user_id: currentUserId() });
  });

  // ------------------------------------------------------------------
  // Lobby
  // ------------------------------------------------------------------
  function enterLobby(code) {
    roomCode = code;
    document.getElementById("lobby-code").textContent = code;
    document.getElementById("lobby-qr").src = backendUrl("/room/" + code + "/qr.png");
    fetch(backendUrl("/room/" + code + "/info"))
      .then(r => r.json())
      .then(d => { document.getElementById("lobby-url").textContent = d.join_url; })
      .catch(() => {});
    showScreen("screen-lobby");
  }

  const SEAT_KEYS = [0, 1, 2, 3, "board"];

  function findBot(botId) {
    return (lastLobbyState && lastLobbyState.available_bots || []).find(b => b.id === botId);
  }

  function botStars(bot) {
    return bot ? "★".repeat(bot.level) + "☆".repeat(5 - bot.level) : "";
  }

  // Note BeloElo d'un bot : valeur persistée en base si auth.js l'a chargée,
  // sinon la valeur par défaut fournie par le serveur (simulation 20 000
  // parties), pour que l'affichage reste complet même sans Supabase.
  function botRatingOf(bot) {
    if (!bot) return null;
    const auth = window.BeloteAuth;
    const live = auth && typeof auth.getBotRating === "function" ? auth.getBotRating(bot.id) : null;
    if (live && Number.isFinite(Number(live.rating))) {
      return { rating: Number(live.rating), games: Math.max(0, Number(live.games) || 0) };
    }
    if (bot.beloelo_rating !== undefined && bot.beloelo_rating !== null) {
      const rating = Number(bot.beloelo_rating);
      if (Number.isFinite(rating)) {
        return { rating: rating, games: Math.max(0, Number(bot.beloelo_games) || 0) };
      }
    }
    return null;
  }

  function formatBotRating(entry) {
    if (!entry) return "";
    return Number(entry.rating).toFixed(1);
  }

  function botRatingLine(entry) {
    if (!entry) return "";
    const games = Math.max(0, Math.round(Number(entry.games) || 0));
    return "BeloElo : " + formatBotRating(entry) + " · " +
      games.toLocaleString("fr-FR") + (games > 1 ? " parties" : " partie");
  }

  function botAvatarUrl(file) {
    return backendUrl("/assets/bots/" + encodeURIComponent(file));
  }

  function botAvatar(file, name, extraClass = "") {
    if (!file) return null;
    const img = document.createElement("img");
    img.className = "bot-avatar " + extraClass;
    img.src = botAvatarUrl(file);
    img.dataset.avatar = file;
    img.alt = "Portrait de " + name;
    img.width = 48;
    img.height = 48;
    img.loading = "lazy";
    img.decoding = "async";
    return img;
  }

  // Identité stable à table : prénom distinct + famille/version du catalogue.
  function botSeatName(botId, seat) {
    const bot = findBot(botId);
    if (!bot) return botId;
    const name = (bot.names && bot.names[seat]) || bot.label;
    return name + " " + botStars(bot);
  }

  let lastBotInfo = null;

  function showBotInfo(botId, seat) {
    const bot = findBot(botId);
    if (!bot) return;
    lastBotInfo = { botId: botId, seat: seat };
    const name = (bot.names && bot.names[seat]) || bot.label;
    const avatar = document.getElementById("bot-info-avatar");
    const portrait = bot.avatars && bot.avatars[seat];
    avatar.classList.toggle("hidden", !portrait);
    if (portrait) {
      avatar.src = botAvatarUrl(portrait);
      avatar.alt = "Portrait de " + name;
    }
    document.getElementById("bot-info-name").textContent = name;
    document.getElementById("bot-info-engine").textContent = "Version : " + bot.label +
      " · Niveau indicatif : " + botStars(bot);
    const ratingLine = document.getElementById("bot-info-beloelo");
    if (ratingLine) ratingLine.textContent = botRatingLine(botRatingOf(bot));
    document.getElementById("bot-info-author").textContent = "Auteur : " + bot.author;
    document.getElementById("bot-info-desc").textContent = bot.description;
    document.getElementById("bot-info-overlay").classList.remove("hidden");
  }

  function hideBotInfo() {
    lastBotInfo = null;
    document.getElementById("bot-info-overlay").classList.add("hidden");
  }

  function refreshBeloEloDisplay() {
    if (lastLobbyState) renderSeats(lastLobbyState);
    if (lastBotInfo) showBotInfo(lastBotInfo.botId, lastBotInfo.seat);
  }
  window.addEventListener("belote-beloelo-updated", refreshBeloEloDisplay);

  // Visibilité du salon et spectateurs présents (salon public uniquement).
  function renderLobbyBadges(state) {
    const isPublic = state.visibility !== "private";
    const badge = document.getElementById("lobby-visibility");
    badge.classList.remove("hidden");
    badge.classList.toggle("public", isPublic);
    badge.classList.toggle("private", !isPublic);
    badge.textContent = isPublic ? "PUBLIC" : "PRIVÉ";
    badge.title = isPublic
      ? "Salon visible dans la liste des salons publics : les visiteurs peuvent regarder la partie."
      : "Salon accessible uniquement avec le code, sans spectateur.";

    const count = state.spectator_count || 0;
    const line = document.getElementById("lobby-spectators");
    line.classList.toggle("hidden", count === 0);
    line.textContent = count
      ? "👁 " + count + " visiteur" + (count > 1 ? "s" : "") + " regarde" + (count > 1 ? "nt" : "") + " le salon"
      : "";
  }

  // ------------------------------------------------------------------
  // Échiquier de temps du salon (temps par coup et temps total)
  // ------------------------------------------------------------------
  function formatDuration(seconds) {
    const s = Math.max(0, Math.round(seconds));
    if (s < 60) return s + " s";
    const minutes = Math.floor(s / 60);
    const rest = s % 60;
    return rest ? minutes + " min " + rest + " s" : minutes + " min";
  }

  function formatClock(seconds) {
    const s = Math.max(0, Math.ceil(seconds));
    return Math.floor(s / 60) + ":" + String(s % 60).padStart(2, "0");
  }

  // Les presets viennent du serveur : le sélecteur et la liste blanche
  // côté serveur ne peuvent donc pas diverger.
  function fillTimeSelect(select, presets, current) {
    const values = (presets || []).map(String);
    const unchanged = select.options.length === values.length &&
      values.every((value, index) => select.options[index].value === value);
    if (!unchanged) {
      select.innerHTML = "";
      values.forEach(value => {
        const option = document.createElement("option");
        option.value = value;
        option.textContent = Number(value) === 0 ? "Illimité" : formatDuration(Number(value));
        select.appendChild(option);
      });
    }
    if (values.includes(String(current))) select.value = String(current);
  }

  function syncTimeControl(state) {
    const move = document.getElementById("move-time");
    const total = document.getElementById("total-time");
    if (!move || !total) return;
    fillTimeSelect(move, state.move_time_presets, state.move_time_limit);
    fillTimeSelect(total, state.total_time_presets, state.total_time_limit);
  }

  function sendTimeControl() {
    if (!roomCode) return;
    socket.emit("set_time_control", {
      code: roomCode,
      move_time: parseInt(document.getElementById("move-time").value, 10),
      total_time: parseInt(document.getElementById("total-time").value, 10),
    });
  }

  document.getElementById("move-time").addEventListener("change", sendTimeControl);
  document.getElementById("total-time").addEventListener("change", sendTimeControl);
  document.getElementById("target-score").addEventListener("change", () => {
    if (!roomCode) return;
    socket.emit("set_target_score", {
      code: roomCode,
      target_score: parseInt(document.getElementById("target-score").value, 10),
    });
  });
  const trainingModeToggle = document.getElementById("training-mode");
  if (trainingModeToggle) {
    trainingModeToggle.addEventListener("change", () => {
      if (!roomCode) return;
      socket.emit("set_training_mode", {
        code: roomCode,
        training_mode: !!trainingModeToggle.checked,
      });
    });
  }

  const trainingDeckSelect = document.getElementById("training-deck");
  if (trainingDeckSelect) {
    trainingDeckSelect.addEventListener("change", () => {
      if (!roomCode) return;
      socket.emit("set_training_deck", {
        code: roomCode,
        deck_id: trainingDeckSelect.value || null,
      });
    });
  }
  const trainingDeckHintsToggle = document.getElementById("training-deck-hints");
  if (trainingDeckHintsToggle) {
    trainingDeckHintsToggle.addEventListener("change", () => {
      if (!roomCode) return;
      socket.emit("set_training_deck_hints", {
        code: roomCode,
        training_deck_hints: !!trainingDeckHintsToggle.checked,
      });
    });
  }
  const manageDecksBtn = document.getElementById("btn-manage-decks");
  if (manageDecksBtn) {
    manageDecksBtn.addEventListener("click", () => openDecksScreen("screen-lobby"));
  }
  const openDecksBtn = document.getElementById("btn-open-decks");
  if (openDecksBtn) {
    openDecksBtn.addEventListener("click", () => openDecksScreen("screen-home"));
  }

  function renderTrainingDeckRow(state) {
    const row = document.getElementById("training-deck-row");
    const select = document.getElementById("training-deck");
    const hints = document.getElementById("training-deck-hints");
    const hint = document.getElementById("training-deck-hint");
    const manage = document.getElementById("btn-manage-decks");
    if (!row || !select) return;
    const trainingOn = !!state.training_mode;
    row.classList.toggle("hidden", !trainingOn);
    if (!trainingOn) return;
    if (hints) {
      hints.checked = !!state.training_deck_hints;
      hints.disabled = !!state.game_in_progress;
    }
    const decks = Array.isArray(state.training_decks) ? state.training_decks : [];
    const selected = state.training_deck_id || "";
    const optionsKey = decks.map(deck => deck.id + ":" + deck.name).join("|");
    if (select.dataset.optionsKey !== optionsKey) {
      select.dataset.optionsKey = optionsKey;
      select.innerHTML = "";
      const normal = document.createElement("option");
      normal.value = "";
      normal.textContent = "Normal";
      select.appendChild(normal);
      decks.forEach(deck => {
        const opt = document.createElement("option");
        opt.value = deck.id;
        opt.textContent = deck.name;
        select.appendChild(opt);
      });
    }
    select.value = decks.some(deck => deck.id === selected) ? selected : "";
    const locked = !!state.game_in_progress;
    select.disabled = locked;
    if (state.is_owner) {
      if (hint) {
        hint.textContent = locked
          ? "Les jeux de cartes sont verrouillés pendant la partie."
          : "Tes jeux enregistrés (compte ou appareil) sont partagés dans le salon. « Normal » utilise les cartes standard.";
      }
      if (manage) {
        manage.classList.toggle("hidden", locked);
        manage.textContent = "Gérer mes jeux de cartes";
      }
    } else {
      if (hint) {
        hint.textContent = decks.length
          ? "Le créateur du salon partage ses jeux de cartes."
          : "Aucun jeu personnalisé partagé par le créateur pour l'instant.";
      }
      if (manage) manage.classList.add("hidden");
    }
  }

  function resetRoomDecks(code) {
    if (roomDecksCode !== code) {
      roomDecks = [];
      deckRenderVersion += 1;
    }
    roomDecksCode = code || null;
    lastDeckPushKey = null;
  }

  function maybePushDecksToRoom(state) {
    if (!state || !roomCode || !state.is_owner || !state.training_mode) return;
    if (state.game_in_progress) return;
    const key = roomCode + "|" + JSON.stringify(localDecks);
    if (lastDeckPushKey === key) return;
    if (!localDecks.length && !(state.training_decks || []).length) {
      lastDeckPushKey = key;
      return;
    }
    lastDeckPushKey = key;
    socket.emit("set_training_decks", { code: roomCode, decks: localDecks });
  }

  function renderSeats(state) {
    renderTrainingDeckRow(state);
    maybePushDecksToRoom(state);
    lastLobbyState = state;
    mySeatChosen = state.your_seat ?? null;
    renderLobbyBadges(state);
    const wrap = document.getElementById("seats");
    wrap.innerHTML = "";
    const bots = state.available_bots || [];
    const choices = state.bot_choices || {};
    SEAT_KEYS.forEach(key => {
      const info = state.seats[String(key)];
      const row = document.createElement("div");
      row.className = "seat-row";

      const label = document.createElement("div");
      let labelText, teamClass = "";
      if (key === "board") {
        labelText = "🖥️ Plateau (écran partagé)";
      } else {
        labelText = "Joueur " + (key + 1);
        teamClass = key % 2 === 0 ? "team-a" : "team-b";
      }
      const isMine = key === mySeatChosen;
      if (isMine) row.classList.add("mine");

      label.innerHTML =
        '<div class="seat-label ' + teamClass + '">' + labelText + (teamClass ? (key % 2 === 0 ? " · Équipe A" : " · Équipe B") : "") + "</div>" +
        (info.name
          ? '<div class="seat-name">' + escapeHtml(info.name) + (isMine ? " (toi)" : "") + (info.connected ? "" : " · hors ligne") + "</div>"
          : key === "board"
            ? '<div class="seat-empty-label">Libre</div>'
            : '<div class="seat-empty-label">🤖 ' + escapeHtml(botSeatName(choices[String(key)], key)) + "</div>");
      row.appendChild(label);
      if (!info.name && key !== "board") {
        const bot = findBot(choices[String(key)]);
        const avatar = bot && botAvatar(bot.avatars && bot.avatars[key], bot.names[key], "lobby-avatar");
        if (avatar) label.insertBefore(avatar, label.querySelector(".seat-empty-label"));
      }

      const controls = document.createElement("div");
      controls.className = "seat-controls";

      // Sélecteur de bot sous chaque siège vide : le choix est partagé
      // (stocké dans la room, diffusé à tout le lobby via lobby_update).
      if (!info.name && key !== "board" && bots.length) {
        row.classList.add("with-bot");
        const picker = document.createElement("div");
        picker.className = "bot-picker";
        const pickerControls = document.createElement("div");
        pickerControls.className = "bot-picker-controls";
        const select = document.createElement("select");
        select.className = "bot-select";
        select.title = "Choisir une famille et une version de bot";
        select.setAttribute("aria-label", "Version du bot pour le joueur " + (key + 1));
        select.setAttribute("aria-describedby", "bot-summary-" + key);
        const families = new Map();
        bots.forEach(b => {
          const family = b.family || b.label;
          if (!families.has(family)) {
            const group = document.createElement("optgroup");
            group.label = family + (b.theme ? " · " + b.theme : "");
            families.set(family, group);
            select.appendChild(group);
          }
          const opt = document.createElement("option");
          opt.value = b.id;
          const rating = botRatingOf(b);
          opt.textContent = b.label + " " + botStars(b) +
            (rating ? " · BeloElo " + formatBotRating(rating) : "");
          if (b.id === choices[String(key)]) opt.selected = true;
          families.get(family).appendChild(opt);
        });
        select.onchange = () => {
          socket.emit("set_bot", { code: roomCode, seat: key, bot_id: select.value });
        };
        pickerControls.appendChild(select);

        // La fiche détaille la méthode et crédite l'auteur du bot choisi.
        const infoBtn = document.createElement("button");
        infoBtn.className = "info-btn";
        infoBtn.textContent = "ⓘ";
        infoBtn.title = "Méthode et auteur du bot";
        infoBtn.setAttribute("aria-label", "À propos du bot pour le joueur " + (key + 1));
        infoBtn.onclick = () => showBotInfo(select.value, key);
        pickerControls.appendChild(infoBtn);
        picker.appendChild(pickerControls);
        const summary = document.createElement("p");
        summary.className = "bot-summary";
        summary.id = "bot-summary-" + key;
        const selectedBot = findBot(choices[String(key)]);
        const selectedRating = selectedBot ? botRatingOf(selectedBot) : null;
        summary.textContent = selectedBot
          ? (selectedRating ? "BeloElo : " + formatBotRating(selectedRating) + " · " : "") +
            "Par " + selectedBot.author + " — " + selectedBot.description : "";
        picker.appendChild(summary);
        controls.appendChild(picker);
      }

      if (!info.name) {
        const btn = document.createElement("button");
        btn.className = "seat-take-btn";
        btn.textContent = "S'asseoir";
        btn.onclick = () => {
          seatLost = false;
          socket.emit("take_seat", {
            code: roomCode,
            seat: key,
            token: clientToken(),
            user_id: currentUserId(),
          });
        };
        controls.appendChild(btn);
      } else if (isMine) {
        const btn = document.createElement("button");
        btn.className = "seat-take-btn";
        btn.style.background = "transparent";
        btn.style.color = "rgba(247,241,227,.6)";
        btn.textContent = "Se lever";
        btn.onclick = () => {
          socket.emit("leave_seat", { code: roomCode });
        };
        controls.appendChild(btn);
      }

      if (controls.childNodes.length) row.appendChild(controls);

      wrap.appendChild(row);
    });

    if (state.target_score) {
      document.getElementById("target-score").value = String(state.target_score);
    }
    syncTimeControl(state);
    const trainingToggle = document.getElementById("training-mode");
    if (trainingToggle) {
      trainingToggle.checked = !!state.training_mode;
      trainingToggle.disabled = !!state.game_in_progress;
    }

    if (state.game_in_progress && !seatLost) {
      showScreen("screen-game");
    }
  }

  document.getElementById("btn-start").addEventListener("click", () => {
    socket.emit("start_game", {
      code: roomCode,
      target_score: parseInt(document.getElementById("target-score").value, 10),
      bots: (lastLobbyState && lastLobbyState.bot_choices) || {},
    });
  });

  document.getElementById("btn-leave-lobby").addEventListener("click", () => {
    // Quitter efface le salon mémorisé : le rechargement retombe sur l'accueil
    // au lieu de rejoindre à nouveau le même salon.
    forgetRoom();
    location.reload();
  });

  document.getElementById("bot-info-close").addEventListener("click", hideBotInfo);
  document.getElementById("bot-info-overlay").addEventListener("click", e => {
    if (e.target.id === "bot-info-overlay") hideBotInfo();
  });

  function resetGameView() {
    clearRedealAnimation();
    resetBeloteBubbles();
    activeDeck = null;
    activeDeckHints = false;
    lastStateGameId = null;
    lastStateSeq = -1;
    recapState = null;
    recapDonneNumber = null;
    handReviewState = null;
    document.getElementById("hand-review").classList.add("hidden");
    dismissedDonneNumber = null;
    dismissedClaimDonneNumber = null;
    lastTrickAnimationKey = null;
    bidBubbleState.donne = null;
    bidFormState.key = null;
    trainingHintKey = null;
    trainingHintRevealed = false;
    if (trainingHintButton && trainingHintButton.parentElement) {
      trainingHintButton.parentElement.classList.remove("has-training-hint");
      trainingHintButton.parentElement.removeChild(trainingHintButton);
    }
    trainingQuizDraft = { key: null, option: null };
    trainingQuizFocusKey = null;
    trainingQuizRecapOpen = false;
    document.getElementById("training-quiz").classList.add("hidden");
    document.getElementById("training-quiz-content").replaceChildren();
    document.getElementById("training-badge").classList.add("hidden");
    document.getElementById("donne-recap").classList.remove("recap-final");
    ["donne-recap", "claim-notice", "last-trick-popup"].forEach(id =>
      document.getElementById(id).classList.add("hidden"));
  }

  document.getElementById("donne-recap").addEventListener("click", event => {
    if (!event.target.closest("#btn-new-game")) return;
    event.stopPropagation();
    if (!lastRenderedState || !lastRenderedState.game_over) return;
    resetGameView();
    socket.emit("new_game", { code: roomCode });
    showScreen("screen-lobby");
  });

  // ------------------------------------------------------------------
  // Socket events — salon
  // ------------------------------------------------------------------
  socket.on("room_created", data => {
    roomCode = data.code;
    resetRoomDecks(data.code);
    myName = data.name;
    rememberRoom();
    enterLobby(data.code);
  });

  socket.on("lobby_joined", data => {
    roomCode = data.code;
    resetRoomDecks(data.code);
    rememberRoom();
    enterLobby(data.code);
    renderSeats(data);
  });

  socket.on("lobby_update", data => {
    if (data.code !== roomCode) return;
    renderSeats(data);
  });

  socket.on("training_deck_update", data => {
    if (!data || data.code !== roomCode) return;
    roomDecks = Array.isArray(data.training_decks) ? data.training_decks : [];
    roomDecksCode = data.code;
    deckRenderVersion += 1;
    const gameScreen = document.getElementById("screen-game");
    if (lastRenderedState && gameScreen && !gameScreen.classList.contains("hidden")) {
      renderGame(lastRenderedState);
    }
  });

  socket.on("game_started", () => {
    seatLost = false;
    resetGameView();
    showScreen("screen-game");
  });

  socket.on("error_message", d => showToast(d.message));

  // Temps total écoulé : le siège est repris par le bot par défaut, et le
  // joueur repasse spectateur (il reste dans le salon pour la suite).
  socket.on("seat_lost", d => {
    seatLost = true;
    mySeatChosen = null;
    resetGameView();
    showToast((d && d.message) || "Ton temps total est écoulé : le bot te remplace.");
    showScreen("screen-lobby");
    socket.emit("request_state", { code: roomCode });
  });

  socket.on("public_rooms", data => renderPublicRooms(data && data.rooms));

  // ------------------------------------------------------------------
  // Déclaration temporaire de fin de partie (voir declaration.py)
  // ------------------------------------------------------------------
  let declarationPrompt = null;
  let declarationScreen = null;
  let declarationCode = null;

  function hideDeclarationPrompt() {
    if (!declarationPrompt) return;
    declarationPrompt.remove();
    declarationPrompt = null;
  }

  function hideDeclarationScreen() {
    if (!declarationScreen) return;
    declarationScreen.remove();
    declarationScreen = null;
  }

  function showDeclarationPrompt(code) {
    if (declarationPrompt) return; // pas de double popup sur un état rediffusé.
    declarationCode = code;
    const box = document.createElement("div");
    box.className = "overlay interactive declaration-overlay";
    box.innerHTML =
      '<div class="overlay-box declaration-box">' +
      "<h2>Un mot pour ta partenaire ?</h2>" +
      "<p>Envoyer ta déclaration d'amour pour clore la partie ?</p>" +
      '<div class="recap-actions">' +
      '<button type="button" class="btn btn-primary" data-send>Oui, envoyer</button>' +
      '<button type="button" class="btn btn-ghost" data-skip>Pas maintenant</button>' +
      "</div></div>";
    box.addEventListener("click", event => {
      const button = event.target.closest("button");
      if (!button) return;
      socket.emit("declaration_reply", {
        code: declarationCode,
        accept: button.hasAttribute("data-send"),
      });
      hideDeclarationPrompt();
    });
    document.body.appendChild(box);
    declarationPrompt = box;
  }

  function showDeclarationScreen(data) {
    if (declarationScreen) return; // déjà affiché : pas de rejeu après reconnexion.
    declarationCode = data.code;
    const box = document.createElement("div");
    box.className = "overlay interactive declaration-overlay";
    const panel = document.createElement("div");
    panel.className = "overlay-box declaration-box";
    const title = document.createElement("h2");
    title.textContent = "Pour toi ♥";
    const text = document.createElement("p");
    text.className = "declaration-text";
    text.textContent = data.text || "";
    const close = document.createElement("button");
    close.type = "button";
    close.className = "btn btn-primary";
    close.textContent = "Fermer";
    close.addEventListener("click", () => {
      socket.emit("declaration_closed", { code: declarationCode });
      hideDeclarationScreen();
    });
    panel.append(title, text, close);
    box.appendChild(panel);
    document.body.appendChild(box);
    declarationScreen = box;
  }

  socket.on("declaration_ask", d => showDeclarationPrompt((d && d.code) || roomCode));
  socket.on("declaration_show", d => showDeclarationScreen(d || {}));
  socket.on("declaration_sent", () => showToast("Déclaration envoyée."));

  socket.on("connect", () => {
    if (roomCode && myName) {
      socket.emit("join_lobby", {
        code: roomCode,
        name: myName,
        token: clientToken(),
        user_id: currentUserId(),
      });
      // Un spectateur n'a pas de siège : ne jamais lui envoyer take_seat.
      if (mySeatChosen !== null && mySeatChosen !== "spectator") {
        socket.emit("take_seat", {
          code: roomCode,
          seat: mySeatChosen,
          token: clientToken(),
          user_id: currentUserId(),
        });
      }
      socket.emit("request_state", { code: roomCode });
      // Si le salon a disparu (fermé pendant l'absence), on retombe sur
      // l'accueil avec l'annuaire déjà chargé.
      requestPublicRooms();
    } else {
      requestPublicRooms();
    }
  });

  // ------------------------------------------------------------------
  // Jeux de cartes personnalisés (stockage local et éditeur)
  // ------------------------------------------------------------------
  function cloneDeck(deck) {
    return JSON.parse(JSON.stringify(deck));
  }

  function sanitizeLocalDeck(raw) {
    if (!raw || typeof raw !== "object") return null;
    const id = typeof raw.id === "string" ? raw.id.trim() : "";
    if (!DECK_ID_RE.test(id)) return null;
    const rawName = typeof raw.name === "string" ? raw.name.trim() : "";
    if (!rawName) return null;
    const name = rawName.slice(0, DECK_MAX_NAME);
    const cards = {};
    if (raw.cards && typeof raw.cards === "object" && !Array.isArray(raw.cards)) {
      Object.keys(raw.cards).forEach(cardId => {
        if (!VALID_CARD_IDS.has(cardId)) return;
        const entry = raw.cards[cardId];
        if (!entry || typeof entry !== "object") return;
        const cardName = typeof entry.name === "string"
          ? entry.name.trim().slice(0, DECK_MAX_CARD_NAME) : "";
        const image = typeof entry.image === "string"
          && entry.image.length <= DECK_MAX_IMAGE_CHARS
          && DECK_IMAGE_RE.test(entry.image) ? entry.image : "";
        if (!cardName && !image) return;
        cards[cardId] = image ? { name: cardName, image } : { name: cardName };
      });
    }
    if (!Object.keys(cards).length) return null;
    return { id, name, cards };
  }

  function loadDecksFromStorage(storageKey) {
    let raw = [];
    try {
      raw = JSON.parse(localStorage.getItem(storageKey) || "[]");
    } catch (err) {
      raw = [];
    }
    if (!Array.isArray(raw)) return [];
    const decks = [];
    const seen = new Set();
    raw.forEach(item => {
      if (decks.length >= DECK_MAX_COUNT) return;
      const deck = sanitizeLocalDeck(item);
      if (deck && !seen.has(deck.id)) {
        seen.add(deck.id);
        decks.push(deck);
      }
    });
    return decks;
  }

  function loadLocalDecks() {
    return loadDecksFromStorage(DECKS_KEY);
  }

  function writeDecksToStorage(storageKey, nextDecks) {
    try {
      localStorage.setItem(storageKey, JSON.stringify(nextDecks));
      return true;
    } catch (err) {
      return false;
    }
  }

  function persistLocalDecks(nextDecks) {
    if (!writeDecksToStorage(DECKS_KEY, nextDecks)) {
      showToast("Stockage local indisponible ou plein : impossible d'enregistrer le jeu.");
      return false;
    }
    localDecks = nextDecks;
    return true;
  }

  function cloudDeckUser() {
    const auth = window.BeloteAuth;
    if (!auth || typeof auth.currentUserId !== "function") return null;
    if (typeof auth.listCustomDecks !== "function"
        || typeof auth.saveCustomDeck !== "function"
        || typeof auth.deleteCustomDeck !== "function") return null;
    return auth.currentUserId() || null;
  }

  function applyDeckCollection(nextDecks) {
    localDecks = nextDecks;
    if (deckEditor.deck && !deckEditor.dirty) {
      const current = localDecks.find(deck => deck.id === deckEditor.deck.id);
      deckEditor.deck = current
        ? cloneDeck(current)
        : (localDecks.length ? cloneDeck(localDecks[0]) : null);
      deckEditor.originalId = deckEditor.deck ? deckEditor.deck.id : null;
    } else if (!deckEditor.deck && localDecks.length) {
      deckEditor.deck = cloneDeck(localDecks[0]);
      deckEditor.originalId = localDecks[0].id;
      setDeckDirty(false);
    }
    const screen = document.getElementById("screen-decks");
    if (screen && !screen.classList.contains("hidden")) renderDecksScreen();
    maybePushDecksToRoom(lastLobbyState);
  }

  async function syncDecksWithCloud() {
    const auth = window.BeloteAuth;
    const userId = cloudDeckUser();
    if (!userId) {
      cloudDecksRequestSeq += 1;
      cloudDecksSync = null;
      cloudDecksSyncUserId = null;
      if (cloudDecksUserId) {
        cloudDecksUserId = null;
        applyDeckCollection(loadDecksFromStorage(DECKS_KEY));
      }
      return;
    }
    if (cloudDecksSync && cloudDecksSyncUserId === userId) {
      return cloudDecksSync;
    }
    const seq = ++cloudDecksRequestSeq;
    const run = (async () => {
      const cacheKey = DECKS_USER_KEY_PREFIX + userId;
      const cached = loadDecksFromStorage(cacheKey);
      if (cloudDecksUserId !== userId && cached.length) {
        cloudDecksUserId = userId;
        applyDeckCollection(cached);
      }
      const listed = await auth.listCustomDecks();
      if (seq !== cloudDecksRequestSeq || cloudDeckUser() !== userId) return;
      if (!listed || !listed.ok) {
        if (listed && listed.error) {
          console.warn("[decks] lecture des jeux du compte impossible :", listed.error);
        }
        return;
      }
      const remote = [];
      const seen = new Set();
      (listed.decks || []).forEach(raw => {
        if (remote.length >= DECK_MAX_COUNT) return;
        const deck = sanitizeLocalDeck(raw);
        if (deck && !seen.has(deck.id)) {
          seen.add(deck.id);
          remote.push(deck);
        }
      });
      let merged = remote;
      let migrated = true;
      try {
        migrated = localStorage.getItem(DECKS_MIGRATED_KEY_PREFIX + userId) === "1";
      } catch (err) {
        migrated = true;
      }
      if (!migrated) {
        let uploadsOk = true;
        const guestDecks = loadDecksFromStorage(DECKS_KEY);
        for (const guest of guestDecks) {
          if (seq !== cloudDecksRequestSeq || cloudDeckUser() !== userId) return;
          if (seen.has(guest.id)) continue;
          if (merged.length >= DECK_MAX_COUNT) break;
          const saved = await auth.saveCustomDeck(guest);
          if (seq !== cloudDecksRequestSeq || cloudDeckUser() !== userId) return;
          if (!saved || !saved.ok) {
            uploadsOk = false;
            console.warn("[decks] envoi d'un jeu local vers le compte impossible :",
              saved && saved.error);
            seen.add(guest.id);
            merged.push(guest);
            continue;
          }
          seen.add(guest.id);
          merged.push(guest);
        }
        if (uploadsOk) {
          try {
            localStorage.setItem(DECKS_MIGRATED_KEY_PREFIX + userId, "1");
            localStorage.removeItem(DECKS_KEY);
          } catch (err) { /* stockage local indisponible : nouvelle tentative au prochain passage */ }
        }
      }
      cloudDecksUserId = userId;
      writeDecksToStorage(cacheKey, merged);
      applyDeckCollection(merged);
    })();
    cloudDecksSync = run;
    cloudDecksSyncUserId = userId;
    try {
      await run;
    } finally {
      if (cloudDecksSync === run) {
        cloudDecksSync = null;
        cloudDecksSyncUserId = null;
      }
    }
  }

  async function ensureCloudDecksReady() {
    const userId = cloudDeckUser();
    if (!userId) return;
    if (cloudDecksSync && cloudDecksSyncUserId === userId) {
      await cloudDecksSync;
      return;
    }
    if (cloudDecksUserId !== userId) {
      await syncDecksWithCloud();
    }
  }

  function newDeckId() {
    let id;
    do {
      id = "deck-" + Date.now().toString(36) + "-" +
        Math.random().toString(36).slice(2, 8);
    } while (localDecks.some(deck => deck.id === id));
    return id;
  }

  function confirmDiscardDeckChanges() {
    if (!deckEditor.dirty) return true;
    return window.confirm("Abandonner les modifications non enregistrées ?");
  }

  function setDeckDirty(dirty) {
    deckEditor.dirty = !!dirty;
    const indicator = document.getElementById("deck-dirty");
    if (indicator) indicator.classList.toggle("hidden", !deckEditor.dirty);
  }

  function openDecksScreen(returnScreen) {
    deckReturnScreen = returnScreen === "screen-lobby" ? "screen-lobby" : "screen-home";
    closeMiniGameView();
    if (!deckEditor.deck && localDecks.length) {
      deckEditor.deck = cloneDeck(localDecks[0]);
      deckEditor.originalId = localDecks[0].id;
      setDeckDirty(false);
    }
    showScreen("screen-decks");
    renderDecksScreen();
    if (cloudDeckUser()) syncDecksWithCloud();
  }

  function selectLocalDeck(deckId) {
    const deck = localDecks.find(item => item.id === deckId);
    if (!deck) return;
    if (deckEditor.deck && deckEditor.deck.id === deckId && !deckEditor.dirty) return;
    if (!confirmDiscardDeckChanges()) return;
    deckEditor.deck = cloneDeck(deck);
    deckEditor.originalId = deck.id;
    setDeckDirty(false);
    renderDecksScreen();
  }

  function createNewDeckDraft() {
    if (localDecks.length >= DECK_MAX_COUNT) {
      showToast("20 jeux personnalisés au maximum.");
      return;
    }
    if (!confirmDiscardDeckChanges()) return;
    deckEditor.deck = { id: newDeckId(), name: "Nouveau jeu", cards: {} };
    deckEditor.originalId = null;
    setDeckDirty(true);
    renderDecksScreen();
    const nameInput = document.getElementById("deck-name-input");
    if (nameInput) {
      nameInput.focus();
      nameInput.select();
    }
  }

  async function saveCurrentDeck() {
    const draft = deckEditor.deck;
    if (!draft) return;
    const name = (draft.name || "").trim().slice(0, DECK_MAX_NAME);
    if (!name) {
      showToast("Donne un nom au jeu.");
      return;
    }
    const cards = {};
    Object.keys(draft.cards || {}).forEach(cardId => {
      if (!VALID_CARD_IDS.has(cardId)) return;
      const entry = draft.cards[cardId] || {};
      const cardName = typeof entry.name === "string"
        ? entry.name.trim().slice(0, DECK_MAX_CARD_NAME) : "";
      const image = typeof entry.image === "string" && entry.image ? entry.image : "";
      if (!cardName && !image) return;
      cards[cardId] = image ? { name: cardName, image } : { name: cardName };
    });
    if (!Object.keys(cards).length) {
      showToast("Personnalise au moins une carte (nom ou image).");
      return;
    }
    const saved = { id: draft.id, name, cards };
    const userId = cloudDeckUser();
    if (userId) {
      await ensureCloudDecksReady();
      const auth = window.BeloteAuth;
      const result = await auth.saveCustomDeck(saved);
      if (!result || !result.ok) {
        showToast("Enregistrement dans le compte impossible" +
          (result && result.error ? " : " + result.error : "."));
        return;
      }
      cloudDecksUserId = userId;
      const exists = localDecks.some(deck => deck.id === saved.id);
      const next = exists
        ? localDecks.map(deck => (deck.id === saved.id ? saved : deck))
        : [...localDecks, saved];
      writeDecksToStorage(DECKS_USER_KEY_PREFIX + userId, next);
      localDecks = next;
    } else {
      const exists = localDecks.some(deck => deck.id === saved.id);
      const next = exists
        ? localDecks.map(deck => (deck.id === saved.id ? saved : deck))
        : [...localDecks, saved];
      if (!persistLocalDecks(next)) return;
    }
    if (!deckEditor.deck || deckEditor.deck.id !== saved.id) return;
    deckEditor.deck = cloneDeck(saved);
    deckEditor.originalId = saved.id;
    setDeckDirty(false);
    renderDecksScreen();
    maybePushDecksToRoom(lastLobbyState);
    showToast("Jeu enregistré.");
  }

  async function deleteCurrentDeck() {
    const draft = deckEditor.deck;
    if (!draft) return;
    const label = draft.name || "ce jeu";
    if (!window.confirm("Supprimer le jeu « " + label + " » ?")) return;
    const exists = localDecks.some(item => item.id === draft.id);
    if (exists) {
      const userId = cloudDeckUser();
      if (userId) {
        await ensureCloudDecksReady();
        const auth = window.BeloteAuth;
        const result = await auth.deleteCustomDeck(draft.id);
        if (!result || !result.ok) {
          showToast("Suppression dans le compte impossible" +
            (result && result.error ? " : " + result.error : "."));
          return;
        }
        cloudDecksUserId = userId;
        const next = localDecks.filter(item => item.id !== draft.id);
        writeDecksToStorage(DECKS_USER_KEY_PREFIX + userId, next);
        localDecks = next;
      } else {
        const next = localDecks.filter(item => item.id !== draft.id);
        if (!persistLocalDecks(next)) return;
      }
    }
    if (!deckEditor.deck || deckEditor.deck.id !== draft.id) return;
    deckEditor.deck = null;
    deckEditor.originalId = null;
    setDeckDirty(false);
    if (localDecks.length) {
      deckEditor.deck = cloneDeck(localDecks[0]);
      deckEditor.originalId = localDecks[0].id;
    }
    renderDecksScreen();
    maybePushDecksToRoom(lastLobbyState);
  }

  function renderDecksScreen() {
    renderDeckList();
    renderDeckEditor();
    renderMiniGameDeckSelect();
  }

  function renderDeckList() {
    const list = document.getElementById("deck-list");
    if (!list) return;
    list.innerHTML = "";
    if (!localDecks.length) {
      const empty = document.createElement("p");
      empty.className = "deck-list-empty";
      empty.textContent = "Aucun jeu enregistré.";
      list.appendChild(empty);
    }
    localDecks.forEach(deck => {
      const btn = document.createElement("button");
      btn.type = "button";
      const active = !!(deckEditor.deck && deckEditor.deck.id === deck.id);
      btn.className = "deck-list-item" + (active ? " active" : "");
      const nameEl = document.createElement("span");
      nameEl.className = "deck-list-item-name";
      nameEl.textContent = deck.name;
      const metaEl = document.createElement("span");
      metaEl.className = "deck-list-item-meta";
      const count = Object.keys(deck.cards || {}).length;
      metaEl.textContent = count + (count === 1 ? " carte personnalisée" : " cartes personnalisées");
      btn.append(nameEl, metaEl);
      btn.addEventListener("click", () => selectLocalDeck(deck.id));
      list.appendChild(btn);
    });
  }

  function renderDeckEditor() {
    const empty = document.getElementById("deck-editor-empty");
    const body = document.getElementById("deck-editor-body");
    const grid = document.getElementById("deck-cards-grid");
    const nameInput = document.getElementById("deck-name-input");
    if (!empty || !body || !grid || !nameInput) return;
    const deck = deckEditor.deck;
    if (!deck) {
      setDeckDirty(false);
      empty.classList.remove("hidden");
      body.classList.add("hidden");
      grid.innerHTML = "";
      return;
    }
    empty.classList.add("hidden");
    body.classList.remove("hidden");
    nameInput.value = deck.name || "";
    setDeckDirty(deckEditor.dirty);
    grid.innerHTML = "";
    DECK_SUITS.forEach(suit => {
      DECK_RANKS.forEach(rank => {
        grid.appendChild(buildDeckCardCell(suit, rank, deck));
      });
    });
  }

  function buildDeckCardCell(suit, rank, draft) {
    const cardId = rank.key + "_" + suit.key;
    const card = {
      id: cardId,
      rank: rank.short,
      suit: suit.key,
      symbol: suit.symbol,
      color: suit.color,
    };
    const cell = document.createElement("div");
    cell.className = "deck-card-editor";
    const previewSlot = document.createElement("div");
    previewSlot.className = "deck-card-preview-slot";
    const preview = cardEl(card, "deck-preview", draft);
    previewSlot.appendChild(preview);
    const original = document.createElement("div");
    original.className = "deck-card-original";
    original.textContent = rank.label + " " + suit.symbol + " · " + suit.label;
    const input = document.createElement("input");
    input.type = "text";
    input.maxLength = DECK_MAX_CARD_NAME;
    input.placeholder = "Nom personnalisé";
    input.value = (draft.cards && draft.cards[cardId] && draft.cards[cardId].name) || "";
    input.setAttribute("aria-label",
      "Nom personnalisé pour " + rank.label + " de " + suit.label);
    const actions = document.createElement("div");
    actions.className = "deck-card-actions";
    const fileInput = document.createElement("input");
    fileInput.type = "file";
    fileInput.accept = "image/*";
    fileInput.className = "deck-card-file-input";
    const imgBtn = document.createElement("button");
    imgBtn.type = "button";
    imgBtn.className = "btn deck-image-btn";
    const removeBtn = document.createElement("button");
    removeBtn.type = "button";
    removeBtn.className = "btn deck-image-remove";
    removeBtn.textContent = "Retirer l'image";

    const syncButtons = () => {
      const entry = draft.cards ? draft.cards[cardId] : null;
      const hasImage = !!(entry && entry.image);
      imgBtn.textContent = hasImage ? "Changer l'image" : "Ajouter une image";
      removeBtn.classList.toggle("hidden", !hasImage);
    };
    const updateEntry = mutate => {
      if (!draft.cards) draft.cards = {};
      const current = draft.cards[cardId]
        ? { ...draft.cards[cardId] } : { name: "" };
      mutate(current);
      if (typeof current.name !== "string") current.name = "";
      current.name = current.name.slice(0, DECK_MAX_CARD_NAME);
      const hasName = current.name.trim().length > 0;
      if (!hasName && !current.image) {
        delete draft.cards[cardId];
      } else {
        const stored = { name: current.name };
        if (current.image) stored.image = current.image;
        draft.cards[cardId] = stored;
      }
      applyCardFace(preview, card, draft);
      syncButtons();
      setDeckDirty(true);
    };

    input.addEventListener("input", () => {
      updateEntry(entry => { entry.name = input.value; });
    });
    imgBtn.addEventListener("click", () => fileInput.click());
    fileInput.addEventListener("change", async () => {
      const file = fileInput.files && fileInput.files[0];
      fileInput.value = "";
      if (!file) return;
      try {
        const dataUrl = await imageFileToDataUrl(file);
        if (!deckEditor.deck || deckEditor.deck !== draft) return;
        updateEntry(entry => { entry.image = dataUrl; });
      } catch (err) {
        showToast(err && err.message ? err.message : "Image illisible ou trop volumineuse.");
      }
    });
    removeBtn.addEventListener("click", () => {
      updateEntry(entry => { delete entry.image; });
    });
    actions.append(fileInput, imgBtn, removeBtn);
    cell.append(previewSlot, original, input, actions);
    syncButtons();
    return cell;
  }

  function imageFileToDataUrl(file) {
    return new Promise((resolve, reject) => {
      if (!file || !file.type || !file.type.startsWith("image/")) {
        reject(new Error("Choisis un fichier image."));
        return;
      }
      if (file.size > 8 * 1024 * 1024) {
        reject(new Error("Image trop volumineuse (8 Mo maximum)."));
        return;
      }
      const reader = new FileReader();
      reader.onerror = () => reject(new Error("Impossible de lire l'image."));
      reader.onload = () => {
        const img = new Image();
        img.onerror = () => reject(new Error("Image illisible."));
        img.onload = () => {
          const draw = size => {
            const canvas = document.createElement("canvas");
            canvas.width = size;
            canvas.height = size;
            const ctx = canvas.getContext("2d");
            if (!ctx) return null;
            ctx.fillStyle = "#f7f1e3";
            ctx.fillRect(0, 0, size, size);
            const iw = img.naturalWidth || size;
            const ih = img.naturalHeight || size;
            const scale = Math.max(size / iw, size / ih);
            const w = iw * scale;
            const h = ih * scale;
            ctx.drawImage(img, (size - w) / 2, (size - h) / 2, w, h);
            return canvas;
          };
          let canvas = draw(96);
          if (!canvas) {
            reject(new Error("Canvas indisponible pour traiter l'image."));
            return;
          }
          let quality = 0.82;
          let dataUrl = canvas.toDataURL("image/jpeg", quality);
          while (dataUrl.length > DECK_MAX_IMAGE_CHARS && quality > 0.42) {
            quality -= 0.1;
            dataUrl = canvas.toDataURL("image/jpeg", quality);
          }
          if (dataUrl.length > DECK_MAX_IMAGE_CHARS) {
            canvas = draw(64);
            if (canvas) dataUrl = canvas.toDataURL("image/jpeg", 0.62);
          }
          if (!dataUrl.startsWith("data:image/jpeg;base64,")
              || dataUrl.length > DECK_MAX_IMAGE_CHARS) {
            reject(new Error("Image trop lourde une fois compressée."));
            return;
          }
          resolve(dataUrl);
        };
        img.src = reader.result;
      };
      reader.readAsDataURL(file);
    });
  }

  // ------------------------------------------------------------------
  // Mini-jeux de la page des decks (30 secondes par manche)
  // ------------------------------------------------------------------
  function miniCardFromIds(cardId) {
    const value = String(cardId || "");
    const cut = value.indexOf("_");
    if (cut <= 0) return null;
    const rankKey = value.slice(0, cut);
    const suitKey = value.slice(cut + 1);
    const rank = DECK_RANKS.find(item => item.key === rankKey);
    const suit = DECK_SUITS.find(item => item.key === suitKey);
    if (!rank || !suit) return null;
    return {
      id: value,
      rank: rank.short,
      suit: suit.key,
      symbol: suit.symbol,
      color: suit.color,
    };
  }

  function miniAllCards() {
    const cards = [];
    DECK_SUITS.forEach(suit => {
      DECK_RANKS.forEach(rank => {
        cards.push(miniCardFromIds(rank.key + "_" + suit.key));
      });
    });
    return cards.filter(Boolean);
  }

  function miniCardName(deck, card) {
    const entry = customCardEntry(card, deck);
    return entry && entry.name ? entry.name.trim() : "";
  }

  function miniNormalizeText(value) {
    return String(value || "").normalize("NFD").replace(/[\u0300-\u036f]/g, "")
      .toLocaleLowerCase("fr").trim();
  }

  function miniGameSelectedDeck() {
    if (!localDecks.length) return null;
    const chosen = localDecks.find(deck => deck.id === miniGameDeckId);
    if (chosen) return chosen;
    if (miniGameDeckId) miniGameDeckId = null;
    const editingId = deckEditor.deck ? deckEditor.deck.id : null;
    const editing = editingId ? localDecks.find(deck => deck.id === editingId) : null;
    return editing || localDecks[0];
  }

  function miniGamePlural(count, singular, plural) {
    return count + " " + (count > 1 ? plural : singular);
  }

  function renderMiniGameDeckSelect() {
    const select = document.getElementById("mini-game-deck");
    if (!select) return;
    const current = miniGameSelectedDeck();
    select.innerHTML = "";
    if (!current) {
      const option = document.createElement("option");
      option.value = "";
      option.textContent = "Aucun deck";
      select.appendChild(option);
      select.disabled = true;
    } else {
      select.disabled = false;
      localDecks.forEach(deck => {
        const option = document.createElement("option");
        option.value = deck.id;
        option.textContent = deck.name;
        select.appendChild(option);
      });
      select.value = current.id;
    }
    const cards = miniAllCards();
    const named = current ? cards.filter(card => !!miniCardName(current, card)).length : 0;
    const custom = current ? cards.filter(card => !!customCardEntry(card, current)).length : 0;
    const namesBtn = document.getElementById("btn-game-names");
    const reverseBtn = document.getElementById("btn-game-reverse");
    const duelBtn = document.getElementById("btn-game-duel");
    if (namesBtn) namesBtn.disabled = !current || !named;
    if (reverseBtn) reverseBtn.disabled = !current || !custom;
    if (duelBtn) duelBtn.disabled = !current;
    const message = document.getElementById("deck-games-message");
    if (!message) return;
    const problems = [];
    if (!current) problems.push("Enregistre un deck pour tester les mini-jeux.");
    if (current && !named) problems.push("« Carte → nom » demande au moins un nom personnalisé.");
    if (current && !custom) problems.push("« Carte perso → carte » demande au moins une carte personnalisée.");
    message.textContent = problems.join(" ");
    message.classList.toggle("hidden", !problems.length || !!(miniGame && miniGame.active));
  }

  function setMiniGameFeedback(text, tone) {
    const el = document.getElementById("deck-game-feedback");
    if (!el) return;
    el.textContent = text || "";
    el.classList.toggle("correct", tone === "correct");
    el.classList.toggle("wrong", tone === "wrong");
  }

  function updateMiniGameScore(state) {
    const el = document.getElementById("deck-game-score");
    if (!el || !state) return;
    let text = "Réussites : " + state.score;
    if (state.kind === "duel") text += " · Erreurs : " + state.mistakes;
    el.textContent = text;
  }

  function clearMiniGameTimers(state) {
    if (!state) return;
    if (state.timerId) {
      window.clearInterval(state.timerId);
      state.timerId = null;
    }
    if (state.nextId) {
      window.clearTimeout(state.nextId);
      state.nextId = null;
    }
  }

  function stopMiniGame() {
    if (miniGame) {
      miniGame.active = false;
      clearMiniGameTimers(miniGame);
    }
    miniGame = null;
    miniGameSeq += 1;
  }

  function closeMiniGameView() {
    stopMiniGame();
    const stage = document.getElementById("deck-game-stage");
    const result = document.getElementById("deck-game-result");
    const editor = document.getElementById("deck-editor");
    const panel = document.getElementById("deck-game-panel");
    if (stage) {
      stage.innerHTML = "";
      stage.classList.remove("hidden");
    }
    if (result) result.classList.add("hidden");
    setMiniGameFeedback("", "");
    if (editor) editor.classList.remove("hidden");
    if (panel) panel.classList.add("hidden");
  }

  function startMiniGame(kind) {
    if (!MINI_GAME_LABELS[kind]) return;
    const deck = miniGameSelectedDeck();
    if (!deck) {
      renderMiniGameDeckSelect();
      return;
    }
    const savedDeck = cloneDeck(deck);
    const cards = miniAllCards();
    let pool = cards;
    if (kind === "names") {
      pool = cards.filter(card => !!miniCardName(savedDeck, card));
      if (!pool.length) {
        renderMiniGameDeckSelect();
        return;
      }
    } else if (kind === "reverse") {
      pool = cards.filter(card => !!customCardEntry(card, savedDeck));
      if (!pool.length) {
        renderMiniGameDeckSelect();
        return;
      }
    }
    stopMiniGame();
    const state = {
      kind,
      deck: savedDeck,
      cards,
      pool,
      current: null,
      score: 0,
      mistakes: 0,
      active: true,
      locked: false,
      deadline: Date.now() + MINI_GAME_SECONDS * 1000,
      timerId: null,
      nextId: null,
      suggestions: [],
      suggestionIndex: 0,
      nameChoices: [],
      seq: ++miniGameSeq,
    };
    miniGame = state;
    const editor = document.getElementById("deck-editor");
    const panel = document.getElementById("deck-game-panel");
    const stage = document.getElementById("deck-game-stage");
    const result = document.getElementById("deck-game-result");
    const title = document.getElementById("deck-game-title");
    const timer = document.getElementById("deck-game-timer");
    if (title) title.textContent = MINI_GAME_LABELS[kind];
    if (timer) timer.textContent = String(MINI_GAME_SECONDS);
    if (result) result.classList.add("hidden");
    if (stage) stage.classList.remove("hidden");
    if (editor) editor.classList.add("hidden");
    if (panel) panel.classList.remove("hidden");
    setMiniGameFeedback("", "");
    updateMiniGameScore(state);
    nextMiniGamePrompt(state);
    state.timerId = window.setInterval(() => {
      if (miniGame !== state || !state.active) return;
      const remaining = Math.max(0, Math.ceil((state.deadline - Date.now()) / 1000));
      if (timer) timer.textContent = String(remaining);
      if (Date.now() >= state.deadline) finishMiniGame(state);
    }, 100);
  }

  function finishMiniGame(state) {
    if (!state || !state.active) return;
    state.active = false;
    clearMiniGameTimers(state);
    const stage = document.getElementById("deck-game-stage");
    const result = document.getElementById("deck-game-result");
    const resultTitle = document.getElementById("deck-game-result-title");
    const resultScore = document.getElementById("deck-game-result-score");
    const timer = document.getElementById("deck-game-timer");
    if (timer) timer.textContent = "0";
    setMiniGameFeedback("", "");
    if (stage) stage.classList.add("hidden");
    if (resultTitle) resultTitle.textContent = "Temps écoulé !";
    if (resultScore) {
      let text = miniGamePlural(state.score, "réussite", "réussites") +
        " en " + MINI_GAME_SECONDS + " s";
      if (state.kind === "duel") {
        text += " · " + miniGamePlural(state.mistakes, "erreur", "erreurs");
      }
      resultScore.textContent = text;
    }
    if (result) result.classList.remove("hidden");
  }

  function nextMiniGamePrompt(state) {
    if (!state || !state.active || miniGame !== state) return;
    setMiniGameFeedback("", "");
    state.locked = false;
    if (state.kind === "names") renderNamesMiniPrompt(state);
    else if (state.kind === "reverse") renderReverseMiniPrompt(state);
    else renderDuelMiniPrompt(state);
  }

  function pickMiniCard(state) {
    const pool = state.pool;
    if (!pool.length) return null;
    let options = pool;
    if (pool.length > 1 && state.current && state.current.id) {
      const withoutCurrent = pool.filter(card => card.id !== state.current.id);
      if (withoutCurrent.length) options = withoutCurrent;
    }
    return options[Math.floor(Math.random() * options.length)];
  }

  function miniNormalCardLabel(card) {
    const rankKey = String(card.id).split("_")[0];
    const rank = DECK_RANKS.find(item => item.key === rankKey);
    const suit = DECK_SUITS.find(item => item.key === card.suit);
    return (rank ? rank.label : card.rank) + " de " + (suit ? suit.label : card.suit);
  }

  function renderNamesMiniPrompt(state) {
    const card = pickMiniCard(state);
    if (!card) return;
    state.current = card;
    state.suggestions = [];
    state.suggestionIndex = 0;
    const names = [];
    const seen = new Set();
    state.pool.forEach(item => {
      const name = miniCardName(state.deck, item);
      const key = miniNormalizeText(name);
      if (!key || seen.has(key)) return;
      seen.add(key);
      names.push(name);
    });
    names.sort((a, b) => a.localeCompare(b, "fr", { sensitivity: "base" }));
    state.nameChoices = names;
    const stage = document.getElementById("deck-game-stage");
    stage.innerHTML = "";
    const layout = document.createElement("div");
    layout.className = "mini-game-prompt";
    const cardWrap = document.createElement("div");
    cardWrap.className = "mini-game-prompt-card-wrap";
    cardWrap.appendChild(cardEl(card, "mini-game-prompt-card", null));
    const form = document.createElement("div");
    form.className = "mini-game-name-form";
    const label = document.createElement("label");
    label.className = "mini-game-label";
    label.htmlFor = "mini-game-name-input";
    label.textContent = "Quel est le nom personnalisé de cette carte ?";
    const input = document.createElement("input");
    input.id = "mini-game-name-input";
    input.type = "text";
    input.autocomplete = "off";
    input.spellcheck = false;
    input.maxLength = DECK_MAX_CARD_NAME;
    input.placeholder = "Tape le nom…";
    input.setAttribute("aria-autocomplete", "list");
    input.setAttribute("aria-controls", "mini-game-suggestions");
    const suggestions = document.createElement("div");
    suggestions.id = "mini-game-suggestions";
    suggestions.className = "mini-game-suggestions hidden";
    suggestions.setAttribute("role", "listbox");
    form.append(label, input, suggestions);
    layout.append(cardWrap, form);
    stage.appendChild(layout);
    const setActive = index => {
      if (!state.suggestions.length) return;
      state.suggestionIndex =
        ((index % state.suggestions.length) + state.suggestions.length) %
        state.suggestions.length;
      Array.from(suggestions.children).forEach((el, idx) => {
        const active = idx === state.suggestionIndex;
        el.classList.toggle("active", active);
        el.setAttribute("aria-selected", active ? "true" : "false");
      });
    };
    const renderSuggestions = () => {
      const query = miniNormalizeText(input.value);
      suggestions.innerHTML = "";
      if (!query) {
        state.suggestions = [];
        state.suggestionIndex = 0;
        suggestions.classList.add("hidden");
        return;
      }
      const matches = state.nameChoices.filter(name =>
        miniNormalizeText(name).startsWith(query)).slice(0, 10);
      state.suggestions = matches;
      state.suggestionIndex = 0;
      if (!matches.length) {
        suggestions.classList.add("hidden");
        return;
      }
      suggestions.classList.remove("hidden");
      matches.forEach((name, index) => {
        const option = document.createElement("button");
        option.type = "button";
        option.className = "mini-game-suggestion" + (index === 0 ? " active" : "");
        option.setAttribute("role", "option");
        option.setAttribute("aria-selected", index === 0 ? "true" : "false");
        option.textContent = name;
        option.addEventListener("mousedown", event => event.preventDefault());
        option.addEventListener("click", () => submitNameGuess(state, name));
        suggestions.appendChild(option);
      });
    };
    input.addEventListener("input", () => {
      input.classList.remove("is-wrong");
      setMiniGameFeedback("", "");
      renderSuggestions();
    });
    input.addEventListener("keydown", event => {
      if (event.key === "ArrowDown") {
        if (!state.suggestions.length) return;
        event.preventDefault();
        setActive(state.suggestionIndex + 1);
      } else if (event.key === "ArrowUp") {
        if (!state.suggestions.length) return;
        event.preventDefault();
        setActive(state.suggestionIndex - 1);
      } else if (event.key === "Enter") {
        event.preventDefault();
        const raw = input.value.trim();
        if (!raw && !state.suggestions.length) return;
        const rawNorm = miniNormalizeText(raw);
        let guess = state.suggestions.length
          ? state.suggestions[state.suggestionIndex] || state.suggestions[0] : raw;
        if (rawNorm) {
          const exact = state.nameChoices.find(name =>
            miniNormalizeText(name) === rawNorm);
          if (exact) guess = exact;
        }
        if (guess) submitNameGuess(state, guess);
      }
    });
    window.setTimeout(() => {
      if (miniGame !== state || !state.active) return;
      const field = document.getElementById("mini-game-name-input");
      if (field === input) input.focus();
    }, 0);
  }

  function submitNameGuess(state, guess) {
    if (!state || !state.active || !state.current || !state.current.id) return;
    const expected = miniCardName(state.deck, state.current);
    if (miniNormalizeText(guess) === miniNormalizeText(expected)) {
      state.score += 1;
      updateMiniGameScore(state);
      nextMiniGamePrompt(state);
      return;
    }
    setMiniGameFeedback("Ce n'est pas le bon nom.", "wrong");
    const input = document.getElementById("mini-game-name-input");
    if (input) {
      input.classList.add("is-wrong");
      input.focus();
      input.select();
    }
  }

  function renderReverseMiniPrompt(state) {
    const card = pickMiniCard(state);
    if (!card) return;
    state.current = card;
    const stage = document.getElementById("deck-game-stage");
    stage.innerHTML = "";
    const wrap = document.createElement("div");
    wrap.className = "mini-game-reverse";
    const prompt = document.createElement("div");
    prompt.className = "mini-game-reverse-prompt";
    const cardWrap = document.createElement("div");
    cardWrap.className = "mini-game-prompt-card-wrap";
    cardWrap.appendChild(cardEl(card, "mini-game-prompt-card", state.deck));
    const instruction = document.createElement("p");
    instruction.className = "mini-game-instruction";
    instruction.textContent = "Clique sur la carte normale correspondante.";
    prompt.append(cardWrap, instruction);
    const gridWrap = document.createElement("div");
    gridWrap.className = "mini-game-reverse-grid";
    const grid = document.createElement("div");
    grid.className = "mini-deck-grid";
    state.cards.forEach(normalCard => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "mini-deck-card-btn";
      btn.dataset.cardId = normalCard.id;
      btn.setAttribute("aria-label", miniNormalCardLabel(normalCard));
      btn.appendChild(cardEl(normalCard, "mini-deck-card", null));
      btn.addEventListener("click", () =>
        submitReverseGuess(state, normalCard.id, btn));
      grid.appendChild(btn);
    });
    gridWrap.appendChild(grid);
    wrap.append(prompt, gridWrap);
    stage.appendChild(wrap);
  }

  function submitReverseGuess(state, cardId, button) {
    if (!state || !state.active || !state.current) return;
    if (cardId === state.current.id) {
      state.score += 1;
      updateMiniGameScore(state);
      nextMiniGamePrompt(state);
      return;
    }
    setMiniGameFeedback("Non, ce n'est pas cette carte.", "wrong");
    if (button) {
      button.classList.add("is-wrong");
      window.setTimeout(() => {
        if (button.isConnected) button.classList.remove("is-wrong");
      }, 450);
    }
  }

  function miniDuelStrength(card, trumpKey) {
    const order = card.suit === trumpKey ? MINI_TRUMP_ORDER : MINI_NORMAL_ORDER;
    const rankKey = String(card.id).split("_")[0];
    const index = order.indexOf(rankKey);
    return index < 0 ? -1 : order.length - index;
  }

  function pickMiniDuel(state) {
    const cards = state.cards;
    const trump = DECK_SUITS[Math.floor(Math.random() * DECK_SUITS.length)];
    const trumpKey = trump.key;
    let first;
    let second;
    if (Math.random() < 0.5) {
      const suit = DECK_SUITS[Math.floor(Math.random() * DECK_SUITS.length)];
      const suitCards = cards.filter(card => card.suit === suit.key);
      const indexA = Math.floor(Math.random() * suitCards.length);
      let indexB = Math.floor(Math.random() * (suitCards.length - 1));
      if (indexB >= indexA) indexB += 1;
      first = suitCards[indexA];
      second = suitCards[indexB];
    } else {
      const trumpCards = cards.filter(card => card.suit === trumpKey);
      const otherCards = cards.filter(card => card.suit !== trumpKey);
      first = trumpCards[Math.floor(Math.random() * trumpCards.length)];
      second = otherCards[Math.floor(Math.random() * otherCards.length)];
      if (Math.random() < 0.5) {
        const swap = first;
        first = second;
        second = swap;
      }
    }
    const winnerId = first.suit === second.suit
      ? (miniDuelStrength(first, trumpKey) >= miniDuelStrength(second, trumpKey)
        ? first.id : second.id)
      : (first.suit === trumpKey ? first.id : second.id);
    return { trump, cards: [first, second], winnerId };
  }

  function renderDuelMiniPrompt(state) {
    const duel = pickMiniDuel(state);
    state.current = duel;
    const stage = document.getElementById("deck-game-stage");
    stage.innerHTML = "";
    const wrap = document.createElement("div");
    wrap.className = "mini-game-duel";
    const instruction = document.createElement("p");
    instruction.className = "mini-game-instruction";
    instruction.textContent = "Quelle carte remporte le pli ?";
    const trumpEl = document.createElement("div");
    trumpEl.className = "mini-game-trump " + duel.trump.color;
    const trumpLabel = document.createElement("span");
    trumpLabel.textContent = "Atout :";
    const trumpValue = document.createElement("strong");
    trumpValue.textContent = duel.trump.symbol + " " + duel.trump.label;
    trumpEl.append(trumpLabel, trumpValue);
    const cardsEl = document.createElement("div");
    cardsEl.className = "mini-game-duel-cards";
    duel.cards.forEach((card, index) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "mini-game-duel-btn";
      btn.dataset.index = String(index);
      btn.setAttribute("aria-label",
        "Carte " + (index === 0 ? "de gauche" : "de droite"));
      btn.appendChild(cardEl(card, "mini-game-duel-card", state.deck));
      btn.addEventListener("click", () => submitDuelChoice(state, index));
      cardsEl.appendChild(btn);
    });
    wrap.append(instruction, trumpEl, cardsEl);
    stage.appendChild(wrap);
  }

  function submitDuelChoice(state, index) {
    if (!state || !state.active || state.locked || !state.current) return;
    const duel = state.current;
    const chosen = duel.cards[index];
    if (!chosen) return;
    state.locked = true;
    const stage = document.getElementById("deck-game-stage");
    const cardsEl = stage ? stage.querySelector(".mini-game-duel-cards") : null;
    if (cardsEl) cardsEl.classList.add("is-locked");
    const buttons = stage ? Array.from(stage.querySelectorAll(".mini-game-duel-btn")) : [];
    const winnerIndex = duel.cards.findIndex(card => card.id === duel.winnerId);
    buttons.forEach(btn => {
      if (Number(btn.dataset.index) === winnerIndex) btn.classList.add("is-correct");
    });
    if (chosen.id === duel.winnerId) {
      state.score += 1;
      setMiniGameFeedback("Bien joué !", "correct");
    } else {
      state.mistakes += 1;
      if (buttons[index]) buttons[index].classList.add("is-wrong");
      setMiniGameFeedback("Raté !", "wrong");
    }
    updateMiniGameScore(state);
    const seq = state.seq;
    state.nextId = window.setTimeout(() => {
      state.nextId = null;
      if (miniGame === state && state.active && state.seq === seq) {
        nextMiniGamePrompt(state);
      }
    }, MINI_DUEL_DELAY);
  }

  const deckNameInput = document.getElementById("deck-name-input");
  if (deckNameInput) {
    deckNameInput.addEventListener("input", () => {
      if (!deckEditor.deck) return;
      deckEditor.deck.name = deckNameInput.value.slice(0, DECK_MAX_NAME);
      setDeckDirty(true);
    });
  }
  const deckSaveBtn = document.getElementById("btn-deck-save");
  if (deckSaveBtn) deckSaveBtn.addEventListener("click", saveCurrentDeck);
  const deckDeleteBtn = document.getElementById("btn-deck-delete");
  if (deckDeleteBtn) deckDeleteBtn.addEventListener("click", deleteCurrentDeck);
  const deckNewBtn = document.getElementById("btn-deck-new");
  if (deckNewBtn) deckNewBtn.addEventListener("click", createNewDeckDraft);
  const decksBackBtn = document.getElementById("btn-decks-back");
  if (decksBackBtn) {
    decksBackBtn.addEventListener("click", () => {
      if (!confirmDiscardDeckChanges()) return;
      closeMiniGameView();
      setDeckDirty(false);
      if (deckReturnScreen === "screen-lobby" && roomCode) {
        showScreen("screen-lobby");
        maybePushDecksToRoom(lastLobbyState);
        socket.emit("request_state", { code: roomCode });
      } else {
        showScreen("screen-home");
      }
    });
  }
  const miniGameDeckSelect = document.getElementById("mini-game-deck");
  if (miniGameDeckSelect) {
    miniGameDeckSelect.addEventListener("change", () => {
      miniGameDeckId = miniGameDeckSelect.value || null;
      renderMiniGameDeckSelect();
    });
  }
  [["btn-game-names", "names"], ["btn-game-reverse", "reverse"],
    ["btn-game-duel", "duel"]].forEach(([id, kind]) => {
    const btn = document.getElementById(id);
    if (btn) btn.addEventListener("click", () => startMiniGame(kind));
  });
  const gameBackBtn = document.getElementById("btn-game-back");
  if (gameBackBtn) {
    gameBackBtn.addEventListener("click", () => {
      closeMiniGameView();
      renderMiniGameDeckSelect();
    });
  }
  const gameRetryBtn = document.getElementById("btn-game-retry");
  if (gameRetryBtn) {
    gameRetryBtn.addEventListener("click", () => {
      if (miniGame) startMiniGame(miniGame.kind);
    });
  }
  const gameResultBackBtn = document.getElementById("btn-game-result-back");
  if (gameResultBackBtn) {
    gameResultBackBtn.addEventListener("click", () => {
      closeMiniGameView();
      renderMiniGameDeckSelect();
    });
  }
  window.addEventListener("beforeunload", event => {
    if (!deckEditor.dirty) return;
    event.preventDefault();
    event.returnValue = "";
  });

  // ------------------------------------------------------------------
  // Écran de jeu
  // ------------------------------------------------------------------
  function nameOf(state, seat) {
    if (seat === null || seat === undefined) return "";
    const n = state.seats_names[String(seat)];
    return n || ("Joueur " + (seat + 1));
  }

  function escapeHtml(s) {
    return String(s).replace(/[&<>"']/g, c => ({
      "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
    }[c]));
  }

  function teamText(team, text) {
    const span = document.createElement("span");
    span.className = team === 0 ? "team-a" : "team-b";
    span.textContent = text;
    return span;
  }

  function customCardEntry(card, deck) {
    if (!deck || !card || !deck.cards || typeof deck.cards !== "object") return null;
    const entry = deck.cards[card.id];
    if (!entry || typeof entry !== "object") return null;
    const name = typeof entry.name === "string" ? entry.name : "";
    const image = typeof entry.image === "string" ? entry.image : "";
    if (!name.trim() && !image) return null;
    return { name, image };
  }

  function hashFaceString(str) {
    let hash = 5381;
    for (let i = 0; i < str.length; i++) {
      hash = ((hash << 5) + hash + str.charCodeAt(i)) | 0;
    }
    return (hash >>> 0).toString(36) + ":" + str.length;
  }

  function cardFaceKey(card, deck, showHints) {
    const entry = customCardEntry(card, deck);
    if (!entry) return "normal";
    return (entry.image ? hashFaceString(entry.image) : "") + "|" + entry.name +
      (showHints ? "|hint" : "|plain");
  }

  // Une carte personnalisée remplace le rang et la couleur par un nom et
  // éventuellement une image, toujours dans les mêmes emplacements fixes.
  // L'aide du salon ajoute la couleur et la valeur d'origine dans le coin
  // supérieur gauche, au-dessus de l'image.
  function applyCardFace(el, card, deck, showHints) {
    const entry = customCardEntry(card, deck);
    const hints = !!(entry && showHints);
    el.classList.toggle("custom-face", !!entry);
    el.classList.toggle("has-custom-image", !!(entry && entry.image));
    el.classList.toggle("custom-hints", hints);
    const key = cardFaceKey(card, deck, hints);
    if (el.dataset.faceKey === key) return;
    el.dataset.faceKey = key;
    el.replaceChildren();
    if (!entry) {
      const rank = document.createElement("div");
      rank.className = "pc-rank";
      rank.textContent = card.rank;
      const suit = document.createElement("div");
      suit.className = "pc-suit";
      suit.textContent = card.symbol;
      el.append(rank, suit);
      return;
    }
    const face = document.createElement("div");
    face.className = "pc-custom-face";
    const imgBox = document.createElement("div");
    imgBox.className = "pc-custom-img-box";
    if (entry.image) {
      const img = document.createElement("img");
      img.className = "pc-custom-img";
      img.src = entry.image;
      img.alt = "";
      img.draggable = false;
      imgBox.appendChild(img);
    }
    const nameEl = document.createElement("div");
    nameEl.className = "pc-custom-name";
    const nameText = document.createElement("span");
    nameText.className = "pc-custom-name-text";
    nameText.textContent = entry.name;
    nameEl.appendChild(nameText);
    face.append(imgBox, nameEl);
    if (hints) {
      const hintText = card.rank + card.symbol;
      const hint = document.createElement("span");
      hint.className = "pc-custom-hint";
      hint.textContent = hintText;
      face.append(hint);
    }
    el.appendChild(face);
  }

  function cardEl(card, extraClasses, deckOverride) {
    const div = document.createElement("div");
    div.className = "playing-card " + card.color + (extraClasses ? " " + extraClasses : "");
    const hasDeckOverride = deckOverride !== undefined;
    const deck = hasDeckOverride ? deckOverride : activeDeck;
    applyCardFace(div, card, deck, hasDeckOverride ? false : activeDeckHints);
    return div;
  }

  function gameDeckForState(state) {
    if (!state || !state.training_mode || !state.training_deck_id) return null;
    return roomDecks.find(deck => deck && deck.id === state.training_deck_id) || null;
  }

  function cardDisplayLabel(card, fallback) {
    const entry = customCardEntry(card, activeDeck);
    return entry && entry.name ? entry.name : fallback;
  }

  function claimVisible(state) {
    return !!(state && state.claim && dismissedClaimDonneNumber !== state.donne_number &&
      (!state.board_present || state.your_seat === "board" || state.your_seat === "spectator"));
  }

  function renderClaim(state) {
    const visible = claimVisible(state);
    document.querySelector(".table-felt").classList.toggle("claim-visible", visible);
    document.getElementById("claim-notice").classList.toggle("hidden", !visible);
    if (!visible) return;
    const claim = state.claim;
    document.getElementById("claim-title").textContent = nameOf(state, claim.seat) + " table !";
    const count = claim.remaining_tricks;
    const reason = claim.reason === "trumps"
      ? "Il ne lui reste que des atouts, et personne d’autre n’en a."
      : ["SANS_ATOUT", "TOUT_ATOUT"].includes(state.contract?.suit)
        ? "Toutes ses cartes sont maîtresses dans leur couleur ; aucune coupe n’est possible."
        : "Il n’y a plus d’atouts et toutes ses cartes sont maîtresses.";
    document.getElementById("claim-detail").textContent =
      reason + (count === 1 ? " Le dernier pli est" : " Les " + count + " derniers plis sont") +
      " pour l’équipe " + (claim.seat % 2 === 0 ? "A" : "B") + ".";
    document.getElementById("last-trick-popup").classList.add("hidden");
  }

  document.getElementById("btn-claim-scores").addEventListener("click", event => {
    event.stopPropagation();
    if (!lastRenderedState) return;
    dismissedClaimDonneNumber = lastRenderedState.donne_number;
    renderGame(lastRenderedState);
  });

  // Compteur de spectateurs : les joueurs voient qu'on les observe, le
  // visiteur voit qu'il est bien en train de regarder. Placé sous le plateau,
  // ou en haut du panneau téléphone en mode manette.
  function renderSpectatorBadge(state, controllerMode) {
    const badge = document.getElementById("spectator-badge");
    const count = state.spectator_count || 0;
    const text = state.your_seat === "spectator"
      ? "👁 Tu regardes la partie"
      : (count ? "👁 " + count + " spectateur" + (count > 1 ? "s" : "") : "");
    badge.classList.toggle("hidden", !text);
    badge.textContent = text;
    // Le panneau téléphone vide son contenu à chaque diffusion : on replace
    // le badge dans le conteneur réellement affiché.
    const host = controllerMode ? document.getElementById("phone-panel")
      : document.querySelector("#board-panel .info-strip");
    if (host && badge.parentElement !== host) {
      if (controllerMode) host.prepend(badge);
      else host.appendChild(badge);
    }
  }

  function renderGame(state) {
    lastRenderedState = state;
    activeDeck = gameDeckForState(state);
    activeDeckHints = !!(activeDeck && state.training_deck_hints);
    // Quand la donne suivante demarre (tous les sieges prets), fermer toute
    // vue de consultation des mains/plis encore ouverte pour laisser la place
    // a la nouvelle donne.
    if (state.phase !== "donne_end") {
      closeHandReview();
    }
    // Décalage d'horloge : les échéances sont des instants serveur.
    if (typeof state.server_time === "number") {
      clockOffset = state.server_time - Date.now() / 1000;
    }
    // Un spectateur n'a pas de siège : ne jamais le mémoriser comme tel.
    if (Number.isInteger(state.your_seat)) {
      mySeatChosen = state.your_seat;
    } else if (state.your_seat === "board") {
      mySeatChosen = "board";
    }
    const turnKey = trainingTurnKey(state);
    if (turnKey !== trainingHintKey) {
      trainingHintKey = turnKey;
      trainingHintRevealed = false;
    }

    document.getElementById("game-code").textContent = roomCode;
    document.getElementById("score-a").textContent = state.cumulative_scores["0"];
    document.getElementById("score-b").textContent = state.cumulative_scores["1"];
    document.getElementById("target-display").textContent = state.target_score;

    const isBoard = state.your_seat === "board";
    const isSpectator = state.your_seat === "spectator";
    // Mode manette : un siège "plateau" est pris (tablette au centre) et je
    // suis un joueur sur téléphone -> pas de plateau, juste statut + enchère + main.
    // Un spectateur regarde toujours le plateau, même s'il est pris.
    const controllerMode = !isBoard && !isSpectator && !!state.board_present;
    const boardPanel = document.getElementById("board-panel");
    const phonePanel = document.getElementById("phone-panel");
    const felt = boardPanel.querySelector(".table-felt");
    const bidControls = document.getElementById("bid-controls");
    const handCards = document.getElementById("hand-cards");
    if (controllerMode) {
      boardPanel.classList.add("hidden");
      phonePanel.classList.remove("hidden");
      document.getElementById("phone-bid-slot").appendChild(bidControls);
      document.getElementById("phone-hand-slot").appendChild(handCards);
    } else {
      phonePanel.classList.add("hidden");
      boardPanel.classList.remove("hidden");
      document.getElementById("screen-game").appendChild(bidControls);
      felt.appendChild(handCards);
    }
    renderSpectatorBadge(state, controllerMode);

    renderBoardPanel(state);
    if (isSpectator) {
      // Jamais de main ni de enchère pour un spectateur, même après un
      // passage par un siège de joueur.
      bidControls.classList.add("hidden");
      bidControls.innerHTML = "";
      handCards.replaceChildren();
    } else if (!isBoard) {
      renderHandPanel(state);
    }
    renderTrainingControls(state);

    renderClaim(state);
    renderDonneRecap(state);
    renderTrainingQuiz(state);
    renderRedeal(state, controllerMode);
  }

  function clearRedealAnimation(resetKey = true) {
    clearTimeout(redealAnimation.timer);
    if (redealAnimation.layer) redealAnimation.layer.remove();
    redealAnimation.layer = null;
    redealAnimation.timer = null;
    if (resetKey) redealAnimation.key = null;
    document.getElementById("screen-game").classList.remove("redeal-collecting", "redeal-dealing");
  }

  function renderRedeal(state, controllerMode) {
    const collecting = state.phase === "donne_annulee";
    if (!collecting && state.phase !== "dealing") {
      clearRedealAnimation();
      return;
    }
    const key = state.donne_number + ":" + state.phase;
    if (redealAnimation.key === key) return; // Diffusions identiques et reconnexions.
    clearRedealAnimation();
    redealAnimation.key = key;

    const game = document.getElementById("screen-game");
    const felt = document.querySelector(".table-felt");
    const area = (controllerMode ? document.getElementById("phone-panel") : felt).getBoundingClientRect();
    const center = { x: area.left + area.width / 2, y: area.top + area.height / 2 };
    const width = Math.max(28, Math.min(48, area.width * .10));
    const height = width * 1.44;
    const layer = document.createElement("div");
    layer.className = "redeal-layer";
    const notice = document.createElement("div");
    notice.className = "redeal-notice";
    notice.setAttribute("role", "status");
    notice.textContent = collecting ? "Tous les joueurs ont passé." : "Nouvelle distribution…";
    notice.style.left = center.x + "px";
    notice.style.top = center.y - height + "px";
    layer.appendChild(notice);

    const reducedMotion = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    if (!reducedMotion) {
      // Aucune main adverse n'est révélée : uniquement des dos de cartes.
      const seats = controllerMode ? [state.your_seat] : [0, 1, 2, 3];
      const viewer = Number.isInteger(state.your_seat) ? state.your_seat : 0;
      const ownCards = Array.from(document.getElementById("hand-cards").children);
      seats.forEach(seat => {
        const marker = document.getElementById("seat-marker-" + seat).getBoundingClientRect();
        const position = (seat - viewer + 4) % 4;
        const fallback = [
          { x: center.x, y: area.bottom - height },
          { x: area.right - width, y: center.y },
          { x: center.x, y: area.top + height },
          { x: area.left + width, y: center.y },
        ][position];
        const count = (state.hand_counts || {})[String(seat)] || 0;
        for (let i = 0; i < count; i++) {
          const own = seat === state.your_seat && ownCards[i]
            ? ownCards[i].getBoundingClientRect() : null;
          const hand = own && own.width ? { x: own.left + own.width / 2, y: own.top + own.height / 2 }
            : marker.width ? {
              x: (marker.left + marker.width / 2) * .8 + center.x * .2 + (i - (count - 1) / 2) * 4,
              y: (marker.top + marker.height / 2) * .8 + center.y * .2,
            } : fallback;
          const deck = { x: center.x + (i % 4) * 1.5, y: center.y + (i % 4) * 1.5 };
          const from = collecting ? hand : deck;
          const to = collecting ? deck : hand;
          const card = document.createElement("div");
          card.className = "redeal-card";
          card.setAttribute("aria-hidden", "true");
          card.style.width = width + "px";
          card.style.height = height + "px";
          card.style.setProperty("--from-x", from.x - width / 2 + "px");
          card.style.setProperty("--from-y", from.y - height / 2 + "px");
          card.style.setProperty("--to-x", to.x - width / 2 + "px");
          card.style.setProperty("--to-y", to.y - height / 2 + "px");
          card.style.setProperty("--deal-delay", (collecting ? i * 24 : (i * 4 + seat) * 22) + "ms");
          card.style.setProperty("--deal-duration", collecting ? "850ms" : "420ms");
          layer.appendChild(card);
        }
      });
    }
    game.classList.add(collecting ? "redeal-collecting" : "redeal-dealing");
    game.appendChild(layer);
    redealAnimation.layer = layer;
    // Inférieur aux 1,4 s de REDEAL_STAGE_PAUSE ; ne pas bloquer les prochains tours.
    redealAnimation.timer = setTimeout(() => clearRedealAnimation(false), 1200);
  }

  function renderBoardPanel(state) {
    lastRenderedState = state;
    // Les identifiants restent ceux du jeu ; seule la position visuelle tourne.
    // Le plateau partagé conserve la vue de référence du siège 0.
    const viewer = Number.isInteger(state.your_seat) ? state.your_seat : 0;

    for (let seat = 0; seat < 4; seat++) {
      const marker = document.getElementById("seat-marker-" + seat);
      const position = String((seat - viewer + 4) % 4);
      marker.dataset.position = position;
      marker.dataset.team = String(seat % 2);
      document.getElementById("trick-slot-" + seat).dataset.position = position;
      const name = nameOf(state, seat) + (state.your_seat === seat ? " (toi)" : "");

      let nameHtml = escapeHtml(name);
      if (state.contract && state.contract.player === seat) {
        const c = state.contract;
        const color = (c.suit === "COEUR" || c.suit === "CARREAU") ? "#e0576a" : "#f7f1e3";
        let tag = (c.is_capot ? "Capot" : c.points) + " " + c.symbol;
        if (c.coinche_state === "COINCHE") tag += " (coinché)";
        if (c.coinche_state === "SURCOINCHE") tag += " (surcoinché)";
        nameHtml += ' <span class="contract-tag" style="color:' + color + '">' + escapeHtml(tag) + "</span>";
      }

      let nameEl = marker.querySelector(".sm-name");
      if (!nameEl) {
        nameEl = document.createElement("div");
        nameEl.className = "sm-name";
        marker.prepend(nameEl);
      }
      nameEl.innerHTML = nameHtml;
      // Les profils explicites du serveur concernent les bots, jamais les humains.
      const profile = state.bot_profiles && state.bot_profiles[String(seat)];
      let avatar = marker.querySelector(".seat-avatar");
      if (!profile || !profile.avatar) {
        if (avatar) avatar.remove();
      } else if (!avatar || avatar.dataset.avatar !== profile.avatar) {
        if (avatar) avatar.remove();
        avatar = botAvatar(profile.avatar, nameOf(state, seat), "seat-avatar");
        marker.insertBefore(avatar, nameEl);
      }
      marker.classList.toggle("has-bot-avatar", !!(profile && profile.avatar));
      // Laisser la bulle attachée : seules les nouvelles annonces la rejouent.
      marker.querySelectorAll(".claimed-hand").forEach(row => row.remove());

      // Spectateur : reprendre un siège de bot, uniquement entre deux donnes.
      // Le bouton n'est recréé que si l'état a changé, pour ne pas le retirer
      // à chaque diffusion identique.
      const isSpectator = state.your_seat === "spectator";
      const pendingName = (state.pending_takeovers || {})[String(seat)];
      const takeKey = (isSpectator && state.phase === "donne_end" && profile && !pendingName)
        ? "take" : (pendingName ? "pending" : "");
      const existingTake = marker.querySelector(".takeover-slot");
      if (!existingTake || existingTake.dataset.key !== takeKey) {
        if (existingTake) existingTake.remove();
        marker.classList.toggle("takeover-ready", takeKey === "take");
        if (takeKey === "take") {
          const btn = document.createElement("button");
          btn.type = "button";
          btn.className = "takeover-slot takeover-btn";
          btn.dataset.key = "take";
          btn.textContent = "Prendre ce siège";
          btn.title = "Tu prendras la place de ce bot à la donne suivante.";
          btn.onclick = event => {
            event.stopPropagation();
            socket.emit("request_takeover", {
              code: roomCode,
              seat,
              user_id: currentUserId(),
            });
          };
          marker.appendChild(btn);
        } else if (takeKey === "pending") {
          const note = document.createElement("div");
          note.className = "takeover-slot takeover-pending";
          note.dataset.key = "pending";
          note.textContent = "⏳ " + pendingName + " jouera dès la prochaine donne";
          marker.appendChild(note);
        }
      }
      // Temps total restant : uniquement pour un siège tenu par un humain.
      const seatClock = state.clocks && state.clocks[String(seat)];
      let clockEl = marker.querySelector(".seat-clock");
      if (seatClock === undefined || seatClock === null) {
        if (clockEl) clockEl.remove();
      } else {
        if (!clockEl) {
          clockEl = document.createElement("div");
          clockEl.className = "seat-clock";
          marker.appendChild(clockEl);
        }
        clockEl.textContent = "⏳ " + formatClock(seatClock);
        clockEl.title = "Temps total restant pour " + nameOf(state, seat);
      }
      marker.classList.toggle("active-turn", state.waiting_seat === seat);
      marker.classList.toggle("dealer", state.dealer === seat);
      marker.classList.toggle("claim-winner", claimVisible(state) && state.claim.seat === seat);
      if (claimVisible(state)) {
        const row = document.createElement("div");
        row.className = "claimed-hand";
        row.setAttribute("aria-label", "Cartes restantes de " + nameOf(state, seat));
        (state.claim.hands[String(seat)] || []).forEach(card => row.appendChild(cardEl(card, "small")));
        marker.appendChild(row);
      }
    }

    renderTrickPile(state);
    renderPlayedCards(state);
    handleBidBubbles(state);
    handleBeloteBubbles(state);

    const tricksInfo = document.getElementById("tricks-info");
    let turnTxt = "";
    if (state.your_turn) {
      turnTxt = state.waiting_kind === "bid" ? " · À toi d'enchérir !" : " · À toi de jouer !";
    } else if (state.waiting_seat !== null && state.waiting_seat !== undefined) {
      turnTxt = " · Tour de " + nameOf(state, state.waiting_seat);
    }
    tricksInfo.replaceChildren(
      "Donne n°" + (state.donne_number || 1) + " · Plis — ",
      teamText(0, "Équipe A " + state.tricks_won_this_donne["0"]),
      " · ", teamText(1, "Équipe B " + state.tricks_won_this_donne["1"]),
      ["0", "1"].map(team => {
        const bonus = state.belote_points?.[team] ?? (String(state.belote_team) === team ? 20 : 0);
        return bonus ? " · Belote Équipe " + (team === "0" ? "A" : "B") + " (+" + bonus + ")" : "";
      }).join("") +
      turnTxt);
    // Décompte du coup en cours : seulement si un humain est réellement chronométré.
    if (state.turn_deadline) {
      const span = document.createElement("span");
      span.id = "turn-clock";
      span.className = "turn-clock";
      tricksInfo.appendChild(span);
      updateTurnClock(span, state);
    }
    updateTricksWaitingStatus(state);
  }

  function updateTricksWaitingStatus(state) {
    const info = document.getElementById("tricks-info");
    if (!info) return;
    const existing = document.getElementById("recap-waiting-status");
    const text = state && dismissedDonneNumber === state.donne_number
      ? recapWaitingText(state) : "";
    if (!text) {
      if (existing) existing.remove();
      return;
    }
    const span = existing || document.createElement("span");
    span.id = "recap-waiting-status";
    span.className = "recap-waiting-status";
    span.setAttribute("role", "status");
    span.textContent = " · " + text;
    if (!existing) info.appendChild(span);
  }

  // Horloges affichées : recalculées en continu à partir de l'échéance serveur,
  // sans nouvelle diffusion et sans dépendre de l'horloge de l'appareil.
  function serverNow() {
    return Date.now() / 1000 + clockOffset;
  }

  function updateTurnClock(span, state) {
    const left = Math.max(0, Math.ceil(state.turn_deadline - serverNow()));
    span.textContent = " · ⏱ " + left + " s";
    span.classList.toggle("urgent", left <= 5);
  }

  function refreshClocks() {
    const state = lastRenderedState;
    if (!state) return;
    if (state.turn_deadline) {
      const span = document.getElementById("turn-clock");
      if (span) updateTurnClock(span, state);
    }
    if (!state.clocks) return;
    SEAT_KEYS.forEach(seat => {
      if (!Number.isInteger(seat)) return;
      const left = state.clocks[String(seat)];
      const el = document.querySelector("#seat-marker-" + seat + " .seat-clock");
      if (el && left !== undefined && left !== null) el.textContent = "⏳ " + formatClock(left);
    });
  }

  setInterval(refreshClocks, 250);

  // ------------------------------------------------------------------
  // Pli ramassé : pile cliquable en haut à droite (dernier pli uniquement)
  // ------------------------------------------------------------------
  function trickCollectionDelay(state) {
    const lastTrick = state.tricks_won_this_donne["0"] + state.tricks_won_this_donne["1"] === 8;
    // Synchronisé avec LAST_TRICK_EXTRA_PAUSE côté serveur : une seconde de plus.
    return 350 + (lastTrick ? 1000 : 0);
  }

  function renderPlayedCards(state) {
    const current = state.current_trick || [];
    const plays = claimVisible(state) ? [] : (current.length ? current : state.completed_trick || []);
    const collecting = !current.length && plays.length === 4;
    const winner = state.last_completed_trick_winner_seat;
    const key = state.donne_number + ":" + plays.map(p => p.seat + ":" + p.card.id).join(",");
    const deckKey = deckRenderVersion + ":" + (activeDeck ? activeDeck.id : "") +
      ":" + (activeDeckHints ? "hints" : "plain");
    const cards = [];

    for (let seat = 0; seat < 4; seat++) {
      const slot = document.getElementById("trick-slot-" + seat);
      const play = plays.find(p => p.seat === seat);
      const cardKey = play ? state.donne_number + ":" + play.card.id + ":" + deckKey : null;
      let card = slot.firstElementChild;
      // Ne pas recréer le pli ni relancer sa pause sur une diffusion identique.
      if (!play || !card || card.dataset.playedKey !== cardKey) {
        slot.innerHTML = "";
        card = play ? cardEl(play.card, "small") : null;
        if (card) {
          card.dataset.playedKey = cardKey;
          slot.appendChild(card);
        }
      }
      slot.classList.toggle("collecting", collecting);
      if (card) cards.push(card);
    }

    if (!collecting || !Number.isInteger(winner) || cards.every(card => card.dataset.collectionKey === key)) return;
    const pile = document.querySelector("#trick-pile-" + (winner % 2 === 0 ? "a" : "b") + " .trick-pile-card");
    const target = pile.getBoundingClientRect();
    const rects = cards.map(card => card.getBoundingClientRect());
    const centerX = rects.reduce((sum, r) => sum + r.left + r.width / 2, 0) / cards.length;
    const centerY = rects.reduce((sum, r) => sum + r.top + r.height / 2, 0) / cards.length;
    cards.forEach((card, index) => {
      const rect = rects[index];
      const x = rect.left + rect.width / 2;
      const y = rect.top + rect.height / 2;
      const stackOffset = (index - 1.5) * 2;
      card.style.setProperty("--gather-x", (centerX + stackOffset - x) + "px");
      card.style.setProperty("--gather-y", (centerY + stackOffset - y) + "px");
      card.style.setProperty("--collect-x", (target.left + target.width / 2 - x) + "px");
      card.style.setProperty("--collect-y", (target.top + target.height / 2 - y) + "px");
      card.style.setProperty("--collect-delay", trickCollectionDelay(state) + "ms");
      card.dataset.collectionKey = key;
      card.classList.add("trick-flying");
    });
  }

  function renderTrickPile(state) {
    const piles = [document.getElementById("trick-pile-a"), document.getElementById("trick-pile-b")];
    const popup = document.getElementById("last-trick-popup");
    const hasLastTrick = state.last_completed_trick && state.last_completed_trick.length;
    const winnerSeat = state.last_completed_trick_winner_seat;
    const winnerTeam = winnerSeat === null || winnerSeat === undefined ? null : winnerSeat % 2;

    piles.forEach((pile, team) => {
      const count = state.tricks_won_this_donne[String(team)] || 0;
      pile.classList.toggle("clickable", hasLastTrick && winnerTeam === team);
      pile.classList.toggle("pile-winner", hasLastTrick && winnerTeam === team);
      pile.querySelector(".trick-pile-count").textContent = count + (count === 1 ? " pli" : " plis");
    });

    if (!hasLastTrick) {
      popup.classList.add("hidden");
    }

    const animationKey = state.donne_number + ":" + (state.tricks_won_this_donne["0"] || 0) + ":" + (state.tricks_won_this_donne["1"] || 0);
    if (hasLastTrick && animationKey !== lastTrickAnimationKey) {
      lastTrickAnimationKey = animationKey;
      const pile = piles[winnerTeam];
      pile.style.setProperty("--pile-arrival-delay", trickCollectionDelay(state) + 1000 + "ms");
      pile.classList.remove("pile-arrival");
      void pile.offsetWidth;
      pile.classList.add("pile-arrival");
    }

    if (!popup.classList.contains("hidden")) {
      renderLastTrickPopup(state);
    }
  }

  function renderLastTrickPopup(state) {
    const content = document.getElementById("last-trick-popup-content");
    content.innerHTML = "";
    if (!state.last_completed_trick || !state.last_completed_trick.length) return;

    const title = document.createElement("div");
    title.className = "last-trick-title";
    title.textContent = "Dernier pli · Équipe " + (state.last_completed_trick_winner_seat % 2 === 0 ? "A" : "B");
    content.appendChild(title);

    const row = document.createElement("div");
    row.className = "last-trick-row";
    state.last_completed_trick.forEach(p => {
      const slot = document.createElement("div");
      slot.className = "card-slot";
      slot.appendChild(cardEl(p.card, "small"));
      const label = document.createElement("div");
      label.textContent = nameOf(state, p.seat) +
        (state.last_completed_trick_winner_seat === p.seat ? " 🏆" : "");
      slot.appendChild(label);
      row.appendChild(slot);
    });
    content.appendChild(row);
  }

  ["trick-pile-a", "trick-pile-b"].forEach(id => document.getElementById(id).addEventListener("click", event => {
    if (!event.currentTarget.classList.contains("clickable")) return;
    const popup = document.getElementById("last-trick-popup");
    const willShow = popup.classList.contains("hidden");
    if (willShow && lastRenderedState) {
      renderLastTrickPopup(lastRenderedState);
      popup.classList.remove("hidden");
    } else {
      popup.classList.add("hidden");
    }
  }));

  // ------------------------------------------------------------------
  // Bulles d'annonce pendant les enchères ("90 ♦", "Coinché"...)
  // ------------------------------------------------------------------
  function handleBidBubbles(state) {
    if (state.donne_number !== bidBubbleState.donne) {
      bidBubbleState.donne = state.donne_number;
      bidBubbleState.count = 0;
      bidBubbleState.clearedForPhase = false;
      document.querySelectorAll(".speech-bubble").forEach(b => b.remove());
    }

    if (state.phase !== "bidding") {
      // La phase d'enchères est terminée : les bulles laissent place à
      // l'étiquette de contrat affichée à côté du nom du preneur.
      if (!bidBubbleState.clearedForPhase) {
        document.querySelectorAll(".speech-bubble").forEach(b => b.remove());
        bidBubbleState.clearedForPhase = true;
      }
      return;
    }

    // La redistribution a pu passer ici avant les enchères : réarmer leur nettoyage.
    bidBubbleState.clearedForPhase = false;
    const hist = state.bidding_history || [];
    if (hist.length > bidBubbleState.count) {
      hist.slice(bidBubbleState.count).forEach(h => showBidBubble(h.seat, h));
      bidBubbleState.count = hist.length;
    }
  }

  function resetBeloteBubbles(donne = null) {
    beloteBubbleState.timers.forEach(timer => clearTimeout(timer));
    beloteBubbleState.donne = donne;
    beloteBubbleState.count = 0;
    beloteBubbleState.timers.clear();
    document.querySelectorAll(".belote-bubble").forEach(bubble => bubble.remove());
  }

  function handleBeloteBubbles(state) {
    if (beloteBubbleState.donne !== state.donne_number) resetBeloteBubbles(state.donne_number);
    const announcements = state.belote_announcements || [];
    if (announcements.length <= beloteBubbleState.count) return;
    const fresh = announcements.slice(beloteBubbleState.count);
    beloteBubbleState.count = announcements.length;
    if (state.phase !== "trick") return;
    const plays = (state.current_trick && state.current_trick.length
      ? state.current_trick : state.completed_trick) || [];
    // À la reconnexion, ne pas rejouer une annonce dont la carte a déjà été ramassée.
    fresh.forEach(entry => {
      if (!plays.some(play => play.seat === entry.seat && play.card.id === entry.card_id)) return;
      clearTimeout(beloteBubbleState.timers.get(entry.seat));
      const label = state.contract?.suit === "TOUT_ATOUT"
        ? entry.label + " " + ({ PIQUE: "♠", COEUR: "♥", CARREAU: "♦", TREFLE: "♣" }[entry.suit] || "")
        : entry.label;
      showBidBubble(entry.seat, { type: "BELOTE", label });
      const bubble = document.querySelector("#seat-marker-" + entry.seat + " .speech-bubble");
      bubble.classList.add("belote-bubble");
      bubble.setAttribute("role", "status");
      beloteBubbleState.timers.set(entry.seat, setTimeout(() => bubble.remove(), 3200));
    });
  }

  function showBidBubble(seat, entry) {
    const marker = document.getElementById("seat-marker-" + seat);
    if (!marker) return;

    let bubble = marker.querySelector(".speech-bubble");
    if (!bubble) {
      bubble = document.createElement("div");
      bubble.className = "speech-bubble";
      marker.appendChild(bubble);
    }
    bubble.textContent = entry.label;
    // Comme sur les cartes : rouge pour cœur/carreau, noir pour pique/trèfle.
    if (entry.type === "ENCHERE" && entry.suit) {
      bubble.style.color = (entry.suit === "COEUR" || entry.suit === "CARREAU") ? "#b3273a" : "#1a1a1a";
    } else {
      bubble.style.color = "";
    }
    bubble.classList.remove("fade-out");
    bubble.classList.add("visible");
    // Une nouvelle annonce, même identique (« Passe »), doit se voir.
    bubble.classList.remove("announcement-replay");
    void bubble.offsetWidth;
    bubble.classList.add("announcement-replay");
  }

  function animateHandReorder(previous, cards, handWrap) {
    const ids = new Set(cards.map(card => card.id));
    const oldOrder = Array.from(previous.keys()).filter(id => ids.has(id));
    const newOrder = cards.map(card => card.id).filter(id => previous.has(id));
    if (oldOrder.join(",") === newOrder.join(",") ||
        (window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches)) return;

    // Les mêmes éléments DOM passent de leur ancienne position à la nouvelle.
    // Capturer la position visuelle permet aussi de repartir d'une animation en cours.
    Array.from(handWrap.children).forEach(el => {
      const old = previous.get(el.dataset.cardId);
      if (!old || !old.rect.width || typeof el.animate !== "function") return;
      el.getAnimations().forEach(animation => animation.cancel());
      const rect = el.getBoundingClientRect();
      const dx = old.rect.left - rect.left;
      const dy = old.rect.top - rect.top;
      if (Math.abs(dx) + Math.abs(dy) < 0.5) return;
      const computed = getComputedStyle(el).transform;
      const base = computed === "none" ? "" : computed;
      el.animate([
        { transform: "translate(" + dx + "px," + dy + "px) " + base },
        { transform: base || "none" },
      ], { duration: 420, easing: "cubic-bezier(.22,.61,.36,1)" });
    });
  }

  // ------------------------------------------------------------------
  // Mode entraînement : indice double-dummy privé, affiché au clic
  // ------------------------------------------------------------------
  function trainingTurnKey(state) {
    if (!state || !state.training_mode || !Number.isInteger(state.your_seat)) return null;
    if (!state.your_turn || state.waiting_kind !== "card") return null;
    const trick = (state.current_trick || [])
      .map(play => play.seat + ":" + play.card.id).join(",");
    const contract = state.contract
      ? state.contract.player + ":" + state.contract.points + ":" + state.contract.suit : "";
    const tricks = state.tricks_won_this_donne || {};
    return [
      state.game_id, state.donne_number, state.your_seat, contract,
      state.waiting_seat, trick, tricks["0"], tricks["1"],
      (state.hand_counts || {})[String(state.your_seat)],
    ].join("|");
  }

  function trainingBestCardIds(state) {
    if (!trainingHintRevealed) return null;
    const hint = state && state.training_hint;
    if (!hint || hint.status !== "ready" || !Array.isArray(hint.cards)) return null;
    return new Set(hint.cards);
  }

  function refreshTrainingHighlight() {
    const best = trainingBestCardIds(lastRenderedState);
    document.querySelectorAll("#hand-cards .playing-card").forEach(el => {
      el.classList.toggle("best-hint", !!best && best.has(el.dataset.cardId));
    });
  }

  function ensureTrainingHintButton() {
    if (trainingHintButton) return trainingHintButton;
    const btn = document.createElement("button");
    btn.id = "training-hint-btn";
    btn.type = "button";
    btn.className = "training-hint-btn";
    btn.textContent = "?";
    btn.title = "Afficher la meilleure carte (mode entraînement)";
    btn.setAttribute("aria-label", "Afficher la meilleure carte à jouer");
    btn.setAttribute("aria-pressed", "false");
    btn.addEventListener("click", event => {
      event.preventDefault();
      event.stopPropagation();
      toggleTrainingHint();
    });
    trainingHintButton = btn;
    return btn;
  }

  function toggleTrainingHint() {
    const state = lastRenderedState;
    if (!state || !state.training_mode) return;
    if (!(state.your_turn && state.waiting_kind === "card")) return;
    const hint = state.training_hint;
    if (hint && hint.status === "unavailable") {
      showToast("Indice indisponible pour cette position.");
      return;
    }
    trainingHintRevealed = !trainingHintRevealed;
    refreshTrainingHighlight();
    renderTrainingControls(state);
  }

  function renderTrainingControls(state) {
    const badge = document.getElementById("training-badge");
    if (badge) badge.classList.toggle("hidden", !state.training_mode);
    const seated = state.training_mode && Number.isInteger(state.your_seat);
    if (!seated) {
      trainingHintRevealed = false;
      if (trainingHintButton && trainingHintButton.parentElement) {
        trainingHintButton.parentElement.classList.remove("has-training-hint");
        trainingHintButton.parentElement.removeChild(trainingHintButton);
      }
      return;
    }
    const btn = ensureTrainingHintButton();
    const controllerMode = !!state.board_present;
    const host = controllerMode
      ? document.getElementById("phone-training-slot")
      : document.getElementById("seat-marker-" + state.your_seat);
    if (host && btn.parentElement !== host) {
      if (btn.parentElement) btn.parentElement.classList.remove("has-training-hint");
      host.appendChild(btn);
    }
    if (host && host.classList.contains("seat-marker")) {
      host.classList.add("has-training-hint");
    }
    const active = !!(state.your_turn && state.waiting_kind === "card");
    const hint = state.training_hint || null;
    const status = hint && hint.status;
    const revealed = active && trainingHintRevealed;
    btn.disabled = !active;
    btn.classList.toggle("is-revealed", revealed);
    btn.classList.toggle("is-pending", revealed && status === "pending");
    btn.setAttribute("aria-pressed", String(revealed));
    if (!active) {
      btn.title = "Indice de meilleure carte — disponible à ton tour de jouer";
      btn.setAttribute("aria-label", "Indice de meilleure carte, disponible à ton tour");
    } else if (status === "unavailable") {
      btn.title = "Indice indisponible pour cette position";
      btn.setAttribute("aria-label", "Indice indisponible");
    } else if (revealed && status === "pending") {
      btn.title = "Calcul de la meilleure carte…";
      btn.setAttribute("aria-label", "Calcul de la meilleure carte en cours");
    } else if (revealed) {
      btn.title = "Masquer la meilleure carte";
      btn.setAttribute("aria-label", "Masquer la meilleure carte");
    } else {
      btn.title = "Afficher la meilleure carte (mode entraînement)";
      btn.setAttribute("aria-label", "Afficher la meilleure carte à jouer");
    }
  }

  function renderHandPanel(state) {
    const phoneStatus = document.getElementById("phone-status");
    if (phoneStatus) {
      const c = state.contract;
      const cTxt = c ? ("Contrat " + (c.is_capot ? "Capot" : c.points) + " " + c.symbol) : "Enchères…";
      let turn = "";
      if (state.your_turn) turn = state.waiting_kind === "bid" ? "À toi d'enchérir !" : "À toi de jouer !";
      else if (state.waiting_seat !== null && state.waiting_seat !== undefined) turn = "Tour de " + nameOf(state, state.waiting_seat);
      phoneStatus.replaceChildren((state.training_mode ? "Entraînement · " : "") + cTxt + " · Plis ",
        teamText(0, "A " + state.tricks_won_this_donne["0"]), " · ",
        teamText(1, "B " + state.tricks_won_this_donne["1"]), (turn ? " · " + turn : ""));
    }
    const bidControls = document.getElementById("bid-controls");
    if (state.your_turn && state.waiting_kind === "bid" && state.legal_bid_actions.length) {
      bidControls.classList.remove("hidden");
      renderBidControls(state);
    } else {
      bidControls.classList.add("hidden");
      bidControls.innerHTML = "";
    }

    const handWrap = document.getElementById("hand-cards");
    const previous = new Map(Array.from(handWrap.children).map(el => [
      el.dataset.cardId, { el, rect: el.getBoundingClientRect() },
    ]));
    const ids = new Set(state.your_hand.map(card => card.id));
    previous.forEach((old, id) => { if (!ids.has(id)) old.el.remove(); });
    const cardMode = state.your_turn && state.waiting_kind === "card";
    const bestCards = trainingBestCardIds(state);
    const n = state.your_hand.length;
    const center = (n - 1) / 2;
    state.your_hand.forEach((card, i) => {
      const legal = cardMode && state.legal_card_ids.includes(card.id);
      const cls = cardMode ? (legal ? "legal" : "disabled") : "";
      const old = previous.get(card.id);
      const el = old ? old.el : cardEl(card, cls);
      el.dataset.cardId = card.id;
      el.className = "playing-card " + card.color + (cls ? " " + cls : "") +
        (bestCards && bestCards.has(card.id) ? " best-hint" : "");
      applyCardFace(el, card, activeDeck, activeDeckHints);
      const off = i - center;
      el.style.setProperty("--r", (off * 7).toFixed(1) + "deg");
      el.style.setProperty("--y", (Math.abs(off) * Math.abs(off) * 2.2).toFixed(1) + "px");
      el.style.zIndex = String(i);
      if (!old) {
        const isPlayable = () => lastRenderedState && lastRenderedState.your_turn &&
          lastRenderedState.waiting_kind === "card" && lastRenderedState.legal_card_ids.includes(card.id);
        let downX = 0, downY = 0, dx = 0, dy = 0, isDown = false, isDrag = false;
        el.addEventListener("pointerdown", e => {
          if (!isPlayable()) return;
          isDown = true; isDrag = false; dx = 0; dy = 0;
          downX = e.clientX; downY = e.clientY;
          try { el.setPointerCapture(e.pointerId); } catch (_) {}
        });
        el.addEventListener("pointermove", e => {
          if (!isDown) return;
          dx = e.clientX - downX; dy = e.clientY - downY;
          if (Math.abs(dx) + Math.abs(dy) > 10) {
            isDrag = true;
            el.classList.add("dragging");
            el.style.transform = "translate(" + dx + "px," + dy + "px) scale(1.08)";
          }
        });
        const resetDrag = () => {
          isDown = false;
          el.classList.remove("dragging");
          el.style.transform = "";
        };
        el.addEventListener("pointerup", e => {
          if (!isDown) return;
          const wasDrag = isDrag;
          const upDy = e.clientY - downY;
          resetDrag();
          if (!isPlayable()) return;
          if (wasDrag) {
            // Glissé vers le plateau (vers le haut) = jouer la carte.
            if (upDy < -60) socket.emit("play_card", { code: roomCode, card_id: card.id });
          } else {
            // Simple tap / clic = jouer la carte.
            socket.emit("play_card", { code: roomCode, card_id: card.id });
          }
        });
        el.addEventListener("pointercancel", resetDrag);
      }
      if (handWrap.children[i] !== el) handWrap.insertBefore(el, handWrap.children[i] || null);
    });
    animateHandReorder(previous, state.your_hand, handWrap);
  }

  function renderBidControls(state) {
    const actions = state.legal_bid_actions;
    const container = document.getElementById("bid-controls");
    container.setAttribute("role", "group");
    container.setAttribute("aria-label", "Choisir une enchère");
    const turnKey = state.donne_number + ":" + state.your_seat + ":" + (state.bidding_history || []).length;
    const key = turnKey + "|" + actions.map(a => a.index + ":" + a.type + ":" + (a.suit || "") + ":" + (a.points == null ? "" : a.points) + ":" + (a.is_capot ? "C" : "")).join("|");
    if (bidFormState.key !== key) {
      bidFormState.key = key;
      bidFormState.points = null;
      bidFormState.isCapot = false;
      const teamSeats = Number.isInteger(state.your_seat)
        ? [state.your_seat, (state.your_seat + 2) % 4] : [];
      const teamBid = (state.bidding_history || []).slice().reverse().find(entry =>
        teamSeats.includes(entry.seat) && entry.type === "ENCHERE" && entry.suit);
      const firstEnchere = (teamBid && actions.find(a =>
        a.type === "ENCHERE" && a.suit === teamBid.suit)) ||
        actions.find(a => a.type === "ENCHERE");
      bidFormState.suit = firstEnchere ? firstEnchere.suit : null;
    }
    container.innerHTML = "";

    const title = document.createElement("h3");
    title.className = "bid-title";
    title.textContent = "Que prends-tu ?";
    container.appendChild(title);

    const passAction = actions.find(a => a.type === "PASSE");
    const coincheAction = actions.find(a => a.type === "COINCHE");
    const surcoincheAction = actions.find(a => a.type === "SURCOINCHE");
    const enchereActions = actions.filter(a => a.type === "ENCHERE");
    const confirmBtn = document.createElement("button");
    confirmBtn.className = "bid-chip bid-confirm-btn";
    confirmBtn.textContent = "Confirmer";
    confirmBtn.disabled = true;

    if (enchereActions.length) {
      const suits = [];
      const seenSuits = {};
      enchereActions.forEach(a => {
        if (!seenSuits[a.suit]) {
          seenSuits[a.suit] = true;
          suits.push({ name: a.suit, symbol: a.symbol });
        }
      });
      if (!suits.find(s => s.name === bidFormState.suit)) bidFormState.suit = suits[0].name;

      const amountsForSuit = () => {
        const allowed = enchereActions.filter(a => a.suit === bidFormState.suit);
        const values = [...new Set(allowed.filter(a => !a.is_capot).map(a => a.points))].sort((a, b) => a - b);
        const amounts = values.map(points => ({ label: String(points), points, isCapot: false }));
        if (allowed.some(a => a.is_capot)) amounts.push({ label: "Capot", points: null, isCapot: true });
        return amounts;
      };

      const suitRow = document.createElement("div");
      suitRow.className = "bid-suit-row";
      const suitButtons = {};
      suits.forEach(s => {
        const btn = document.createElement("button");
        btn.className = "bid-suit-btn" + (["SANS_ATOUT", "TOUT_ATOUT"].includes(s.name) ? " bid-mode-btn" : "") +
          (s.name === bidFormState.suit ? " selected" : "");
        btn.textContent = s.symbol;
        btn.title = s.name === "SANS_ATOUT" ? "Sans Atout" : s.name === "TOUT_ATOUT" ? "Tout Atout" : s.symbol;
        btn.style.color = (s.name === "COEUR" || s.name === "CARREAU") ? "#e0576a" : "#f7f1e3";
        btn.onclick = () => {
          bidFormState.suit = s.name;
          Object.entries(suitButtons).forEach(([name, b]) => b.classList.toggle("selected", name === s.name));
          amounts = amountsForSuit();
          const index = amounts.findIndex(amount => amount.points === bidFormState.points && amount.isCapot === bidFormState.isCapot);
          selectAmount(index >= 0 ? index : 0);
        };
        suitButtons[s.name] = btn;
        suitRow.appendChild(btn);
      });
      container.appendChild(suitRow);

      let amounts = amountsForSuit();
      // TODO Générale : les huit plis par le seul annonceur ; règles et score à définir.
      // amounts.push({ label: "Générale", points: null, isCapot: false, isGenerale: true });
      let amountIndex = amounts.findIndex(amount =>
        amount.points === bidFormState.points && amount.isCapot === bidFormState.isCapot);
      if (amountIndex < 0) amountIndex = 0;

      const amountRow = document.createElement("div");
      amountRow.className = "bid-amount-row";
      const decrease = document.createElement("button");
      decrease.className = "bid-chip bid-step-btn";
      decrease.textContent = "−";
      decrease.setAttribute("aria-label", "Diminuer l’enchère");
      const amountDisplay = document.createElement("output");
      amountDisplay.className = "bid-amount";
      amountDisplay.setAttribute("aria-live", "polite");
      amountDisplay.setAttribute("aria-label", "Montant du contrat");
      const increase = document.createElement("button");
      increase.className = "bid-chip bid-step-btn";
      increase.textContent = "+";
      increase.setAttribute("aria-label", "Augmenter l’enchère");
      const selectAmount = index => {
        amountIndex = Math.max(0, Math.min(amounts.length - 1, index));
        const amount = amounts[amountIndex];
        bidFormState.points = amount.points;
        bidFormState.isCapot = amount.isCapot;
        amountDisplay.textContent = amount.label;
        decrease.disabled = amountIndex === 0;
        increase.disabled = amountIndex === amounts.length - 1;
        refreshConfirm();
      };
      decrease.onclick = () => selectAmount(amountIndex - 1);
      increase.onclick = () => selectAmount(amountIndex + 1);
      amountRow.appendChild(decrease);
      amountRow.appendChild(amountDisplay);
      amountRow.appendChild(increase);
      container.appendChild(amountRow);

      const refreshConfirm = () => {
        const ok = bidFormState.suit && (bidFormState.isCapot || bidFormState.points != null) &&
          enchereActions.some(a => a.suit === bidFormState.suit && !!a.is_capot === bidFormState.isCapot &&
            (bidFormState.isCapot || a.points === bidFormState.points));
        confirmBtn.disabled = !ok;
      };
      confirmBtn.onclick = () => {
        const match = enchereActions.find(a => a.suit === bidFormState.suit && !!a.is_capot === bidFormState.isCapot &&
          (bidFormState.isCapot || a.points === bidFormState.points));
        if (match) socket.emit("bid_choice", { code: roomCode, index: match.index });
      };
      selectAmount(amountIndex);
    }

    const actionsRow = document.createElement("div");
    actionsRow.className = "bid-actions-row";
    {
      const b = document.createElement("button");
      b.className = "bid-chip pass";
      b.textContent = "Passer";
      b.disabled = !passAction;
      b.onclick = () => {
        if (passAction) socket.emit("bid_choice", { code: roomCode, index: passAction.index });
      };
      actionsRow.appendChild(b);
    }
    {
      const doubleAction = surcoincheAction || coincheAction;
      const b = document.createElement("button");
      b.className = "bid-chip coinche";
      b.textContent = surcoincheAction ? "Surcoincher" : "Coincher";
      b.disabled = !doubleAction;
      b.onclick = () => {
        if (doubleAction) socket.emit("bid_choice", { code: roomCode, index: doubleAction.index });
      };
      actionsRow.prepend(b);
    }
    actionsRow.appendChild(confirmBtn);
    container.appendChild(actionsRow);
  }

  function isFinalRecap(state) {
    return !!(state && (state.final_donne || state.game_over));
  }

  function closeHandReview() {
    document.getElementById("hand-review").classList.add("hidden");
    handReviewState = null;
    document.getElementById("btn-hand-review")?.focus();
  }

  function renderHandReview() {
    const state = handReviewState;
    const number = Number(document.getElementById("hand-review-deal").value);
    const deal = state?.completed_deals?.find(item => item.number === number);
    if (!deal) return;
    const c = deal.contract;
    const tricks = deal.tricks || [];
    handReviewStep = Math.max(0, Math.min(handReviewStep, tricks.length));
    const currentTrick = handReviewStep ? tricks[handReviewStep - 1] : null;
    const tablePlays = currentTrick?.plays || [];
    const playedIds = new Set(tricks.slice(0, handReviewStep).flatMap(trick => trick.plays).map(play => play.card.id));
    const points = handReviewStep ? currentTrick.team_points : { "0": 0, "1": 0 };
    const counter = team => '<aside class="review-team-score" data-team="' + team +
      '" aria-label="Points de la donne, équipe ' + (team === 0 ? 'A' : 'B') + '">' +
      '<small>Équipe ' + (team === 0 ? 'A' : 'B') + '</small><b>' + (points?.[String(team)] ?? '—') + '</b><small>points</small></aside>';
    document.getElementById("hand-review-title").textContent = "Mains et plis";
    document.getElementById("hand-review-prev").disabled = handReviewStep === 0;
    document.getElementById("hand-review-next").disabled = handReviewStep === tricks.length;
    const status = handReviewStep === 0 ? "Mains de départ" :
      "Pli " + handReviewStep + " / " + tricks.length + " · Remporté par " + nameOf(state, currentTrick.winner) +
      " · Équipe " + (currentTrick.winner % 2 === 0 ? "A" : "B");
    document.getElementById("hand-review-status").textContent = status;
    const coinche = c.coinche_state === "COINCHE" ? " (coinché)" :
      c.coinche_state === "SURCOINCHE" ? " (surcoinché)" : "";
    document.getElementById("hand-review-contract").textContent =
      "Contrat : " + (c.is_capot ? "Capot" : c.points) + " " + c.symbol + coinche + " · " + nameOf(state, c.player) +
      (deal.claimed ? " · Fin tablée : les derniers plis sont résolus automatiquement." : "");
    const viewer = Number.isInteger(state.your_seat) ? state.your_seat : 0;
    const symbols = { PIQUE: "♠", COEUR: "♥", TREFLE: "♣", CARREAU: "♦" };
    const ranks = { V: "J", D: "Q", R: "K" };
    const panels = [0, 1, 2, 3].map(seat => {
      const initialHand = deal.hands[String(seat)] || [];
      const hand = initialHand.filter(card => !playedIds.has(card.id));
      const suits = [...new Set([...initialHand.map(card => card.suit), ...Object.keys(symbols)])];
      const rows = suits.map(suit => {
        const cards = hand.filter(card => card.suit === suit);
        const red = suit === "COEUR" || suit === "CARREAU";
        return '<div class="review-suit' + (red ? ' review-red' : '') +
          (suit === c.suit || c.suit === "TOUT_ATOUT" ? ' review-trump' : '') + '">' +
          '<span class="review-symbol" title="' + suit + '">' + symbols[suit] + '</span>' +
          '<span class="review-ranks">' +
          (cards.length ? cards.map(card => '<span>' + escapeHtml(cardDisplayLabel(card, ranks[card.rank] || card.rank)) + '</span>').join("")
            : '<span class="review-void">—</span>') + '</span></div>';
      }).join("");
      const panel = '<section class="review-hand" data-position="' + ((seat - viewer + 4) % 4) +
        '" data-team="' + (seat % 2) + '"><h3>' +
        escapeHtml(nameOf(state, seat) + (seat === state.your_seat ? " (toi)" : "")) + '</h3>' + rows + '</section>';
      return (seat - viewer + 4) % 4 === 2
        ? '<div class="review-north-row">' + counter(0) + panel + counter(1) + '</div>' : panel;
    }).join("");
    const centre = '<div class="review-trick" aria-label="Cartes du pli">' +
      tablePlays.map(({ seat, card }, index) =>
        '<div class="review-play' + (card.color === "red" ? ' review-red' : '') +
        (seat === currentTrick.winner ? ' review-winning' : '') +
        '" data-position="' + ((seat - viewer + 4) % 4) +
        '" title="' + escapeHtml(nameOf(state, seat)) + '"><small>' + (index + 1) +
        '</small><b>' + escapeHtml(cardDisplayLabel(card, ranks[card.rank] || card.rank)) + '</b><span>' + card.symbol + '</span></div>'
      ).join("") + (tablePlays.length ? '' : '<small>Pli suivant pour voir<br>les cartes jouées</small>') + '</div>';
    const table = document.getElementById("hand-review-table");
    table.classList.add("review-replaying");
    table.innerHTML = panels + '<div class="review-centre">' + centre + '</div>';
  }

  function resetHandReview() {
    handReviewStep = 0;
    renderHandReview();
  }
  document.getElementById("hand-review-deal").addEventListener("change", resetHandReview);
  document.getElementById("hand-review-prev").addEventListener("click", () => {
    handReviewStep--;
    renderHandReview();
  });
  document.getElementById("hand-review-next").addEventListener("click", () => {
    handReviewStep++;
    renderHandReview();
  });
  document.getElementById("hand-review").addEventListener("click", event => {
    event.stopPropagation(); // Reviewing must not dismiss the underlying recap.
    if (event.target.id === "hand-review" || event.target.closest("#hand-review-close")) closeHandReview();
  });
  document.getElementById("donne-recap").addEventListener("click", event => {
    if (!event.target.closest("#btn-hand-review")) return;
    event.stopPropagation();
    if (!recapState?.completed_deals?.length) return;
    handReviewState = recapState;
    const select = document.getElementById("hand-review-deal");
    select.innerHTML = handReviewState.completed_deals.map(deal =>
      '<option value="' + deal.number + '">Donne n°' + deal.number + '</option>').join("");
    select.value = String(handReviewState.completed_deals.at(-1).number);
    resetHandReview();
    document.getElementById("hand-review").classList.remove("hidden");
    select.focus();
  });
  document.getElementById("donne-recap").addEventListener("click", event => {
    const button = event.target.closest("#btn-ready-next");
    if (!button || !recapState) return;
    event.stopPropagation();
    socket.emit("dismiss_recap", { code: roomCode });
  });
  document.getElementById("donne-recap").addEventListener("click", event => {
    const button = event.target.closest("#btn-replay-deal");
    if (!button || !recapState) return;
    event.stopPropagation();
    socket.emit("replay_deal", { code: roomCode, game_id: recapState.game_id });
  });
  document.getElementById("donne-recap").addEventListener("click", event => {
    const button = event.target.closest("#btn-quiz-recap");
    if (!button || !recapState) return;
    event.stopPropagation();
    trainingQuizRecapOpen = true;
    trainingQuizFocusKey = null;
    renderTrainingQuiz(lastRenderedState || recapState);
  });
  document.addEventListener("keydown", event => {
    if (!handReviewState) return;
    if (event.key === "Escape") {
      event.preventDefault();
      closeHandReview();
    } else if (event.key === "Tab") {
      const controls = [...document.getElementById("hand-review").querySelectorAll("button, select, input")]
        .filter(control => !control.disabled && !control.closest(".hidden"));
      const first = controls[0];
      const last = controls.at(-1);
      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first.focus();
      }
    }
  });

  function recapWaitingNames(state) {
    const pending = state.recap_pending || {};
    const viewer = state.your_seat === "board" ? "board"
      : (Number.isInteger(state.your_seat) ? String(state.your_seat) : null);
    return Object.entries(pending)
      .filter(([key]) => key !== viewer)
      .map(([, name]) => name)
      .filter(Boolean);
  }

  function recapWaitingText(state) {
    if (!state || state.phase !== "donne_end" || isFinalRecap(state)) return "";
    const names = recapWaitingNames(state);
    return names.length ? "En attente de : " + names.join(", ") + "…" : "";
  }

  function updateRecapWaiting(state) {
    const el = document.getElementById("recap-waiting");
    if (!el) return;
    const text = recapWaitingText(state);
    el.textContent = text;
    el.classList.toggle("hidden", !text);
  }

  function renderReadySchema(state) {
    const viewer = Number.isInteger(state.your_seat) ? state.your_seat : null;
    const boardMode = state.board_present && state.your_seat === "board";
    const pending = state.recap_pending || {};
    const seatsNames = state.seats_names || {};
    const occupied = seat => seatsNames[String(seat)] != null;
    const isReady = seat => occupied(seat) && !pending[String(seat)];

    let html = '<div class="recap-ready"><p class="recap-hint ready-title">'
      + (boardMode ? "Prêt du plateau" : "Prêt pour la donne suivante") + "</p>";

    if (boardMode) {
      const boardReady = !pending["board"];
      html += '<button id="btn-ready-next" class="btn btn-primary" type="button" aria-pressed="'
        + boardReady + '">' + (boardReady ? "Le plateau est prêt" : "Marquer le plateau prêt")
        + "</button>";
      html += '<div class="ready-seat board-seat" style="background:' + (boardReady ? "var(--team-a)" : "var(--gold)")
        + '"><span class="ready-letter">P</span></div>';
    } else if (viewer !== null) {
      html += '<div class="ready-schema" role="group" aria-label="Prêt des sièges">';
      for (const seat of [0, 1, 2, 3]) {
        const position = String((seat - viewer + 4) % 4);
        const r = isReady(seat);
        const occ = occupied(seat);
        const name = seatsNames[String(seat)] || ("Joueur " + (seat + 1));
        const letter = occ ? escapeHtml(String(name).charAt(0).toUpperCase()) : "\u2013";
        const bg = r ? "var(--team-a)" : (occ ? "var(--gold)" : "#555");
        html += '<div class="ready-seat" data-position="' + position + '" data-seat="' + seat
          + '" style="background:' + bg + '"><span class="ready-letter">' + letter
          + (seat === viewer ? " moi" : "") + '</span></div>';
      }
      html += '</div>';
      const myReady = isReady(viewer);
      html += '<button id="btn-ready-next" class="btn btn-primary" type="button" aria-pressed="'
        + myReady + '">' + (myReady ? "Je ne suis plus prêt" : "Je suis prêt pour la donne suivante")
        + "</button>";
    } else {
      html += '<div class="ready-schema" role="group" aria-label="Prêt des sièges">';
      for (const seat of [0, 1, 2, 3]) {
        const position = String((seat - 0 + 4) % 4);
        const occ = occupied(seat);
        const r = isReady(seat);
        const name = seatsNames[String(seat)] || ("Joueur " + (seat + 1));
        const letter = occ ? escapeHtml(String(name).charAt(0).toUpperCase()) : "\u2013";
        const bg = r ? "var(--team-a)" : (occ ? "var(--gold)" : "#555");
        html += '<div class="ready-seat" data-position="' + position + '" data-seat="' + seat
          + '" style="background:' + bg + '"><span class="ready-letter">' + letter + '</span></div>';
      }
      html += '</div>';
    }
    html += "</div>";
    return html;
  }

  function renderDonneRecap(state) {
    const overlay = document.getElementById("donne-recap");
    if (claimVisible(state)) {
      overlay.classList.add("hidden");
      return;
    }
    const content = document.getElementById("donne-recap-content");
    const canViewRecap = !state.board_present || state.your_seat === "board"
      || state.your_seat === "spectator" || isFinalRecap(state);
    if (!canViewRecap) {
      overlay.classList.add("hidden");
      return;
    }
    if (state.last_donne_result && (state.donne_number !== recapDonneNumber || isFinalRecap(state))) {
      recapState = state;
      recapDonneNumber = state.donne_number;
    }

    const finalRecap = isFinalRecap(recapState);
    overlay.classList.toggle("recap-final", finalRecap);
    // Le bilan reste visible tant qu'on est dans la phase de recapitulatif.
    // Il disparait quand la donne suivante demarre (phase deenchere/distribution),
    // ce qui n'arrive que lorsque tous les sièges occupes sont prets en meme
    // temps. Cela evite d'afficher le dernier pli de la donne precedente alors
    // que certains joueurs n'ont pas encore valide.
    const showRecap = recapState && (state.phase === "donne_end" || state.phase === "game_end");
    if (showRecap) {
      const r = recapState.last_donne_result;
      const c = recapState.contract;
      const contractLine = c
        ? "Contrat : " + (c.is_capot ? "Capot" : c.points) + " " + c.symbol + " (" + nameOf(recapState, c.player) + ")"
        : "";
      const teamA = nameOf(recapState, 0) + " et " + nameOf(recapState, 2);
      const teamB = nameOf(recapState, 1) + " et " + nameOf(recapState, 3);
      const rows = (recapState.score_history || []).map(score =>
        "<tr><td>" + score["0"] + "</td><td>" + score["1"] + "</td></tr>"
      ).join("");
      const dixVal = r.dix_de_der_value || 10;
      const belVal = r.belote_bonus || 20;
      const beloteOf = tk => r.belote_points?.[tk] ?? (String(r.belote_team) === tk ? belVal : 0);
      const totalOf = (tk) => (r.total_points ? r.total_points[tk]
        : (r.raw_points[tk] + ((r.dix_de_der_team !== null && String(r.dix_de_der_team) === tk) ? dixVal : 0)
          + beloteOf(tk)));
      const detailTextOf = (tk) => {
        let txt = "Plis " + r.raw_points[tk];
        if (r.dix_de_der_team !== null && String(r.dix_de_der_team) === tk) txt += " + dix de der " + dixVal;
        if (beloteOf(tk)) txt += " + belote " + beloteOf(tk);
        txt += " = " + totalOf(tk);
        return txt;
      };
      const preneurLabel = "Équipe " + (String(r.preneur_team) === "0" ? "A" : "B");
      const failureReasons = [];
      if (!r.contract_reached) {
        const attack = totalOf(String(r.preneur_team));
        const defense = totalOf(String(r.defense_team));
        if (c?.is_capot && r.capot_team !== r.preneur_team) {
          failureReasons.push("Les huit plis du capot n’ont pas été remportés.");
        } else if (c && !c.is_capot && attack < c.points) {
          failureReasons.push("Enchère non atteinte : " + attack + " points pour " + c.points + " demandés.");
        }
        if (attack <= defense) {
          failureReasons.push("Majorité non atteinte : " + attack + " points contre " + defense + " pour la défense.");
        }
      }
      const f0 = r.final_scores ? r.final_scores["0"] : 0;
      const f1 = r.final_scores ? r.final_scores["1"] : 0;
      const markedLine = "Points marqués : Équipe A +" + f0 + " · Équipe B +" + f1;
      content.innerHTML =
        (finalRecap ? "<h2>Fin de la partie</h2>" : "<h2>Fin de la donne</h2>") +
        (finalRecap ? '<p class="final-winner" role="status">Équipe ' +
          (recapState.winner_team === 0 ? "A" : "B") + " remporte la partie !</p>" +
          '<p class="score-caption">Dernière donne · n°' + recapDonneNumber + "</p>" : "") +
        '<p class="result-line">' + escapeHtml(contractLine) + "</p>" +
        '<p class="result-line">Équipe A — <span class="pts-toggle" data-team="0" title="' + detailTextOf("0") + '"><strong>' + totalOf("0") + "</strong></span></p>" +
        '<p class="result-line">Équipe B — <span class="pts-toggle" data-team="1" title="' + detailTextOf("1") + '"><strong>' + totalOf("1") + "</strong></span></p>" +
        '<div class="pts-detail hidden" id="pts-detail"></div>' +
        '<p class="result-line result-outcome ' + (r.contract_reached ? "success" : "failed") + '">' +
        (r.contract_reached ? "Contrat réussi (" + preneurLabel + ")" : "Contrat chuté (" + preneurLabel + ")") + "</p>" +
        (failureReasons.length ? '<p class="result-line">' + escapeHtml(failureReasons.join(" ")) + '</p>' : "") +
        '<p class="result-line">' + markedLine + "</p>" +
        '<div class="score-teams"><strong>' + escapeHtml(teamA) + '</strong><span>vs</span><strong>' + escapeHtml(teamB) + '</strong></div>' +
        '<div class="score-head"><span>Équipe A</span><span>Équipe B</span></div>' +
        '<table class="score-history"><tbody>' + rows + '</tbody><tfoot><tr><th>' + recapState.cumulative_scores["0"] + '</th><th>' + recapState.cumulative_scores["1"] + '</th></tr></tfoot></table>' +
        '<div class="score-caption">Total</div>' +
        (recapState.completed_deals?.length
          ? '<div class="recap-actions"><button id="btn-hand-review" class="btn btn-secondary" type="button">Voir les mains</button></div>'
          : "") +
        (finalRecap && recapState.training_mode && Number.isInteger(recapState.your_seat)
          && recapState.training_quiz_recap?.items?.length
          ? '<div class="recap-actions"><button id="btn-quiz-recap" class="btn btn-secondary" type="button">Bilan du quiz</button></div>'
          : "") +
        (recapState.training_mode && Number.isInteger(recapState.your_seat)
          ? '<div class="recap-actions"><button id="btn-replay-deal" class="btn btn-secondary" type="button" title="Rejouer la même donne avec les mêmes cartes et le même donneur">Rejouer la manche</button></div>'
          : "") +
        (finalRecap
          ? '<p class="recap-hint">Touchez les points pour voir le détail de la dernière donne.</p>' +
            '<button id="btn-new-game" class="btn btn-primary"' +
            (recapState.game_over ? "" : " disabled") + ">Retour au salon</button>"
          : '<p class="recap-hint">Touchez les points pour voir le détail (plis, dix de der, belote).</p>' +
            renderReadySchema(state) +
            '<p id="recap-waiting" class="recap-waiting hidden" role="status"></p>');
      content.querySelectorAll(".pts-toggle").forEach(el => {
        el.addEventListener("click", ev => {
          ev.stopPropagation();
          const d = content.querySelector("#pts-detail");
          const tk = el.getAttribute("data-team");
          const txt = (tk === "0" ? "Équipe A : " : "Équipe B : ") + detailTextOf(tk);
          if (d.textContent === txt && !d.classList.contains("hidden")) {
            d.classList.add("hidden");
          } else {
            d.textContent = txt;
            d.classList.remove("hidden");
          }
        });
      });
      overlay.classList.remove("hidden");
    } else {
      overlay.classList.add("hidden");
    }
    if (!overlay.classList.contains("hidden")) updateRecapWaiting(state);
  }

  document.addEventListener("click", event => {
    const recap = document.getElementById("donne-recap");
    if (recap.classList.contains("hidden")) return;
    // Le récapitulatif ne se ferme que lorsque tous les sièges sont prêts.
    // Un clic sur le fond ou la barre de défilement ne le ferme pas : seul
    // le bouton "Prêt" (géré ci-dessus avec stopPropagation) valide un siège.
    if (event.target.closest("#donne-recap-content")) return;
  });


  // ------------------------------------------------------------------
  // Quiz QCM du mode entraînement (payload privé du siège, jamais partagé)
  // ------------------------------------------------------------------
  function trainingQuizSummaryHtml(recap) {
    const score = recap.score || {};
    const total = score.total ?? recap.total ?? 0;
    const correct = score.correct || 0;
    const skipped = score.skipped || 0;
    let html = '<p class="training-quiz-score"><strong>' + correct + '</strong> bonne' +
      (correct > 1 ? "s" : "") + ' réponse' + (correct > 1 ? "s" : "") +
      ' sur ' + total + (skipped ? ' · ' + skipped + ' passée' + (skipped > 1 ? "s" : "") : "") +
      '</p><ul class="training-quiz-summary">';
    (recap.items || []).forEach(item => {
      const status = item.skipped ? "skipped" : (item.correct ? "success" : "failed");
      const badge = item.skipped ? "Passée" : (item.correct ? "Bonne réponse" : "Réponse incorrecte");
      const context = item.deal_number
        ? "Donne " + item.deal_number + (item.trick ? " · pli " + item.trick : "")
        : "";
      const category = [item.category_label || "", context].filter(Boolean).join(" · ");
      html += '<li class="training-quiz-item ' + status + '">' +
        '<div class="training-quiz-item-head">' +
        '<span class="training-quiz-item-category">' + escapeHtml(category) + '</span>' +
        '<span class="training-quiz-item-badge">' + badge + '</span></div>' +
        '<p class="training-quiz-item-prompt">' + escapeHtml(item.prompt || "") + '</p>' +
        '<p class="training-quiz-item-answer">' +
        (item.skipped ? "Passée" : "Ta réponse : " + escapeHtml(item.your_answer ?? "—")) + '</p>' +
        '<p class="training-quiz-item-answer">Bonne réponse : ' +
        escapeHtml(item.correct_answer || "") + '</p>' +
        '<p class="training-quiz-explanation">' + escapeHtml(item.explanation || "") + '</p>' +
        '</li>';
    });
    html += '</ul><div class="training-quiz-actions">' +
      '<button type="button" id="training-quiz-close" class="btn btn-primary">Fermer</button></div>';
    return html;
  }

  function renderTrainingQuiz(state) {
    const overlay = document.getElementById("training-quiz");
    const content = document.getElementById("training-quiz-content");
    const eligible = state && state.training_mode && Number.isInteger(state.your_seat);
    const quiz = eligible ? state.training_quiz : null;
    const recap = eligible ? state.training_quiz_recap : null;
    if (!recap) trainingQuizRecapOpen = false;
    if (!quiz && !(trainingQuizRecapOpen && recap)) {
      overlay.classList.add("hidden");
      content.replaceChildren();
      trainingQuizDraft = { key: null, option: null };
      trainingQuizFocusKey = null;
      return;
    }
    if (!quiz && recap) {
      content.innerHTML = '<div class="training-quiz-head">' +
        '<span class="training-quiz-kicker">Quiz d’entraînement</span>' +
        '<span class="training-quiz-progress">Bilan</span></div>' +
        '<h2 id="training-quiz-title">Bilan du quiz</h2>' +
        trainingQuizSummaryHtml(recap);
      overlay.classList.remove("hidden");
      const focusKey = "recap:" + (state.game_id || "");
      if (trainingQuizFocusKey !== focusKey) {
        trainingQuizFocusKey = focusKey;
        const target = content.querySelector(".training-quiz-actions .btn");
        if (target) target.focus({ preventScroll: true });
      }
      return;
    }
    const question = quiz.question || null;
    if (!question) {
      overlay.classList.add("hidden");
      content.replaceChildren();
      return;
    }
    const questionKey = quiz.quiz_id + ":" + quiz.stage + ":" + quiz.index + ":" + question.id;
    if (trainingQuizDraft.key !== questionKey) {
      trainingQuizDraft = { key: questionKey, option: null };
    }
    const progress = (quiz.trick ? "Pli " + quiz.trick + " · " : "") +
      "Question " + quiz.index + " / " + quiz.total;
    let html = '<div class="training-quiz-head">' +
      '<span class="training-quiz-kicker">Quiz d’entraînement</span>' +
      '<span class="training-quiz-progress">' + escapeHtml(progress) + '</span></div>' +
      '<h2 id="training-quiz-title">' + escapeHtml(question.category_label || "Quiz") + '</h2>' +
      '<p class="training-quiz-prompt">' + escapeHtml(question.prompt) + '</p>' +
      '<div class="training-quiz-options" role="group" aria-label="Réponses possibles">';
    question.options.forEach(option => {
      const selected = option.key === trainingQuizDraft.option;
      html += '<button type="button" class="training-quiz-option' +
        (selected ? " is-selected" : "") + '" data-option-key="' +
        escapeHtml(option.key) + '" aria-pressed="' + (selected ? "true" : "false") + '">' +
        escapeHtml(option.label) + '</button>';
    });
    html += '</div><div class="training-quiz-actions">' +
      '<button type="button" id="training-quiz-skip" class="btn btn-secondary">Passer</button>' +
      '<button type="button" id="training-quiz-confirm" class="btn btn-primary"' +
      (trainingQuizDraft.option ? "" : " disabled") + '>Valider</button></div>';
    content.innerHTML = html;
    overlay.classList.remove("hidden");
    const focusKey = quiz.quiz_id + ":" + quiz.stage + ":" + quiz.index + ":" + question.id;
    if (trainingQuizFocusKey !== focusKey) {
      trainingQuizFocusKey = focusKey;
      const target = content.querySelector(".training-quiz-options button:not(:disabled)") ||
        content.querySelector(".training-quiz-actions .btn");
      if (target) target.focus({ preventScroll: true });
    }
  }

  document.getElementById("training-quiz-content").addEventListener("click", event => {
    event.stopPropagation();
    const state = lastRenderedState;
    if (event.target.closest("#training-quiz-close")) {
      event.preventDefault();
      trainingQuizRecapOpen = false;
      trainingQuizFocusKey = null;
      document.getElementById("training-quiz").classList.add("hidden");
      document.getElementById("training-quiz-content").replaceChildren();
      return;
    }
    const quiz = state && state.training_quiz;
    if (!quiz) return;
    const option = event.target.closest("button.training-quiz-option[data-option-key]");
    if (option && quiz.stage === "question") {
      event.preventDefault();
      trainingQuizDraft = { ...trainingQuizDraft, option: option.dataset.optionKey };
      document.querySelectorAll("#training-quiz-content .training-quiz-option[data-option-key]")
        .forEach(el => {
          const selected = el === option;
          el.classList.toggle("is-selected", selected);
          if (el.hasAttribute("aria-pressed")) el.setAttribute("aria-pressed", selected ? "true" : "false");
        });
      const confirm = document.getElementById("training-quiz-confirm");
      if (confirm) confirm.disabled = false;
      return;
    }
    if (event.target.closest("#training-quiz-confirm")) {
      event.preventDefault();
      const current = quiz.question;
      const questionKey = quiz.quiz_id + ":" + quiz.stage + ":" + quiz.index + ":" +
        (current ? current.id : "");
      const optionKey = trainingQuizDraft.option;
      if (!current || !optionKey || trainingQuizDraft.key !== questionKey) return;
      socket.emit("training_quiz_answer", {
        code: roomCode,
        game_id: state.game_id,
        quiz_id: quiz.quiz_id,
        question_id: current.id,
        option: optionKey,
      });
      return;
    }
    if (event.target.closest("#training-quiz-skip")) {
      event.preventDefault();
      socket.emit("training_quiz_skip", {
        code: roomCode,
        game_id: state.game_id,
        quiz_id: quiz.quiz_id,
      });
    }
  });

  document.addEventListener("keydown", event => {
    if (event.key !== "Escape" || !trainingQuizRecapOpen) return;
    event.preventDefault();
    trainingQuizRecapOpen = false;
    document.getElementById("training-quiz").classList.add("hidden");
    document.getElementById("training-quiz-content").replaceChildren();
  });


  socket.on("state_update", state => {
    if (state.code !== roomCode) return;
    if (state.game_id !== lastStateGameId) {
      lastStateGameId = state.game_id;
      lastStateSeq = -1;
    }
    if (typeof state.state_seq === "number") {
      // Un état plus ancien (ex. ancien récapitulatif diffusé en concurrence
      // avec le début de la donne suivante) ne doit jamais écraser l'état
      // courant ni retirer la main affichée.
      if (state.state_seq <= lastStateSeq) return;
      lastStateSeq = state.state_seq;
    }
    showScreen("screen-game");
    renderGame(state);
    // Compte connecté : enregistre la fin de partie (no-op en mode invité).
    if (state.game_over) window.BeloteAuth?.recordGameEnd(state);
  });
})();
