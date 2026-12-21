"""Neuro v1/v2/v3 : donnes complètes, inférence native et replis SA/TA.

V1/v2 jouent nativement à la couleur ; v3 gère aussi SA/TA sans repli.
Les montants, cartes choisies et temps d'inférence ne sont pas figés ici.
"""
import random
import unittest

from belote.bidding import ActionType
from belote.bots import create_bot
from belote.cards import Suit
from belote.game import Donne


class NeuroBotTest(unittest.TestCase):
    def test_complete_deals_against_brooklyn_with_sa_ta(self):
        for bot_id in ('neuro_v1', 'neuro_v2', 'neuro_v3'):
            with self.subTest(bot_id=bot_id):
                native_donnes = 0
                for i in range(24):
                    players = {}
                    for p in range(4):
                        players[p] = create_bot(bot_id if p % 2 == i % 2 else 'brooklyn_v4', p)
                        players[p].rng.seed(1000 * i + p)
                    log = Donne(players, dealer=i % 4, rng=random.Random(i)).play()
                    neuro = [players[p] for p in players if p % 2 == i % 2]
                    modes = any(a.type is ActionType.ENCHERE and not isinstance(a.suit, Suit)
                                for _, a in log.bidding_history)
                    if bot_id == 'neuro_v3' or not modes:
                        self.assertEqual([b.n_fallback for b in neuro], [0, 0], f'{bot_id} donne {i}')
                        if not log.annulee:
                            native_donnes += 1
                self.assertGreater(native_donnes, 0)


if __name__ == '__main__':
    unittest.main()
