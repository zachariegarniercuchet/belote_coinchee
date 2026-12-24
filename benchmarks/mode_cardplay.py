"""Compare SA/TA lead preferences on frozen auctions from ta_bidding.py."""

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
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from belote.bidding import ActionType, BidAction
from belote.bots import create_bot
from belote.bots.neuro.bot import NeuroBot, bid_index
from belote.cards import Card, ContractMode, Rank, Suit, full_deck
from belote.game import Donne
from belote.trick import partner_of, team_of
from serialize import card_id
from ta_bidding import ExperimentalTABot

SA, TA = ContractMode.SANS_ATOUT, ContractMode.TOUT_ATOUT
PROFILES = {'baseline': (False, False), 'partner': (True, False),
            'avoid': (False, True), 'combined': (True, True)}


class ModeLeadExperiment(ExperimentalTABot):
    """Only lead choices change; bids and hidden hands supply no new facts."""

    def __init__(self, player_id, profile):
        self.return_partner, self.avoid_enemy = PROFILES[profile]
        super().__init__(player_id)

    def _reset_donne_state(self):
        super()._reset_donne_state()
        self.partner_suit = None
        self.enemy_suits = set()
        self.all_team_jacks = False
        self.lead_events = Counter()

    def notify_donne_start(self):
        self._reset_donne_state()
        super().notify_donne_start()

    def notify_contract(self, contract):
        super().notify_contract(contract)
        own_jacks = sum(c.rank is Rank.VALET for c in self._full_hand or ())
        self.all_team_jacks = own_jacks == 4
        episode = []
        for seat, action in self._auction.history if self._auction else ():
            if action.type is not ActionType.ENCHERE:
                continue
            if team_of(seat) != team_of(self.player_id):
                if isinstance(action.suit, Suit):
                    self.enemy_suits.add(action.suit)
                continue
            if action.suit is not TA:
                episode = []
                continue
            episode.append((seat, action))
            opener, first = episode[0]
            # A certain TA capot can be one long suit: it promises no jack count.
            if not first.is_capot and first.points in (80, 90, 100):
                opening_jacks = 2 + (first.points - 80) // 10
                self.all_team_jacks |= opening_jacks == 4 or (
                    opener != self.player_id and opening_jacks + own_jacks == 4)
                if len(episode) > 1 and seat != opener and not action.is_capot:
                    self.all_team_jacks |= action.points - episode[-2][1].points >= 10 * (4 - opening_jacks)

    def notify_trick_result(self, plays, winner):
        super().notify_trick_result(plays, winner)
        if plays and plays[0][0] == partner_of(self.player_id):
            self.partner_suit = plays[0][1].suit

    def choose_card(self, hand, trick, legal):
        if trick.plays or not isinstance(trick.atout, ContractMode):
            return super().choose_card(hand, trick, legal)
        # Preserve the existing SA correction: a stranded master must be cashed.
        if trick.atout is SA and len(hand) == 2 and any(
                not self._unknown_ranks(c.suit, hand, trick) for c in legal):
            return super().choose_card(hand, trick, legal)
        pool = legal
        if self.avoid_enemy and trick.atout is TA and not self.all_team_jacks:
            voids = self._known_voids(trick)
            danger = {s for s in self.enemy_suits
                      if Rank.VALET in self._unknown_ranks(s, hand, trick)
                      and any(team_of(p) != team_of(self.player_id) and s not in voids[p]
                              and self.known_card_owner(Card(Rank.VALET, s)) in (None, p)
                              for p in range(4))}
            alternatives = [c for c in pool if c.suit not in danger]
            if alternatives and len(alternatives) < len(pool):
                pool = alternatives
                self.lead_events['avoid'] += 1
        if (self.return_partner and self.partner_suit is not None
                and self.partner_suit not in self.void_suits[partner_of(self.player_id)]):
            cards = [c for c in pool if c.suit == self.partner_suit]
            if cards:
                self.lead_events['partner'] += 1
                top = min(cards, key=lambda c: c.strength_index(trick.atout))
                higher = [r for r in self._unknown_ranks(top.suit, hand, trick)
                          if Card(r, top.suit).strength_index(trick.atout) < top.strength_index(trick.atout)]
                return max(cards, key=lambda c: c.strength_index(trick.atout)) if higher else top
        return super().choose_card(hand, trick, pool)


def action_from_record(record):
    kind = ActionType[record['type']]
    if kind is ActionType.ENCHERE:
        mode = record['suit']
        suit = ContractMode[mode] if mode in ContractMode.__members__ else Suit[mode]
        return BidAction.capot(suit) if record['capot'] else BidAction.enchere(record['points'], suit)
    return {ActionType.PASSE: BidAction.passe, ActionType.COINCHE: BidAction.coinche,
            ActionType.SURCOINCHE: BidAction.surcoinche}[kind]()


def replay(reference, opponent, profile):
    seed, team = reference['seed'], reference['team']
    deck = {card_id(c): c for c in full_deck()}
    hands = {int(p): [deck[c] for c in cards] for p, cards in reference['hands'].items()}
    players = {p: ModeLeadExperiment(p, profile) if team_of(p) == team else create_bot(opponent, p)
               for p in range(4)}
    history = [(r['seat'], action_from_record(r)) for r in reference['auction']]
    for seat, bot in players.items():
        bot.rng = random.Random(seed * 17 + seat)
        observe = bot.choose_bid

        def forced(hand, state, legal, seat=seat, bot=bot, observe=observe):
            actor, action = history[len(state.history)]
            assert actor == seat and action in legal
            if isinstance(bot, NeuroBot):
                # The native mirror must replay the imposed action, not its own proposal.
                with patch.object(bot, '_decide', return_value=bid_index(action)):
                    assert observe(hand, state, legal) == action
            else:
                observe(hand, state, legal)
            return action

        bot.choose_bid = forced
    with patch('belote.game.deal', side_effect=lambda *_: {p: list(h) for p, h in hands.items()}):
        log = Donne(players, seed % 4, random.Random(seed)).play()
    assert log.initial_hands == hands and log.bidding_history == history
    assert log.contract.suit.name == reference['contract']['suit']
    assert log.contract.points == reference['contract']['points']
    assert log.contract.player == reference['contract']['seat']
    assert log.contract.team == reference['contract']['team']
    assert log.contract.is_capot == reference['contract']['capot']
    assert log.contract.coinche_state.name == reference['contract']['coinche']
    assert len(log.tricks) == 8
    assert all(bot.n_fallback == 0 for bot in players.values() if isinstance(bot, NeuroBot))
    # Observer-only check: a public inference must never invent four team jacks.
    actual_jacks = sum(c.rank is Rank.VALET for p, h in hands.items() if team_of(p) == team for c in h)
    assert actual_jacks == 4 or not any(bot.all_team_jacks for bot in players.values()
                                      if isinstance(bot, ModeLeadExperiment))
    return {'points': log.result.total_points[team],
            'net': log.result.final_scores[team] - log.result.final_scores[1 - team],
            'made': log.result.contract_reached, 'attacking': log.contract.team == team,
            'tricks': [[[p, card_id(c)] for p, c in trick] for trick in log.tricks],
            'events': dict(sum((bot.lead_events for bot in players.values()
                                if isinstance(bot, ModeLeadExperiment)), Counter()))}


def summarize(rows):
    result = []
    for opponent, mode in sorted({(r['opponent'], r['mode']) for r in rows}):
        subset = [r for r in rows if (r['opponent'], r['mode']) == (opponent, mode)]
        for profile in PROFILES:
            paired = [(r['results']['baseline'], r['results'][profile]) for r in subset]
            clusters = {}
            for row, (base, other) in zip(subset, paired):
                clusters.setdefault(row['seed'], []).append(other['net'] - base['net'])
            delta = statistics.mean(b['net'] - a['net'] for a, b in paired)
            groups = len(clusters)
            se = ((groups / (groups - 1) * sum((sum(v) - len(v) * delta) ** 2
                   for v in clusters.values())) ** .5 / len(paired)) if groups > 1 else None
            result.append({'opponent': opponent, 'mode': mode, 'profile': profile, 'replays': len(paired),
                           'changed': sum(a['tricks'] != b['tricks'] for a, b in paired),
                           'point_delta': statistics.mean(b['points'] - a['points'] for a, b in paired),
                           'net_delta': delta, 'seed_cluster_se': se,
                           'own_contracts': sum(b['attacking'] for _, b in paired),
                           'own_made': sum(b['attacking'] and b['made'] for _, b in paired),
                           'enemy_contracts': sum(not b['attacking'] for _, b in paired),
                           'enemy_defeated': sum(not b['attacking'] and not b['made'] for _, b in paired)})
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input', type=Path, action='append', required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--limit', type=int, default=0, help='Cap SA/TA references per input; 0 means all.')
    args = parser.parse_args()
    if args.limit < 0:
        parser.error('--limit must be nonnegative')
    sources = ['benchmarks/mode_cardplay.py', 'benchmarks/ta_bidding.py',
               'belote/bots/brooklyn.py', 'belote/bots/brooklyn_v5.py', 'belote/bots/contract_modes.py']
    hashes = {p: hashlib.sha256((ROOT / p).read_bytes()).hexdigest() for p in sources}
    rows = []
    for path in args.input:
        data = json.loads(path.read_text(encoding='utf-8'))
        references = [r['experimental_j9'] for r in data['records']]
        modes = [r for r in references if r['contract'] and r['contract']['suit'] in (SA.name, TA.name)]
        if args.limit:
            modes = modes[:args.limit]
        controls = [r for r in references if r['contract'] and r['contract']['suit'] in Suit.__members__][:32]
        for i, reference in enumerate(modes + controls):
            results = {p: replay(reference, data['opponent'], p) for p in PROFILES}
            if reference['contract']['suit'] in Suit.__members__:
                assert all(r == results['baseline'] for r in results.values())
            rows.append({'seed': reference['seed'], 'team': reference['team'],
                         'opponent': data['opponent'], 'mode': reference['contract']['suit'],
                         'results': results})
            if (i + 1) % 50 == 0:
                print(f"{data['opponent']}: {i + 1}/{len(modes) + len(controls)}", file=sys.stderr, flush=True)
    assert hashes == {p: hashlib.sha256((ROOT / p).read_bytes()).hexdigest() for p in sources}
    output = {'revision': subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip(),
              'source_sha256': hashes,
              'inputs': {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in args.input},
              'summary': summarize(rows), 'rows': rows}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(output, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    for row in output['summary']:
        if row['mode'] in (SA.name, TA.name):
            print(row['opponent'], row['mode'], row['profile'],
                  'N=', row['replays'], 'changed=', row['changed'],
                  'points=', round(row['point_delta'], 3), 'net=', round(row['net_delta'], 3),
                  'own_made=', row['own_made'], '/', row['own_contracts'],
                  'enemy_defeated=', row['enemy_defeated'], '/', row['enemy_contracts'])


if __name__ == '__main__':
    main()
