"""Mode entraînement : réglage du salon, solveur double-dummy et indice privé.

L'indice n'est calculé que pour un humain au trait, n'est envoyé qu'à son
siège, et un résultat périmé est jeté dès que la position publique change.
Les parties d'entraînement ne partent jamais dans l'historique (garde dans
auth.js).

Lancer depuis la racine : python -B -m unittest discover -s tests -p test_training_mode.py
"""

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
    checkpoint_trick,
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


class TrainingQuizSessionTests(unittest.TestCase):
    @staticmethod
    def wait_until(predicate, timeout=5):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if predicate():
                return True
            time.sleep(0.01)
        return False

    def build_auto_quiz_session(self, room):
        session = GameSession(room, target_score=100000)
        session.sleep = lambda *_: None
        actions = [BidAction.enchere(80, Suit.PIQUE)] + [BidAction.passe()] * 3
        for player in session.players.values():
            player.choose_bid = lambda hand, bidding, legal: actions[len(bidding.history)]
            player.choose_card = lambda hand, trick, legal: legal[0]
        return session

    def test_checkpoint_pauses_quiz_privately_then_resumes_after_skip(self):
        room = Room("QUIZ")
        room.training_mode = True
        room.take_seat(0, "sid-0", "Joueuse")
        room.take_seat("board", "sid-board", "Plateau")
        room.add_spectator("sid-spec", "Visiteur")
        session = self.build_auto_quiz_session(room)
        emitted = {}

        class FakeSocketIO:
            def emit(self, event, payload=None, **kwargs):
                if event == "state_update":
                    emitted[kwargs.get("to")] = payload

        thread = threading.Thread(target=session.run, daemon=True)
        with patch.object(game_session, "socketio", FakeSocketIO()), \
                patch.object(game_session, "find_claim", return_value=None):
            thread.start()
            try:
                self.assertTrue(self.wait_until(
                    lambda: session._quiz is not None
                    and session.ctx.waiting_seat is None))
                # Pause au pli 3 de la première donne : personne ne joue,
                # aucune horloge de tour ne court.
                self.assertEqual(session.ctx.phase, "trick")
                self.assertEqual(session.ctx.waiting_kind, None)
                self.assertEqual(sum(len(hand) for hand in session.ctx.hands.values()), 20)
                with session._lock:
                    self.assertEqual(set(session._quiz["seats"]), {0})
                    questions = session._quiz["seats"][0]["questions"]
                    self.assertEqual(len(questions), 2)
                    correct_key = questions[0].correct_key

                common = session._build_common()
                self.assertNotIn("training_quiz", common)
                emitted.clear()
                session.broadcast()
                own = emitted["sid-0"]
                self.assertNotIn("training_quiz", emitted["sid-board"])
                self.assertNotIn("training_quiz", emitted["sid-spec"])
                self.assertNotIn("training_quiz",
                                 session._build_for_player(common, 1))
                quiz = own["training_quiz"]
                self.assertEqual(quiz["stage"], "question")
                self.assertEqual((quiz["index"], quiz["total"]), (1, 2))
                question = quiz["question"]
                self.assertEqual(set(question), {
                    "id", "category", "category_label", "prompt", "options",
                })
                self.assertTrue(all(set(option) == {"key", "label"}
                                    for option in question["options"]))
                for secret in ("correct_key", "accepted_keys", "explanation",
                               "mode", "tolerance"):
                    self.assertNotIn(secret, question)

                quiz_id = quiz["quiz_id"]
                options = [option["key"] for option in question["options"]]
                wrong_key = next(key for key in options if key != correct_key)
                self.assertFalse(session.submit_quiz_answer(
                    0, "autre-quiz", question["id"], wrong_key))
                self.assertFalse(session.submit_quiz_answer(
                    0, quiz_id, question["id"], "option-inconnue"))
                self.assertFalse(session.submit_quiz_answer(
                    0, quiz_id, "q2", wrong_key))
                self.assertTrue(session.submit_quiz_answer(
                    0, quiz_id, question["id"], wrong_key))

                common = session._build_common()
                feedback = session._build_for_player(
                    common, 0)["training_quiz"]
                self.assertEqual(feedback["stage"], "feedback")
                self.assertFalse(feedback["question"]["is_correct"])
                self.assertEqual(feedback["question"]["selected_key"], wrong_key)
                self.assertEqual(feedback["question"]["correct_key"], correct_key)
                self.assertIn(correct_key,
                              feedback["question"]["accepted_keys"])
                self.assertTrue(feedback["question"]["correct_labels"])
                self.assertTrue(feedback["question"]["explanation"])
                # Une seconde réponse sur la même question est refusée.
                self.assertFalse(session.submit_quiz_answer(
                    0, quiz_id, question["id"], correct_key))

                self.assertTrue(session.advance_quiz(0, quiz_id))
                next_quiz = session._build_for_player(
                    session._build_common(), 0)["training_quiz"]
                self.assertEqual(next_quiz["stage"], "question")
                self.assertEqual(next_quiz["index"], 2)
                self.assertNotIn("correct_key", next_quiz["question"])
                self.assertNotIn("accepted_keys", next_quiz["question"])

                # Passer termine le quiz et affiche le bilan avec les réponses.
                self.assertTrue(session.skip_quiz(0, quiz_id))
                summary_quiz = session._build_for_player(
                    session._build_common(), 0)["training_quiz"]
                self.assertEqual(summary_quiz["stage"], "summary")
                summary = summary_quiz["summary"]
                self.assertEqual(len(summary["items"]), 2)
                self.assertFalse(summary["items"][0]["skipped"])
                self.assertFalse(summary["items"][0]["correct"])
                self.assertTrue(summary["items"][0]["correct_answer"])
                self.assertTrue(summary["items"][0]["explanation"])
                self.assertTrue(summary["items"][1]["skipped"])
                self.assertIsNone(summary["items"][1]["your_answer"])
                self.assertEqual(summary["score"], {
                    "correct": 0, "answered": 1, "skipped": 1, "total": 2,
                })
                self.assertFalse(session.skip_quiz(0, quiz_id))

                self.assertTrue(session.advance_quiz(0, quiz_id))
                self.assertIsNone(session._quiz)
                self.assertNotIn("training_quiz", session._build_for_player(
                    session._build_common(), 0))
                self.assertFalse(session.advance_quiz(0, quiz_id))
                # Le fil reprend : les cartes du pli suivant sont jouées.
                self.assertTrue(self.wait_until(
                    lambda: sum(len(hand) for hand in session.ctx.hands.values()) < 20))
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
                    'socket.emit("training_quiz_answer"',
                    'socket.emit("training_quiz_skip"',
                    'socket.emit("training_quiz_next"',
                    'id="training-quiz-confirm"',
                    'id="training-quiz-skip"',
                    'id="training-quiz-next"',
                ):
                    self.assertIn(marker, source)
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
        self.assertEqual([checkpoint_trick(n) for n in range(1, 11)],
                         [3, 4, 5, 6, 7, 3, 4, 5, 6, 7])
        for checkpoint in (3, 4, 5, 6, 7):
            for atout in (Suit.PIQUE, ContractMode.SANS_ATOUT,
                          ContractMode.TOUT_ATOUT):
                with self.subTest(checkpoint=checkpoint, atout=atout):
                    snapshot = training_quiz_snapshot(
                        checkpoint, viewer=checkpoint % 4, atout=atout,
                        donne_number=checkpoint)
                    questions = build_quiz(snapshot)
                    expected = 2 if checkpoint < 5 else 3
                    self.assertEqual(len(questions), expected)
                    self.assertEqual(
                        [q.id for q in questions],
                        [f"q{i}" for i in range(1, expected + 1)],
                    )
                    self.assertEqual(len({q.topic for q in questions}), expected)
                    for question in questions:
                        options_keys = [option.key for option in question.options]
                        self.assertEqual(len(options_keys), len(set(options_keys)))
                        self.assertGreaterEqual(len(options_keys), 3)
                        self.assertIn(question.category, CATEGORY_LABELS)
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

    def test_points_tolerance_and_spacing_follow_checkpoint(self):
        for checkpoint, tolerance, mode in (
            (3, 10, "tolerance"), (4, 5, "tolerance"),
            (5, 5, "tolerance"), (6, 0, "exact"), (7, 0, "exact"),
        ):
            with self.subTest(checkpoint=checkpoint):
                snapshot = training_quiz_snapshot(
                    checkpoint, viewer=1, donne_number=2)
                questions = build_quiz(snapshot)
                points_question = next(q for q in questions
                                       if q.topic == "points_our")
                points = points_from_tricks(
                    snapshot.tricks, snapshot.trick_winners, snapshot.atout)
                expected = points[1]   # spectateur au siège 1 : équipe 1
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
        snapshot = training_quiz_snapshot(3, viewer=1, donne_number=2)
        points = points_from_tricks(
            snapshot.tricks, snapshot.trick_winners, snapshot.atout)
        opponent = next(q for q in build_quiz(snapshot)
                        if q.topic == "points_opponent")
        self.assertEqual(opponent.correct_key, str(points[0]))

    def test_deduction_from_public_voids_and_belote_chain(self):
        snapshot = training_quiz_snapshot(5, viewer=0, donne_number=3)
        voids = public_voids(snapshot.tricks)
        self.assertEqual(voids[1], {Suit.TREFLE, Suit.COEUR})
        self.assertEqual(voids[3], {Suit.TREFLE, Suit.CARREAU})
        self.assertNotIn(Suit.TREFLE, voids[2])
        questions = build_quiz(snapshot)
        self.assertEqual([q.category for q in questions],
                         ["count", "opinion", "best"])
        location = questions[1]
        self.assertEqual(location.mode, "deduction")
        self.assertEqual(location.correct_key, "2")
        self.assertEqual({o.key for o in location.options}, {"1", "2", "3"})
        self.assertIn("A♣", location.prompt)
        self.assertIn("dernière carte", location.prompt)
        self.assertIn("déduction", location.explanation)

        # Chaîne à une couleur : comptage des atouts, localisation, meilleure carte.
        chain = build_quiz(training_quiz_snapshot(5, viewer=0, donne_number=1))
        self.assertEqual([q.category for q in chain],
                         ["count", "opinion", "best"])
        self.assertIn(chain[0].topic, ("trumps_played", "trumps_remaining"))
        self.assertEqual(chain[0].correct_key, "4")
        self.assertEqual(chain[1].topic, "trump_location_ROI_PIQUE")
        self.assertEqual(chain[1].correct_key, "3")  # roi de pique au siège 3
        self.assertEqual(chain[2].correct_key, "ROI_PIQUE")
        self.assertEqual(chain[2].mode, "exact")

    def test_belote_localization_and_hidden_hands_do_not_leak_into_public_quiz(self):
        first = build_quiz(belote_localization_snapshot())
        location = first[1]
        self.assertEqual(location.category, "opinion")
        self.assertEqual(location.mode, "estimation")
        # La dame de pique est localisée par la belote : le quiz demande le 8.
        self.assertIn("8♠", location.prompt)
        self.assertNotIn("D♠", location.prompt)
        self.assertEqual(location.correct_key, "1")

        swapped = build_quiz(belote_localization_snapshot(swap_hidden=True))
        self.assertEqual(len(swapped), len(first))
        for left, right in zip(first, swapped):
            self.assertEqual(left.prompt, right.prompt)
            self.assertEqual([(o.key, o.label) for o in left.options],
                             [(o.key, o.label) for o in right.options])
            self.assertEqual(left.topic, right.topic)
        self.assertEqual(swapped[0].correct_key, first[0].correct_key)
        # Seule la clé de la question de localisation suit la main cachée.
        self.assertEqual(swapped[1].correct_key, "2")
        self.assertNotEqual(swapped[1].explanation, first[1].explanation)


if __name__ == "__main__":
    unittest.main()
