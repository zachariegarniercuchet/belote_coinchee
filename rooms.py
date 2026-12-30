"""
Gestion des salons (rooms) : code, sièges (4 joueurs + 1 "plateau" optionnel),
et association avec une partie en cours (GameSession).

Ce module ne connaît rien de Flask/Socket.IO ni des règles de belote : c'est
juste l'état partagé, protégé par un verrou pour l'accès concurrent (chaque
event Socket.IO en mode threading tourne dans son propre thread).
"""

from __future__ import annotations

import random
import re
import string
import threading
import time

from belote.bots import DEFAULT_BOT_ID, is_valid_bot, list_bots
from belote.cards import Rank, Suit

SEATS = (0, 1, 2, 3, "board")
PLAYER_SEATS = (0, 1, 2, 3)

# Jeux de cartes personnalisés (mode entraînement) : le propriétaire du salon
# téléverse ses jeux, stockés dans le navigateur, pour que le salon puisse
# choisir « Normal » ou l'un d'eux. Les données restent en mémoire du salon et
# sont transmises à part des états de jeu (images comprises).
CARD_IDS = frozenset(f"{rank.name}_{suit.name}" for rank in Rank for suit in Suit)
MAX_CUSTOM_DECKS = 20
MAX_DECK_NAME = 30
MAX_CARD_NAME = 24
MAX_DECK_IMAGE_CHARS = 30000
_DECK_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,48}$")
_DECK_IMAGE_RE = re.compile(
    r"^data:image/(?:png|jpeg|webp|gif);base64,[A-Za-z0-9+/]+={0,2}$"
)


def _clean_deck_image(raw) -> str | None:
    if not isinstance(raw, str):
        return None
    value = raw.strip()
    if not value or len(value) > MAX_DECK_IMAGE_CHARS:
        return None
    return value if _DECK_IMAGE_RE.match(value) else None


def clean_custom_decks(raw) -> list[dict] | None:
    """Valide et normalise les jeux envoyés par le propriétaire du salon.

    Retourne None si la charge n'est pas une liste (refus global), sinon la
    liste des jeux valides (les entrées invalides sont ignorées ou tronquées).
    """
    if not isinstance(raw, list):
        return None
    decks = []
    seen_ids = set()
    for item in raw:
        if len(decks) >= MAX_CUSTOM_DECKS:
            break
        if not isinstance(item, dict):
            continue
        deck_id = item.get("id")
        if not isinstance(deck_id, str):
            continue
        deck_id = deck_id.strip()
        if not _DECK_ID_RE.match(deck_id) or deck_id in seen_ids:
            continue
        name = item.get("name")
        if not isinstance(name, str):
            continue
        name = name.strip()[:MAX_DECK_NAME]
        if not name:
            continue
        raw_cards = item.get("cards")
        if not isinstance(raw_cards, dict):
            continue
        cards = {}
        for card_id, raw_entry in raw_cards.items():
            if card_id not in CARD_IDS or not isinstance(raw_entry, dict):
                continue
            card_name = raw_entry.get("name")
            card_name = (card_name.strip()[:MAX_CARD_NAME]
                         if isinstance(card_name, str) else "")
            image = _clean_deck_image(raw_entry.get("image"))
            if not card_name and not image:
                continue
            entry = {"name": card_name}
            if image:
                entry["image"] = image
            cards[card_id] = entry
        if not cards:
            continue
        seen_ids.add(deck_id)
        decks.append({"id": deck_id, "name": name, "cards": cards})
    return decks


def _copy_deck(deck: dict) -> dict:
    copied = {"id": deck["id"], "name": deck["name"], "cards": {}}
    for card_id, entry in deck["cards"].items():
        copied["cards"][card_id] = dict(entry)
    return copied

# Fermeture automatique d'un salon inactif, en secondes, mesurée depuis la
# dernière interaction humaine (création, jonction, prise/quitus de siège,
# déconnexion). Un salon n'est jamais fermé pendant une partie en cours ni
# tant qu'au moins une connection humaine lui est attachée. Deux seuils :
# un salon « nu » (aucun siège occupé, aucune partie) est réclamé plus vite
# qu'un salon qui a servi (sièges réservés ou partie déjà jouée).
EMPTY_ROOM_IDLE = 30 * 60     # salon nu : 30 min
NO_HUMAN_IDLE = 2 * 60 * 60   # salon marqué mais sans humain : 2 h

# Échiquiers de temps proposés dans le salon, en secondes. 0 = illimité.
# Les deux listes servent de liste blanche côté serveur et de propositions
# côté client : le sélecteur du lobby est construit à partir d'ici.
MOVE_TIME_PRESETS = (0, 10, 20, 30, 45, 60, 90)
TOTAL_TIME_PRESETS = (0, 120, 300, 600, 900, 1200, 1800)
TARGET_SCORE_PRESETS = (500, 1000, 1500, 2000)


def _preset_or_none(value, presets) -> int | None:
    """Ramène une valeur reçue du client à un preset autorisé, sinon None."""
    try:
        seconds = int(value)
    except (TypeError, ValueError):
        return None
    return seconds if seconds in presets else None

# Caractères sans ambiguïté visuelle (pas de O/0, I/1) pour un code lisible à l'oral.
CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


class Seat:
    __slots__ = ("sid", "name", "token", "user_id")

    def __init__(self, sid: str | None = None, name: str | None = None,
                 token: str | None = None, user_id: str | None = None):
        self.sid = sid
        self.name = name
        # Jeton d'onglet du joueur qui occupe la place. Il survit à une
        # suspension (iOS met Safari en veille sans fermer la WebSocket) et à
        # un rechargement : voir Room.reclaim_seat.
        self.token = token
        # UUID du compte Supabase connecté à ce siège, ou None pour un invité.
        # Transmis par le client à la prise de siège et au moment de jouer.
        self.user_id = user_id

    @property
    def occupied(self) -> bool:
        return self.name is not None


class Room:
    def __init__(self, code: str, visibility: str = "public", created_by: str | None = None):
        self.code = code
        self.created_at = time.time()
        # Dernière interaction humaine dans ce salon (création, jonction,
        # prise/quitus de siège, coup, déconnexion). Sert de base à la
        # fermeture automatique des salons abandonnés (voir server.purge).
        self.last_activity = time.time()
        # Prénom du créateur, affiché dans l'annuaire public.
        self.created_by = created_by
        self.lock = threading.RLock()
        self.seats: dict = {s: Seat() for s in SEATS}
        self.game_session = None  # web.game_session.GameSession, une fois la partie lancée
        self.target_score = 1000
        # Mode entraînement : parties hors historique/classement, avec indice
        # de meilleure carte pour chaque joueur humain à son tour de jouer.
        self.training_mode = False
        # Propriétaire du salon (créateur) : seul lui peut téléverser les jeux
        # de cartes personnalisés. Le jeton d'onglet permet de retrouver ce
        # rôle après rechargement/reconnexion malgré le changement de sid.
        self.owner_sid: str | None = None
        self.owner_token: str | None = None
        # Jeux de cartes personnalisés du propriétaire, partagés dans le salon
        # avec les autres membres. Le sélecteur vaut None pour « Normal ».
        self.training_decks: list[dict] = []
        self.training_deck_id: str | None = None
        # Aide visuelle partagée du salon : afficher la couleur et la valeur
        # d'origine dans les coins des cartes personnalisées.
        self.training_deck_hints = False
        # Échiquier de temps choisi dans le salon, en secondes (0 = illimité).
        # Décompté uniquement pendant la réflexion des joueurs humains.
        self.move_time_limit = 0
        self.total_time_limit = 0
        # "public" : la salle figure dans la liste d'accueil et accepte des
        # spectateurs pendant la partie. "private" : accès par code seul,
        # aucun spectateur, comportement d'origine.
        self.visibility = visibility if visibility in ("public", "private") else "public"
        # sid -> prénom des connections connectées sans siège (spectateurs).
        # Un spectateur ne reçoit aucune main et ne peut jouer qu'en reprenant
        # un siège de bot, entre deux donnes.
        self.spectators: dict[str, str] = {}
        # Reprises de siège en attente : siège -> (sid, prénom). Posées par un
        # spectateur entre deux donnes, appliquées au début de la donne suivante.
        # L'UUID de compte éventuel est gardé à part pour ne pas casser le
        # format historique des tuples.
        self.pending_takeovers: dict[int, tuple[str, str]] = {}
        self.pending_takeover_users: dict[int, str | None] = {}
        # Bot choisi par siège (siège vide au démarrage -> rempli par ce bot).
        # Modifiable depuis le lobby par n'importe quel membre du salon.
        self.bot_choices: dict[int, str] = {p: DEFAULT_BOT_ID for p in PLAYER_SEATS}
        # Déclaration temporaire (voir declaration.py) : décision de Zacharie
        # par identifiant de partie ("sent" / "skipped"), et texte en attente
        # de reconnexion de la partenaire.
        self.declaration_decision: tuple[str, str] | None = None
        self.declaration_pending: str | None = None

    def touch(self) -> None:
        """Marque une activité humaine récente dans ce salon (repousse l'expiration)."""
        with self.lock:
            self.last_activity = time.time()

    def idle_seconds(self, now: float | None = None) -> float:
        """Secondes écoulées depuis la dernière activité humaine."""
        with self.lock:
            base = self.last_activity
        return (now if now is not None else time.time()) - base

    def is_vacant(self) -> bool:
        """Vrai si le salon est nu : aucun siège occupé et aucune partie.

        Sert à choisir le seuil de fermeture : un salon nu est fermé plus
        vite (EMPTY_ROOM_IDLE) qu'un salon qui a accueilli des joueurs ou une
        partie (NO_HUMAN_IDLE), même sans humain connecté.
        """
        with self.lock:
            occupied = any(self.seats[s].occupied for s in PLAYER_SEATS)
            return not occupied and self.game_session is None

    def set_bot_choice(self, seat_key, bot_id: str) -> bool:
        """Mémorise le bot qui occupera `seat_key` si un humain ne le prend pas."""
        with self.lock:
            if seat_key not in PLAYER_SEATS:
                return False
            if self.seats[seat_key].occupied:
                return False
            if not is_valid_bot(bot_id):
                return False
            self.bot_choices[seat_key] = bot_id
            return True

    def set_target_score(self, value) -> bool:
        """Choisit le score cible du salon avant le démarrage de la partie."""
        score = _preset_or_none(value, TARGET_SCORE_PRESETS)
        if score is None:
            return False
        with self.lock:
            if self.game_session is not None and not self.game_session.finished:
                return False  # partie en cours : réglages verrouillés
            self.target_score = score
            return True

    def set_training_mode(self, value) -> bool:
        """Active ou désactive le mode entraînement avant le démarrage de la partie."""
        if isinstance(value, bool):
            enabled = value
        elif value in (0, 1):
            enabled = bool(value)
        else:
            return False
        with self.lock:
            if self.game_session is not None and not self.game_session.finished:
                return False  # partie en cours : réglages verrouillés
            self.training_mode = enabled
            return True

    def establish_owner(self, sid: str, token: str | None = None) -> None:
        """Mémorise le créateur du salon et son jeton d'onglet."""
        with self.lock:
            self.owner_sid = sid
            self.owner_token = token or None

    def claim_owner(self, sid: str, token: str | None) -> bool:
        """Rend le rôle de propriétaire à la même session d'onglet (reconnexion)."""
        if not token:
            return False
        with self.lock:
            if self.owner_token and token == self.owner_token:
                self.owner_sid = sid
                return True
            return False

    def release_owner(self, sid: str) -> None:
        """Détache le sid propriétaire à la déconnexion, sans oublier son jeton."""
        with self.lock:
            if self.owner_sid == sid:
                self.owner_sid = None

    def is_owner(self, sid: str | None) -> bool:
        with self.lock:
            return sid is not None and self.owner_sid == sid

    def set_training_decks(self, raw_decks, actor_sid: str | None = None) -> bool:
        """Remplace les jeux de cartes partagés du salon (propriétaire seul)."""
        with self.lock:
            if actor_sid is not None and self.owner_sid != actor_sid:
                return False
            if self.game_session is not None and not self.game_session.finished:
                return False  # partie en cours : réglages verrouillés
            cleaned = clean_custom_decks(raw_decks)
            if cleaned is None:
                return False
            self.training_decks = cleaned
            if self.training_deck_id not in {deck["id"] for deck in cleaned}:
                self.training_deck_id = None
            return True

    def set_training_deck(self, deck_id) -> bool:
        """Choisit le jeu affiché dans le salon (None = cartes normales)."""
        with self.lock:
            if self.game_session is not None and not self.game_session.finished:
                return False  # partie en cours : réglages verrouillés
            if deck_id in (None, ""):
                self.training_deck_id = None
                return True
            if not isinstance(deck_id, str):
                return False
            normalized = deck_id.strip()
            if not normalized:
                self.training_deck_id = None
                return True
            if normalized not in {deck["id"] for deck in self.training_decks}:
                return False
            self.training_deck_id = normalized
            return True

    def set_training_deck_hints(self, value) -> bool:
        """Affiche ou masque les indices couleur/valeur des cartes personnalisées."""
        if isinstance(value, bool):
            enabled = value
        elif value in (0, 1):
            enabled = bool(value)
        else:
            return False
        with self.lock:
            if self.game_session is not None and not self.game_session.finished:
                return False  # partie en cours : réglages verrouillés
            self.training_deck_hints = enabled
            return True

    def training_deck_snapshot(self) -> dict | None:
        """Copie du jeu sélectionné, ou None pour les cartes normales."""
        with self.lock:
            if not self.training_deck_id:
                return None
            for deck in self.training_decks:
                if deck["id"] == self.training_deck_id:
                    return _copy_deck(deck)
            return None

    def training_decks_snapshot(self) -> list[dict]:
        with self.lock:
            return [_copy_deck(deck) for deck in self.training_decks]

    def set_time_control(self, move_seconds, total_seconds) -> bool:
        """Choisit l'échiquier de temps du salon, avant le démarrage de la partie.

        Les deux valeurs doivent figurer dans les presets ; sinon rien ne change.
        """
        move = _preset_or_none(move_seconds, MOVE_TIME_PRESETS)
        total = _preset_or_none(total_seconds, TOTAL_TIME_PRESETS)
        if move is None or total is None:
            return False
        with self.lock:
            if self.game_session is not None and not self.game_session.finished:
                return False  # partie en cours : réglages verrouillés
            self.move_time_limit = move
            self.total_time_limit = total
            return True

    def sid_of_seat(self, seat) -> str | None:
        """Sid de la connection actuellement installée à `seat`, s'il y en a une."""
        with self.lock:
            slot = self.seats.get(seat)
            return slot.sid if slot is not None else None

    def release_seat_to_bot(self, seat, bot_id: str) -> str | None:
        """Dépossède un joueur humain de son siège (temps total épuisé).

        Le siège redevient vide : c'est `bot_id` qui y joue désormais, et le
        lobby affiche son sélecteur de bot habituel. La connection dépossédée
        passe spectatrice. Retourne son sid (None s'il n'y en avait pas).
        """
        if seat not in PLAYER_SEATS:
            return None
        with self.lock:
            slot = self.seats[seat]
            sid, name = slot.sid, slot.name
            slot.sid = None
            slot.name = None
            slot.token = None
            slot.user_id = None
            if is_valid_bot(bot_id):
                self.bot_choices[seat] = bot_id
            if sid is not None:
                self.spectators[sid] = name or "Spectateur"
            return sid

    def add_spectator(self, sid: str, name: str) -> None:
        """Inscrit une connection sans siège comme spectateur du salon.

        Un salon privé ne connaît pas de spectateurs : il garde son
        comportement d'origine (accès par code, sièges verrouillés en partie).
        """
        with self.lock:
            if self.visibility != "public":
                return
            self.spectators[sid] = name

    def remove_spectator(self, sid: str) -> None:
        with self.lock:
            self.spectators.pop(sid, None)
            # Une demande de reprise ne doit pas survivre à son demandeur.
            for seat in [s for s, (s_sid, _n) in self.pending_takeovers.items() if s_sid == sid]:
                del self.pending_takeovers[seat]
                self.pending_takeover_users.pop(seat, None)

    def spectator_count(self) -> int:
        with self.lock:
            return len(self.spectators)

    def pending_takeover_of(self, seat) -> tuple[str, str] | None:
        with self.lock:
            return self.pending_takeovers.get(seat)

    def pending_takeovers_snapshot(self) -> dict[int, str]:
        """{siège: prénom} des reprises en attente, lu en une seule prise de verrou."""
        with self.lock:
            return {seat: name for seat, (_sid, name) in self.pending_takeovers.items()}

    def request_takeover(self, seat, sid: str, name: str, user_id: str | None = None) -> bool:
        """Réserve un siège de bot pour un spectateur, à prendre à la donne suivante.

        Le siège reste occupé par son bot jusqu'au début de la donne suivante :
        la partie en cours n'est jamais interrompue.
        """
        with self.lock:
            if self.visibility != "public":
                return False
            if seat not in PLAYER_SEATS:
                return False
            if self.seats[seat].occupied:
                return False  # déjà pris par un humain
            holder = self.pending_takeovers.get(seat)
            if holder is not None and holder[0] != sid:
                return False  # un autre spectateur l'a déjà réservé
            self.pending_takeovers[seat] = (sid, name)
            self.pending_takeover_users[seat] = user_id
            return True

    def apply_takeovers(self) -> list[tuple[int, str, str, str | None]]:
        """Passe les reprises en attente au statut de siège occupé.

        Retourne [(siège, sid, prénom, user_id)] pour que la session puisse
        remplacer le bot par un joueur web. Le verrou couvre toute la permutation.
        """
        with self.lock:
            taken = list(self.pending_takeovers.items())
            users = dict(self.pending_takeover_users)
            self.pending_takeovers = {}
            self.pending_takeover_users = {}
            for seat, (sid, name) in taken:
                slot = self.seats[seat]
                slot.sid = sid
                slot.name = name
                slot.user_id = users.get(seat)
                self.spectators.pop(sid, None)
            return [(seat, sid, name, users.get(seat)) for seat, (sid, name) in taken]

    def lobby_state(self, viewer_sid: str | None = None) -> dict:
        with self.lock:
            return {
                "code": self.code,
                "visibility": self.visibility,
                "your_seat": self.seat_of_sid(viewer_sid) if viewer_sid is not None else None,
                "seats": {
                    str(s): {"name": seat.name, "connected": seat.sid is not None}
                    for s, seat in self.seats.items()
                },
                "target_score": self.target_score,
                "target_score_presets": list(TARGET_SCORE_PRESETS),
                "training_mode": self.training_mode,
                "training_decks": [
                    {"id": deck["id"], "name": deck["name"]}
                    for deck in self.training_decks
                ],
                "training_deck_id": self.training_deck_id,
                "training_deck_hints": self.training_deck_hints,
                "is_owner": viewer_sid is not None and self.owner_sid == viewer_sid,
                "move_time_limit": self.move_time_limit,
                "total_time_limit": self.total_time_limit,
                "move_time_presets": list(MOVE_TIME_PRESETS),
                "total_time_presets": list(TOTAL_TIME_PRESETS),
                "bot_choices": {str(p): self.bot_choices[p] for p in PLAYER_SEATS},
                "available_bots": list_bots(),
                "spectator_count": len(self.spectators),
                "pending_takeovers": {str(seat): name for seat, name
                                      in self.pending_takeovers_snapshot().items()},
                "game_in_progress": self.game_session is not None and not self.game_session.finished,
                "game_over": self.game_session is not None and self.game_session.finished,
            }

    def take_seat(self, seat_key, sid: str, name: str, token: str | None = None,
                  user_id: str | None = None) -> bool:
        with self.lock:
            seat = self.seats.get(seat_key)
            if seat is None:
                return False
            # Même onglet (jeton identique) : c'est bien le même joueur qui se
            # rasseoit, même si son ancien sid est encore attaché au siège
            # (déconnexion pas encore détectée) ou si son prénom a changé.
            same_session = bool(token) and seat.token == token
            # Un homonyme connecté n'est pas le propriétaire du siège.
            # Un siège déconnecté reste réservé à son nom pour la reconnexion.
            if (seat.occupied and seat.sid != sid and not same_session
                    and (seat.sid is not None or seat.name != name)):
                return False
            if (self.game_session and not self.game_session.finished
                    and not same_session
                    and (not seat.occupied or seat.name != name)):
                return False
            # Vérifier la destination AVANT de libérer l'ancien siège. Le verrou
            # couvre tout le déplacement, y compris deux demandes simultanées.
            for s in self.seats.values():
                if s.sid == sid:
                    s.sid = None
                    s.name = None
                    s.token = None
                    s.user_id = None
            seat.sid = sid
            seat.name = name
            seat.user_id = user_id
            if token:
                seat.token = token
            return True

    def reclaim_seat(self, sid: str, name: str, token: str | None = None,
                     user_id: str | None = None) -> bool:
        """Reprend le siège d'un joueur qui revient dans le salon.

        Priorité au jeton d'onglet : il désigne la même session même quand
        l'ancien sid est toujours attaché au siège, car la déconnexion n'est
        pas encore détectée (Safari en veille sur iOS ne ferme pas la
        WebSocket). Sans jeton, on retombe sur le prénom, mais uniquement si le
        siège est libre : on ne prend jamais la place d'un homonyme connecté.
        """
        with self.lock:
            if self.seat_of_sid(sid) is not None:
                return False
            if token:
                for seat in self.seats.values():
                    if seat.token and seat.token == token:
                        seat.sid = sid
                        seat.name = name
                        seat.user_id = user_id
                        return True
            for seat in self.seats.values():
                if seat.name == name and seat.sid is None:
                    seat.sid = sid
                    seat.user_id = user_id
                    return True
            return False

    def rebind_sid(self, seat_key, sid: str) -> None:
        """Reconnexion : on retrouve le même siège via le nom, on met juste à jour le sid."""
        with self.lock:
            seat = self.seats.get(seat_key)
            if seat is not None:
                seat.sid = sid

    def free_seat(self, seat_key) -> None:
        with self.lock:
            seat = self.seats.get(seat_key)
            if seat is not None:
                seat.sid = None
                seat.name = None
                seat.token = None
                seat.user_id = None

    def seat_of_sid(self, sid: str):
        with self.lock:
            for key, seat in self.seats.items():
                if seat.sid == sid:
                    return key
            return None


class RoomManager:
    def __init__(self):
        self._rooms: dict[str, Room] = {}
        self._lock = threading.RLock()

    def _generate_code(self, length: int = 4) -> str:
        while True:
            code = "".join(random.choice(CODE_ALPHABET) for _ in range(length))
            if code not in self._rooms:
                return code

    def create_room(self, visibility: str = "public", created_by: str | None = None) -> Room:
        with self._lock:
            code = self._generate_code()
            room = Room(code, visibility=visibility, created_by=created_by)
            self._rooms[code] = room
            return room

    def public_rooms(self) -> list[dict]:
        """Annuaire des salons publics, pour l'écran d'accueil.

        Un salon privé n'y figure jamais. Le résultat ne contient aucune main
        ni information de jeu : uniquement le remplissage et l'avancement.
        """
        with self._lock:
            candidates = [room for room in self._rooms.values() if room.visibility == "public"]
        listing = []
        for room in candidates:
            with room.lock:
                if room.game_session is None:
                    phase = "lobby"
                elif room.game_session.finished:
                    phase = "finished"
                else:
                    phase = "playing"
                listing.append({
                    "code": room.code,
                    "phase": phase,
                    "created_by": room.created_by,
                    "target_score": room.target_score,
                    "training_mode": room.training_mode,
                    "player_count": sum(1 for p in PLAYER_SEATS if room.seats[p].occupied),
                    "spectator_count": len(room.spectators),
                })
        # Les salons libres d'abord, puis ceux en partie ; code croissant ensuite.
        return sorted(listing, key=lambda r: (r["phase"] != "lobby", r["code"]))

    def get(self, code: str) -> Room | None:
        if not code:
            return None
        with self._lock:
            return self._rooms.get(code.upper())

    def all_rooms(self) -> list[Room]:
        """Copie de la liste des salons, pour un balayage sans retenir le verrou."""
        with self._lock:
            return list(self._rooms.values())

    def remove(self, code: str) -> None:
        with self._lock:
            self._rooms.pop(code.upper(), None)
