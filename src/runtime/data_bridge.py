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
  per-tool gates (admin ``enabled_tools`` allow-list; DEFAULT-DENY for tools that
  are not declared read-only or explicitly allow-listed for the bridge).
* **Profile scoping** — a caller only sees the connections of the agent profile it
  may use (``profile.mcp_servers``), exactly as the agent path does.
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

Internal / BFF identity
-----------------------
The ``internal`` identity (``X-AION-Chat-Ui-Secret`` server-to-server calls) is
REFUSED by the bridge: it carries no user of its own, so there would be no
credentials to run the connection with. Backends must call with a user token or a
service-account API key.

Sync jobs (cache / materialization of connection data) are intentionally out of
scope of this module: they are the documented next step (docs/mcp/data-bridge.md).
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from contextlib import asynccontextmanager
from urllib.parse import unquote, urlsplit
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Dict, List, Optional, Protocol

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


def allow_file_resources() -> bool:
    """Whether ``file://`` resources may be read (default: no, admin opt-in)."""
    return (os.getenv("AION_DATA_BRIDGE_ALLOW_FILE_RESOURCES", "0") or "0").strip() in (
        "1",
        "true",
        "yes",
        "on",
    )


def default_resource_schemes() -> frozenset[str]:
    """Resource URI schemes allowed for every connection (per-connection extras via
    the registry key ``bridge_resource_schemes``)."""
    raw = os.getenv("AION_DATA_BRIDGE_RESOURCE_SCHEMES", "https,http") or "https,http"
    return frozenset(x.strip().lower() for x in raw.split(",") if x.strip())


def max_concurrent() -> int:
    """Max in-flight bridge operations per caller (429 beyond it)."""
    return _env_int("AION_DATA_BRIDGE_MAX_CONCURRENT", 4)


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

    ``profile`` is the agent profile the caller acts under and ``allowed_servers``
    the MCP servers that profile exposes (after the user's own switches and, for
    private profiles, the owner's rules): the bridge never reaches beyond them.
    """

    user_id: str
    tenant_id: str
    principal: str
    via: str
    api_key_id: Optional[str] = None
    on_behalf_of: Optional[str] = None
    roles: tuple[str, ...] = field(default_factory=tuple)
    profile: str = ""
    allowed_servers: frozenset[str] = field(default_factory=frozenset)


async def _resolve_profile_scope(
    user_id: str, tenant: str, requested: Optional[str]
) -> tuple[str, frozenset[str]]:
    """Profile slug + MCP servers the caller may reach through it.

    Mirrors ``src.main.get_agent``: the profile must be one the user may use
    (``resolve_profile_for``; the default profile falls back to the first allowed
    one), the servers the user switched off are removed and a private profile is
    narrowed to what its owner's rules allow now. Without an explicit ``requested``
    profile the deployment default is used, so a caller never gets MORE than it
    would get by chatting.
    """
    from src.access.mcp_filter import effective_profile_for_user
    from src.access.policy import (
        DEFAULT_PROFILE_SLUG,
        ProfileAccessDenied,
        resolve_profile_for,
    )
    from src.access.principal import load_principal_for
    from src.agent_profile import ProfileNotFoundError, profile_manager

    principal = await load_principal_for(user_id, tenant)
    wanted = (requested or "").strip() or (
        os.getenv("AION_DEFAULT_PROFILE") or DEFAULT_PROFILE_SLUG
    ).strip()
    try:
        name = resolve_profile_for(principal, wanted)
        if requested:
            # An explicit unknown profile must not silently fall back to the default.
            profile_manager.load_all_if_stale()
            if profile_manager.get_profile(name) is None:
                raise ProfileNotFoundError(name, [])
        profile = profile_manager.resolve_profile(name)
    except (ProfileAccessDenied, ProfileNotFoundError):
        # Same answer for "does not exist" and "not yours": no profile enumeration.
        raise BridgeError(
            403, "profile_not_allowed", "This profile is not available to the caller."
        )
    if profile_manager.private_profile_owner(profile.slug) is not None:
        from src.access.private_profiles import effective_private_profile

        profile = effective_private_profile(profile, principal)
    profile = await effective_profile_for_user(profile, user_id, tenant)
    return profile.slug, frozenset(str(x) for x in (profile.mcp_servers or []))


async def resolve_bridge_identity(
    auth: ChatAuthIdentity, profile: Optional[str] = None
) -> BridgeIdentity:
    """Map the authenticated request identity to the bridge execution identity.

    This is the only function of the bridge that looks at ``ChatAuthIdentity``.
    Anonymous and ``internal`` (BFF shared-secret) callers are refused: a connection
    always runs with someone's own credentials and permissions, never with a
    shared/default identity. The caller's profile scope is resolved here too.
    """
    raw = (auth.identifier or auth.user_row_id or "").strip()
    if auth.via in ("anonymous", "internal") or not raw:
        raise BridgeError(
            403,
            "authentication_required",
            "A user token or service-account API key is required to use data "
            "connections.",
        )
    user_id = sanitize_user_id(raw)
    tenant = tenant_id()
    profile_slug, servers = await _resolve_profile_scope(user_id, tenant, profile)
    return BridgeIdentity(
        user_id=user_id,
        tenant_id=tenant,
        principal=user_id,
        via=str(auth.via),
        api_key_id=getattr(auth, "api_key_id", None),
        roles=tuple(getattr(auth, "roles", None) or ()),
        profile=profile_slug,
        allowed_servers=servers,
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
    agent path) and is per user and profile, so pooled workers and injected
    credentials are never shared between callers.
    """
    return f"__bridge__{identity.user_id}__{identity.profile}"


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
            sid, (identity.profile, identity.user_id, identity.tenant_id)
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
    _reset_state()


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

    A connection is listed when it exists in the MCP registry, the admin enabled it
    for users AND the caller's profile exposes it (``profile.mcp_servers``). ``usable`` tells whether a call would be attempted now (the user did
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
        # Profile scope: only the servers of the caller's profile (as in chat).
        if slug not in registry or slug not in identity.allowed_servers:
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

    Unknown, removed, not-enabled or out-of-profile connections answer 404 (no
    existence leak);
    a connection the user switched off answers 403; missing per-user credentials
    answer 409 with the URL to connect (same remedy as in chat).
    """
    from src.mcp_manager import mcp_manager
    from src.runtime.mcp_integration_helpers import get_user_mcp_preference_map

    mcp_manager.load_registry()
    config = mcp_manager.get_server_config(slug)
    rows = await _load_rows()
    row = rows.get(slug)
    # A server outside the caller's profile is indistinguishable from a missing one.
    if not config or row is None or slug not in identity.allowed_servers:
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


def _hint(annotations: Any, key: str) -> Optional[bool]:
    """Boolean MCP tool annotation (``readOnlyHint`` ...) from an object or a dict."""
    value = getattr(annotations, key, None)
    if value is None and isinstance(annotations, dict):
        value = annotations.get(key)
    return value if isinstance(value, bool) else None


def _admin_list(conn: Connection, key: str) -> frozenset[str]:
    """A list-valued registry key of the connection as a set (empty when absent)."""
    value = conn.config.get(key)
    if isinstance(value, (list, set, tuple)):
        return frozenset(str(x) for x in value)
    return frozenset()


def bridge_callable(conn: Connection, tool: str, annotations: Any) -> bool:
    """DEFAULT-DENY: a tool may be called through the bridge only when the server
    declares it read-only (``readOnlyHint: true``) or the admin explicitly allow-listed
    it for the bridge (registry key ``bridge_allowed_tools`` of the connection).

    A tool name is never trusted to tell read from write, so unannotated tools and
    tools annotated ``readOnlyHint: false`` are refused unless allow-listed.
    """
    if _hint(annotations, "readOnlyHint") is True:
        return True
    return tool in _admin_list(conn, "bridge_allowed_tools")


def check_tool_allowed(conn: Connection, tool: str, tool_spec: Optional[Any]) -> None:
    """Per-tool gates, identical in spirit to the agent path.

    * the admin ``enabled_tools`` allow-list of the registry entry is enforced;
    * tools not advertised by the server are refused (404);
    * tools that are neither declared read-only nor allow-listed for the bridge are
      refused (:func:`bridge_callable`).
    """
    enabled = conn.config.get("enabled_tools")
    if isinstance(enabled, (list, set, tuple)) and tool not in set(enabled):
        raise BridgeError(
            403, "tool_not_enabled", "This tool is not enabled for the connection."
        )
    if tool_spec is None:
        raise BridgeError(404, "tool_not_found", "Tool not found on this connection.")
    if not bridge_callable(conn, tool, getattr(tool_spec, "annotations", None)):
        raise BridgeError(
            403,
            "tool_not_allowed",
            "This tool is not declared read-only and is not allow-listed for the "
            "data bridge.",
        )


# Reserved URI characters/segments that have no business in a resource identifier.
_MAX_URI_LEN = 2048


def check_resource_uri(conn: Connection, uri: str) -> None:
    """Validate a resource URI before it is sent to the MCP server (403 ``resource_denied``).

    * length-bounded, no control characters;
    * the scheme must be allow-listed: ``AION_DATA_BRIDGE_RESOURCE_SCHEMES`` plus the
      connection's registry key ``bridge_resource_schemes``; ``file`` additionally
      needs ``AION_DATA_BRIDGE_ALLOW_FILE_RESOURCES=1``;
    * no ``..`` path segment (also percent-encoded), which would escape a root;
    * when the connection defines ``bridge_resource_prefixes`` the URI must start with
      one of them.
    """
    denied = BridgeError(403, "resource_denied", "This resource is not available.")
    if (
        not uri
        or len(uri) > _MAX_URI_LEN
        or any(ord(c) < 32 or ord(c) == 127 for c in uri)
    ):
        raise denied
    try:
        parts = urlsplit(uri)
    except ValueError:
        raise denied
    scheme = (parts.scheme or "").lower()
    allowed = default_resource_schemes() | {
        x.lower() for x in _admin_list(conn, "bridge_resource_schemes")
    }
    if scheme == "file":
        if not allow_file_resources():
            raise denied
    elif scheme not in allowed:
        raise denied
    # Decode twice so ``%252e%252e`` cannot smuggle a traversal past the check.
    decoded = unquote(unquote(parts.path or ""))
    if any(seg == ".." for seg in decoded.replace("\\", "/").split("/")):
        raise denied
    prefixes = _admin_list(conn, "bridge_resource_prefixes")
    if prefixes and not any(uri.startswith(p) for p in prefixes):
        raise denied


# ---------------------------------------------------------------------------
# Limits
# ---------------------------------------------------------------------------

# In-process limiter state. It is the AUTHORITATIVE limiter (the backend runs with a
# single worker, see CLAUDE.md): it cannot fail open when Redis is down, whereas
# ``rate_limiter_check`` swallows Redis errors and allows the call. The shared Redis
# counter is still consulted so several backend instances do not each get a full quota.
_rate_hits: Dict[str, tuple[int, int]] = {}
_inflight: Dict[str, int] = {}
_RATE_STATE_MAX = 10_000


def _local_rate_check(key: str, limit: int, window: int) -> Optional[int]:
    """Fixed window in memory; returns ``None`` when allowed, else seconds to retry."""
    now = int(time.time())
    slot = now // window
    if len(_rate_hits) > _RATE_STATE_MAX:
        # Drop windows that already ended so the table cannot grow without bound.
        for k in [k for k, (w, _n) in _rate_hits.items() if w != slot]:
            _rate_hits.pop(k, None)
    w, n = _rate_hits.get(key, (slot, 0))
    if w != slot:
        w, n = slot, 0
    if n >= limit:
        return max(1, (slot + 1) * window - now)
    _rate_hits[key] = (w, n + 1)
    return None


async def enforce_rate_limit(identity: BridgeIdentity) -> None:
    """Fixed-window per-caller limit shared by every bridge endpoint (429)."""
    from src.runtime.redis_client import rate_limiter_check

    limit, window = rate_limit()
    key = f"data_bridge:{identity.tenant_id}:{identity.principal}"
    retry = _local_rate_check(key, limit, window)
    if retry is None:
        try:
            allowed, _rem, reset, _lim = await rate_limiter_check(key, limit, window)
        except Exception:
            # Redis unavailable: the in-process limiter above already applied.
            logger.warning("data bridge: shared rate limiter unavailable")
            allowed, reset = True, 0
        if not allowed:
            retry = max(1, reset - int(time.time()))
    if retry is not None:
        raise BridgeError(
            429,
            "rate_limited",
            "Too many data bridge calls; retry later.",
            {"retry_after": retry},
        )


@asynccontextmanager
async def _concurrency_slot(identity: BridgeIdentity) -> AsyncIterator[None]:
    """Cap the operations a single caller can have in flight (429)."""
    key = f"{identity.tenant_id}:{identity.principal}"
    if _inflight.get(key, 0) >= max_concurrent():
        raise BridgeError(
            429,
            "too_many_concurrent_calls",
            "Too many concurrent data bridge calls; retry later.",
            {"retry_after": 1},
        )
    _inflight[key] = _inflight.get(key, 0) + 1
    try:
        yield
    finally:
        left = _inflight.get(key, 1) - 1
        if left > 0:
            _inflight[key] = left
        else:
            _inflight.pop(key, None)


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
    """Run an MCP coroutine under the call budget (504); recycle a hung worker.

    The budget is the only bound on the UPSTREAM read: the MCP SDK returns whole
    results, so size caps below apply to what is sent back to the caller.
    """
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
            "profile": identity.profile,
            "duration_ms": int((time.monotonic() - started) * 1000),
            "result_bytes": result_bytes,
        },
    )


class _OpState:
    """Mutable outcome of one operation, read by :func:`_audited` when it ends."""

    status = 500
    outcome = "error"
    size = 0


@asynccontextmanager
async def _audited(
    identity: BridgeIdentity, operation: str, slug: str, tool: Optional[str] = None
) -> AsyncIterator[_OpState]:
    """Run one operation under the rate/concurrency limits and ALWAYS audit it.

    Denials (limits, policy, upstream errors) are audited exactly like successes,
    on discovery paths as well as on tool calls and resource reads.
    """
    state = _OpState()
    started = time.monotonic()
    try:
        await enforce_rate_limit(identity)
        async with _concurrency_slot(identity):
            yield state
    except BridgeError as exc:
        state.status, state.outcome = exc.status, exc.code
        raise
    finally:
        await audit(
            identity,
            operation,
            slug,
            tool=tool,
            outcome=state.outcome,
            status=state.status,
            started=started,
            result_bytes=state.size,
        )


# ---------------------------------------------------------------------------
# Operations used by the router
# ---------------------------------------------------------------------------


class _TtlCache:
    """Tiny bounded TTL cache (insertion-ordered eviction) for discovery results."""

    def __init__(self, ttl: float, max_entries: int) -> None:
        self.ttl = ttl
        self.max_entries = max_entries
        self._data: Dict[Any, tuple[float, Any]] = {}

    def get(self, key: Any) -> Any:
        hit = self._data.get(key)
        if hit and time.monotonic() - hit[0] < self.ttl:
            return hit[1]
        self._data.pop(key, None)
        return None

    def put(self, key: Any, value: Any) -> None:
        now = time.monotonic()
        if len(self._data) >= self.max_entries:
            # Expired entries first, then the oldest, so the cache stays bounded.
            for k in [k for k, (t, _v) in self._data.items() if now - t >= self.ttl]:
                self._data.pop(k, None)
            while len(self._data) >= self.max_entries:
                self._data.pop(next(iter(self._data)))
        self._data[key] = (now, value)

    def clear(self) -> None:
        self._data.clear()


# A call needs the tool list to validate the tool and read its annotations, and a
# resource read needs the advertised URIs; discovery is not free for ephemeral (SSE)
# servers. Keyed by (tenant, user, profile, slug).
_CACHE_TTL_SEC = 30.0
_CACHE_MAX_ENTRIES = 256
_tools_cache = _TtlCache(_CACHE_TTL_SEC, _CACHE_MAX_ENTRIES)
_resources_cache = _TtlCache(_CACHE_TTL_SEC, _CACHE_MAX_ENTRIES)

# Discovery responses are bounded so a hostile/huge server cannot flood the caller.
_MAX_LIST_ITEMS = 500
_MAX_DESCRIPTION_CHARS = 2000


def _reset_state() -> None:
    """Forget caches and limiter counters (tests, gateway swap)."""
    _tools_cache.clear()
    _resources_cache.clear()
    _rate_hits.clear()
    _inflight.clear()


async def _tools(identity: BridgeIdentity, slug: str) -> List[Any]:
    """Tool specs of a connection for this caller (cached briefly)."""
    key = (identity.tenant_id, identity.user_id, identity.profile, slug)
    hit = _tools_cache.get(key)
    if hit is not None:
        return hit
    res = await _with_timeout(_gateway.list_tools(identity, slug), identity, slug)
    tools = list(getattr(res, "tools", None) or [])
    _tools_cache.put(key, tools)
    return tools


async def _resources(identity: BridgeIdentity, slug: str) -> List[Any]:
    """Resource descriptors of a connection for this caller (cached briefly)."""
    key = (identity.tenant_id, identity.user_id, identity.profile, slug)
    hit = _resources_cache.get(key)
    if hit is not None:
        return hit
    res = await _with_timeout(_gateway.list_resources(identity, slug), identity, slug)
    items = list(getattr(res, "resources", None) or [])
    _resources_cache.put(key, items)
    return items


def _visible_tools(conn: Connection, tools: List[Any]) -> List[Any]:
    """Apply the admin allow-list to a tool listing."""
    enabled = conn.config.get("enabled_tools")
    if isinstance(enabled, (list, set, tuple)):
        allowed = set(enabled)
        return [t for t in tools if t.name in allowed]
    return tools


def _schema(schema: Any) -> Dict[str, Any]:
    """JSON-schema dict from an MCP tool schema (pydantic model or dict)."""
    if hasattr(schema, "model_dump"):
        return schema.model_dump()
    return schema if isinstance(schema, dict) else {"type": "object", "properties": {}}


async def op_list_connections(identity: BridgeIdentity) -> Dict[str, Any]:
    """Audited listing of the connections available to the caller."""
    async with _audited(identity, "list_connections", "*") as op:
        body = {"connections": await list_connections(identity)}
        op.status, op.outcome = 200, "ok"
        return body


async def op_list_tools(identity: BridgeIdentity, slug: str) -> Dict[str, Any]:
    """Build-time discovery of the tools (name, description, JSON schema)."""
    async with _audited(identity, "list_tools", slug) as op:
        conn = await resolve_connection(identity, slug)
        tools = _visible_tools(conn, await _tools(identity, slug))
        body = {
            "server_slug": slug,
            "tools": [
                {
                    "name": t.name,
                    "description": (getattr(t, "description", None) or "")[
                        :_MAX_DESCRIPTION_CHARS
                    ],
                    "input_schema": _schema(getattr(t, "inputSchema", None)),
                    "read_only": _hint(getattr(t, "annotations", None), "readOnlyHint")
                    is True,
                    # Whether the bridge would accept a call (default-deny policy).
                    "callable": bridge_callable(
                        conn, t.name, getattr(t, "annotations", None)
                    ),
                }
                for t in tools[:_MAX_LIST_ITEMS]
            ],
            "truncated": len(tools) > _MAX_LIST_ITEMS,
        }
        op.status, op.outcome = 200, "ok"
        return body


def _resource_listed_ok(conn: Connection, uri: str) -> bool:
    """True when ``uri`` passes :func:`check_resource_uri` (used to filter listings)."""
    try:
        check_resource_uri(conn, uri)
        return True
    except BridgeError:
        return False


async def op_list_resources(identity: BridgeIdentity, slug: str) -> Dict[str, Any]:
    """Build-time discovery of the resources the bridge would let the caller read."""
    async with _audited(identity, "list_resources", slug) as op:
        conn = await resolve_connection(identity, slug)
        listed = [
            r
            for r in await _resources(identity, slug)
            if _resource_listed_ok(conn, str(r.uri))
        ]
        body = {
            "server_slug": slug,
            "resources": [
                {
                    "uri": str(r.uri),
                    "name": getattr(r, "name", None),
                    "description": (getattr(r, "description", None) or "")[
                        :_MAX_DESCRIPTION_CHARS
                    ]
                    or None,
                    "mime_type": getattr(r, "mimeType", None),
                }
                for r in listed[:_MAX_LIST_ITEMS]
            ],
            "truncated": len(listed) > _MAX_LIST_ITEMS,
        }
        op.status, op.outcome = 200, "ok"
        return body


async def op_call_tool(
    identity: BridgeIdentity, slug: str, tool: str, arguments: Dict[str, Any]
) -> Dict[str, Any]:
    """Call one tool with the caller's own credentials; return capped JSON content."""
    from src.runtime.mcp_tool_args import prepare_mcp_tool_arguments

    async with _audited(identity, "tool_call", slug, tool=tool) as op:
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
        budget = max_result_bytes()
        body = serialize_content(getattr(res, "content", None), budget)
        body["is_error"] = bool(getattr(res, "isError", False))
        structured = getattr(res, "structuredContent", None)
        if structured is not None:
            # structuredContent shares the SAME byte budget as the text content: it
            # is dropped (and flagged) rather than returned unbounded.
            used = sum(
                len(b["text"].encode("utf-8")) for b in body["content"] if "text" in b
            )
            blob = json.dumps(structured, default=str)
            if len(blob.encode("utf-8")) <= budget - used:
                body["structured_content"] = structured
            else:
                body["structured_content_omitted"] = True
                body["truncated"] = True
        op.size = len(json.dumps(body, default=str).encode("utf-8"))
        op.status = 200
        op.outcome = "tool_error" if body["is_error"] else "ok"
        return body


async def op_read_resource(
    identity: BridgeIdentity, slug: str, uri: str, offset: int = 0
) -> Dict[str, Any]:
    """Read a resource; text is returned from ``offset`` and capped (paged reads).

    The URI must pass :func:`check_resource_uri` AND be one the server advertises
    (``resources/list``), so callers cannot probe arbitrary locations of a server.
    """
    async with _audited(identity, "read_resource", slug) as op:
        conn = await resolve_connection(identity, slug)
        check_resource_uri(conn, uri)
        if uri not in {str(r.uri) for r in await _resources(identity, slug)}:
            raise BridgeError(403, "resource_denied", "This resource is not available.")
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
        op.size = len(json.dumps(body, default=str).encode("utf-8"))
        op.status, op.outcome = 200, "ok"
        return body
