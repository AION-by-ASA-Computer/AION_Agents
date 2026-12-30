"""Instructions Mnemos gives to the model for its own work.

Two texts of the plugin AION Mnemos (``config_std/plugins/mnemos/prompts``): which
notes to extract after a turn and how to compress notes into a digest. They are not
skills: no agent chooses or reads them, so they are neither in the skill registry
nor among the parts of the plugin. They always come from the image, because the
code depends on the JSON they ask for.

Used by ``src/memory/ltm_orchestrator.py`` and ``compress.py``.
"""

from __future__ import annotations

import logging
from functools import lru_cache
from pathlib import Path

logger = logging.getLogger("aion.memory.mnemos.prompts")

PROMPTS_DIR = (
    Path(__file__).resolve().parents[3]
    / "config_std"
    / "plugins"
    / "mnemos"
    / "prompts"
)


@lru_cache(maxsize=None)
def prompt_text(name: str) -> str:
    """Text of ``<name>.md``; empty (and logged) when the file is missing, so a
    broken image costs the memory of a turn, never the turn."""
    try:
        return (PROMPTS_DIR / f"{name}.md").read_text(encoding="utf-8").strip()
    except OSError as exc:
        logger.error("Mnemos prompt %s unreadable: %s", name, exc)
        return ""
