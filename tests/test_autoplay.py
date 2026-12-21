"""Dernière carte automatique et singletons joués manuellement sur le web.

Lancer depuis la racine : python -B -m unittest discover -s tests -p test_autoplay.py
Nécessite les dépendances web de requirements.txt.
"""

import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from belote.bidding import ActionType
from belote.cards import Card, Rank, Suit
from belote.trick import TrickState
from game_session import AUTO_CARD_PLAY_DELAY, FINAL_BID_READ_PAUSE, REDEAL_STAGE_PAUSE, GameSession, NetworkPlayer
from rooms import Room


class AutoplayTests(unittest.TestCase):
    def test_four_passes_collect_then_redeal_before_reopening_bids(self):
        session = GameSession(Room("TEST"), target_score=1000)
        for player in session.players.values():
            player.choose_bid = Mock(side_effect=lambda hand, bidding, legal:
                                     next(action for action in legal if action.type == ActionType.PASSE))
        states, pauses, last_bids = [], [], []
        session.broadcast = Mock(side_effect=lambda: states.append(session._build_common()))
        def observe_pause(delay):
            pauses.append((session.ctx.phase, delay))
            if session.ctx.phase == "bidding" and session.ctx.bidding_state.finished:
                last_bids.append((delay, states[-1]))
        session.sleep = Mock(side_effect=observe_pause)
        first_dealer = session.game.dealer

        for _ in range(2):
            self.assertTrue(session.game.play_one_donne().annulee)

        stages = [(state["donne_number"], state["phase"]) for state in states]
        collecting = stages.index((1, "donne_annulee"))
        dealing = stages.index((2, "dealing"))
        bidding = stages.index((2, "bidding"))
        self.assertLess(collecting, dealing)
        self.assertLess(dealing, bidding)
        self.assertNotIn((1, "dealing"), stages)
        self.assertEqual([(phase, delay) for phase, delay in pauses if phase != "bidding"],
                         [("donne_annulee", REDEAL_STAGE_PAUSE), ("dealing", REDEAL_STAGE_PAUSE),
                          ("donne_annulee", REDEAL_STAGE_PAUSE)])
        self.assertEqual(states[dealing]["dealer"], (first_dealer + 1) % 4)
        self.assertEqual(states[dealing]["hand_counts"], {str(seat): 8 for seat in range(4)})
        self.assertIsNone(states[dealing]["waiting_kind"])
        self.assertEqual(states[dealing]["bidding_history"], [])
        self.assertNotIn("your_hand", states[dealing])
        self.assertNotIn("hands", states[dealing])
        self.assertEqual(session.game.cumulative_scores, {0: 0, 1: 0})
        self.assertEqual(len(last_bids), 2)
        for delay, state in last_bids:
            self.assertEqual(delay, FINAL_BID_READ_PAUSE)
            self.assertEqual(state["phase"], "bidding")
            self.assertEqual([entry["type"] for entry in state["bidding_history"]], ["PASSE"] * 4)
            self.assertIsNone(state["waiting_seat"])
            self.assertIsNone(state["waiting_kind"])

    def choose(self, hand, plays):
        trick = TrickState(leader=0, atout=Suit.PIQUE, plays=list(plays))
        legal = trick.legal_cards_for(hand)
        session = SimpleNamespace(
            sleep=Mock(),
            _wait_for_choice=Mock(return_value=legal[0]),
        )
        player = NetworkPlayer(trick.current_player, session, "Alice")
        original_hand = list(hand)
        original_plays = list(trick.plays)
        chosen = player.choose_card(hand, trick, legal)
        self.assertIn(chosen, legal)
        self.assertEqual(hand, original_hand)
        self.assertEqual(trick.plays, original_plays)
        return chosen, session, trick

    def assert_automatic(self, hand, plays, expected):
        chosen, session, _ = self.choose(hand, plays)
        self.assertEqual(chosen, expected)
        session._wait_for_choice.assert_not_called()
        session.sleep.assert_called_once_with(AUTO_CARD_PLAY_DELAY)

    def assert_manual(self, hand, plays):
        _, session, trick = self.choose(hand, plays)
        session._wait_for_choice.assert_called_once_with(trick.current_player, "card")
        session.sleep.assert_not_called()

    def test_human_keeps_the_choice_with_several_cards_in_hand(self):
        # Even with a single legal card, the hand still needs confirmation.
        self.assert_manual(
            [Card(Rank.SEPT, Suit.COEUR), Card(Rank.VALET, Suit.PIQUE)],
            [(0, Card(Rank.AS, Suit.COEUR))],
        )
        self.assert_manual(
            [Card(Rank.SEPT, Suit.COEUR), Card(Rank.DIX, Suit.COEUR)],
            [(0, Card(Rank.AS, Suit.COEUR))],
        )

    def test_last_card_is_automatic_at_lead_and_when_following(self):
        last_card = Card(Rank.SEPT, Suit.COEUR)
        self.assert_automatic([last_card], [], last_card)
        self.assert_automatic([last_card], [(0, Card(Rank.AS, Suit.COEUR))], last_card)


if __name__ == "__main__":
    unittest.main()
