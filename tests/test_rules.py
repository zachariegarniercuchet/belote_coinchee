"""
Script autonome sans dépendance externe : belote, arrondis et scores.
Les cartes légales sont vérifiées dans test_card_play_rules.py.

Lancer avec : python3 tests/test_rules.py
"""

import sys
import os

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from belote.cards import Card, Rank, Suit
from belote.bidding import Contract, CoincheState
from belote.scoring import compute_donne_score, find_belote_holder, round_to_nearest_ten

C = Card
PIQUE, COEUR = Suit.PIQUE, Suit.COEUR
R, D = Rank.ROI, Rank.DAME

passed = 0
failed = 0


def check(label, condition):
    global passed, failed
    if condition:
        passed += 1
    else:
        failed += 1
        print(f"ECHEC: {label}")


# --- 1. Belote : détection du joueur avec Roi+Dame d'atout ---
hands = {
    0: [C(R, PIQUE), C(D, PIQUE)],
    1: [],
    2: [],
    3: [],
}
holder = find_belote_holder(hands, PIQUE)
check("belote detectee pour le bon joueur", holder == 0)
holder2 = find_belote_holder(hands, COEUR)
check("pas de belote si mauvaise couleur d'atout", holder2 is None)

# --- 2. Arrondi a la dizaine ---
check("arrondi 85 -> 90", round_to_nearest_ten(85) == 90)
check("arrondi 84 -> 80", round_to_nearest_ten(84) == 80)
check("arrondi 80 -> 80", round_to_nearest_ten(80) == 80)

# --- 3. Score : contrat reussi simple, sans coinche ---
contract = Contract(player=0, team=0, points=90, suit=PIQUE, is_capot=False)
result = compute_donne_score(
    contract=contract,
    trick_points={0: 100, 1: 52},
    last_trick_winner=0,  # equipe 0
    capot_team=None,
    belote_team=None,
)
# preneurs (equipe 0): 100 + 10 (dix de der) = 110 total, + 90 (contrat) = 200
# defense (equipe 1): 52
check("contrat reussi - preneurs", result.final_scores[0] == 200)
check("contrat reussi - defense", result.final_scores[1] == 50)

# --- 4. Score : chute, sans coinche ---
contract2 = Contract(player=0, team=0, points=100, suit=PIQUE, is_capot=False)
result2 = compute_donne_score(
    contract=contract2,
    trick_points={0: 60, 1: 92},
    last_trick_winner=1,
    capot_team=None,
    belote_team=None,
)
# preneurs echouent (60 < 100) -> 0 points (pas de belote)
# defense: 160 (chute) + 100 (contrat) = 260 -> arrondi 260
check("chute - preneurs", result2.final_scores[0] == 0)
check("chute - defense", result2.final_scores[1] == 260)

# --- 5. Score : contrat coinche et reussi ---
contract3 = Contract(player=0, team=0, points=90, suit=PIQUE, is_capot=False,
                      coinche_state=CoincheState.COINCHE, coinche_by_team=1)
result3 = compute_donne_score(
    contract=contract3,
    trick_points={0: 100, 1: 52},
    last_trick_winner=0,
    capot_team=None,
    belote_team=None,
)
# preneurs: (160 + 0 + 90) * 2 = 500
check("coinche reussi - preneurs", result3.final_scores[0] == 500)
check("coinche reussi - defense (rien sauf belote)", result3.final_scores[1] == 0)

# --- 6. Score : capot demande et reussi ---
contract4 = Contract(player=0, team=0, points=None, suit=PIQUE, is_capot=True)
result4 = compute_donne_score(
    contract=contract4,
    trick_points={0: 152, 1: 0},
    last_trick_winner=0,
    capot_team=0,
    belote_team=None,
)
# preneurs: 152 + 100 (dix de der capot) = 252, + 250 (contrat capot) = 502
check("capot demande reussi", result4.final_scores[0] == 500)  # 502 arrondi -> 500

print(f"\n{passed} tests reussis, {failed} tests echoues.")
sys.exit(1 if failed else 0)
