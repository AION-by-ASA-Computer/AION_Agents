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

import json
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field, ValidationError

from src.api.auth.scopes import Scope
from src.api.auth_login import ChatAuthIdentity, require_chat_scope
from src.runtime import data_bridge as bridge

router = APIRouter(prefix="/connections", tags=["data-bridge"])

_read = require_chat_scope(Scope.CONNECTIONS_READ)
_call = require_chat_scope(Scope.CONNECTIONS_CALL)


class ToolCallBody(BaseModel):
    """Body of ``POST /v1/connections/{slug}/tools/{tool}/call``."""

    arguments: Dict[str, Any] = Field(default_factory=dict)


async def _identity(
    auth: ChatAuthIdentity, profile: Optional[str] = None
) -> bridge.BridgeIdentity:
    """Resolve the execution identity; 404 when the feature is switched off.

    ``profile`` optionally selects one of the caller's agent profiles (default: the
    deployment default); a profile the caller may not use is refused (403).
    """
    if not bridge.bridge_enabled():
        raise HTTPException(status_code=404, detail="Not Found")
    try:
        return await bridge.resolve_bridge_identity(auth, profile)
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


async def _read_call_body(request: Request) -> ToolCallBody:
    """Read and validate the call body WITHOUT buffering more than the argument cap.

    Declared as a manual read (instead of a pydantic body parameter) because FastAPI
    would buffer and parse the whole body before the handler runs, i.e. before any
    size limit could apply. Oversized bodies are refused (413) from ``Content-Length``
    or, for chunked uploads, as soon as the cap is crossed.
    """
    limit = bridge.max_argument_bytes() + 4096  # envelope: {"arguments": ...}
    too_large = HTTPException(
        status_code=413,
        detail={
            "code": "arguments_too_large",
            "message": f"Request body exceeds {limit} bytes.",
        },
    )
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > limit:
        raise too_large
    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > limit:
            raise too_large
        chunks.append(chunk)
    raw = b"".join(chunks)
    if not raw.strip():
        return ToolCallBody()
    try:
        return ToolCallBody.model_validate(json.loads(raw))
    except (ValueError, ValidationError):
        raise HTTPException(
            status_code=422,
            detail={"code": "invalid_body", "message": "Invalid JSON body."},
        )


_PROFILE_Q = Query(
    None, max_length=128, description="Agent profile to act under (default profile)."
)


@router.get("")
async def list_connections(
    profile: Optional[str] = _PROFILE_Q,
    auth: ChatAuthIdentity = Depends(_read),
) -> Dict[str, Any]:
    """MCP connections available to the caller (within its profile)."""
    identity = await _identity(auth, profile)
    try:
        return await bridge.op_list_connections(identity)
    except bridge.BridgeError as exc:
        raise _http(exc)


@router.get("/{slug}/tools")
async def list_tools(
    slug: str,
    profile: Optional[str] = _PROFILE_Q,
    auth: ChatAuthIdentity = Depends(_read),
) -> Dict[str, Any]:
    """Tool descriptions and JSON schemas of a connection (build-time discovery)."""
    identity = await _identity(auth, profile)
    try:
        return await bridge.op_list_tools(identity, slug)
    except bridge.BridgeError as exc:
        raise _http(exc)


@router.get("/{slug}/resources")
async def list_resources(
    slug: str,
    profile: Optional[str] = _PROFILE_Q,
    auth: ChatAuthIdentity = Depends(_read),
) -> Dict[str, Any]:
    """Resources exposed by a connection (only those the bridge lets the caller read)."""
    identity = await _identity(auth, profile)
    try:
        return await bridge.op_list_resources(identity, slug)
    except bridge.BridgeError as exc:
        raise _http(exc)


@router.get("/{slug}/resources/read")
async def read_resource(
    slug: str,
    uri: str = Query(..., min_length=1, max_length=2048),
    offset: int = Query(0, ge=0, description="Byte offset for paged reads."),
    profile: Optional[str] = _PROFILE_Q,
    auth: ChatAuthIdentity = Depends(_read),
) -> Dict[str, Any]:
    """Read one resource (text is capped; ``truncated`` + ``offset`` page it)."""
    identity = await _identity(auth, profile)
    try:
        return await bridge.op_read_resource(identity, slug, uri, offset)
    except bridge.BridgeError as exc:
        raise _http(exc)


@router.post("/{slug}/tools/{tool}/call")
async def call_tool(
    slug: str,
    tool: str,
    request: Request,
    profile: Optional[str] = _PROFILE_Q,
    auth: ChatAuthIdentity = Depends(_call),
) -> Dict[str, Any]:
    """Execute a tool with the caller's credentials (audited, rate limited).

    Body: ``{"arguments": {...}}`` (size-capped before parsing, see
    :func:`_read_call_body`). Auth and profile checks run BEFORE the body is read.
    """
    identity = await _identity(auth, profile)
    body = await _read_call_body(request)
    try:
        return await bridge.op_call_tool(identity, slug, tool, body.arguments)
    except bridge.BridgeError as exc:
        raise _http(exc)
