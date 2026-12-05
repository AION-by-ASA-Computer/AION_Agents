"""Data bridge REST API (issue #201): ``/v1/connections``.

Lets a user or a service account (API key) discover and call the MCP connections
they may use, outside of a chat turn. Everything is executed with the credentials
and permissions of the caller; policy, limits and audit live in
``src/runtime/data_bridge.py`` (this module only does HTTP <-> domain mapping).

Access is deny-by-default: API keys need ``connections:read`` (discovery, resource
reads) or ``connections:call`` (tool execution); chat tokens act as the user.
See ``docs/mcp/data-bridge.md``.
"""

from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from src.api.auth.scopes import Scope
from src.api.auth_login import ChatAuthIdentity, require_chat_scope
from src.runtime import data_bridge as bridge

router = APIRouter(prefix="/connections", tags=["data-bridge"])

_read = require_chat_scope(Scope.CONNECTIONS_READ)
_call = require_chat_scope(Scope.CONNECTIONS_CALL)


class ToolCallBody(BaseModel):
    """Body of ``POST /v1/connections/{slug}/tools/{tool}/call``."""

    arguments: Dict[str, Any] = Field(default_factory=dict)


def _identity(auth: ChatAuthIdentity) -> bridge.BridgeIdentity:
    """Resolve the execution identity; 404 when the feature is switched off."""
    if not bridge.bridge_enabled():
        raise HTTPException(status_code=404, detail="Not Found")
    try:
        return bridge.resolve_bridge_identity(auth)
    except bridge.BridgeError as exc:
        raise _http(exc)


def _http(exc: bridge.BridgeError) -> HTTPException:
    """Translate a domain error into the HTTP error served to the client."""
    headers = (
        {"Retry-After": str(exc.extra.get("retry_after", 1))}
        if exc.status == 429
        else None
    )
    return HTTPException(
        status_code=exc.status, detail=exc.to_detail(), headers=headers
    )


@router.get("")
async def list_connections(
    auth: ChatAuthIdentity = Depends(_read),
) -> Dict[str, Any]:
    """MCP connections available to the caller."""
    identity = _identity(auth)
    try:
        await bridge.enforce_rate_limit(identity)
        return {"connections": await bridge.list_connections(identity)}
    except bridge.BridgeError as exc:
        raise _http(exc)


@router.get("/{slug}/tools")
async def list_tools(
    slug: str, auth: ChatAuthIdentity = Depends(_read)
) -> Dict[str, Any]:
    """Tool descriptions and JSON schemas of a connection (build-time discovery)."""
    identity = _identity(auth)
    try:
        return await bridge.op_list_tools(identity, slug)
    except bridge.BridgeError as exc:
        raise _http(exc)


@router.get("/{slug}/resources")
async def list_resources(
    slug: str, auth: ChatAuthIdentity = Depends(_read)
) -> Dict[str, Any]:
    """Resources exposed by a connection."""
    identity = _identity(auth)
    try:
        return await bridge.op_list_resources(identity, slug)
    except bridge.BridgeError as exc:
        raise _http(exc)


@router.get("/{slug}/resources/read")
async def read_resource(
    slug: str,
    uri: str = Query(..., min_length=1, max_length=2048),
    offset: int = Query(0, ge=0, description="Byte offset for paged reads."),
    auth: ChatAuthIdentity = Depends(_read),
) -> Dict[str, Any]:
    """Read one resource (text is capped; ``truncated`` + ``offset`` page it)."""
    identity = _identity(auth)
    try:
        return await bridge.op_read_resource(identity, slug, uri, offset)
    except bridge.BridgeError as exc:
        raise _http(exc)


@router.post("/{slug}/tools/{tool}/call")
async def call_tool(
    slug: str,
    tool: str,
    body: ToolCallBody,
    auth: ChatAuthIdentity = Depends(_call),
) -> Dict[str, Any]:
    """Execute a tool with the caller's credentials (audited, rate limited)."""
    identity = _identity(auth)
    try:
        return await bridge.op_call_tool(identity, slug, tool, body.arguments)
    except bridge.BridgeError as exc:
        raise _http(exc)
