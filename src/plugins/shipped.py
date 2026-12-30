"""Plugins shipped with AION (``config_std/plugins/<id>/``), in Claude's format.

::

    config_std/plugins/<id>/
        .claude-plugin/plugin.json   name, version, description
        .mcp.json                    its MCP servers
        skills/<name>/SKILL.md       its skills
        servers/<folder>/            code of its servers, copied to
                                     ``mcp_servers/`` by scripts/sync_mcp_servers.py
        aion.json                    what the Claude format has no place for

``aion.json``: ``name`` / ``description`` as ``{it, en}``, ``order``,
``native_tool_groups``, ``always_on`` (servers that run in the backend and give
their tools to every agent), ``connectors`` (rows of the connector catalogue whose servers belong to
the plugin, under any name: installed by ``src/mcp_preinstalled.py``, configured in
their own dialog), ``older_skills`` / ``older_mcp_servers`` (no longer shipped, but part of
this plugin where an installation still has them).

``delegation`` is in the folder of ``aion`` but not among its skills: AION attaches
it by itself to the agents that have sub-agents (``SYSTEM_SKILLS``).

The folder is read-only and changes only with the image. Its name is the plugin
id access rules store: never change or reuse one. The registry entries that
start the servers are still those of ``config_std/mcp_registry.yaml``, because
installations keep their own copy; a test keeps the two in step.
"""

from __future__ import annotations

import json
import logging
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, FrozenSet, List

from src.runtime.profile_schema import is_system_skill

logger = logging.getLogger("aion.plugins.shipped")

SHIPPED_DIR = Path(__file__).resolve().parents[2] / "config_std" / "plugins"


def _json(path: Path) -> Dict[str, Any]:
    """Object in ``path``; ``{}`` when missing or broken (logged)."""
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        logger.error("%s unreadable: %s", path, exc)
        return {}
    return data if isinstance(data, dict) else {}


def shipped_ids(root: Path = SHIPPED_DIR) -> FrozenSet[str]:
    """Ids of the shipped plugins: the names of their folders."""
    if not root.is_dir():
        return frozenset()
    return frozenset(p.name for p in root.iterdir() if (p / "aion.json").is_file())


@lru_cache(maxsize=1)
def shipped_plugins() -> Dict[str, Dict[str, Any]]:
    """Content of every shipped plugin by id, in the order they are shown.

    Values: ``name``, ``description``, ``version``, ``skills``, ``mcp_servers``,
    ``native_tool_groups``, ``always_on``, ``connectors``.
    """
    found: List[tuple] = []
    for pid in shipped_ids():
        root = SHIPPED_DIR / pid
        extra = _json(root / "aion.json")
        skills = sorted(p.parent.name for p in root.glob("skills/*/SKILL.md"))
        found.append(
            (
                int(extra.get("order") or 0),
                pid,
                {
                    "name": extra.get("name") or {},
                    "description": extra.get("description") or {},
                    "version": str(
                        _json(root / ".claude-plugin/plugin.json").get("version") or ""
                    ),
                    "skills": [
                        s
                        for s in (*skills, *(extra.get("older_skills") or []))
                        if not is_system_skill(s)
                    ],
                    "mcp_servers": [
                        *(_json(root / ".mcp.json").get("mcpServers") or {}),
                        *(extra.get("older_mcp_servers") or []),
                    ],
                    "native_tool_groups": list(extra.get("native_tool_groups") or []),
                    "always_on": list(extra.get("always_on") or []),
                    "connectors": list(extra.get("connectors") or []),
                },
            )
        )
    return {pid: data for _, pid, data in sorted(found, key=lambda x: x[:2])}


def server_folders(root: Path = SHIPPED_DIR) -> Dict[str, Path]:
    """Code of the shipped servers: ``{folder in mcp_servers/: source}``."""
    return {p.name: p for p in sorted(root.glob("*/servers/*")) if p.is_dir()}
