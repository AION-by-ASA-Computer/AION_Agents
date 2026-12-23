"""Authenticated realtime event stream for conversations.

chat-ui opens ``GET /v1/conversations/{id}/events?after=<event_id>`` to follow
every change of a chat in real time: live streamed turns, message/state
mutations, visibility/share changes and presence. Authorization is the central
``src/access/conversations.py`` rule; the stream re-checks access while open
so removing a member, making the chat private or deleting it closes the
connection promptly (``access_revoked``).

The actual fan-out lives in ``src/runtime/conversation_events.py``; this file
only authenticates, sends the snapshot/greeting and forwards events.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sse_starlette.sse import EventSourceResponse

from src.access.conversations import get_conversation_access, project_member_allowed
from src.api.auth.scopes import Scope
from src.api.ownership import chat_user_id_scope
from src.data.engine import get_async_session_maker
from src.data.models import Conversation, User
from src.identity import sanitize_user_id
from src.runtime.conversation_events import conversation_events

logger = logging.getLogger("aion.api.conversation_events")

router = APIRouter(tags=["v1-conversation-events"])


def _tenant() -> str:
    return (os.getenv("AION_DEFAULT_TENANT_ID") or "default").strip() or "default"


async def display_name_for(user_id: Optional[str]) -> Optional[str]:
    """Best-effort display name of a chat identity (never an email)."""
    if not user_id:
        return None
    tenant = _tenant()
    async with get_async_session_maker()() as session:
        row = (
            await session.execute(
                select(User.display_name, User.identifier)
                .where(User.tenant_id == tenant, User.identifier == user_id)
                .limit(1)
            )
        ).first()
    if row is None:
        return user_id
    return row[0] or row[1] or user_id


def _project_presence_payload(project_room: str) -> Dict[str, Any]:
    """Named participants of a project room (no emails, no connection ids)."""
    rows = conversation_events.presence_list(project_room)
    return {
        "participants": [
            {
                "user_id": p.get("user_id"),
                "display_name": p.get("display_name"),
            }
            for p in rows
            if not p.get("anonymous")
        ]
    }


async def _still_readable(conversation_id: str, caller: str) -> bool:
    row, access = await get_conversation_access(
        conversation_id, caller, tenant_id=_tenant()
    )
    return row is not None and access.can_read


@router.get("/conversations/{conv_id}/events")
async def conversation_events_sse(
    conv_id: str,
    after: Optional[int] = Query(None, ge=0),
    user_id: str = Depends(chat_user_id_scope(Scope.CONVERSATIONS_READ)),
):
    """Subscribe to realtime events of a conversation the caller can read."""
    row, access = await get_conversation_access(conv_id, user_id, tenant_id=_tenant())
    if row is None or not access.can_read:
        raise HTTPException(404, "Conversation not found")

    sub, replay, resync = conversation_events.subscribe(conv_id, after=after)
    display_name = await display_name_for(user_id)
    # Project-wide presence: every open chat of the same project joins the
    # project room, so collaborators see who is around in the project (like
    # Word's presence avatars) even when they are viewing another chat.
    project_room: Optional[str] = None
    if row.project_id is not None and await project_member_allowed(
        user_id, int(row.project_id), _tenant()
    ):
        project_room = f"project:{int(row.project_id)}"
        conversation_events.listen_room(sub, project_room)
        conversation_events.join_presence(
            project_room,
            sub.connection_id,
            user_id=user_id,
            display_name=display_name,
        )
        conversation_events.publish_room_event(
            project_room,
            "project_presence",
            _project_presence_payload(project_room),
        )
    participants = conversation_events.join_presence(
        conv_id,
        sub.connection_id,
        user_id=user_id,
        display_name=display_name,
    )
    conversation_events.publish_sync(
        conv_id,
        "presence",
        {
            "participants": [
                {
                    "user_id": p.get("user_id"),
                    "display_name": p.get("display_name"),
                    "anonymous": False,
                }
                for p in participants
                if not p.get("anonymous")
            ],
            "anonymous_viewers": sum(
                1 for p in participants if p.get("anonymous")
            ),
        },
    )

    async def gen():
        try:
            yield {
                "event": "conversation_event",
                "data": json.dumps(
                    {
                        "type": "hello",
                        "conversation_id": conv_id,
                        "revision": int(getattr(row, "revision", 0) or 0),
                        "event_seq": conversation_events.current_seq(conv_id),
                        "resync": bool(resync),
                        "role": access.role,
                        "capabilities": access.as_dict(),
                    }
                ),
            }
            if resync:
                yield {
                    "event": "conversation_event",
                    "data": json.dumps({"type": "resync"}),
                }
            elif replay:
                for ev in replay:
                    yield {
                        "event": "conversation_event",
                        "id": str(ev.get("event_id") or ""),
                        "data": json.dumps(ev),
                    }
            active = conversation_events.get_active_turn(conv_id)
            if active:
                chunks = active.get("chunks") or []
                yield {
                    "event": "conversation_event",
                    "data": json.dumps(
                        {
                            "type": "turn_snapshot",
                            **(active.get("meta") or {}),
                            "chunks": chunks,
                        }
                    ),
                }
            last_access_check = time.monotonic()
            while True:
                try:
                    event = await asyncio.wait_for(sub.queue.get(), timeout=2.0)
                except asyncio.TimeoutError:
                    if not await _still_readable(conv_id, user_id):
                        yield {
                            "event": "conversation_event",
                            "data": json.dumps({"type": "access_revoked"}),
                        }
                        return
                    last_access_check = time.monotonic()
                    yield {"comment": "ping"}
                    continue
                if event is None:
                    return
                # Re-check access periodically (and immediately on state
                # mutations), never on every token chunk: one token stream can
                # emit hundreds of events and must not query the DB each time.
                now = time.monotonic()
                ev_type = str(event.get("type") or "")
                if (
                    now - last_access_check >= 2.0
                    or ev_type in ("conversation_updated", "conversation_unshared")
                ):
                    last_access_check = now
                    if not await _still_readable(conv_id, user_id):
                        yield {
                            "event": "conversation_event",
                            "data": json.dumps({"type": "access_revoked"}),
                        }
                        return
                yield {
                    "event": "conversation_event",
                    "id": str(event.get("event_id") or ""),
                    "data": json.dumps(event),
                }
        except asyncio.CancelledError:
            raise
        finally:
            if project_room is not None:
                conversation_events.leave_presence(project_room, sub.connection_id)
                conversation_events.publish_room_event(
                    project_room,
                    "project_presence",
                    _project_presence_payload(project_room),
                )
                conversation_events.unlisten_room(sub, project_room)
            conversation_events.unsubscribe(sub)
            remaining = conversation_events.leave_presence(conv_id, sub.connection_id)
            conversation_events.publish_sync(
                conv_id,
                "presence",
                {
                    "participants": [
                        {
                            "user_id": p.get("user_id"),
                            "display_name": p.get("display_name"),
                            "anonymous": False,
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
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
