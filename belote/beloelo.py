"""BeloElo : Elo d'équipe pondéré par la marge, avec synergie de paire.

Implémentation de référence du système décrit dans
``formalisme_coinche/docs/beloelo/beloelo.tex`` :

- note d'équipe : moyenne des deux joueurs, plus ``max(0, b_ij)`` (bonus de paire) ;
- résultat attendu : courbe logistique Elo standard (400 points par facteur 10) ;
- mise à jour : ``R_i += K_i * m * (W - E)`` avec ``m = |A-B| / (A+B)`` ;
- ``K`` par joueur : 200 (parties 1-30), 100 (31-100), 50 (101+) ;
- bonus de paire ``b_ij`` : cumul de la moyenne des gains des deux joueurs
  lorsqu'ils jouent ensemble (négatif en cas de défaite).

Cette version Python sert de référence lisible et de source pour les valeurs
par défaut des bots. La mise à jour persistée en production est faite par la
fonction SQL ``beloelo_apply_game`` (voir ``supabase/migrations``).
"""
from __future__ import annotations

import math
from dataclasses import dataclass

# (nombre de parties déjà jouées strictement inférieur à la borne, K)
K_PRESETS: dict[str, tuple[tuple[float, float], ...]] = {
    "slides": (
        (30, 200.0),
        (100, 100.0),
        (math.inf, 50.0),
    ),
    "lower25": (
        (30, 200.0),
        (100, 100.0),
        (500, 50.0),
        (math.inf, 25.0),
    ),
    "lower10": (
        (30, 200.0),
        (100, 100.0),
        (500, 50.0),
        (1500, 25.0),
        (math.inf, 10.0),
    ),
    "lower5": (
        (30, 200.0),
        (100, 100.0),
        (500, 50.0),
        (1500, 25.0),
        (3000, 10.0),
        (math.inf, 5.0),
    ),
}
DEFAULT_K_SCHEDULE: tuple[tuple[float, float], ...] = K_PRESETS["slides"]


def parse_k_schedule(spec: str) -> tuple[tuple[float, float], ...]:
    """Parse une spécification ``"30:200,100:100,inf:50"``.

    Chaque segment ``borne:K`` s'applique quand ``parties_jouées < borne``.
    """
    schedule: list[tuple[float, float]] = []
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        if ":" not in part:
            raise ValueError(f"segment de planning K invalide : {part!r}")
        limit_s, k_s = (x.strip() for x in part.split(":", 1))
        limit = math.inf if limit_s.lower() in ("inf", "infinity", "∞") else float(limit_s)
        k = float(k_s)
        if limit <= 0 or k < 0:
            raise ValueError(f"segment de planning K invalide : {part!r}")
        if schedule and limit <= schedule[-1][0]:
            raise ValueError("les bornes du planning K doivent être strictement croissantes")
        schedule.append((limit, k))
    if not schedule:
        raise ValueError("planning K vide")
    return tuple(schedule)


def k_for_games(
    games_played: int,
    schedule: tuple[tuple[float, float], ...] = DEFAULT_K_SCHEDULE,
) -> float:
    """Retourne le K d'un joueur qui a déjà joué ``games_played`` parties."""
    for limit, k in schedule:
        if games_played < limit:
            return k
    return schedule[-1][1]


def expected_score(rating_a: float, rating_b: float) -> float:
    """Probabilité (ou résultat attendu) de l'équipe A contre l'équipe B."""
    return 1.0 / (1.0 + 10.0 ** (-(rating_a - rating_b) / 400.0))


def margin(score_a: float, score_b: float) -> float:
    """Marge normalisée ``|A-B| / (A+B)`` dans [0, 1] (0 si 0-0)."""
    total = score_a + score_b
    if total <= 0:
        return 0.0
    return abs(score_a - score_b) / total


@dataclass
class Player:
    """État BeloElo d'un joueur."""

    name: str
    rating: float = 1500.0
    games: int = 0


@dataclass
class UpdateResult:
    """Détail d'une mise à jour (utile aux tests et aux traces)."""

    e: float
    m: float
    w: float
    delta: float
    team_rating_a: float
    team_rating_b: float
    changes: dict[str, float]
    pair_bonus_changes: dict[tuple[str, str], float]


class BeloElo:
    """Système de classement BeloElo pour des équipes de deux joueurs.

    Les équipes sont des tuples de deux noms. En mode « solo » on peut passer
    ``(bot, bot)`` pour représenter un bot qui tient seul son camp (les deux
    sièges) ; le joueur n'est alors mis à jour qu'une fois.
    """

    def __init__(
        self,
        names: list[str] | tuple[str, ...],
        start_rating: float = 1500.0,
        k_schedule: tuple[tuple[float, float], ...] = DEFAULT_K_SCHEDULE,
        pair_bonus_in_rating: bool = True,
    ) -> None:
        self.players: dict[str, Player] = {
            name: Player(name=name, rating=float(start_rating)) for name in names
        }
        if len(self.players) != len(names):
            raise ValueError("noms de joueurs dupliqués")
        self.k_schedule = tuple(k_schedule)
        self.pair_bonus_in_rating = bool(pair_bonus_in_rating)
        self.pair_bonus: dict[tuple[str, str], float] = {}

    # ---- lecture ---------------------------------------------------------
    def k(self, name: str) -> float:
        return k_for_games(self.players[name].games, self.k_schedule)

    @staticmethod
    def _pair_key(a: str, b: str) -> tuple[str, str]:
        return (a, b) if a <= b else (b, a)

    def bonus(self, a: str, b: str) -> float:
        return self.pair_bonus.get(self._pair_key(a, b), 0.0)

    def team_rating(self, a: str, b: str) -> float:
        base = 0.5 * (self.players[a].rating + self.players[b].rating)
        if self.pair_bonus_in_rating:
            base += max(0.0, self.bonus(a, b))
        return base

    def expected(self, team_a: tuple[str, str], team_b: tuple[str, str]) -> float:
        return expected_score(self.team_rating(*team_a), self.team_rating(*team_b))

    # ---- mise à jour -----------------------------------------------------
    def update(
        self,
        team_a: tuple[str, str],
        team_b: tuple[str, str],
        score_a: float,
        score_b: float,
    ) -> UpdateResult:
        """Met à jour les notes après une partie (scores finaux A et B)."""
        a1, a2 = team_a
        b1, b2 = team_b
        for name in (a1, a2, b1, b2):
            if name not in self.players:
                raise KeyError(f"joueur inconnu : {name}")
        if {a1, a2} & {b1, b2}:
            raise ValueError("un même joueur ne peut pas être dans les deux équipes")

        rating_a = self.team_rating(a1, a2)
        rating_b = self.team_rating(b1, b2)
        e = expected_score(rating_a, rating_b)
        if score_a > score_b:
            w = 1.0
        elif score_a < score_b:
            w = 0.0
        else:
            w = 0.5
        m = margin(score_a, score_b)
        delta = m * (w - e)

        changes: dict[str, float] = {}
        # set(...) : en mode solo (bot, bot), le joueur n'est mis à jour qu'une fois.
        for name in set(team_a):
            player = self.players[name]
            change = k_for_games(player.games, self.k_schedule) * delta
            player.rating += change
            player.games += 1
            changes[name] = change
        for name in set(team_b):
            player = self.players[name]
            change = -k_for_games(player.games, self.k_schedule) * delta
            player.rating += change
            player.games += 1
            changes[name] = change

        pair_changes: dict[tuple[str, str], float] = {}
        for team in (team_a, team_b):
            gain = 0.5 * (changes[team[0]] + changes[team[1]])
            key = self._pair_key(*team)
            self.pair_bonus[key] = self.pair_bonus.get(key, 0.0) + gain
            pair_changes[key] = gain

        return UpdateResult(
            e=e,
            m=m,
            w=w,
            delta=delta,
            team_rating_a=rating_a,
            team_rating_b=rating_b,
            changes=changes,
            pair_bonus_changes=pair_changes,
        )

    # ---- commodités ------------------------------------------------------
    def ratings(self) -> dict[str, float]:
        return {name: p.rating for name, p in self.players.items()}

    def games_played(self) -> dict[str, int]:
        return {name: p.games for name, p in self.players.items()}
