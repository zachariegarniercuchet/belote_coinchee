"""Isolated J/9 Tout Atout convention; never registered as a public bot.

Each distribution is played with current v5 and the experimental bidders,
on both teams, with the same card policies, seed and dealer. Only own cards
and the public auction enter bidding decisions. Full hands are recorded by
the observer after play, for diagnosis rather than supplied to bidders.
"""

from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import random
import statistics
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from belote.bidding import ActionType, BidAction, BiddingState
from belote.bots import create_bot
from belote.bots.brooklyn_modes import mode_value
from belote.bots.brooklyn_v5 import BrooklynBotV5
from belote.cards import Card, ContractMode, Rank, Suit
from belote.game import Donne
from serialize import card_id

TA = ContractMode.TOUT_ATOUT


class ExperimentalTABot(BrooklynBotV5):
    """Strict 80/90/100 opening, fresh J credit, then 9 after four proven J.

    Partner seats in this benchmark use the same announced convention.
    A noncanonical first TA bid is deliberately opaque. Enemy bids never
    describe our partner or increase the team's credit budget.
    """

    def ta_budget(self, hand, state):
        me = self.player_id
        team_bids = [(p, a) for p, a in state.history
                     if p % 2 == me % 2 and a.type is ActionType.ENCHERE]
        episode = []
        for seat, action in team_bids:
            if action.suit is not TA:
                episode = []
            else:
                episode.append((seat, action))
        jacks = sum(c.rank is Rank.VALET for c in hand)
        if not episode:
            # A second TA episode cannot describe the same resources anew.
            if any(a.suit is TA for _, a in team_bids):
                return 0
            if jacks == 2 and BrooklynBotV5._mode_opening(self, hand, TA):
                return 80
            return {3: 90, 4: 100}.get(jacks, 0)
        opener, first = episode[0]
        if first.is_capot or first.points not in (80, 90, 100):
            return 0
        opening_jacks = 2 + (first.points - 80) // 10
        spent = {me: 0, (me + 2) % 4: 0}
        all_jacks = opening_jacks == 4
        if me != opener and opening_jacks + jacks == 4:
            all_jacks = True
        for (_, before), (seat, action) in zip(episode, episode[1:]):
            if action.is_capot:
                return 0
            delta = action.points - before.points
            spent[seat] += delta
            # Before certainty, a responder can only describe J. A jump
            # reaching the missing-J credit proves four J even if it also
            # includes newly enabled 9. Belotes never contribute here.
            if seat != opener and delta >= 10 * (4 - opening_jacks):
                all_jacks = True
        earlier = team_bids[:len(team_bids) - len(episode)]
        described_suits = {a.suit for p, a in earlier if p == me}
        fresh = [c for c in hand if c.suit not in described_suits]
        credit = (10 * sum(c.rank is Rank.NEUF for c in fresh)
                  if all_jacks else 0)
        if me != opener:
            credit += 10 * sum(c.rank is Rank.VALET for c in fresh)
        return episode[-1][1].points + max(0, credit - spent[me])

    def choose_bid(self, hand, state, legal):
        # Preserve normal suited/SA choices and their public bidding memory.
        other = super().choose_bid(hand, state, [a for a in legal if a.suit is not TA])
        certain_capot = next((a for a in legal if a.suit is TA and a.is_capot), None)
        if certain_capot and len(hand) == 8 and mode_value(hand, TA)[1] == 8:
            return certain_capot
        ceiling = self.ta_budget(hand, state)
        options = [a for a in legal if a.type is ActionType.ENCHERE
                   and a.suit is TA and not a.is_capot and a.points <= ceiling]
        if not options:
            return other
        action = max(options, key=lambda a: a.points)
        if other.type is ActionType.ENCHERE and other.comparison_value() >= action.points:
            return other
        if other.type in (ActionType.COINCHE, ActionType.SURCOINCHE):
            return other
        return action


def bid_record(seat, action):
    return {'seat': seat, 'type': action.type.name, 'points': action.points,
            'suit': action.suit.name if action.suit else None, 'capot': action.is_capot}


def play(seed, team, opponent, experimental):
    players = {}
    for seat in range(4):
        if seat % 2 == team:
            bot = ExperimentalTABot(seat) if experimental else BrooklynBotV5(seat)
        else:
            bot = create_bot(opponent, seat)
        bot.rng = random.Random(seed * 17 + seat)
        players[seat] = bot
    log = Donne(players, seed % 4, random.Random(seed)).play()
    contract = log.contract
    result = log.result
    return {
        'seed': seed, 'team': team,
        'hands': {str(p): [card_id(c) for c in cards]
                  for p, cards in log.initial_hands.items()},
        'auction': [bid_record(p, a) for p, a in log.bidding_history],
        'tricks': [[[p, card_id(c)] for p, c in trick] for trick in log.tricks],
        'contract': None if contract is None else {
            'team': contract.team, 'seat': contract.player, 'points': contract.points,
            'suit': contract.suit.name, 'capot': contract.is_capot,
            'coinche': contract.coinche_state.name},
        'outcome': None if result is None else {
            'made': result.contract_reached, 'earned': result.total_points[team],
            'net': result.final_scores[team] - result.final_scores[1 - team],
            'tricks': sum(winner % 2 == team for winner in log.trick_winners)},
    }


def summarize(rows):
    output = {}
    for policy in ('current_v5', 'experimental_j9'):
        records = [row[policy] for row in rows]
        played = [r for r in records if r['outcome']]
        attacking = [r for r in played if r['contract']['team'] == r['team']]
        ta = [r for r in attacking if r['contract']['suit'] == TA.name]
        output[policy] = {
            'deals': len(records), 'cancelled': len(records) - len(played),
            'mean_net_per_deal': round(sum(r['outcome']['net'] for r in played) / len(records), 3),
            'own_contracts': len(attacking), 'own_ta': len(ta),
            'own_ta_made': sum(r['outcome']['made'] for r in ta),
            'own_ta_mean_contract': round(sum(r['contract']['points'] or 250 for r in ta) / len(ta), 3) if ta else None,
            'own_ta_amounts': dict(sorted(Counter(str(r['contract']['points']) for r in ta).items())),
            'own_ta_mean_earned': round(sum(r['outcome']['earned'] for r in ta) / len(ta), 3) if ta else None,
        }
    changed = [r for r in rows if r['current_v5']['auction'] != r['experimental_j9']['auction']]
    deltas = [(r['experimental_j9']['outcome'] or {}).get('net', 0)
              - (r['current_v5']['outcome'] or {}).get('net', 0) for r in rows]
    # Seats swapped on a common seed are correlated: cluster the uncertainty
    # by distribution, rather than pretending they are independent games.
    seed_deltas = {}
    for row, delta in zip(rows, deltas):
        seed_deltas.setdefault(row['current_v5']['seed'], []).append(delta)
    means = [statistics.mean(values) for values in seed_deltas.values()]
    se = statistics.stdev(means) / len(means) ** .5 if len(means) > 1 else None
    output['paired'] = {'changed_auctions': len(changed),
                        'better': sum(d > 0 for d in deltas),
                        'equal': sum(d == 0 for d in deltas),
                        'worse': sum(d < 0 for d in deltas),
                        'mean_net_delta': round(sum(deltas) / len(deltas), 3),
                        'seed_cluster_standard_error': round(se, 3) if se is not None else None}
    return output


def supplied_hand_diagnostic():
    north = [Card(rank, suit) for rank, suit in (
        (Rank.DAME, Suit.PIQUE), (Rank.NEUF, Suit.COEUR), (Rank.ROI, Suit.COEUR),
        (Rank.DIX, Suit.TREFLE), (Rank.HUIT, Suit.TREFLE), (Rank.SEPT, Suit.TREFLE),
        (Rank.AS, Suit.CARREAU), (Rank.ROI, Suit.CARREAU))]
    south = [Card(rank, suit) for rank, suit in (
        (Rank.VALET, Suit.PIQUE), (Rank.VALET, Suit.COEUR), (Rank.HUIT, Suit.COEUR),
        (Rank.SEPT, Suit.COEUR), (Rank.VALET, Suit.TREFLE), (Rank.VALET, Suit.CARREAU),
        (Rank.NEUF, Suit.CARREAU), (Rank.SEPT, Suit.CARREAU))]
    state = BiddingState(1)  # South 2 opens, then West 3, North 0.
    opener = ExperimentalTABot(2)
    opener.notify_donne_start()
    opening = opener.choose_bid(south, state, state.legal_actions())
    assert opening == BidAction.enchere(100, TA), opening
    state.apply(opening)
    state.apply(BidAction.passe())
    bot = ExperimentalTABot(0)
    bot.notify_donne_start()
    legal = state.legal_actions()
    choice = bot.choose_bid(north, state, legal)
    assert choice == BidAction.enchere(110, TA), choice
    canonical = bid_record(0, choice)
    state.apply(choice)
    state.apply(BidAction.passe())
    while not state.finished:
        seat = state.current_player
        if seat == 0:
            action = bot.choose_bid(north, state, state.legal_actions())
        elif seat == 2:
            action = opener.choose_bid(south, state, state.legal_actions())
        else:
            action = BidAction.passe()
        state.apply(action)
    assert state.contract.points == 120
    opaque = BiddingState(1)
    opaque.apply(BidAction.enchere(110, TA))
    opaque.apply(BidAction.passe())
    assert bot.ta_budget(north, opaque) == 0
    return {'canonical_south_100': canonical,
            'canonical_final_contract': state.contract.points,
            'canonical_auction': [bid_record(p, a) for p, a in state.history],
            'noncanonical_south_110_budget': 0}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--seeds', type=int, default=500)
    parser.add_argument('--seed', type=int, default=82000)
    parser.add_argument('--opponent', default='brooklyn_v5')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if args.seeds < 1:
        parser.error('--seeds must be positive')
    sources = ['belote/bots/brooklyn_v5.py', 'belote/bots/brooklyn_modes.py',
               'belote/bots/contract_modes.py', 'belote/scoring.py', 'benchmarks/ta_bidding.py']
    hashes = {p: hashlib.sha256((ROOT / p).read_bytes()).hexdigest() for p in sources}
    started = time.monotonic()
    records = []
    for seed in range(args.seed, args.seed + args.seeds):
        for team in (0, 1):
            before = play(seed, team, args.opponent, False)
            after = play(seed, team, args.opponent, True)
            assert before['hands'] == after['hands']
            if before['auction'] == after['auction']:
                assert before['tricks'] == after['tricks']
                assert before['outcome'] == after['outcome']
            records.append({'current_v5': before, 'experimental_j9': after})
        if (seed - args.seed + 1) % 50 == 0:
            print(f'{seed - args.seed + 1}/{args.seeds}', file=sys.stderr, flush=True)
    assert hashes == {p: hashlib.sha256((ROOT / p).read_bytes()).hexdigest() for p in sources}, \
        'Sources changed during benchmark; rerun against stable code'
    output = {
        'revision': subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip(),
        'source_sha256': hashes,
        'engine': 'console', 'first_seed': args.seed, 'seeds': args.seeds,
        'opponent': args.opponent, 'elapsed_s': round(time.monotonic() - started, 2),
        'parameters': {'opening_jacks': {'2': 80, '3': 90, '4': 100},
                       'two_jack_filter': 'current_v5_mode_opening_nonzero',
                       'support_jack': 10, 'support_nine_after_four_jacks': 10,
                       'bidding_belote_credit': 0, 'noncanonical_opening': 'opaque'},
        'supplied_hand': supplied_hand_diagnostic(),
        'summary': summarize(records), 'records': records,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(output, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(json.dumps(output['summary'], ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
