"""Registry of installed plugins (``data/agent_plugins/installed.json``).

One record per plugin::

    {
      "rev": "3f2a...",            folder of the active revision
      "sha256", "version", "installed_at", "updated_at", "installed_by",
      "origin": {"kind": "market"|"github"|"upload"|"mcp", "marketplace", "name",
                 "repo", "commit", "path"},
      "meta": {display_name, description, description_i18n, category, author,
               homepage, service_by, docs, tags},
      "settings": {"mode": "per_user"|"org_shared", "values": {field: value}},
      "auth": {server name: "oauth2"|"none"},
      "parent": "own-sales"       only when installed from inside that plugin
    }

``settings.values`` holds only non-secret values set by the admin; secrets live
in the encrypted credential store. The file is read by the backend and by MCP
worker processes (the skills hub), hence the reload on change.
"""

from __future__ import annotations

import json
import logging
import os
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import paths
from .errors import PluginError
from .manifest import FoundSkill, LoadedPlugin, load_plugin

logger = logging.getLogger("aion.plugins.store")

_lock = threading.Lock()
# (path, mtime_ns, size) -> records.
_records_cache: Tuple[Optional[tuple], Dict[str, Dict[str, Any]]] = (None, {})
_loaded_cache: Dict[str, LoadedPlugin] = {}

# Separator between plugin and skill in a skill slug. Skill names are
# kebab-case, so it can never appear inside one of the two parts.
SKILL_SEP = "__"


def records() -> Dict[str, Dict[str, Any]]:
    """Installed plugins by id. Treat as read-only: change it with ``save``."""
    global _records_cache
    file = paths.installed_file()
    try:
        st = file.stat()
    except OSError:
        return {}
    stamp = (str(file), st.st_mtime_ns, st.st_size)
    if _records_cache[0] == stamp:
        return _records_cache[1]
    try:
        data = json.loads(file.read_text(encoding="utf-8"))
        plugins = data.get("plugins") if isinstance(data, dict) else None
    except (OSError, ValueError) as exc:
        logger.error("installed.json unreadable: %s", exc)
        return {}
    out = {
        k: v
        for k, v in (plugins or {}).items()
        if paths.is_valid_id(k) and isinstance(v, dict) and v.get("rev")
    }
    _records_cache = (stamp, out)
    return out


def record(plugin_id: str) -> Dict[str, Any]:
    """Record of an installed plugin; ``plugin_not_found`` otherwise."""
    found = records().get(plugin_id)
    if found is None:
        raise PluginError("plugin_not_found", f"plugin {plugin_id!r} is not installed")
    return found


def save(plugin_id: str, value: Optional[Dict[str, Any]]) -> None:
    """Create, replace or (``None``) delete a record."""
    global _records_cache
    with _lock:
        current = dict(records())
        if value is None:
            current.pop(plugin_id, None)
        else:
            current[plugin_id] = value
        paths.write_json(paths.installed_file(), {"plugins": current})
        _records_cache = (None, {})


def root(plugin_id: str) -> Path:
    """Folder of the active revision."""
    return paths.installed_dir(plugin_id) / str(record(plugin_id)["rev"])


def loaded(plugin_id: str) -> LoadedPlugin:
    """Content of an installed plugin (cached per revision and change)."""
    folder = root(plugin_id)
    # ``updated_at`` changes when a skill is edited in place.
    key = f"{folder}@{record(plugin_id).get('updated_at')}"
    if key not in _loaded_cache:
        _loaded_cache[key] = load_plugin(folder)
    return _loaded_cache[key]


def loaded_or_none(plugin_id: str) -> Optional[LoadedPlugin]:
    """``loaded`` for listings: a damaged folder is logged, not raised."""
    try:
        return loaded(plugin_id)
    except (PluginError, OSError) as exc:
        logger.error("plugin %s cannot be read: %s", plugin_id, exc)
        return None


def skill_slug(plugin_id: str, skill_name: str) -> str:
    """Name of a plugin skill in ``skill_registry`` and in the agents."""
    return f"{plugin_id}{SKILL_SEP}{skill_name}"


def find_skill(slug: str) -> Optional[Tuple[str, FoundSkill]]:
    """``(plugin id, skill)`` of a skill slug, ``None`` if not from a plugin."""
    plugin_id, sep, name = (slug or "").partition(SKILL_SEP)
    if not sep or plugin_id not in records():
        return None
    content = loaded_or_none(plugin_id)
    for s in content.skills if content else []:
        if s.name == name:
            return plugin_id, s
    return None


def editable_skill(slug: str) -> bool:
    """True for a skill the organisation may change: one it imported itself. Those
    of a marketplace come back at every update, so a change would be lost."""
    found = find_skill(slug)
    return bool(found) and not (record(found[0]).get("origin") or {}).get("marketplace")


def write_skill(slug: str, text: str) -> None:
    """Replace the text of an imported skill (``editable_skill``).

    The record is touched, so that the other processes read the plugin again."""
    plugin_id, skill = find_skill(slug)  # type: ignore[misc]
    file = root(plugin_id) / skill.file
    tmp = file.with_name(f".{file.name}.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, file)
    now = datetime.now(timezone.utc).isoformat()
    save(plugin_id, {**record(plugin_id), "updated_at": now})


def skill_files() -> List[Tuple[str, FoundSkill, Path]]:
    """``(slug, skill, file)`` of every installed skill, for ``skill_registry``."""
    out: List[Tuple[str, FoundSkill, Path]] = []
    for plugin_id in records():
        content = loaded_or_none(plugin_id)
        for s in content.skills if content else []:
            out.append((skill_slug(plugin_id, s.name), s, root(plugin_id) / s.file))
    return out


def registry_mtime() -> float:
    """Changes at every install/update/removal (staleness check of skills)."""
    try:
        return paths.installed_file().stat().st_mtime
    except OSError:
        return 0.0
