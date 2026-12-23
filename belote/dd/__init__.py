"""Solveur double-dummy (C) utilisé par le mode entraînement."""

from .solver import (
    LibraryError,
    best_cards,
    card_code,
    card_values,
    is_available,
    lib_path,
    trump_index,
)

__all__ = [
    "LibraryError",
    "best_cards",
    "card_code",
    "card_values",
    "is_available",
    "lib_path",
    "trump_index",
]
