"""ASGI middleware that feeds the audit chain from HTTP requests.

Two jobs, for every request:

1. Open the request audit context (``context``): client IP, user agent and,
   once authenticated, the user. Events written by endpoints during the request
   (``record_admin_action``) pick these details up.
2. After a **successful** (2xx) change, record a generic event when the endpoint
   did not record an explicit one:
   - every ``POST``/``PUT``/``PATCH``/``DELETE`` under ``/admin/*`` (admin panel:
     settings, providers, permissions, users, MCP, ...) -> ``admin.change`` with
     method, route template and path parameters. Nothing escapes the history
     even where no explicit event exists;
   - the chat actions listed in ``CHAT_ACTIONS`` (private profiles, projects)
     -> a named event (``user_profile.create``, ``project.create``, ...) with
     the slug / id / name read from the JSON response.

Request bodies are never recorded (they may hold secrets); responses are read
only for ``CHAT_ACTIONS`` and only their scalar identifiers. Installed in
``src/api/main.py``. See ``docs/security/audit-chain.md``.
"""

from __future__ import annotations

import json
import logging
import os
from typing import Any, Dict, Optional, Tuple

from . import context

logger = logging.getLogger("aion.audit_chain.middleware")

_MUTATING = {"POST", "PUT", "PATCH", "DELETE"}

# Chat endpoints recorded by name, keyed by (module, function) of the endpoint so
# that the /v1/me/profiles and /v1/me/agents aliases map to the same event.
CHAT_ACTIONS: Dict[Tuple[str, str], str] = {
    ("src.api.v1.me_profiles", "create_my_profile"): "user_profile.create",
    ("src.api.v1.me_profiles", "update_my_profile"): "user_profile.update",
    ("src.api.v1.me_profiles", "delete_my_profile"): "user_profile.delete",
    ("src.api.v1.me_profiles", "duplicate_profile"): "user_profile.duplicate",
    ("src.api.v1.projects", "create_project"): "project.create",
    ("src.api.v1.projects", "patch_project"): "project.update",
    ("src.api.v1.projects", "delete_project"): "project.delete",
    ("src.api.v1.projects", "put_soul"): "project.soul_update",
    # Project files now live in the hidden project dataset (plan §16/§19):
    # the old upload_document/delete_document endpoints were removed and
    # replaced by upload_project_file/delete_project_file.
    ("src.api.v1.projects", "upload_project_file"): "project.document_add",
    ("src.api.v1.projects", "delete_project_file"): "project.document_delete",
    (
        "src.api.v1.projects",
        "put_project_model_settings",
    ): "project.model_settings_update",
    ("src.api.v1.projects", "add_member"): "project.member_add",
    ("src.api.v1.projects", "set_member_role"): "project.member_role",
    ("src.api.v1.projects", "remove_member"): "project.member_remove",
    ("src.api.v1.projects", "transfer_owner"): "project.owner_transfer",
}

# Admin routes not recorded as changes: the audit pages themselves (verifying
# or exporting the chain must not grow it).
_ADMIN_SKIP_PREFIXES = ("/admin/audit-chain",)

# Identifiers copied from a chat action's JSON response (scalars only).
_RESPONSE_KEYS = (
    "id",
    "slug",
    "name",
    "display_name",
    "user_id",
    "role",
    "owner_user_id",
)
_MAX_CAPTURE = 64 * 1024


def _header(scope, name: bytes) -> Optional[str]:
    for key, value in scope.get("headers") or []:
        if key == name:
            return value.decode("latin-1")
    return None


def _client_ip(scope) -> Optional[str]:
    """First ``X-Forwarded-For`` hop (Caddy in front), else the socket peer.

    Same convention as the other IP-based checks of the API.
    """
    fwd = (_header(scope, b"x-forwarded-for") or "").split(",")[0].strip()
    if fwd:
        return fwd[:64]
    client = scope.get("client")
    return client[0] if client else None


def _app_path(scope) -> str:
    """Request path without the ASGI root path (as seen by the routers)."""
    path = scope.get("path") or ""
    root = scope.get("root_path") or ""
    return path[len(root) :] if root and path.startswith(root) else path


def _chat_action(scope) -> Optional[str]:
    endpoint = scope.get("endpoint")
    if endpoint is None:
        return None
    return CHAT_ACTIONS.get(
        (getattr(endpoint, "__module__", ""), getattr(endpoint, "__name__", ""))
    )


def _identifiers(body: bytes) -> Dict[str, Any]:
    """Scalar identifiers of a JSON response (empty when not JSON or too large)."""
    try:
        data = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {
        k: data[k]
        for k in _RESPONSE_KEYS
        if k in data and isinstance(data[k], (str, int, float, bool))
    }


class AuditChainMiddleware:
    """Pure ASGI middleware (no ``BaseHTTPMiddleware``: streaming responses pass untouched)."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        method = scope.get("method", "GET")
        path = _app_path(scope)
        token = context.open_request(
            client_ip=_client_ip(scope), user_agent=_header(scope, b"user-agent")
        )
        ctx = context.current()
        status: Dict[str, Any] = {"code": None}
        captured = bytearray()
        # Response bodies are needed only for the named chat actions; the endpoint
        # is known only after routing, so the check happens per body chunk.
        capture = {"on": None}

        async def _send(message) -> None:
            if message["type"] == "http.response.start":
                status["code"] = message.get("status")
            elif message["type"] == "http.response.body":
                if capture["on"] is None:
                    capture["on"] = (
                        method in _MUTATING and _chat_action(scope) is not None
                    )
                if capture["on"] and len(captured) < _MAX_CAPTURE:
                    captured.extend(
                        message.get("body", b"")[: _MAX_CAPTURE - len(captured)]
                    )
            await send(message)

        try:
            await self.app(scope, receive, _send)
        finally:
            context.close_request(token)
        code = status["code"] or 0
        if method not in _MUTATING or not (200 <= code < 300) or ctx is None:
            return
        try:
            await self._record(scope, method, path, code, ctx, bytes(captured))
        except Exception as e:  # never break a response that was already sent
            logger.warning("audit middleware failed for %s %s: %s", method, path, e)

    async def _record(
        self, scope, method: str, path: str, code: int, ctx, body: bytes
    ) -> None:
        """Write the generic event of a successful change (see module docstring)."""
        from src.audit_chain.store import append, note_write_failure

        tenant = (os.getenv("AION_DEFAULT_TENANT_ID") or "default").strip()
        route = scope.get("route")
        template = getattr(route, "path", None) or path
        params = {k: str(v) for k, v in (scope.get("path_params") or {}).items()}
        chat_op = _chat_action(scope)
        if chat_op:
            ids = _identifiers(body)
            resource_id = (
                str(params.get("slug") or ids.get("slug") or ids.get("id") or "")
                or None
            )
            operation, resource_type = chat_op, chat_op.split(".", 1)[0]
            payload: Dict[str, Any] = {
                "route": template,
                "status": code,
                **params,
                **ids,
            }
        elif path.startswith("/admin/") and not path.startswith(_ADMIN_SKIP_PREFIXES):
            if ctx.get("explicit"):
                return
            parts = [p for p in template.split("/") if p]
            operation = "admin.change"
            resource_type = parts[1] if len(parts) > 1 else "admin"
            resource_id = "/".join(params.values()) or None
            payload = {"method": method, "route": template, "status": code}
            if params:
                payload["params"] = params
        else:
            return
        try:
            await append(
                tenant_id=tenant,
                actor=None,
                operation=operation,
                resource_type=resource_type,
                resource_id=resource_id,
                payload=payload,
                request=ctx,
            )
        except Exception as e:
            note_write_failure(operation, e)
            raise
