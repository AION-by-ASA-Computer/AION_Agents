"""Admin API of project workspaces (``PLAN_projects_phases.md`` phase 6).

Backs the admin-ui page **Progetti** (admin area ``projects``, route table in
``src/access/admin_areas.py``); the project pickers of the Scheduled jobs and
Telegram pages read only the list. Replaces the legacy
``/admin/query-memory/projects*`` routes, removed with the old SQL
QueryMemory project model.

Admins see every project of the tenant, whatever their membership:

- ``GET /admin/projects``: owner, members, documents, storage, chats and last
  activity per project;
- ``GET`` / ``PATCH`` / ``DELETE /admin/projects/{slug}``: detail with the
  members, rename / describe, delete with everything it owns (A5);
- members: ``GET …/invitable-users``, ``POST …/members`` (role ``member`` or
  ``admin``), ``PATCH …/members/{user_id}`` (change the role),
  ``DELETE …/members/{user_id}``; ownership: ``POST …/owner``;
- project memory: ``GET …/memory/notes``,
  ``DELETE …/memory/notes/{note_id}`` (moderation of the shared notes);
- ``GET`` / ``PUT /admin/project-settings``: per-tenant limits
  (``src/projects/settings.py``). Not under ``/admin/projects/`` so that a
  project whose slug is ``settings`` stays addressable.

Every rule (invitable users, members limit, owner not removable, cascade on
delete) lives in ``src/projects/service.py``; this module only maps it to
HTTP. Errors carry a stable ``code`` like the user API.
"""

from __future__ import annotations

import os
from typing import Any, Dict, List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from src.api.auth_login import ChatAuthIdentity, require_admin_role
from src.data.engine import get_async_session_maker
from src.data.models import (
    Conversation,
    Dataset,
    DatasetDocument,
    Project,
    ProjectMember,
    User,
)
from src.projects import service
from src.projects import settings as project_settings

router = APIRouter(tags=["admin-projects"])


def _tenant() -> str:
    return (os.getenv("AION_DEFAULT_TENANT_ID") or "default").strip() or "default"


# --- request models -------------------------------------------------------------------


class AdminProjectCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=256)
    description: Optional[str] = Field(default=None, max_length=4000)
    # ``users.id`` of the owner; default = the calling admin.
    owner_user_id: Optional[str] = Field(default=None, max_length=64)


class AdminProjectPatch(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=256)
    description: Optional[str] = Field(default=None, max_length=4000)


class AdminMemberAdd(BaseModel):
    user_id: str = Field(..., min_length=1, max_length=64)
    # Role in the project: ``member`` (default) or ``admin`` (co-manager).
    role: Literal["member", "admin", "maintainer"] = "member"


class AdminMemberRole(BaseModel):
    """Body of the role change: promote to ``admin`` or demote to ``member``."""

    role: Literal["member", "admin", "maintainer"]


class AdminOwnerTransfer(BaseModel):
    user_id: str = Field(..., min_length=1, max_length=64)


class AdminProjectSettingsPatch(BaseModel):
    """Limits of ``project_settings``; omitted fields are left unchanged.

    Document/dataset limits are in ``/admin/dataset-settings`` (plan §6.2).
    """

    max_members: Optional[int] = Field(default=None, ge=1)
    max_soul_chars: Optional[int] = Field(default=None, ge=1)


# --- helpers --------------------------------------------------------------------------


def _error(exc: service.ProjectError) -> HTTPException:
    """Map ``ProjectError`` codes to HTTP answers (same table as the user API)."""
    status = {
        "not_found": 404,
        "user_not_found": 404,
        "already_member": 409,
        "project_members_limit": 409,
        "project_exists": 409,
        "invalid_name": 422,
        "invalid_role": 422,
        "member_not_found": 404,
    }.get(exc.code, 400)
    return HTTPException(status, detail={"code": exc.code, **exc.details})


async def _project(slug: str) -> Project:
    project = await service.get_project(slug=slug, tenant_id=_tenant())
    if project is None:
        raise HTTPException(404, detail={"code": "project_not_found"})
    return project


async def _summaries(projects: List[Project]) -> List[Dict[str, Any]]:
    """Admin view of projects: counters computed with one query each."""
    ids = [p.id for p in projects]
    members: Dict[int, int] = {}
    docs: Dict[int, tuple] = {}
    chats: Dict[int, tuple] = {}
    owners: Dict[str, Dict[str, Any]] = {}
    if ids:
        async with get_async_session_maker()() as session:
            for pid, n in (
                await session.execute(
                    select(ProjectMember.project_id, func.count(ProjectMember.id))
                    .where(ProjectMember.project_id.in_(ids))
                    .group_by(ProjectMember.project_id)
                )
            ).all():
                members[pid] = int(n or 0)
            for pid, n, size in (
                await session.execute(
                    select(
                        Dataset.project_id,
                        func.count(DatasetDocument.id),
                        func.coalesce(func.sum(DatasetDocument.size_bytes), 0),
                    )
                    .join(DatasetDocument, DatasetDocument.dataset_id == Dataset.id)
                    .where(
                        Dataset.project_id.in_(ids),
                        Dataset.kind == "project",
                        Dataset.deleted_at.is_(None),
                        DatasetDocument.status != "deleting",
                    )
                    .group_by(Dataset.project_id)
                )
            ).all():
                docs[pid] = (int(n or 0), int(size or 0))
            # Chats of every member (admins see the count, never the chats).
            for pid, n, last in (
                await session.execute(
                    select(
                        Conversation.project_id,
                        func.count(Conversation.id),
                        func.max(Conversation.updated_at),
                    )
                    .where(
                        Conversation.project_id.in_(ids),
                        Conversation.archived_at.is_(None),
                    )
                    .group_by(Conversation.project_id)
                )
            ).all():
                chats[pid] = (int(n or 0), last)
            owner_ids = {p.owner_user_id for p in projects if p.owner_user_id}
            if owner_ids:
                for uid, ident, display in (
                    await session.execute(
                        select(User.id, User.identifier, User.display_name).where(
                            User.id.in_(owner_ids)
                        )
                    )
                ).all():
                    owners[uid] = {
                        "user_id": uid,
                        "identifier": ident,
                        "display_name": display,
                    }
    out = []
    for p in projects:
        n_docs, size = docs.get(p.id, (0, 0))
        n_chats, last_chat = chats.get(p.id, (0, None))
        stamps = [t for t in (p.updated_at, last_chat, p.created_at) if t is not None]
        out.append(
            {
                "id": p.id,
                "slug": p.slug,
                "name": p.name,
                "description": p.description,
                "owner": owners.get(p.owner_user_id or ""),
                "members_count": members.get(p.id, 0),
                "documents_count": n_docs,
                "storage_bytes": size,
                "chats_count": n_chats,
                "created_at": p.created_at,
                "updated_at": p.updated_at,
                "last_activity_at": max(stamps, key=lambda t: t.isoformat()[:19])
                if stamps
                else None,
                "archived_at": p.archived_at,
            }
        )
    return out


async def _detail(project: Project) -> Dict[str, Any]:
    (summary,) = await _summaries([project])
    summary["members"] = [
        {
            "user_id": m["user_id"],
            "identifier": m["identifier"],
            "display_name": m["display_name"],
            "role": m["role"],
            "added_at": m["added_at"],
        }
        for m in await service.list_members(project.id)
    ]
    return summary


# --- projects -------------------------------------------------------------------------


@router.get("/projects")
async def list_projects() -> List[Dict[str, Any]]:
    """Every project of the tenant (archived ones included), newest first."""
    async with get_async_session_maker()() as session:
        rows = (
            (
                await session.execute(
                    select(Project)
                    .where(Project.tenant_id == _tenant())
                    .order_by(Project.created_at.desc())
                )
            )
            .scalars()
            .all()
        )
    return await _summaries(list(rows))


@router.post("/projects", status_code=201)
async def create_project(
    body: AdminProjectCreate,
    admin: ChatAuthIdentity = Depends(require_admin_role),
) -> Dict[str, Any]:
    """Create a project; the owner is ``owner_user_id`` (must be invitable)
    or the calling admin. The slug is derived from the name."""
    owner = body.owner_user_id or admin.user_row_id
    if body.owner_user_id:
        try:
            await service.validate_invitee(body.owner_user_id, _tenant())
        except service.ProjectError as exc:
            raise _error(exc) from exc
    try:
        project = await service.create_project(
            name=body.name,
            description=body.description,
            owner_user_id=owner,
            tenant_id=_tenant(),
            created_by=admin.user_row_id or admin.identifier,
        )
    except service.ProjectError as exc:
        raise _error(exc) from exc
    return await _detail(project)


@router.get("/projects/{slug}")
async def get_project(slug: str) -> Dict[str, Any]:
    """Detail of a project with its members."""
    return await _detail(await _project(slug))


@router.patch("/projects/{slug}")
async def patch_project(slug: str, body: AdminProjectPatch) -> Dict[str, Any]:
    """Rename / describe (the slug never changes)."""
    project = await _project(slug)
    updated = await service.update_project(
        project.id, name=body.name, description=body.description
    )
    return await _detail(updated)


@router.delete("/projects/{slug}")
async def delete_project(slug: str) -> Dict[str, Any]:
    """Delete the project and everything it owns: chats of every member,
    documents, memory, automations (A5, ``service.delete_project``)."""
    project = await _project(slug)
    await service.delete_project(project.id)
    return {"ok": True, "slug": slug}


# --- members --------------------------------------------------------------------------


@router.get("/projects/{slug}/invitable-users")
async def invitable_users(slug: str) -> List[Dict[str, Any]]:
    """Active human users of the tenant who are not members yet (D6)."""
    project = await _project(slug)
    return await service.invitable_users(project.id)


@router.post("/projects/{slug}/members", status_code=201)
async def add_member(
    slug: str,
    body: AdminMemberAdd,
    admin: ChatAuthIdentity = Depends(require_admin_role),
) -> Dict[str, Any]:
    """Add a user as ``member`` or ``admin``. The user still needs the chat
    permission **Progetti** (from a group) to open the project."""
    project = await _project(slug)
    try:
        await service.add_member(
            project.id, body.user_id, role=body.role, added_by=admin.user_row_id
        )
    except service.ProjectError as exc:
        raise _error(exc) from exc
    return await _detail(await _project(slug))


@router.patch("/projects/{slug}/members/{user_id}")
async def set_member_role(
    slug: str, user_id: str, body: AdminMemberRole
) -> Dict[str, Any]:
    """Promote a member to project admin or demote an admin to member.
    The owner's role is changed only by transferring the ownership."""
    project = await _project(slug)
    try:
        await service.set_member_role(project.id, user_id, body.role)
    except service.ProjectError as exc:
        raise _error(exc) from exc
    return await _detail(await _project(slug))


@router.delete("/projects/{slug}/members/{user_id}")
async def remove_member(slug: str, user_id: str) -> Dict[str, Any]:
    """Remove a member (their automations of the project are paused).
    The owner cannot be removed: transfer the ownership first."""
    project = await _project(slug)
    try:
        removed = await service.remove_member(project.id, user_id)
    except service.ProjectError as exc:
        raise _error(exc) from exc
    if not removed:
        raise HTTPException(404, detail={"code": "member_not_found"})
    return {"ok": True}


@router.post("/projects/{slug}/owner")
async def transfer_owner(slug: str, body: AdminOwnerTransfer) -> Dict[str, Any]:
    """Make another user the owner; the previous owner stays as admin."""
    project = await _project(slug)
    try:
        await service.transfer_ownership(project.id, body.user_id)
    except service.ProjectError as exc:
        raise _error(exc) from exc
    return await _detail(await _project(slug))


# --- project memory (moderation) -----------------------------------------------------


@router.get("/projects/{slug}/memory/notes")
async def list_memory_notes(
    slug: str,
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
) -> List[Dict[str, Any]]:
    """Active notes of the shared project memory, newest first, with author."""
    from src.api.v1.project_workspace_memory import _with_authors
    from src.memory.project_memory_service import list_project_notes

    project = await _project(slug)
    notes = await list_project_notes(
        tenant_id=project.tenant_id,
        project_slug=project.slug,
        status="active",
        limit=limit,
        offset=offset,
    )
    return await _with_authors(notes, project.tenant_id)


@router.delete("/projects/{slug}/memory/notes/{note_id}")
async def delete_memory_note(slug: str, note_id: int) -> Dict[str, Any]:
    """Remove a note from the project memory (hard delete: moderation)."""
    from src.memory.project_memory_service import delete_project_note

    project = await _project(slug)
    ok = await delete_project_note(
        note_id, tenant_id=project.tenant_id, project_slug=project.slug, hard=True
    )
    if not ok:
        raise HTTPException(404, detail={"code": "note_not_found"})
    return {"ok": True, "note_id": note_id}


# --- limits ---------------------------------------------------------------------------


@router.get("/project-settings")
async def get_project_settings() -> Dict[str, Any]:
    """Effective per-tenant limits (defaults when never saved)."""
    return (await project_settings.get_settings(_tenant())).as_dict()


@router.put("/project-settings")
async def put_project_settings(body: AdminProjectSettingsPatch) -> Dict[str, Any]:
    """Change the limits. Lowering one never touches existing documents or
    members: only new uploads / invitations are refused (§10b)."""
    patch = body.model_dump(exclude_unset=True)
    try:
        limits = await project_settings.update_settings(_tenant(), patch)
    except ValueError as exc:
        raise HTTPException(
            422, detail={"code": "invalid_limit", "field": str(exc)}
        ) from exc
    return limits.as_dict()
