"""Indirect discard calls, interpreted as preferences rather than known cards."""

from ..cards import Card, ContractMode, Rank, Suit
from ..trick import partner_of, team_of, trick_winner


def master(bot, card, hand, trick):
    return not any(Card(r, card.suit).strength_index(trick.atout) < card.strength_index(trick.atout)
                   for r in bot._unknown_ranks(card.suit, hand, trick))


def partner_safe(bot, hand, trick):
    winner = trick_winner(trick.plays, trick.atout)
    if winner != partner_of(bot.player_id):
        return False
    best = next(c for p, c in trick.plays if p == winner)
    voids = bot._known_voids(trick)
    higher = [Card(r, best.suit) for r in bot._unknown_ranks(best.suit, hand, trick)
              if Card(r, best.suit).strength_index(trick.atout) < best.strength_index(trick.atout)]
    trumps = ([Card(r, trick.atout) for r in bot._unknown_ranks(trick.atout, hand, trick)]
              if isinstance(trick.atout, Suit) else [])
    for offset in range(1, 4 - len(trick.plays)):
        seat = (bot.player_id + offset) % 4
        if team_of(seat) == team_of(bot.player_id):
            continue
        if best.suit not in voids[seat] and any(bot.known_card_owner(c) in (None, seat) for c in higher):
            return False
        if (trumps and best.suit != trick.atout and best.suit in voids[seat]
                and trick.atout not in voids[seat]
                and any(bot.known_card_owner(c) in (None, seat) for c in trumps)):
            return False
    return True


def choose_discard(bot, hand, trick, legal):
    """Bank vulnerable points, then optionally advertise A/10 or TA J/9."""
    if not bot.is_attacking or not trick.plays or any(c.suit == trick.plays[0][1].suit for c in hand):
        return None
    pool = [c for c in legal if c.suit != trick.atout]
    if not pool:
        return None  # Cutting and overcutting retain their own policy.
    winner = trick_winner(trick.plays, trick.atout)
    if winner != partner_of(bot.player_id) and any(bot._hypo_winner(trick, c) == bot.player_id for c in legal):
        return None
    capot = bot.contract is not None and bot.contract.is_capot
    aces = {c.suit for c in hand if c.rank is Rank.AS}
    tens = {c.suit for c in hand if c.rank is Rank.DIX}

    def protected(card):
        if card.rank is Rank.AS:
            return True
        return master(bot, card, hand, trick)

    if partner_safe(bot, hand, trick):
        expendable = [c for c in pool if c.points(trick.atout) > 0 and not protected(c)
                      and not (c.rank is Rank.DIX and c.suit in aces)]
        if expendable:
            return max(expendable, key=lambda c: (c.points(trick.atout),
                       sum(h.suit == c.suit for h in hand) == 1, -c.strength_index(trick.atout)))
        honor_calls = [c for c in pool if not capot and (
            (c.rank is Rank.AS and c.suit in tens)
            or (trick.atout is ContractMode.TOUT_ATOUT and c.rank is Rank.VALET
                and any(h.suit == c.suit and h.rank is Rank.NEUF for h in hand)))]
        if honor_calls:
            return max(honor_calls, key=lambda c: c.points(trick.atout))
        return min(pool, key=lambda c: (protected(c), c.points(trick.atout), -c.strength_index(trick.atout)))
    return min(pool, key=lambda c: (protected(c) if capot else False,
               c.points(trick.atout), -c.strength_index(trick.atout)))


class IndirectCalls:
    def __init__(self):
        self.discouraged: set[Suit] = set()
        self.ten_calls: set[Suit] = set()
        self.nine_calls: set[Suit] = set()

    def forget_played(self, plays):
        self.ten_calls.difference_update(c.suit for _, c in plays if c.rank is Rank.DIX)
        self.nine_calls.difference_update(c.suit for _, c in plays if c.rank is Rank.NEUF)

    def observe(self, bot, plays, winner):
        """Read an actual voluntary discard on our winning trick, after resolution."""
        if not bot.is_attacking or len(plays) != 4:
            return
        self.forget_played(plays)
        partner = partner_of(bot.player_id)
        led = plays[0][1].suit
        if plays[0][0] == partner:
            self.discouraged.discard(led)
        if team_of(winner) != team_of(bot.player_id) or bot.tricks_played >= 7:
            return
        capot = bot.contract is not None and bot.contract.is_capot
        for i, (seat, card) in enumerate(plays):
            if (seat != partner or i == 0 or card.suit == led or card.suit == bot.atout
                    or trick_winner(plays[:i], bot.atout) != bot.player_id):
                continue
            signal = ((Rank.DIX, self.ten_calls) if card.rank is Rank.AS else
                      (Rank.NEUF, self.nine_calls) if card.rank is Rank.VALET
                      and bot.atout is ContractMode.TOUT_ATOUT else None)
            if signal and not capot:
                rank, suits = signal
                support = Card(rank, card.suit)
                played = rank in bot.played_by_suit[card.suit] or any(c == support for _, c in plays)
                owned = support in (bot._full_hand or ()) and not played
                if not played and not owned:
                    suits.add(card.suit)
                    self.discouraged.discard(card.suit)
                    continue
            if (card.rank is not Rank.AS and card.points(bot.atout) > 0
                    and card.suit not in (self.ten_calls | self.nine_calls)):
                self.discouraged.add(card.suit)

    def active_suits(self, bot, hand):
        partner = partner_of(bot.player_id)
        return {s for rank, suits in ((Rank.DIX, self.ten_calls), (Rank.NEUF, self.nine_calls))
                for s in suits if s not in bot.void_suits[partner]
                and rank not in bot.played_by_suit[s]
                and not any(c.suit == s and c.rank is rank for c in hand)}

    def lead_pool(self, bot, hand, trick, legal):
        if not bot.is_attacking:
            return legal
        active = self.active_suits(bot, hand)
        positive = [c for c in legal if c.suit in active]
        if positive:
            return positive
        alternatives = [c for c in legal if c.suit not in self.discouraged]
        if (isinstance(trick.atout, Suit) and any(c.suit != trick.atout for c in legal)
                and not any(c.suit != trick.atout for c in alternatives)):
            return legal  # A discard preference must not force a new trump hunt.
        return alternatives or legal

    def choose_lead(self, bot, hand, trick, legal):
        pool = self.lead_pool(bot, hand, trick, legal)
        if len(pool) == len(legal):
            return None
        # With a positive A/10 or J/9 call, lead a master or a low entry.
        active = self.active_suits(bot, hand)
        positive = [c for c in pool if c.suit in active]
        if positive:
            masters = [c for c in positive if master(bot, c, hand, trick)]
            if masters:
                return max(masters, key=lambda c: c.points(trick.atout))
            return max(positive, key=lambda c: c.strength_index(trick.atout))
        return None
