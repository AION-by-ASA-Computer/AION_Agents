from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import AliasChoices, BaseModel, Field
from sqlalchemy import select, update

from src.api.auth import AuthContext, Scope, require_scope
from src.api.profile_access import enforce_profile_access
from src.api.ownership import (
    SUBAGENT_READ_ONLY_DETAIL,
    api_key_context_principal,
    owned_by,
)
from src.access.conversations import resolve_conversation_access
from src.runtime.conversation_events import conversation_events
from src.data.engine import get_async_session_maker
from src.identity import sanitize_user_id
from src.data.ids import new_uuid7_str
from src.data.message_roles import (
    is_empty_technical_message,
    is_ui_visible_role,
    looks_like_internal_content,
    looks_like_raw_plan_content,
    normalize_message_role,
)
from src.data.models import Conversation
from src.api.contract_models import ConversationCreated

router = APIRouter()


class ConversationCreate(BaseModel):
    profile: str = Field(
        validation_alias=AliasChoices("profile", "profile_slug", "agent", "agent_slug")
    )
    # Ignorato: il proprietario e' sempre il principal della API key.
    user_id: Optional[str] = None
    title: Optional[str] = None
    metadata: Dict[str, Any] = Field(default_factory=dict)
    tags: List[str] = Field(default_factory=list)

    class Config:
        populate_by_name = True


def _require_unified():
    if os.getenv("AION_UNIFIED_DB", "1").lower() not in ("1", "true", "yes"):
        raise HTTPException(
            503,
            "Unified DB disabled (set AION_UNIFIED_DB=0 to use legacy chat DB only)",
        )


async def _access_for(row, ctx):
    """Access of the API-key/chat principal on ``row`` (central rule)."""
    caller = api_key_context_principal(ctx)
    return await resolve_conversation_access(row, caller, tenant_id=ctx.tenant_id)


@router.post("/conversations", response_model=ConversationCreated)
async def create_conversation(
    body: ConversationCreate,
    ctx: AuthContext = Depends(require_scope(Scope.CONVERSATIONS_WRITE)),
):
    _require_unified()
    body.profile = await enforce_profile_access(ctx.user_row_id, body.profile)
    cid = new_uuid7_str()
    owner = api_key_context_principal(ctx)
    async with get_async_session_maker()() as session:
        c = Conversation(
            id=cid,
            tenant_id=ctx.tenant_id,
            user_id=owner,
            profile_slug=body.profile,
            title=body.title,
            metadata_json=json.dumps(body.metadata or {}),
            tags_json=json.dumps(body.tags or []),
        )
        session.add(c)
        await session.commit()
    return {
        "id": cid,
        "tenant_id": ctx.tenant_id,
        "user_id": owner,
        "profile_slug": body.profile,
        "title": body.title,
        "message_count": 0,
        "metadata": body.metadata,
        "tags": body.tags,
    }


@router.get("/conversations")
async def list_conversations(
    user_id: Optional[str] = None,
    limit: int = Query(20, ge=1, le=100),
    ctx: AuthContext = Depends(require_scope(Scope.CONVERSATIONS_READ)),
):
    _require_unified()
    async with get_async_session_maker()() as session:
        # Solo le conversazioni del chiamante: ``user_id`` non puo' selezionare
        # quelle di altri utenti.
        owner = api_key_context_principal(ctx)
        if user_id and sanitize_user_id(user_id) != owner:
            return {"data": []}
        q = select(Conversation).where(
            Conversation.tenant_id == ctx.tenant_id,
            Conversation.user_id == owner,
            Conversation.archived_at.is_(None),
            # Sub-agent transcripts belong to their parent conversation.
            Conversation.spawned_by_conversation_id.is_(None),
        )
        q = q.order_by(Conversation.updated_at.desc()).limit(limit)
        rows = (await session.execute(q)).scalars().all()
    return {
        "data": [
            {
                "id": r.id,
                "user_id": r.user_id,
                "profile_slug": r.profile_slug,
                "title": r.title,
                "message_count": r.message_count,
                "metadata": json.loads(r.metadata_json or "{}"),
                "tags": json.loads(r.tags_json or "[]"),
                "visibility": getattr(r, "visibility", "private") or "private",
                "revision": int(getattr(r, "revision", 0) or 0),
            }
            for r in rows
        ]
    }


@router.get("/conversations/{conversation_id}")
async def get_conversation(
    conversation_id: str,
    ctx: AuthContext = Depends(require_scope(Scope.CONVERSATIONS_READ)),
):
    _require_unified()
    async with get_async_session_maker()() as session:
        r = await session.get(Conversation, conversation_id)
    access = await _access_for(r, ctx)
    if not access.can_read:
        raise HTTPException(404, "Not found")
    return {
        "id": r.id,
        "user_id": r.user_id,
        "profile_slug": r.profile_slug,
        "title": r.title,
        "message_count": r.message_count,
        "metadata": json.loads(r.metadata_json or "{}"),
        "tags": json.loads(r.tags_json or "[]"),
        "visibility": getattr(r, "visibility", "private") or "private",
        "is_owner": access.is_owner,
        "capabilities": access.as_dict(),
        "revision": int(getattr(r, "revision", 0) or 0),
    }


@router.patch("/conversations/{conversation_id}")
async def patch_conversation(
    conversation_id: str,
    body: Dict[str, Any],
    ctx: AuthContext = Depends(require_scope(Scope.CONVERSATIONS_WRITE)),
):
    _require_unified()
    async with get_async_session_maker()() as session:
        r = await session.get(Conversation, conversation_id)
        access = await _access_for(r, ctx)
        if not access.can_read:
            raise HTTPException(404, "Not found")
        if not access.is_owner:
            raise HTTPException(403, detail={"code": "conversation_owner_only"})
        if r.spawned_by_conversation_id:
            # Sub-agent transcripts are read-only (see src/api/ownership.py).
            raise HTTPException(409, SUBAGENT_READ_ONLY_DETAIL)
        vals: Dict[str, Any] = {
            "updated_at": datetime.now(timezone.utc),
            "revision": int(getattr(r, "revision", 0) or 0) + 1,
        }
        if "title" in body:
            vals["title"] = body["title"]
        if "tags" in body:
            vals["tags_json"] = json.dumps(body["tags"])
        if "metadata" in body:
            # This call replaces the whole object: the project assistant flag
            # is server-owned, so it is neither removable nor settable here.
            from src.projects.overview import OVERVIEW_META_KEY, is_overview_metadata

            meta = body["metadata"]
            if isinstance(meta, dict):
                meta = {k: v for k, v in meta.items() if k != OVERVIEW_META_KEY}
            if is_overview_metadata(r.metadata_json):
                meta = {
                    **(meta if isinstance(meta, dict) else {}),
                    OVERVIEW_META_KEY: True,
                }
            vals["metadata_json"] = json.dumps(meta)
        await session.execute(
            update(Conversation)
            .where(Conversation.id == conversation_id)
            .values(**vals)
        )
        await session.commit()
        await conversation_events.publish(
            conversation_id,
            "conversation_updated",
            {
                "title": body.get("title"),
                "metadata": body.get("metadata"),
                "revision": vals["revision"],
            },
            actor=api_key_context_principal(ctx),
            revision=vals["revision"],
        )
    return await get_conversation(conversation_id, ctx)


@router.delete("/conversations/{conversation_id}")
async def delete_conversation(
    conversation_id: str,
    ctx: AuthContext = Depends(require_scope(Scope.CONVERSATIONS_WRITE)),
):
    """Permanently delete a conversation (API key clients).

    Same purge as the chat-ui delete: the conversation, its branches, side
    threads and sub-agent transcripts, DB rows, session folder, storage files
    and runtime state (``src/runtime/conversation_purge.py``).
    """
    _require_unified()
    from src.runtime.conversation_purge import (
        collect_conversation_family,
        purge_conversations,
    )

    async with get_async_session_maker()() as session:
        r = await session.get(Conversation, conversation_id)
        access = await _access_for(r, ctx)
        if not access.can_read:
            raise HTTPException(404, "Not found")
        if not access.is_owner:
            raise HTTPException(403, detail={"code": "conversation_owner_only"})
        ids = await collect_conversation_family(session, r)
    await purge_conversations(ids, tenant_id=r.tenant_id)
    for cid in ids:
        conversation_events.clear_conversation(cid)
    return {"ok": True}


@router.get("/conversations/{conversation_id}/messages")
async def get_conversation_messages(
    conversation_id: str,
    limit: int = Query(50, ge=1, le=1000),
    include_internal: bool = Query(False),
    include_archived: bool = Query(False),
    ctx: AuthContext = Depends(require_scope(Scope.CONVERSATIONS_READ)),
):
    _require_unified()
    from src.data.models import Message

    async with get_async_session_maker()() as session:
        # Verify conversation belongs to tenant
        c = await session.get(Conversation, conversation_id)
        access = await _access_for(c, ctx)
        if not access.can_read:
            raise HTTPException(404, "Conversation not found")

        q = (
            select(Message)
            .where(Message.conversation_id == conversation_id)
            .order_by(Message.seq.asc())
            .limit(limit)
        )
        if not include_archived:
            q = q.where(Message.archived_at.is_(None))
        rows = (await session.execute(q)).scalars().all()

    out = []
    for r in rows:
        nr = normalize_message_role(r.role)
        has_assistant_payload = nr == "assistant" and (
            bool((r.reasoning or "").strip())
            or bool((getattr(r, "timeline_json", None) or "").strip())
        )
        if not include_internal and (
            (not is_ui_visible_role(nr))
            or looks_like_internal_content(r.content)
            or looks_like_raw_plan_content(r.content)
            or (is_empty_technical_message(nr, r.content) and not has_assistant_payload)
        ):
            continue
        out.append(
            {
                "id": r.id,
                "role": nr,
                "content": r.content,
                "reasoning": r.reasoning,
                "tool_name": r.tool_name,
                "tool_call_id": r.tool_call_id,
                "created_at": r.created_at.isoformat() if r.created_at else None,
                "author_user_id": getattr(r, "author_user_id", None),
            }
        )
    return {"data": out}
