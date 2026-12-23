/* Bibliothèque partagée double-dummy : valeur DD de CHAQUE carte jouable depuis une position
 * quelconque (pli entamé compris). Sert d'enseignant (v4) et de joueur DD pour l'évaluation.
 *
 * Même algorithme et mêmes règles que dd.c (on l'inclut tel quel, son main est renommé).
 *
 * Compilation :
 *   Windows : python -m ziglang cc -O3 -shared -o belote/dd/libcoinche_dd.dll belote/dd/ddlib.c
 *   Linux   : python -m ziglang cc -O3 -shared -fPIC -o belote/dd/libcoinche_dd.so belote/dd/ddlib.c
 *
 * Convention de valeur : points de cartes (dix de der compris, belote non comprise) que le CAMP du
 * joueur au trait marque d'ici la fin de la donne, plis déjà terminés exclus, cartes du pli en
 * cours comprises. Jeu parfait des deux camps, les 4 mains connues. Avec tricks_only (capot),
 * chaque carte vaut 1 et le dernier pli 1 : la valeur maximise le nombre de plis.
 */
#define main dd_main_unused
#include "dd.c"
#undef main

#ifdef _WIN32
#define EXPORT __declspec(dllexport)
#else
#define EXPORT __attribute__((visibility("default")))
#endif

static int tt_ready = 0;

EXPORT int dd_init(int tt_bits) {
    (void)tt_bits; /* TT_SIZE est fixé à la compilation (dd.c) */
    if (!tt_ready) {
        tt = (Entry *)calloc(TT_SIZE, sizeof(Entry));
        if (!tt) return -1;
        tt_ready = 1;
    }
    return 0;
}

/* Valeur N-S (points restants) du nœud (trick[0..tn-1], leader, player) par MTD(f), bornes [0, R]. */
static int mtd_node(int *trick, int tn, int leader, int player, int R) {
    int lo = 0, hi = R, g = R / 2;
    while (lo < hi) {
        int beta = (g == lo) ? g + 1 : g;
        int tr[4];
        memcpy(tr, trick, sizeof tr);
        g = ab(tr, tn, leader, player, beta - 1, beta);
        if (g < beta) hi = g; else lo = g;
    }
    return g;
}

/* Valeur N-S (points restants depuis la position AVANT le coup) si `player` joue `c`. */
static int value_of_move(const int *trick_in, int tn, int leader, int player, int c, int R) {
    int trick[4] = {-1, -1, -1, -1};
    for (int i = 0; i < tn; i++) trick[i] = trick_in[i];
    uint32_t hand = hands[player];
    hands[player] = hand & ~(1u << c);
    trick[tn] = c;
    int v;
    if (tn == 3) {
        int w = (leader + winner_index(trick, 4)) & 3;
        int gain = pts[trick[0]] + pts[trick[1]] + pts[trick[2]] + pts[trick[3]];
        if (!(hands[0] | hands[1] | hands[2] | hands[3])) gain += trick_mode ? 1 : 10;
        int g = team(w) == 0 ? gain : 0;
        int nt[4] = {0, 0, 0, 0};
        v = g + ((hands[0] | hands[1] | hands[2] | hands[3]) ? mtd_node(nt, 0, w, w, R - gain) : 0);
    } else {
        v = mtd_node(trick, tn + 1, leader, (player + 1) & 3, R);
    }
    hands[player] = hand;
    return v;
}

/* Une position. h : mains ACTUELLES (cartes du pli en cours retirées), trick : cartes du pli en
 * cours (tn de 0 à 3) dans l'ordre de jeu depuis `leader` ; le joueur au trait est leader + tn.
 * out[32] : valeur pour le camp du joueur au trait de chaque carte légale, -1 sinon.
 * Retour : nombre de cartes légales, ou -1 si position invalide. */
static int card_values_one(const uint32_t *h, int t, const int *trick, int tn, int leader, int *out) {
    setup(t);
    cur_gen++;
    memcpy(hands, h, sizeof hands);
    int player = (leader + tn) & 3;
    for (int i = 0; i < 32; i++) out[i] = -1;
    uint32_t hand = hands[player];
    if (!hand) return -1;
    uint32_t lg = legal(hand, trick, tn);
    uint32_t alive = hands[0] | hands[1] | hands[2] | hands[3];
    int R = trick_mode ? 1 : 10;
    { uint32_t m = alive; while (m) { R += pts[lowbit(m)]; m &= m - 1; } }
    for (int i = 0; i < tn; i++) { alive |= 1u << trick[i]; R += pts[trick[i]]; }
    int n = 0;
    for (int s = 0; s < 4; s++) {
        if (!(lg & suit_mask[s])) continue;
        int prev = -1, prev_v = 0;
        for (int i = 0; i < 8; i++) {
            int c = order[s][i];
            uint32_t bit = 1u << c;
            if (!(alive & bit)) continue;
            if (lg & bit) {
                int v;
                if (prev >= 0 && pts[prev] == pts[c]) v = prev_v;   /* carte équivalente */
                else { v = value_of_move(trick, tn, leader, player, c, R); prev = c; prev_v = v; }
                out[c] = team(player) == 0 ? v : R - v;
                n++;
            } else prev = -1;
        }
    }
    return n;
}

EXPORT int dd_card_values_batch_mode(int n, const uint32_t *h, const int *trump, const int *trick,
                                     const int *tn, const int *leader, int undertrump,
                                     int tricks_only, int *out) {
    if (dd_init(0)) return -1;
    must_undertrump = undertrump;
    trick_mode = tricks_only ? 1 : 0;
    int ok = 0;
    for (int i = 0; i < n; i++)
        if (card_values_one(h + 4 * i, trump[i], trick + 4 * i, tn[i], leader[i], out + 32 * i) >= 0) ok++;
    return ok;
}

EXPORT int dd_card_values_batch(int n, const uint32_t *h, const int *trump, const int *trick,
                                const int *tn, const int *leader, int undertrump, int *out) {
    return dd_card_values_batch_mode(n, h, trump, trick, tn, leader, undertrump, 0, out);
}

/* Valeur N-S d'une donne entière (pour vérifier contre dd.c). */
EXPORT int dd_solve_full(const uint32_t *h, int leader, int t, int undertrump) {
    if (dd_init(0)) return -1;
    must_undertrump = undertrump;
    trick_mode = 0;
    return solve(h, leader, t);
}

EXPORT long long dd_nodes(void) { return nodes; }
