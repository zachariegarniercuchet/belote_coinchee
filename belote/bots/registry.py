"""
Registre central des bots — unique point d'entrée pour brancher une IA.

Philosophie :
- Le moteur (`belote/`) ne connaît les bots que via ce registre.
- Le serveur web (`server.py`, `game_session.py`), la CLI (`cli.py`) et les
  futurs scripts de compétition listent / instancient les bots d'ici, jamais
  en important directement `bots.py` ou `spark_bot_v*.py`.
- Pour brancher un nouveau bot : UNE entrée dans `BOT_REGISTRY` (ci-dessous)
  + éventuellement un nouveau fichier `belote/bots/<mon_bot>.py`.
  Voir `belote/bots/README.md` (les futurs poids ML iront dans
  `belote/bots/weights/`, créé à la demande).

Chaque entrée contient :
    id          : identifiant stable (clé API, stocké en room, envoyé au front)
    label       : nom de la version dans le sélecteur ("de Belote v3")
    family      : nom de famille choisi par le créateur ("de Belote")
    theme       : identité visuelle de la famille ("Aristos")
    avatars     : 4 fichiers de portraits, associés aux mêmes sièges que names
    version     : version publique ("v3")
    author      : auteur du bot
    description : une ligne pour l'utilisateur
    level       : 1 (faible) → 5 (expert), affiché sous forme d'étoiles
    names       : 4 prénoms distincts (index = siège). Le nom à table combine
                  prénom et famille, sans suffixe de version pour de Belote.
    factory     : callable (seat, name) -> Player. Import paresseux à
                  l'intérieur de la factory pour ne pas charger torch/onnx
                  (et les futurs gros modèles) au démarrage du serveur.
"""

from __future__ import annotations

from typing import Callable

from ..player import Player

Factory = Callable[[int, str], Player]

DEFAULT_BOT_ID = "spark_v3"

# Notes BeloElo initiales des bots, issues de la simulation de 20 000 parties
# par bot (formalisme_coinche/experiments/results/beloelo/final_ranking.csv).
# Elles servent de valeurs d'affichage tant que la base Supabase n'a pas de
# note persistée, et de graine pour la table `beloelo_players`.
BELOELO_DEFAULTS: dict[str, dict[str, float | int]] = {
    "spark": {"rating": 968.14, "games": 20105},
    "spark_v1": {"rating": 1066.51, "games": 20001},
    "spark_v2": {"rating": 1128.93, "games": 20084},
    "spark_v3": {"rating": 1173.91, "games": 20005},
    "brooklyn_v1": {"rating": 1121.97, "games": 20117},
    "brooklyn_v2": {"rating": 1053.91, "games": 20081},
    "brooklyn_v3": {"rating": 1269.53, "games": 20094},
    "brooklyn_v4": {"rating": 1164.53, "games": 20029},
    "brooklyn_v5": {"rating": 1142.53, "games": 20010},
    "neuro_v1": {"rating": 1392.54, "games": 20088},
    "neuro_v2": {"rating": 1475.45, "games": 20058},
    "neuro_v3": {"rating": 2120.20, "games": 20126},
    "heuristic": {"rating": 941.57, "games": 20133},
    "random": {"rating": -575.05, "games": 20004},
}

_WEST_PORTRAITS = ["west-buck.png", "west-daisy.png", "west-hank.png", "west-bonnie.png"]
_BOHEME_PORTRAITS = ["boheme-basile.png", "boheme-alma.png", "boheme-marceau.png", "boheme-suzon.png"]
_BELOTE_PORTRAITS = ["belote-charles.png", "belote-alienor.png", "belote-octave.png", "belote-apolline.png"]
_BROOKLYN_PORTRAITS = ["brooklyn-miles.png", "brooklyn-nora.png", "brooklyn-eli.png", "brooklyn-maya.png"]
_NEURO_PORTRAITS = ["neuro-ada.png", "neuro-alan.png", "neuro-grace.png", "neuro-kurt.png"]

# Bots archivés : retirés du catalogue public et du sélecteur, mais leur code et
# leurs métadonnées restent disponibles pour l'historique ou un benchmark.
ARCHIVED_BOTS: dict[str, dict] = {
    "random": {
        "label": "West v1",
        "family": "West",
        "theme": "Cowboys",
        "avatars": _WEST_PORTRAITS,
        "version": "v1",
        "author": "Zach",
        "description": "Choisit ses cartes au hasard parmi les coups légaux et passe le plus souvent aux enchères.",
        "level": 1,
        "names": ["Buck", "Daisy", "Hank", "Bonnie"],
        "factory": lambda seat, name: _random_bot(seat, name),
    },
    "heuristic": {
        "label": "Bohème v1",
        "family": "Bohème",
        "theme": "Bobos",
        "avatars": _BOHEME_PORTRAITS,
        "version": "v1",
        "author": "Zach",
        "description": "Suit des règles écrites à la main : enchères prudentes et suivi des cartes déjà jouées.",
        "level": 2,
        "names": ["Basile", "Alma", "Marceau", "Suzon"],
        "factory": lambda seat, name: _heuristic_bot(seat, name),
    },
}

BOT_REGISTRY: dict[str, dict] = {
    "spark": {
        "label": "de Belote v0",
        "family": "de Belote",
        "theme": "Aristos",
        "avatars": _BELOTE_PORTRAITS,
        "version": "v0",
        "author": "Zach",
        "description": "Version originale : enchères calibrées et règles de jeu adaptées au contrat et au partenaire.",
        "level": 3,
        "names": ["Charles", "Aliénor", "Octave", "Apolline"],
        "factory": lambda seat, name: _spark_bot(seat, name),
    },
    "spark_v1": {
        "label": "de Belote v1",
        "family": "de Belote",
        "theme": "Aristos",
        "avatars": _BELOTE_PORTRAITS,
        "version": "v1",
        "author": "Zach",
        "description": "Version figée à règles : évalue sa main aux enchères et adapte ses cartes à l'attaque ou à la défense.",
        "level": 4,
        "names": ["Charles", "Aliénor", "Octave", "Apolline"],
        "factory": lambda seat, name: _spark_bot_v1(seat, name),
    },
    "spark_v2": {
        "label": "de Belote v2",
        "family": "de Belote",
        "theme": "Aristos",
        "avatars": _BELOTE_PORTRAITS,
        "version": "v2",
        "author": "Zach",
        "description": "Simule plusieurs répartitions possibles des cartes cachées et choisit le coup au meilleur score moyen.",
        "level": 4,
        "names": ["Charles", "Aliénor", "Octave", "Apolline"],
        "factory": lambda seat, name: _spark_bot_v2(seat, name),
    },
    "spark_v3": {
        "label": "de Belote v3",
        "family": "de Belote",
        "theme": "Aristos",
        "avatars": _BELOTE_PORTRAITS,
        "version": "v3",
        "author": "Zach",
        "description": "Affine les simulations avec les enchères et calcule exactement les trois derniers plis dans chaque répartition simulée.",
        "level": 5,
        "names": ["Charles", "Aliénor", "Octave", "Apolline"],
        "factory": lambda seat, name: _spark_bot_v3(seat, name),
    },
    "brooklyn_v1": {
        "label": "Brooklyn v1",
        "family": "Brooklyn",
        "theme": "New-Yorkais",
        "avatars": _BROOKLYN_PORTRAITS,
        "version": "v1",
        "author": "David",
        "description": "À une couleur : Règles de David : chasse en attaque, prend du plus petit atout gagnant et encaisse les cartes de valeur hors atout. Enchères héritées de Spark. SA/TA : contrôles, cartes récupérables et soutien sans recompter les crédits.",
        "level": 3,
        "names": ["Miles", "Nora", "Eli", "Maya"],
        "factory": lambda seat, name: _brooklyn_bot(seat, name),
    },
    "brooklyn_v2": {
        "label": "Brooklyn v2",
        "family": "Brooklyn",
        "theme": "New-Yorkais",
        "avatars": _BROOKLYN_PORTRAITS,
        "version": "v2",
        "author": "David",
        "description": "À une couleur : Au moins trois atouts avec valet/neuf et un as hors atout ou deux dix seconds. Base 80, +10 pour J+9 et par as supplémentaire ; belote dès l'entrée, changements de couleur et soutien du partenaire. Jeu de carte Brooklyn. SA/TA : contrôles, cartes récupérables et soutien sans recompter les crédits.",
        "level": 3,
        "names": ["Miles", "Nora", "Eli", "Maya"],
        "factory": lambda seat, name: _brooklyn_bot_v2(seat, name),
    },
    "brooklyn_v3": {
        "label": "Brooklyn v3",
        "family": "Brooklyn",
        "theme": "New-Yorkais",
        "avatars": _BROOKLYN_PORTRAITS,
        "version": "v3",
        "author": "David",
        "description": "À une couleur : Évalue les cartes récupérables ; ouvre dès 80. Soutien : +10 par valet/neuf et as hors atout, +20 de belote, une seule fois. Entame atout même singleton pour lancer la chasse ou retourner la couleur du partenaire. SA/TA : contrôles, cartes récupérables et soutien sans recompter les crédits.",
        "level": 3,
        "names": ["Miles", "Nora", "Eli", "Maya"],
        "factory": lambda seat, name: _brooklyn_bot_v3(seat, name),
    },
    "brooklyn_v4": {
        "label": "Brooklyn v4",
        "family": "Brooklyn",
        "theme": "New-Yorkais",
        "avatars": _BROOKLYN_PORTRAITS,
        "version": "v4",
        "author": "David",
        "description": "À une couleur : Enchères de v3. Lance l'atout même singleton, puis garde le dernier sauf pour revenir au partenaire ouvreur. Sur atout demandé en attaque : plus gros gagnant sûr en 2e/3e position, sinon plus petit gagnant ; préserve son maître en dernière. En défense : préserve son maître à toute position. Petite coupe en attaque ; coupe défensive inchangée. SA/TA : contrôles, cartes récupérables et soutien sans recompter les crédits.",
        "level": 3,
        "names": ["Miles", "Nora", "Eli", "Maya"],
        "factory": lambda seat, name: _brooklyn_bot_v4(seat, name),
    },
    "brooklyn_v5": {
        "label": "Brooklyn v5",
        "family": "Brooklyn",
        "theme": "New-Yorkais",
        "avatars": _BROOKLYN_PORTRAITS,
        "version": "v5",
        "author": "David",
        "description": "Ouvertures à une couleur et SA de v4. À TA, exige du jeu hors belote ; sans trois valets ni quatre cartes immédiatement maîtresses, plafonne à 80. Soutien sans recompter les annonces propres précédentes : les as sont déjà décrits à une couleur/SA, les J/9 et belotes à TA. Après changement de couleur du partenaire, compter seulement les J/9 et belote du nouvel atout encore non décrits. Au jeu : après un tour de chasse, garde le dernier atout face à au plus deux atouts adverses possibles, même si le partenaire a ouvert la couleur. Respecte le partenaire gagnant, évite les coupes volontaires avant le dernier joueur ; en dernière position en défense, charge les points exposés même en surprenant. En défense à une couleur, garde un dix accompagné hors atout si la prise est incertaine avant le dernier joueur. Préserve as et maîtres. Soutien SA/TA sans recompter les crédits ; jeu TA inchangé.",
        "level": 3,
        "names": ["Miles", "Nora", "Eli", "Maya"],
        "factory": lambda seat, name: _brooklyn_bot_v5(seat, name),
    },
    "neuro_v1": {
        "label": "Neuro v1",
        "family": "Neuro",
        "theme": "Machines",
        "avatars": _NEURO_PORTRAITS,
        "version": "v1",
        "author": "Zach",
        "description": "Coinche souvent, contrats plutôt modestes ; à la couleur uniquement (SA/TA : de Belote v3).",
        "level": 5,
        "names": ["Ada", "Alan", "Grace", "Kurt"],
        "factory": lambda seat, name: _neuro_bot_v1(seat, name),
    },
    "neuro_v2": {
        "label": "Neuro v2",
        "family": "Neuro",
        "theme": "Machines",
        "avatars": _NEURO_PORTRAITS,
        "version": "v2",
        "author": "Zach",
        "description": "Contrats plus hauts, coinche presque jamais ; à la couleur uniquement (SA/TA : de Belote v3).",
        "level": 5,
        "names": ["Ada", "Alan", "Grace", "Kurt"],
        "factory": lambda seat, name: _neuro_bot_v2(seat, name),
    },
    "neuro_v3": {
        "label": "Neuro v3",
        "family": "Neuro",
        "theme": "Machines",
        "avatars": _NEURO_PORTRAITS,
        "version": "v3",
        "author": "Zach",
        "description": "Joue souvent Tout Atout et coinche beaucoup ; gère couleur, SA et TA.",
        "level": 5,
        "names": ["Ada", "Alan", "Grace", "Kurt"],
        "factory": lambda seat, name: _neuro_bot_v3(seat, name),
    },
}


# --- factories à import paresseux (pas de dépendance lourde au boot) --------

def _random_bot(seat: int, name: str) -> Player:
    from .classic import RandomBot
    return RandomBot(seat, name=name)


def _heuristic_bot(seat: int, name: str) -> Player:
    from .classic import HeuristicBot
    return HeuristicBot(seat, name=name)


def _spark_bot(seat: int, name: str) -> Player:
    from .spark import SparkBot
    return SparkBot(seat, name=name)


def _spark_bot_v1(seat: int, name: str) -> Player:
    from .spark_v1 import SparkBotV1
    return SparkBotV1(seat, name=name)


def _spark_bot_v2(seat: int, name: str) -> Player:
    from .spark_v2 import SparkBotV2
    return SparkBotV2(seat, name=name)


def _spark_bot_v3(seat: int, name: str) -> Player:
    from .spark_v3 import SparkBotV3
    return SparkBotV3(seat, name=name)


def _brooklyn_bot(seat: int, name: str) -> Player:
    from .brooklyn import BrooklynBot
    return BrooklynBot(seat, name=name)


def _brooklyn_bot_v2(seat: int, name: str) -> Player:
    from .brooklyn_v2 import BrooklynBotV2
    return BrooklynBotV2(seat, name=name)


def _brooklyn_bot_v3(seat: int, name: str) -> Player:
    from .brooklyn_v3 import BrooklynBotV3
    return BrooklynBotV3(seat, name=name)


def _brooklyn_bot_v4(seat: int, name: str) -> Player:
    from .brooklyn_v4 import BrooklynBotV4
    return BrooklynBotV4(seat, name=name)


def _brooklyn_bot_v5(seat: int, name: str) -> Player:
    from .brooklyn_v5 import BrooklynBotV5
    return BrooklynBotV5(seat, name=name)


def _neuro_bot_v1(seat: int, name: str) -> Player:
    from .neuro.bot import NeuroBot  # importe numpy : seulement à la création du bot
    return NeuroBot(seat, name=name)


def _neuro_bot_v2(seat: int, name: str) -> Player:
    from .neuro.bot import WEIGHTS_V2, NeuroBot
    return NeuroBot(seat, name=name, weights=WEIGHTS_V2)


def _neuro_bot_v3(seat: int, name: str) -> Player:
    from .neuro.bot import WEIGHTS_V3, NeuroBot
    return NeuroBot(seat, name=name, weights=WEIGHTS_V3)


# --- API publique ------------------------------------------------------------

def is_valid_bot(bot_id: str) -> bool:
    return bot_id in BOT_REGISTRY


def get_bot_info(bot_id: str) -> dict:
    entry = BOT_REGISTRY[bot_id]  # lève KeyError si inconnu : volontaire
    beloelo = BELOELO_DEFAULTS.get(bot_id, {"rating": 1500.0, "games": 0})
    return {"id": bot_id, "label": entry["label"],
            "family": entry["family"], "version": entry["version"], "author": entry["author"],
            "theme": entry["theme"], "avatars": list(entry["avatars"]),
            "description": entry["description"], "level": entry["level"],
            "beloelo_rating": float(beloelo["rating"]),
            "beloelo_games": int(beloelo["games"]),
            "names": [get_bot_name(bot_id, seat) for seat in range(4)]}


def get_bot_name(bot_id: str, seat: int) -> str:
    """Nom public du bot `bot_id` au siège `seat`.

    Déterministe : un même bot au même siège porte toujours le même nom.
    `bot_id` inconnu → repli sur le bot par défaut.
    """
    if bot_id not in BOT_REGISTRY:
        bot_id = DEFAULT_BOT_ID
    entry = BOT_REGISTRY[bot_id]
    first_name = entry["names"][seat % len(entry["names"])]
    if entry["family"] in ("de Belote", "Brooklyn"):
        return f"{first_name} {entry['family']}"
    return f"{first_name} {entry['family']} {entry['version']}"


def list_bots() -> list[dict]:
    """Liste JSON-safe des bots, pour l'API HTTP et le front web."""
    return [get_bot_info(bot_id) for bot_id in BOT_REGISTRY]


def create_bot(bot_id: str, seat: int, name: str | None = None) -> Player:
    """Instancie le bot `bot_id` pour le siège `seat`.

    `bot_id` inconnu → repli silencieux sur DEFAULT_BOT_ID (une partie web ne
    doit jamais planter à cause d'un vieil id stocké en room).
    Sans `name` explicite, le bot prend son nom public (`get_bot_name`).
    """
    if bot_id not in BOT_REGISTRY:
        bot_id = DEFAULT_BOT_ID
    entry = BOT_REGISTRY[bot_id]
    return entry["factory"](seat, name or get_bot_name(bot_id, seat))
