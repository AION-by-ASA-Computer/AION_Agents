"""REST API for SQL QueryMemory (chat users — JWT / chat-ui secret, not API-key only).

``/queries*``: the caller's **personal** saved queries (phase 4 of
``PLAN_projects_phases.md``), used by the chat-ui Memory panel in classic and
project chats. The legacy memory-project routes (``/projects*``) were removed
in projects phase 6: projects are workspaces (``/v1/projects``).
"""

from __future__ import annotations

import os
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from pydantic import BaseModel

from src.api.auth_login import ChatAuthIdentity, require_chat_auth
from src.api.ownership import effective_user_id
from src.memory.sql_query_memory import sql_query_memory, sql_query_memory_enabled

router = APIRouter(prefix="/query-memory", tags=["v1-query-memory"])


class SqlQueryPatch(BaseModel):
    user_request: Optional[str] = None
    sql_text: Optional[str] = None
    is_verified: Optional[bool] = None


def _tenant() -> str:
    return (os.getenv("AION_DEFAULT_TENANT_ID") or "default").strip() or "default"


def _chat_user_id(
    auth: ChatAuthIdentity,
    x_aion_user_id: Optional[str] = None,
    body_user_id: Optional[str] = None,
) -> str:
    return effective_user_id(
        auth, header_user_id=x_aion_user_id, body_user_id=body_user_id
    )


def _resolve_profile_slug(profile: Optional[str]) -> Optional[str]:
    if not (profile or "").strip():
        return None
    from src.agent_profile import profile_manager

    p = profile_manager.get_profile(profile.strip())
    if p:
        return p.slug
    return profile.strip().replace(" ", "_").lower()


@router.get("/queries")
async def list_queries(
    profile: Optional[str] = Query(
        None,
        description=(
            "Active profile: when given, only the queries of the databases this "
            "profile reaches (plus those of unknown database) are listed."
        ),
    ),
    q: Optional[str] = Query(None),
    verified_only: bool = False,
    limit: int = Query(50, ge=1, le=200),
    auth: ChatAuthIdentity = Depends(require_chat_auth),
    x_aion_user_id: Optional[str] = Header(None, alias="X-AION-User-Id"),
) -> List[Dict[str, Any]]:
    """The caller's saved SQL queries, newest first."""
    if not sql_query_memory_enabled():
        return []
    uid = _chat_user_id(auth, x_aion_user_id)
    db_keys = None
    if profile:
        from src.memory.sql_query_memory.database_key import profile_database_keys

        db_keys = await profile_database_keys(
            _resolve_profile_slug(profile), user_id=uid, tenant_id=_tenant()
        )
    return await sql_query_memory.list_queries(
        tenant_id=_tenant(),
        user_id=uid,
        q=q,
        verified_only=verified_only,
        database_keys=db_keys,
        limit=limit,
    )


@router.patch("/queries/{entry_id}")
async def patch_query(
    entry_id: int,
    body: SqlQueryPatch,
    auth: ChatAuthIdentity = Depends(require_chat_auth),
    x_aion_user_id: Optional[str] = Header(None, alias="X-AION-User-Id"),
):
    if not sql_query_memory_enabled():
        raise HTTPException(status_code=503, detail="SQL QueryMemory disabled")
    uid = _chat_user_id(auth, x_aion_user_id)
    ok, err = await sql_query_memory.update_entry(
        entry_id,
        user_request=body.user_request,
        sql_text=body.sql_text,
        is_verified=body.is_verified,
        user_id=uid,
        tenant_id=_tenant(),
    )
    if not ok:
        raise HTTPException(status_code=404, detail=err or "Not found")
    return {"status": "ok", "id": entry_id}


@router.delete("/queries/{entry_id}")
async def delete_query(
    entry_id: int,
    auth: ChatAuthIdentity = Depends(require_chat_auth),
    x_aion_user_id: Optional[str] = Header(None, alias="X-AION-User-Id"),
):
    if not sql_query_memory_enabled():
        raise HTTPException(status_code=503, detail="SQL QueryMemory disabled")
    uid = _chat_user_id(auth, x_aion_user_id)
    ok, err = await sql_query_memory.delete_entry(
        entry_id, user_id=uid, tenant_id=_tenant()
    )
    if not ok:
        raise HTTPException(status_code=404, detail=err or "Not found")
    return {"status": "ok"}


@router.post("/queries/{entry_id}/use")
async def touch_query(
    entry_id: int,
    auth: ChatAuthIdentity = Depends(require_chat_auth),
    x_aion_user_id: Optional[str] = Header(None, alias="X-AION-User-Id"),
):
    """Mark one of the caller's queries as used now (404 for others' ids)."""
    uid = _chat_user_id(auth, x_aion_user_id)
    if not await sql_query_memory.touch_used(
        entry_id, user_id=uid, tenant_id=_tenant()
    ):
        raise HTTPException(status_code=404, detail="Not found")
    return {"status": "ok"}
