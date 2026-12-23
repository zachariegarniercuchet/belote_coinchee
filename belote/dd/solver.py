"""Interface ctypes vers le solveur double-dummy C (dd.c / ddlib.c).

Le solveur reçoit les quatre mains restantes, le pli en cours et le contrat
(couleur, Sans Atout ou Tout Atout). Il renvoie, pour chaque carte légale du
joueur au trait, les points que son équipe marque encore de la donne (dix de
der compris, belote non comprise). La carte (ou les cartes) de valeur maximale
est donc la meilleure carte en jeu parfait.

Le C conserve un état global (table de transposition, mains, atout) : tous les
appels sont sérialisés par un verrou. Aucune dépendance NumPy n'est requise.
"""

from __future__ import annotations

import ctypes
import os
import sys
import threading
from pathlib import Path

from belote.cards import Card, ContractMode, Rank, Suit

SOLVER_DIR = Path(__file__).resolve().parent

_SUITS = {Suit.PIQUE: 0, Suit.COEUR: 1, Suit.CARREAU: 2, Suit.TREFLE: 3}
_RANKS = (Rank.SEPT, Rank.HUIT, Rank.NEUF, Rank.DIX,
          Rank.VALET, Rank.DAME, Rank.ROI, Rank.AS)
_RANK_INDEX = {rank: index for index, rank in enumerate(_RANKS)}

# carte = couleur * 8 + rang, comme dans dd.c.
_BY_CODE = {
    suit_index * 8 + rank_index: Card(rank, suit)
    for suit, suit_index in _SUITS.items()
    for rank, rank_index in _RANK_INDEX.items()
}

_LOAD_LOCK = threading.Lock()
_CALL_LOCK = threading.Lock()
_LIB = None
_LIB_FAILED = False


class LibraryError(RuntimeError):
    """La bibliothèque partagée est absente ou a refusé la position."""


def lib_path() -> Path:
    env = os.environ.get("BELOTE_DDLIB") or os.environ.get("COINCHE_DDLIB")
    if env:
        return Path(env)
    if sys.platform == "win32":
        name = "libcoinche_dd.dll"
    elif sys.platform == "darwin":
        name = "libcoinche_dd.dylib"
    else:
        name = "libcoinche_dd.so"
    return SOLVER_DIR / name


def card_code(card: Card) -> int:
    return _SUITS[card.suit] * 8 + _RANK_INDEX[card.rank]


def trump_index(atout: Suit | ContractMode) -> int:
    if atout is ContractMode.SANS_ATOUT:
        return 4
    if atout is ContractMode.TOUT_ATOUT:
        return 5
    return _SUITS[atout]


def _load_library():
    global _LIB, _LIB_FAILED
    if _LIB is not None:
        return _LIB
    if _LIB_FAILED:
        raise LibraryError(f"Bibliothèque double-dummy introuvable : {lib_path()}")
    with _LOAD_LOCK:
        if _LIB is not None:
            return _LIB
        path = lib_path()
        try:
            lib = ctypes.CDLL(str(path))
        except OSError as exc:
            _LIB_FAILED = True
            raise LibraryError(f"Impossible de charger {path} : {exc}") from exc
        pointer = ctypes.POINTER
        lib.dd_card_values_batch.argtypes = [
            ctypes.c_int,
            pointer(ctypes.c_uint32),
            pointer(ctypes.c_int),
            pointer(ctypes.c_int),
            pointer(ctypes.c_int),
            pointer(ctypes.c_int),
            ctypes.c_int,
            pointer(ctypes.c_int),
        ]
        lib.dd_card_values_batch_mode.argtypes = [
            ctypes.c_int,
            pointer(ctypes.c_uint32),
            pointer(ctypes.c_int),
            pointer(ctypes.c_int),
            pointer(ctypes.c_int),
            pointer(ctypes.c_int),
            ctypes.c_int,
            ctypes.c_int,
            pointer(ctypes.c_int),
        ]
        lib.dd_card_values_batch_mode.restype = ctypes.c_int
        _LIB = lib
        return lib


def is_available() -> bool:
    try:
        _load_library()
        return True
    except LibraryError:
        return False


def _hand_mask(cards) -> int:
    mask = 0
    for card in cards:
        mask |= 1 << card_code(card)
    return mask


def card_values(hands, atout, plays=(), leader: int = 0,
                tricks_only: bool = False) -> dict[Card, int]:
    """Valeurs double-dummy des cartes légales du joueur au trait.

    ``hands`` : dictionnaire siège -> cartes restantes (le pli en cours n'y
    figure déjà plus). ``plays`` : cartes du pli en cours, dans l'ordre de jeu
    depuis ``leader``. Retourne uniquement les cartes légales du joueur au
    trait, avec les points restants de son équipe. Avec ``tricks_only``, la
    valeur compte les plis (mode capot) au lieu des points de cartes.
    """
    plays = list(plays)
    if len(plays) > 4:
        raise ValueError("Un pli compte au plus quatre cartes.")
    masks = [0, 0, 0, 0]
    for seat in range(4):
        masks[seat] = _hand_mask(hands.get(seat, ()))
    used = masks[0] | masks[1] | masks[2] | masks[3]
    for _seat, card in plays:
        if used & (1 << card_code(card)):
            raise ValueError("Une carte du pli figure encore dans une main.")
    trick = [card_code(card) for _seat, card in plays]
    trick.extend([0] * (4 - len(trick)))

    lib = _load_library()
    hands_buf = (ctypes.c_uint32 * 4)(*masks)
    trump_buf = (ctypes.c_int * 1)(trump_index(atout))
    trick_buf = (ctypes.c_int * 4)(*trick)
    tn_buf = (ctypes.c_int * 1)(len(plays))
    leader_buf = (ctypes.c_int * 1)(leader)
    out_buf = (ctypes.c_int * 32)()
    pointer = ctypes.POINTER
    with _CALL_LOCK:
        ok = lib.dd_card_values_batch_mode(
            1,
            ctypes.cast(hands_buf, pointer(ctypes.c_uint32)),
            ctypes.cast(trump_buf, pointer(ctypes.c_int)),
            ctypes.cast(trick_buf, pointer(ctypes.c_int)),
            ctypes.cast(tn_buf, pointer(ctypes.c_int)),
            ctypes.cast(leader_buf, pointer(ctypes.c_int)),
            0,
            1 if tricks_only else 0,
            ctypes.cast(out_buf, pointer(ctypes.c_int)),
        )
    if ok != 1:
        raise LibraryError("Position refusée par le solveur double-dummy.")
    return {
        _BY_CODE[code]: out_buf[code]
        for code in range(32)
        if out_buf[code] >= 0
    }


def best_cards(hands, atout, plays=(), leader: int = 0,
               legal_cards=None, tricks_only: bool = False) -> list[Card]:
    """Toutes les cartes légales de valeur double-dummy maximale."""
    values = card_values(hands, atout, plays, leader, tricks_only=tricks_only)
    if legal_cards is None:
        candidates = list(values)
    else:
        candidates = [card for card in legal_cards if card in values]
    if not candidates:
        raise LibraryError("Aucune carte légale évaluée par le solveur.")
    best = max(values[card] for card in candidates)
    return [card for card in candidates if values[card] == best]
