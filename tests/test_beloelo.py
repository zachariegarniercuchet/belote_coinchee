"""BeloElo : formules, notes par défaut des bots et propagation des comptes."""

import math
import unittest
from unittest.mock import patch

from belote.beloelo import (
    BeloElo,
    DEFAULT_K_SCHEDULE,
    Player,
    expected_score,
    k_for_games,
    margin,
)
from belote.bots import BELOELO_DEFAULTS, get_bot_info, list_bots
from rooms import RoomManager
import server


class BeloEloFormulaTests(unittest.TestCase):
    def test_k_schedule_slides(self):
        self.assertEqual(DEFAULT_K_SCHEDULE, ((30, 200.0), (100, 100.0), (math.inf, 50.0)))
        self.assertEqual(k_for_games(0), 200.0)
        self.assertEqual(k_for_games(29), 200.0)
        self.assertEqual(k_for_games(30), 100.0)
        self.assertEqual(k_for_games(99), 100.0)
        self.assertEqual(k_for_games(100), 50.0)
        self.assertEqual(k_for_games(10000), 50.0)

    def test_expected_and_margin(self):
        self.assertEqual(expected_score(1500, 1500), 0.5)
        self.assertAlmostEqual(expected_score(1900, 1500), 10 / 11)
        self.assertAlmostEqual(expected_score(1500, 1900), 1 / 11)
        self.assertAlmostEqual(margin(1000, 500), 500 / 1500)
        self.assertAlmostEqual(margin(500, 1000), 500 / 1500)
        self.assertEqual(margin(0, 0), 0.0)

    def test_update_equal_teams_uses_margin_and_pair_bonus(self):
        game = BeloElo(["a1", "a2", "b1", "b2"])
        result = game.update(("a1", "a2"), ("b1", "b2"), 1000, 500)

        self.assertAlmostEqual(result.e, 0.5)
        self.assertAlmostEqual(result.m, 1 / 3)
        self.assertEqual(result.w, 1.0)
        self.assertAlmostEqual(result.delta, 1 / 6)
        expected_gain = 200.0 / 6.0
        for name in ("a1", "a2"):
            self.assertAlmostEqual(result.changes[name], expected_gain)
            self.assertAlmostEqual(game.players[name].rating, 1500.0 + expected_gain)
            self.assertEqual(game.players[name].games, 1)
        for name in ("b1", "b2"):
            self.assertAlmostEqual(result.changes[name], -expected_gain)
            self.assertAlmostEqual(game.players[name].rating, 1500.0 - expected_gain)
            self.assertEqual(game.players[name].games, 1)
        self.assertAlmostEqual(game.bonus("a1", "a2"), expected_gain)
        self.assertAlmostEqual(game.bonus("b1", "b2"), -expected_gain)
        # Seul un bonus positif entre dans la note d'équipe.
        self.assertAlmostEqual(game.team_rating("a1", "a2"),
                               1500.0 + 2 * expected_gain)
        self.assertAlmostEqual(game.team_rating("b1", "b2"),
                               1500.0 - expected_gain)

    def test_solo_duplicate_is_updated_once(self):
        game = BeloElo(["solo", "b1", "b2"])
        result = game.update(("solo", "solo"), ("b1", "b2"), 800, 400)
        self.assertEqual(game.players["solo"].games, 1)
        self.assertAlmostEqual(result.changes["solo"], 200.0 * (1 / 3) * 0.5)
        self.assertAlmostEqual(game.bonus("solo", "solo"), result.changes["solo"])

    def test_player_defaults(self):
        player = Player("test")
        self.assertEqual((player.rating, player.games), (1500.0, 0))


class BeloEloBotDefaultsTests(unittest.TestCase):
    def test_defaults_cover_active_and_archived_bots(self):
        active = {bot["id"] for bot in list_bots()}
        self.assertTrue(active.issubset(BELOELO_DEFAULTS))
        self.assertEqual(set(BELOELO_DEFAULTS), active | {"heuristic", "random"})
        self.assertEqual(BELOELO_DEFAULTS["neuro_v3"],
                         {"rating": 2120.20, "games": 20126})
        self.assertEqual(BELOELO_DEFAULTS["random"],
                         {"rating": -575.05, "games": 20004})

    def test_bot_info_exposes_beloelo(self):
        info = get_bot_info("neuro_v3")
        self.assertEqual(info["beloelo_rating"], 2120.20)
        self.assertEqual(info["beloelo_games"], 20126)
        self.assertAlmostEqual(info["beloelo_rating"], BELOELO_DEFAULTS["neuro_v3"]["rating"])
        unknown = server.app.test_client().get("/api/bots").get_json()
        by_id = {bot["id"]: bot for bot in unknown}
        self.assertEqual(by_id["spark"]["beloelo_rating"], 968.14)


class BeloEloAccountPropagationTests(unittest.TestCase):
    def test_payload_user_id_reaches_seat_and_game_state(self):
        alice_id = "11111111-1111-4111-8111-111111111111"
        bob_id = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
        with patch.object(server, "rooms", RoomManager()), patch.object(server, "sid_info", {}):
            clients = []
            try:
                alice = server.socketio.test_client(server.app)
                clients.append(alice)
                alice.emit("create_room", {"name": "Alice", "user_id": alice_id.upper()})
                code = [m["args"][0] for m in alice.get_received()
                        if m["name"] == "room_created"][-1]["code"]
                alice.emit("take_seat", {"code": code, "seat": 0})
                room = server.rooms.get(code)
                self.assertEqual(room.seats[0].user_id, alice_id)

                bob = server.socketio.test_client(server.app)
                clients.append(bob)
                bob.emit("join_lobby", {"code": code, "name": "Bob"})
                bob.emit("take_seat", {"code": code, "seat": 1})
                self.assertIsNone(room.seats[1].user_id)

                state = server.GameSession(room, target_score=1000)._build_common()
                self.assertEqual(state["seat_accounts"]["0"], alice_id)
                self.assertIsNone(state["seat_accounts"]["1"])
                self.assertIsNone(state["seat_accounts"]["2"])

                # Connexion en cours de partie : le siège suit le compte.
                alice.emit("take_seat", {"code": code, "seat": 0, "user_id": bob_id})
                self.assertEqual(room.seats[0].user_id, bob_id)
                # Un identifiant invalide est ignoré (repli invité).
                alice.emit("take_seat", {"code": code, "seat": 0, "user_id": "pas-un-uuid"})
                self.assertIsNone(room.seats[0].user_id)
            finally:
                for client in clients:
                    if client.is_connected():
                        client.disconnect()

    def test_takeover_keeps_legacy_tuple_and_propagates_user_id(self):
        manager = RoomManager()
        room = manager.create_room(visibility="public", created_by="Alice")
        user_id = "22222222-2222-4222-8222-222222222222"

        self.assertTrue(room.request_takeover(2, "sid-eve", "Ève", user_id=user_id))
        # Format historique conservé pour les spectateurs et tests existants.
        self.assertEqual(room.pending_takeovers[2], ("sid-eve", "Ève"))
        taken = room.apply_takeovers()
        self.assertEqual(taken, [(2, "sid-eve", "Ève", user_id)])
        self.assertEqual(room.seats[2].user_id, user_id)

        # Le départ du siège efface aussi le compte.
        room.free_seat(2)
        self.assertIsNone(room.seats[2].user_id)


if __name__ == "__main__":
    unittest.main()
