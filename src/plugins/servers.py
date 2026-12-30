"""MCP servers of installed plugins, as entries of AION's own registry.

Each supported server becomes ``plugin_<plugin>_<server>`` in the local MCP
registry, marked by an ``aion_plugin`` block. From there everything is the
existing infrastructure: worker pool, tool discovery, chat-ui Integrations with
per-user credentials and OAuth.

The entry never contains the plugin's ``${...}`` templates: the registry
resolves ``${VAR}`` from the backend environment, so a plugin asking for
``${OPENAI_API_KEY}`` would receive AION's key. ``runtime.py`` expands the
templates at start, only from values given for this plugin.

Credential modes: ``none`` (nothing to fill in), ``per_user`` (each user in
chat-ui, the default) and ``org_shared`` (the admin, once for everybody).
"""

from __future__ import annotations

import asyncio
import logging
import re
from typing import Any, Dict, List, Optional

import httpx

from . import security, store
from .manifest import LoadedPlugin
from .mcp_format import ConfigField, ServerDef, expand, oauth_client_id, references

logger = logging.getLogger("aion.plugins.servers")

MODES = ("per_user", "org_shared")
# ``mcp_server_configs.server_slug`` is 128 long; shorter keeps tool names usable.
_MAX_SLUG = 100


def is_plugin_config(config: Optional[Dict[str, Any]]) -> bool:
    """True when a registry entry belongs to an installed plugin."""
    return isinstance(config, dict) and isinstance(config.get("aion_plugin"), dict)


def server_slug(plugin_id: str, server_name: str) -> str:
    """Registry name of a plugin server (underscores: it is part of tool names)."""
    clean = lambda s: re.sub(r"[^a-z0-9]+", "_", s.lower()).strip("_")  # noqa: E731
    plugin, server = clean(plugin_id), clean(server_name)
    slug = f"plugin_{plugin}" if server in ("", plugin) else f"plugin_{plugin}_{server}"
    return slug[:_MAX_SLUG].strip("_")


def server_slugs(plugin_id: str, content: LoadedPlugin) -> Dict[str, ServerDef]:
    """``slug -> server`` of the servers AION can run (first wins on a clash)."""
    out: Dict[str, ServerDef] = {}
    for s in content.servers:
        if not s.unsupported:
            out.setdefault(server_slug(plugin_id, s.name), s)
    return out


def credential_key(field_key: str) -> str:
    """Key of a field in the credential store, whose keys are upper case."""
    return field_key.upper()


def _plain(text: str) -> str:
    """Text safe inside a registry entry: no ``${...}`` for it to resolve."""
    return text.replace("${", "$ {")


def admin_values(content: LoadedPlugin, record: Dict[str, Any]) -> Dict[str, str]:
    """Defaults of the plugin overlaid with the non-secret values of the admin."""
    out = {f.key: f.default for f in content.fields if f.default not in (None, "")}
    saved = (record.get("settings") or {}).get("values") or {}
    out.update({k: str(v) for k, v in saved.items() if v not in (None, "")})
    return out


def fields_of(content: LoadedPlugin, server: ServerDef) -> List[ConfigField]:
    """Settings one server uses. The OAuth block is left out: its client id is
    the organisation's, never a user's."""
    used = references({k: v for k, v in server.raw.items() if k != "oauth"})
    return [f for f in content.fields if f.key in used]


def open_fields(
    content: LoadedPlugin, record: Dict[str, Any], server: ServerDef
) -> List[ConfigField]:
    """Settings still to be given by the credentials: secrets, and plain values
    the admin did not fill in and a user may choose."""
    given = (record.get("settings") or {}).get("values") or {}
    locked = security.admin_only_keys(content, server)
    return [
        f
        for f in fields_of(content, server)
        if f.key not in locked and (f.sensitive or given.get(f.key) in (None, ""))
    ]


def conflicting_slugs(plugin_id: str, content: LoadedPlugin) -> List[str]:
    """Registry names of this plugin's servers that already mean something else.
    Different ids can give one slug (``a`` + ``b-c``, ``a-b`` + ``c``), and the
    saved credentials belong to the slug."""
    from src.mcp_manager import mcp_manager

    mcp_manager.load_registry()
    out = []
    for slug in server_slugs(plugin_id, content):
        cfg = mcp_manager._registry.get(slug) or mcp_manager._registry_local.get(slug)
        if cfg and not (
            is_plugin_config(cfg) and cfg["aion_plugin"].get("plugin") == plugin_id
        ):
            out.append(slug)
    return out


def _schema(fields: List[ConfigField]) -> List[Dict[str, Any]]:
    """Fields in the format of ``McpServerConfig.credential_schema``."""
    return [
        {
            "key": credential_key(f.key),
            "label": _plain(f.title or f.key),
            "type": "password"
            if f.sensitive
            else "boolean"
            if f.type == "boolean"
            else "text",
            # A default covers an empty answer.
            "required": f.required and f.default in (None, ""),
            "description": _plain(f.description),
            "is_secret": f.sensitive,
        }
        for f in fields
    ]


def credential_mode(
    content: LoadedPlugin, record: Dict[str, Any], server: ServerDef
) -> str:
    """Who gives the credentials of ``server`` (see the module docstring)."""
    if (record.get("auth") or {}).get(server.name) == "oauth2":
        return "per_user"  # a sign-in is personal
    if not open_fields(content, record, server):
        return "none"
    mode = (record.get("settings") or {}).get("mode")
    return mode if mode in MODES else "per_user"


def remote_url(content: LoadedPlugin, record: Dict[str, Any], server: ServerDef) -> str:
    """Address of a remote server, ``""`` while a value it needs is missing
    (then only the spawn, with the user's values, knows it)."""
    return expand(str(server.raw.get("url") or ""), admin_values(content, record)) or ""


def missing_admin_fields(content: LoadedPlugin, record: Dict[str, Any]) -> List[str]:
    """Settings only the admin can give and has not: what a user cannot choose,
    and the address and client id of a server with OAuth sign-in (users never
    see a form for them)."""
    values = admin_values(content, record)
    needed: set = set()
    plain = {f.key for f in content.fields if not f.sensitive and f.required}
    org = (record.get("settings") or {}).get("mode") == "org_shared"
    for s in content.servers:
        if s.unsupported:
            continue
        locked = security.admin_only_keys(content, s) | (
            references(s.raw) if org else set()
        )
        needed |= locked & plain
        if (record.get("auth") or {}).get(s.name) == "oauth2":
            needed |= references([s.raw.get("url"), oauth_client_id(s.raw)])
    return [f.key for f in content.fields if f.key in needed and not values.get(f.key)]


def registry_entry(
    plugin_id: str,
    record: Dict[str, Any],
    content: LoadedPlugin,
    slug: str,
    server: ServerDef,
) -> Dict[str, Any]:
    """Registry entry of one plugin server."""
    meta = record.get("meta") or {}
    name = meta.get("display_name") or content.display_name or plugin_id
    if len(server_slugs(plugin_id, content)) > 1:
        name = f"{name} ({server.name})"
    description = meta.get("description") or content.description
    mode = credential_mode(content, record, server)
    oauth = (record.get("auth") or {}).get(server.name) == "oauth2"
    schema = _schema(open_fields(content, record, server)) if mode != "none" else []
    env: Dict[str, str] = {}
    prefix = f"AION_USER_{slug.upper()}"
    if mode == "per_user":
        # The placeholders tell the pool that this server is personal.
        env = {f["key"]: f"${{{prefix}__{f['key']}}}" for f in schema}
    entry: Dict[str, Any] = {
        "display_name": _plain(name),
        "description": _plain(description),
        "env": env,
        "aion_plugin": {
            "plugin": plugin_id,
            "server": server.name,
            "credential_mode": mode,
            "credential_schema": schema,
            "auth": "oauth2" if oauth else "none",
            "name": _plain(name),
        },
    }
    if not server.is_remote:
        entry.update(
            type="stdio",
            command=_plain(str(server.raw["command"])),
            args=[_plain(a) for a in server.args],
        )
        return entry
    url = remote_url(content, record, server)
    entry.update(
        type="remote-bridge",
        command="node",
        args=["node_modules/mcp-remote/dist/proxy.js", url],
        remote_url=url,
    )
    if oauth:
        var = f"{prefix}__OAUTH_TOKEN"
        entry["auth_env_var"] = var
        env["OAUTH_TOKEN"] = env[var] = f"${{{var}}}"
    return entry


async def detect_auth(url: str) -> str:
    """``oauth2`` when an anonymous MCP ``initialize`` is refused with 401.

    Asked with POST, as a client does: many servers answer 405 to a GET. An
    unreachable server counts as ``none``; saving the settings asks again.
    """
    body = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "AION Agents", "version": "1"},
        },
    }
    headers = {"Accept": "application/json, text/event-stream"}
    refused = await asyncio.to_thread(security.address_error, url, private_ok=True)
    if refused:
        logger.warning("plugin server %s not contacted: %s", url, refused)
        return "none"
    try:
        async with httpx.AsyncClient(timeout=10.0) as http:
            async with http.stream("POST", url, json=body, headers=headers) as res:
                return "oauth2" if res.status_code == 401 else "none"
    except (httpx.HTTPError, httpx.InvalidURL) as exc:
        logger.warning("plugin server %s not reachable: %s", url, exc)
        return "none"


async def detect_all_auth(
    content: LoadedPlugin, record: Dict[str, Any]
) -> Dict[str, str]:
    """Sign-in kind of every remote server of a plugin."""
    out: Dict[str, str] = {}
    hint = (record.get("meta") or {}).get("auth")
    for s in content.servers:
        if s.unsupported or not s.is_remote:
            continue
        headers = s.raw.get("headers")
        if isinstance(headers, dict) and any(
            str(k).lower() == "authorization" for k in headers
        ):
            out[s.name] = "none"  # the plugin brings its own token
            continue
        if isinstance(s.raw.get("oauth"), dict) or hint == "oauth":
            out[s.name] = "oauth2"
            continue
        url = remote_url(content, record, s)
        known = (record.get("auth") or {}).get(s.name, "none")
        out[s.name] = await detect_auth(url) if url else known
    return out


async def _save_oauth_client(
    slug: str, content: LoadedPlugin, record: Dict[str, Any], server: ServerDef
) -> None:
    """Store the OAuth client id and scopes the plugin declares (if any) where
    the chat-ui sign-in reads them; without one, AION registers itself."""
    import json

    from sqlalchemy import select

    from src.data.engine import get_async_session_maker
    from src.data.models import McpServerConfig

    declared = oauth_client_id(server.raw)
    client = expand(declared, admin_values(content, record)) if declared else None
    scopes = (server.raw.get("oauth") or {}).get("scopes")
    if isinstance(scopes, str):
        scopes = scopes.split()
    if not client and not scopes:
        return
    async with get_async_session_maker()() as session:
        row = await session.scalar(
            select(McpServerConfig).where(McpServerConfig.server_slug == slug)
        )
        if row is None:
            return
        cfg = json.loads(row.oauth_config_json or "{}")
        if client:
            cfg["client_id"] = client
        if isinstance(scopes, list) and not cfg.get("scopes"):
            cfg["scopes"] = [str(x) for x in scopes]
        row.oauth_config_json = json.dumps(cfg)
        await session.commit()


def slugs_in_registry(plugin_id: str) -> List[str]:
    """Registry entries that belong to a plugin."""
    from src.mcp_manager import mcp_manager

    mcp_manager.load_registry()
    return [
        slug
        for slug, cfg in mcp_manager._registry_local.items()
        if is_plugin_config(cfg) and cfg["aion_plugin"].get("plugin") == plugin_id
    ]


async def delete_server_data(slug: str) -> None:
    """Remove credentials, preferences and policy row of a server that is gone
    or now points somewhere else."""
    from sqlalchemy import delete

    from src.data.engine import get_async_session_maker
    from src.data.models import McpServerConfig
    from src.runtime.mcp_integration_integrity import delete_mcp_user_data

    await delete_mcp_user_data(slug)
    async with get_async_session_maker()() as session:
        await session.execute(
            delete(McpServerConfig).where(McpServerConfig.server_slug == slug)
        )
        await session.commit()


async def apply(plugin_id: str) -> List[str]:
    """Make the registry and the policy rows match an installed plugin.

    Idempotent; called at install, update, configuration and startup. Returns
    the slugs whose workers must restart.
    """
    from src.mcp_credential_discovery import clear_discovery_cache
    from src.mcp_integration_sync import sync_mcp_server_config_from_registry
    from src.mcp_manager import mcp_manager

    record, content = store.record(plugin_id), store.loaded(plugin_id)
    wanted = server_slugs(plugin_id, content)
    before = slugs_in_registry(plugin_id)
    for slug in conflicting_slugs(plugin_id, content):
        logger.error("plugin %s: server name %s is taken, skipped", plugin_id, slug)
        wanted.pop(slug, None)
    entries = {
        slug: registry_entry(plugin_id, record, content, slug, server)
        for slug, server in wanted.items()
    }
    for slug, entry in entries.items():
        # Tools the admin left on (``/admin/mcp/{name}/tools-config``) are stored
        # in the entry itself: rebuilding it must not switch the others back on.
        tools = (mcp_manager._registry_local.get(slug) or {}).get("enabled_tools")
        if tools is not None:
            entry["enabled_tools"] = tools
    changed = [
        slug
        for slug, e in entries.items()
        if mcp_manager._registry_local.get(slug) != e
    ]
    gone = [slug for slug in before if slug not in wanted]
    for slug in gone:
        mcp_manager._registry_local.pop(slug, None)
    if changed or gone:
        mcp_manager.import_servers_dict({s: entries[s] for s in changed})
        clear_discovery_cache()
    for slug in gone:
        await delete_server_data(slug)
    for slug, server in wanted.items():
        await sync_mcp_server_config_from_registry(slug)
        if entries[slug]["aion_plugin"]["auth"] == "oauth2":
            await _save_oauth_client(slug, content, record, server)
    return [*changed, *gone]


async def remove(plugin_id: str) -> List[str]:
    """Take every server of a plugin out of AION, credentials included."""
    from src.mcp_manager import mcp_manager

    slugs = slugs_in_registry(plugin_id)
    for slug in slugs:
        mcp_manager.delete_server(slug)
        await delete_server_data(slug)
    return slugs
