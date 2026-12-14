"""On-disk layout of agent profiles: one folder per agent.

An agent (the thing users pick in the chat) is a profile (its YAML: name,
instructions, skills, MCP servers…) plus, optionally, knowledge documents the
admin uploads. Everything that belongs to one agent lives in its own folder::

    config/profiles/<slug>/
        <slug>.yaml            # the profile (system prompt, skills, MCP…)
        docs/<stored_name>     # original documents uploaded by the admin
        derived/docs/<doc>/    # extracted text (pages/pNNNN.txt + manifest.json)
        SOUL.md                # optional, see src/memory/memory_files.py

The git-tracked templates in ``config_std/profiles/`` stay flat
(``<slug>.yaml``); ``scripts/sync_config.py`` writes them into the folder
layout. Older installations have flat files in ``config/profiles/``:
``migrate_flat_profiles`` moves them into their folder (called by the sync at
boot and by ``ProfileManager`` at startup). Readers still accept a flat file,
so test fixtures and custom ``AION_PROFILES_*_DIR`` overlays keep working; the
folder copy wins when both exist.

Used by ``src/agent_profile.py`` (loader / writer), ``scripts/sync_config.py``,
``src/runtime/profile_sync_state.py`` and ``src/agent_documents.py`` (documents).
"""

from __future__ import annotations

import logging
import os
import re
import shutil
from pathlib import Path
from typing import Iterator, Optional, Tuple

logger = logging.getLogger("aion.profile_layout")

# Same rule as the profile loader: canonical slugs only (also blocks traversal).
SLUG_RE = re.compile(r"^[a-z0-9_]+$")

YAML_SUFFIX = ".yaml"
DOCS_SUBDIR = "docs"
DERIVED_SUBDIR = "derived"


def is_valid_slug(slug: str) -> bool:
    """True when ``slug`` can name a profile file / folder (``[a-z0-9_]+``)."""
    return isinstance(slug, str) and bool(SLUG_RE.match(slug))


def _contained(base: Path, *parts: str) -> Path:
    """``base/<parts>`` after checking the real path stays strictly inside ``base``.

    Defence in depth against path traversal (CodeQL ``py/path-injection``):
    callers already validate the slug, this re-checks the resolved path.
    """
    root = os.path.realpath(base)
    candidate = os.path.realpath(os.path.join(root, *parts))
    if not candidate.startswith(root + os.sep):
        raise ValueError(f"path escapes {base}: {'/'.join(parts)!r}")
    return Path(candidate)


def agent_folder(profiles_dir: Path, slug: str) -> Path:
    """Folder of one agent (``<profiles_dir>/<slug>``), validated and contained."""
    if not is_valid_slug(slug):
        raise ValueError(f"invalid profile slug: {slug!r}")
    return _contained(profiles_dir, slug)


def nested_yaml_path(profiles_dir: Path, slug: str) -> Path:
    """Canonical YAML path: ``<profiles_dir>/<slug>/<slug>.yaml``."""
    if not is_valid_slug(slug):
        raise ValueError(f"invalid profile slug: {slug!r}")
    return _contained(profiles_dir, slug, f"{slug}{YAML_SUFFIX}")


def flat_yaml_path(profiles_dir: Path, slug: str) -> Path:
    """Legacy YAML path: ``<profiles_dir>/<slug>.yaml``."""
    if not is_valid_slug(slug):
        raise ValueError(f"invalid profile slug: {slug!r}")
    return _contained(profiles_dir, f"{slug}{YAML_SUFFIX}")


def existing_yaml_path(profiles_dir: Path, slug: str) -> Optional[Path]:
    """The YAML that backs ``slug`` in ``profiles_dir`` (folder first), or None."""
    for path in (
        nested_yaml_path(profiles_dir, slug),
        flat_yaml_path(profiles_dir, slug),
    ):
        if path.is_file():
            return path
    return None


def iter_profile_files(profiles_dir: Path) -> Iterator[Tuple[str, Path]]:
    """``(slug, yaml_path)`` for every profile of ``profiles_dir``, sorted by slug.

    A folder ``<slug>/`` counts only when it holds ``<slug>.yaml`` (a folder
    with documents but no YAML is not a profile). When both layouts exist for
    the same slug the folder copy wins. Names are not filtered here: the
    caller applies its own rules (invalid characters, ``_old`` / `` copy``).
    """
    if not profiles_dir.is_dir():
        return
    found: dict[str, Path] = {}
    for entry in profiles_dir.iterdir():
        if entry.is_file() and entry.suffix == YAML_SUFFIX:
            found.setdefault(entry.stem, entry)
        elif entry.is_dir():
            nested = entry / f"{entry.name}{YAML_SUFFIX}"
            if nested.is_file():
                found[entry.name] = nested  # folder wins over flat
    for slug in sorted(found):
        yield slug, found[slug]


def is_nested(path: Path) -> bool:
    """True when ``path`` is ``<slug>/<slug>.yaml`` (folder layout)."""
    return path.parent.name == path.stem


def migrate_one(profiles_dir: Path, slug: str) -> Optional[Path]:
    """Move a flat ``<slug>.yaml`` into ``<slug>/<slug>.yaml``.

    Returns the nested path when a move (or a duplicate clean-up) happened,
    None when there was nothing to migrate. If the folder copy already exists:
    an identical flat file is removed, a different one is left in place with a
    warning (the folder copy is the one loaded) so no admin edit is lost.
    """
    flat = flat_yaml_path(profiles_dir, slug)
    if not flat.is_file():
        return None
    nested = nested_yaml_path(profiles_dir, slug)
    if nested.is_file():
        if flat.read_bytes() == nested.read_bytes():
            flat.unlink()
            return nested
        logger.warning(
            "profile %s: both %s and %s exist and differ; the folder copy is used",
            slug,
            flat,
            nested,
        )
        return None
    nested.parent.mkdir(parents=True, exist_ok=True)
    # shutil.move keeps the mtime: profile_sync_state compares hashes, not dates.
    shutil.move(str(flat), str(nested))
    logger.info("profile %s: moved %s -> %s", slug, flat.name, nested)
    return nested


def migrate_flat_profiles(profiles_dir: Path) -> int:
    """Move every flat ``<slug>.yaml`` of ``profiles_dir`` into its folder.

    Idempotent; files whose name is not a canonical slug are left alone (the
    loader skips them anyway). Returns the number of files migrated.
    """
    if not profiles_dir.is_dir():
        return 0
    moved = 0
    for entry in sorted(profiles_dir.glob(f"*{YAML_SUFFIX}")):
        if not entry.is_file() or not is_valid_slug(entry.stem):
            continue
        try:
            if migrate_one(profiles_dir, entry.stem):
                moved += 1
        except OSError as exc:
            logger.warning("profile %s: migration failed: %s", entry.stem, exc)
    return moved


def remove_empty_folder(folder: Path) -> None:
    """Remove ``folder`` and its empty sub-folders, never anything with files.

    Used after a profile YAML is deleted: a folder that still holds documents
    is kept (the documents service deletes those explicitly).
    """
    if not folder.is_dir():
        return
    for path in sorted(folder.rglob("*"), key=lambda p: len(p.parts), reverse=True):
        if path.is_dir():
            try:
                path.rmdir()
            except OSError:
                pass
    try:
        folder.rmdir()
    except OSError:
        pass
