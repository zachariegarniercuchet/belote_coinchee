"""NeuroBot (réseau appris, inférence NumPy) : parcours de donnes complètes.

Un parcours représentatif : NeuroBot face à Brooklyn v4, qui annonce parfois Sans Atout / Tout
Atout. On vérifie que chaque donne se termine avec des coups légaux (le moteur lève une erreur
sinon), que le réseau joue lui-même les donnes à la couleur, que v1/v2 passent la main au bot par
défaut dès que SA/TA apparaît dans les enchères, que v3 gère seul couleur, SA et TA (aucun repli),
et que chaque décision reste rapide.
"""
import random
import time
import unittest

from belote.bidding import ActionType
from belote.bots import create_bot
from belote.cards import Suit
from belote.game import Donne


class NeuroBotTest(unittest.TestCase):
    def test_complete_deals_against_brooklyn_with_sa_ta(self):
        for bot_id in ('neuro_v1', 'neuro_v2', 'neuro_v3'):
            with self.subTest(bot_id=bot_id):
                decisions = []
                suit_donnes = mode_donnes = 0
                own_mode_bids = 0
                for i in range(24):
                    players = {}
                    for p in range(4):
                        players[p] = create_bot(bot_id if p % 2 == i % 2 else 'brooklyn_v4', p)
                        players[p].rng.seed(1000 * i + p)
                    for p in players:
                        if p % 2 == i % 2:
                            for meth in ('choose_bid', 'choose_card'):
                                def timed(*args, _f=getattr(players[p], meth)):
                                    t0 = time.perf_counter()
                                    out = _f(*args)
                                    decisions.append(time.perf_counter() - t0)
                                    return out
                                setattr(players[p], meth, timed)
                    log = Donne(players, dealer=i % 4, rng=random.Random(i)).play()
                    neuro = [players[p] for p in players if p % 2 == i % 2]
                    modes = any(a.type is ActionType.ENCHERE and not isinstance(a.suit, Suit)
                                for _, a in log.bidding_history)
                    if modes:
                        mode_donnes += 1
                        own_mode_bids += sum(
                            1 for p, a in log.bidding_history
                            if p % 2 == i % 2 and a.type is ActionType.ENCHERE
                            and not isinstance(a.suit, Suit)
                        )
                    else:
                        suit_donnes += 1
                    if bot_id == 'neuro_v3' or not modes:
                        self.assertEqual([b.n_fallback for b in neuro], [0, 0], f'{bot_id} donne {i}')
                self.assertGreater(suit_donnes, 10)
                self.assertGreater(mode_donnes, 0)
                if bot_id == 'neuro_v3':
                    self.assertGreater(own_mode_bids, 0)
                self.assertLess(max(decisions), 5.0)


if __name__ == '__main__':
    unittest.main()
