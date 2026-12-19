"""Card play, partnership bidding and full-game parity for the Brooklyn family."""

import random
import unittest
from itertools import product
from unittest.mock import Mock, patch

from belote.bidding import ActionType, BidAction, BiddingState, Contract
from belote.bots import create_bot, get_bot_info
from belote.bots.brooklyn import BrooklynBot
from belote.bots.brooklyn_v2 import BrooklynBotV2
from belote.bots.brooklyn_v3 import BrooklynBotV3
from belote.bots.brooklyn_v4 import BrooklynBotV4
from belote.cards import Card, ContractMode, Rank, Suit
from belote.game import Game
from belote.trick import TrickState, trick_winner
from game_session import GameSession
from rooms import Room
from serialize import card_to_dict, sorted_hand


def cards(*codes):
    return [Card(Rank(rank), Suit[suit]) for rank, suit in (code.split("_") for code in codes)]


def contract(team=0):
    return Contract(player=team, team=team, points=80, suit=Suit.PIQUE, is_capot=False)


class BrooklynTests(unittest.TestCase):
    # This regression journey isolates the historical suited-bidding policy;
    # ace-rich "weak trump" hands may now legitimately open SA instead.
    @patch("belote.bidding.CONTRACT_SUITS", tuple(Suit))
    def test_partnership_auction_counts_each_contribution_once(self):
        for opener_hand, support_hand, expected in [
            (cards("V_PIQUE", "R_PIQUE", "D_PIQUE", "7_PIQUE", "10_COEUR", "7_COEUR", "10_TREFLE", "7_TREFLE"),
             cards("9_PIQUE", "A_PIQUE", "A_COEUR", "R_COEUR", "D_COEUR", "D_TREFLE", "V_TREFLE", "9_TREFLE"),
             [100, 120, 140]),
            (cards("V_PIQUE", "9_PIQUE", "R_PIQUE", "D_PIQUE", "7_PIQUE", "A_COEUR", "8_COEUR", "10_COEUR"),
             cards("A_PIQUE", "R_COEUR", "A_TREFLE", "A_CARREAU", "10_TREFLE", "7_TREFLE", "7_CARREAU", "8_CARREAU"),
             [110, 130, 150]),
            # With only three trumps, neither the trump ace nor a void adds credit.
            (cards("V_PIQUE", "9_PIQUE", "A_PIQUE", "A_COEUR", "8_COEUR", "R_TREFLE", "8_TREFLE", "7_COEUR"),
             cards("7_PIQUE", "R_PIQUE", "R_COEUR", "D_COEUR", "A_CARREAU", "R_CARREAU", "A_TREFLE", "V_TREFLE"),
             [90, 110]),
            # Three-trump belote is +10, including in the later total ceiling.
            (cards("V_PIQUE", "R_PIQUE", "D_PIQUE", "A_COEUR", "7_COEUR", "10_TREFLE", "7_TREFLE", "7_CARREAU"),
             cards("9_PIQUE", "A_PIQUE", "A_TREFLE", "A_CARREAU", "R_COEUR", "D_COEUR", "8_TREFLE", "8_CARREAU"),
             [90, 120]),
        ]:
            bots = {seat: BrooklynBotV2(seat) for seat in (0, 2)}
            state = BiddingState(dealer=3)
            hands = {0: opener_hand, 2: support_hand}
            while not state.finished:
                seat = state.current_player
                legal = state.legal_actions()
                if seat in bots:
                    action = bots[seat].choose_bid(hands[seat], state, legal)
                    # Re-reading the same state must not spend a second credit.
                    self.assertEqual(bots[seat].choose_bid(hands[seat], state, legal), action)
                else:
                    if seat == 1 and len(state.history) == 1:
                        # Enemy overcalls must not inflate our card-value credits.
                        action = next(a for a in legal if a.type == ActionType.ENCHERE
                                      and a.suit == Suit.COEUR and a.points == expected[0] + 10)
                    else:
                        action = next(a for a in legal if a.type == ActionType.PASSE)
                self.assertIn(action, legal)
                state.apply(action)
            numeric = [a.points for seat, a in state.history
                       if seat % 2 == 0 and a.type == ActionType.ENCHERE]
            self.assertEqual(numeric, expected)
            self.assertEqual(bots[0].partner_raise_points, expected[1] - expected[0])
            self.assertEqual([r.points for r in bots[0].partner_raises], [expected[1] - expected[0]])
            for bot in bots.values():
                bot.notify_contract(state.contract)
                self.assertTrue(bot.is_attacking)
            # Support observations survive acceptance, then reset for the next deal.
            self.assertTrue(bots[0].partner_raises)
            bots[0].notify_donne_start()
            self.assertEqual(bots[0].partner_raise_points, 0)
            self.assertEqual(bots[0].partner_raises, [])
        for weak_hand in [
            cards("V_PIQUE", "A_PIQUE", "A_COEUR", "10_COEUR", "A_TREFLE", "10_TREFLE", "A_CARREAU", "10_CARREAU"),
            cards("A_PIQUE", "10_PIQUE", "R_PIQUE", "A_COEUR", "R_COEUR", "A_TREFLE", "R_TREFLE", "A_CARREAU"),
            # Three trumps and J/9 are insufficient without side strength.
            cards("V_PIQUE", "9_PIQUE", "7_PIQUE", "R_COEUR", "D_COEUR", "V_TREFLE", "8_TREFLE", "7_CARREAU"),
            cards("9_PIQUE", "8_PIQUE", "7_PIQUE", "10_COEUR", "7_COEUR", "R_TREFLE", "8_TREFLE", "7_CARREAU"),
        ]:
            state = BiddingState(dealer=3)
            self.assertEqual(BrooklynBotV2(0).choose_bid(weak_hand, state, state.legal_actions()).type,
                             ActionType.PASSE)
        # The first side ace qualifies 80; extra aces and J+9 each add 10.
        for hand, amount in [
            (cards("V_PIQUE", "A_PIQUE", "7_PIQUE", "A_COEUR", "10_COEUR", "R_TREFLE", "8_TREFLE", "7_CARREAU"), 80),
            (cards("V_PIQUE", "A_PIQUE", "7_PIQUE", "A_COEUR", "10_COEUR", "A_TREFLE", "8_TREFLE", "7_CARREAU"), 90),
            (cards("V_PIQUE", "9_PIQUE", "7_PIQUE", "A_COEUR", "10_COEUR", "R_TREFLE", "8_TREFLE", "7_CARREAU"), 90),
            (cards("9_PIQUE", "8_PIQUE", "7_PIQUE", "10_COEUR", "7_COEUR", "10_TREFLE", "8_TREFLE", "7_CARREAU"), 80),
        ]:
            state = BiddingState(dealer=3)
            self.assertEqual(BrooklynBotV2(0).choose_bid(hand, state, state.legal_actions()),
                             BidAction.enchere(amount, Suit.PIQUE))

        # A trump void deducts ten from the total partner-support budget,
        # once per suit episode, rather than once per raise or per ace.
        for version in ("brooklyn_v2", "brooklyn_v3", "brooklyn_v4", "brooklyn_v5"):
            for support_hand, raise_points in (
                (cards("A_COEUR", "R_COEUR", "A_TREFLE", "R_TREFLE", "D_TREFLE",
                       "R_CARREAU", "D_CARREAU", "8_CARREAU"), 10),
                (cards("A_COEUR", "R_COEUR", "D_TREFLE", "R_TREFLE", "8_TREFLE",
                       "R_CARREAU", "D_CARREAU", "8_CARREAU"), 0),
                (cards("D_COEUR", "R_COEUR", "D_TREFLE", "R_TREFLE", "8_TREFLE",
                       "R_CARREAU", "D_CARREAU", "8_CARREAU"), 0),
                (cards("7_PIQUE", "A_COEUR", "R_COEUR", "A_TREFLE", "R_TREFLE",
                       "D_TREFLE", "R_CARREAU", "D_CARREAU"), 20),
            ):
                state = BiddingState(dealer=3)
                state.apply(BidAction.enchere(80, Suit.PIQUE))
                state.apply(BidAction.passe())
                bot = create_bot(version, 2)
                only_spades = lambda: [a for a in state.legal_actions()
                                      if a.type is not ActionType.ENCHERE or a.suit is Suit.PIQUE]
                expected = (BidAction.enchere(80 + raise_points, Suit.PIQUE)
                            if raise_points else BidAction.passe())
                self.assertEqual(bot.choose_bid(support_hand, state, only_spades()), expected)
                self.assertEqual(bot.choose_bid(support_hand, state, only_spades()), expected)
                if raise_points:
                    state.apply(expected)
                    state.apply(BidAction.passe())
                    state.apply(BidAction.passe())
                    state.apply(BidAction.enchere(90 + raise_points, Suit.PIQUE))
                    self.assertEqual(bot.choose_bid(support_hand, state, only_spades()), BidAction.passe())

        # Initial overcalls now include extra aces, not just the trump description.
        state = BiddingState(dealer=2)  # seat 3 opens, then Brooklyn at seat 0
        state.apply(next(a for a in state.legal_actions() if a.type == ActionType.ENCHERE
                         and a.suit == Suit.CARREAU and a.points == 90))
        hand = cards("V_PIQUE", "9_PIQUE", "7_PIQUE", "A_COEUR", "8_COEUR", "A_TREFLE", "8_TREFLE", "7_CARREAU")
        self.assertEqual(BrooklynBotV2(0).choose_bid(hand, state, state.legal_actions()),
                         BidAction.enchere(100, Suit.PIQUE))

        # A stronger independent suit can replace the team's earlier proposal.
        # Old support must not be carried across the switch or charged twice.
        state = BiddingState(dealer=1)
        for action in (BidAction.enchere(80, Suit.COEUR), BidAction.passe(),
                       BidAction.enchere(90, Suit.COEUR), BidAction.enchere(100, Suit.CARREAU)):
            state.apply(action)
        partner = BrooklynBotV2(2)
        support_hand = cards("A_PIQUE", "R_PIQUE", "V_COEUR", "R_COEUR", "D_COEUR", "7_TREFLE", "9_TREFLE", "7_CARREAU")
        state.apply(partner.choose_bid(support_hand, state, state.legal_actions()))
        self.assertEqual(partner.partner_raise_points, 10)
        state.apply(BidAction.passe())
        hand = cards("V_PIQUE", "9_PIQUE", "7_PIQUE", "A_COEUR", "8_COEUR", "A_TREFLE", "8_TREFLE", "A_CARREAU")
        switch = BrooklynBotV2(0).choose_bid(hand, state, state.legal_actions())
        self.assertEqual(switch, BidAction.enchere(110, Suit.PIQUE))
        state.apply(switch)
        state.apply(BidAction.passe())
        self.assertEqual(partner.choose_bid(support_hand, state, state.legal_actions()), BidAction.passe())
        self.assertEqual(partner.partner_raise_points, 0)
        self.assertEqual(partner.partner_raises, [])

        # After our own bid, partner's new suit no longer asks us to repeat
        # side aces. J/9 in the NEW trump suit and belote are fresh support.
        # The amounts do not change which cards have already been described.
        switch_hand = cards("V_TREFLE", "9_TREFLE", "R_TREFLE", "D_TREFLE",
                            "A_PIQUE", "A_COEUR", "7_PIQUE", "8_PIQUE")
        for opening, entry, credit in ((80, 100, 40), (80, 90, 40), (90, 100, 40)):
            state = BiddingState(dealer=3)
            state.apply(BidAction.enchere(opening, Suit.PIQUE))
            state.apply(BidAction.enchere(entry - 10, Suit.CARREAU)
                        if entry > opening + 10 else BidAction.passe())
            state.apply(BidAction.enchere(entry, Suit.TREFLE))
            state.apply(BidAction.passe())
            only_clubs = lambda: [a for a in state.legal_actions() if a.type == ActionType.PASSE
                                 or a.type == ActionType.ENCHERE and a.suit == Suit.TREFLE]
            old = create_bot("brooklyn_v4", 0)
            bot = create_bot("brooklyn_v5", 0)
            self.assertEqual(old.choose_bid(switch_hand, state, only_clubs()),
                             BidAction.enchere(entry + 60, Suit.TREFLE))
            expected = BidAction.enchere(entry + credit, Suit.TREFLE)
            self.assertEqual(bot.choose_bid(switch_hand, state, only_clubs()), expected)
            self.assertEqual(bot.choose_bid(switch_hand, state, only_clubs()), expected)
            state.apply(expected)
            state.apply(BidAction.enchere(expected.points + 10, Suit.CARREAU))
            state.apply(BidAction.passe())
            state.apply(BidAction.passe())
            self.assertEqual(bot.choose_bid(switch_hand, state, only_clubs()), BidAction.passe())
            # A new deal forgets the switch; an ordinary partner opening still
            # credits J, 9, both side aces and belote, just as v4 does.
            bot.notify_donne_start()
            state = BiddingState(dealer=1)
            state.apply(BidAction.enchere(80, Suit.TREFLE))
            state.apply(BidAction.passe())
            self.assertEqual(bot.choose_bid(switch_hand, state, only_clubs()),
                             BidAction.enchere(140, Suit.TREFLE))

        # Public descriptions survive further team switches. A prior TA
        # describes every J/9/belote; SA describes aces, not club honours.
        # Returning to an earlier suit must not reset its contribution.
        with patch("belote.bidding.CONTRACT_SUITS", tuple(Suit) + tuple(ContractMode)):
            sa, ta = ContractMode.SANS_ATOUT, ContractMode.TOUT_ATOUT
            for descriptions, target, credit in (
                ((ta,), Suit.TREFLE, 0),
                ((sa,), Suit.TREFLE, 40),
                ((Suit.PIQUE,), sa, 0),
                ((sa,), ta, 30),
                ((Suit.TREFLE, Suit.PIQUE), Suit.TREFLE, 0),
                ((ta, Suit.PIQUE), Suit.TREFLE, 0),
                ((ta, Suit.PIQUE), ta, 0),
                ((sa, Suit.PIQUE), sa, 0),
            ):
                with self.subTest(descriptions=descriptions, target=target):
                    state = BiddingState(dealer=3)
                    amount = 80
                    for described in descriptions:
                        for action in (BidAction.enchere(amount, described), BidAction.passe(),
                                       BidAction.enchere(amount + 10, Suit.CARREAU), BidAction.passe()):
                            state.apply(action)
                        amount += 20
                    state.apply(BidAction.passe())
                    state.apply(BidAction.enchere(amount, Suit.CARREAU))
                    amount += 10
                    state.apply(BidAction.enchere(amount, target))
                    state.apply(BidAction.passe())
                    legal = [a for a in state.legal_actions() if a.type == ActionType.PASSE
                             or a.type == ActionType.ENCHERE and a.suit == target]
                    bot = create_bot("brooklyn_v5", 0)
                    expected = BidAction.enchere(amount + credit, target) if credit else BidAction.passe()
                    self.assertEqual(bot.choose_bid(switch_hand, state, legal), expected)
                    self.assertEqual(bot.choose_bid(switch_hand, state, legal), expected)

        # Full reported sequence: N 90 SA, E 100 spades, S 120 clubs.
        # Two side aces cannot fund N 140 clubs without J/9/belote. Initial
        # partner openings remain ordinary support, including above 90.
        with patch("belote.bidding.CONTRACT_SUITS", tuple(Suit) + tuple(ContractMode)):
            hand = cards("A_PIQUE", "10_PIQUE", "A_COEUR", "10_COEUR",
                         "8_TREFLE", "7_TREFLE", "R_CARREAU", "7_CARREAU")
            for version in ("brooklyn_v4", "brooklyn_v5"):
                bot = create_bot(version, 0)
                state = BiddingState(dealer=3)
                opening = bot.choose_bid(hand, state, state.legal_actions())
                self.assertEqual(opening, BidAction.enchere(90, ContractMode.SANS_ATOUT))
                state.apply(opening)
                state.apply(BidAction.enchere(100, Suit.PIQUE))
                state.apply(BidAction.enchere(120, Suit.TREFLE))
                state.apply(BidAction.passe())
                expected = (BidAction.passe() if version == "brooklyn_v5"
                            else BidAction.enchere(140, Suit.TREFLE))
                self.assertEqual(bot.choose_bid(hand, state, state.legal_actions()), expected)
                self.assertEqual(bot.choose_bid(hand, state, state.legal_actions()), expected)
                bot.notify_donne_start()
                state = BiddingState(dealer=1)
                state.apply(BidAction.enchere(100, Suit.TREFLE))
                state.apply(BidAction.passe())
                self.assertEqual(bot.choose_bid(hand, state, state.legal_actions()),
                                 BidAction.enchere(120, Suit.TREFLE))

        # Reported game 22ff8a7fffa344d0a548977f372d174c, deal 1:
        # Miles 80 hearts / enemy 90 spades / David 100 clubs. His club J
        # was not described by 80 hearts: announce 110 clubs, not a pass.
        # Replay with all six contracts available, as in the live auction.
        with patch("belote.bidding.CONTRACT_SUITS", tuple(Suit) + tuple(ContractMode)):
            hand = cards("10_COEUR", "R_CARREAU", "10_CARREAU", "V_COEUR",
                         "8_CARREAU", "8_COEUR", "V_TREFLE", "A_TREFLE")
            bot = create_bot("brooklyn_v5", 0)
            state = BiddingState(dealer=3)
            opening = bot.choose_bid(hand, state, state.legal_actions())
            self.assertEqual(opening, BidAction.enchere(80, Suit.COEUR))
            for action in (opening, BidAction.enchere(90, Suit.PIQUE),
                           BidAction.enchere(100, Suit.TREFLE), BidAction.passe()):
                state.apply(action)
            support = BidAction.enchere(110, Suit.TREFLE)
            self.assertEqual(bot.choose_bid(hand, state, state.legal_actions()), support)
            self.assertEqual(bot.choose_bid(hand, state, state.legal_actions()), support)
            # Neither an already described heart J nor the trump ace funds
            # support without the new club J; a side ace adds no credit either.
            no_club_j = [c if c != cards("V_TREFLE")[0] else cards("7_TREFLE")[0]
                         for c in hand]
            self.assertEqual(bot.choose_bid(no_club_j, state, state.legal_actions()), BidAction.passe())
            side_ace = [c if c != cards("A_TREFLE")[0] else cards("A_PIQUE")[0]
                        for c in hand]
            self.assertEqual(bot.choose_bid(side_ace, state, state.legal_actions()), support)
            state.apply(support)
            for action in (BidAction.enchere(120, Suit.PIQUE),
                           BidAction.enchere(130, Suit.TREFLE), BidAction.passe()):
                state.apply(action)
            self.assertEqual(bot.choose_bid(hand, state, state.legal_actions()), BidAction.passe())

        # Recoverable-card v3 rejects unsupported strength, then each partner's
        # J/9, side aces and two-trump belote count once.
        risky = cards("9_PIQUE", "A_PIQUE", "10_PIQUE", "10_COEUR", "R_COEUR", "D_COEUR", "R_TREFLE", "D_TREFLE")
        value, detail = BrooklynBotV3(0)._recoverable_value(risky, Suit.PIQUE)
        self.assertEqual(detail["suits"]["COEUR"]["survivors"], ["10", "R"])
        self.assertEqual(detail["suits"]["TREFLE"]["survivors"], [])
        self.assertEqual(detail["cut_credit"], 0)
        self.assertEqual(value, 26.1)
        state = BiddingState(dealer=3)
        self.assertEqual(BrooklynBotV3(0).choose_bid(risky, state, state.legal_actions()), BidAction.passe())
        # A missing ten does not discount an immediately cashable side ace.
        _, detail = BrooklynBotV3(0)._recoverable_value(
            cards("V_PIQUE", "9_PIQUE", "7_PIQUE", "A_COEUR", "R_COEUR", "7_TREFLE", "8_TREFLE", "7_CARREAU"), Suit.PIQUE)
        self.assertEqual(detail["suits"]["COEUR"]["credited_points"], 9.9)
        for opener_hand, support_hand, expected in [
            (cards("V_PIQUE", "A_PIQUE", "7_PIQUE", "A_COEUR", "10_COEUR", "A_TREFLE", "7_TREFLE", "7_CARREAU"),
             cards("9_PIQUE", "8_PIQUE", "A_CARREAU", "8_CARREAU", "R_COEUR", "D_COEUR", "R_TREFLE", "D_TREFLE"),
             [100, 120]),
            (cards("V_PIQUE", "9_PIQUE", "A_PIQUE", "7_PIQUE", "A_COEUR", "R_COEUR", "10_TREFLE", "7_CARREAU"),
             cards("R_PIQUE", "D_PIQUE", "A_TREFLE", "7_TREFLE", "A_CARREAU", "8_CARREAU", "7_COEUR", "8_COEUR"),
             [100, 140]),
        ]:
            state = BiddingState(dealer=3)
            bots = {seat: BrooklynBotV3(seat) for seat in (0, 2)}
            hands = {0: opener_hand, 2: support_hand}
            self.assertEqual(bots[0].choose_bid(opener_hand, state, state.legal_actions()),
                             BidAction.enchere(expected[0], Suit.PIQUE))
            while not state.finished:
                seat = state.current_player
                legal = state.legal_actions()
                if seat in bots:
                    action = bots[seat].choose_bid(hands[seat], state, legal)
                    self.assertEqual(bots[seat].choose_bid(hands[seat], state, legal), action)
                elif seat == 1 and len(state.history) == 1:
                    action = BidAction.enchere(expected[0] + 10, Suit.COEUR)
                else:
                    action = BidAction.passe()
                self.assertIn(action, legal)
                state.apply(action)
            self.assertEqual([a.points for seat, a in state.history
                              if seat % 2 == 0 and a.type == ActionType.ENCHERE], expected)
            self.assertEqual(bots[0].partner_raise_points, expected[1] - expected[0])
            for player in bots.values():
                player.notify_contract(state.contract)
                self.assertEqual(player._trump_opener, 0)
            supporter = bots[2]
            supporter.played_by_suit[Suit.PIQUE].add(Rank.HUIT)
            supporter._trump_led = True
            remaining = [next(c for c in support_hand if c.suit == Suit.PIQUE),
                         next(c for c in support_hand if c.suit != Suit.PIQUE and c.rank == Rank.AS)]
            returning = TrickState(leader=2, atout=Suit.PIQUE)
            self.assertEqual(supporter.choose_card(remaining, returning, remaining), remaining[0])
            # Return even the last trump to partner's opening while opponents
            # may still hold trumps, before or after the first trump round.
            revised = BrooklynBotV4(2)
            auction = BiddingState(dealer=3)
            auction.apply(BidAction.enchere(80, Suit.PIQUE))
            auction.apply(BidAction.passe())
            auction.apply(revised.choose_bid(support_hand, auction, auction.legal_actions()))
            while not auction.finished:
                auction.apply(BidAction.passe())
            revised.notify_contract(auction.contract)
            self.assertEqual(revised._trump_opener, 0)
            self.assertEqual(revised.choose_card(remaining, returning, remaining), remaining[0])
            spent = next(c for c in support_hand if c.suit == Suit.PIQUE and c != remaining[0])
            revised.notify_trick_result(
                [(0, cards("7_PIQUE")[0]), (1, cards("V_PIQUE")[0]),
                 (2, spent), (3, cards("A_PIQUE")[0])], 1)
            self.assertEqual(revised.choose_card(remaining, returning, remaining), remaining[0])
            for enemy in (1, 3):
                revised.void_suits[enemy].add(Suit.PIQUE)
            self.assertEqual(revised.choose_card(remaining, returning, remaining), remaining[1])
            for enemy in (1, 3):
                revised.void_suits[enemy].discard(Suit.PIQUE)
            forced = TrickState(leader=0, atout=Suit.PIQUE,
                                plays=list(zip([0, 1], cards("7_PIQUE", "8_PIQUE"))))
            self.assertEqual(revised.choose_card(remaining, forced, forced.legal_cards_for(remaining)), remaining[0])
            revised.notify_donne_start()
            revised.notify_contract(auction.contract)
            self.assertFalse(revised._trump_led)
            self.assertEqual(revised.choose_card(remaining, returning, remaining), remaining[0])
            bots[0].notify_donne_start()
            self.assertIsNone(bots[0]._trump_opener)
            self.assertFalse(bots[0]._trump_led)
            self.assertEqual(bots[0].partner_raises, [])

    def test_partner_switch_to_ta_counts_only_new_jacks_and_belotes_once(self):
        ta = ContractMode.TOUT_ATOUT
        # Our spade J/9/belote have already been described. Even a new J/9/A
        # sequence funds only +10 after partner switches to TA, not +30.
        for side_cards, credit, ordinary_credit in (
            (("9_COEUR", "A_COEUR", "7_TREFLE", "8_CARREAU"), 0, 40),
            (("V_COEUR", "9_COEUR", "A_COEUR", "7_TREFLE"), 10, 70),
            (("R_COEUR", "D_COEUR", "9_COEUR", "A_COEUR"), 20, 60),
            (("V_COEUR", "R_COEUR", "D_COEUR", "7_TREFLE"), 30, 70),
            (("V_COEUR", "V_TREFLE", "7_COEUR", "8_CARREAU"), 20, 60),
        ):
            with self.subTest(side_cards=side_cards):
                hand = cards("V_PIQUE", "9_PIQUE", "R_PIQUE", "D_PIQUE", *side_cards)
                state = BiddingState(dealer=3)
                for action in (BidAction.enchere(100, Suit.PIQUE),
                               BidAction.enchere(110, Suit.CARREAU),
                               BidAction.enchere(120, ta), BidAction.passe()):
                    state.apply(action)
                bot = create_bot("brooklyn_v5", 0)
                expected = BidAction.enchere(120 + credit, ta) if credit else BidAction.passe()
                self.assertEqual(bot.choose_bid(hand, state, state.legal_actions()), expected)
                self.assertEqual(bot.choose_bid(hand, state, state.legal_actions()), expected)
                # Published versions retain ordinary TA support on this history.
                for version in range(1, 5):
                    old = create_bot("brooklyn_v" + str(version), 0)
                    self.assertEqual(old.choose_bid(hand, state, state.legal_actions()),
                                     BidAction.enchere(120 + ordinary_credit, ta))
                if credit:
                    state.apply(expected)
                    state.apply(BidAction.enchere(expected.points + 10, Suit.CARREAU))
                    state.apply(BidAction.enchere(expected.points + 20, ta))
                    state.apply(BidAction.passe())
                    self.assertEqual(bot.choose_bid(hand, state, state.legal_actions()), BidAction.passe())
                # A fresh partner TA opening still asks for the whole hand.
                bot.notify_donne_start()
                fresh = BiddingState(dealer=1)
                fresh.apply(BidAction.enchere(100, ta))
                fresh.apply(BidAction.passe())
                self.assertEqual(bot.choose_bid(hand, fresh, fresh.legal_actions()),
                                 BidAction.enchere(100 + ordinary_credit, ta))

    def test_defender_keeps_nine_under_possible_jack_on_requested_trump(self):
        # Reported 120-spade deal: hearts 8/J/A/9, then spades 7/?/J
        # and partner's club discard. The 8 climbs legally and keeps our 9
        # master once the enemy J has fallen. Keep historical versions as controls.
        first = list(zip([1, 2, 3, 0], cards("8_COEUR", "V_COEUR", "A_COEUR", "9_COEUR")))
        held = cards("9_PIQUE", "8_PIQUE", "D_COEUR", "V_TREFLE", "9_TREFLE", "10_CARREAU", "7_CARREAU")
        for version in ("brooklyn_v1", "brooklyn_v2", "brooklyn_v3", "brooklyn_v4", "brooklyn_v5"):
            bot = create_bot(version, 0)
            bot.notify_contract(Contract(3, 1, 120, Suit.PIQUE, False))
            bot.notify_trick_result(first, 3)
            trick = TrickState(3, Suit.PIQUE, [(3, cards("7_PIQUE")[0])])
            legal = trick.legal_cards_for(held)
            self.assertEqual(set(legal), set(cards("9_PIQUE", "8_PIQUE")))
            chosen = bot.choose_card(held, trick, legal)
            expected = "9_PIQUE" if version == "brooklyn_v4" else "8_PIQUE"
            self.assertEqual(chosen, cards(expected)[0], version)
            for seat, card in [(0, chosen), (1, cards("V_PIQUE")[0]), (2, cards("7_TREFLE")[0])]:
                trick.play(seat, card)
            self.assertEqual(trick.winner(), 1)
            self.assertEqual(trick.points(), 34 if version == "brooklyn_v4" else 20)
            bot.notify_trick_result(trick.plays, trick.winner())
            if version == "brooklyn_v5":
                remaining = [c for c in held if c != chosen]
                self.assertTrue(bot._is_master(cards("9_PIQUE")[0], Suit.PIQUE, trick))
                following = TrickState(1, Suit.PIQUE, [(1, cards("A_PIQUE")[0]), (2, cards("8_TREFLE")[0]),
                                                     (3, cards("R_PIQUE")[0])])
                self.assertEqual(bot.choose_card(remaining, following, following.legal_cards_for(remaining)),
                                 cards("9_PIQUE")[0])

        # Same decision in third seat; retain last-seat cashing, the forced
        # climb over Q and the existing protection of a now-master 9.
        for plays, fallen, expected in (
            ([(2, "7_PIQUE"), (3, "7_TREFLE")], (), "8_PIQUE"),
            ([(1, "7_PIQUE"), (2, "7_TREFLE"), (3, "8_COEUR")], (), "9_PIQUE"),
            ([(3, "D_PIQUE")], (), "9_PIQUE"),
            ([(3, "7_PIQUE")], (Rank.VALET,), "8_PIQUE"),
        ):
            bot = create_bot("brooklyn_v5", 0)
            bot.notify_contract(Contract(3, 1, 120, Suit.PIQUE, False))
            bot.played_by_suit[Suit.PIQUE].update(fallen)
            trick = TrickState(plays[0][0], Suit.PIQUE, [(p, cards(c)[0]) for p, c in plays])
            self.assertEqual(bot.choose_card(held, trick, trick.legal_cards_for(held)), cards(expected)[0])

        # Public trump void behind us makes the A safe despite the unseen J:
        # keep banking its points, rather than always playing the lowest trump.
        bot = create_bot("brooklyn_v5", 0)
        bot.notify_contract(Contract(3, 1, 120, Suit.PIQUE, False))
        bot.notify_trick_result(list(zip([2, 3, 0, 1], cards("9_PIQUE", "R_PIQUE", "7_PIQUE", "7_COEUR"))), 2)
        hand = cards("A_PIQUE", "10_PIQUE", "D_COEUR")
        trick = TrickState(2, Suit.PIQUE, list(zip([2, 3], cards("8_PIQUE", "D_PIQUE"))))
        self.assertEqual(bot.choose_card(hand, trick, trick.legal_cards_for(hand)), cards("A_PIQUE")[0])

    def test_trump_hunt_then_bank_points_with_public_information(self):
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
        # Complete first trump round: after V/R/8/7, our 9/A/10 and the
        # publicly located Q account for every remaining trump. Do not hunt
        # partner's rebelote; do draw it when the holder is an opponent.
        for version, holder, first in product(
                range(1, 6), (2, 1), ("R_PIQUE", "D_PIQUE")):
            mate = "D_PIQUE" if first == "R_PIQUE" else "R_PIQUE"
            bot = create_bot("brooklyn_v" + str(version), 0)
            bot.notify_contract(contract())
            hand = cards("V_PIQUE", "9_PIQUE", "A_PIQUE", "10_PIQUE",
                         "A_COEUR", "7_COEUR", "7_TREFLE", "7_CARREAU")
            plays = list(zip(range(4), cards("V_PIQUE", "8_PIQUE", first, "7_PIQUE")
                             if holder == 2 else cards("V_PIQUE", first, "8_PIQUE", "7_PIQUE")))
            current = TrickState(0, Suit.PIQUE, plays)
            # Before the actual announcement, the unplayed mate is unlocated.
            self.assertTrue(bot._opponents_have_trumps(hand, current))
            bot.notify_belote(holder, cards(first)[0])
            self.assertEqual(bot.known_card_owner(cards(mate)[0]), holder)
            self.assertEqual(bot._opponents_have_trumps(hand, current), holder == 1)
            bot.notify_trick_result(plays, 0)
            hand.remove(cards("V_PIQUE")[0])
            lead = TrickState(0, Suit.PIQUE)
            expected = "A_COEUR" if holder == 2 else "9_PIQUE"
            self.assertEqual(bot.choose_card(hand, lead, lead.legal_cards_for(hand)), cards(expected)[0])
            bot.notify_donne_start()
            self.assertIsNone(bot.known_card_owner(cards(mate)[0]))

        # Real game 8c41a72bf410469cad63f751b8216de5, deal 2. Nora's
        # last 9 must not chase David's known rebelote just because he opened
        # spades. Only A/8 are still unlocated after the first trump round.
        for version, announced, expected in (("brooklyn_v4", True, "9_PIQUE"),
                                             ("brooklyn_v5", True, "A_CARREAU"),
                                             ("brooklyn_v5", False, "9_PIQUE")):
            bot = create_bot(version, 1)
            hand = cards("A_CARREAU", "9_PIQUE", "8_COEUR", "V_PIQUE",
                         "7_COEUR", "R_CARREAU", "9_COEUR", "9_CARREAU")
            auction = BiddingState(dealer=3)
            for action in (BidAction.passe(), BidAction.enchere(80, ContractMode.TOUT_ATOUT),
                           BidAction.passe(), BidAction.enchere(90, Suit.PIQUE),
                           BidAction.enchere(100, Suit.COEUR), BidAction.enchere(110, Suit.PIQUE),
                           BidAction.passe(), BidAction.passe(), BidAction.passe()):
                if auction.current_player == 1:
                    bot.choose_bid(hand, auction, auction.legal_actions())
                auction.apply(action)
            bot.notify_contract(auction.contract)
            self.assertEqual(bot._trump_opener, 3)
            first = list(zip((0, 1, 2, 3), cards("V_COEUR", "7_COEUR", "R_COEUR", "A_COEUR")))
            bot.notify_trick_result(first, 3)
            hand.remove(cards("7_COEUR")[0])
            if announced:
                bot.notify_belote(3, cards("D_PIQUE")[0])
            second = list(zip((3, 0, 1, 2), cards("D_PIQUE", "7_PIQUE", "V_PIQUE", "10_PIQUE")))
            bot.notify_trick_result(second, 1)
            hand.remove(cards("V_PIQUE")[0])
            lead = TrickState(1, Suit.PIQUE)
            self.assertEqual(bot.known_card_owner(cards("R_PIQUE")[0]), 3 if announced else None)
            self.assertTrue(bot._opponents_have_trumps(hand, lead))
            self.assertEqual(bot.choose_card(hand, lead, lead.legal_cards_for(hand)), cards(expected)[0])
            # Keeping the 9 at the lead never overrides forced follow/cutting.
            for led in ("8_PIQUE", "7_TREFLE"):
                forced = TrickState(0, Suit.PIQUE, [(0, cards(led)[0])])
                self.assertEqual(bot.choose_card(hand, forced, forced.legal_cards_for(hand)), cards("9_PIQUE")[0])

        bot = BrooklynBot(0)
        bot.notify_contract(contract())
        hand = cards("V_PIQUE", "9_PIQUE", "A_PIQUE", "7_PIQUE", "A_COEUR", "R_COEUR", "10_TREFLE", "7_CARREAU")
        for expected, others in [
            ("V_PIQUE", cards("R_PIQUE", "D_PIQUE", "10_PIQUE")),
            ("9_PIQUE", cards("8_PIQUE", "7_COEUR", "7_TREFLE")),
        ]:
            trick = TrickState(leader=0, atout=Suit.PIQUE)
            chosen = bot.choose_card(hand, trick, trick.legal_cards_for(hand))
            self.assertEqual(chosen, cards(expected)[0])
            hand.remove(chosen)
            plays = [(0, chosen)] + list(enumerate(others, 1))
            bot.notify_trick_result(plays, trick_winner(plays, Suit.PIQUE))
        # All enemy trumps are out: do not draw partner's remaining trumps.
        lead = TrickState(leader=0, atout=Suit.PIQUE)
        self.assertEqual(bot.choose_card(hand, lead, list(hand)), cards("A_COEUR")[0])

        # Without the jack, draw small rather than sacrifice the nine.
        bot.notify_contract(contract())
        short = cards("9_PIQUE", "R_PIQUE", "7_PIQUE", "A_COEUR")
        self.assertEqual(bot.choose_card(short, lead, short), cards("7_PIQUE")[0])
        # A singleton trump is not automatically hoarded by the attacking team.
        short = cards("7_PIQUE", "A_COEUR")
        self.assertEqual(bot.choose_card(short, lead, short), short[0])
        conservative = BrooklynBotV3(0)
        conservative.notify_contract(contract())
        for trump in ("7_PIQUE", "V_PIQUE"):
            short = cards(trump, "A_COEUR")
            self.assertEqual(conservative.choose_card(short, lead, short), short[0])
            # A cut is not a round of trump drawing: still return trump.
            conservative.notify_trick_result(list(zip([3, 0, 1, 2],
                cards("7_TREFLE", "R_TREFLE", "8_PIQUE", "9_TREFLE"))), 1)
            self.assertEqual(conservative.choose_card(short, lead, short), short[0])
            conservative.notify_trick_result(list(zip([1, 2, 3, 0],
                cards("8_PIQUE", "D_PIQUE", "R_PIQUE", "A_PIQUE"))), 0)
            self.assertEqual(conservative.choose_card(short, lead, short), short[1])
            conservative.notify_donne_start()
            conservative.notify_contract(contract())
        self.assertEqual(conservative.choose_card(cards("V_PIQUE"), lead, cards("V_PIQUE")), cards("V_PIQUE")[0])
        for trump_suit, hand in [
            (Suit.COEUR, cards("A_PIQUE", "R_PIQUE", "V_PIQUE", "7_PIQUE", "7_COEUR", "A_TREFLE", "9_TREFLE", "8_CARREAU")),
            (Suit.CARREAU, cards("R_PIQUE", "V_PIQUE", "8_PIQUE", "A_COEUR", "10_COEUR", "V_COEUR", "8_TREFLE", "A_CARREAU")),
        ]:
            nora = BrooklynBotV3(1)
            nora.notify_contract(Contract(player=1, team=1, points=90, suit=trump_suit, is_capot=False))
            first_lead = TrickState(leader=1, atout=trump_suit)
            self.assertEqual(nora.choose_card(hand, first_lead, hand).suit, trump_suit)

        for team in (0, 1):
            bot.notify_contract(contract(team))
            hand = cards("A_COEUR", "R_COEUR", "7_PIQUE")
            for plays in [list(zip([3], cards("D_COEUR"))),
                          list(zip([1, 2, 3], cards("D_COEUR", "7_COEUR", "8_COEUR")))]:
                trick = TrickState(leader=plays[0][0], atout=Suit.PIQUE, plays=plays)
                self.assertEqual(bot.choose_card(hand, trick, trick.legal_cards_for(hand)), hand[0])
            # Last seat still cashes the highest winner with all enemy trumps out.
            bot.played_by_suit[Suit.PIQUE] = set(Rank) - {Rank.SEPT}
            self.assertEqual(bot.choose_card(hand, trick, trick.legal_cards_for(hand)),
                             cards("A_COEUR")[0])

        for bot_class in (BrooklynBot, BrooklynBotV2, BrooklynBotV3, BrooklynBotV4):
            # Keep the sure J when Q already wins; lead J on the next trick.
            nora = bot_class(1)
            nora.notify_contract(Contract(player=1, team=1, points=80, suit=Suit.COEUR, is_capot=False))
            nora_hand = cards("A_PIQUE", "V_COEUR", "10_COEUR", "D_COEUR", "R_TREFLE", "9_TREFLE", "10_CARREAU", "V_CARREAU")
            reported = TrickState(leader=2, atout=Suit.COEUR,
                                  plays=list(zip([2, 3, 0], cards("7_COEUR", "8_COEUR", "7_TREFLE"))))
            winner_card = nora.choose_card(nora_hand, reported, reported.legal_cards_for(nora_hand))
            self.assertEqual(winner_card, cards("D_COEUR")[0])
            reported.play(1, winner_card)
            nora_hand.remove(winner_card)
            nora.notify_trick_result(reported.plays, reported.winner())
            next_trick = TrickState(leader=1, atout=Suit.COEUR)
            self.assertEqual(nora.choose_card(nora_hand, next_trick, next_trick.legal_cards_for(nora_hand)),
                             cards("V_COEUR")[0])
            leader_bot = bot_class(0)
            leader_bot.notify_contract(contract())
            lead_hand = cards("9_PIQUE", "A_PIQUE", "7_PIQUE", "A_COEUR")
            self.assertEqual(leader_bot.choose_card(lead_hand, lead, lead_hand), cards("7_PIQUE")[0])
            leader_bot.played_by_suit[Suit.PIQUE].add(Rank.VALET)
            self.assertEqual(leader_bot.choose_card(lead_hand, lead, lead_hand), cards("9_PIQUE")[0])
            # V4 attack cashes a sure winner in seats 2/3, preserves it last.
            for team in (0, 1):
                ace_bot = bot_class(0)
                ace_bot.notify_contract(contract(team))
                ace_hand = cards("A_COEUR", "R_COEUR", "7_PIQUE")
                for plays, expected in (
                    ([(3, cards("D_COEUR")[0])], "A_COEUR"),
                    (list(zip([2, 3], cards("10_COEUR", "7_COEUR"))), "R_COEUR"),
                ):
                    ace_trick = TrickState(leader=plays[0][0], atout=Suit.PIQUE, plays=plays)
                    self.assertEqual(ace_bot.choose_card(ace_hand, ace_trick, ace_trick.legal_cards_for(ace_hand)),
                                     cards(expected)[0])
                for plays in (
                    [(3, cards("D_PIQUE")[0])],
                    list(zip([2, 3], cards("D_PIQUE", "7_PIQUE"))),
                    list(zip([1, 2, 3], cards("D_PIQUE", "7_PIQUE", "8_PIQUE"))),
                ):
                    taker = bot_class(0)
                    taker.notify_contract(contract(team))
                    hand = cards("V_PIQUE", "R_PIQUE", "A_COEUR")
                    trick = TrickState(leader=plays[0][0], atout=Suit.PIQUE, plays=plays)
                    keep_master = bot_class is BrooklynBotV4 and (team == 1 or len(plays) == 3)
                    old_small_winner = bot_class is not BrooklynBotV4 and team == 0
                    self.assertEqual(taker.choose_card(hand, trick, trick.legal_cards_for(hand)),
                                     cards("R_PIQUE" if keep_master or old_small_winner else "V_PIQUE")[0])
                # Cutting differs from following trump. Defence stays unchanged.
                for plays, attack_card in (
                    ([(3, cards("A_COEUR")[0])], "7_PIQUE"),
                    (list(zip([2, 3], cards("7_COEUR", "A_COEUR"))), "7_PIQUE"),
                    (list(zip([1, 2, 3], cards("7_COEUR", "8_COEUR", "A_COEUR"))), "7_PIQUE"),
                    (list(zip([2, 3], cards("7_COEUR", "8_PIQUE"))), "R_PIQUE"),
                    (list(zip([2, 3], cards("7_COEUR", "9_PIQUE"))), "V_PIQUE"),
                ):
                    taker = bot_class(0)
                    taker.notify_contract(contract(team))
                    hand = cards("V_PIQUE", "R_PIQUE", "7_PIQUE", "7_TREFLE")
                    trick = TrickState(leader=plays[0][0], atout=Suit.PIQUE, plays=plays)
                    self.assertEqual(taker.choose_card(hand, trick, trick.legal_cards_for(hand)),
                                     cards(attack_card if team == 0 else "V_PIQUE")[0])
            for team in (0, 1):
                for last, ace_out, expected in [
                    (False, False, "R_COEUR"),
                    (False, True, "10_COEUR"),
                    (True, False, "10_COEUR"),
                    (True, True, "10_COEUR"),
                ]:
                    taker = bot_class(0)
                    taker.notify_contract(contract(team))
                    hand = cards("10_COEUR", "R_COEUR", "7_PIQUE")
                    if ace_out:
                        taker.played_by_suit[Suit.COEUR].add(Rank.AS)
                    plays = (list(zip([1, 2, 3], cards("D_COEUR", "7_COEUR", "8_COEUR"))) if last
                             else list(zip([2, 3], cards("7_COEUR", "D_COEUR"))))
                    trick = TrickState(leader=plays[0][0], atout=Suit.PIQUE, plays=plays)
                    self.assertEqual(taker.choose_card(hand, trick, trick.legal_cards_for(hand)), cards(expected)[0])

        # Nora's reported defence: Q, 8, discard; K wins without spending J.
        nora = BrooklynBotV4(1)
        nora.notify_contract(Contract(player=2, team=0, points=90, suit=Suit.COEUR, is_capot=False))
        hand = cards("V_COEUR", "R_COEUR", "7_COEUR", "10_PIQUE", "R_PIQUE", "10_CARREAU", "V_CARREAU", "8_CARREAU")
        trick = TrickState(leader=2, atout=Suit.COEUR,
                           plays=list(zip([2, 3, 0], cards("D_COEUR", "8_COEUR", "7_PIQUE"))))
        self.assertEqual(nora.choose_card(hand, trick, trick.legal_cards_for(hand)), cards("R_COEUR")[0])
        # David's 100-diamond deal: after 7/A/9/8 of spades, partner's Q
        # beats J on the next trick. Nora must not spend her singleton trump 9.
        first = list(zip([2, 3, 0, 1], cards("7_PIQUE", "A_PIQUE", "9_PIQUE", "8_PIQUE")))
        for version in ("brooklyn_v4", "brooklyn_v5"):
            nora = create_bot(version, 1)
            nora.notify_contract(Contract(player=2, team=0, points=100, suit=Suit.CARREAU, is_capot=False))
            nora.notify_trick_result(first, 3)
            hand = cards("R_COEUR", "9_COEUR", "7_COEUR", "A_TREFLE", "9_TREFLE", "7_TREFLE", "9_CARREAU")
            trick = TrickState(3, Suit.CARREAU, list(zip([3, 0], cards("D_PIQUE", "V_PIQUE"))))
            chosen = nora.choose_card(hand, trick, trick.legal_cards_for(hand))
            if version == "brooklyn_v4":
                self.assertEqual(chosen, cards("9_CARREAU")[0])  # Published control.
            else:
                self.assertNotEqual(chosen.suit, Suit.CARREAU)
                self.assertEqual(chosen.points(Suit.CARREAU), 0)

        # Reported defence: 8/Q/A/9 spades, then enemy K of hearts with
        # our 10/J/7. The only current winner is unsafe; duck with 7 in V5.
        # The historical versions remain witnesses of the old 10 play.
        first = list(zip([2, 3, 0, 1], cards("8_PIQUE", "D_PIQUE", "A_PIQUE", "9_PIQUE")))
        hand = cards("10_COEUR", "V_COEUR", "7_COEUR", "D_TREFLE", "R_CARREAU", "V_CARREAU", "9_CARREAU")
        for atout in (Suit.CARREAU, Suit.TREFLE):
            for version in ("brooklyn_v1", "brooklyn_v2", "brooklyn_v3", "brooklyn_v4", "brooklyn_v5"):
                nora = create_bot(version, 1)
                nora.notify_contract(Contract(2, 0, 80, atout, False))
                nora.notify_trick_result(first, 0)
                trick = TrickState(0, atout, [(0, cards("R_COEUR")[0])])
                chosen = nora.choose_card(hand, trick, trick.legal_cards_for(hand))
                self.assertEqual(chosen, cards("7_COEUR" if version == "brooklyn_v5" else "10_COEUR")[0])
                for seat, card in [(1, chosen), (2, cards("A_COEUR")[0]), (3, cards("8_COEUR")[0])]:
                    trick.play(seat, card)
                self.assertEqual(trick.winner(), 2)
                self.assertEqual(trick.points(), 15 if version == "brooklyn_v5" else 25)
            # Preserve the decision boundaries: cash a safe or last-seat 10,
            # keep attacking policy, and respect a forced singleton.
            for team, plays, fallen_ace, held, expected in (
                (0, [(0, "R_COEUR")], False, hand, "7_COEUR"),
                (0, [(3, "D_COEUR"), (0, "R_COEUR")], False, hand, "7_COEUR"),
                (0, [(0, "R_COEUR")], True, hand, "10_COEUR"),
                (0, [(2, "R_COEUR"), (3, "9_COEUR"), (0, "D_COEUR")], False, hand, "10_COEUR"),
                (1, [(0, "R_COEUR")], False, hand, "10_COEUR"),
                (0, [(0, "R_COEUR")], False, cards("10_COEUR", "7_CARREAU"), "10_COEUR"),
            ):
                defender = create_bot("brooklyn_v5", 1)
                defender.notify_contract(Contract(team, team, 80, atout, False))
                defender.notify_trick_result(first, 0)
                if fallen_ace:
                    defender.played_by_suit[Suit.COEUR].add(Rank.AS)
                trick = TrickState(plays[0][0], atout,
                                   [(seat, cards(code)[0]) for seat, code in plays])
                self.assertEqual(defender.choose_card(held, trick, trick.legal_cards_for(held)), cards(expected)[0])

        for atout, expected in ((ContractMode.SANS_ATOUT, "10_COEUR"),
                                (ContractMode.TOUT_ATOUT, "V_COEUR"), (Suit.COEUR, "10_COEUR")):
            defender = create_bot("brooklyn_v5", 1)
            defender.notify_contract(Contract(2, 0, 80, atout, False))
            trick = TrickState(0, atout, [(0, cards("R_COEUR")[0])])
            self.assertEqual(defender.choose_card(hand, trick, trick.legal_cards_for(hand)), cards(expected)[0])

        # Partner K with our 10/7: do not add 10 under a possible A in third
        # seat; bank it in last seat. A future master/ace stays protected.
        for atout in (Suit.CARREAU, ContractMode.SANS_ATOUT):
            for held, ace_out, third, last in (
                (("10_TREFLE", "7_TREFLE"), False, "7_TREFLE", "10_TREFLE"),
                (("10_TREFLE", "7_TREFLE"), True, "7_TREFLE", "7_TREFLE"),
                (("A_TREFLE", "7_TREFLE"), False, "A_TREFLE", "7_TREFLE"),
                (("A_TREFLE", "10_TREFLE"), False, "A_TREFLE", "A_TREFLE"),
                (("10_TREFLE",), False, "10_TREFLE", "10_TREFLE"),
            ):
                for position, plays, expected in (
                    (3, list(zip([2, 3], cards("R_TREFLE", "8_TREFLE"))), third),
                    (4, list(zip([1, 2, 3], cards("8_TREFLE", "R_TREFLE", "9_TREFLE"))), last),
                ):
                    defender = create_bot("brooklyn_v5", 0)
                    defender.notify_contract(Contract(1, 1, 80, atout, False))
                    if ace_out:
                        defender.played_by_suit[Suit.TREFLE].add(Rank.AS)
                    hand = cards(*held)
                    trick = TrickState(plays[0][0], atout, plays)
                    self.assertEqual(defender.choose_card(hand, trick, trick.legal_cards_for(hand)),
                                     cards(expected)[0], (atout, position, held))
        # Publicly fallen honours promote the next master; mandatory climbing
        # still spends it when necessary. Risk only a small winner before last.
        for team in (0, 1):
            for held, played, lead_card, early_attack, preserved in (
                (("V_PIQUE", "7_PIQUE"), (), "9_PIQUE", "V_PIQUE", "V_PIQUE"),
                (("9_PIQUE", "R_PIQUE", "7_PIQUE"), (), "D_PIQUE", "R_PIQUE", "9_PIQUE"),
                (("A_PIQUE", "R_PIQUE", "7_PIQUE"), (), "D_PIQUE", "R_PIQUE", "A_PIQUE"),
                (("A_PIQUE", "R_PIQUE", "7_PIQUE"), (Rank.VALET, Rank.NEUF), "D_PIQUE", "A_PIQUE", "R_PIQUE"),
                (("9_PIQUE", "R_PIQUE", "7_PIQUE"), (Rank.VALET,), "D_PIQUE", "9_PIQUE", "R_PIQUE"),
                (("R_PIQUE", "8_PIQUE"), (Rank.VALET, Rank.NEUF, Rank.AS, Rank.DIX), "7_PIQUE", "R_PIQUE", "8_PIQUE"),
                (("9_PIQUE", "A_PIQUE"), (), "V_PIQUE", "A_PIQUE", "A_PIQUE"),
            ):
                for position in (2, 3, 4):
                    taker = BrooklynBotV4(0)
                    taker.notify_contract(contract(team))
                    taker.played_by_suit[Suit.PIQUE].update(played)
                    hand = cards(*held)
                    leader = 5 - position
                    plays = list(zip(range(leader, 4), cards(lead_card, "7_COEUR", "7_TREFLE")[:position - 1]))
                    trick = TrickState(leader=leader, atout=Suit.PIQUE, plays=plays)
                    expected = early_attack if team == 0 and position < 4 else preserved
                    self.assertEqual(taker.choose_card(hand, trick, trick.legal_cards_for(hand)), cards(expected)[0])

        bot.notify_contract(contract(1))  # Defence cashes side aces, not a trump hunt.
        hand = cards("V_PIQUE", "9_PIQUE", "A_COEUR", "R_COEUR")
        self.assertEqual(bot.choose_card(hand, lead, hand), cards("A_COEUR")[0])
        plays = list(zip([0, 1, 2, 3], cards("R_COEUR", "A_COEUR", "7_COEUR", "8_COEUR")))
        bot.notify_trick_result(plays, 1)
        self.assertTrue(all(Suit.PIQUE not in suits for suits in bot.void_suits.values()))
        # Discarding on a winning partner does not prove a lack of trump either.
        bot.notify_contract(contract())
        plays = list(zip([0, 1, 2, 3], cards("A_COEUR", "7_TREFLE", "8_TREFLE", "9_TREFLE")))
        bot.notify_trick_result(plays, 0)
        self.assertIn(Suit.PIQUE, bot.void_suits[1])
        self.assertNotIn(Suit.PIQUE, bot.void_suits[2])
        # Load partner's safe ace, rather than discard a worthless card.
        bot.notify_contract(contract())
        hand = cards("10_COEUR", "7_COEUR")
        trick = TrickState(leader=2, atout=Suit.PIQUE,
                           plays=list(zip([2, 3], cards("A_COEUR", "R_COEUR"))))
        self.assertEqual(bot.choose_card(hand, trick, trick.legal_cards_for(hand)), hand[0])

        # Charge likely-lost points, not a future ace, onto partner's trump.
        # A-10 and a publicly endangered late ace are the deliberate exceptions.
        for bot_class in (BrooklynBot, BrooklynBotV2, BrooklynBotV3, BrooklynBotV4):
            for hand, expected, late_cut_risk in [
                (cards("A_COEUR", "10_TREFLE", "R_CARREAU", "7_CARREAU"), "10_TREFLE", False),
                (cards("A_COEUR", "R_COEUR", "7_TREFLE"), "R_COEUR", False),
                (cards("A_COEUR", "7_TREFLE", "8_CARREAU"), "7_TREFLE", False),
                (cards("A_COEUR", "10_COEUR", "7_CARREAU"), "A_COEUR", False),
                (cards("A_COEUR", "7_TREFLE"), "7_TREFLE", False),
                (cards("A_COEUR", "7_TREFLE"), "A_COEUR", True),
                (cards("A_COEUR", "R_TREFLE", "8_CARREAU"), "R_TREFLE", True),
                (cards("A_COEUR", "9_PIQUE"), "9_PIQUE", False),
                (cards("A_COEUR"), "A_COEUR", False),
            ]:
                feeder = bot_class(0)
                feeder.notify_contract(contract())
                if late_cut_risk:
                    # Seat 1 discards on partner 3, proving hearts void but NOT
                    # trump void. Our heart ace may be cut if kept for later.
                    history = list(zip([3, 0, 1, 2], cards("10_COEUR", "8_COEUR", "7_CARREAU", "D_COEUR")))
                    feeder.notify_trick_result(history, 3)
                trick = TrickState(leader=2, atout=Suit.PIQUE,
                                   plays=list(zip([2, 3], cards("V_PIQUE", "7_PIQUE"))))
                if any(c.suit == Suit.PIQUE for c in hand):
                    # Void in diamonds with partner master: both the trump and
                    # ace are legal, so this really tests the non-ace fallback.
                    trick = TrickState(leader=1, atout=Suit.PIQUE,
                                       plays=list(zip([1, 2, 3], cards("8_CARREAU", "V_PIQUE", "9_CARREAU"))))
                self.assertEqual(feeder.choose_card(hand, trick, trick.legal_cards_for(hand)), cards(expected)[0])

    def test_catalog_and_complete_seeded_games(self):
        info = get_bot_info("brooklyn_v1")
        self.assertEqual((info["family"], info["author"]), ("Brooklyn", "David"))
        self.assertEqual(len(set(info["names"])), 4)
        for bot_id, seed in product(("brooklyn_v1", "brooklyn_v2", "brooklyn_v3", "brooklyn_v4", "brooklyn_v5"), range(4)):
            players = {seat: create_bot(bot_id, seat) for seat in range(4)}
            self.assertTrue(all(isinstance(bot, BrooklynBot) for bot in players.values()))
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
