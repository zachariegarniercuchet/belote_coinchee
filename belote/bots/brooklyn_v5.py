"""V4 foundations, suit-switch support and explicit partner priorities."""

from ..bidding import ActionType, CoincheState
from ..cards import Card, ContractMode, Rank, Suit
from ..trick import partner_of, team_of, trick_winner
from .brooklyn_modes import mode_value
from .brooklyn_calls import IndirectCalls, choose_discard, master
from .brooklyn_v4 import BrooklynBotV4


class BrooklynBotV5(BrooklynBotV4):
    def _reset_donne_state(self):
        super()._reset_donne_state()
        self.calls = IndirectCalls()
        self._call_trick_seen = False

    def notify_donne_start(self):
        super().notify_donne_start()
        self.calls = IndirectCalls()
        self._call_trick_seen = False

    def notify_trick_result(self, plays, winner):
        if self._call_trick_seen:
            self.calls.observe(self, plays, winner)
        # Automatic claims never invoke choose_card: they carry no discard intent.
        super().notify_trick_result(plays, winner)
        self.calls.forget_played(plays)
        self._call_trick_seen = False

    def _opening_value(self, hand, suit):
        ceiling = super()._opening_value(hand, suit)
        if ceiling is None:
            return None
        ranks = {c.rank for c in hand if c.suit == suit}
        honours = ranks & {Rank.VALET, Rank.NEUF}
        if not honours:
            return None
        # An independent 90 describes J/9. With only one, require length
        # or belote as compensation; side points alone do not replace it.
        if len(honours) == 1 and len(ranks) < 5 and not {Rank.ROI, Rank.DAME} <= ranks:
            return min(ceiling, 80)
        return ceiling

    def _mode_opening(self, hand, mode, *, on_lead=False):
        ceiling = super()._mode_opening(hand, mode, on_lead=on_lead)
        if mode is not ContractMode.TOUT_ATOUT or not ceiling:
            return ceiling
        value, controls = mode_value(hand, mode, on_lead=on_lead)
        if controls < 3 and value < 30:
            return 0
        jacks = sum(c.rank == Rank.VALET for c in hand)
        if jacks < 3 and controls < 4:
            return min(ceiling, 80)
        return ceiling

    def _draw_trump(self, hand, trick, legal):
        if self.is_attacking and self.contract.coinche_state is not CoincheState.NONE:
            return None
        if (self.is_attacking and self._trump_led
                and sum(c.suit == trick.atout for c in hand) == 1
                and any(c.suit != trick.atout for c in legal)):
            voids = self._known_voids(trick)
            opponents = [p for p in range(4) if team_of(p) != team_of(self.player_id)
                         and trick.atout not in voids[p]]
            possible = sum(any(self.known_card_owner(Card(rank, trick.atout)) in (None, p)
                               for p in opponents)
                           for rank in self._unknown_ranks(trick.atout, hand, trick))
            if possible <= 2:
                # A low-yield hunt is not worth our last trump control merely
                # because partner named the suit first. Publicly located
                # partner cards are not enemy targets; no hidden hands used.
                return None
        return super()._draw_trump(hand, trick, legal)

    def _bank_short_trumps(self, hand, trick, legal):
        """Feed the stronger of two trumps before an enemy nine can take it."""
        suit = trick.plays[0][1].suit
        partner = partner_of(self.player_id)
        pair = [c for c in hand if c.suit == suit]
        if (len(pair) != 2 or any(c.rank is Rank.NEUF for c in pair)
                or trick.plays[0][0] != partner or trick_winner(trick.plays, trick.atout) != partner):
            return None
        top = min(pair, key=lambda c: c.strength_index(trick.atout))
        if top not in legal or self._hypo_winner(trick, top) != partner:
            return None
        unknown = self._unknown_ranks(suit, hand, trick)
        voids = self._known_voids(trick)
        enemies = [p for p in range(4) if team_of(p) != team_of(self.player_id)]

        def possible(rank, seats):
            return any(suit not in voids[p] and self.known_card_owner(Card(rank, suit)) in (None, p)
                       for p in seats)

        if Rank.NEUF not in unknown or not possible(Rank.NEUF, enemies):
            return None
        later = [(self.player_id + n) % 4 for n in range(1, 4 - len(trick.plays))
                 if team_of((self.player_id + n) % 4) != team_of(self.player_id)]
        lead = trick.plays[0][1]
        if any(Card(rank, suit).strength_index(trick.atout) < lead.strength_index(trick.atout)
               and possible(rank, later) for rank in unknown):
            return None
        return top

    def _defensive_cut(self, hand, trick, legal):
        """Keep a master with spare trump length; bank a threatened lower card."""
        atout = trick.atout
        if (not self.is_defending or self.contract.is_capot
                or not isinstance(atout, Suit) or not trick.plays
                or trick.plays[0][1].suit == atout
                or trick_winner(trick.plays, atout) == partner_of(self.player_id)):
            return None
        trumps = [c for c in hand if c.suit == atout]
        winners = [c for c in legal if c.suit == atout
                   and self._hypo_winner(trick, c) == self.player_id]
        if not any(self._is_master(c, atout, trick) for c in winners):
            return None
        voids = self._known_voids(trick)
        opponents = [p for p in range(4) if team_of(p) != team_of(self.player_id)
                     and atout not in voids[p]]
        outside = [rank for rank in self._unknown_ranks(atout, hand, trick)
                   if any(self.known_card_owner(Card(rank, atout)) in (None, p) for p in opponents)]
        if not outside or len(trumps) <= len(outside):
            return None
        lower = [c for c in winners if not self._is_master(c, atout, trick)]
        if not lower:
            return None
        # A majority of remaining trumps lets us keep control after an overcut.
        # Spending the master first can expose A/10 to the missing nine later.
        safe = [c for c in lower if self._reasonably_safe(hand, trick, c)]
        return max(safe or lower, key=lambda c: (c.points(atout), -c.atout_strength_index()))

    def _bank_partner_points(self, hand, trick, legal):
        """Last defender: bank vulnerable points, including by overtaking."""
        atout = trick.atout
        tens = {c.suit for c in hand if c.rank == Rank.DIX}
        voids = self._known_voids(trick)
        unknown_trumps = self._unknown_ranks(atout, hand, trick) if isinstance(atout, Suit) else set()

        def preserve(card):
            if card.rank == Rank.AS and card.suit != atout:
                if card.suit in tens:
                    return False  # Cash A while keeping our 10 next.
                endangered = len(hand) <= 2 and bool(unknown_trumps) and any(
                    team_of(p) != team_of(self.player_id) and card.suit in voids[p]
                    and atout not in voids[p]
                    and any(self.known_card_owner(Card(rank, atout)) in (None, p)
                            for rank in unknown_trumps) for p in range(4))
                return not endangered
            # Also preserve a sequence covered by our own higher cards.
            return not any(self._strength(Card(rank, card.suit), atout) < self._strength(card, atout)
                           for rank in self._unknown_ranks(card.suit, hand, trick))

        disposable = [c for c in legal if not preserve(c)]
        if disposable:
            return max(disposable, key=lambda c: (
                c.points(atout), sum(h.suit == c.suit for h in hand) == 1,
                self._strength(c, atout)))
        # All legal cards are protected: one still has to be played.
        return min(legal, key=lambda c: (c.points(atout), -self._strength(c, atout)))

    def _sa_keep_entry(self, hand, trick, legal, card):
        """Stop an exhausted purge that only gives a known opponent the lead."""
        if trick.atout is not ContractMode.SANS_ATOUT or master(self, card, hand, trick):
            return card
        suit = card.suit
        voids = self._known_voids(trick)
        partner = partner_of(self.player_id)
        opponents = [p for p in range(4) if team_of(p) != team_of(self.player_id) and suit not in voids[p]]
        if suit not in voids[partner] or len(opponents) != 1:
            return card
        held = [c for c in hand if c.suit == suit]
        outside = self._unknown_ranks(suit, hand, trick)
        beaters = [r for r in outside if Card(r, suit).strength_index(trick.atout)
                   < card.strength_index(trick.atout)]
        if not beaters:
            return card
        cheapest = max(beaters, key=lambda r: Card(r, suit).strength_index(trick.atout))

        def winners(cards, unknown):
            return sum(not any(Card(r, suit).strength_index(trick.atout) < c.strength_index(trick.atout)
                               for r in unknown) for c in cards)

        if winners([c for c in held if c != card], outside - {cheapest}) > winners(held, outside):
            return card  # Surrendering this trick can establish additional winners.
        alternatives = [c for c in legal if c.suit != suit]
        if not alternatives:
            return card
        entry = [c for c in alternatives if c.suit not in voids[partner]]
        return super().choose_card(hand, trick, entry) if entry else card

    def choose_card(self, hand, trick_state, legal_cards):
        trick = trick_state
        self._call_trick_seen = True
        discard = choose_discard(self, hand, trick, legal_cards)
        if discard is not None:
            return discard
        if (trick.plays and (trick.atout is ContractMode.TOUT_ATOUT
                            or trick.plays[0][1].suit == trick.atout)):
            charge = self._bank_short_trumps(hand, trick, legal_cards)
            if charge is not None:
                return charge
        cut = self._defensive_cut(hand, trick, legal_cards)
        if cut is not None:
            return cut
        if not trick.plays and trick.atout is ContractMode.SANS_ATOUT:
            if len(hand) == 2:
                isolated_masters = [c for c in legal_cards
                                    if self._is_master(c, trick.atout, trick)
                                    and not self._unknown_ranks(c.suit, hand, trick)]
                if isolated_masters:
                    # Nobody can return this suit after we surrender the lead.
                    # Cash the stranded master before the final trick.
                    return max(isolated_masters, key=lambda c: c.points(trick.atout))
            for suit in Suit:
                held = [c for c in hand if c.suit == suit]
                if len(held) < 2 or len(self._unknown_ranks(suit, hand, trick)) != 1:
                    continue
                top = min(held, key=lambda c: c.strength_index(trick.atout))
                if self._is_master(top, trick.atout, trick):
                    # Cash the master: the only outside card must follow,
                    # establishing every remaining card in our suit.
                    self.mode_purge_suits.add(suit)
        if (not trick.plays and trick.atout is ContractMode.TOUT_ATOUT
                and self.is_defending and self._auction is not None):
            partner = partner_of(self.player_id)
            for seat, action in reversed(self._auction.history):
                if seat == partner and action.type is ActionType.ENCHERE and isinstance(action.suit, Suit):
                    cards = [c for c in legal_cards if c.suit == action.suit]
                    if cards:
                        top = min(cards, key=lambda c: c.strength_index(trick.atout))
                        return top if master(self, top, hand, trick) else max(
                            cards, key=lambda c: c.strength_index(trick.atout))
        if not trick.plays and isinstance(trick.atout, ContractMode):
            base = super().choose_card(hand, trick, legal_cards)
            base = self._sa_keep_entry(hand, trick, legal_cards, base)
            if master(self, base, hand, trick):
                return base
            response = self.calls.choose_lead(self, hand, trick, legal_cards)
            if response is not None:
                return self._sa_keep_entry(hand, trick, legal_cards, response)
            pool = self.calls.lead_pool(self, hand, trick, legal_cards)
            choice = base if len(pool) == len(legal_cards) else super().choose_card(hand, trick, pool)
            return self._sa_keep_entry(hand, trick, legal_cards, choice)
        if (len(legal_cards) <= 1 or not trick.plays
                or trick.atout is ContractMode.TOUT_ATOUT):
            return super().choose_card(hand, trick, legal_cards)
        if (self.is_defending and isinstance(trick.atout, Suit)
                and len(trick.plays) < 3 and trick.plays[0][1].suit == trick.atout):
            winning = [c for c in legal_cards if self._hypo_winner(trick, c) == self.player_id]
            if winning and not any(self._reasonably_safe(hand, trick, c) for c in winning):
                # Climbing is mandatory, but spending extra points under a
                # possible higher enemy trump is not (9/8 on 7 with J unseen).
                return max(winning, key=lambda c: c.atout_strength_index())
        if len(trick.plays) < 3 and trick.plays[0][1].suit != trick.atout:
            # At a suit contract or SA, an exposed 10 is only a current winner.
            # Keep it guarded when an opponent behind can still take it and
            # a cheaper card lets us duck, whether attacking or defending.
            winning = [c for c in legal_cards if self._hypo_winner(trick, c) == self.player_id]
            if (winning and all(c.rank == Rank.DIX and c.suit == trick.plays[0][1].suit
                                for c in winning)
                    and not any(self._reasonably_safe(hand, trick, c) for c in winning)):
                losing = [c for c in legal_cards if c not in winning]
                if losing:
                    return self._discard(hand, trick, losing)
        if trick_winner(trick.plays, trick.atout) != partner_of(self.player_id):
            return super().choose_card(hand, trick, legal_cards)
        if len(trick.plays) == 3:
            if self.is_defending:
                return self._bank_partner_points(hand, trick, legal_cards)
            return super().choose_card(hand, trick, legal_cards)

        staying = [c for c in legal_cards if self._hypo_winner(trick, c) == partner_of(self.player_id)]
        if not staying:
            return super().choose_card(hand, trick, legal_cards)  # Forced to overtake.
        if isinstance(trick.atout, Suit) and trick.plays[0][1].suit != trick.atout:
            # Do not voluntarily cut/overcut a winning partner before last seat.
            # Lack of certainty about partner is not a reason to spend trump.
            non_cut = [c for c in legal_cards
                       if c.suit != trick.atout or c in staying]
            legal_cards = non_cut
        winning_masters = [c for c in legal_cards if self._hypo_winner(trick, c) == self.player_id
                           and self._is_master(c, trick.atout, trick)]
        if not winning_masters:
            # Do not put 10 on partner's K with A still missing behind us.
            return super().choose_card(hand, trick, staying)
        return super().choose_card(hand, trick, legal_cards)

    def _lead(self, hand, trick, legal):
        base = super()._lead(hand, trick, legal)
        if base.suit == trick.atout or master(self, base, hand, trick):
            return base
        response = self.calls.choose_lead(self, hand, trick, legal)
        if response is not None:
            return response
        pool = self.calls.lead_pool(self, hand, trick, legal)
        return base if len(pool) == len(legal) else super()._lead(hand, trick, pool)

    def _prior_announcements(self):
        """Our descriptions before the current team episode, from public bids."""
        announced, episode = set(), set()
        current = None
        if self._auction is not None:
            for seat, action in self._auction.history:
                if team_of(seat) != team_of(self.player_id) or action.type != ActionType.ENCHERE:
                    continue
                if action.suit != current:
                    announced.update(episode)
                    episode = set()
                    current = action.suit
                if seat == self.player_id:
                    episode.add(action.suit)
        return announced

    def _mode_support(self, hand, mode):
        announced = self._prior_announcements()
        if announced and mode is ContractMode.TOUT_ATOUT:
            if mode in announced:
                return 0  # All J/9 were already described at TA.
            credit = 0
            for suit in Suit:
                if suit in announced:
                    continue
                ranks = {c.rank for c in hand if c.suit == suit}
                credit += 10 if Rank.VALET in ranks else 0
            return credit
        if announced and mode is ContractMode.SANS_ATOUT:
            if mode in announced:
                return 0
            credit = super()._mode_support(hand, mode)
            if any(isinstance(suit, Suit) for suit in announced):
                credit -= 10 * sum(c.rank == Rank.AS for c in hand)
            return credit
        return super()._mode_support(hand, mode)

    def _partner_support(self, hand, suit):
        announced = self._prior_announcements()
        if announced:
            if suit in announced:
                return 0
            ranks = {c.rank for c in hand if c.suit == suit}
            if ContractMode.TOUT_ATOUT in announced:
                # TA described J/9, but cannot describe a belote bonus.
                return 20 if {Rank.ROI, Rank.DAME} <= ranks else 0
            # Earlier SA/suited bids describe the aces, not the new trump's
            # J/9/belote. No exception depends on the auction amounts.
            credit = 10 * len(ranks & {Rank.VALET, Rank.NEUF})
            if {Rank.ROI, Rank.DAME} <= ranks:
                credit += 20
            return credit
        return super()._partner_support(hand, suit)
