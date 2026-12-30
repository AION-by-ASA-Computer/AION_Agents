"""Restoring plugins over an installation where their parts changed place.

A restore merges folders: a file replaces the one at the same path and everything
else stays. That is not enough for ``config/plugins``, because a skill or a server is
known by its **name**, wherever it is: moved to another plugin (or from the older
``config/skills`` into one) after the backup, it would be there twice after the
restore, and the copy in use could be the one the restore was meant to undo.

So, before the files are copied, the parts the backup has **in another place** are
moved to ``data/retired/<time>/restore/``. Plugins and skills the backup knows
nothing about stay, like any other file created later.

Called by ``restore.py`` for both kinds of backup.
"""

from __future__ import annotations

import json
import shutil
import time
from pathlib import Path
from typing import Dict, List, Set


def _skill_places(config: Path) -> Dict[str, Set[str]]:
    """``{skill: paths}`` in a ``config`` folder; a path is that of the whole package,
    or of the file for a skill made of one file."""
    from src.skill_registry import SkillRegistry

    # Only its reading rules are needed: no shipped skills and no drafts.
    nowhere = str(config / ".none" / "generated")
    reg = SkillRegistry(str(config / "skills"), nowhere, nowhere)
    out: Dict[str, Set[str]] = {}
    for folder in (reg.curated_dir, reg.own_dir):
        for name, skill in reg.read_dir(folder, "curated"):
            file = Path(skill["path"])
            unit = file if file.parent == folder else file.parent
            out.setdefault(name, set()).add(unit.relative_to(config).as_posix())
    return out


def _server_places(config: Path) -> Dict[str, Set[str]]:
    """``{code folder of a server: paths}`` in the plugins of a ``config`` folder."""
    out: Dict[str, Set[str]] = {}
    for item in config.glob("plugins/*/servers/*"):
        out.setdefault(item.name, set()).add(item.relative_to(config).as_posix())
    return out


def _forget_declared(live: Path, saved: Path) -> None:
    """A server the backup gives to one plugin is no longer declared by those created
    later (the others get their ``aion.json`` back from the backup)."""
    from src.plugins import own

    ours = {
        s
        for f in saved.glob("plugins/*/aion.json")
        for s in own.mcp_servers(saved / "plugins", f.parent.name)
    }
    for file in live.glob("plugins/*/aion.json"):
        pid = file.parent.name
        if (saved / "plugins" / pid).exists():
            continue
        declared = own.mcp_servers(live / "plugins", pid)
        kept = [s for s in declared if s not in ours]
        if kept != declared:
            own.save_extra(live / "plugins", pid, mcp_servers=kept)


def _is_empty(plugin: Path) -> bool:
    """True when nothing is left in a plugin but its description."""
    try:
        extra = json.loads((plugin / "aion.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        extra = {}
    return not (
        any(plugin.glob("skills/*"))
        or any(plugin.glob("servers/*"))
        or any(extra.get(k) for k in ("mcp_servers", "linked", "id"))
    )


def set_aside_moved_parts(saved: Path, root: Path) -> List[str]:
    """Move away what ``saved`` (the ``config`` folder of a backup) has elsewhere.

    ``root`` is the installation about to be restored. Returns the moved paths,
    relative to its ``config`` folder, for the summary shown to the operator.
    """
    live = root / "config"
    if not saved.is_dir() or not live.is_dir():
        return []
    aside = root / "data" / "retired" / time.strftime("%Y%m%d-%H%M%S") / "restore"
    moved: List[str] = []

    def move(rel: str) -> None:
        target = aside / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(live / rel), str(target))
        moved.append(rel)

    for places in (_skill_places, _server_places):
        wanted = places(saved)
        for name, paths in places(live).items():
            for rel in sorted(paths - wanted.get(name, paths)):
                # Two names can share a package: it may be gone already.
                if (live / rel).exists():
                    move(rel)
    _forget_declared(live, saved)
    for pid in sorted({r.split("/")[1] for r in moved if r.startswith("plugins/")}):
        if not (saved / "plugins" / pid).exists() and _is_empty(live / "plugins" / pid):
            move(f"plugins/{pid}/.claude-plugin")
            shutil.rmtree(live / "plugins" / pid)
    return moved
