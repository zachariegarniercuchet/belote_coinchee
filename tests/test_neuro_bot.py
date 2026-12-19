"""NeuroBot (réseau appris, inférence NumPy) : parcours de donnes complètes.

Un parcours représentatif : NeuroBot face à Brooklyn v4, qui annonce parfois Sans Atout / Tout
Atout. On vérifie que chaque donne se termine avec des coups légaux (le moteur lève une erreur
sinon), que le réseau joue lui-même les donnes à la couleur et ne passe la main au bot par défaut
que si SA/TA apparaît dans les enchères. Les montants, cartes choisies et temps
d'inférence ne sont pas figés dans ce parcours fonctionnel.
"""
import random
import unittest

from belote.bidding import ActionType
from belote.bots import create_bot
from belote.cards import Suit
from belote.game import Donne


class NeuroBotTest(unittest.TestCase):
    def test_complete_deals_against_brooklyn_with_sa_ta(self):
        suit_donnes = 0
        for i in range(24):
            players = {}
            for p in range(4):
                players[p] = create_bot('neuro_v1' if p % 2 == i % 2 else 'brooklyn_v4', p)
                players[p].rng.seed(1000 * i + p)
            log = Donne(players, dealer=i % 4, rng=random.Random(i)).play()
            neuro = [players[p] for p in players if p % 2 == i % 2]
            modes = any(a.type is ActionType.ENCHERE and not isinstance(a.suit, Suit) for _, a in log.bidding_history)
            if not modes and not log.annulee:
                suit_donnes += 1
                self.assertEqual([b.n_fallback for b in neuro], [0, 0], f'donne {i}')
        self.assertGreater(suit_donnes, 0)  # Exercise native inference, not only SA/TA fallback.


if __name__ == '__main__':
    unittest.main()
