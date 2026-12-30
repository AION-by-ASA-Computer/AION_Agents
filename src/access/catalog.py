"""Catalogue of the resources an admin can put in an access rule (Phase 2).

For each editable resource type it lists the ids that exist right now, with a
display name and a description:

- ``profile``: agent profiles (``profile_manager``),
- ``skill``: the skills of the registry that are not drafts
  (``skill_registry``): the same list as the admin-ui Skills page
  (``GET /admin/skills?status=verified``),
- ``plugin``: MCP servers and skills together (``src/plugins/catalog.py``),
  what admins write rules on; ``skill`` and ``mcp_server`` rules are older,
- ``mcp_server``: servers of the merged MCP registry (``mcp_manager``),
- ``native_tool_group``: bundles of the native tool registry,
- ``admin_section``: admin panel permissions (``profiles``, ``accounts``…),
- ``chat_feature``: chat-ui functions (``private_profiles``, ``schedules``…).

Names of the last two come from the admin-ui translations.

Used by ``src/api/admin_groups.py`` to validate rules (so a typo cannot lock
users out or grant nothing by accident) and to feed the rule editors of the
admin-ui (``GET /admin/access/catalog``).
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List

logger = logging.getLogger("aion.access.catalog")


def _profiles() -> List[Dict[str, str]]:
    from src.agent_profile import profile_manager

    return [
        {
            "id": str(p.get("slug")),
            "name": str(p.get("name") or p.get("slug")),
            "description": str(p.get("description") or ""),
        }
        for p in profile_manager.list_profiles()
        if p.get("slug")
    ]


def _datasets_sync_sqlite() -> List[Dict[str, str]]:
    """Fallback SQLite reader for sync callers (tests / legacy helpers)."""
    import os
    import sqlite3

    url = (os.getenv("AION_DB_URL") or "sqlite+aiosqlite:///data/aion.db").strip()
    if "sqlite" not in url:
        return []
    path = url.split("///", 1)[-1]
    tenant = (os.getenv("AION_DEFAULT_TENANT_ID") or "default").strip() or "default"
    try:
        conn = sqlite3.connect(path)
        try:
            rows = conn.execute(
                "SELECT id, name, COALESCE(description, '') FROM datasets "
                "WHERE tenant_id = ? AND kind = 'library' AND deleted_at IS NULL "
                "ORDER BY name COLLATE NOCASE LIMIT 1000",
                (tenant,),
            ).fetchall()
        finally:
            conn.close()
    except Exception:  # noqa: BLE001 - table may not exist before migration
        return []
    return [
        {"id": str(r[0]), "name": str(r[1]), "description": str(r[2])} for r in rows
    ]


def _datasets() -> List[Dict[str, str]]:
    """Sync fallback (SQLite only); async callers use ``resource_catalog_async``."""
    return _datasets_sync_sqlite()


async def _datasets_async() -> List[Dict[str, str]]:
    """Library datasets of the tenant through the unified DB engine (any backend)."""
    import os

    from sqlalchemy import select

    from src.data.engine import get_async_session_maker
    from src.data.models import Dataset

    tenant = (os.getenv("AION_DEFAULT_TENANT_ID") or "default").strip() or "default"
    try:
        async with get_async_session_maker()() as session:
            rows = (
                (
                    await session.execute(
                        select(Dataset)
                        .where(
                            Dataset.tenant_id == tenant,
                            Dataset.kind == "library",
                            Dataset.deleted_at.is_(None),
                        )
                        .order_by(Dataset.name)
                        .limit(1000)
                    )
                )
                .scalars()
                .all()
            )
    except Exception:  # noqa: BLE001 - table may not exist before migration
        return []
    return [
        {"id": str(d.id), "name": str(d.name), "description": str(d.description or "")}
        for d in rows
    ]


def _skills() -> List[Dict[str, str]]:
    from src.skill_registry import skill_registry

    skill_registry.reload_if_stale()
    out: List[Dict[str, str]] = []
    for name in skill_registry.get_all_names():
        meta = skill_registry.get_meta(name) or {}
        # Drafts waiting for approval (data/skills/generated) are
        # not real skills until an admin promotes them: never offer them in
        # rules or private profiles.
        if meta.get("status") == "draft":
            continue
        out.append(
            {
                "id": name,
                "name": name,
                "description": str(meta.get("description") or ""),
            }
        )
    return out


def _mcp_servers() -> List[Dict[str, str]]:
    from src.mcp_manager import mcp_manager

    mcp_manager.load_registry()
    return [
        {
            "id": slug,
            "name": str((cfg or {}).get("display_name") or slug),
            "description": str((cfg or {}).get("description") or ""),
        }
        for slug, cfg in mcp_manager._registry.items()
    ]


def _plugins() -> List[Dict[str, Any]]:
    """Every plugin, with its parts and the translations of shipped ones."""
    from src.plugins.catalog import plugin_catalog

    return [p.to_dict() for p in plugin_catalog()]


def _native_tool_groups() -> List[Dict[str, str]]:
    from src.runtime.native_tools.registry_io import (
        load_merged_native_tool_registry,
    )

    bundles = (load_merged_native_tool_registry() or {}).get("bundles") or {}
    return [
        {
            "id": gid,
            "name": gid,
            "description": str((b or {}).get("description") or ""),
        }
        for gid, b in bundles.items()
    ]


def _admin_sections() -> List[Dict[str, str]]:
    """Ids of the admin panel permissions (names from i18n)."""
    from src.access.admin_areas import grant_ids

    return [{"id": g, "name": g, "description": ""} for g in grant_ids()]


def _chat_features() -> List[Dict[str, str]]:
    """Ids of the chat-ui functions (names from i18n)."""
    from src.access.policy import CHAT_FEATURES

    return [{"id": f, "name": f, "description": ""} for f in CHAT_FEATURES]


_LOADERS = {
    "profile": _profiles,
    "dataset": _datasets,
    "plugin": _plugins,
    "skill": _skills,
    "mcp_server": _mcp_servers,
    "native_tool_group": _native_tool_groups,
    "admin_section": _admin_sections,
    "chat_feature": _chat_features,
}

# Types whose order is meaningful (rows of the "Autorizzazioni" tab): not
# re-sorted by name.
_KEEP_ORDER = frozenset({"admin_section", "chat_feature"})


def resource_catalog(resource_type: str) -> List[Dict[str, Any]]:
    """``[{id, name, description}]`` sorted by name; ``[]`` for unknown types.

    A failing source (broken registry file) yields an empty list and a
    warning instead of breaking the whole admin page.
    """
    loader = _LOADERS.get(resource_type)
    if loader is None:
        return []
    try:
        items = loader()
    except Exception:
        logger.warning("catalog for %s unavailable", resource_type, exc_info=True)
        return []
    if resource_type in _KEEP_ORDER:
        return items
    return sorted(items, key=lambda x: (x["name"].lower(), x["id"]))


def resource_ids(resource_type: str) -> List[str]:
    """Just the ids of ``resource_catalog(resource_type)`` (sync/SQLite)."""
    return [x["id"] for x in resource_catalog(resource_type)]


async def resource_catalog_async(resource_type: str) -> List[Dict[str, str]]:
    """Async catalogue loader; uses the unified DB for datasets (Postgres too)."""
    if resource_type != "dataset":
        return resource_catalog(resource_type)
    try:
        items = await _datasets_async()
    except Exception:
        logger.warning("catalog for dataset unavailable", exc_info=True)
        return []
    return sorted(items, key=lambda x: (x["name"].lower(), x["id"]))


async def resource_ids_async(resource_type: str) -> List[str]:
    return [x["id"] for x in await resource_catalog_async(resource_type)]
