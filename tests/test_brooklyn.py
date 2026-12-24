"""Brooklyn : comptabilité des enchères, faits publics et parties complètes.

Les choix tactiques et les estimations de force ne sont pas figés ici.
"""

import random
import unittest
from itertools import product
from unittest.mock import Mock

from belote.bidding import ActionType, BidAction, BiddingState, Contract
from belote.bots import create_bot
from belote.cards import Card, ContractMode, Rank, Suit
from belote.game import Game
from belote.trick import TrickState
from game_session import GameSession
from rooms import Room
from serialize import card_to_dict, sorted_hand


def cards(*codes):
    return [Card(Rank(rank), Suit[suit]) for rank, suit in (code.split("_") for code in codes)]


def contract(team=0):
    return Contract(player=team, team=team, points=80, suit=Suit.PIQUE, is_capot=False)


def bids_for(state, suit):
    return [action for action in state.legal_actions()
            if action.type is not ActionType.ENCHERE or action.suit == suit]


class BrooklynTests(unittest.TestCase):
    def test_partner_support_is_spent_once_and_reset_next_deal(self):
        # Public auction: partner opens 80, enemy overcalls 90. Our trump 9
        # and two side aces fund 30 of support, once despite an enemy rebid.
        hand = cards("9_PIQUE", "8_PIQUE", "A_COEUR", "R_COEUR",
                     "D_COEUR", "A_TREFLE", "7_TREFLE", "8_CARREAU")
        for version in ("brooklyn_v2", "brooklyn_v3", "brooklyn_v4", "brooklyn_v5"):
            bot = create_bot(version, 2)
            state = BiddingState(dealer=3)
            state.apply(BidAction.enchere(80, Suit.PIQUE))
            state.apply(BidAction.enchere(90, Suit.COEUR))
            expected = BidAction.enchere(110, Suit.PIQUE)
            self.assertEqual(bot.choose_bid(hand, state, bids_for(state, Suit.PIQUE)), expected)
            self.assertEqual(bot.choose_bid(hand, state, bids_for(state, Suit.PIQUE)), expected)
            for action in (expected, BidAction.passe(), BidAction.passe(),
                           BidAction.enchere(120, Suit.COEUR)):
                state.apply(action)
            self.assertEqual(bot.choose_bid(hand, state, bids_for(state, Suit.PIQUE)), BidAction.passe())
            bot.notify_donne_start()
            fresh = BiddingState(dealer=3)
            fresh.apply(BidAction.enchere(80, Suit.PIQUE))
            fresh.apply(BidAction.passe())
            self.assertEqual(bot.choose_bid(hand, fresh, bids_for(fresh, Suit.PIQUE)), expected)

    def test_v5_switch_credits_only_new_contributions(self):
        # A suit switch must neither repeat described honours nor erase
        # genuinely new support. Later raises cannot spend that credit again.
        for hand, opening, target, credit in (
            (cards("10_COEUR", "R_CARREAU", "10_CARREAU", "V_COEUR",
                   "8_CARREAU", "8_COEUR", "V_TREFLE", "A_TREFLE"), Suit.COEUR, Suit.TREFLE, 10),
            (cards("V_COEUR", "9_COEUR", "R_COEUR", "D_COEUR",
                   "V_PIQUE", "R_PIQUE", "D_PIQUE", "7_TREFLE"), Suit.COEUR, ContractMode.TOUT_ATOUT, 10),
            (cards("V_COEUR", "9_COEUR", "R_COEUR", "D_COEUR",
                   "V_PIQUE", "R_PIQUE", "D_PIQUE", "7_TREFLE"), ContractMode.TOUT_ATOUT, Suit.PIQUE, 20),
        ):
            bot = create_bot("brooklyn_v5", 0)
            state = BiddingState(dealer=3)
            for action in (BidAction.enchere(80, opening), BidAction.enchere(90, Suit.CARREAU),
                           BidAction.enchere(100, target), BidAction.passe()):
                state.apply(action)
            support = BidAction.enchere(100 + credit, target)
            self.assertEqual(bot.choose_bid(hand, state, bids_for(state, target)), support)
            state.apply(support)
            for action in (BidAction.enchere(110 + credit, Suit.CARREAU),
                           BidAction.enchere(120 + credit, target), BidAction.passe()):
                state.apply(action)
            self.assertEqual(bot.choose_bid(hand, state, bids_for(state, target)), BidAction.passe())

    def test_public_belote_is_kept_in_sampled_hands(self):
        # A public first belote locates its unplayed mate, even while the
        # current trick is unfinished; sampled worlds must keep that fact.
        hand = cards("A_COEUR", "10_COEUR", "R_COEUR", "D_COEUR", "A_TREFLE", "10_TREFLE", "7_CARREAU", "8_CARREAU")
        for bot_id in ("spark_v2", "spark_v3"):
            bot = create_bot(bot_id, 0)
            bot.notify_donne_start()
            bot.notify_contract(contract(team=1))
            self.assertTrue(all(not known for known in bot.known_cards.values()))
            trick = TrickState(1, Suit.PIQUE,
                               list(zip((1, 2, 3), cards("R_PIQUE", "10_PIQUE", "7_PIQUE"))))
            bot.notify_belote(1, cards("R_PIQUE")[0])
            self.assertEqual(bot.known_card_owner(cards("D_PIQUE")[0]), 1)
            self.assertEqual(bot._belote_team(), 1)
            for force_relaxation in (False, True):
                if force_relaxation:
                    bot.void_suits = {p: set(Suit) for p in range(4)}
                for world in bot._sample_worlds(hand, trick, 12):
                    self.assertEqual([p for p in world if cards("D_PIQUE")[0] in world[p]], [1])
                    self.assertEqual({p: len(h) for p, h in world.items()}, {0:8, 1:7, 2:7, 3:7})
                    self.assertEqual(len(set(sum(world.values(), []))), 29)
            bot.notify_belote(1, cards("D_PIQUE")[0])
            self.assertTrue(all(not known for known in bot.known_cards.values()))
            bot.notify_donne_start()
            self.assertEqual(bot.public_belotes, {})
            self.assertEqual(bot.belote_events, [])

    def test_complete_games_are_legal_and_match_the_web(self):
        for bot_id, seed in product(("brooklyn_v1", "brooklyn_v2", "brooklyn_v3", "brooklyn_v4", "brooklyn_v5"), range(4)):
            players = {seat: create_bot(bot_id, seat) for seat in range(4)}
            game = Game(players, target_score=300, first_dealer=seed, rng=random.Random(seed))
            self.assertIn(game.play_until_end(), (0, 1))
            # The same public notifications must reach bots in the web engine,
            # including automatic last tricks, claims and the next deal's reset.
            session = GameSession(Room("TEST"), target_score=300,
                                  bot_ids={seat: bot_id for seat in range(4)})
            session.game.dealer = seed
            session.game.rng = random.Random(seed)
            session.sleep = Mock()
            states = []
            session.broadcast = Mock(side_effect=lambda: states.append(session._build_common()))
            for bot in session.players.values():
                bot.notify_contract = Mock(wraps=bot.notify_contract)
                bot.notify_trick_result = Mock(wraps=bot.notify_trick_result)
            session.run()
            accepted = sum(not log.annulee for log in session.game.donne_logs)
            for bot in session.players.values():
                self.assertEqual(bot.notify_contract.call_count, accepted)
                self.assertEqual(bot.notify_trick_result.call_count, accepted * 8)
                self.assertEqual(bot.tricks_played, 8)
                self.assertEqual(bot.is_preneur, bot.player_id % 2 == session.game.donne_logs[-1].contract.team)
            self.assertEqual(session.game.donne_logs, game.donne_logs)
            self.assertEqual(session.game.cumulative_scores, game.cumulative_scores)
            self.assertEqual(session.winner_team, game.winner_team)
            # The recap can review completed hands, never the current hidden deal.
            for state in states:
                reviews = state["completed_deals"]
                if state["phase"] not in ("donne_end", "game_end"):
                    self.assertEqual(reviews, [])
                for review in reviews:
                    completed = session.game.donne_logs[review["number"] - 1]
                    self.assertIsNotNone(completed.result)
                    self.assertLessEqual(review["number"], state["donne_number"])
            reviews = session._build_common()["completed_deals"]
            self.assertEqual(len(reviews), accepted)
            for review in reviews:
                completed = session.game.donne_logs[review["number"] - 1]
                self.assertEqual(review["contract"]["suit"], completed.contract.suit.name)
                self.assertEqual(review["hands"], {
                    str(seat): [card_to_dict(card) for card in sorted_hand(hand, completed.contract.suit)]
                    for seat, hand in completed.initial_hands.items()
                })
                self.assertEqual([{"plays": t["plays"], "winner": t["winner"]} for t in review["tricks"]], [
                    {"plays": [{"seat": seat, "card": card_to_dict(card)} for seat, card in plays],
                     "winner": winner}
                    for plays, winner in zip(completed.tricks, completed.trick_winners)
                ])
                self.assertEqual(len(review["tricks"]), 8)
                self.assertEqual(review["tricks"][-1]["team_points"],
                                 {str(t): completed.result.total_points[t] for t in (0, 1)})
                self.assertEqual(review["claimed"], completed.claim is not None)
            for log in game.donne_logs:
                if log.annulee:
                    continue
                hands = {p: list(h) for p, h in log.initial_hands.items()}
                leader = (log.dealer + 1) % 4
                self.assertEqual(len(log.tricks), 8)
                for plays, winner in zip(log.tricks, log.trick_winners):
                    trick = TrickState(leader, log.contract.suit)
                    for seat, card in plays:
                        self.assertEqual(seat, trick.current_player)
                        self.assertIn(card, trick.legal_cards_for(hands[seat]))
                        hands[seat].remove(card)
                        trick.play(seat, card)
                    self.assertEqual(trick.winner(), winner)
                    leader = winner
                self.assertTrue(all(not hand for hand in hands.values()))


if __name__ == "__main__":
    unittest.main()
