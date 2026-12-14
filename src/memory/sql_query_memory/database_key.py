"""Which database a SQL query ran on: the ``database_key`` of SQL QueryMemory.

Phase 4 of ``PLAN_projects_phases.md``: saved SQL queries are personal and
keyed by *user + database* (``PLAN_projects.md`` §7). The SQL text does not
say where it runs, so the key comes from the MCP server that executed it:
``<server>:<host>/<database>`` read from the environment that server is
started with **for that user** (registry env + personal credentials, resolved
by ``resolve_mcp_env_for_user``). Never contains user names or passwords.

Used by:
- ``sql_memory_save`` (tool) to tag a query with the database of the last
  successful SQL execution of the turn (server recorded by
  ``record_last_success``);
- the search paths (tool + pre-turn inject + chat-ui list) to keep only the
  queries of the databases reachable from the active profile.

Servers whose env names no database (mail, Odoo JSON-RPC, …) are not SQL
servers for this purpose: ``database_key_from_env`` answers ``None``.
"""

from __future__ import annotations

import logging
import re
import time
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple
from urllib.parse import urlparse

logger = logging.getLogger(__name__)

# URL schemes that point at a SQL database (``POSTGRES_URL``, ``DATABASE_URL``…).
_DB_URL_SCHEMES = (
    "postgres",
    "postgresql",
    "mysql",
    "mariadb",
    "mssql",
    "sqlserver",
    "oracle",
    "jdbc",
)
# Env names (suffixes) carrying the database name / host, most specific first.
_DB_NAME_SUFFIXES = ("_DATABASE", "_DB", "_DBNAME", "_DB_NAME")
_HOST_SUFFIXES = ("_HOST", "_SERVER", "_HOSTNAME")
_PORT_SUFFIXES = ("_PORT",)

# Short cache of the per-user keys of a server: the search runs every turn
# and resolving personal credentials touches the DB.
_CACHE_TTL_SEC = 60.0
_CACHE: Dict[Tuple[str, str, str], Tuple[float, Optional[str]]] = {}


def _clean(value: Any) -> str:
    """String value of an env slot; unresolved ``${...}`` placeholders count as empty."""
    text = str(value or "").strip()
    if not text or "${" in text:
        return ""
    return text


def _key_from_url(server: str, url: str) -> Optional[str]:
    """``server:host[:port]/db`` from a database URL (``None`` if not a DB URL)."""
    raw = url.strip()
    if raw.lower().startswith("jdbc:"):
        raw = raw[5:]
    try:
        parsed = urlparse(raw)
    except ValueError:
        return None
    scheme = (parsed.scheme or "").split("+")[0].lower()
    if scheme not in _DB_URL_SCHEMES:
        return None
    host = (parsed.hostname or "").lower()
    db = (parsed.path or "/").lstrip("/").split("?")[0].strip()
    if not host and not db:
        return None
    port = f":{parsed.port}" if parsed.port else ""
    return format_database_key(server, f"{host}{port}", db)


def format_database_key(server: str, host: str, database: str) -> str:
    """Normalised key: lower-case, no credentials, ``server`` alone as fallback."""
    srv = (server or "").strip().lower() or "sql"
    host_n = (host or "").strip().lower()
    db_n = (database or "").strip().lower()
    if not host_n and not db_n:
        return srv
    return f"{srv}:{host_n}/{db_n}"


def database_key_from_env(
    server: str, env: Optional[Mapping[str, Any]], args: Iterable[Any] = ()
) -> Optional[str]:
    """Database key of ``server`` from its resolved env (and command args).

    Recognised shapes, in order:
    1. a database URL in any env value or arg (``POSTGRES_URL``, ``DATABASE_URL``,
       ``toolbox-postgres`` passing the URL as argument);
    2. a ``*_DATABASE`` / ``*_DB`` variable, with the matching ``*_HOST`` /
       ``*_SERVER`` (and ``*_PORT``) of the same prefix (``MSSQL_HOST`` +
       ``MSSQL_DATABASE``, ``MSSQL_SERVER`` + ``MSSQL_DATABASE``).
    ``None`` when no database is named: the server is not a SQL server.
    """
    env = dict(env or {})
    for value in list(env.values()) + list(args or ()):
        text = _clean(value)
        if "://" in text:
            key = _key_from_url(server, text)
            if key:
                return key
    upper = {str(k).upper(): _clean(v) for k, v in env.items()}
    for name, db in upper.items():
        if not db:
            continue
        for suffix in _DB_NAME_SUFFIXES:
            if not name.endswith(suffix):
                continue
            prefix = name[: -len(suffix)]
            host = next(
                (
                    upper.get(prefix + s)
                    for s in _HOST_SUFFIXES
                    if upper.get(prefix + s)
                ),
                "",
            )
            # ``ODOO_DB`` + ``ODOO_URL`` is a JSON-RPC endpoint, not SQL: only
            # host-style variables qualify.
            if not host:
                continue
            port = next(
                (
                    upper.get(prefix + s)
                    for s in _PORT_SUFFIXES
                    if upper.get(prefix + s)
                ),
                "",
            )
            host_port = f"{host}:{port}" if port and ":" not in host else host
            return format_database_key(server, host_port, db)
    return None


async def database_key_for_server(
    server: str, *, user_id: str, tenant_id: str
) -> Optional[str]:
    """Database key of ``server`` as started for ``user_id`` (cached 60 s).

    Resolves the registry config and the user's personal credentials the same
    way the MCP worker does; ``None`` for unknown or non-SQL servers.
    """
    srv = (server or "").strip()
    if not srv:
        return None
    cache_key = (srv, user_id or "", tenant_id or "")
    hit = _CACHE.get(cache_key)
    now = time.monotonic()
    if hit and now - hit[0] < _CACHE_TTL_SEC:
        return hit[1]
    key: Optional[str] = None
    try:
        from src.mcp_manager import mcp_manager
        from src.runtime.credential_store import resolve_mcp_env_for_user

        cfg = mcp_manager.get_server_config(srv) or {}
        env = cfg.get("env") if isinstance(cfg.get("env"), dict) else {}
        resolved = await resolve_mcp_env_for_user(
            env, user_id=user_id, tenant_id=tenant_id, server_slug=srv
        )
        args = cfg.get("args") if isinstance(cfg.get("args"), list) else []
        # Args may reference env vars (``${POSTGRES_URL}``): substitute the
        # resolved values before looking for a URL.
        sub_args = [
            re.sub(
                r"\$\{([A-Za-z0-9_]+)\}",
                lambda m: str(resolved.get(m.group(1), m.group(0))),
                str(a),
            )
            for a in args
        ]
        key = database_key_from_env(srv, resolved, sub_args)
    except Exception as exc:  # registry / credential store unavailable
        logger.debug("database_key for %s failed: %s", srv, exc)
        key = None
    _CACHE[cache_key] = (now, key)
    return key


async def reachable_database_keys(
    servers: Iterable[str], *, user_id: str, tenant_id: str
) -> List[str]:
    """Database keys of the SQL servers among ``servers`` (a profile's MCP list)."""
    out: List[str] = []
    for srv in servers or ():
        key = await database_key_for_server(srv, user_id=user_id, tenant_id=tenant_id)
        if key and key not in out:
            out.append(key)
    return out


async def profile_database_keys(
    profile_slug: Optional[str], *, user_id: str, tenant_id: str
) -> Optional[List[str]]:
    """Databases reachable from a profile; ``None`` = unknown (do not filter).

    An unknown profile, or a profile with no recognisable SQL server, answers
    ``None`` so the search falls back to every personal query of the user
    instead of hiding them all.
    """
    if not profile_slug:
        return None
    try:
        from src.agent_profile import profile_manager

        prof = profile_manager.get_profile(profile_slug)
    except Exception:
        prof = None
    if prof is None:
        return None
    keys = await reachable_database_keys(
        getattr(prof, "mcp_servers", None) or [], user_id=user_id, tenant_id=tenant_id
    )
    return keys or None


def clear_cache() -> None:
    """Forget cached keys (tests, credential changes)."""
    _CACHE.clear()
