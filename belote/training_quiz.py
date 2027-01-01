"""QCM du mode entraînement : questions générées à partir des seuls faits publics.

Le module est volontairement pur (aucune dépendance Flask, réseau ou DOM) :
il reçoit un instantané de la position après un pli et produit, pour un siège
donné, une question à choix multiples, ou deux questions liées. Les mains des
autres joueurs ne servent qu'à connaître la réponse réelle des questions de
localisation ; ni les énoncés ni les options ne dépendent d'une carte cachée.
Les questions dont la réponse n'est pas certaine (« À ton avis ») sont
volontairement différées : seules les déductions publiques sont proposées.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
import random

from .cards import Card, ContractMode, Rank, Suit, Trump, full_deck
from .trick import team_of

QUIZ_CHECKPOINTS = (3, 4, 5, 6, 7)
CATEGORY_LABELS = {
    "count": "Comptage",
    "points": "Points",
    "best": "Meilleure carte",
    "deduction": "Déduction",
}

_FULL_DECK = tuple(full_deck())


@dataclass(frozen=True)
class QuizOption:
    key: str
    label: str


@dataclass(frozen=True)
class QuizQuestion:
    id: str
    category: str
    topic: str
    prompt: str
    options: tuple[QuizOption, ...]
    correct_key: str
    accepted_keys: frozenset[str]
    explanation: str
    mode: str = "exact"        # exact | tolerance | deduction
    tolerance: int = 0

    def option_label(self, key: str) -> str:
        for option in self.options:
            if option.key == key:
                return option.label
        return ""

    def is_correct(self, key: str) -> bool:
        return key in self.accepted_keys

    def correct_labels(self) -> list[str]:
        return [option.label for option in self.options
                if option.key in self.accepted_keys]


@dataclass(frozen=True)
class QuizSnapshot:
    viewer: int
    hands: dict[int, tuple[Card, ...]]
    tricks: tuple[tuple[tuple[int, Card], ...], ...]
    trick_winners: tuple[int, ...]
    atout: Trump
    checkpoint: int
    donne_number: int
    belote_announcements: tuple[dict, ...] = ()


@dataclass
class _Context:
    snapshot: QuizSnapshot
    played: set[Card]
    remaining: list[Card]
    voids: dict[int, set[Suit]]
    localized: dict[Card, int]
    points: dict[int, int]
    viewer_hand: set[Card]
    used: set[str]


def is_quiz_checkpoint(tricks_played: int) -> bool:
    """Vrai après chacun des plis 3 à 7 : une question (ou une paire liée) par pli."""
    return tricks_played in QUIZ_CHECKPOINTS


def public_voids(tricks) -> dict[int, set[Suit]]:
    """Couleurs dont chaque siège s'est publiquement montré vide.

    Lorsqu'une couleur est demandée, jouer une autre couleur prouve qu'on
    n'avait plus de carte de la couleur demandée (règle de fourniture).
    """
    voids: dict[int, set[Suit]] = {seat: set() for seat in range(4)}
    for trick in tricks:
        if not trick:
            continue
        suit_led = trick[0][1].suit
        for seat, card in trick[1:]:
            if card.suit != suit_led:
                voids[seat].add(suit_led)
    return voids


def points_from_tricks(tricks, trick_winners, atout: Trump) -> dict[int, int]:
    """Points des cartes prises dans les plis joués, hors belote et dix de der."""
    totals = {0: 0, 1: 0}
    for plays, winner in zip(tricks, trick_winners):
        totals[team_of(winner)] += sum(card.points(atout) for _, card in plays)
    return totals


def _card_key(card: Card) -> str:
    return f"{card.rank.name}_{card.suit.name}"


def _card_label(card: Card) -> str:
    return f"{card.rank.value}{card.suit.symbol()}"


def _belote_localized_cards(tricks, announcements) -> dict[Card, int]:
    """Cartes encore en jeu localisées publiquement par une annonce de belote."""
    played = {card for trick in tricks for _, card in trick}
    localized: dict[Card, int] = {}
    for entry in announcements or ():
        suit_name = entry.get("suit")
        card_id = entry.get("card_id") or ""
        seat = entry.get("seat")
        if not isinstance(seat, int) or seat not in range(4):
            continue
        try:
            suit = Suit[suit_name]
            rank = Rank[str(card_id).split("_", 1)[0]]
        except (KeyError, TypeError):
            continue
        if rank not in (Rank.ROI, Rank.DAME):
            continue
        other = Card(Rank.DAME if rank is Rank.ROI else Rank.ROI, suit)
        if other not in played:
            localized[other] = seat
    return localized


def _rng(snapshot: QuizSnapshot, salt: str) -> random.Random:
    seed = (snapshot.donne_number * 1000003
            + snapshot.checkpoint * 9176
            + snapshot.viewer * 31) & 0xFFFFFFFF
    for char in salt:
        seed = (seed * 131 + ord(char)) & 0xFFFFFFFF
    return random.Random(seed)


def _other_seats(viewer: int) -> list[int]:
    return [(viewer + offset) % 4 for offset in (1, 2, 3)]


def _seat_label(viewer: int, seat: int) -> str:
    relative = (seat - viewer) % 4
    return {
        0: "Toi",
        1: "Adversaire de droite",
        2: "Ton partenaire",
        3: "Adversaire de gauche",
    }.get(relative, str(seat))


def _seat_inline(viewer: int, seat: int) -> str:
    relative = (seat - viewer) % 4
    return {
        0: "toi",
        1: "l'adversaire de droite",
        2: "ton partenaire",
        3: "l'adversaire de gauche",
    }.get(relative, str(seat))


def _capitalize(text: str) -> str:
    return text[:1].upper() + text[1:] if text else text


def _join_fr(items: list[str]) -> str:
    if not items:
        return ""
    if len(items) == 1:
        return items[0]
    if len(items) == 2:
        return f"{items[0]} et {items[1]}"
    return ", ".join(items[:-1]) + f" et {items[-1]}"


def _plural(count: int, singular: str, plural: str | None = None) -> str:
    if count > 1:
        return f"{count} {plural or singular + 's'}"
    return f"{count} {singular}"


def _make_question(category, topic, prompt, options, correct_key,
                   accepted_keys, explanation, mode="exact", tolerance=0):
    return QuizQuestion(
        id="",
        category=category,
        topic=topic,
        prompt=prompt,
        options=tuple(options),
        correct_key=correct_key,
        accepted_keys=frozenset(accepted_keys),
        explanation=explanation,
        mode=mode,
        tolerance=tolerance,
    )


def _count_options(correct, minimum, maximum, snapshot, salt):
    others = [value for value in range(minimum, maximum + 1) if value != correct]
    others.sort(key=lambda value: (abs(value - correct), value))
    values = [correct] + others[:3]
    _rng(snapshot, salt).shuffle(values)
    return tuple(QuizOption(str(value), str(value)) for value in values)


def _points_options(correct, tolerance, snapshot, salt):
    step = max(5, tolerance * 2)
    candidates = [correct + k * step for k in (-2, -1, 1, 2, 3)]
    candidates = [value for value in candidates
                  if value >= 0 and abs(value - correct) > tolerance]
    candidates.sort(key=lambda value: (abs(value - correct), value))
    values = [correct] + candidates[:3]
    _rng(snapshot, salt).shuffle(values)
    options = tuple(QuizOption(str(value), str(value)) for value in values)
    accepted = frozenset(str(value) for value in values
                         if abs(value - correct) <= tolerance)
    return options, accepted


def _card_options(correct_card: Card, suit: Suit, snapshot, atout: Trump, salt):
    pool = sorted((card for card in _FULL_DECK if card.suit == suit),
                  key=lambda card: (card.strength_index(atout), card.rank.name))
    chosen = [correct_card]
    for card in pool:
        if card not in chosen:
            chosen.append(card)
        if len(chosen) == 4:
            break
    _rng(snapshot, salt).shuffle(chosen)
    return tuple(QuizOption(_card_key(card), _card_label(card)) for card in chosen)


def _holder_of(card: Card, hands: dict[int, tuple[Card, ...]]) -> int | None:
    for seat, hand in hands.items():
        if card in hand:
            return seat
    return None


def _trumps_count_question(ctx: _Context, ask_remaining: bool) -> QuizQuestion | None:
    snapshot = ctx.snapshot
    atout = snapshot.atout
    if not isinstance(atout, Suit):
        return None
    topic = "trumps_remaining" if ask_remaining else "trumps_played"
    if topic in ctx.used:
        return None
    remaining_trumps = [card for card in ctx.remaining if card.suit == atout]
    played_trumps = [card for card in ctx.played if card.suit == atout]
    if ask_remaining:
        value = len(remaining_trumps)
        prompt = "Combien d'atouts restent-ils à jouer ?"
        explanation = (
            f"{_plural(len(played_trumps), 'atout')} sur 8 "
            f"{'ont' if len(played_trumps) > 1 else 'a'} déjà été joué"
            f"{'s' if len(played_trumps) > 1 else ''} ; il en reste {value}."
        )
    else:
        value = len(played_trumps)
        prompt = "Combien d'atouts ont déjà été joués ?"
        explanation = (
            f"{_plural(value, 'atout')} sur 8 "
            f"{'ont' if value > 1 else 'a'} été joué"
            f"{'s' if value > 1 else ''} ; il en reste {len(remaining_trumps)}."
        )
    options = _count_options(value, 0, 8, snapshot, topic)
    return _make_question(
        "count", topic, prompt, options, str(value), {str(value)}, explanation,
    )


def _q_trumps_count(ctx: _Context) -> QuizQuestion | None:
    snapshot = ctx.snapshot
    ask_remaining = max(1, snapshot.donne_number) % 2 == 0
    return _trumps_count_question(ctx, ask_remaining)


def _suit_count_choice(ctx: _Context):
    snapshot = ctx.snapshot
    atout = snapshot.atout
    suits = list(Suit)
    offset = (snapshot.donne_number + snapshot.checkpoint) % len(suits)
    ordered = suits[offset:] + suits[:offset]
    if isinstance(atout, Suit):
        ordered = [suit for suit in ordered if suit != atout] + [atout]
    for suit in ordered:
        played_n = sum(1 for card in ctx.played if card.suit == suit)
        if not (0 < played_n < 8):
            continue
        for ask_remaining in (
            (snapshot.donne_number + snapshot.checkpoint + len(suit.name)) % 2 == 0,
            (snapshot.donne_number + snapshot.checkpoint + len(suit.name)) % 2 == 1,
        ):
            topic = f"suit_{'remaining' if ask_remaining else 'played'}_{suit.name}"
            if topic in ctx.used:
                continue
            return suit, played_n, ask_remaining, topic
    for suit in ordered:
        played_n = sum(1 for card in ctx.played if card.suit == suit)
        for ask_remaining in (True, False):
            topic = f"suit_{'remaining' if ask_remaining else 'played'}_{suit.name}"
            if topic in ctx.used:
                continue
            if ask_remaining and played_n == 8:
                continue
            if not ask_remaining and played_n == 0:
                continue
            return suit, played_n, ask_remaining, topic
    return None


def _suit_count_question(ctx: _Context, suit: Suit,
                         ask_remaining: bool) -> QuizQuestion | None:
    topic = f"suit_{'remaining' if ask_remaining else 'played'}_{suit.name}"
    if topic in ctx.used:
        return None
    played_n = sum(1 for card in ctx.played if card.suit == suit)
    remaining_n = 8 - played_n
    snapshot = ctx.snapshot
    if ask_remaining:
        value = remaining_n
        prompt = f"Combien de cartes de {suit.symbol()} restent-elles à jouer ?"
    else:
        value = played_n
        prompt = f"Combien de cartes de {suit.symbol()} ont déjà été jouées ?"
    explanation = (
        f"{_plural(played_n, 'carte')} de {suit.symbol()} déjà jouée"
        f"{'s' if played_n > 1 else ''}, il en reste {remaining_n}."
    )
    options = _count_options(value, 0, 8, snapshot, topic)
    return _make_question(
        "count", topic, prompt, options, str(value), {str(value)}, explanation,
    )


def _q_suit_count(ctx: _Context) -> QuizQuestion | None:
    choice = _suit_count_choice(ctx)
    if choice is None:
        return None
    suit, _played_n, ask_remaining, _topic = choice
    return _suit_count_question(ctx, suit, ask_remaining)


def _q_points_our(ctx: _Context) -> QuizQuestion | None:
    return _q_points(ctx, opponent=False)


def _q_points_opponent(ctx: _Context) -> QuizQuestion | None:
    return _q_points(ctx, opponent=True)


def _q_points(ctx: _Context, opponent: bool) -> QuizQuestion | None:
    snapshot = ctx.snapshot
    checkpoint = max(3, min(7, snapshot.checkpoint))
    tolerance = 10 if checkpoint == 3 else 5 if checkpoint in (4, 5) else 0
    team = team_of(snapshot.viewer)
    if opponent:
        team = 1 - team
    value = ctx.points[team]
    topic = "points_opponent" if opponent else "points_our"
    if topic in ctx.used:
        return None
    who = "l'équipe adverse" if opponent else "ton équipe"
    precision = (f"à ±{tolerance} points près" if tolerance else "valeur exacte")
    prompt = (
        f"Combien de points {who} a-t-elle marqués dans les plis déjà joués ? "
        f"({precision}, sans belote ni dix de der)"
    )
    own_team = team_of(snapshot.viewer)
    other_team = 1 - own_team
    explanation = (
        f"Ton équipe a marqué {ctx.points[own_team]} points et l'équipe adverse "
        f"{ctx.points[other_team]} points dans les plis joués (hors belote et "
        f"dix de der). "
        + (f"Une réponse à ±{tolerance} points près était acceptée."
           if tolerance else "Il fallait la valeur exacte.")
    )
    options, accepted = _points_options(value, tolerance, snapshot, topic)
    return _make_question(
        "points", topic, prompt, options, str(value), accepted, explanation,
        mode="tolerance" if tolerance else "exact", tolerance=tolerance,
    )


def _best_card_explanation(ctx: _Context, best: Card, suit: Suit,
                           suit_label: str) -> str:
    atout = ctx.snapshot.atout
    stronger = sorted(
        (card for card in ctx.played
         if card.suit == suit
         and card.strength_index(atout) < best.strength_index(atout)),
        key=lambda card: card.strength_index(atout),
    )
    label = _card_label(best)
    if stronger:
        played_text = _join_fr([_card_label(card) for card in stronger])
        verb = "étaient déjà jouées" if len(stronger) > 1 else "était déjà jouée"
        sentence = (
            f"{played_text} {verb} : la meilleure carte encore en jeu "
            f"{suit_label} est {label}."
        )
    else:
        sentence = f"La meilleure carte encore en jeu {suit_label} est {label}."
    if best in ctx.viewer_hand:
        sentence += " Tu l'as en main."
    return sentence


def _q_best_trump(ctx: _Context) -> QuizQuestion | None:
    snapshot = ctx.snapshot
    atout = snapshot.atout
    if not isinstance(atout, Suit):
        return None
    topic = "best_trump"
    if topic in ctx.used:
        return None
    remaining = [card for card in ctx.remaining if card.suit == atout]
    if not remaining:
        return None
    best = min(remaining, key=lambda card: (card.atout_strength_index(), card.rank.name))
    options = _card_options(best, atout, snapshot, atout, topic)
    explanation = _best_card_explanation(ctx, best, atout, "à l'atout")
    return _make_question(
        "best", topic,
        "Quelle est la meilleure carte d'atout encore en jeu ?",
        options, _card_key(best), {_card_key(best)}, explanation,
    )


def _best_suit_question(ctx: _Context, suit: Suit) -> QuizQuestion | None:
    snapshot = ctx.snapshot
    atout = snapshot.atout
    topic = f"best_suit_{suit.name}"
    if topic in ctx.used:
        return None
    remaining = [card for card in ctx.remaining if card.suit == suit]
    if not remaining:
        return None
    best = min(remaining, key=lambda card: (card.strength_index(atout), card.rank.name))
    options = _card_options(best, suit, snapshot, atout, topic)
    if isinstance(atout, Suit) and suit == atout:
        prompt = "Quelle est la meilleure carte restante à l'atout ?"
        suit_label = "à l'atout"
    else:
        prompt = (f"Quelle est la meilleure carte restante dans la couleur "
                  f"{suit.symbol()} ?")
        suit_label = f"dans la couleur {suit.symbol()}"
    explanation = _best_card_explanation(ctx, best, suit, suit_label)
    return _make_question(
        "best", topic, prompt, options, _card_key(best), {_card_key(best)},
        explanation,
    )


def _q_best_suit(ctx: _Context) -> QuizQuestion | None:
    snapshot = ctx.snapshot
    atout = snapshot.atout
    suits = list(Suit)
    offset = (snapshot.donne_number + snapshot.checkpoint + 1) % len(suits)
    ordered = suits[offset:] + suits[:offset]
    if isinstance(atout, Suit):
        ordered = [suit for suit in ordered if suit != atout] + [atout]
    valid = []
    for suit in ordered:
        topic = f"best_suit_{suit.name}"
        if topic in ctx.used:
            continue
        if any(card.suit == suit for card in ctx.remaining):
            valid.append(suit)
    if not valid:
        return None
    with_played = [suit for suit in valid
                   if any(card.suit == suit for card in ctx.played)]
    suit = (with_played or valid)[0]
    return _best_suit_question(ctx, suit)


def _seat_options(viewer: int) -> tuple[QuizOption, ...]:
    return tuple(
        QuizOption(str(seat), _seat_label(viewer, seat))
        for seat in _other_seats(viewer)
    )


def _location_question(ctx: _Context, target: Card, *, trump: bool,
                       last_of_suit: bool) -> QuizQuestion | None:
    snapshot = ctx.snapshot
    if trump:
        topic = f"trump_location_{_card_key(target)}"
    else:
        topic = f"card_location_{_card_key(target)}"
    if topic in ctx.used:
        return None
    holder = _holder_of(target, snapshot.hands)
    if holder is None or holder == snapshot.viewer:
        return None
    other_seats = _other_seats(snapshot.viewer)
    voids = ctx.voids
    possible = [seat for seat in other_seats if target.suit not in voids[seat]]
    if holder not in possible:
        return None
    # Les questions « À ton avis » incertaines sont mises de côté : on ne pose
    # une question de localisation que si les vides publics désignent un seul
    # siège possible. La réponse est alors certaine.
    if len(possible) != 1:
        return None
    void_seats = [seat for seat in other_seats if seat not in possible]
    options = _seat_options(snapshot.viewer)
    label = _card_label(target)
    if trump:
        if last_of_suit:
            prompt = f"Qui détient le dernier atout ({label}) ?"
        else:
            prompt = f"Qui détient {label} à l'atout ?"
        void_place = "à l'atout"
    else:
        if last_of_suit:
            prompt = (f"Qui détient la dernière carte de "
                      f"{target.suit.symbol()} ({label}) ?")
        else:
            prompt = f"Qui détient {label} ?"
        void_place = f"dans la couleur {target.suit.symbol()}"
    holder_text = _seat_inline(snapshot.viewer, holder)
    void_labels = _join_fr(
        [_seat_inline(snapshot.viewer, seat) for seat in void_seats])
    verb = "avaient" if len(void_seats) > 1 else "avait"
    explanation = (
        f"Seul {holder_text} pouvait encore détenir {label} : "
        f"{_capitalize(void_labels)} {verb} déjà montré un void "
        f"{void_place}. C'était une déduction."
    )
    return _make_question(
        "deduction", topic, prompt, options, str(holder), {str(holder)},
        explanation, mode="deduction",
    )


def _q_trump_location(ctx: _Context) -> QuizQuestion | None:
    snapshot = ctx.snapshot
    atout = snapshot.atout
    if not isinstance(atout, Suit):
        return None
    remaining_trumps = [card for card in ctx.remaining if card.suit == atout]
    if not remaining_trumps:
        return None
    unseen = sorted(
        (card for card in remaining_trumps
         if card not in ctx.viewer_hand and card not in ctx.localized),
        key=lambda card: (card.atout_strength_index(), card.rank.name),
    )
    last_of_suit = len(remaining_trumps) == 1
    for target in unseen:
        question = _location_question(
            ctx, target, trump=True, last_of_suit=last_of_suit)
        if question is not None:
            return question
    return None


def _q_card_location(ctx: _Context) -> QuizQuestion | None:
    snapshot = ctx.snapshot
    atout = snapshot.atout
    candidates = [card for card in ctx.remaining
                  if card not in ctx.viewer_hand
                  and card not in ctx.localized]
    if not candidates:
        return None
    # Les couleurs annexes sont plus variées que l'atout, déjà couvert par le
    # quiz d'atout quand il existe.
    if isinstance(atout, Suit):
        side_candidates = [card for card in candidates if card.suit != atout]
        if side_candidates:
            candidates = side_candidates
    remaining_by_suit: dict[Suit, int] = {}
    for card in ctx.remaining:
        remaining_by_suit[card.suit] = remaining_by_suit.get(card.suit, 0) + 1

    scored = []
    for card in candidates:
        holder = _holder_of(card, snapshot.hands)
        if holder is None or holder == snapshot.viewer:
            continue
        possible = [seat for seat in _other_seats(snapshot.viewer)
                    if card.suit not in ctx.voids[seat]]
        if holder not in possible:
            continue
        last_of_suit = remaining_by_suit.get(card.suit, 0) == 1
        scored.append((
            len(possible),
            0 if last_of_suit else 1,
            -card.points(atout),
            card.strength_index(atout),
            card.suit.name,
            card.rank.name,
            card,
        ))
    if not scored:
        return None
    scored.sort(key=lambda item: item[:-1])
    for item in scored:
        target = item[-1]
        last_of_suit = remaining_by_suit.get(target.suit, 0) == 1
        question = _location_question(
            ctx, target, trump=False, last_of_suit=last_of_suit)
        if question is not None:
            return question
    return None


def _build_context(snapshot: QuizSnapshot) -> _Context:
    played = {card for trick in snapshot.tricks for _, card in trick}
    remaining = [card for card in _FULL_DECK if card not in played]
    hands = {seat: tuple(cards) for seat, cards in snapshot.hands.items()}
    return _Context(
        snapshot=replace(snapshot, hands=hands),
        played=played,
        remaining=remaining,
        voids=public_voids(snapshot.tricks),
        localized=_belote_localized_cards(snapshot.tricks,
                                          snapshot.belote_announcements),
        points=points_from_tricks(snapshot.tricks, snapshot.trick_winners,
                                  snapshot.atout),
        viewer_hand=set(hands.get(snapshot.viewer, ())),
        used=set(),
    )


def _linked_follow_up(ctx: _Context, primary: QuizQuestion) -> QuizQuestion | None:
    """Seconde question autorisée uniquement si elle prolonge directement la première."""
    topic = primary.topic
    if topic in ("trumps_played", "trumps_remaining"):
        return _q_best_trump(ctx)
    if topic == "best_trump":
        for ask_remaining in (True, False):
            question = _trumps_count_question(ctx, ask_remaining)
            if question is not None:
                return question
        return None
    if topic.startswith(("suit_played_", "suit_remaining_")):
        suit_name = topic.rsplit("_", 1)[1]
        try:
            suit = Suit[suit_name]
        except KeyError:
            return None
        return _best_suit_question(ctx, suit)
    if topic.startswith("best_suit_"):
        try:
            suit = Suit[topic[len("best_suit_"):]]
        except KeyError:
            return None
        for ask_remaining in (True, False):
            question = _suit_count_question(ctx, suit, ask_remaining)
            if question is not None:
                return question
        return None
    if topic == "points_our":
        return _q_points_opponent(ctx)
    if topic == "points_opponent":
        return _q_points_our(ctx)
    return None


def build_quiz(snapshot: QuizSnapshot) -> list[QuizQuestion]:
    """Construit la question du pli courant, ou deux questions liées.

    Une seule question est posée par défaut ; une seconde n'est ajoutée que
    si elle porte sur le même thème (même couleur, même atout ou mêmes points).
    La difficulté de lecture des points suit l'avancement du pli, et le thème
    tourne selon la donne et le pli pour varier les catégories. Les questions
    incertaines sont exclues ; des questions de repli garantissent une suite
    non vide en SA/TA ou lorsqu'une couleur est épuisée.
    """
    ctx = _build_context(snapshot)
    checkpoint = max(3, min(7, snapshot.checkpoint))
    theme = ((max(1, snapshot.donne_number) - 1) + (checkpoint - 3)) % 4
    chains = (
        [_q_trumps_count, _q_best_trump, _q_trump_location,
         _q_best_suit, _q_points_our],
        [_q_points_our, _q_points_opponent, _q_suit_count,
         _q_best_suit, _q_card_location],
        [_q_card_location, _q_trump_location, _q_suit_count,
         _q_best_suit, _q_points_our],
        [_q_best_suit, _q_trumps_count, _q_best_trump,
         _q_points_our, _q_card_location],
    )
    fallbacks = [
        _q_suit_count, _q_points_our, _q_best_suit, _q_card_location,
        _q_best_trump, _q_points_opponent, _q_trumps_count, _q_trump_location,
    ]
    builders = list(chains[theme])
    for builder in fallbacks:
        if builder not in builders:
            builders.append(builder)
    primary = None
    for builder in builders:
        question = builder(ctx)
        if question is None or question.topic in ctx.used:
            continue
        primary = question
        break
    if primary is None:
        return []
    ctx.used.add(primary.topic)
    questions = [replace(primary, id="q1")]
    allow_pair = (max(1, snapshot.donne_number) + checkpoint) % 3 == 0
    if allow_pair:
        follow_up = _linked_follow_up(ctx, primary)
        if follow_up is not None and follow_up.topic not in ctx.used:
            ctx.used.add(follow_up.topic)
            questions.append(replace(follow_up, id="q2"))
    return questions
