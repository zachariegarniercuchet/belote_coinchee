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


class TrainingReplayTests(unittest.TestCase):
    def build_auto_session(self, target_score):
        room = Room("REPLAY")
        room.training_mode = True
        room.take_seat(0, "sid-0", "Joueuse")
        session = GameSession(room, target_score=target_score)
        session.sleep = lambda *_: None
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


if __name__ == "__main__":
    unittest.main()
