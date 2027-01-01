"""Mode entraînement : réglage du salon, solveur double-dummy et indice privé.

L'indice n'est calculé que pour un humain au trait, n'est envoyé qu'à son
siège, et un résultat périmé est jeté dès que la position publique change.
Les parties d'entraînement ne partent jamais dans l'historique (garde dans
auth.js).

Lancer depuis la racine : python -B -m unittest discover -s tests -p test_training_mode.py
"""

from dataclasses import replace
import json
import sys
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from belote.bidding import BidAction, BiddingState, Contract
from belote.cards import Card, ContractMode, Rank, Suit
from belote.dd import best_cards, card_values, is_available, lib_path
from belote.training_quiz import (
    CATEGORY_LABELS,
    QuizSnapshot,
    build_quiz,
    is_quiz_checkpoint,
    points_from_tricks,
    public_voids,
)
from belote.trick import TrickState, legal_cards
import game_session
from game_session import GameSession
from rooms import PLAYER_SEATS, Room, RoomManager
import serialize
import server


C = Card


def quiz_topic_subject(topic):
    if topic in ("points_our", "points_opponent"):
        return "points"
    if (topic in ("trumps_played", "trumps_remaining", "best_trump")
            or topic.startswith("trump_location_")):
        return "trump"
    if topic.startswith("best_suit_"):
        return "suit:" + topic[len("best_suit_"):]
    if topic.startswith("suit_played_"):
        return "suit:" + topic[len("suit_played_"):]
    if topic.startswith("suit_remaining_"):
        return "suit:" + topic[len("suit_remaining_"):]
    if topic.startswith("card_location_"):
        return "location"
    return topic


def quiz_topics_linked(first, second):
    return first != second and quiz_topic_subject(first) == quiz_topic_subject(second)


def seated_room(code="TRAIN") -> Room:
    room = Room(code)
    for seat in PLAYER_SEATS:
        room.take_seat(seat, f"sid-{seat}", f"Joueur {seat + 1}")
    return room


def prepare_training_context(session, atout=Suit.PIQUE):
    """Position de fin de donne : 2 cartes par joueur, siège 0 à l'entame."""
    hands = {
        0: [C(Rank.AS, Suit.COEUR), C(Rank.DIX, Suit.PIQUE)],
        1: [C(Rank.ROI, Suit.COEUR), C(Rank.VALET, Suit.PIQUE)],
        2: [C(Rank.DAME, Suit.COEUR), C(Rank.NEUF, Suit.PIQUE)],
        3: [C(Rank.HUIT, Suit.COEUR), C(Rank.SEPT, Suit.PIQUE)],
    }
    bidding = BiddingState(dealer=0)
    bidding.finished = True
    bidding.contract = Contract(player=0, team=0, points=80, suit=atout, is_capot=False)
    ctx = session.ctx
    ctx.phase = "trick"
    ctx.dealer = 0
    ctx.donne_number = 1
    ctx.hands = {p: list(cards) for p, cards in hands.items()}
    ctx.bidding_state = bidding
    ctx.current_trick = TrickState(leader=0, atout=atout)
    ctx.waiting_seat = 0
    ctx.waiting_kind = "card"
    ctx.pending_legal_cards = list(hands[0])
    ctx.tricks_won_this_donne = {0: 0, 1: 0}
    return hands, bidding.contract


class TrainingLobbyTests(unittest.TestCase):
    def test_training_mode_is_shared_locked_and_persisted_for_the_session(self):
        with patch.object(server, "rooms", RoomManager()), patch.object(server, "sid_info", {}):
            client = server.socketio.test_client(server.app)
            try:
                client.emit("create_room", {"name": "Zoé"})
                created = [m["args"][0] for m in client.get_received()
                           if m["name"] == "room_created"][-1]
                code = created["code"]
                room = server.rooms.get(code)
                self.assertFalse(room.training_mode)

                client.emit("set_training_mode", {"code": code, "training_mode": True})
                lobby = [m["args"][0] for m in client.get_received()
                         if m["name"] == "lobby_update"][-1]
                self.assertTrue(lobby["training_mode"])

                # Une valeur invalide est ignorée, sans changer le réglage.
                client.emit("set_training_mode", {"code": code, "training_mode": "oui"})
                lobby = [m["args"][0] for m in client.get_received()
                         if m["name"] == "lobby_update"][-1]
                self.assertTrue(lobby["training_mode"])

                # Partie lancée : le réglage est verrouillé.
                room.game_session = SimpleNamespace(finished=False)
                client.emit("set_training_mode", {"code": code, "training_mode": False})
                lobby = [m["args"][0] for m in client.get_received()
                         if m["name"] == "lobby_update"][-1]
                self.assertTrue(lobby["training_mode"])

                # La partie capture le réglage du salon au démarrage.
                room.game_session = None
                session = GameSession(room, target_score=1000)
                self.assertTrue(session.training_mode)
                self.assertTrue(session._build_common()["training_mode"])
            finally:
                client.disconnect()

    def test_training_games_are_excluded_from_recorded_history_in_both_frontends(self):
        root = Path(__file__).resolve().parents[1]
        for path in (root / "auth.js", root / "frontend-github-pages" / "auth.js"):
            source = path.read_text(encoding="utf-8")
            marker = "api.recordGameEnd = async function recordGameEnd(state) {"
            start = source.index(marker) + len(marker)
            body_start = source[start:start + 400]
            self.assertIn("if (!state || !state.game_over) return;", body_start)
            self.assertIn("if (state.training_mode) return;", body_start)


class TrainingDeckTests(unittest.TestCase):
    IMAGE = ("data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAAB"
             "CAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAusB9Y9ZJ8sAAAAASUVORK5CYII=")

    @staticmethod
    def events(client):
        return client.get_received()

    @staticmethod
    def latest(messages, name):
        found = [m["args"][0] for m in messages
                 if m["name"] == name and m.get("args")]
        return found[-1] if found else None

    def test_owner_uploads_sanitized_decks_and_lobby_shares_selection(self):
        image = self.IMAGE
        deck = {
            "id": "deck-1",
            "name": "  Mon jeu  ",
            "cards": {
                "VALET_TREFLE": {"name": "  Ilian  ", "image": image},
                "AS_PIQUE": {"name": "Zoé", "image": "data:image/svg+xml;base64,PHN2Zz4="},
                "DIX_COEUR": {"name": "", "image": image},
                "ROI_CARREAU": {"name": "   "},
                "INCONNU": {"name": "X"},
                "SEPT_COEUR": {"name": "A" * 40},
            },
        }
        payload = [
            deck,
            {"id": "deck-1", "name": "Doublon", "cards": {"AS_PIQUE": {"name": "Y"}}},
            {"id": "deck-vide", "name": "Vide", "cards": {}},
            {"id": "id interdit !", "name": "Invalide",
             "cards": {"AS_PIQUE": {"name": "Z"}}},
        ]
        owner_token = "jeton-proprietaire"
        with patch.object(server, "rooms", RoomManager()), \
                patch.object(server, "sid_info", {}):
            owner = server.socketio.test_client(server.app)
            guest = server.socketio.test_client(server.app)
            reconnected = None
            try:
                owner.emit("create_room", {"name": "Zoé", "token": owner_token})
                created = self.latest(self.events(owner), "room_created")
                code = created["code"]
                owner.emit("set_training_mode", {"code": code, "training_mode": True})
                self.events(owner)
                owner.emit("set_training_decks", {"code": code, "decks": payload})
                messages = self.events(owner)
                lobby = self.latest(messages, "lobby_update")
                self.assertEqual(lobby["training_decks"],
                                 [{"id": "deck-1", "name": "Mon jeu"}])
                self.assertTrue(lobby["is_owner"])
                broadcast = self.latest(messages, "training_deck_update")
                self.assertIsNone(broadcast["training_deck_id"])
                shared = broadcast["training_decks"][0]
                self.assertEqual(shared["name"], "Mon jeu")
                self.assertEqual(shared["cards"], {
                    "VALET_TREFLE": {"name": "Ilian", "image": image},
                    "AS_PIQUE": {"name": "Zoé"},
                    "DIX_COEUR": {"name": "", "image": image},
                    "SEPT_COEUR": {"name": "A" * 24},
                })

                guest.emit("join_lobby", {
                    "code": code, "name": "Max", "token": "autre-jeton",
                })
                guest_messages = self.events(guest)
                joined = self.latest(guest_messages, "lobby_joined")
                self.assertFalse(joined["is_owner"])
                self.assertEqual(joined["training_decks"], lobby["training_decks"])
                self.assertEqual(
                    self.latest(guest_messages, "training_deck_update")["training_decks"][0],
                    shared,
                )
                self.events(owner)

                # Un invité ne peut pas remplacer les jeux du propriétaire.
                guest.emit("set_training_decks", {"code": code, "decks": []})
                guest_messages = self.events(guest)
                self.assertIsNotNone(self.latest(guest_messages, "error_message"))
                self.assertEqual(server.rooms.get(code).training_decks[0]["id"], "deck-1")

                # Le choix est partagé ; un identifiant inconnu est ignoré.
                guest.emit("set_training_deck", {"code": code, "deck_id": "deck-1"})
                lobby = self.latest(self.events(guest), "lobby_update")
                self.assertEqual(lobby["training_deck_id"], "deck-1")
                guest.emit("set_training_deck", {"code": code, "deck_id": "absent"})
                lobby = self.latest(self.events(guest), "lobby_update")
                self.assertEqual(lobby["training_deck_id"], "deck-1")
                self.events(owner)

                # Aide couleur/valeur : réglage partagé, valeur invalide ignorée.
                guest.emit("set_training_deck_hints", {
                    "code": code, "training_deck_hints": True,
                })
                lobby = self.latest(self.events(guest), "lobby_update")
                self.assertTrue(lobby["training_deck_hints"])
                guest.emit("set_training_deck_hints", {
                    "code": code, "training_deck_hints": "oui",
                })
                lobby = self.latest(self.events(guest), "lobby_update")
                self.assertTrue(lobby["training_deck_hints"])
                self.events(owner)

                # Partie en cours : téléversement, sélection et aide verrouillés.
                room = server.rooms.get(code)
                room.game_session = SimpleNamespace(finished=False)
                owner.emit("set_training_decks", {"code": code, "decks": []})
                owner_messages = self.events(owner)
                self.assertIsNotNone(self.latest(owner_messages, "error_message"))
                self.assertEqual(room.training_deck_id, "deck-1")
                owner.emit("set_training_deck", {"code": code, "deck_id": None})
                self.events(owner)
                self.assertEqual(room.training_deck_id, "deck-1")
                owner.emit("set_training_deck_hints", {
                    "code": code, "training_deck_hints": False,
                })
                self.events(owner)
                self.assertTrue(room.training_deck_hints)
                room.game_session = None

                # Le propriétaire retrouve son rôle avec le même jeton d'onglet.
                reconnected = server.socketio.test_client(server.app)
                reconnected.emit("join_lobby", {
                    "code": code, "name": "Zoé", "token": owner_token,
                })
                rejoined = self.latest(self.events(reconnected), "lobby_joined")
                self.assertTrue(rejoined["is_owner"])
                self.assertTrue(rejoined["training_deck_hints"])

                # Retirer le jeu sélectionné ramène le salon sur « Normal ».
                reconnected.emit("set_training_decks", {"code": code, "decks": []})
                self.assertEqual(server.rooms.get(code).training_decks, [])
                self.assertIsNone(server.rooms.get(code).training_deck_id)
            finally:
                for client in (owner, guest, reconnected):
                    if client is not None:
                        client.disconnect()

    def test_selected_deck_is_snapshotted_only_for_training_games(self):
        deck = {
            "id": "deck-1",
            "name": "Mon jeu",
            "cards": {"VALET_TREFLE": {"name": "Ilian", "image": self.IMAGE}},
        }
        room = seated_room("DECKS")
        room.establish_owner("sid-0", "jeton")
        room.training_mode = True
        room.training_deck_hints = True
        self.assertTrue(room.set_training_decks([deck], actor_sid="sid-0"))
        self.assertFalse(room.set_training_decks([deck], actor_sid="sid-1"))
        self.assertTrue(room.set_training_deck("deck-1"))
        # Limite de 20 jeux conservée par le nettoyage serveur.
        many = [{"id": f"d{i}", "name": f"Jeu {i}",
                 "cards": {"AS_PIQUE": {"name": "A"}}} for i in range(25)]
        self.assertTrue(room.set_training_decks(many, actor_sid="sid-0"))
        self.assertEqual(len(room.training_decks), 20)
        self.assertIsNone(room.training_deck_id)
        self.assertTrue(room.set_training_decks([deck], actor_sid="sid-0"))
        self.assertTrue(room.set_training_deck("deck-1"))

        session = GameSession(room, target_score=1000)
        self.assertEqual(session.training_deck["id"], "deck-1")
        self.assertTrue(session.training_deck_hints)
        common = session._build_common()
        self.assertEqual(common["training_deck_id"], "deck-1")
        self.assertTrue(common["training_deck_hints"])
        self.assertNotIn("training_decks", common)
        self.assertNotIn("Ilian", json.dumps(common))
        room.training_decks[0]["cards"]["VALET_TREFLE"]["name"] = "Modifié"
        self.assertEqual(
            session.training_deck["cards"]["VALET_TREFLE"]["name"], "Ilian")

        # La partie verrouille les jeux du salon jusqu'à sa fin.
        room.game_session = session
        self.assertFalse(room.set_training_decks([], actor_sid="sid-0"))
        self.assertFalse(room.set_training_deck(None))
        self.assertFalse(room.set_training_deck_hints(False))
        self.assertEqual(room.training_deck_id, "deck-1")
        self.assertTrue(room.training_deck_hints)

        other = seated_room("NORMAL")
        other.training_mode = False
        other.training_deck_hints = True
        other.set_training_decks([deck])
        other.set_training_deck("deck-1")
        session_normal = GameSession(other, target_score=1000)
        self.assertIsNone(session_normal.training_deck)
        self.assertFalse(session_normal.training_deck_hints)
        normal_common = session_normal._build_common()
        self.assertIsNone(normal_common["training_deck_id"])
        self.assertFalse(normal_common["training_deck_hints"])

    def test_custom_deck_ui_and_face_hooks_exist_in_both_frontends(self):
        root = Path(__file__).resolve().parents[1]
        for base in (root, root / "frontend-github-pages"):
            with self.subTest(base=str(base)):
                html = (base / "index.html").read_text(encoding="utf-8")
                for marker in (
                    'id="btn-open-decks"', 'id="training-deck-row"',
                    'id="training-deck"', 'id="training-deck-hints"',
                    'id="btn-manage-decks"',
                    'id="screen-decks"', 'id="deck-list"',
                    'id="deck-cards-grid"', 'id="btn-deck-save"',
                    'id="btn-deck-new"', 'Mes decks',
                    'id="deck-games-panel"', 'id="mini-game-deck"',
                    'id="btn-game-names"', 'id="btn-game-reverse"',
                    'id="btn-game-duel"', 'id="deck-game-panel"',
                    'id="deck-game-stage"', 'id="deck-game-result"',
                    'id="btn-game-retry"', 'id="btn-game-result-back"',
                ):
                    self.assertIn(marker, html)
                header = html.split('<header class="site-header">', 1)[1].split(
                    "</header>", 1)[0]
                self.assertIn('id="btn-open-decks"', header)
                home_card = html.split('<div class="home-card">', 1)[1].split(
                    '<div id="public-card"', 1)[0]
                self.assertNotIn('id="btn-open-decks"', home_card)
                source = (base / "app.js").read_text(encoding="utf-8")
                for marker in (
                    "const DECKS_KEY",
                    "belote_custom_decks_v1",
                    "belote_custom_decks_v1_user_",
                    "belote_custom_decks_v1_migrated_",
                    "function customCardEntry",
                    "function applyCardFace",
                    "function openDecksScreen",
                    "function saveCurrentDeck",
                    "function deleteCurrentDeck",
                    "function syncDecksWithCloud",
                    "function imageFileToDataUrl",
                    "function renderMiniGameDeckSelect",
                    "function startMiniGame",
                    "function finishMiniGame",
                    "function pickMiniDuel",
                    "MINI_GAME_SECONDS = 30",
                    "MINI_DUEL_DELAY",
                    "mini-game-name-input",
                    "mini-deck-grid",
                    "is-correct",
                    "is-wrong",
                    "listCustomDecks",
                    "saveCustomDeck",
                    "deleteCustomDeck",
                    'socket.emit("set_training_decks"',
                    'socket.emit("set_training_deck"',
                    'socket.emit("set_training_deck_hints"',
                    'socket.on("training_deck_update"',
                    "activeDeckHints",
                    '"custom-face"',
                    '"pc-custom-img-box"',
                    '"pc-custom-name"',
                    '"pc-custom-hint"',
                ):
                    self.assertIn(marker, source)
                auth_source = (base / "auth.js").read_text(encoding="utf-8")
                for marker in (
                    'from("custom_decks")',
                    'onConflict: "user_id,deck_key"',
                    "listCustomDecks",
                    "saveCustomDeck",
                    "deleteCustomDeck",
                ):
                    self.assertIn(marker, auth_source)
                css = (base / "style.css").read_text(encoding="utf-8")
                for marker in (
                    ".header-menu", ".playing-card.custom-face",
                    ".pc-custom-face", ".pc-custom-img-box",
                    ".pc-custom-img", ".pc-custom-name",
                    ".pc-custom-hint",
                    "#screen-decks", ".deck-cards-grid",
                    ".decks-sidebar-panel", ".deck-games-panel",
                    ".deck-game-panel", ".mini-deck-grid",
                    ".mini-game-prompt-card", ".mini-game-duel-card",
                    ".deck-game-result",
                ):
                    self.assertIn(marker, css)
        migration = (root / "supabase" / "migrations" /
                     "20261230160440_custom_decks.sql").read_text(encoding="utf-8")
        for marker in (
            "create table if not exists public.custom_decks",
            "enable row level security",
            'create policy "custom_decks_select_own"',
            'create policy "custom_decks_insert_own"',
            'create policy "custom_decks_update_own"',
            'create policy "custom_decks_delete_own"',
            "validate_custom_deck",
            ">= 20",
        ):
            self.assertIn(marker, migration)
        setup = (root / "supabase" / "setup.sql").read_text(encoding="utf-8")
        self.assertIn("create table if not exists public.custom_decks", setup)


class TrainingQuizSessionTests(unittest.TestCase):
    @staticmethod
    def wait_until(predicate, timeout=5):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if predicate():
                return True
            time.sleep(0.01)
        return False

    def build_auto_quiz_session(self, room, target_score=100000):
        session = GameSession(room, target_score=target_score)
        session.sleep = lambda *_: None
        actions = [BidAction.enchere(80, Suit.PIQUE)] + [BidAction.passe()] * 3
        for player in session.players.values():
            player.choose_bid = lambda hand, bidding, legal: actions[len(bidding.history)]
            player.choose_card = lambda hand, trick, legal: legal[0]
        return session

    def test_quiz_pauses_each_trick_privately_without_revealing_until_game_end(self):
        room = Room("QUIZ")
        room.training_mode = True
        room.take_seat(0, "sid-0", "Joueuse")
        room.take_seat("board", "sid-board", "Plateau")
        room.add_spectator("sid-spec", "Visiteur")
        session = self.build_auto_quiz_session(room, target_score=80)
        emitted = {}

        class FakeSocketIO:
            def emit(self, event, payload=None, **kwargs):
                if event == "state_update":
                    emitted[kwargs.get("to")] = payload

        thread = threading.Thread(target=session.run, daemon=True)
        seen_tricks = set()
        answered = []
        with patch.object(game_session, "socketio", FakeSocketIO()), \
                patch.object(game_session, "find_claim", return_value=None):
            thread.start()
            try:
                deadline = time.time() + 10
                while time.time() < deadline:
                    with session._lock:
                        active = session._quiz
                        phase = session.ctx.phase
                        finished = session.finished
                    if phase == "game_end" and finished:
                        break
                    if active is None:
                        time.sleep(0.005)
                        continue
                    # Pause après un pli : aucun tour de carte ni horloge active.
                    self.assertEqual(session.ctx.phase, "trick")
                    self.assertEqual(session.ctx.waiting_kind, None)
                    self.assertEqual(session.ctx.turn_deadline, None)
                    with session._lock:
                        state = session._quiz["seats"][0]
                        questions = list(state["questions"])
                        quiz_id = session._quiz["id"]
                        trick = state["trick"]
                        donne_number = state["donne_number"]
                        before = len(session._quiz_history[0])
                    self.assertIn(trick, (3, 4, 5, 6, 7))
                    self.assertEqual(session.ctx.donne_number, donne_number)
                    seen_tricks.add(trick)
                    self.assertIn(len(questions), (1, 2))
                    self.assertEqual(len({q.topic for q in questions}), len(questions))
                    if len(questions) == 2:
                        self.assertTrue(quiz_topics_linked(
                            questions[0].topic, questions[1].topic))

                    common = session._build_common()
                    self.assertNotIn("training_quiz", common)
                    self.assertNotIn("training_quiz_recap", common)
                    emitted.clear()
                    session.broadcast()
                    own = emitted["sid-0"]
                    for sid in ("sid-board", "sid-spec"):
                        self.assertNotIn("training_quiz", emitted[sid])
                        self.assertNotIn("training_quiz_recap", emitted[sid])
                    other = session._build_for_player(common, 1)
                    self.assertNotIn("training_quiz", other)
                    self.assertNotIn("training_quiz_recap", other)
                    self.assertNotIn("training_quiz_recap", own)
                    quiz = own["training_quiz"]
                    self.assertEqual(quiz["stage"], "question")
                    self.assertEqual((quiz["index"], quiz["total"]), (1, len(questions)))
                    self.assertEqual(quiz["trick"], trick)

                    for index, internal in enumerate(questions, start=1):
                        payload = session._build_for_player(common, 0)["training_quiz"]
                        self.assertEqual((payload["index"], payload["total"]),
                                         (index, len(questions)))
                        self.assertNotIn("feedback", payload)
                        self.assertNotIn("summary", payload)
                        question = payload["question"]
                        self.assertEqual(set(question), {
                            "id", "category", "category_label", "prompt", "options",
                        })
                        self.assertTrue(all(set(option) == {"key", "label"}
                                            for option in question["options"]))
                        for secret in ("correct_key", "accepted_keys", "explanation",
                                       "mode", "tolerance"):
                            self.assertNotIn(secret, question)
                        self.assertNotIn("À ton avis", question["prompt"])
                        self.assertNotEqual(question["category"], "opinion")
                        options = [option["key"] for option in question["options"]]
                        if index == 1:
                            key = internal.correct_key
                            self.assertIn(key, options)
                            self.assertFalse(session.submit_quiz_answer(
                                0, "autre-quiz", question["id"], key))
                            self.assertFalse(session.submit_quiz_answer(
                                0, quiz_id, "q-inconnue", key))
                            self.assertFalse(session.submit_quiz_answer(
                                0, quiz_id, question["id"], "option-inconnue"))
                            self.assertTrue(session.submit_quiz_answer(
                                0, quiz_id, question["id"], key))
                            self.assertFalse(session.submit_quiz_answer(
                                0, quiz_id, question["id"], key))
                            answered.append((trick, True))
                        else:
                            self.assertTrue(session.skip_quiz(0, quiz_id))
                            self.assertFalse(session.skip_quiz(0, quiz_id))
                            answered.append((trick, False))
                        if index < len(questions):
                            next_quiz = session._build_for_player(
                                session._build_common(), 0)["training_quiz"]
                            self.assertEqual((next_quiz["index"], next_quiz["total"]),
                                             (index + 1, len(questions)))
                            self.assertEqual(next_quiz["stage"], "question")
                            self.assertNotIn("correct_key", next_quiz["question"])
                            self.assertNotIn("explanation", next_quiz["question"])
                    with session._lock:
                        history = list(session._quiz_history[0])
                    self.assertEqual(len(history), before + len(questions))
                    self.assertTrue(history[-len(questions)]["correct"])
                    if len(questions) == 2:
                        self.assertTrue(history[-1]["skipped"])

                self.assertTrue(session.finished)
                self.assertEqual(session.ctx.phase, "game_end")
                self.assertEqual(seen_tricks, {3, 4, 5, 6, 7})
                # Le bilan n'apparaît qu'à la fin de la partie et reste privé.
                common = session._build_common()
                self.assertNotIn("training_quiz_recap", common)
                self.assertNotIn("training_quiz_recap",
                                 session._build_for_player(common, 1))
                recap = session._build_for_player(common, 0)["training_quiz_recap"]
                self.assertEqual(recap["total"], len(answered))
                self.assertEqual(recap["score"]["total"], len(answered))
                correct_count = sum(1 for _trick, correct in answered if correct)
                self.assertEqual(recap["score"]["correct"], correct_count)
                self.assertEqual(recap["score"]["skipped"], len(answered) - correct_count)
                self.assertEqual([item["trick"] for item in recap["items"]],
                                 [trick for trick, _correct in answered])
                for item in recap["items"]:
                    self.assertEqual(item["deal_number"], 1)
                    self.assertTrue(item["correct_answer"])
                    self.assertTrue(item["explanation"])
                emitted.clear()
                session.broadcast()
                self.assertIn("training_quiz_recap", emitted["sid-0"])
                for sid in ("sid-board", "sid-spec"):
                    self.assertNotIn("training_quiz_recap", emitted[sid])

                # Rejouer la manche retire aussi ses questions du bilan.
                self.assertTrue(session.request_replay(0))
                self.assertTrue(self.wait_until(
                    lambda: session._quiz is not None
                    and session.ctx.donne_number > 1))
                with session._lock:
                    self.assertEqual(session._quiz_history[0], [])
                self.assertNotIn("training_quiz_recap",
                                 session._build_for_player(session._build_common(), 0))
            finally:
                session.stop()
                thread.join(2)
        self.assertFalse(thread.is_alive())


class TrainingQuizUiTests(unittest.TestCase):
    def test_quiz_overlay_and_events_exist_in_both_frontends(self):
        root = Path(__file__).resolve().parents[1]
        for base in (root, root / "frontend-github-pages"):
            with self.subTest(base=str(base)):
                html = (base / "index.html").read_text(encoding="utf-8")
                self.assertIn('id="training-quiz"', html)
                self.assertIn('id="training-quiz-content"', html)
                source = (base / "app.js").read_text(encoding="utf-8")
                for marker in (
                    "function renderTrainingQuiz",
                    "trainingQuizSummaryHtml",
                    "state.training_quiz",
                    "state.training_quiz_recap",
                    'socket.emit("training_quiz_answer"',
                    'socket.emit("training_quiz_skip"',
                    'id="training-quiz-confirm"',
                    'id="training-quiz-skip"',
                    'id="training-quiz-close"',
                    'id="btn-quiz-recap"',
                ):
                    self.assertIn(marker, source)
                for removed in ("training_quiz_next", 'id="training-quiz-next"'):
                    self.assertNotIn(removed, source)
                css = (base / "style.css").read_text(encoding="utf-8")
                self.assertIn("#training-quiz", css)
                self.assertIn(".training-quiz-option", css)


class TrainingReplayTests(unittest.TestCase):
    def build_auto_session(self, target_score):
        room = Room("REPLAY")
        room.training_mode = True
        room.take_seat(0, "sid-0", "Joueuse")
        session = GameSession(room, target_score=target_score)
        session.sleep = lambda *_: None
        # Ces parcours ciblent le rejeu de manche : neutraliser la pause QCM
        # du mode entraînement (couverte par les tests dédiés du quiz).
        session.run_training_quiz_checkpoint = lambda *args, **kwargs: None
        actions = [BidAction.enchere(80, Suit.PIQUE)] + [BidAction.passe()] * 3
        for player in session.players.values():
            player.choose_bid = lambda hand, bidding, legal: actions[len(bidding.history)]
            player.choose_card = lambda hand, trick, legal: legal[0]
        return session

    @staticmethod
    def wait_until(predicate, timeout=5):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if predicate():
                return True
            time.sleep(0.01)
        return False

    @staticmethod
    def snapshot_hands(log):
        return {p: list(cards) for p, cards in log.initial_hands.items()}

    def test_replay_reuses_same_cards_and_dealer_without_doubling_the_score(self):
        session = self.build_auto_session(target_score=1000)
        thread = threading.Thread(target=session.run, daemon=True)
        thread.start()
        try:
            self.assertTrue(self.wait_until(lambda: session.ctx.phase == "donne_end"))
            first = session.game.donne_logs[-1]
            first_hands = self.snapshot_hands(first)
            first_number = session.ctx.donne_number
            first_scores = dict(session.game.cumulative_scores)

            # Seul un siège humain occupé peut demander le rejeu.
            self.assertFalse(session.request_replay(1))
            self.assertTrue(session.request_replay(0))
            self.assertFalse(session.request_replay(0))

            self.assertTrue(self.wait_until(
                lambda: session.ctx.phase == "donne_end"
                and session.ctx.donne_number > first_number))
            replayed = session.game.donne_logs[-1]
            self.assertEqual(self.snapshot_hands(replayed), first_hands)
            self.assertEqual(replayed.dealer, first.dealer)
            self.assertEqual(len(session.game.donne_logs), 1)
            self.assertEqual(session.game.cumulative_scores, first_scores)
            self.assertEqual(len(session._build_common()["completed_deals"]), 1)
        finally:
            session.stop()
            thread.join(2)
        self.assertFalse(thread.is_alive())

    def test_replay_is_available_from_the_final_recap_in_training_mode(self):
        session = self.build_auto_session(target_score=80)
        thread = threading.Thread(target=session.run, daemon=True)
        thread.start()
        try:
            self.assertTrue(self.wait_until(
                lambda: session.ctx.phase == "game_end" and session.finished))
            first = session.game.donne_logs[-1]
            first_hands = self.snapshot_hands(first)
            first_number = session.ctx.donne_number
            first_scores = dict(session.game.cumulative_scores)

            self.assertTrue(session.request_replay(0))
            self.assertTrue(self.wait_until(
                lambda: session.ctx.phase == "game_end" and session.finished
                and session.ctx.donne_number > first_number))
            self.assertEqual(self.snapshot_hands(session.game.donne_logs[-1]), first_hands)
            self.assertEqual(session.game.donne_logs[-1].dealer, first.dealer)
            self.assertEqual(len(session.game.donne_logs), 1)
            self.assertEqual(session.game.cumulative_scores, first_scores)
            common = session._build_common()
            self.assertTrue(common["game_over"])
            self.assertTrue(common["final_donne"])
        finally:
            session.stop()
            thread.join(2)
        self.assertFalse(thread.is_alive())

    def test_replay_button_is_training_only_in_both_frontends(self):
        root = Path(__file__).resolve().parents[1]
        for path in (root / "app.js", root / "frontend-github-pages" / "app.js"):
            source = path.read_text(encoding="utf-8")
            self.assertIn("recapState.training_mode && Number.isInteger(recapState.your_seat)", source)
            self.assertIn('id="btn-replay-deal"', source)
            self.assertIn("Rejouer la manche", source)
            self.assertIn('socket.emit("replay_deal"', source)


class TrainingSolverLibraryTests(unittest.TestCase):
    def test_solver_library_is_packaged_for_supported_platforms(self):
        # Les binaires Windows et Linux sont versionnés : un déploiement ne doit
        # pas se contenter de passer les tests solveur par simple absence de
        # bibliothèque (le mode entraînement resterait alors inutilisable).
        if sys.platform.startswith(("win", "linux")):
            self.assertTrue(lib_path().is_file(), lib_path())
            self.assertTrue(is_available(), lib_path())


@unittest.skipUnless(is_available(), "bibliothèque double-dummy absente")
class TrainingSolverTests(unittest.TestCase):
    def test_solver_respects_contract_modes_points_and_ties(self):
        # Dernier pli, une carte chacun : les valeurs incluent le dix de der
        # et suivent les barèmes couleur / SA / TA.
        last = {
            0: [C(Rank.AS, Suit.PIQUE)],
            1: [C(Rank.DIX, Suit.PIQUE)],
            2: [C(Rank.ROI, Suit.PIQUE)],
            3: [C(Rank.DAME, Suit.PIQUE)],
        }
        self.assertEqual(card_values(last, Suit.PIQUE, leader=0)[C(Rank.AS, Suit.PIQUE)], 38)
        self.assertEqual(card_values(last, ContractMode.SANS_ATOUT, leader=0)[C(Rank.AS, Suit.PIQUE)], 46)
        self.assertEqual(card_values(last, ContractMode.TOUT_ATOUT, leader=0)[C(Rank.AS, Suit.PIQUE)], 26)
        # Mode capot : le dernier pli vaut 5 (quatre cartes + bonus).
        self.assertEqual(card_values(last, Suit.PIQUE, leader=0,
                                      tricks_only=True)[C(Rank.AS, Suit.PIQUE)], 5)

        # Même main : le dix de pique l'emporte à l'atout et en TA, tandis
        # qu'en SA l'as de cœur (19 points) à égalité avec le dix complète.
        hands = {
            0: [C(Rank.AS, Suit.COEUR), C(Rank.DIX, Suit.PIQUE)],
            1: [C(Rank.ROI, Suit.COEUR), C(Rank.VALET, Suit.PIQUE)],
            2: [C(Rank.DAME, Suit.COEUR), C(Rank.NEUF, Suit.PIQUE)],
            3: [C(Rank.HUIT, Suit.COEUR), C(Rank.SEPT, Suit.PIQUE)],
        }
        self.assertEqual(best_cards(hands, Suit.PIQUE, leader=0),
                         [C(Rank.DIX, Suit.PIQUE)])
        self.assertEqual(best_cards(hands, ContractMode.TOUT_ATOUT, leader=0),
                         [C(Rank.DIX, Suit.PIQUE)])
        self.assertEqual(set(best_cards(hands, ContractMode.SANS_ATOUT, leader=0)),
                         {C(Rank.AS, Suit.COEUR), C(Rank.DIX, Suit.PIQUE)})

    def test_solver_legal_cards_match_python_rules_with_trick_in_progress(self):
        # Le 10 de pique est entamé. En TA, le siège 1 doit monter avec l'as
        # (le 7 est interdit) ; en SA, il peut fournir l'as ou le 7.
        hands = {
            0: [C(Rank.NEUF, Suit.COEUR)],
            1: [C(Rank.AS, Suit.PIQUE), C(Rank.SEPT, Suit.PIQUE)],
            2: [C(Rank.ROI, Suit.COEUR), C(Rank.HUIT, Suit.TREFLE)],
            3: [C(Rank.DAME, Suit.CARREAU), C(Rank.NEUF, Suit.TREFLE)],
        }
        plays = [(0, C(Rank.DIX, Suit.PIQUE))]
        for atout in (Suit.PIQUE, ContractMode.SANS_ATOUT, ContractMode.TOUT_ATOUT):
            with self.subTest(atout=atout):
                expected = legal_cards(hands[1], plays, atout, 1)
                values = card_values(hands, atout, plays=plays, leader=0)
                self.assertEqual(set(values), set(expected))
                self.assertTrue(best_cards(hands, atout, plays=plays, leader=0,
                                           legal_cards=expected))
        self.assertEqual(
            set(card_values(hands, ContractMode.TOUT_ATOUT, plays=plays, leader=0)),
            {C(Rank.AS, Suit.PIQUE)},
        )


class TrainingHintTests(unittest.TestCase):
    def build_session(self, training_mode=True):
        room = seated_room()
        room.training_mode = training_mode
        room.take_seat("board", "sid-board", "Plateau")
        room.add_spectator("sid-spec", "Visiteur")
        session = GameSession(room, target_score=1000)
        hands, contract = prepare_training_context(session)
        return room, session, hands, contract

    def test_hint_is_precomputed_private_and_reset_with_the_position(self):
        room, session, hands, contract = self.build_session()
        started = threading.Event()
        release = threading.Event()
        calls = []

        def fake_solve(all_hands, atout, plays=(), leader=0, legal_cards=None,
                       tricks_only=False):
            calls.append({
                "hands": {p: list(cards) for p, cards in all_hands.items()},
                "atout": atout,
                "plays": list(plays),
                "leader": leader,
                "legal": list(legal_cards or ()),
                "tricks_only": tricks_only,
            })
            started.set()
            release.wait(2)
            return list(legal_cards[:2])

        emitted = {}

        class FakeSocketIO:
            def emit(self, event, payload=None, **kwargs):
                if event == "state_update":
                    emitted[kwargs.get("to")] = payload

        try:
            with patch.object(game_session, "solve_best_cards", side_effect=fake_solve), \
                    patch.object(game_session, "socketio", FakeSocketIO()):
                session._prepare_training_hint(0)
                self.assertTrue(started.wait(1))

                # Avant la fin du calcul, le siège au trait voit un indice en attente.
                common = session._build_common()
                pending = session._build_for_player(common, 0)
                self.assertEqual(pending["training_hint"], {"status": "pending", "cards": []})
                self.assertEqual(calls[-1]["atout"], Suit.PIQUE)
                self.assertEqual(calls[-1]["plays"], [])
                self.assertEqual(calls[-1]["leader"], 0)
                self.assertEqual(set(calls[-1]["legal"]), set(hands[0]))
                self.assertEqual({p: list(c) for p, c in hands.items()}, calls[-1]["hands"])

                release.set()
                deadline = time.time() + 2
                while time.time() < deadline:
                    with session._lock:
                        if session._hint_status == "ready":
                            break
                    time.sleep(0.01)
                with session._lock:
                    self.assertEqual(session._hint_status, "ready")

                # Le joueur au trait reçoit ses cartes ; les autres sièges, le
                # plateau et les spectateurs n'ont jamais de champ d'indice.
                emitted.clear()
                session.broadcast()
                own = emitted["sid-0"]
                expected_ids = [serialize.card_id(c) for c in hands[0]]
                self.assertEqual(own["training_hint"],
                                 {"status": "ready", "cards": expected_ids})
                self.assertTrue(all(emitted[sid]["your_turn"] is False
                                    for sid in ("sid-1", "sid-2", "sid-3")))
                for sid in ("sid-1", "sid-2", "sid-3", "sid-board", "sid-spec"):
                    self.assertNotIn("training_hint", emitted[sid])
                self.assertNotIn("training_hint", common)

                # Position suivante : le siège 0 a joué, le siège 1 est au trait.
                # L'ancien indice disparaît et un nouvel indice est calculé.
                old_key = session._hint_key
                old_generation = session._hint_generation
                played = hands[0][0]
                session.ctx.hands[0] = [c for c in hands[0] if c != played]
                session.ctx.current_trick.play(0, played)
                session.ctx.waiting_seat = 1
                session.ctx.pending_legal_cards = legal_cards(
                    hands[1], [(0, played)], Suit.PIQUE, 1)
                session._prepare_training_hint(1)
                deadline = time.time() + 2
                while time.time() < deadline:
                    with session._lock:
                        if (session._hint_status == "ready"
                                and session._hint_key != old_key):
                            break
                    time.sleep(0.01)
                common = session._build_common()
                self.assertNotIn("training_hint", session._build_for_player(common, 0))
                new_hint = session._build_for_player(common, 1)["training_hint"]
                self.assertEqual(new_hint["status"], "ready")
                self.assertEqual(new_hint["cards"], [serialize.card_id(hands[1][0])])

                # Un résultat lent arrivé après le changement de position est jeté.
                emitted.clear()
                session._compute_training_hint(
                    old_key, old_generation, 0, {p: list(c) for p, c in hands.items()},
                    Suit.PIQUE, False, [], 0, list(hands[0]),
                )
                self.assertEqual(emitted, {})
                with session._lock:
                    self.assertEqual(session._hint_status, "ready")
                    self.assertEqual(session._hint_cards, [serialize.card_id(hands[1][0])])
        finally:
            release.set()

    def test_capot_hint_asks_solver_for_trick_count(self):
        _room, session, _hands, contract = self.build_session()
        contract.is_capot = True
        calls = []

        def fake_solve(all_hands, atout, plays=(), leader=0, legal_cards=None,
                       tricks_only=False):
            calls.append(tricks_only)
            return [legal_cards[0]]

        class FakeSocketIO:
            def emit(self, *args, **kwargs):
                pass

        with patch.object(game_session, "solve_best_cards", side_effect=fake_solve), \
                patch.object(game_session, "socketio", FakeSocketIO()):
            session._prepare_training_hint(0)
            deadline = time.time() + 2
            while time.time() < deadline:
                with session._lock:
                    if session._hint_status == "ready":
                        break
                time.sleep(0.01)
        self.assertEqual(calls, [True])
        with session._lock:
            self.assertEqual(session._hint_status, "ready")

    def test_hint_is_absent_outside_training_mode(self):
        _room, session, _hands, _contract = self.build_session(training_mode=False)

        def must_not_solve(*args, **kwargs):
            raise AssertionError("le solveur ne doit pas être appelé hors entraînement")

        with patch.object(game_session, "solve_best_cards", side_effect=must_not_solve):
            session._prepare_training_hint(0)
        with session._lock:
            self.assertEqual(session._hint_status, "none")
        common = session._build_common()
        self.assertFalse(common["training_mode"])
        self.assertNotIn("training_hint", session._build_for_player(common, 0))


def training_quiz_deal():
    """Donne cohérente de sept plis (atout Pique) pour les tests du quiz."""
    tricks = (
        ((0, C(Rank.ROI, Suit.TREFLE)), (1, C(Rank.DAME, Suit.TREFLE)),
         (2, C(Rank.DIX, Suit.TREFLE)), (3, C(Rank.VALET, Suit.TREFLE))),
        ((2, C(Rank.NEUF, Suit.TREFLE)), (3, C(Rank.DIX, Suit.PIQUE)),
         (0, C(Rank.SEPT, Suit.TREFLE)), (1, C(Rank.VALET, Suit.PIQUE))),
        ((1, C(Rank.ROI, Suit.COEUR)), (2, C(Rank.HUIT, Suit.TREFLE)),
         (3, C(Rank.DAME, Suit.COEUR)), (0, C(Rank.HUIT, Suit.COEUR))),
        ((1, C(Rank.DAME, Suit.CARREAU)), (2, C(Rank.HUIT, Suit.CARREAU)),
         (3, C(Rank.NEUF, Suit.PIQUE)), (0, C(Rank.AS, Suit.PIQUE))),
        ((3, C(Rank.NEUF, Suit.COEUR)), (0, C(Rank.VALET, Suit.COEUR)),
         (1, C(Rank.AS, Suit.CARREAU)), (2, C(Rank.SEPT, Suit.CARREAU))),
        ((0, C(Rank.SEPT, Suit.PIQUE)), (1, C(Rank.HUIT, Suit.PIQUE)),
         (2, C(Rank.AS, Suit.TREFLE)), (3, C(Rank.ROI, Suit.PIQUE))),
        ((3, C(Rank.DAME, Suit.PIQUE)), (0, C(Rank.AS, Suit.COEUR)),
         (1, C(Rank.NEUF, Suit.CARREAU)), (2, C(Rank.DIX, Suit.CARREAU))),
    )
    winners = (2, 1, 1, 3, 0, 3, 3)
    final_hands = {
        0: (C(Rank.DIX, Suit.COEUR),),
        1: (C(Rank.VALET, Suit.CARREAU),),
        2: (C(Rank.ROI, Suit.CARREAU),),
        3: (C(Rank.SEPT, Suit.COEUR),),
    }
    return tricks, winners, final_hands


def training_quiz_snapshot(checkpoint, *, viewer=0, atout=Suit.PIQUE,
                           donne_number=2, belote_announcements=(),
                           tricks=None, trick_winners=None):
    all_tricks, all_winners, final_hands = training_quiz_deal()
    if tricks is None:
        tricks = all_tricks[:checkpoint]
    if trick_winners is None:
        trick_winners = all_winners[:checkpoint]
    later = all_tricks[len(tricks):]
    hands = {}
    for seat in range(4):
        cards = list(final_hands[seat])
        for trick in later:
            cards.extend(card for played, card in trick if played == seat)
        hands[seat] = tuple(cards)
    return QuizSnapshot(
        viewer=viewer,
        hands=hands,
        tricks=tuple(tuple(trick) for trick in tricks),
        trick_winners=tuple(trick_winners),
        atout=atout,
        checkpoint=checkpoint,
        donne_number=donne_number,
        belote_announcements=tuple(belote_announcements),
    )


def belote_localization_snapshot(viewer=0, swap_hidden=False):
    """Trois plis où le siège 3 a annoncé le roi de pique et garde la dame."""
    tricks = (
        ((0, C(Rank.ROI, Suit.COEUR)), (1, C(Rank.DAME, Suit.COEUR)),
         (2, C(Rank.VALET, Suit.COEUR)), (3, C(Rank.NEUF, Suit.COEUR))),
        ((0, C(Rank.VALET, Suit.PIQUE)), (1, C(Rank.NEUF, Suit.PIQUE)),
         (2, C(Rank.AS, Suit.PIQUE)), (3, C(Rank.ROI, Suit.PIQUE))),
        ((0, C(Rank.AS, Suit.CARREAU)), (1, C(Rank.ROI, Suit.CARREAU)),
         (2, C(Rank.DAME, Suit.CARREAU)), (3, C(Rank.DIX, Suit.PIQUE))),
    )
    hands = {
        0: (C(Rank.SEPT, Suit.PIQUE), C(Rank.AS, Suit.COEUR),
            C(Rank.DIX, Suit.COEUR), C(Rank.HUIT, Suit.COEUR),
            C(Rank.SEPT, Suit.COEUR)),
        1: (C(Rank.HUIT, Suit.PIQUE), C(Rank.VALET, Suit.CARREAU),
            C(Rank.DIX, Suit.CARREAU), C(Rank.NEUF, Suit.CARREAU),
            C(Rank.HUIT, Suit.CARREAU)),
        2: (C(Rank.SEPT, Suit.CARREAU), C(Rank.ROI, Suit.TREFLE),
            C(Rank.DAME, Suit.TREFLE), C(Rank.VALET, Suit.TREFLE),
            C(Rank.DIX, Suit.TREFLE)),
        3: (C(Rank.DAME, Suit.PIQUE), C(Rank.NEUF, Suit.TREFLE),
            C(Rank.HUIT, Suit.TREFLE), C(Rank.SEPT, Suit.TREFLE),
            C(Rank.AS, Suit.TREFLE)),
    }
    if swap_hidden:
        hands[1], hands[2] = hands[2], hands[1]
    return QuizSnapshot(
        viewer=viewer,
        hands=hands,
        tricks=tricks,
        trick_winners=(0, 0, 3),
        atout=Suit.PIQUE,
        checkpoint=3,
        donne_number=1,
        belote_announcements=(
            {"seat": 3, "suit": "PIQUE", "card_id": "ROI_PIQUE"},
        ),
    )


class TrainingQuizModuleTests(unittest.TestCase):
    def test_quiz_shape_is_public_valid_and_adapts_to_modes(self):
        self.assertEqual([t for t in range(1, 10) if is_quiz_checkpoint(t)],
                         [3, 4, 5, 6, 7])
        lengths = set()
        for checkpoint in (3, 4, 5, 6, 7):
            for atout in (Suit.PIQUE, ContractMode.SANS_ATOUT,
                          ContractMode.TOUT_ATOUT):
                for donne_number in range(1, 7):
                    with self.subTest(checkpoint=checkpoint, atout=atout,
                                      donne_number=donne_number):
                        snapshot = training_quiz_snapshot(
                            checkpoint, viewer=checkpoint % 4, atout=atout,
                            donne_number=donne_number)
                        questions = build_quiz(snapshot)
                        lengths.add(len(questions))
                        self.assertIn(len(questions), (1, 2))
                        self.assertEqual(
                            [q.id for q in questions],
                            [f"q{i}" for i in range(1, len(questions) + 1)],
                        )
                        topics = [q.topic for q in questions]
                        self.assertEqual(len(set(topics)), len(topics))
                        if len(questions) == 2:
                            self.assertTrue(quiz_topics_linked(*topics))
                        for question in questions:
                            options_keys = [option.key for option in question.options]
                            self.assertEqual(len(options_keys), len(set(options_keys)))
                            self.assertGreaterEqual(len(options_keys), 3)
                            self.assertIn(question.category, CATEGORY_LABELS)
                            self.assertNotIn(question.category, ("opinion", "estimation"))
                            self.assertNotIn("À ton avis", question.prompt)
                            self.assertIn(question.correct_key, options_keys)
                            self.assertIn(question.correct_key, question.accepted_keys)
                            self.assertTrue(question.accepted_keys <= set(options_keys))
                            self.assertTrue(question.prompt)
                            self.assertTrue(question.explanation)
                            self.assertEqual(
                                question.correct_labels(),
                                [o.label for o in question.options
                                 if o.key in question.accepted_keys],
                            )
                        if not isinstance(atout, Suit):
                            self.assertFalse(any("atout" in q.prompt for q in questions))
        self.assertEqual(lengths, {1, 2})

    def test_points_tolerance_and_spacing_follow_checkpoint(self):
        cases = (
            (3, 2, 10, "tolerance"), (4, 1, 5, "tolerance"),
            (5, 4, 5, "tolerance"), (6, 3, 0, "exact"), (7, 2, 0, "exact"),
        )
        for checkpoint, donne_number, tolerance, mode in cases:
            with self.subTest(checkpoint=checkpoint):
                snapshot = training_quiz_snapshot(
                    checkpoint, viewer=0, donne_number=donne_number)
                questions = build_quiz(snapshot)
                points_question = next(q for q in questions
                                       if q.topic == "points_our")
                points = points_from_tricks(
                    snapshot.tricks, snapshot.trick_winners, snapshot.atout)
                expected = points[0]
                self.assertEqual(points_question.mode, mode)
                self.assertEqual(points_question.tolerance, tolerance)
                self.assertEqual(points_question.correct_key, str(expected))
                self.assertEqual(points_question.accepted_keys, {str(expected)})
                if tolerance:
                    self.assertIn(f"±{tolerance}", points_question.prompt)
                else:
                    self.assertIn("valeur exacte", points_question.prompt)
                values = sorted(int(option.key)
                                for option in points_question.options)
                minimum_gap = 2 * tolerance if tolerance else 5
                self.assertTrue(all(b - a >= minimum_gap
                                    for a, b in zip(values, values[1:])))
                for option in points_question.options:
                    if abs(int(option.key) - expected) <= tolerance:
                        self.assertTrue(points_question.is_correct(option.key))
                    else:
                        self.assertFalse(points_question.is_correct(option.key))
        snapshot = training_quiz_snapshot(3, viewer=0, donne_number=6)
        points = points_from_tricks(
            snapshot.tricks, snapshot.trick_winners, snapshot.atout)
        questions = build_quiz(snapshot)
        self.assertEqual([q.topic for q in questions],
                         ["points_our", "points_opponent"])
        opponent = questions[1]
        self.assertEqual(opponent.correct_key, str(points[1]))
        self.assertIn("équipe adverse", opponent.prompt)

    def test_deduction_from_public_voids(self):
        snapshot = training_quiz_snapshot(3, viewer=0, donne_number=3)
        voids = public_voids(snapshot.tricks)
        self.assertEqual(voids[1], {Suit.TREFLE})
        self.assertEqual(voids[3], {Suit.TREFLE})
        self.assertNotIn(Suit.TREFLE, voids[2])
        questions = build_quiz(snapshot)
        self.assertEqual([q.category for q in questions], ["deduction"])
        location = questions[0]
        self.assertEqual(location.topic, "card_location_AS_TREFLE")
        self.assertEqual(location.mode, "deduction")
        self.assertEqual(location.correct_key, "2")
        self.assertEqual({o.key for o in location.options}, {"1", "2", "3"})
        self.assertNotIn("À ton avis", location.prompt)
        self.assertIn("Qui détient", location.prompt)
        self.assertIn("A♣", location.prompt)
        self.assertIn("déduction", location.explanation)
        self.assertIn("void", location.explanation)

        # Chaîne liée : comptage et meilleure carte du même atout.
        chain = build_quiz(training_quiz_snapshot(4, viewer=0, donne_number=8))
        self.assertEqual([q.topic for q in chain],
                         ["trumps_remaining", "best_trump"])
        self.assertTrue(quiz_topics_linked(*(q.topic for q in chain)))
        self.assertEqual(chain[0].correct_key, "4")
        self.assertEqual(chain[1].correct_key, "ROI_PIQUE")

    def test_belote_localization_and_hidden_hands_do_not_leak_into_public_quiz(self):
        for checkpoint in (3, 4, 5, 6, 7):
            for donne_number in range(1, 7):
                with self.subTest(checkpoint=checkpoint,
                                  donne_number=donne_number):
                    base = belote_localization_snapshot()
                    public = build_quiz(
                        replace(base, checkpoint=checkpoint,
                                donne_number=donne_number))
                    swapped = build_quiz(
                        replace(belote_localization_snapshot(swap_hidden=True),
                                checkpoint=checkpoint,
                                donne_number=donne_number))
                    # Les mains cachées échangées ne changent aucune question
                    # publique ; aucune localisation incertaine n'est posée et
                    # la dame localisée par la belote n'est pas demandée.
                    self.assertTrue(public)
                    self.assertEqual(len(public), len(swapped))
                    for left, right in zip(public, swapped):
                        self.assertEqual(left.category, right.category)
                        self.assertNotIn(left.category, ("opinion", "estimation"))
                        self.assertFalse(left.topic.endswith("_DAME_PIQUE"))
                        self.assertEqual(left.topic, right.topic)
                        self.assertEqual(left.prompt, right.prompt)
                        self.assertEqual(
                            [(o.key, o.label) for o in left.options],
                            [(o.key, o.label) for o in right.options],
                        )
                        self.assertEqual(left.correct_key, right.correct_key)
                        self.assertEqual(left.explanation, right.explanation)
                        self.assertNotIn("D♠", left.prompt)


if __name__ == "__main__":
    unittest.main()
