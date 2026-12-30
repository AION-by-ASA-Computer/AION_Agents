"""Visibility, public share links and public read-only chat endpoints.

Two route families live here:

- **Owner API** mounted under ``/chat-ui`` (authenticated chat token or API
  key with conversation scopes): change a project chat's visibility and
  create / inspect / rotate / revoke a public read-only link. Only the
  conversation owner may call them; collaborators get
  ``403 conversation_owner_only``.
- **Public API** under ``/v1/public/shares/{token}`` (no auth): snapshot of
  the visible transcript and an SSE live feed, sanitized to never expose
  internal/plan messages, reasoning, tool steps, files, user ids/emails or
  internal metadata. Links are revocable and may expire; revocation closes
  open public streams on the next check.

Tokens are ``<random-id>.<HMAC-SHA256(id)>``: only the id is stored in
``conversation_share_links``, so a database leak cannot be replayed as a valid
link and no secret/token is ever written to logs or audit payloads.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import logging
import os
import secrets
import time
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone
from typing import Any, Deque, Dict, List, Optional, Tuple
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import select, update
from sse_starlette.sse import EventSourceResponse

from src.access.conversations import (
    VISIBILITIES,
    VISIBILITY_PRIVATE,
    VISIBILITY_PROJECT,
    get_conversation_access,
    resolve_conversation_access,
)
from src.api.auth.scopes import Scope
from src.api.ownership import chat_user_id_scope
from src.data.engine import get_async_session_maker
from src.data.ids import new_uuid7_str
from src.data.message_roles import (
    is_empty_technical_message,
    is_ui_visible_role,
    looks_like_internal_content,
    looks_like_raw_plan_content,
    normalize_message_role,
)
from src.data.models import Conversation, ConversationShareLink, Message, Project
from src.identity import sanitize_user_id
from src.runtime.conversation_events import conversation_events

logger = logging.getLogger("aion.api.chat_sharing")

router = APIRouter(prefix="/chat-ui", tags=["chat-ui-sharing"])
public_router = APIRouter(prefix="/v1/public/shares", tags=["public-shares"])

_MAX_EXPIRES_DAYS = 365


def _tenant() -> str:
    return (os.getenv("AION_DEFAULT_TENANT_ID") or "default").strip() or "default"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _require_unified() -> None:
    if os.getenv("AION_UNIFIED_DB", "1").lower() not in ("1", "true", "yes"):
        raise HTTPException(503, detail="Unified DB disabled")


# --- token signing ---------------------------------------------------------------------


def _share_secret() -> bytes:
    """HMAC key for public share tokens.

    Dedicated ``AION_SHARE_LINK_SECRET`` when set; otherwise derived with
    domain separation from the chat auth secret. In development the existing
    insecure fallback is kept so local links work, with a one-time warning.
    """
    dedicated = (os.getenv("AION_SHARE_LINK_SECRET") or "").strip()
    if dedicated:
        return dedicated.encode("utf-8")
    base = (os.getenv("AION_CHAT_AUTH_SECRET") or "").strip()
    if not base:
        logger.warning(
            "AION_SHARE_LINK_SECRET/AION_CHAT_AUTH_SECRET unset: using insecure "
            "development secret for public share links"
        )
        base = "aion-share-link-dev-insecure"
    return hashlib.sha256(("aion-share-link:v1:" + base).encode("utf-8")).digest()


def _sign_share_id(share_id: str) -> str:
    return hmac.new(
        _share_secret(),
        ("aion-share-link:v1:" + share_id).encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def make_share_token(share_id: str) -> str:
    """Opaque public token for a stored share row id."""
    return f"{share_id}.{_sign_share_id(share_id)}"


def parse_share_token(token: str) -> Optional[str]:
    """Return the share id when token signature is valid, else None."""
    raw = (token or "").strip()
    if "." not in raw:
        return None
    share_id, sig = raw.rsplit(".", 1)
    if not share_id or not sig or len(share_id) > 64 or len(sig) > 128:
        return None
    expected = _sign_share_id(share_id)
    if not hmac.compare_digest(expected, sig):
        return None
    return share_id


async def _share_status(row: ConversationShareLink) -> bool:
    if row.revoked_at is not None:
        return False
    if row.expires_at is not None:
        exp = row.expires_at
        if exp.tzinfo is None:
            exp = exp.replace(tzinfo=timezone.utc)
        if exp <= _now():
            return False
    return True


async def _active_link_for(conversation_id: str) -> Optional[ConversationShareLink]:
    async with get_async_session_maker()() as session:
        rows = (
            (
                await session.execute(
                    select(ConversationShareLink)
                    .where(
                        ConversationShareLink.conversation_id == conversation_id,
                        ConversationShareLink.revoked_at.is_(None),
                    )
                    .order_by(ConversationShareLink.created_at.desc())
                )
            )
            .scalars()
            .all()
        )
    for row in rows:
        if await _share_status(row):
            return row
    return None


async def _load_public_share(
    token: str,
) -> Tuple[Optional[ConversationShareLink], Optional[Conversation]]:
    """Validate token and load active share + conversation (None if invalid)."""
    share_id = parse_share_token(token)
    if not share_id:
        return None, None
    tenant = _tenant()
    async with get_async_session_maker()() as session:
        row = await session.get(ConversationShareLink, share_id)
        if row is None or row.tenant_id != tenant or not await _share_status(row):
            return None, None
        conv = await session.get(Conversation, row.conversation_id)
    if conv is None or conv.tenant_id != tenant:
        return None, None
    return row, conv


# --- owner helpers ---------------------------------------------------------------------


async def _owner_conversation(
    conversation_id: str, user_id: str
) -> Tuple[Conversation, Any]:
    row, access = await get_conversation_access(
        conversation_id, user_id, tenant_id=_tenant()
    )
    if row is None or not access.can_read:
        raise HTTPException(404, "Conversation not found")
    if not access.is_owner:
        raise HTTPException(403, detail={"code": "conversation_owner_only"})
    return row, access


async def _bump_revision(session, row: Conversation) -> int:
    row.revision = int(getattr(row, "revision", 0) or 0) + 1
    session.add(row)
    return row.revision


def _share_link_payload(row: ConversationShareLink) -> Dict[str, Any]:
    token = make_share_token(row.id)
    expires = row.expires_at
    if expires is not None:
        expires = expires.isoformat()
    created = row.created_at.isoformat() if row.created_at else None
    return {
        "active": True,
        "share_id": row.id,
        "token": token,
        "path": f"/share/{token}",
        "url": f"/share/{quote(token, safe='.')}",
        "created_at": created,
        "expires_at": expires,
        "include_files": False,
    }


# --- owner API -------------------------------------------------------------------------


class VisibilityBody(BaseModel):
    visibility: str = Field(..., max_length=16)


@router.patch("/conversations/{conv_id}/visibility")
async def update_conversation_visibility(
    conv_id: str,
    body: VisibilityBody,
    user_id: str = Depends(chat_user_id_scope(Scope.CONVERSATIONS_WRITE)),
):
    """Set a project chat's visibility (owner only).

    ``private`` returns the chat to owner-only access immediately; ``project``
    exposes it (past and future messages, live) to every member of the chat's
    project. Classic chats (no ``project_id``) cannot be shared with a project.
    """
    _require_unified()
    row, access = await _owner_conversation(conv_id, user_id)
    from src.projects.overview import is_overview_metadata

    if is_overview_metadata(row.metadata_json):
        raise HTTPException(409, detail={"code": "overview_chat_private"})
    target = (body.visibility or "").strip().lower()
    if target not in VISIBILITIES:
        raise HTTPException(422, detail={"code": "invalid_visibility"})
    if target == VISIBILITY_PROJECT:
        if row.project_id is None:
            raise HTTPException(409, detail={"code": "not_a_project_chat"})
        # The owner must still be a member of the active project (and have the
        # projects chat feature) to share a chat into it.
        from src.access.policy import can_use_feature
        from src.access.principal import load_principal_for
        from src.projects import service as projects_service

        principal = await load_principal_for(user_id, _tenant())
        project = await projects_service.get_project(row.project_id)
        if (
            project is None
            or project.archived_at is not None
            or project.tenant_id != _tenant()
            or not can_use_feature(principal, projects_service.FEATURE_PROJECTS)
            or not await projects_service.can_access(principal, project)
        ):
            raise HTTPException(403, detail={"code": "project_not_member"})
    previous = getattr(row, "visibility", VISIBILITY_PRIVATE) or VISIBILITY_PRIVATE
    if previous == target:
        return {
            "id": row.id,
            "visibility": target,
            "revision": int(getattr(row, "revision", 0) or 0),
        }
    async with get_async_session_maker()() as session:
        db_row = await session.get(Conversation, conv_id)
        if db_row is None:
            raise HTTPException(404, "Conversation not found")
        db_row.visibility = target
        if target == VISIBILITY_PROJECT:
            db_row.shared_at = _now()
            db_row.shared_by_user_id = user_id
        else:
            db_row.shared_by_user_id = user_id
        rev = await _bump_revision(session, db_row)
        updated_at = _now()
        db_row.updated_at = updated_at
        await session.commit()
        title = db_row.title
    await conversation_events.publish(
        conv_id,
        "conversation_updated",
        {
            "title": title,
            "visibility": target,
            "updated_at": updated_at.isoformat(),
            "revision": rev,
        },
        actor=user_id,
        revision=rev,
    )
    return {"id": conv_id, "visibility": target, "revision": rev}


@router.get("/conversations/{conv_id}/share-link")
async def get_share_link(
    conv_id: str,
    user_id: str = Depends(chat_user_id_scope(Scope.CONVERSATIONS_READ)),
):
    """Status of the active public link (owner only); never reveals revoked links."""
    _require_unified()
    row, _access = await _owner_conversation(conv_id, user_id)
    link = await _active_link_for(row.id)
    if link is None:
        return {"active": False}
    return _share_link_payload(link)


class ShareLinkCreateBody(BaseModel):
    expires_in_days: Optional[int] = Field(default=None, ge=0, le=_MAX_EXPIRES_DAYS)


@router.post("/conversations/{conv_id}/share-link", status_code=201)
async def create_share_link(
    conv_id: str,
    body: Optional[ShareLinkCreateBody] = None,
    user_id: str = Depends(chat_user_id_scope(Scope.CONVERSATIONS_WRITE)),
):
    """Create or rotate the public read-only link of a chat (owner only).

    Rotating revokes the previous active links atomically. ``expires_in_days``
    null/0 = no expiry; 1..365 days otherwise. The token is returned only to
    the owner and is never logged.
    """
    _require_unified()
    row, _access = await _owner_conversation(conv_id, user_id)
    if not _access.can_share:  # project assistant chats are never published
        raise HTTPException(409, detail={"code": "overview_chat_private"})
    body = body or ShareLinkCreateBody()
    days = body.expires_in_days or 0
    expires_at = _now() + timedelta(days=days) if days > 0 else None
    share_id = secrets.token_urlsafe(18)
    async with get_async_session_maker()() as session:
        await session.execute(
            update(ConversationShareLink)
            .where(
                ConversationShareLink.conversation_id == row.id,
                ConversationShareLink.revoked_at.is_(None),
            )
            .values(revoked_at=_now())
        )
        link = ConversationShareLink(
            id=share_id,
            conversation_id=row.id,
            tenant_id=_tenant(),
            created_by_user_id=sanitize_user_id(user_id),
            expires_at=expires_at,
            include_files=False,
        )
        session.add(link)
        db_row = await session.get(Conversation, row.id)
        rev = 0
        if db_row is not None:
            rev = await _bump_revision(session, db_row)
            db_row.updated_at = _now()
        await session.commit()
        await session.refresh(link)
        payload = _share_link_payload(link)
    from src.data.audit import record_admin_action

    await record_admin_action(
        tenant_id=_tenant(),
        actor=user_id,
        operation="conversation.share_link.create",
        resource_type="conversation",
        resource_id=row.id,
        payload={"share_id": share_id, "expires_at": payload.get("expires_at")},
    )
    await conversation_events.publish(
        conv_id,
        "share_link_changed",
        {"active": True, "expires_at": payload.get("expires_at")},
        actor=user_id,
        revision=rev or None,
    )
    # The token is only returned here and from GET by the owner; never in events.
    return payload


@router.delete("/conversations/{conv_id}/share-link")
async def revoke_share_link(
    conv_id: str,
    user_id: str = Depends(chat_user_id_scope(Scope.CONVERSATIONS_WRITE)),
):
    """Revoke every active public link of the chat (owner only), effective now."""
    _require_unified()
    row, _access = await _owner_conversation(conv_id, user_id)
    async with get_async_session_maker()() as session:
        res = await session.execute(
            update(ConversationShareLink)
            .where(
                ConversationShareLink.conversation_id == row.id,
                ConversationShareLink.revoked_at.is_(None),
            )
            .values(revoked_at=_now())
        )
        db_row = await session.get(Conversation, row.id)
        rev = 0
        if db_row is not None:
            rev = await _bump_revision(session, db_row)
        await session.commit()
        revoked = int(res.rowcount or 0)
    from src.data.audit import record_admin_action

    await record_admin_action(
        tenant_id=_tenant(),
        actor=user_id,
        operation="conversation.share_link.revoke",
        resource_type="conversation",
        resource_id=row.id,
        payload={"revoked": revoked},
    )
    await conversation_events.publish(
        conv_id,
        "share_link_changed",
        {"active": False},
        actor=user_id,
        revision=rev or None,
    )
    return {"ok": True, "revoked": revoked}


# --- public snapshot / SSE -------------------------------------------------------------


def _public_message_row(row: Message) -> Optional[Dict[str, Any]]:
    """Sanitized public transcript row or None when not publicly visible."""
    nr = normalize_message_role(row.role)
    if nr not in ("user", "assistant"):
        return None
    content = row.content or ""
    if looks_like_internal_content(content) or looks_like_raw_plan_content(content):
        return None
    if is_empty_technical_message(nr, content):
        return None
    if not is_ui_visible_role(nr):
        return None
    return {
        "id": row.id,
        "role": nr,
        "content": content,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


async def _public_snapshot(conv: Conversation) -> Dict[str, Any]:
    async with get_async_session_maker()() as session:
        msgs = (
            (
                await session.execute(
                    select(Message)
                    .where(
                        Message.conversation_id == conv.id,
                        Message.archived_at.is_(None),
                    )
                    .order_by(Message.seq.asc())
                )
            )
            .scalars()
            .all()
        )
        project_name = None
        if conv.project_id is not None:
            project = await session.get(Project, conv.project_id)
            if project is not None:
                project_name = project.name or project.slug
    messages = [m for m in (_public_message_row(r) for r in msgs) if m]
    active = conversation_events.get_active_turn(conv.id)
    active_out = None
    if active:
        chunks = [
            c for c in (_public_chunk(x) for x in (active.get("chunks") or [])) if c
        ]
        active_out = {
            "assistant_message_id": active.get("assistant_message_id"),
            "started_at": active.get("started_at"),
            "chunks": chunks[-500:],
        }
    return {
        "conversation": {
            "title": conv.title,
            "updated_at": conv.updated_at.isoformat() if conv.updated_at else None,
            "project_name": project_name,
        },
        "messages": messages,
        "revision": int(getattr(conv, "revision", 0) or 0),
        "event_seq": conversation_events.current_seq(conv.id),
        "active_turn": active_out,
    }


def _public_chunk(chunk: Any) -> Optional[Dict[str, Any]]:
    """Keep only safe text chunks of a live turn (no tool/reasoning payloads)."""
    if not isinstance(chunk, dict):
        return None
    t = chunk.get("type")
    if t == "token":
        return {"type": "token", "content": str(chunk.get("content") or "")}
    if t == "final":
        return {"type": "final", "text": str(chunk.get("text") or "")}
    if t == "stream_end":
        return {"type": "stream_end"}
    if t == "error":
        return {"type": "error", "content": "Generation error"}
    return None


def _public_event(event: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Map an internal hub event to a sanitized public SSE event."""
    et = str(event.get("type") or "")
    if et == "chunk":
        chunk = _public_chunk(event.get("chunk"))
        if not chunk:
            return None
        return {
            "type": "chunk",
            "event_id": event.get("event_id"),
            "assistant_message_id": event.get("assistant_message_id"),
            "chunk": chunk,
        }
    if et == "turn_started":
        return {
            "type": "turn_started",
            "event_id": event.get("event_id"),
            "assistant_message_id": event.get("assistant_message_id"),
            "user_message_id": event.get("user_message_id"),
            "started_at": event.get("started_at"),
        }
    if et in ("turn_finished", "turn_error", "turn_stopped"):
        return {
            "type": et,
            "event_id": event.get("event_id"),
            "assistant_message_id": event.get("assistant_message_id"),
        }
    if et == "presence":
        return {
            "type": "presence",
            "anonymous_viewers": int(event.get("anonymous_viewers") or 0),
        }
    if et in ("message_created", "message_updated", "message_deleted", "message_rated"):
        return {"type": "reload", "event_id": event.get("event_id")}
    if et in (
        "conversation_updated",
        "conversation_shared",
        "conversation_unshared",
        "fork_created",
        "branch_updated",
        "share_link_changed",
    ):
        return {
            "type": "reload",
            "event_id": event.get("event_id"),
            "revision": event.get("revision"),
        }
    return None


# Simple in-memory rate limit for public endpoints (single worker). Keeps
# memory bounded and protects token probing / snapshot flooding.
_RATE: Dict[str, Deque[float]] = defaultdict(deque)
_RATE_MAX_ENTRIES = 5000


def _rate_limit(key: str, *, limit: int, window_sec: float = 60.0) -> None:
    now = time.monotonic()
    if len(_RATE) > _RATE_MAX_ENTRIES:
        _RATE.clear()
    bucket = _RATE[key]
    while bucket and now - bucket[0] > window_sec:
        bucket.popleft()
    if len(bucket) >= limit:
        raise HTTPException(429, detail={"code": "rate_limited"})
    bucket.append(now)


def _client_key(request: Request, token: str) -> str:
    host = request.headers.get("x-forwarded-for", "").split(",")[0].strip() or (
        request.client.host if request.client else "unknown"
    )
    return f"{host}:{hashlib.sha256(token[:80].encode()).hexdigest()[:16]}"


@public_router.get("/{token}")
async def get_public_share(token: str, request: Request):
    """Public read-only snapshot of a shared chat (no auth, sanitized)."""
    _rate_limit(_client_key(request, token), limit=120, window_sec=60.0)
    row, conv = await _load_public_share(token)
    if row is None or conv is None:
        raise HTTPException(404, detail={"code": "share_not_found"})
    snapshot = await _public_snapshot(conv)
    return JSONResponse(
        snapshot,
        headers={"Cache-Control": "no-store", "X-Robots-Tag": "noindex"},
    )


@public_router.get("/{token}/events")
async def public_share_events(
    token: str,
    request: Request,
    after: Optional[int] = Query(None, ge=0),
):
    """Live read-only SSE feed for a public share link.

    Re-validates the link while the stream is open (revocation/expiry closes
    it); only sanitized public events are forwarded.
    """
    _rate_limit(_client_key(request, token) + ":sse", limit=60, window_sec=60.0)
    row, conv = await _load_public_share(token)
    if row is None or conv is None:
        raise HTTPException(404, detail={"code": "share_not_found"})

    sub, replay, resync = conversation_events.subscribe(conv.id, after=after)
    conversation_id = conv.id
    share_id = row.id

    # Public visitors are anonymous in the presence count and never see names.
    presence_list = conversation_events.join_presence(
        conversation_id,
        sub.connection_id,
        anonymous=True,
        display_name="",
    )
    conversation_events.publish_sync(
        conversation_id,
        "presence",
        {
            "participants": [
                {
                    "user_id": p.get("user_id"),
                    "display_name": p.get("display_name"),
                    "anonymous": bool(p.get("anonymous")),
                }
                for p in presence_list
                if not p.get("anonymous")
            ],
            "anonymous_viewers": sum(1 for p in presence_list if p.get("anonymous")),
        },
    )

    async def _still_valid() -> bool:
        async with get_async_session_maker()() as session:
            link = await session.get(ConversationShareLink, share_id)
            conv_row = await session.get(Conversation, conversation_id)
        return (
            link is not None
            and link.revoked_at is None
            and await _share_status(link)
            and conv_row is not None
            and conv_row.tenant_id == _tenant()
        )

    async def gen():
        try:
            yield {
                "event": "public_share",
                "data": json.dumps(
                    {
                        "type": "hello",
                        "revision": int(getattr(conv, "revision", 0) or 0),
                        "event_seq": conversation_events.current_seq(conversation_id),
                        "resync": bool(resync),
                    }
                ),
            }
            if replay:
                for ev in replay:
                    mapped = _public_event(ev)
                    if mapped:
                        yield {"event": "public_event", "data": json.dumps(mapped)}
            if resync:
                yield {
                    "event": "public_event",
                    "data": json.dumps({"type": "reload"}),
                }
            last_valid_check = time.monotonic()
            while True:
                try:
                    event = await asyncio.wait_for(sub.queue.get(), timeout=2.0)
                except asyncio.TimeoutError:
                    if not await _still_valid():
                        yield {
                            "event": "public_event",
                            "data": json.dumps({"type": "access_revoked"}),
                        }
                        return
                    last_valid_check = time.monotonic()
                    yield {"comment": "ping"}
                    continue
                if event is None:
                    return
                now = time.monotonic()
                ev_type = str(event.get("type") or "")
                if now - last_valid_check >= 2.0 or ev_type == "share_link_changed":
                    last_valid_check = now
                    if not await _still_valid():
                        yield {
                            "event": "public_event",
                            "data": json.dumps({"type": "access_revoked"}),
                        }
                        return
                mapped = _public_event(event)
                if mapped:
                    yield {"event": "public_event", "data": json.dumps(mapped)}
        except asyncio.CancelledError:
            raise
        finally:
            conversation_events.unsubscribe(sub)
            remaining = conversation_events.leave_presence(
                conversation_id, sub.connection_id
            )
            conversation_events.publish_sync(
                conversation_id,
                "presence",
                {
                    "participants": [
                        {
                            "user_id": p.get("user_id"),
                            "display_name": p.get("display_name"),
                            "anonymous": bool(p.get("anonymous")),
                        }
                        for p in remaining
                        if not p.get("anonymous")
                    ],
                    "anonymous_viewers": sum(
                        1 for p in remaining if p.get("anonymous")
                    ),
                },
            )

    return EventSourceResponse(
        gen(),
        ping=15,
        headers={
            "Cache-Control": "no-store",
            "X-Robots-Tag": "noindex",
            "Referrer-Policy": "no-referrer",
            "X-Accel-Buffering": "no",
        },
    )
