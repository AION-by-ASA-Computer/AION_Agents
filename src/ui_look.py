"""Colours and symbols of the cards users see (agents, projects, automations).

Role: the closed lists behind ``user_profiles.color`` / ``symbol``,
``projects.color`` and ``scheduled_jobs.color`` (migration ``l0o1o2k066``).
Only ids are stored, never CSS or SVG: chat-ui owns how each one is drawn
(``chat-ui/lib/look.ts`` mirrors these lists, and AION Desktop uses the same
ids). ``NULL`` means "never chosen": the UI derives a stable colour itself.

Used by ``src/access/private_profiles.py``, ``src/projects/service.py`` and
``src/runtime/cron_db.py``.
"""

from __future__ import annotations

from typing import Optional

COLORS = (
    "red",
    "orange",
    "ochre",
    "green",
    "teal",
    "blue",
    "violet",
    "plum",
    "graphite",
)

# "sparkles" is reserved in the UI to agents shipped by AION, but valid here.
SYMBOLS = (
    "sparkles",
    "bot",
    "calculator",
    "mail",
    "languages",
    "graduation-cap",
    "users",
    "file-text",
    "lightbulb",
    "chart-column",
    "calendar",
    "scale",
    "pen-line",
    "book-open",
    "briefcase",
    "house",
    "heart-pulse",
    "shopping-cart",
    "megaphone",
    "plane",
    "leaf",
    "camera",
    "music",
    "wrench",
    "code",
)


def _clean(value: Optional[str], known: tuple, what: str) -> Optional[str]:
    text = (value or "").strip()
    if not text:
        return None
    if text not in known:
        raise ValueError(f"invalid {what}")
    return text


def clean_color(value: Optional[str]) -> Optional[str]:
    """Colour id, ``None`` when empty; ``ValueError`` for anything unknown."""
    return _clean(value, COLORS, "color")


def clean_symbol(value: Optional[str]) -> Optional[str]:
    """Symbol id, ``None`` when empty; ``ValueError`` for anything unknown."""
    return _clean(value, SYMBOLS, "symbol")
