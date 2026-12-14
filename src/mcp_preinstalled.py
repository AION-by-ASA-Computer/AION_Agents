"""Catalog connectors that ship preinstalled (the admin only configures them).

A row of ``config_std/mcp_connector_catalog.yaml`` with ``preinstalled: true``
(today: ``gmail``) is always present in the MCP Hub:

* at startup ``ensure_preinstalled_connectors`` installs it with the regular
  catalog install (``install_mcp_from_catalog``) when no registry entry uses it;
* it cannot be uninstalled (``DELETE /admin/mcp/{name}`` answers 409);
* it stays hidden from users until the admin saves the OAuth client
  (``preinstalled_hidden_until_configured``), so nobody sees a "Connect"
  button that cannot work yet.

Called by ``src/api/main.py`` (lifespan), ``src/api/admin.py`` (delete guard)
and ``src/mcp_integration_sync.py`` (auto-enable guard).
See ``docs/mcp/gmail-setup.md``.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Dict, List, Mapping, Optional

logger = logging.getLogger("aion.mcp.preinstalled")


def preinstalled_connector_ids(
    catalog: Optional[Mapping[str, Any]] = None,
) -> List[str]:
    """Ids of the catalog rows flagged ``preinstalled: true``."""
    if catalog is None:
        from .mcp_connector_catalog import load_mcp_connector_catalog

        catalog = load_mcp_connector_catalog()
    out: List[str] = []
    for row in catalog.get("connectors") or []:
        if isinstance(row, dict) and row.get("preinstalled") is True and row.get("id"):
            out.append(str(row["id"]).strip())
    return out


def preinstalled_connector_for_server(
    server_slug: str, config: Optional[Mapping[str, Any]] = None
) -> Optional[Dict[str, Any]]:
    """Catalog row of ``server_slug`` when that row is preinstalled, else ``None``."""
    from .mcp_connector_catalog import (
        load_mcp_connector_catalog,
        resolve_connector_row_for_mcp_server,
    )

    if config is None:
        from .mcp_manager import mcp_manager

        mcp_manager.load_registry()
        config = mcp_manager._registry.get(server_slug) or {}
    try:
        row = resolve_connector_row_for_mcp_server(
            server_slug, dict(config), load_mcp_connector_catalog()
        )
    except Exception as exc:  # a broken catalog must not block admin actions
        logger.debug("preinstalled lookup failed for %s: %s", server_slug, exc)
        return None
    if row and row.get("preinstalled") is True:
        return row
    return None


def oauth_client_configured(oauth_config_json: Optional[str]) -> bool:
    """True when the admin saved both Client ID and Client secret."""
    try:
        cfg = json.loads(oauth_config_json or "{}")
    except Exception:
        return False
    if not isinstance(cfg, dict):
        return False
    return bool(str(cfg.get("client_id") or "").strip()) and bool(
        str(cfg.get("client_secret") or "").strip()
    )


def preinstalled_hidden_until_configured(
    connector_row: Optional[Mapping[str, Any]], oauth_config_json: Optional[str]
) -> bool:
    """True when a preinstalled OAuth connector still lacks the admin's client.

    Such a server must not be auto-enabled for users: its "Connect" button
    would fail at Google with ``invalid_client``.
    """
    if not connector_row or connector_row.get("preinstalled") is not True:
        return False
    oauth = connector_row.get("oauth") or {}
    if not (isinstance(oauth, dict) and oauth.get("client_credentials_required")):
        return False
    return not oauth_client_configured(oauth_config_json)


def _installed_slug_for_connector(
    connector_id: str, registry: Mapping[str, Any]
) -> Optional[str]:
    """Registry name already bound to ``connector_id`` (any name the admin chose)."""
    want = connector_id.strip().lower()
    for name, cfg in registry.items():
        if not isinstance(cfg, dict):
            continue
        if str(cfg.get("aion_connector_id") or "").strip().lower() == want:
            return str(name)
    return None


async def ensure_preinstalled_connectors() -> List[str]:
    """Install every preinstalled catalog connector that is missing.

    Idempotent: a connector already in the registry (by ``aion_connector_id``)
    is left untouched, so the admin's configuration is never overwritten.
    Newly installed servers start hidden from users. Returns the installed slugs.
    """
    from sqlalchemy import select

    from .data.engine import get_async_session_maker
    from .data.models import McpServerConfig
    from .mcp_catalog_install import install_mcp_from_catalog
    from .mcp_manager import mcp_manager

    installed: List[str] = []
    for connector_id in preinstalled_connector_ids():
        mcp_manager.load_registry()
        if _installed_slug_for_connector(connector_id, mcp_manager._registry):
            continue
        res = await install_mcp_from_catalog(connector_id)
        if not res.get("ok"):
            logger.warning("preinstall %s failed: %s", connector_id, res.get("error"))
            continue
        slug = str(res.get("server_slug") or "")
        installed.append(slug)
        # Hidden until the admin pastes the OAuth client (see module docstring).
        async with get_async_session_maker()() as session:
            row = (
                (
                    await session.execute(
                        select(McpServerConfig).where(
                            McpServerConfig.server_slug == slug
                        )
                    )
                )
                .scalars()
                .first()
            )
            if row and not oauth_client_configured(row.oauth_config_json):
                row.is_enabled_for_users = False
                await session.commit()
        logger.info("Preinstalled MCP connector %s as '%s'", connector_id, slug)
    return installed
