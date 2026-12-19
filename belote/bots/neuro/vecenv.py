# COPIE de `formalisme_coinche/src/coinche/vecenv.py` (2026-12-15), utilisée par le bot NeuroBot.
# Ne pas modifier ici : régénérer depuis le dépôt de recherche si le modèle change.
"""Environnement coinche vectorisé (NumPy) : N parties en parallèle, enchères puis jeu de la carte.

Règles = moteur du groupe (`belote_coinchee`), contrats à la couleur uniquement (pas de SA/TA en v1) :
- enchères 80..180 par pas de 10 dans les 4 couleurs, puis capot ; toute enchère doit dépasser le
  niveau courant (couleur libre) ; un camp peut surenchérir sur lui-même ;
- coinche par le camp adverse du contrat ; surcoinche par le camp du contrat (termine l'enchère) ;
- fin : 4 passes sans contrat (donne annulée, 0-0) ou 3 passes après la dernière enchère/coinche ;
- le joueur à droite du donneur (donneur + 1) parle et entame en premier ;
- jeu : règles de `rules.legal_mask` (pas d'obligation de pisser) ;
- marque : `belote/scoring.py` (capot, dix de der 100 en cas de capot, coinche x2, surcoinche x4 ;
  coinche réussie au barème FFB : (160 + belote + contrat) x mult, défense 0 sauf belote).

Espace d'actions unifié (A = 83) :
    0          passe
    1..44      enchère niveau i (0..10 -> 80..180), couleur s : 1 + 4*i + s
    45..48     capot couleur s
    49         coinche
    50         surcoinche
    51..82     carte c (0..31) : 51 + c
"""
from __future__ import annotations

import numpy as np

PLAIN_POINTS = [0, 0, 0, 10, 2, 3, 4, 11]
TRUMP_POINTS = [0, 0, 14, 10, 20, 3, 4, 11]
PLAIN_STRENGTH = [0, 1, 2, 6, 3, 4, 5, 7]
TRUMP_STRENGTH = [0, 1, 6, 4, 7, 2, 3, 5]

N_LEVELS = 11
LEVEL_POINTS = np.arange(80, 190, 10)
CAPOT_LEVEL = N_LEVELS  # niveau « capot » dans c_level
A_PASS, A_BID0, A_CAPOT0, A_COINCHE, A_SURCOINCHE, A_CARD0 = 0, 1, 45, 49, 50, 51
N_ACTIONS = 83
N_BID_ACTIONS = 51

BID, PLAY, DONE = 0, 1, 2

# --- tables par atout ------------------------------------------------------------------------
_card = np.arange(32)
_suit = _card >> 3
_rank = _card & 7
PTS = np.zeros((4, 32), np.int64)   # PTS[trump, card]
ST = np.zeros((4, 32), np.int64)    # force : atouts 100+
for _t in range(4):
    PTS[_t] = np.where(_suit == _t, np.array(TRUMP_POINTS)[_rank], np.array(PLAIN_POINTS)[_rank])
    ST[_t] = np.where(_suit == _t, 100 + np.array(TRUMP_STRENGTH)[_rank], np.array(PLAIN_STRENGTH)[_rank])
SUIT_MASK = np.array([0xFF << (8 * s) for s in range(4)], np.int64)
# HIGHER[t, k] = masque des atouts (couleur t) de force strictement > 100 + k - 1 ; k = 0 : tous
HIGHER = np.zeros((4, 9), np.int64)
for _t in range(4):
    for _k in range(9):
        m = 0
        for c in range(_t * 8, _t * 8 + 8):
            if ST[_t, c] > 100 + _k - 1:
                m |= 1 << c
        HIGHER[_t, _k] = m
BIT = (np.int64(1) << np.arange(32, dtype=np.int64))


def popcount64(x: np.ndarray) -> np.ndarray:
    x = x.astype(np.uint64)
    return np.unpackbits(x.view(np.uint8).reshape(*x.shape, 8), axis=-1).sum(-1).astype(np.int64)


def mask_to_bits(m: np.ndarray) -> np.ndarray:
    """(…,) int64 -> (…, 32) {0,1}"""
    return ((m[..., None] >> np.arange(32)) & 1).astype(np.int8)


def round10(x):
    return (x + 5) // 10 * 10


class VecCoinche:
    def __init__(self, n: int, seed: int = 0):
        self.n = n
        self.rng = np.random.default_rng(seed)
        self.reset()

    # ------------------------------------------------------------------------------------------
    def reset(self, hands: np.ndarray | None = None, dealer: np.ndarray | None = None):
        n = self.n
        if hands is None:
            perm = np.argsort(self.rng.random((n, 32)), axis=1)
            hands = np.zeros((n, 4), np.int64)
            for p in range(4):
                hands[:, p] = (BIT[perm[:, 8 * p:8 * p + 8]]).sum(1)
        self.init_hands = hands.astype(np.int64).copy()
        self.hands = self.init_hands.copy()
        self.dealer = self.rng.integers(0, 4, n) if dealer is None else np.asarray(dealer, np.int64)
        self.cur = (self.dealer + 1) % 4
        self.phase = np.full(n, BID, np.int64)
        # enchères
        self.c_level = np.full(n, -1, np.int64)
        self.c_suit = np.full(n, -1, np.int64)
        self.c_team = np.full(n, -1, np.int64)
        self.c_player = np.full(n, -1, np.int64)
        self.coinche = np.zeros(n, np.int64)
        self.passes = np.zeros(n, np.int64)
        self.n_bids = np.zeros(n, np.int64)
        # jeu
        self.trick = np.full((n, 4), -1, np.int64)
        self.tlen = np.zeros(n, np.int64)
        self.leader = np.zeros(n, np.int64)
        self.ntricks = np.zeros(n, np.int64)
        self.played = np.zeros(n, np.int64)          # masque public des cartes jouées
        self.trick_pts = np.zeros((n, 2), np.int64)
        self.tricks_won = np.zeros((n, 2), np.int64)
        self.last_winner = np.full(n, -1, np.int64)
        self.belote_team = np.full(n, -1, np.int64)  # détenteur R+D d'atout (bonus auto, comme le groupe)
        self.belote_public = np.full(n, -1, np.int64)  # révélée quand le détenteur joue R ou D d'atout
        self.void = np.zeros((n, 4, 4), bool)          # public : void[i, siège, couleur] (n'a pas fourni)
        self.score = np.zeros((n, 2), np.int64)
        self.annulee = np.zeros(n, bool)
        self.success = np.zeros(n, bool)
        self.forced = np.zeros(n, bool)
        return self

    # ------------------------------------------------------------------------------------------
    def legal_mask(self) -> np.ndarray:
        """(n, 83) bool ; lignes vides pour les parties finies."""
        n = self.n
        m = np.zeros((n, N_ACTIONS), bool)
        bid = self.phase == BID
        if bid.any():
            idx = np.nonzero(bid)[0]
            m[idx, A_PASS] = True
            lvl = self.c_level[idx]
            co = self.coinche[idx]
            my_team = self.cur[idx] & 1
            open_ = co == 0
            levels = np.arange(N_LEVELS)
            ok_bid = open_[:, None] & (levels[None, :] > lvl[:, None])  # (k, 11)
            m[idx[:, None], np.arange(A_BID0, A_BID0 + 44)[None, :]] = np.repeat(ok_bid, 4, axis=1)
            ok_capot = open_ & (lvl < CAPOT_LEVEL)
            m[idx[:, None], np.arange(A_CAPOT0, A_CAPOT0 + 4)[None, :]] = ok_capot[:, None]
            m[idx, A_COINCHE] = open_ & (lvl >= 0) & (my_team != self.c_team[idx])
            m[idx, A_SURCOINCHE] = (co == 1) & (my_team == self.c_team[idx])
        play = self.phase == PLAY
        if play.any():
            idx = np.nonzero(play)[0]
            m[idx, A_CARD0:] = mask_to_bits(self._legal_cards(idx)).astype(bool)
        return m

    def _legal_cards(self, idx: np.ndarray) -> np.ndarray:
        hand = self.hands[idx, self.cur[idx]]
        trump = self.c_suit[idx]
        tlen = self.tlen[idx]
        trick = self.trick[idx]
        out = hand.copy()
        lead_card = np.where(tlen > 0, trick[:, 0], 0)
        lead = lead_card >> 3
        st = np.where(trick >= 0, ST[trump[:, None], np.maximum(trick, 0)], -1)       # (k,4)
        rel = np.where(trick >= 0, ((trick >> 3) == lead[:, None]) | ((trick >> 3) == trump[:, None]), False)
        key = np.where(rel, st, -1)
        wi = key.argmax(1)
        is_tr = (trick >= 0) & ((trick >> 3) == trump[:, None])
        best_tr = np.where(is_tr, st - 100, -1).max(1)                             # -1 si aucun atout
        hi_idx = np.clip(best_tr + 1, 0, 8)
        higher_mask = HIGHER[trump, hi_idx]
        follow = hand & SUIT_MASK[lead]
        trumps = hand & SUIT_MASK[trump]
        has_follow = follow != 0
        # couleur demandée = atout
        hf = follow & higher_mask
        res_trump_led = np.where(hf != 0, hf, follow)
        res_follow = np.where(lead == trump, res_trump_led, follow)
        # pas de la couleur
        partner_master = (tlen >= 2) & (wi == tlen - 2)
        ht = trumps & higher_mask
        res_no_follow = np.where(partner_master | (trumps == 0), hand,
                                 np.where(ht != 0, ht, hand))
        # cas où personne n'a coupé (best_tr = -1) : couper avec n'importe quel atout
        res_no_follow = np.where(~partner_master & (trumps != 0) & (best_tr < 0), trumps, res_no_follow)
        res = np.where(has_follow, res_follow, res_no_follow)
        return np.where(tlen == 0, out, res)

    # ------------------------------------------------------------------------------------------
    def step(self, actions: np.ndarray):
        """Applique une action par partie non finie (ignorée pour les parties finies).

        Retour : (acteur (n,), done_maintenant (n,) bool).
        """
        actions = np.asarray(actions, np.int64)
        actor = self.cur.copy()
        was_done = self.phase == DONE
        bid = np.nonzero(self.phase == BID)[0]
        play = np.nonzero(self.phase == PLAY)[0]
        if len(bid):
            self._step_bid(bid, actions[bid])
        if len(play):
            self._step_play(play, actions[play] - A_CARD0)
        return actor, (self.phase == DONE) & ~was_done

    def _step_bid(self, idx, a):
        self.n_bids[idx] += 1
        p = self.cur[idx]
        is_pass = a == A_PASS
        is_bid = (a >= A_BID0) & (a < A_COINCHE)
        is_co = a == A_COINCHE
        is_sur = a == A_SURCOINCHE
        # enchère
        b = idx[is_bid]
        ab = a[is_bid]
        capot = ab >= A_CAPOT0
        self.c_level[b] = np.where(capot, CAPOT_LEVEL, (ab - A_BID0) // 4)
        self.c_suit[b] = np.where(capot, ab - A_CAPOT0, (ab - A_BID0) % 4)
        self.c_team[b] = p[is_bid] & 1
        self.c_player[b] = p[is_bid]
        self.coinche[b] = 0
        self.passes[b] = 0
        self.coinche[idx[is_co]] = 1
        self.passes[idx[is_co]] = 0
        self.coinche[idx[is_sur]] = 2
        # passes
        pp = idx[is_pass]
        self.passes[pp] += 1
        annul = pp[(self.c_level[pp] < 0) & (self.passes[pp] == 4)]
        end_pass = pp[(self.c_level[pp] >= 0) & (self.passes[pp] == 3)]
        self.phase[annul] = DONE
        self.annulee[annul] = True
        ending = np.concatenate([end_pass, idx[is_sur]])
        cont = np.setdiff1d(idx, np.concatenate([annul, ending]))
        self.cur[cont] = (self.cur[cont] + 1) % 4
        if len(ending):
            self._start_play(ending)

    def force_contracts(self, idx: np.ndarray, rng: np.random.Generator, max_level: int = 2):
        """Saute l'enchère pour les parties `idx` : un joueur au hasard prend dans sa plus longue
        couleur, niveau 80..(80 + 10*max_level). Sert à entraîner le jeu de la carte même quand
        la politique d'enchères passe trop souvent (curriculum)."""
        idx = np.asarray(idx, np.int64)
        if len(idx) == 0:
            return
        p = rng.integers(0, 4, len(idx))
        h = self.init_hands[idx, p]
        lengths = np.stack([popcount64(h & SUIT_MASK[s]) for s in range(4)], 1)
        suit = (lengths + rng.random(lengths.shape) * 0.5).argmax(1)
        self.c_level[idx] = rng.integers(0, max_level + 1, len(idx))
        self.c_suit[idx] = suit
        self.c_team[idx] = p & 1
        self.c_player[idx] = p
        self.coinche[idx] = 0
        self.forced[idx] = True
        self._start_play(idx)

    def _start_play(self, idx):
        self.phase[idx] = PLAY
        self.leader[idx] = (self.dealer[idx] + 1) % 4
        self.cur[idx] = self.leader[idx]
        t = self.c_suit[idx]
        kq = (np.int64(1) << (t * 8 + 6)) | (np.int64(1) << (t * 8 + 5))
        h = self.init_hands[idx]
        has = (h & kq[:, None]) == kq[:, None]   # (k,4)
        self.belote_team[idx] = np.where(has.any(1), has.argmax(1) & 1, -1)

    def _step_play(self, idx, c):
        p = self.cur[idx]
        bit = np.int64(1) << c
        self.hands[idx, p] &= ~bit
        self.played[idx] |= bit
        pos = self.tlen[idx]
        lead_c = np.where(pos > 0, self.trick[idx, 0] >> 3, -1)
        nf_lead = (pos > 0) & ((c >> 3) != lead_c)
        self.void[idx[nf_lead], p[nf_lead], lead_c[nf_lead]] = True
        self.trick[idx, pos] = c
        self.tlen[idx] += 1
        t = self.c_suit[idx]
        # révélation publique de la belote
        is_kq = ((c >> 3) == t) & (((c & 7) == 5) | ((c & 7) == 6))
        rev = is_kq & ((p & 1) == self.belote_team[idx])
        self.belote_public[idx[rev]] = self.belote_team[idx[rev]]
        full = self.tlen[idx] == 4
        nf = idx[~full]
        self.cur[nf] = (self.cur[nf] + 1) % 4
        f = idx[full]
        if len(f):
            tr = self.trick[f]
            tt = self.c_suit[f]
            lead = tr[:, 0] >> 3
            st = ST[tt[:, None], tr]
            rel = ((tr >> 3) == lead[:, None]) | ((tr >> 3) == tt[:, None])
            wi = np.where(rel, st, -1).argmax(1)
            w = (self.leader[f] + wi) % 4
            wt = w & 1
            gain = PTS[tt[:, None], tr].sum(1)
            self.trick_pts[f, wt] += gain
            self.tricks_won[f, wt] += 1
            self.ntricks[f] += 1
            self.last_winner[f] = w
            self.leader[f] = w
            self.cur[f] = w
            self.tlen[f] = 0
            self.trick[f] = -1
            end = f[self.ntricks[f] == 8]
            if len(end):
                self._finish(end)

    def _finish(self, idx):
        self.phase[idx] = DONE
        k = len(idx)
        ar = np.arange(k)
        pre = self.c_team[idx]
        dfn = 1 - pre
        capot_team = np.where(self.tricks_won[idx, 0] == 8, 0, np.where(self.tricks_won[idx, 1] == 8, 1, -1))
        dix_team = np.where(capot_team >= 0, capot_team, self.last_winner[idx] & 1)
        dix_val = np.where(capot_team >= 0, 100, 10)
        bel = self.belote_team[idx]
        bonus = np.zeros((k, 2), np.int64)
        bonus[ar[bel >= 0], bel[bel >= 0]] = 20
        raw = self.trick_pts[idx].copy() + bonus
        raw[ar, dix_team] += dix_val
        is_capot = self.c_level[idx] == CAPOT_LEVEL
        amount = np.where(is_capot, 250, LEVEL_POINTS[np.minimum(self.c_level[idx], N_LEVELS - 1)])
        reached = np.where(is_capot, capot_team == pre, raw[ar, pre] >= amount)
        success = reached & (raw[ar, pre] > raw[ar, dfn])
        mult = np.array([1, 2, 4])[self.coinche[idx]]
        coinched = self.coinche[idx] > 0
        # coinche réussie (FFB §10.1) : (160, ou 250 si capot réalisé, + belote + contrat) x mult ;
        # la défense ne garde que sa belote
        win_base = np.where(capot_team == pre, 250, 160)
        s_pre = np.where(success,
                         np.where(coinched, (win_base + bonus[ar, pre] + amount) * mult,
                                  raw[ar, pre] + amount),
                         bonus[ar, pre])
        fail_base = np.where(capot_team == dfn, 250, 160)
        s_def = np.where(success, np.where(coinched, bonus[ar, dfn], raw[ar, dfn]),
                         np.where(coinched, (fail_base + amount) * mult, fail_base + amount) + bonus[ar, dfn])
        sc = np.zeros((k, 2), np.int64)
        sc[ar, pre] = round10(s_pre)
        sc[ar, dfn] = round10(s_def)
        self.score[idx] = sc
        self.success[idx] = success

    # ------------------------------------------------------------------------------------------
    @property
    def done(self) -> np.ndarray:
        return self.phase == DONE

    def reward(self) -> np.ndarray:
        """(n, 2) : différence de marque par camp (somme nulle), pour les parties finies."""
        d = self.score[:, 0] - self.score[:, 1]
        return np.stack([d, -d], 1)
