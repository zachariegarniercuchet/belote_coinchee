# COPIE de `formalisme_coinche/src/agent/features.py` (2026-12-21, v5 SA/TA), utilis?e par NeuroBot.
# Ne pas modifier ici : r?g?n?rer depuis le d?p?t de recherche si le mod?le change.
"""Observations (NumPy) à partir de VecCoinche, toujours du point de vue du joueur qui agit.

Sièges relatifs : 0 = moi, 1 = adversaire de gauche (joue après moi), 2 = partenaire, 3 = adversaire de droite.

- `private_obs` : ma main (32) + quelles cartes de ma main sont atout (32).
- `public_obs`  : tout ce qui est public (enchère en cours, pli en cours, cartes jouées, points...).
- `event_feats` : description de l'action qui vient d'être jouée (pour mettre à jour les vecteurs
  publics z des camps).
- `all_hands_rel` : les 4 mains (critique centralisé, entraînement seulement).
- `card_owner_rel` : propriétaire de chaque carte encore en jeu, en siège relatif (cibles des
  têtes de croyance / sondes d'interprétabilité).
"""
from __future__ import annotations

import numpy as np

from .vecenv import (A_SA0, BID, CAPOT_LEVEL, LEVEL_POINTS, N_ACTIONS, N_ACTIONS_V4, PLAY, SA, ST,
                      SUIT_MASK, TA, VecCoinche, contract_points, mask_to_bits)

PRIVATE_DIM = 64
BASE_PUBLIC_DIM = 2 + 4 + 13 + 5 + 3 + 5 + 3 + 4 + 1 + 32 + 4 * 36 + 9 + 2 + 3 + 4 + 4 + 4
# Caractéristiques explicites v3 (option `extra_feats`) : couleurs coupées connues (4 sièges relatifs
# x 4 couleurs), « je détiens la carte maîtresse » par couleur (4), points manquants au preneur et
# points restant à jouer (2).
EXTRA_DIM = 16 + 4 + 2
# Bloc v5 (option `sata`, Sans-Atout / Tout-Atout), AJOUTÉ à la fin : mode du contrat (aucun, 4 couleurs,
# SA, TA), niveau complet (aucun, 80..240, capot), belotes annoncées par camp (moi / eux), points
# manquants au preneur (contrat réel, capot = 162). Les blocs v1–v4 restent identiques (en SA/TA :
# couleur « aucune », niveau plafonné à 180, atouts privés = toute la main en TA, aucun en SA), si bien
# qu'un agent v4 voit exactement ses observations habituelles dans une partie à la couleur.
SATA_DIM = 7 + 19 + 2 + 1
SATA_EVENT_DIM = (N_ACTIONS - N_ACTIONS_V4) + 7
USE_EXTRA = False  # réglé par ppo.main / analyze selon la configuration du run
USE_SATA = False   # idem (v5)
PUBLIC_DIM = BASE_PUBLIC_DIM  # dimension par défaut (runs v1/v2)


def public_dim(extra: bool, sata: bool = False) -> int:
    return BASE_PUBLIC_DIM + (EXTRA_DIM if extra else 0) + (SATA_DIM if sata else 0)


def event_dim(sata: bool = False) -> int:
    return N_ACTIONS_V4 + 4 + 5 + (SATA_EVENT_DIM if sata else 0)


def _onehot(x: np.ndarray, n: int) -> np.ndarray:
    out = np.zeros((len(x), n), np.float32)
    out[np.arange(len(x)), x] = 1.0
    return out


def private_obs(env: VecCoinche, idx: np.ndarray) -> np.ndarray:
    p = env.cur[idx]
    hand = env.hands[idx, p]
    trump = env.c_suit[idx]
    tmask = np.where((trump >= 0) & (trump < 4), SUIT_MASK[np.clip(trump, 0, 3)], 0)
    tmask = np.where(trump == TA, np.int64(0xFFFFFFFF), tmask)   # TA : toutes les cartes sont « atout »
    return np.concatenate([mask_to_bits(hand), mask_to_bits(hand & tmask)], 1).astype(np.float32)


def public_obs(env: VecCoinche, idx: np.ndarray, extra: bool | None = None, sata: bool | None = None) -> np.ndarray:
    extra = USE_EXTRA if extra is None else extra
    sata = USE_SATA if sata is None else sata
    p = env.cur[idx]
    rel = lambda s: (s - p) % 4  # noqa: E731
    k = len(idx)
    phase = _onehot(np.minimum(env.phase[idx], 1), 2)
    dealer = _onehot(rel(env.dealer[idx]), 4)
    lv = env.c_level[idx]
    level = _onehot(np.where(lv < 0, 0, np.where(lv == CAPOT_LEVEL, 12, np.minimum(lv, 10) + 1)), 13)  # aucun, 80..180, capot
    cs = env.c_suit[idx]
    suit = _onehot(np.where(cs < 4, cs + 1, 0), 5)                   # SA/TA : « aucune couleur »
    has_c = env.c_team[idx] >= 0
    cteam = _onehot(np.where(has_c, 1 + ((env.c_team[idx] - p) & 1), 0), 3)   # aucun / moi / eux
    cplayer = _onehot(np.where(has_c, 1 + rel(env.c_player[idx]), 0), 5)
    coinche = _onehot(env.coinche[idx], 3)
    passes = _onehot(np.minimum(env.passes[idx], 3), 4)
    nbids = (env.n_bids[idx] / 20.0)[:, None].astype(np.float32)
    played = mask_to_bits(env.played[idx]).astype(np.float32)
    # pli en cours : 4 positions x (32 carte + 4 siège relatif)
    trick = np.zeros((k, 4, 36), np.float32)
    for j in range(4):
        has = env.trick[idx, j] >= 0
        rows = np.nonzero(has)[0]
        trick[rows, j, env.trick[idx[rows], j]] = 1.0
        seat = ((env.leader[idx[rows]] + j) - p[rows]) % 4
        trick[rows, j, 32 + seat] = 1.0
    ntr = _onehot(env.ntricks[idx], 9)
    my_t = p & 1
    pts = np.stack([env.trick_pts[idx, my_t], env.trick_pts[idx, 1 - my_t]], 1).astype(np.float32) / 162.0
    bp = env.belote_public[idx]
    bel = _onehot(np.where(bp < 0, 0, 1 + ((bp - p) & 1)), 3)
    leader = _onehot(rel(env.leader[idx]), 4)
    tlen = _onehot(env.tlen[idx], 4)
    # couleur demandée du pli en cours
    lead = np.where(env.tlen[idx] > 0, env.trick[idx, 0] >> 3, -1)
    lead_oh = np.zeros((k, 4), np.float32)
    rows = np.nonzero(lead >= 0)[0]
    lead_oh[rows, lead[rows]] = 1.0
    parts = [phase, dealer, level, suit, cteam, cplayer, coinche, passes, nbids, played,
             trick.reshape(k, -1), ntr, pts, bel, leader, tlen, lead_oh]
    if extra:
        parts.append(extra_obs(env, idx))
    if sata:
        parts.append(sata_obs(env, idx))
    return np.concatenate(parts, 1)


def sata_obs(env: VecCoinche, idx: np.ndarray) -> np.ndarray:
    """Bloc v5 : mode (7), niveau (19), belotes annoncées moi/eux (2), points manquants au preneur (1)."""
    p = env.cur[idx]
    mode = _onehot(env.c_suit[idx] + 1, 7)
    lv = env.c_level[idx]
    level = _onehot(np.where(lv < 0, 0, np.minimum(lv, CAPOT_LEVEL) + 1), 19)
    bp = getattr(env, "bel_pub_n", None)
    my_t = p & 1
    bel = np.zeros((len(idx), 2), np.float32)
    if bp is not None:
        bel = np.stack([bp[idx, my_t], bp[idx, 1 - my_t]], 1).astype(np.float32) / 2.0
    amount = np.where(lv == CAPOT_LEVEL, 162, np.where(lv >= 0, contract_points(np.maximum(lv, 0)), 0))
    ct = np.maximum(env.c_team[idx], 0)
    need = np.where(lv >= 0, np.maximum(amount - env.trick_pts[idx, ct], 0) / 162.0, 0.0)
    return np.concatenate([mode, level, bel, need[:, None].astype(np.float32)], 1).astype(np.float32)


def extra_obs(env: VecCoinche, idx: np.ndarray) -> np.ndarray:
    """Caractéristiques publiques/privées dérivées (v3), invariantes par permutation des couleurs."""
    p = env.cur[idx]
    k = len(idx)
    void = getattr(env, "void", None)
    vo = np.zeros((k, 4, 4), np.float32)
    if void is not None:
        for r in range(4):
            vo[:, r] = void[idx, (p + r) % 4]
    # carte maîtresse par couleur (parmi les cartes non jouées), détenue par moi ?
    trump = env.c_suit[idx]
    plain_st = np.tile(ST[0, 8:16], 4)                                   # force hors atout, 4 couleurs
    strength = np.where(trump[:, None] >= 0, ST[np.maximum(trump, 0)], plain_st[None, :])
    rem = 1 - mask_to_bits(env.played[idx]).astype(np.int64)
    key = np.where(rem == 1, strength, -1).reshape(k, 4, 8)
    best = key.argmax(2) + 8 * np.arange(4)[None, :]                   # (k,4) carte maîtresse
    has_rem = key.max(2) >= 0
    mine = mask_to_bits(env.hands[idx, p]).astype(bool)
    master = (np.take_along_axis(mine, best, 1) & has_rem).astype(np.float32)
    # points : manque du preneur et reste à jouer
    lvl = env.c_level[idx]
    amount = np.where(lvl >= 0, LEVEL_POINTS[np.clip(lvl, 0, 10)], 0).astype(np.float32)
    ct = np.maximum(env.c_team[idx], 0)
    taker_pts = env.trick_pts[idx, ct].astype(np.float32)
    need = np.where(lvl >= 0, np.maximum(amount - taker_pts, 0) / 162.0, 0.0)
    remaining = (162 - env.trick_pts[idx].sum(1)).astype(np.float32) / 162.0
    return np.concatenate([vo.reshape(k, 16), master, need[:, None], remaining[:, None]], 1).astype(np.float32)


def event_feats(env_before_actor: np.ndarray, dealer: np.ndarray, actions: np.ndarray,
                c_suit_after: np.ndarray, sata: bool | None = None) -> np.ndarray:
    """Événement public : action v1–v4 (83) + siège de l'acteur relatif au donneur (4) + atout courant (5) ;
    v5 (`sata`) : + action SA/TA (28) + mode courant (7). Une action SA/TA laisse le bloc 83 à zéro."""
    sata = USE_SATA if sata is None else sata
    actions = np.asarray(actions)
    a = _onehot(np.where(actions < N_ACTIONS_V4, actions, N_ACTIONS_V4), N_ACTIONS_V4 + 1)[:, :N_ACTIONS_V4]
    seat = _onehot((env_before_actor - dealer) % 4, 4)
    cs = np.asarray(c_suit_after)
    suit = _onehot(np.where(cs < 4, cs + 1, 0), 5)
    parts = [a, seat, suit]
    if sata:
        k = N_ACTIONS - N_ACTIONS_V4
        parts.append(_onehot(np.where(actions >= A_SA0, actions - A_SA0, k), k + 1)[:, :k])
        parts.append(_onehot(cs + 1, 7))
    return np.concatenate(parts, 1)


EVENT_DIM = N_ACTIONS_V4 + 4 + 5   # v1–v4 ; voir event_dim(sata)


def all_hands_rel(env: VecCoinche, idx: np.ndarray) -> np.ndarray:
    p = env.cur[idx]
    out = [mask_to_bits(env.hands[idx, (p + r) % 4]) for r in range(4)]
    return np.concatenate(out, 1).astype(np.float32)


def card_owner_rel(env: VecCoinche, idx: np.ndarray) -> np.ndarray:
    """(k, 32) : siège relatif (0..3) du détenteur actuel de chaque carte, 4 = déjà jouée."""
    p = env.cur[idx]
    out = np.full((len(idx), 32), 4, np.int64)
    for r in range(4):
        bits = mask_to_bits(env.hands[idx, (p + r) % 4]).astype(bool)
        out[bits] = r
    return out


class View:
    """Vue de l'environnement depuis le siège `cur` (tableau (n,)), sans copier l'état."""

    def __init__(self, env, cur):
        self._env, self.cur = env, cur

    def __getattr__(self, k):
        return getattr(self._env, k)


def seat_views(env: VecCoinche, idx: np.ndarray):
    """Observations des 4 sièges, relatives à l'acteur : k = 0 (acteur), 1 (gauche), 2 (partenaire), 3.

    Retour : priv (n,4,64), pub (n,4,PUBLIC_DIM), owner (n,4,32) — état AVANT l'action.
    """
    privs, pubs, owners = [], [], []
    for k in range(4):
        v = View(env, (env.cur + k) % 4)
        privs.append(private_obs(v, idx))
        pubs.append(public_obs(v, idx))
        owners.append(card_owner_rel(v, idx))
    return np.stack(privs, 1), np.stack(pubs, 1), np.stack(owners, 1)
