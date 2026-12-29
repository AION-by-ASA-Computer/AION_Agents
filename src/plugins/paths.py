"""Folders and identifiers of installed plugins.

Layout, under the persistent data directory (never ``data/plugins``, which
belongs to the Python extensions of ``src/runtime/plugin_loader.py``)::

    data/agent_plugins/
        installed.json            registry of installed plugins (store.py)
        marketplaces.json         marketplaces added by the admin
        installed/<id>/<rev>/     plugin files; one folder per revision, so an
                                  update never rewrites files a running server uses
        data/<id>/<user>/         ``${CLAUDE_PLUGIN_DATA}``, survives updates
        staging/<uuid>/           downloads waiting for the admin's confirmation
        markets/<id>.json         cached catalogs
        icons/                    cached icons
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any, Optional

from .errors import PluginError

# Plugin and marketplace ids, skill names: kebab-case, as the Claude format says.
_ID_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
MAX_ID = 64

_STAGING_RE = re.compile(r"^[0-9a-f]{32}$")


def plugins_root() -> Path:
    """``data/agent_plugins`` (created by the writers). Patched by tests."""
    from src.session_workspace import data_root

    return data_root() / "agent_plugins"


def is_valid_id(value: str) -> bool:
    """True for a kebab-case id of at most 64 characters (safe folder name)."""
    return len(value or "") <= MAX_ID and bool(_ID_RE.match(value or ""))


def slugify(name: str) -> Optional[str]:
    """``"My Tools!"`` -> ``my-tools``; ``None`` when nothing usable is left."""
    out = re.sub(r"[^a-z0-9]+", "-", (name or "").strip().lower()).strip("-")
    out = out[:MAX_ID].strip("-")
    return out if is_valid_id(out) else None


def _checked(plugin_id: str) -> str:
    if not is_valid_id(plugin_id):
        raise PluginError("plugin_not_found", f"invalid plugin id {plugin_id!r}")
    return plugin_id


def installed_file() -> Path:
    return plugins_root() / "installed.json"


def installed_dir(plugin_id: str) -> Path:
    """Parent of every revision of a plugin."""
    return plugins_root() / "installed" / _checked(plugin_id)


def plugin_data_dir(plugin_id: str) -> Path:
    """Folder for files the plugin's servers write (one subfolder per user)."""
    return plugins_root() / "data" / _checked(plugin_id)


def staging_root() -> Path:
    return plugins_root() / "staging"


def staging_dir(staging_id: str) -> Path:
    """Folder of one pending import; the id comes from the browser, so it is
    checked to be one of ours."""
    if not _STAGING_RE.match(staging_id or ""):
        raise PluginError("plugin_not_found", "this import is no longer available")
    return staging_root() / staging_id


def is_within(root: Path, path: Path) -> bool:
    """True if ``path`` (links resolved) is ``root`` or below it."""
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


def write_json(path: Path, value: Any) -> None:
    """Atomic JSON write: readers (MCP worker processes too) never see half a file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(value, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
