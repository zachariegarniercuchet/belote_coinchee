"""NeuroBot : bot appris par renforcement (auto-jeu PPO sur donnes double-dummy), inférence NumPy.

Provenance : dépôt de recherche `formalisme_coinche`.
- `neuro_v1.npz` : agent v3b, graine 3, 9000 itérations (à la couleur uniquement) ;
- `neuro_v2.npz` : agent v4 `v4_teach_scratch`, enseignant double-dummy pour le jeu de la carte,
  7432 itérations (à la couleur uniquement) ;
- `neuro_v3.npz` : agent v5 `v5n_scr_a` (round 2 naturel, 6844 itérations), enchères et jeu de la
  carte à la couleur, en Sans Atout et en Tout Atout.
Le réseau ne voit que sa main et les événements publics (enchères, cartes jouées, annonces de
belote), comme un joueur humain.

Fonctionnement :
- un « miroir » (`vecenv.VecCoinche` à une partie, ne contenant QUE la main du bot) rejoue chaque
  action publique dans l'ordre, et deux vecteurs publics z (un par camp) sont mis à jour après chaque
  action : ce sont exactement les entrées vues à l'entraînement ;
- les actions publiques sont relues depuis `BiddingState.history`, `TrickState.plays` et
  `notify_trick_result` (tablage compris) : aucune information cachée n'est utilisée ;
- décision gloutonne (action la plus probable de la politique) parmi les coups légaux du moteur.

Limites : v1 et v2 ne connaissent que les contrats à la couleur. Dès qu'une enchère Sans Atout /
Tout Atout apparaît dans la donne, ils ne l'annoncent jamais eux-mêmes, et la suite de la donne est
confiée au bot par défaut du site (`registry.DEFAULT_BOT_ID`), qui reçoit toutes les notifications
depuis le début de la donne. v3 (SA/TA compris) joue toute la donne lui-même. Même repli en cas de
désynchronisation imprévue (jamais observée en test) : une partie en cours ne peut pas être
interrompue par une erreur du réseau.
"""
from __future__ import annotations

import logging
import os

import numpy as np

from ...bidding import ActionType, CoincheState
from ...cards import ContractMode, Rank, Suit
from ...player import Player
from .features import event_feats, private_obs, public_obs
from .net import NeuroNet
from .vecenv import (A_CAPOT_SA, A_CAPOT_TA, A_CARD0, A_COINCHE, A_PASS, A_SA0, A_SURCOINCHE, A_TA0,
                     VecCoinche)

log = logging.getLogger(__name__)

WEIGHTS = os.path.join(os.path.dirname(os.path.dirname(__file__)), "weights", "neuro_v1.npz")
WEIGHTS_V2 = os.path.join(os.path.dirname(os.path.dirname(__file__)), "weights", "neuro_v2.npz")
WEIGHTS_V3 = os.path.join(os.path.dirname(os.path.dirname(__file__)), "weights", "neuro_v3.npz")
SUITS = [Suit.PIQUE, Suit.COEUR, Suit.CARREAU, Suit.TREFLE]
RANKS = [Rank.SEPT, Rank.HUIT, Rank.NEUF, Rank.DIX, Rank.VALET, Rank.DAME, Rank.ROI, Rank.AS]
_NET: dict[str, NeuroNet] = {}


def load_net(path: str = WEIGHTS) -> NeuroNet:
    """Poids chargés une seule fois par processus (partagés par les 4 sièges)."""
    if path not in _NET:
        _NET[path] = NeuroNet(path)
    return _NET[path]


def card_index(card) -> int:
    return SUITS.index(card.suit) * 8 + RANKS.index(card.rank)


def is_suit_bid(a) -> bool:
    return a.type is not ActionType.ENCHERE or isinstance(a.suit, Suit)


def bid_index(a) -> int:
    """BidAction -> action du réseau (0 passe, 1..44 enchères couleur, 45..48 capot couleur,
    49 coinche, 50 surcoinche, 83..91 SA, 92..108 TA, 109/110 capot SA/TA)."""
    if a.type is ActionType.PASSE:
        return A_PASS
    if a.type is ActionType.COINCHE:
        return A_COINCHE
    if a.type is ActionType.SURCOINCHE:
        return A_SURCOINCHE
    if a.suit is ContractMode.SANS_ATOUT:
        return A_CAPOT_SA if a.is_capot else A_SA0 + (a.points - 80) // 10
    if a.suit is ContractMode.TOUT_ATOUT:
        return A_CAPOT_TA if a.is_capot else A_TA0 + (a.points - 80) // 10
    s = SUITS.index(a.suit)
    if a.is_capot:
        return 45 + s
    return 1 + 4 * ((a.points - 80) // 10) + s


class _Fallback(Exception):
    pass


class NeuroBot(Player):
    def __init__(self, player_id: int, name: str | None = None, weights: str = WEIGHTS):
        super().__init__(player_id, name or f"Neuro{player_id}")
        self.net = load_net(weights)
        from ..registry import DEFAULT_BOT_ID, create_bot  # import local : pas de cycle à l'import
        self.fallback = create_bot(DEFAULT_BOT_ID, player_id)
        # Le réseau est déterministe ; seul le repli tire au hasard : même générateur (graine des tests).
        self.rng = self.fallback.rng
        self.n_fallback = 0
        self._reset_donne()

    # ------------------------------------------------------------------ état de donne
    def _reset_donne(self) -> None:
        self.env = None
        self.z = None
        self.n_bids = 0          # actions d'enchère déjà rejouées dans le miroir
        self.n_cards = 0         # cartes déjà rejouées (indice global 0..31)
        self.n_tricks = 0        # plis terminés notifiés
        self.bidding = None      # référence au BiddingState du moteur (mis à jour en place)
        self.delegate = False    # True : le reste de la donne est joué par le bot de repli
        self._bel_announced: set[tuple[int, Suit]] = set()   # (camp, couleur) déjà annoncés (TA)

    def _start(self, hand, dealer: int, played_by_me=()) -> None:
        h = np.zeros((1, 4), np.int64)
        m = 0
        for c in list(hand) + list(played_by_me):
            m |= 1 << card_index(c)
        h[0, self.player_id] = m
        self.env = VecCoinche(1, sata=self.net.sata).reset(hands=h, dealer=np.array([dealer]))
        self.z = self.net.init_z()

    def _apply(self, actor: int, a: int) -> None:
        env = self.env
        if int(env.cur[0]) != actor:
            raise _Fallback(f"désynchronisation : miroir attend {int(env.cur[0])}, acteur {actor}")
        act = np.array([a])
        env.step(act)
        ev = event_feats(np.array([actor]), env.dealer, act, env.c_suit, sata=self.net.sata)[0]
        self.z = self.net.update_z(self.z, ev, actor & 1)

    def _sync_bids(self, history) -> None:
        for p, a in history[self.n_bids:]:
            if not self.net.sata and not is_suit_bid(a):
                self.delegate = True
                return
            self._apply(p, bid_index(a))
            self.n_bids += 1

    def _sync_cards(self, plays, trick_number: int) -> None:
        """plays : cartes (siège, carte) du pli `trick_number` dans l'ordre de jeu."""
        for j, (p, c) in enumerate(plays):
            if 4 * trick_number + j >= self.n_cards:
                self._apply(p, A_CARD0 + card_index(c))
                self.n_cards += 1

    def _decide(self, legal_idx: list[int]) -> int:
        env = self.env
        if int(env.cur[0]) != self.player_id:
            raise _Fallback("ce n'est pas mon tour dans le miroir")
        legal = env.legal_mask()[0][:self.net.n_actions]
        if set(np.nonzero(legal)[0].tolist()) != set(legal_idx):
            raise _Fallback("coups légaux différents entre le miroir et le moteur")
        idx = np.arange(1)
        t = self.player_id & 1
        priv = private_obs(env, idx)[0]
        pub = public_obs(env, idx, extra=self.net.extra_feats, sata=self.net.sata)[0]
        lg = self.net.logits(priv, pub, self.z[t], self.z[1 - t], legal)
        return int(lg.argmax())

    # ------------------------------------------------------------------ décisions
    def choose_bid(self, hand, bidding_state, legal_actions):
        try:
            if self.delegate:
                raise _Fallback("SA/TA")
            self.bidding = bidding_state
            if self.env is None:
                self._start(hand, bidding_state.dealer)
            self._sync_bids(bidding_state.history)
            if self.delegate:
                raise _Fallback("SA/TA")
            by_idx = {bid_index(a): a for a in legal_actions
                      if self.net.sata or is_suit_bid(a)}
            a = self._decide(list(by_idx))
            self._apply(self.player_id, a)
            self.n_bids += 1
            return by_idx[a]
        except Exception as e:  # noqa: BLE001 - une partie en cours ne doit jamais s'arrêter
            return self._fallback_bid(hand, bidding_state, legal_actions, e)

    def choose_card(self, hand, trick_state, legal_cards):
        try:
            if self.delegate:
                raise _Fallback("SA/TA")
            if self.env is None:
                raise _Fallback("enchères non observées")
            self._sync_cards(trick_state.plays, self.n_tricks)
            by_idx = {A_CARD0 + card_index(c): c for c in legal_cards}
            a = self._decide(list(by_idx))
            self._apply(self.player_id, a)
            self.n_cards += 1
            return by_idx[a]
        except Exception as e:  # noqa: BLE001
            return self._fallback_card(hand, trick_state, legal_cards, e)

    def _fallback_bid(self, hand, bidding_state, legal_actions, err):
        self._note_fallback(err)
        return self.fallback.choose_bid(hand, bidding_state, legal_actions)

    def _fallback_card(self, hand, trick_state, legal_cards, err):
        self._note_fallback(err)
        return self.fallback.choose_card(hand, trick_state, legal_cards)

    def _note_fallback(self, err) -> None:
        if not self.delegate:
            self.delegate = True
            self.n_fallback += 1
            if not isinstance(err, _Fallback) or str(err) != "SA/TA":
                log.warning("NeuroBot siège %s : repli sur le bot par défaut (%s)", self.player_id, err)

    # ------------------------------------------------------------------ notifications
    def notify_donne_start(self) -> None:
        super().notify_donne_start()
        self.fallback.notify_donne_start()
        self._reset_donne()

    def notify_contract(self, contract) -> None:
        super().notify_contract(contract)
        self.fallback.notify_contract(contract)
        if self.delegate:
            return
        try:
            if self.bidding is not None:
                self._sync_bids(self.bidding.history)
            elif contract.coinche_state is CoincheState.SURCOINCHE:
                # seul cas où l'on ne parle jamais : enchère, coinche, surcoinche avant notre tour
                # (sièges donneur+1, +2, +3 ; nous sommes le donneur)
                raise _Fallback("enchères non observées (surcoinche avant notre tour)")
        except Exception as e:  # noqa: BLE001
            self._note_fallback(e)

    def notify_trick_result(self, plays, winner) -> None:
        super().notify_trick_result(plays, winner)
        self.fallback.notify_trick_result(plays, winner)
        if not self.delegate and self.env is not None:
            try:
                self._sync_cards(plays, self.n_tricks)
            except Exception as e:  # noqa: BLE001
                self._note_fallback(e)
        self.n_tricks += 1

    def notify_belote(self, seat, card) -> None:
        super().notify_belote(seat, card)
        self.fallback.notify_belote(seat, card)
        if self.env is not None:  # annonce publique : le miroir ne connaît pas les mains adverses
            team = seat & 1
            if self.net.sata:
                self._bel_announced.add((team, card.suit))
                for t in (0, 1):
                    self.env.bel_pub_n[0, t] = sum(1 for tt, _ in self._bel_announced if tt == t)
            # en TA, `belote_public` reste -1 dans le miroir d'entraînement ; seule bel_pub_n compte.
            if not (self.net.sata and int(self.env.c_suit[0]) == 5):
                self.env.belote_team[0] = team
                self.env.belote_public[0] = team

    def notify(self, message: str) -> None:
        super().notify(message)
        self.fallback.notify(message)
