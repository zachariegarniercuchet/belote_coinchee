/* Solveur double-dummy coinche en C (portage de src/coinche/dd_solver.py).
 *
 * Entrée (stdin) : une donne par ligne : "h0 h1 h2 h3 leader" (masques 32 bits en décimal,
 *                  carte = couleur*8 + rang, rang 0..7 = 7 8 9 10 V D R A ; couleurs S H D C).
 * Sortie (stdout): "ns0 ns1 ns2 ns3 nodes" = points de cartes N-S (dix de der compris, belote non
 *                  comprise) pour chaque atout 0..3.
 * Option : -u  => sous-coupe obligatoire (« pisser »). Par défaut non (règles du groupe).
 *          -6  => 6 valeurs : atouts 0..3 puis Sans-Atout (4) et Tout-Atout (5).
 * Modes (v5) : 4 = SA (A 19, 10 10, R 4, D 3, V 2 ; fournir, pas d'obligation de monter),
 *              5 = TA (V 13, 9 9, A 6, 10 5, R 3, D 2 ; ordre d'atout ; fournir et monter si possible) ;
 *              sans couleur d'atout : on ne coupe jamais (défausse libre sans la couleur).
 */
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define INF 10000
#define TT_BITS 22
#define TT_SIZE (1u << TT_BITS)

static const int PLAIN_POINTS[8] = {0, 0, 0, 10, 2, 3, 4, 11};
static const int TRUMP_POINTS[8] = {0, 0, 14, 10, 20, 3, 4, 11};
static const int PLAIN_STRENGTH[8] = {0, 1, 2, 6, 3, 4, 5, 7};
static const int TRUMP_STRENGTH[8] = {0, 1, 6, 4, 7, 2, 3, 5};
static const int SA_POINTS[8] = {0, 0, 0, 10, 2, 3, 4, 19};
static const int TA_POINTS[8] = {0, 0, 9, 5, 13, 2, 3, 6};

typedef struct {
    uint32_t h[4];
    uint32_t gen;
    uint8_t leader;
    int16_t lo, hi;
    int8_t best;
} Entry;

static Entry *tt;
static int trump, mode = 0, must_undertrump = 0, trick_mode = 0;   /* mode 0 : couleur, 1 : SA, 2 : TA ; trump = -1 en SA/TA */
static int pts[32], st[32];
static int order[4][8]; /* cartes de chaque couleur, force décroissante */
static uint32_t suit_mask[4];
static long long nodes;
static uint32_t cur_gen = 0;
static uint32_t hands[4];

static inline int popc(uint32_t x) { return __builtin_popcount(x); }
static inline int lowbit(uint32_t x) { return __builtin_ctz(x); }
static inline int team(int p) { return p & 1; }

static void setup(int t) {
    mode = t < 4 ? 0 : t - 3;
    trump = t < 4 ? t : -1;
    for (int c = 0; c < 32; c++) {
        int s = c >> 3, r = c & 7;
        if (mode == 1) { pts[c] = SA_POINTS[r]; st[c] = PLAIN_STRENGTH[r]; }
        else if (mode == 2) { pts[c] = TA_POINTS[r]; st[c] = 100 + TRUMP_STRENGTH[r]; }
        else {
            pts[c] = (s == t) ? TRUMP_POINTS[r] : PLAIN_POINTS[r];
            st[c] = (s == t) ? 100 + TRUMP_STRENGTH[r] : PLAIN_STRENGTH[r];
        }
        if (trick_mode) pts[c] = 1;   /* payoff « nombre de levées » : 1 par carte + 1 au dernier pli */
    }
    for (int s = 0; s < 4; s++) {
        suit_mask[s] = 0xFFu << (8 * s);
        for (int i = 0; i < 8; i++) order[s][i] = s * 8 + i;
        for (int i = 0; i < 8; i++)
            for (int j = i + 1; j < 8; j++)
                if (st[order[s][j]] > st[order[s][i]]) {
                    int tmp = order[s][i]; order[s][i] = order[s][j]; order[s][j] = tmp;
                }
    }
}

static int winner_index(const int *trick, int n) {
    int lead = trick[0] >> 3, best = 0, bs = -1;
    for (int i = 0; i < n; i++) {
        int s = trick[i] >> 3;
        if ((s == trump || s == lead) && st[trick[i]] > bs) { best = i; bs = st[trick[i]]; }
    }
    return best;
}

static uint32_t higher_trumps(uint32_t m, int best_st) {
    uint32_t out = 0;
    while (m) { int c = lowbit(m); m &= m - 1; if (st[c] > best_st) out |= 1u << c; }
    return out;
}

static uint32_t legal(uint32_t hand, const int *trick, int n) {
    if (n == 0) return hand;
    int lead = trick[0] >> 3;
    if (mode) {   /* SA / TA : fournir (et monter en TA), sinon défausse libre */
        uint32_t follow = hand & suit_mask[lead];
        if (!follow) return hand;
        if (mode == 2) { uint32_t h = higher_trumps(follow, st[trick[winner_index(trick, n)]]); return h ? h : follow; }
        return follow;
    }
    uint32_t trumps = hand & suit_mask[trump];
    int wi = winner_index(trick, n);
    int best_trump = -1;
    for (int i = 0; i < n; i++) if ((trick[i] >> 3) == trump && st[trick[i]] > best_trump) best_trump = st[trick[i]];
    uint32_t follow = hand & suit_mask[lead];
    if (follow) {
        if (lead == trump) { uint32_t h = higher_trumps(follow, best_trump); return h ? h : follow; }
        return follow;
    }
    int partner_master = (n - 2 >= 0) && wi == n - 2;
    if (partner_master || !trumps) return hand;
    uint32_t h = higher_trumps(trumps, best_trump);
    if (h) return h;
    return must_undertrump ? trumps : hand;
}

static inline uint64_t mix64(uint64_t x) { /* finaliseur splitmix64 */
    x ^= x >> 30; x *= 0xBF58476D1CE4E5B9ull;
    x ^= x >> 27; x *= 0x94D049BB133111EBull;
    x ^= x >> 31; return x;
}

static uint64_t hkey(const uint32_t *h, int leader) {
    uint64_t x = mix64(((uint64_t)h[0] << 32 | h[1]) ^ ((uint64_t)leader << 61));
    return mix64(x ^ ((uint64_t)h[2] << 32 | h[3]));
}

static Entry *tt_find(int leader, int create) {
    uint64_t k = hkey(hands, leader);
    uint32_t i = (uint32_t)k & (TT_SIZE - 1);
    for (int probe = 0; probe < 16; probe++, i = (i + 1) & (TT_SIZE - 1)) {
        Entry *e = &tt[i];
        if (e->gen != cur_gen) {
            if (!create) return NULL;
            e->gen = cur_gen; memcpy(e->h, hands, sizeof hands); e->leader = (uint8_t)leader;
            e->lo = -INF; e->hi = INF; e->best = -1;
            return e;
        }
        if (e->leader == leader && memcmp(e->h, hands, sizeof hands) == 0) return e;
    }
    if (!create) return NULL;
    /* table pleine localement : on écrase la case d'origine */
    Entry *e = &tt[(uint32_t)k & (TT_SIZE - 1)];
    e->gen = cur_gen; memcpy(e->h, hands, sizeof hands); e->leader = (uint8_t)leader;
    e->lo = -INF; e->hi = INF; e->best = -1;
    return e;
}

static int candidates(uint32_t lg, uint32_t alive, int *out) {
    int n = 0;
    for (int s = 0; s < 4; s++) {
        if (!(lg & suit_mask[s])) continue;
        int prev = -1;
        for (int i = 0; i < 8; i++) {
            int c = order[s][i];
            uint32_t bit = 1u << c;
            if (!(alive & bit)) continue;
            if (lg & bit) {
                if (prev >= 0 && pts[prev] == pts[c]) continue;
                out[n++] = c; prev = c;
            } else prev = -1;
        }
    }
    return n;
}

static void order_moves(int *cs, int n, const int *trick, int tn, int hint) {
    int key[8];
    int lead = tn ? trick[0] >> 3 : -1, wst = 0, pm = 0;
    if (tn) { int wi = winner_index(trick, tn); wst = st[trick[wi]]; pm = (tn - wi) == 2; }
    for (int i = 0; i < n; i++) {
        int c = cs[i], k;
        if (!tn) k = -st[c];
        else {
            int s = c >> 3;
            int wins = (s == lead || s == trump) && st[c] > wst;
            if (pm) k = wins ? 1000 + st[c] : 100 - pts[c];
            else k = wins ? st[c] : 1000 + pts[c] * 200 + st[c];
        }
        if (c == hint) k = -100000;
        key[i] = k;
    }
    for (int i = 1; i < n; i++) { /* tri par insertion */
        int c = cs[i], k = key[i], j = i - 1;
        while (j >= 0 && key[j] > k) { cs[j + 1] = cs[j]; key[j + 1] = key[j]; j--; }
        cs[j + 1] = c; key[j + 1] = k;
    }
}

static int ab(int *trick, int tn, int leader, int player, int alpha, int beta) {
    nodes++;
    int hint = -1;
    if (tn == 0) {
        uint32_t alive = hands[0] | hands[1] | hands[2] | hands[3];
        if (!alive) return 0;
        Entry *e = tt_find(leader, 0);
        if (e) {
            hint = e->best;
            if (e->lo >= beta) return e->lo;
            if (e->hi <= alpha) return e->hi;
            if (e->lo > alpha) alpha = e->lo;
            if (e->hi < beta) beta = e->hi;
            if (alpha >= beta) return e->lo;
        } else {
            int r = trick_mode ? 1 : 10;
            uint32_t m = alive;
            while (m) { r += pts[lowbit(m)]; m &= m - 1; }
            if (r <= alpha) return r;
            if (beta <= 0) return 0;
        }
    }
    int a0 = alpha, b0 = beta;
    uint32_t hand = hands[player];
    uint32_t lg = legal(hand, trick, tn);
    uint32_t alive = hands[0] | hands[1] | hands[2] | hands[3];
    for (int i = 0; i < tn; i++) alive |= 1u << trick[i];
    int cs[8];
    int n = candidates(lg, alive, cs);
    order_moves(cs, n, trick, tn, hint);
    int maxi = team(player) == 0;
    int best = maxi ? -INF : INF, best_card = -1;

    for (int i = 0; i < n; i++) {
        int c = cs[i], v;
        hands[player] = hand & ~(1u << c);
        trick[tn] = c;
        if (tn == 3) {
            int w = (leader + winner_index(trick, 4)) & 3;
            int gain = pts[trick[0]] + pts[trick[1]] + pts[trick[2]] + pts[trick[3]];
            if (!(hands[0] | hands[1] | hands[2] | hands[3])) gain += trick_mode ? 1 : 10;
            int g = team(w) == 0 ? gain : 0;
            int saved[4]; memcpy(saved, trick, sizeof saved);
            int nt[4];
            v = g + ab(nt, 0, w, w, alpha - g, beta - g);
            memcpy(trick, saved, sizeof saved);
        } else {
            v = ab(trick, tn + 1, leader, (player + 1) & 3, alpha, beta);
        }
        hands[player] = hand;
        if (maxi) { if (v > best) { best = v; best_card = c; } if (best > alpha) alpha = best; }
        else { if (v < best) { best = v; best_card = c; } if (best < beta) beta = best; }
        if (alpha >= beta) break;
    }

    if (tn == 0) {
        Entry *e = tt_find(leader, 1);
        if (best <= a0) { if (best < e->hi) e->hi = (int16_t)best; }
        else if (best >= b0) { if (best > e->lo) e->lo = (int16_t)best; }
        else { e->lo = e->hi = (int16_t)best; }
        e->best = (int8_t)best_card;
    }
    return best;
}

static int solve(const uint32_t *h, int leader, int t) {
    setup(t);
    cur_gen++;
    memcpy(hands, h, sizeof hands);
    int lo = 0, hi = trick_mode ? 33 : 162, g = trick_mode ? 16 : 81;
    int trick[4];
    while (lo < hi) {
        int beta = (g == lo) ? g + 1 : g;
        g = ab(trick, 0, leader, leader, beta - 1, beta);
        if (g < beta) hi = g; else lo = g;
    }
    return g;
}

int main(int argc, char **argv) {
    int nmodes = 4;
    for (int i = 1; i < argc; i++) {
        if (!strcmp(argv[i], "-u")) must_undertrump = 1;
        if (!strcmp(argv[i], "-6")) nmodes = 6;
        if (!strcmp(argv[i], "-k")) trick_mode = 1;
    }
    tt = (Entry *)calloc(TT_SIZE, sizeof(Entry));
    if (!tt) { fprintf(stderr, "malloc\n"); return 1; }
    unsigned long long a, b, c, d; int leader;
    while (scanf("%llu %llu %llu %llu %d", &a, &b, &c, &d, &leader) == 5) {
        uint32_t h[4] = {(uint32_t)a, (uint32_t)b, (uint32_t)c, (uint32_t)d};
        nodes = 0;
        int r[6];
        for (int t = 0; t < nmodes; t++) r[t] = solve(h, leader, t);
        for (int t = 0; t < nmodes; t++) printf("%d ", r[t]);
        printf("%lld\n", nodes);
        fflush(stdout);
    }
    free(tt);
    return 0;
}
