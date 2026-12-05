"""Data bridge core (issue #201): programmatic access to MCP connections.

Lets an authenticated caller (a user, or a service account through an API key)
discover and call the tools/resources of the MCP connections it may use, *outside*
of a chat turn. The HTTP layer lives in ``src/api/v1/connections.py``; this module
holds everything that is not HTTP:

* **Identity** — :func:`resolve_bridge_identity` is the ONE place that decides on
  whose behalf an MCP call is executed (see "On-behalf-of hook" below).
* **Access policy** — :func:`resolve_connection` applies the same gates the agent
  path applies when it exposes a connection (registry, admin enable flag, user
  preference, per-user credentials) and :func:`check_tool_allowed` applies the
  per-tool gates (admin ``enabled_tools`` allow-list, mutating tools denied).
* **Limits** — argument size, result size, per-call timeout, per-caller rate limit.
* **Audit** — one ``audit_log`` row per operation with connection, tool/kind and
  identity; the arguments and the returned data are NEVER written.
* **Gateway** — :class:`McpGateway` is the seam to the MCP runtime; the default
  :class:`ManagerGateway` goes through ``mcp_manager`` with a synthetic per-user
  bridge session, tests inject a fake one with :func:`set_gateway`.

On-behalf-of hook (#197)
------------------------
Today the caller identity is the authenticated principal itself: the connection is
executed with that user's (or service account's) own stored credentials. When the
on-behalf-of token work of #197 lands, it must plug in ONLY in
:func:`resolve_bridge_identity`: it would fill ``BridgeIdentity.on_behalf_of`` and,
if the token impersonates another user, return that user's ``user_id``/``tenant_id``
as the execution identity (keeping ``principal`` as the authenticated caller for the
audit trail). Nothing else in the bridge reads the auth object.

Sync jobs (cache / materialization of connection data) are intentionally out of
scope of this module: they are the documented next step (docs/mcp/data-bridge.md).
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Protocol

from sqlalchemy import select

from src.api.auth_login import ChatAuthIdentity
from src.data.audit import record_admin_action
from src.data.engine import get_async_session_maker
from src.data.models import McpServerConfig
from src.identity import sanitize_user_id

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Configuration (all read lazily so tests / operators can change the env)
# ---------------------------------------------------------------------------


def _env_int(name: str, default: int) -> int:
    """Read a positive integer env var, falling back to ``default`` on junk."""
    try:
        value = int(os.getenv(name, "") or default)
    except ValueError:
        return default
    return value if value > 0 else default


def bridge_enabled() -> bool:
    """Kill switch: ``AION_DATA_BRIDGE_ENABLED=0`` makes every endpoint answer 404."""
    return (os.getenv("AION_DATA_BRIDGE_ENABLED", "1") or "1").strip() not in (
        "0",
        "false",
        "no",
        "off",
    )


def allow_mutating() -> bool:
    """Whether tools that look state-changing may be called (default: no)."""
    return (os.getenv("AION_DATA_BRIDGE_ALLOW_MUTATING", "0") or "0").strip() in (
        "1",
        "true",
        "yes",
        "on",
    )


def max_argument_bytes() -> int:
    """Upper bound for the serialized JSON arguments of a tool call."""
    return _env_int("AION_DATA_BRIDGE_MAX_ARG_BYTES", 256 * 1024)


def max_result_bytes() -> int:
    """Upper bound for the payload returned to the caller (excess is truncated)."""
    return _env_int("AION_DATA_BRIDGE_MAX_RESULT_BYTES", 1024 * 1024)


def call_timeout_sec() -> float:
    """Per-call wall-clock budget (tool call, resource read, discovery)."""
    return float(_env_int("AION_DATA_BRIDGE_TIMEOUT_SEC", 60))


def rate_limit() -> tuple[int, int]:
    """``(max_calls, window_seconds)`` per caller."""
    return (
        _env_int("AION_DATA_BRIDGE_RATE_LIMIT", 60),
        _env_int("AION_DATA_BRIDGE_RATE_WINDOW_SEC", 60),
    )


def tenant_id() -> str:
    """Tenant of this deployment (same convention as the integrations API)."""
    return (os.getenv("AION_DEFAULT_TENANT_ID") or "default").strip()


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


class BridgeError(Exception):
    """Domain error carrying the HTTP status and a stable machine-readable code.

    The router converts it to ``{"detail": {"code": ..., "message": ..., **extra}}``.
    """

    def __init__(
        self,
        status: int,
        code: str,
        message: str,
        extra: Optional[Dict[str, Any]] = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.extra = extra or {}

    def to_detail(self) -> Dict[str, Any]:
        """Body served to the client (never contains data from the connection)."""
        return {"code": self.code, "message": self.message, **self.extra}


# ---------------------------------------------------------------------------
# Identity — the single hook point (see module docstring, "On-behalf-of hook")
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class BridgeIdentity:
    """Who an MCP call is executed as, and who asked for it.

    ``user_id`` / ``tenant_id`` select the credentials and pool the call runs with;
    ``principal`` / ``via`` / ``api_key_id`` are the authenticated caller recorded in
    the audit trail. They coincide today; #197 may make them differ.
    """

    user_id: str
    tenant_id: str
    principal: str
    via: str
    api_key_id: Optional[str] = None
    on_behalf_of: Optional[str] = None
    roles: tuple[str, ...] = field(default_factory=tuple)


def resolve_bridge_identity(auth: ChatAuthIdentity) -> BridgeIdentity:
    """Map the authenticated request identity to the bridge execution identity.

    This is the only function of the bridge that looks at ``ChatAuthIdentity``.
    Anonymous callers are refused: a connection always runs with someone's own
    credentials and permissions, never with a shared/default identity.
    """
    raw = (auth.identifier or auth.user_row_id or "").strip()
    if auth.via == "anonymous" or not raw:
        raise BridgeError(
            403,
            "authentication_required",
            "Authentication required to use data connections.",
        )
    user_id = sanitize_user_id(raw)
    return BridgeIdentity(
        user_id=user_id,
        tenant_id=tenant_id(),
        principal=user_id,
        via=str(auth.via),
        api_key_id=getattr(auth, "api_key_id", None),
        roles=tuple(getattr(auth, "roles", None) or ()),
    )


# ---------------------------------------------------------------------------
# Gateway — seam to the MCP runtime
# ---------------------------------------------------------------------------


class McpGateway(Protocol):
    """Minimal MCP surface used by the bridge (raw MCP SDK result objects)."""

    async def list_tools(self, identity: BridgeIdentity, slug: str) -> Any: ...

    async def call_tool(
        self, identity: BridgeIdentity, slug: str, tool: str, arguments: Dict[str, Any]
    ) -> Any: ...

    async def list_resources(self, identity: BridgeIdentity, slug: str) -> Any: ...

    async def read_resource(
        self, identity: BridgeIdentity, slug: str, uri: str
    ) -> Any: ...


def bridge_session_id(identity: BridgeIdentity) -> str:
    """Synthetic MCP session id for a caller.

    It never contains "probe" (probe sessions bypass the admin tool allow-list in the
    agent path) and is per user, so pooled workers and injected credentials are never
    shared between callers.
    """
    return f"__bridge__{identity.user_id}"


class ManagerGateway:
    """Default gateway: executes through the shared ``mcp_manager``.

    A bridge session context ``(profile, user_id, tenant_id)`` is registered so the
    manager spawns/reuses the worker of THAT user and injects THAT user's stored
    credentials, exactly as it does for a chat of the same user.
    """

    @staticmethod
    def _session(identity: BridgeIdentity):
        from src.mcp_manager import mcp_manager

        sid = bridge_session_id(identity)
        mcp_manager.set_session_context(
            sid, ("generic_assistant", identity.user_id, identity.tenant_id)
        )
        return mcp_manager, sid

    async def list_tools(self, identity: BridgeIdentity, slug: str) -> Any:
        mgr, sid = self._session(identity)
        async with mgr.session_context(slug, chat_session_id=sid) as session:
            return await session.list_tools()

    async def call_tool(
        self, identity: BridgeIdentity, slug: str, tool: str, arguments: Dict[str, Any]
    ) -> Any:
        mgr, sid = self._session(identity)
        async with mgr.session_context(slug, chat_session_id=sid) as session:
            return await session.call_tool(name=tool, arguments=arguments)

    async def list_resources(self, identity: BridgeIdentity, slug: str) -> Any:
        mgr, sid = self._session(identity)
        async with mgr.session_context(slug, chat_session_id=sid) as session:
            return await session.list_resources()

    async def read_resource(self, identity: BridgeIdentity, slug: str, uri: str) -> Any:
        mgr, sid = self._session(identity)
        async with mgr.session_context(slug, chat_session_id=sid) as session:
            return await session.read_resource(uri)

    async def recycle(self, identity: BridgeIdentity, slug: str) -> None:
        """Drop a hung pooled worker after a timeout (it would stay blocked)."""
        from src.mcp_manager import mcp_manager

        await mcp_manager.restart_worker(bridge_session_id(identity), slug)


_gateway: McpGateway = ManagerGateway()


def set_gateway(gateway: Optional[McpGateway]) -> None:
    """Replace the MCP gateway (tests); ``None`` restores the default."""
    global _gateway
    _gateway = gateway if gateway is not None else ManagerGateway()
    _tools_cache.clear()


# ---------------------------------------------------------------------------
# Access policy
# ---------------------------------------------------------------------------


@dataclass
class Connection:
    """A connection the caller may use: DB policy row + registry config."""

    slug: str
    row: McpServerConfig
    config: Dict[str, Any]
    public: Dict[str, Any]


async def _load_rows() -> Dict[str, McpServerConfig]:
    """Policy rows of the connections the admin enabled for users, by slug."""
    async with get_async_session_maker()() as session:
        rows = (
            (
                await session.execute(
                    select(McpServerConfig).where(
                        McpServerConfig.is_enabled_for_users.is_(True)
                    )
                )
            )
            .scalars()
            .all()
        )
    return {r.server_slug: r for r in rows}


def _oauth_start_url(slug: str) -> str:
    """Relative URL a human can use to (re)connect a connection that needs OAuth."""
    return f"/v1/integrations/oauth/start?server_slug={slug}"


async def _public_view(
    row: McpServerConfig, identity: BridgeIdentity, pref_map: Dict[str, bool]
) -> Dict[str, Any]:
    """Per-user state of a connection (configured? enabled?) from the shared helper."""
    from src.runtime.mcp_integration_helpers import integration_row_to_public_dict

    return await integration_row_to_public_dict(
        row,
        user_id=identity.user_id,
        tenant_id=identity.tenant_id,
        anonymous=False,
        pref_map=pref_map,
    )


async def list_connections(identity: BridgeIdentity) -> List[Dict[str, Any]]:
    """Connections available to ``identity`` (same visibility as the agent path).

    A connection is listed when it exists in the MCP registry and the admin enabled
    it for users. ``usable`` tells whether a call would be attempted now (the user did
    not switch it off and the required credentials are present).
    """
    from src.mcp_manager import mcp_manager
    from src.runtime.mcp_integration_helpers import get_user_mcp_preference_map

    mcp_manager.load_registry()
    registry = set(mcp_manager._registry.keys())
    rows = await _load_rows()
    pref_map = await get_user_mcp_preference_map(
        identity.user_id, tenant_id=identity.tenant_id
    )
    out: List[Dict[str, Any]] = []
    for slug in sorted(rows):
        if slug not in registry:
            continue
        pub = await _public_view(rows[slug], identity, pref_map)
        # A connection whose OAuth app the admin did not finish setting up cannot work.
        if pub.get("has_oauth") and not pub.get("admin_oauth_configured", True):
            continue
        usable = bool(pub.get("user_enabled", True)) and bool(
            pub.get("is_configured", True)
        )
        out.append(
            {
                "slug": slug,
                "display_name": pub.get("display_name"),
                "description": pub.get("description"),
                "category": pub.get("category"),
                "credential_mode": pub.get("credential_mode"),
                "is_configured": bool(pub.get("is_configured", True)),
                "user_enabled": bool(pub.get("user_enabled", True)),
                "usable": usable,
            }
        )
    return out


async def resolve_connection(identity: BridgeIdentity, slug: str) -> Connection:
    """Apply the connection-level gates; raise :class:`BridgeError` when denied.

    Unknown, removed or not-enabled connections answer 404 (no existence leak);
    a connection the user switched off answers 403; missing per-user credentials
    answer 409 with the URL to connect (same remedy as in chat).
    """
    from src.mcp_manager import mcp_manager
    from src.runtime.mcp_integration_helpers import get_user_mcp_preference_map

    mcp_manager.load_registry()
    config = mcp_manager.get_server_config(slug)
    rows = await _load_rows()
    row = rows.get(slug)
    if not config or row is None:
        raise BridgeError(404, "connection_not_found", "Connection not found.")

    pref_map = await get_user_mcp_preference_map(
        identity.user_id, tenant_id=identity.tenant_id
    )
    pub = await _public_view(row, identity, pref_map)
    if pub.get("has_oauth") and not pub.get("admin_oauth_configured", True):
        raise BridgeError(404, "connection_not_found", "Connection not found.")
    if not pub.get("user_enabled", True):
        raise BridgeError(
            403, "connection_disabled", "The connection is disabled for this user."
        )
    if not pub.get("is_configured", True):
        raise BridgeError(
            409,
            "credentials_required",
            "This connection needs the user's credentials before it can be used.",
            {"server_slug": slug, "oauth_start": _oauth_start_url(slug)},
        )
    return Connection(slug=slug, row=row, config=config, public=pub)


# Verb prefixes of tool names that change state; extends the heuristic the agent path
# uses to avoid replaying side effects (``src.main._is_mutating_tool``). Matched on
# name TOKENS (split on non-alphanumerics), so ``postgres_query`` or ``get_output``
# are not mistaken for ``post``/``put``.
_MUTATING_HINTS = (
    "create",
    "insert",
    "update",
    "delete",
    "drop",
    "write",
    "edit",
    "remove",
    "install",
    "export",
    "exec",
    "save",
    "send",
    "mark",
    "upload",
    "rename",
    "move",
)


def _looks_mutating(tool: str, annotations: Any) -> bool:
    """True unless the server declares the tool read-only via MCP annotations."""
    hint = getattr(annotations, "readOnlyHint", None)
    if hint is None and isinstance(annotations, dict):
        hint = annotations.get("readOnlyHint")
    if hint is True:
        return False
    if hint is False:
        return True
    tokens = [t for t in re.split(r"[^a-z0-9]+", (tool or "").lower()) if t]
    return any(t.startswith(k) for t in tokens for k in _MUTATING_HINTS)


def check_tool_allowed(conn: Connection, tool: str, tool_spec: Optional[Any]) -> None:
    """Per-tool gates, identical in spirit to the agent path.

    * the admin ``enabled_tools`` allow-list of the registry entry is enforced;
    * tools not advertised by the server are refused (404);
    * state-changing tools are refused unless ``AION_DATA_BRIDGE_ALLOW_MUTATING=1``.
    """
    enabled = conn.config.get("enabled_tools")
    if isinstance(enabled, (list, set, tuple)) and tool not in set(enabled):
        raise BridgeError(
            403, "tool_not_enabled", "This tool is not enabled for the connection."
        )
    if tool_spec is None:
        raise BridgeError(404, "tool_not_found", "Tool not found on this connection.")
    if not allow_mutating() and _looks_mutating(
        tool, getattr(tool_spec, "annotations", None)
    ):
        raise BridgeError(
            403,
            "mutating_tool_denied",
            "State-changing tools are not available through the data bridge.",
        )


# ---------------------------------------------------------------------------
# Limits
# ---------------------------------------------------------------------------


async def enforce_rate_limit(identity: BridgeIdentity) -> None:
    """Fixed-window per-caller limit shared by every bridge endpoint (429)."""
    from src.runtime.redis_client import rate_limiter_check

    limit, window = rate_limit()
    allowed, _remaining, reset, _limit = await rate_limiter_check(
        f"data_bridge:{identity.tenant_id}:{identity.principal}", limit, window
    )
    if not allowed:
        raise BridgeError(
            429,
            "rate_limited",
            "Too many data bridge calls; retry later.",
            {"retry_after": max(1, reset - int(time.time()))},
        )


def check_argument_size(arguments: Dict[str, Any]) -> None:
    """Refuse oversized tool arguments (413) before touching the MCP server."""
    size = len(json.dumps(arguments, ensure_ascii=False, default=str).encode("utf-8"))
    if size > max_argument_bytes():
        raise BridgeError(
            413,
            "arguments_too_large",
            f"Arguments exceed {max_argument_bytes()} bytes.",
        )


async def _with_timeout(coro: Any, identity: BridgeIdentity, slug: str) -> Any:
    """Run an MCP coroutine under the call budget (504); recycle a hung worker."""
    try:
        return await asyncio.wait_for(coro, timeout=call_timeout_sec())
    except (asyncio.TimeoutError, TimeoutError):
        recycle = getattr(_gateway, "recycle", None)
        if recycle is not None:
            try:
                await recycle(identity, slug)
            except Exception:  # pragma: no cover - best effort cleanup
                logger.warning("data bridge: worker recycle failed for %s", slug)
        raise BridgeError(
            504,
            "upstream_timeout",
            f"The connection did not answer within {int(call_timeout_sec())}s.",
        )
    except BridgeError:
        raise
    except Exception as exc:
        # The upstream message may echo data or credentials: keep it out of the response.
        logger.warning(
            "data bridge: upstream error on %s: %s", slug, type(exc).__name__
        )
        raise BridgeError(
            502, "upstream_error", "The connection failed to execute the request."
        )


def _truncate_text(text: str, budget: int) -> tuple[str, bool]:
    """Cut ``text`` to ``budget`` UTF-8 bytes without splitting a character."""
    raw = text.encode("utf-8")
    if len(raw) <= budget:
        return text, False
    return raw[:budget].decode("utf-8", errors="ignore"), True


def serialize_content(
    blocks: List[Any], budget: Optional[int] = None
) -> Dict[str, Any]:
    """Convert MCP content blocks to JSON, capped at ``budget`` bytes of text.

    Binary payloads (images, blobs) are described, never inlined: the bridge is a
    text/JSON data path and must not be used to exfiltrate arbitrarily large blobs.
    """
    remaining = budget if budget is not None else max_result_bytes()
    out: List[Dict[str, Any]] = []
    truncated = False
    for block in blocks or []:
        text = getattr(block, "text", None)
        if text is None and isinstance(block, dict):
            text = block.get("text")
        btype = getattr(block, "type", None) or (
            block.get("type") if isinstance(block, dict) else "text"
        )
        if text is None:
            out.append({"type": btype or "binary", "omitted": True})
            continue
        if remaining <= 0:
            truncated = True
            break
        chunk, cut = _truncate_text(str(text), remaining)
        remaining -= len(chunk.encode("utf-8"))
        truncated = truncated or cut
        out.append({"type": "text", "text": chunk})
    return {"content": out, "truncated": truncated}


# ---------------------------------------------------------------------------
# Audit
# ---------------------------------------------------------------------------


async def audit(
    identity: BridgeIdentity,
    operation: str,
    slug: str,
    *,
    tool: Optional[str] = None,
    outcome: str,
    status: int,
    started: float,
    result_bytes: int = 0,
) -> None:
    """Record who touched which connection/tool. NEVER arguments, URIs or results."""
    await record_admin_action(
        tenant_id=identity.tenant_id,
        actor=identity.principal,
        operation=f"data_bridge.{operation}",
        resource_type="mcp_connection",
        resource_id=slug,
        payload={
            "tool": tool,
            "outcome": outcome,
            "status": status,
            "via": identity.via,
            "api_key_id": identity.api_key_id,
            "on_behalf_of": identity.on_behalf_of,
            "duration_ms": int((time.monotonic() - started) * 1000),
            "result_bytes": result_bytes,
        },
    )


# ---------------------------------------------------------------------------
# Operations used by the router
# ---------------------------------------------------------------------------

# Short-lived cache of the tool list per (tenant, user, slug): a call needs the list
# to validate the tool and read its annotations, and discovery is not free for
# ephemeral (SSE) servers.
_TOOLS_TTL_SEC = 30.0
_tools_cache: Dict[tuple[str, str, str], tuple[float, List[Any]]] = {}


async def _tools(identity: BridgeIdentity, slug: str) -> List[Any]:
    """Tool specs of a connection for this caller (cached briefly)."""
    key = (identity.tenant_id, identity.user_id, slug)
    hit = _tools_cache.get(key)
    if hit and time.monotonic() - hit[0] < _TOOLS_TTL_SEC:
        return hit[1]
    res = await _with_timeout(_gateway.list_tools(identity, slug), identity, slug)
    tools = list(getattr(res, "tools", None) or [])
    _tools_cache[key] = (time.monotonic(), tools)
    return tools


def _visible_tools(conn: Connection, tools: List[Any]) -> List[Any]:
    """Apply the admin allow-list to a tool listing."""
    enabled = conn.config.get("enabled_tools")
    if isinstance(enabled, (list, set, tuple)):
        allowed = set(enabled)
        return [t for t in tools if t.name in allowed]
    return tools


async def op_list_tools(identity: BridgeIdentity, slug: str) -> Dict[str, Any]:
    """Build-time discovery of the tools (name, description, JSON schema)."""
    started = time.monotonic()
    await enforce_rate_limit(identity)
    conn = await resolve_connection(identity, slug)
    tools = _visible_tools(conn, await _tools(identity, slug))
    body = {
        "server_slug": slug,
        "tools": [
            {
                "name": t.name,
                "description": getattr(t, "description", None) or "",
                "input_schema": _schema(getattr(t, "inputSchema", None)),
                "read_only": not _looks_mutating(
                    t.name, getattr(t, "annotations", None)
                ),
            }
            for t in tools
        ],
    }
    await audit(identity, "list_tools", slug, outcome="ok", status=200, started=started)
    return body


def _schema(schema: Any) -> Dict[str, Any]:
    """JSON-schema dict from an MCP tool schema (pydantic model or dict)."""
    if hasattr(schema, "model_dump"):
        return schema.model_dump()
    return schema if isinstance(schema, dict) else {"type": "object", "properties": {}}


async def op_list_resources(identity: BridgeIdentity, slug: str) -> Dict[str, Any]:
    """Build-time discovery of the resources of a connection."""
    started = time.monotonic()
    await enforce_rate_limit(identity)
    await resolve_connection(identity, slug)
    res = await _with_timeout(_gateway.list_resources(identity, slug), identity, slug)
    body = {
        "server_slug": slug,
        "resources": [
            {
                "uri": str(r.uri),
                "name": getattr(r, "name", None),
                "description": getattr(r, "description", None),
                "mime_type": getattr(r, "mimeType", None),
            }
            for r in (getattr(res, "resources", None) or [])
        ],
    }
    await audit(
        identity, "list_resources", slug, outcome="ok", status=200, started=started
    )
    return body


async def op_call_tool(
    identity: BridgeIdentity, slug: str, tool: str, arguments: Dict[str, Any]
) -> Dict[str, Any]:
    """Call one tool with the caller's own credentials; return capped JSON content."""
    from src.runtime.mcp_tool_args import prepare_mcp_tool_arguments

    started = time.monotonic()
    status, outcome, size = 500, "error", 0
    try:
        await enforce_rate_limit(identity)
        check_argument_size(arguments)
        conn = await resolve_connection(identity, slug)
        spec = next((t for t in await _tools(identity, slug) if t.name == tool), None)
        check_tool_allowed(conn, tool, spec)
        # Same argument normalisation/validation the agent path runs before a call.
        clean, err = prepare_mcp_tool_arguments(tool, arguments)
        if err:
            raise BridgeError(
                422, "invalid_arguments", "Invalid tool arguments.", {"detail": err}
            )
        res = await _with_timeout(
            _gateway.call_tool(identity, slug, tool, clean), identity, slug
        )
        body = serialize_content(getattr(res, "content", None))
        body["is_error"] = bool(getattr(res, "isError", False))
        structured = getattr(res, "structuredContent", None)
        if structured is not None:
            body["structured_content"] = structured
        size = len(json.dumps(body, default=str).encode("utf-8"))
        status, outcome = 200, "tool_error" if body["is_error"] else "ok"
        return body
    except BridgeError as exc:
        status, outcome = exc.status, exc.code
        raise
    finally:
        await audit(
            identity,
            "tool_call",
            slug,
            tool=tool,
            outcome=outcome,
            status=status,
            started=started,
            result_bytes=size,
        )


async def op_read_resource(
    identity: BridgeIdentity, slug: str, uri: str, offset: int = 0
) -> Dict[str, Any]:
    """Read a resource; text is returned from ``offset`` and capped (paged reads)."""
    started = time.monotonic()
    status, outcome, size = 500, "error", 0
    try:
        await enforce_rate_limit(identity)
        await resolve_connection(identity, slug)
        res = await _with_timeout(
            _gateway.read_resource(identity, slug, uri), identity, slug
        )
        parts: List[Dict[str, Any]] = []
        budget = max_result_bytes()
        truncated = False
        skip = max(0, offset)
        for item in getattr(res, "contents", None) or []:
            text = getattr(item, "text", None)
            mime = getattr(item, "mimeType", None)
            if text is None:
                parts.append({"mime_type": mime, "omitted": True})
                continue
            raw = str(text).encode("utf-8")
            total = len(raw)
            window = raw[skip : skip + budget].decode("utf-8", errors="ignore")
            used = len(window.encode("utf-8"))
            truncated = truncated or (skip + used < total)
            parts.append(
                {
                    "mime_type": mime,
                    "text": window,
                    "offset": skip,
                    "total_bytes": total,
                }
            )
            budget -= used
            skip = 0
            if budget <= 0:
                break
        body = {"server_slug": slug, "contents": parts, "truncated": truncated}
        size = len(json.dumps(body, default=str).encode("utf-8"))
        status, outcome = 200, "ok"
        return body
    except BridgeError as exc:
        status, outcome = exc.status, exc.code
        raise
    finally:
        await audit(
            identity,
            "read_resource",
            slug,
            outcome=outcome,
            status=status,
            started=started,
            result_bytes=size,
        )
