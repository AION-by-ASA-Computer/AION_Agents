"""REST API of a project's shared memory for chat-ui (projects phase 4).

Routes under ``/v1/projects/{slug}/memory``, used by the Memory panel of
project chats and by the "Memoria" section of the project page. The access
rule is the one of the projects (``src.projects.service``), with the
``projects`` chat feature:

- every **member** reads the notes (list, search, status) and **corrects**
  a note (``PATCH``: a new note supersedes the old one);
- only the **owner** (or a super-admin) adds or deletes notes by hand
  (decision D9, ``403 project_memory_owner_only``); the agent writes the
  rest during the project chats.

A project the caller cannot enter answers ``404`` like the other project
routes. Notes carry their author (chat identifier, plus display name when
the user still exists) and the agent profile that wrote them.

The legacy ``/v1/project-memory/*`` API (``?project=<slug>``) keeps working
with the same access rule until phase 6.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select

from src.api.auth_login import ChatAuthIdentity
from src.api.chat_features import require_chat_feature
from src.api.v1.projects import FEATURE, _enter, _principal, _tenant
from src.data.engine import get_async_session_maker
from src.data.models import Project, User
from src.memory.project_memory_service import (
    NOTE_CATEGORIES,
    create_project_note,
    delete_project_note,
    list_project_notes,
    project_memory_status,
    search_project_notes,
    update_project_note,
)
from src.projects import service

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/projects/{slug}/memory", tags=["v1-projects"])


class NoteCreate(BaseModel):
    content: str = Field(..., min_length=1, max_length=500)
    category: str = Field(default="fact")
    importance: int = Field(default=3, ge=1, le=5)
    # Chat the note was added from, when added from a project chat.
    session_id: Optional[str] = Field(default=None, max_length=64)


class NotePatch(BaseModel):
    content: str = Field(..., min_length=1, max_length=500)
    category: Optional[str] = None
    importance: Optional[int] = Field(default=None, ge=1, le=5)
    session_id: Optional[str] = Field(default=None, max_length=64)


# --- helpers ---------------------------------------------------------------------------


async def _member(slug: str, auth: ChatAuthIdentity):
    """(principal, project) when the caller may enter the project, else 404."""
    principal = await _principal(auth)
    return principal, await _enter(slug, principal)


async def _owner(slug: str, auth: ChatAuthIdentity):
    """(principal, project) when the caller may edit the memory by hand (D9)."""
    principal, project = await _member(slug, auth)
    if not await _can_edit(principal, project):
        raise HTTPException(
            403,
            detail={
                "code": "project_memory_owner_only",
                "message": "Only the project owner can add or delete project notes by hand",
            },
        )
    return principal, project


async def _can_edit(principal, project: Project) -> bool:
    """Owner, project admin or super-admin: same rule as
    ``can_edit_project_memory``."""
    return principal.unrestricted or await service.is_manager(principal, project)


def _author_key(auth: ChatAuthIdentity) -> str:
    """Chat identifier stored as note author (and Mnemos ``user_id``)."""
    return str(auth.identifier or auth.user_row_id or "")


async def _with_authors(
    notes: List[Dict[str, Any]], tenant: str
) -> List[Dict[str, Any]]:
    """Add ``author_name`` (display name, else identifier) to each note.

    Authors are stored as chat identifiers; one query resolves all of them.
    Unknown or deleted users keep the bare identifier.
    """
    keys = {n.get("author") for n in notes if n.get("author")}
    names: Dict[str, str] = {}
    if keys:
        async with get_async_session_maker()() as session:
            rows = (
                await session.execute(
                    select(User.identifier, User.display_name).where(
                        User.tenant_id == tenant, User.identifier.in_(keys)
                    )
                )
            ).all()
        names = {ident: (display or ident) for ident, display in rows}
    for note in notes:
        author = note.get("author")
        note["author_name"] = names.get(author, author) if author else None
    return notes


# --- routes ----------------------------------------------------------------------------


@router.get("")
async def memory_overview(
    slug: str,
    auth: ChatAuthIdentity = Depends(require_chat_feature(FEATURE)),
) -> Dict[str, Any]:
    """Counters of the project memory and what the caller may do with it."""
    principal, project = await _member(slug, auth)
    try:
        status = await project_memory_status(
            tenant_id=_tenant(), project_slug=project.slug
        )
    except Exception as exc:  # the Mnemos store is optional at runtime
        logger.warning("project memory status failed: %s", exc)
        status = {}
    return {
        **status,
        "project": project.slug,
        "can_edit": await _can_edit(principal, project),
    }


@router.get("/notes")
async def list_notes(
    slug: str,
    category: Optional[str] = Query(None),
    status: str = Query("active"),
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    auth: ChatAuthIdentity = Depends(require_chat_feature(FEATURE)),
) -> List[Dict[str, Any]]:
    """Notes of the project, newest first (``status=all`` includes superseded)."""
    _, project = await _member(slug, auth)
    if category and category not in NOTE_CATEGORIES:
        raise HTTPException(400, detail={"code": "invalid_category"})
    notes = await list_project_notes(
        tenant_id=_tenant(),
        project_slug=project.slug,
        category=category,
        status="" if status == "all" else status,
        limit=limit,
        offset=offset,
    )
    return await _with_authors(notes, project.tenant_id)


@router.get("/notes/search")
async def search_notes(
    slug: str,
    q: str = Query(..., min_length=1),
    limit: int = Query(20, ge=1, le=100),
    auth: ChatAuthIdentity = Depends(require_chat_feature(FEATURE)),
) -> List[Dict[str, Any]]:
    """Semantic / full-text search in the project notes (Mnemos recall)."""
    _, project = await _member(slug, auth)
    rows = await search_project_notes(
        tenant_id=_tenant(), project_slug=project.slug, query=q, limit=limit
    )
    return await _with_authors([dict(r) for r in rows], project.tenant_id)


@router.post("/notes", status_code=201)
async def create_note(
    slug: str,
    body: NoteCreate,
    auth: ChatAuthIdentity = Depends(require_chat_feature(FEATURE)),
) -> Dict[str, Any]:
    """Add a note by hand: project owner only (D9)."""
    _, project = await _owner(slug, auth)
    if body.category not in NOTE_CATEGORIES:
        raise HTTPException(400, detail={"code": "invalid_category"})
    try:
        note = await create_project_note(
            tenant_id=_tenant(),
            user_id=_author_key(auth),
            project_slug=project.slug,
            content=body.content,
            category=body.category,
            importance=body.importance,
            session_id=body.session_id,
        )
    except ValueError as exc:
        raise HTTPException(400, detail={"code": str(exc)}) from exc
    return (await _with_authors([note], project.tenant_id))[0]


@router.patch("/notes/{note_id}")
async def correct_note(
    slug: str,
    note_id: int,
    body: NotePatch,
    auth: ChatAuthIdentity = Depends(require_chat_feature(FEATURE)),
) -> Dict[str, Any]:
    """Correct a note (any member): the new text supersedes the old note."""
    _, project = await _member(slug, auth)
    if body.category and body.category not in NOTE_CATEGORIES:
        raise HTTPException(400, detail={"code": "invalid_category"})
    try:
        note = await update_project_note(
            tenant_id=_tenant(),
            user_id=_author_key(auth),
            project_slug=project.slug,
            note_id=note_id,
            content=body.content,
            category=body.category,
            importance=body.importance,
            session_id=body.session_id,
        )
    except ValueError as exc:
        raise HTTPException(404, detail={"code": "note_not_found"}) from exc
    return (await _with_authors([note], project.tenant_id))[0]


@router.delete("/notes/{note_id}")
async def delete_note(
    slug: str,
    note_id: int,
    hard: bool = Query(False),
    auth: ChatAuthIdentity = Depends(require_chat_feature(FEATURE)),
) -> Dict[str, Any]:
    """Delete (forget, or ``hard`` remove) a note: project owner only (D9)."""
    _, project = await _owner(slug, auth)
    ok = await delete_project_note(
        note_id, tenant_id=_tenant(), project_slug=project.slug, hard=hard
    )
    if not ok:
        raise HTTPException(404, detail={"code": "note_not_found"})
    return {"ok": True, "note_id": note_id, "hard": hard}
