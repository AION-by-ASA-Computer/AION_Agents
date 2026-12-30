"""REST API of project workspaces for chat-ui (``PLAN_projects.md`` §10, phase 2).

Every route needs the ``projects`` chat feature (``require_chat_feature``,
``403 feature_not_allowed``). Inside a project:

- members read the project, its ``SOUL.md``, the members, the context
  documents (list + download) and **their own** chats of the project
  (chats stay private, D3);
- the owner and the project admins (role ``admin``) edit name / description /
  ``SOUL.md``, upload, retry and delete documents (phase 3), invite members
  (as ``member`` or ``admin``), change their role and remove them (D1, D4);
- only the owner transfers the ownership and deletes the project;
- a member can leave the project; the owner must transfer it first.

A project the caller cannot enter answers ``404`` (its existence is not
revealed); a managers-only action by a member answers ``403
project_owner_only``, an owner-only one by an admin ``403
project_owner_required``.
Projects are addressed by their immutable slug, as in the chat-ui URLs
(``/projects/<slug>``). Logic lives in ``src/projects/``.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Literal, Optional

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    UploadFile,
)
from fastapi.responses import FileResponse
from pydantic import AliasChoices, BaseModel, Field
from sqlalchemy import func, select

from src.access.principal import Principal, load_principal_for
from src.api.auth_login import ChatAuthIdentity
from src.api import chat_folders
from src.api.chat_features import require_chat_feature
from src.api.ownership import effective_user_id
from src.data.engine import get_async_session_maker
from src.data.ids import new_uuid7_str
from src.data.models import Conversation, Project, ProjectMember, User
from src.projects import overview, service
from src.projects.workspace import SoulTooLong, read_soul, write_soul
from src.datasets.schemas import DatasetModelSettingsPut, ModelSettingsProbeRequest

logger = logging.getLogger("aion.api.projects")

router = APIRouter(prefix="/projects", tags=["v1-projects"])

FEATURE = "projects"


def _tenant() -> str:
    return (os.getenv("AION_DEFAULT_TENANT_ID") or "default").strip() or "default"


# --- request / response models -------------------------------------------------------


class ProjectCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=256)
    description: Optional[str] = Field(default=None, max_length=4000)
    # Card colour: id from src/ui_look.py; null = derived by the client.
    color: Optional[str] = Field(default=None, max_length=16)


class ProjectPatch(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=256)
    description: Optional[str] = Field(default=None, max_length=4000)
    # Default visibility of new chats of this project (owner/admin setting).
    default_chat_visibility: Optional[Literal["private", "project"]] = None
    # Card colour, the same for every member; omitted = unchanged.
    color: Optional[str] = Field(default=None, max_length=16)


class SoulBody(BaseModel):
    content: str = Field(default="", max_length=200_000)


class MemberAdd(BaseModel):
    user_id: str = Field(..., min_length=1, max_length=64)
    # Role in the project: ``member`` (default) or ``admin`` (co-manager).
    role: Literal["member", "admin", "maintainer"] = "member"


class MemberRole(BaseModel):
    """Body of the role change: promote to ``admin`` or demote to ``member``."""

    role: Literal["member", "admin", "maintainer"]


class OwnerTransfer(BaseModel):
    user_id: str = Field(..., min_length=1, max_length=64)


class ConversationCreate(BaseModel):
    # "agent" is the user-facing name of the same field (additive alias).
    profile: str = Field(
        default="aion_std",
        max_length=256,
        validation_alias=AliasChoices("profile", "agent"),
    )
    title: Optional[str] = Field(default=None, max_length=512)
    # Client-chosen id (a UUID). The project page composer picks the id up
    # front, like a classic new chat at `/c/<uuid>`, because files attached
    # before the first message are uploaded to that chat's session folder:
    # the chat must already be a project chat when the first upload lands.
    id: Optional[str] = Field(default=None, max_length=64)


# --- helpers ---------------------------------------------------------------------------


async def _principal(auth: ChatAuthIdentity) -> Principal:
    caller = auth.user_row_id or auth.identifier
    return await load_principal_for(str(caller) if caller else None, _tenant())


def _error(exc: service.ProjectError) -> HTTPException:
    """Map ``ProjectError`` codes to HTTP answers (stable ``code`` field)."""
    status = {
        "not_found": 404,
        "user_not_found": 404,
        "already_member": 409,
        "project_members_limit": 409,
        "project_exists": 409,
        "invalid_name": 422,
        "invalid_role": 422,
        "invalid_color": 422,
        "member_not_found": 404,
    }.get(exc.code, 400)
    return HTTPException(status, detail={"code": exc.code, **exc.details})


async def _enter(slug: str, principal: Principal) -> Project:
    """The project if the caller may enter it, else ``404`` (not revealed)."""
    project = await service.get_project(slug=slug, tenant_id=_tenant())
    if (
        project is None
        or project.archived_at is not None
        or not await service.can_access(principal, project)
    ):
        raise HTTPException(404, detail={"code": "project_not_found"})
    return project


async def _manage(slug: str, principal: Principal) -> Project:
    """The project if the caller may manage it (owner / admin / super-admin)."""
    project = await _enter(slug, principal)
    if not await service.can_manage(principal, project):
        raise HTTPException(403, detail={"code": "project_owner_only"})
    return project


async def _own(slug: str, principal: Principal) -> Project:
    """The project if the caller owns it (owner / super-admin): deleting it
    and transferring it are not open to project admins."""
    project = await _manage(slug, principal)
    if not await service.can_own(principal, project):
        raise HTTPException(403, detail={"code": "project_owner_required"})
    return project


async def _project_out(project: Project, principal: Principal) -> Dict[str, Any]:
    """Project as chat-ui shows it, with the caller's role."""
    async with get_async_session_maker()() as session:
        owner = (
            await session.get(User, project.owner_user_id)
            if project.owner_user_id
            else None
        )
        members = int(
            (
                await session.execute(
                    select(func.count())
                    .select_from(ProjectMember)
                    .where(ProjectMember.project_id == project.id)
                )
            ).scalar()
            or 0
        )
    is_owner = await service.is_owner(principal, project)
    is_admin = not is_owner and await service.is_manager(principal, project)
    role_value = "owner" if is_owner else ("admin" if is_admin else "member")
    if not is_owner and not is_admin:
        member_role = await service.member_role(project.id, principal.user_row_id)
        if member_role == service.ROLE_MAINTAINER:
            role_value = "maintainer"
    from src.datasets import service as dataset_service

    docs_count, doc_bytes = await dataset_service.project_files_counters(project.id)
    return {
        "id": project.id,
        "slug": project.slug,
        "name": project.name or project.slug,
        "description": project.description,
        "color": project.color,
        "owner": (
            {
                "user_id": owner.id,
                "identifier": owner.identifier,
                "display_name": owner.display_name,
            }
            if owner
            else None
        ),
        "role": role_value,
        "can_manage": await service.can_manage(principal, project),
        # Maintainer/owner/admin: upload and manage project files (plan §16.1).
        "can_manage_files": await service.can_manage_files(principal, project),
        # Delete / transfer the project: owner or super-admin, not admins.
        "can_own": await service.can_own(principal, project),
        "members_count": members,
        "has_soul": bool(read_soul(project.slug).strip()),
        "documents_count": docs_count,
        "default_chat_visibility": getattr(
            project, "default_chat_visibility", "private"
        )
        or "private",
        "created_at": project.created_at,
        "updated_at": project.updated_at,
    }


async def _user_can_join(user_id: str, tenant: str) -> bool:
    """Invitees need the ``projects`` chat feature too (§3): without it they
    could never open the project. Service accounts never join projects."""
    from src.access.policy import can_use_feature

    principal = await load_principal_for(user_id, tenant)
    if getattr(principal, "is_service", False):
        return False
    return can_use_feature(principal, FEATURE)


# --- projects --------------------------------------------------------------------------


#: Length of the SOUL.md excerpt shown on the project cards of the list.
SOUL_EXCERPT_CHARS = 220
#: Members named on a project card (the rest is a "+N").
MEMBERS_PREVIEW = 4


def _soul_excerpt(slug: str) -> Optional[str]:
    """First characters of a project's instructions as plain text.

    The project list uses it to say what a project is about when it has no
    description: Markdown markers (headings, list bullets, emphasis, code,
    links) are dropped and whitespace is collapsed.
    """
    text = read_soul(slug)
    if not text.strip():
        return None
    text = re.sub(r"```.*?```", " ", text, flags=re.S)
    text = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"^\s{0,3}(#{1,6}|[-*+]|\d+[.)]|>)\s+", "", text, flags=re.M)
    text = re.sub(r"[*_`~]+", "", text)
    text = " ".join(text.split())
    if len(text) <= SOUL_EXCERPT_CHARS:
        return text
    return text[:SOUL_EXCERPT_CHARS].rsplit(" ", 1)[0].rstrip(",.;:") + "…"


@router.get("")
async def list_projects(
    auth: ChatAuthIdentity = Depends(require_chat_feature(FEATURE)),
) -> List[Dict[str, Any]]:
    """Projects the caller owns or is a member of (super-admins included:
    the full tenant list is only in the admin panel).

    Each project carries ``last_activity_at``: the later of the project's own
    ``updated_at`` and the caller's most recent chat in it. chat-ui sorts by
    it to show the most recently used projects in the sidebar.

    For the project cards of the ``/projects`` page each item also carries
    ``chats_count`` (the caller's own non-archived chats: chats stay private,
    D3), ``soul_excerpt`` (plain-text start of the instructions, to say what
    the project is about) and ``members_preview`` (owner first, at most
    ``MEMBERS_PREVIEW`` names for the avatar stack).
    """
    principal = await _principal(auth)
    projects = await service.projects_for(principal, _tenant())
    last_chat: Dict[int, Any] = {}
    chats_count: Dict[int, int] = {}
    preview: Dict[int, List[Dict[str, Any]]] = {}
    if projects:
        uid = effective_user_id(auth)
        ids = [p.id for p in projects]
        async with get_async_session_maker()() as session:
            # Latest activity and number of the caller's own chats per project.
            rows = await session.execute(
                select(
                    Conversation.project_id,
                    func.max(Conversation.updated_at),
                    func.count(Conversation.id),
                )
                .where(
                    Conversation.project_id.in_(ids),
                    Conversation.user_id == uid,
                    Conversation.archived_at.is_(None),
                    overview.not_overview_clause(),
                )
                .group_by(Conversation.project_id)
            )
            for pid, ts, count in rows.all():
                last_chat[pid] = ts
                chats_count[pid] = int(count or 0)
            # A few members per project for the cards (owner first).
            members = await session.execute(
                select(
                    ProjectMember.project_id,
                    ProjectMember.role,
                    User.identifier,
                    User.display_name,
                )
                .join(User, User.id == ProjectMember.user_id)
                .where(ProjectMember.project_id.in_(ids))
                .order_by(
                    ProjectMember.project_id,
                    ProjectMember.role.desc(),
                    ProjectMember.id,
                )
            )
            for pid, role, identifier, display_name in members.all():
                bucket = preview.setdefault(pid, [])
                if len(bucket) < MEMBERS_PREVIEW:
                    bucket.append(
                        {
                            "name": display_name or identifier,
                            "is_owner": role == "owner",
                        }
                    )
    out = []
    for p in projects:
        item = await _project_out(p, principal)
        candidates = [t for t in (p.updated_at, last_chat.get(p.id)) if t is not None]
        item["last_activity_at"] = max(candidates, key=_ts_key) if candidates else None
        item["chats_count"] = chats_count.get(p.id, 0)
        item["soul_excerpt"] = _soul_excerpt(p.slug)
        item["members_preview"] = preview.get(p.id, [])
        out.append(item)
    return out


def _ts_key(value: Any) -> str:
    """Sort key for timestamps that may come back naive or aware from SQLite."""
    return value.isoformat()[:19] if hasattr(value, "isoformat") else str(value)[:19]


@router.post("", status_code=201)
async def create_project(
    body: ProjectCreate,
    auth: ChatAuthIdentity = Depends(require_chat_feature(FEATURE)),
) -> Dict[str, Any]:
    """Create a project; the caller becomes its owner. The slug is derived
    from the name and never changes. No limit on the number of projects (A6)."""
    from src.session_workspace import ensure_project_dirs

    principal = await _principal(auth)
    if not principal.user_row_id:
        # Anonymous / single-user mode: nobody could be invited or own it.
        raise HTTPException(400, detail={"code": "project_requires_account"})
    try:
        project = await service.create_project(
            name=body.name,
            description=body.description,
            color=body.color,
            owner_user_id=principal.user_row_id,
            tenant_id=_tenant(),
            created_by=principal.identifier,
        )
    except service.ProjectError as exc:
        raise _error(exc) from exc
    ensure_project_dirs(project.slug)
    return await _project_out(project, principal)


@router.get("/{slug}")
async def get_project(
    slug: str,
    auth: ChatAuthIdentity = Depends(require_chat_feature(FEATURE)),
) -> Dict[str, Any]:
    principal = await _principal(auth)
    return await _project_out(await _enter(slug, principal), principal)


@router.patch("/{slug}")
async def patch_project(
    slug: str,
    body: ProjectPatch,
    auth: ChatAuthIdentity = Depends(require_chat_feature(FEATURE)),
) -> Dict[str, Any]:
    """Rename / describe (owner). The slug never changes."""
    principal = await _principal(auth)
    project = await _manage(slug, principal)
    try:
        updated = await service.update_project(
            project.id,
            name=body.name,
            description=body.description,
            default_chat_visibility=body.default_chat_visibility,
            color=body.color,
        )
    except service.ProjectError as exc:
        raise _error(exc) from exc
    return await _project_out(updated, principal)


@router.delete("/{slug}")
async def delete_project(
    slug: str,
    auth: ChatAuthIdentity = Depends(require_chat_feature(FEATURE)),
) -> Dict[str, Any]:
    """Delete the project and everything it owns, members' chats included (A5).
    Owner only (project admins cannot)."""
    principal = await _principal(auth)
    project = await _own(slug, principal)
    await service.delete_project(project.id)
    return {"ok": True, "slug": slug}


# --- SOUL.md ----------------------------------------------------------------------------


@router.get("/{slug}/soul")
async def get_soul(
    slug: str,
    auth: ChatAuthIdentity = Depends(require_chat_feature(FEATURE)),
) -> Dict[str, Any]:
    from src.projects.settings import get_settings

    principal = await _principal(auth)
    project = await _enter(slug, principal)
    limits = await get_settings(project.tenant_id)
    return {"content": read_soul(project.slug), "max_chars": limits.max_soul_chars}


@router.put("/{slug}/soul")
async def put_soul(
    slug: str,
    body: SoulBody,
    auth: ChatAuthIdentity = Depends(require_chat_feature(FEATURE)),
) -> Dict[str, Any]:
    """Replace ``SOUL.md`` (owner). Applies from the next turn of every chat."""
    principal = await _principal(auth)
    project = await _manage(slug, principal)
    try:
        content = await write_soul(project, body.content)
    except SoulTooLong as exc:
        raise HTTPException(
            422, detail={"code": "project_soul_too_long", "limit": exc.limit}
        ) from exc
    await service.update_project(project.id)  # bump updated_at
    return {"content": content}


# --- files (datasets-backed project file panel, plan §15.2/F4.1) ---------------
#
# Every project owns a hidden ``kind='project'`` dataset created on the first
# upload. Members read/list/download/cite pages; owner, project admin,
# maintainer and super-admin upload, retry, move and delete (can_manage_files).


async def _project_dataset(
    project: Project, *, create: bool = False, created_by: Optional[str] = None
):
    from src.datasets import service as dataset_service

    if not dataset_service.datasets_enabled():
        raise HTTPException(503, detail={"code": "datasets_disabled"})
    if create:
        return await dataset_service.ensure_project_dataset(
            project, created_by=created_by
        )
    return await dataset_service.dataset_for_project(project.id)


def _ds_error(exc) -> HTTPException:
    from src.datasets.errors import DatasetError

    if isinstance(exc, DatasetError):
        return HTTPException(exc.status, detail=exc.detail())
    from src.datasets import storage

    if isinstance(exc, storage.StorageError):
        return HTTPException(exc.status, detail={"code": exc.code, **exc.details})
    return HTTPException(400, detail={"code": str(exc)})


async def _manage_files(project: Project, principal: Principal) -> None:
    if not await service.can_manage_files(principal, project):
        raise HTTPException(403, detail={"code": "project_owner_only"})


@router.get("/{slug}/files")
async def list_project_files(
    slug: str,
    folder: Optional[str] = Query(default=None),
    q: Optional[str] = Query(default=None),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=200, ge=1, le=500),
    auth: ChatAuthIdentity = Depends(require_chat_feature(FEATURE)),
) -> Dict[str, Any]:
    """Files of the project hidden dataset (every member), paginated."""
    from src.datasets import service as dataset_service
    from src.datasets.settings import get_settings as get_dataset_settings

    principal = await _principal(auth)
    project = await _enter(slug, principal)
    ds = await _project_dataset(project)
    limits = await get_dataset_settings(project.tenant_id)
    if ds is None:
        return {
            "files": [],
            "documents": [],
            "total": 0,
            "usage": {"documents": 0, "bytes": 0},
            "limits": limits.as_dict(),
            "can_manage_files": await service.can_manage_files(principal, project),
        }
    docs, total = await dataset_service.list_documents(
        ds.id, folder=folder, q=q, offset=offset, limit=limit
    )
    count, used = await dataset_service.usage(ds.id)
    return {
        "files": [dataset_service.document_out(d) for d in docs],
        "documents": [dataset_service.document_out(d) for d in docs],
        "total": total,
        "usage": {"documents": count, "bytes": used},
        "limits": limits.as_dict(),
        "can_manage_files": await service.can_manage_files(principal, project),
    }


@router.post("/{slug}/files", status_code=201)
async def upload_project_file(
    slug: str,
    request: Request,
    file: UploadFile = File(...),
    folder_path: Optional[str] = Form(default=None),
    on_conflict: Optional[str] = Form(default=None),
    auth: ChatAuthIdentity = Depends(require_chat_feature(FEATURE)),
) -> Dict[str, Any]:
    """Upload one project file (owner/admin/maintainer); creates the hidden dataset."""
    from src.datasets import service as dataset_service, storage
    from src.datasets.errors import DatasetError

    principal = await _principal(auth)
    project = await _enter(slug, principal)
    await _manage_files(project, principal)
    if folder_path is None:
        folder_path = request.query_params.get("folder_path", "")
    if on_conflict is None:
        on_conflict = request.query_params.get("on_conflict", "rename")
    ds = await _project_dataset(project, create=True, created_by=principal.user_row_id)
    try:
        doc, info = await dataset_service.upload_document(
            ds,
            filename=(file.filename or "").strip() or "document",
            chunks=storage.upload_chunks(file),
            folder_path=folder_path or "",
            mime=file.content_type,
            uploaded_by=principal.user_row_id,
            on_conflict=on_conflict or "rename",
        )
    except (DatasetError, storage.StorageError) as exc:
        raise _ds_error(exc) from exc
    out = dataset_service.document_out(doc)
    out.update(
        {"duplicate_of": info.get("duplicate_of"), "replaced": info.get("replaced")}
    )
    return out


async def _project_document(
    project: Project, doc_id: str, *, include_deleting: bool = False
):
    from src.datasets import service as dataset_service

    ds = await _project_dataset(project)
    if ds is None:
        raise HTTPException(404, detail={"code": "document_not_found"})
    doc = await dataset_service.get_document(
        ds.id, doc_id, include_deleting=include_deleting
    )
    if doc is None:
        raise HTTPException(404, detail={"code": "document_not_found"})
    return ds, doc


@router.get("/{slug}/files/model-settings")
async def get_project_model_settings(
    slug: str,
    auth: ChatAuthIdentity = Depends(require_chat_feature(FEATURE)),
) -> Dict[str, Any]:
    """Model overrides of the project hidden dataset (members can read)."""
    from src.datasets import model_settings

    principal = await _principal(auth)
    project = await _enter(slug, principal)
    ds = await _project_dataset(project)
    if ds is None:
        return {
            "embedding": {
                "mode": "default",
                "provider": "openai",
                "base_url": "",
                "model": "",
                "api_key": "",
                "has_api_key": False,
            },
            "rerank": {
                "mode": "default",
                "base_url": "",
                "model": "",
                "api_key": "",
                "has_api_key": False,
            },
            "ocr": {
                "mode": "default",
                "base_url": "",
                "model": "",
                "api_key": "",
                "has_api_key": False,
            },
            "effective_embedding": {},
            "effective_rerank": {},
            "effective_ocr": {},
            "embedding_outdated": False,
            "active_generation": None,
        }
    return await model_settings.model_settings_payload(ds)


@router.put("/{slug}/files/model-settings")
async def put_project_model_settings(
    slug: str,
    body: DatasetModelSettingsPut,
    auth: ChatAuthIdentity = Depends(require_chat_feature(FEATURE)),
) -> Dict[str, Any]:
    """Set default/custom embedding/rerank/OCR overrides for this project only.

    Owner, project admin, maintainer and super-admin may change them; they
    affect only the project's hidden dataset and never the global Settings.
    """
    from src.datasets import model_settings, service as dataset_service

    principal = await _principal(auth)
    project = await _enter(slug, principal)
    await _manage_files(project, principal)
    ds = await _project_dataset(project, create=True, created_by=principal.user_row_id)
    payload = body.model_dump(exclude_unset=True)
    try:
        return await model_settings.save_model_settings(
            ds,
            payload,
            actor=principal.user_row_id,
            allow_private=principal.unrestricted,
        )
    except Exception as exc:  # noqa: BLE001
        raise _ds_error(exc) from exc


@router.post("/{slug}/files/model-settings/probe")
async def probe_project_model_settings(
    slug: str,
    body: ModelSettingsProbeRequest,
    auth: ChatAuthIdentity = Depends(require_chat_feature(FEATURE)),
) -> Dict[str, Any]:
    """Probe GET /models for the project override dialog (stored key if masked)."""
    from src.datasets import model_settings

    principal = await _principal(auth)
    project = await _enter(slug, principal)
    await _manage_files(project, principal)
    ds = await _project_dataset(project)
    try:
        return await model_settings.probe_model_endpoint(
            ds,
            body.section,
            body.base_url,
            provider=body.provider,
            api_key=body.api_key,
            allow_private=principal.unrestricted,
        )
    except Exception as exc:  # noqa: BLE001
        raise _ds_error(exc) from exc


@router.get("/{slug}/files/{doc_id}")
async def get_project_file(
    slug: str,
    doc_id: str,
    auth: ChatAuthIdentity = Depends(require_chat_feature(FEATURE)),
) -> Dict[str, Any]:
    from src.datasets import service as dataset_service

    project = await _enter(slug, await _principal(auth))
    _, doc = await _project_document(project, doc_id)
    out = dataset_service.document_out(doc)
    out["pages"] = [
        dataset_service.page_out(p)
        for p in await dataset_service.document_pages(doc.id, version=doc.version)
    ]
    return out


@router.post("/{slug}/files/{doc_id}/retry")
async def retry_project_file(
    slug: str,
    doc_id: str,
    auth: ChatAuthIdentity = Depends(require_chat_feature(FEATURE)),
) -> Dict[str, Any]:
    from src.datasets import service as dataset_service

    principal = await _principal(auth)
    project = await _enter(slug, principal)
    await _manage_files(project, principal)
    ds, doc = await _project_document(project, doc_id)
    try:
        updated = await dataset_service.retry_document(ds, doc)
    except Exception as exc:  # noqa: BLE001
        raise _ds_error(exc) from exc
    return dataset_service.document_out(updated)


@router.delete("/{slug}/files/{doc_id}")
async def delete_project_file(
    slug: str,
    doc_id: str,
    auth: ChatAuthIdentity = Depends(require_chat_feature(FEATURE)),
) -> Dict[str, Any]:
    from src.datasets import service as dataset_service

    principal = await _principal(auth)
    project = await _enter(slug, principal)
    await _manage_files(project, principal)
    ds, doc = await _project_document(project, doc_id, include_deleting=True)
    if doc.status != "deleting":
        try:
            doc = await dataset_service.delete_document(ds, doc)
        except Exception as exc:  # noqa: BLE001
            raise _ds_error(exc) from exc
    return {"ok": True, "document": dataset_service.document_out(doc)}


@router.patch("/{slug}/files/{doc_id}")
async def patch_project_file(
    slug: str,
    doc_id: str,
    body: Dict[str, Any],
    auth: ChatAuthIdentity = Depends(require_chat_feature(FEATURE)),
) -> Dict[str, Any]:
    """Move/rename a project file (maintainer/owner/admin)."""
    from src.datasets import service as dataset_service

    principal = await _principal(auth)
    project = await _enter(slug, principal)
    await _manage_files(project, principal)
    ds, doc = await _project_document(project, doc_id)
    try:
        updated = await dataset_service.update_document(ds, doc, body or {})
    except Exception as exc:  # noqa: BLE001
        raise _ds_error(exc) from exc
    return dataset_service.document_out(updated)


@router.get("/{slug}/files/{doc_id}/download")
async def download_project_file(
    slug: str,
    doc_id: str,
    auth: ChatAuthIdentity = Depends(require_chat_feature(FEATURE)),
) -> FileResponse:
    """Original file of the project (members), under its display name."""
    from src.datasets import storage

    project = await _enter(slug, await _principal(auth))
    ds, doc = await _project_document(project, doc_id)
    if not ds.users_can_download:
        raise HTTPException(403, detail={"code": "document_download_disabled"})
    if not ds.show_original_documents:
        raise HTTPException(403, detail={"code": "original_documents_disabled"})
    path = storage.original_path(ds.id, doc.id, doc.stored_name)
    if not path.is_file():
        raise HTTPException(404, detail={"code": "document_not_found"})
    return FileResponse(
        path,
        media_type=doc.mime or "application/octet-stream",
        filename=doc.original_name,
        headers={"X-Content-Type-Options": "nosniff"},
    )


@router.get("/{slug}/files/{doc_id}/preview.pdf")
async def preview_project_file_pdf(
    slug: str,
    doc_id: str,
    auth: ChatAuthIdentity = Depends(require_chat_feature(FEATURE)),
):
    """Inline PDF preview of a project file for the chat viewer.

    PDFs return the original; Office/RTF return the ``normalized.pdf`` created
    by the parser. Formats without a PDF answer ``404 preview_unavailable``.
    """
    from src.datasets import storage

    project = await _enter(slug, await _principal(auth))
    ds, doc = await _project_document(project, doc_id)
    if not ds.show_original_documents:
        raise HTTPException(403, detail={"code": "original_documents_disabled"})
    if not ds.users_can_download:
        raise HTTPException(403, detail={"code": "document_download_disabled"})
    path = storage.preview_pdf_path(
        ds.id,
        doc.id,
        doc.original_name,
        doc.stored_name,
        doc.mime,
        doc.version,
    )
    if path is None:
        raise HTTPException(404, detail={"code": "preview_unavailable"})
    return FileResponse(
        path,
        media_type="application/pdf",
        headers={
            "Content-Disposition": 'inline; filename="document.pdf"',
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, max-age=60",
        },
    )


@router.get("/{slug}/files/{doc_id}/pages")
async def list_project_file_pages(
    slug: str,
    doc_id: str,
    auth: ChatAuthIdentity = Depends(require_chat_feature(FEATURE)),
) -> Dict[str, Any]:
    from src.datasets import service as dataset_service

    project = await _enter(slug, await _principal(auth))
    _, doc = await _project_document(project, doc_id)
    pages = await dataset_service.document_pages(doc.id, version=doc.version)
    return {
        "pages": [dataset_service.page_out(p) for p in pages],
        "version": doc.version,
    }


@router.get("/{slug}/files/{doc_id}/pages/{page_no}")
async def get_project_file_page(
    slug: str,
    doc_id: str,
    page_no: int,
    auth: ChatAuthIdentity = Depends(require_chat_feature(FEATURE)),
) -> Dict[str, Any]:
    from src.datasets import service as dataset_service

    project = await _enter(slug, await _principal(auth))
    ds, _doc = await _project_document(project, doc_id)
    try:
        return await dataset_service.read_page_text(ds.id, doc_id, page_no)
    except Exception as exc:  # noqa: BLE001
        raise _ds_error(exc) from exc


# --- members ----------------------------------------------------------------------------


@router.get("/{slug}/members")
async def list_members(
    slug: str,
    auth: ChatAuthIdentity = Depends(require_chat_feature(FEATURE)),
) -> List[Dict[str, Any]]:
    principal = await _principal(auth)
    project = await _enter(slug, principal)
    rows = await service.list_members(project.id)
    for row in rows:
        row["is_owner"] = row["user_id"] == project.owner_user_id
        row["is_me"] = row["user_id"] == principal.user_row_id
    return rows


@router.get("/{slug}/invitable-users")
async def invitable_users(
    slug: str,
    q: Optional[str] = Query(default=None, max_length=128),
    auth: ChatAuthIdentity = Depends(require_chat_feature(FEATURE)),
) -> List[Dict[str, Any]]:
    """Users the owner can invite: active, human, not yet members and allowed
    to use projects. ``q`` filters on identifier, name and email."""
    principal = await _principal(auth)
    project = await _manage(slug, principal)
    needle = (q or "").strip().lower()
    out = []
    for user in await service.invitable_users(project.id):
        text = " ".join(
            str(user.get(k) or "") for k in ("identifier", "display_name", "email")
        ).lower()
        if needle and needle not in text:
            continue
        if await _user_can_join(user["user_id"], project.tenant_id):
            out.append(user)
    return out


@router.post("/{slug}/members", status_code=201)
async def add_member(
    slug: str,
    body: MemberAdd,
    auth: ChatAuthIdentity = Depends(require_chat_feature(FEATURE)),
) -> Dict[str, Any]:
    """Invite an existing user (immediately a member, D6) as ``member`` or
    ``admin``. Owner and project admins may invite with either role."""
    principal = await _principal(auth)
    project = await _manage(slug, principal)
    if not await _user_can_join(body.user_id, project.tenant_id):
        raise HTTPException(400, detail={"code": "user_without_projects_permission"})
    try:
        return await service.add_member(
            project.id, body.user_id, role=body.role, added_by=principal.user_row_id
        )
    except service.ProjectError as exc:
        raise _error(exc) from exc


@router.patch("/{slug}/members/{user_id}")
async def set_member_role(
    slug: str,
    user_id: str,
    body: MemberRole,
    auth: ChatAuthIdentity = Depends(require_chat_feature(FEATURE)),
) -> Dict[str, Any]:
    """Promote a member to project admin or demote an admin (owner and
    admins). The owner's role is changed only by transferring the project."""
    principal = await _principal(auth)
    project = await _manage(slug, principal)
    try:
        return await service.set_member_role(project.id, user_id, body.role)
    except service.ProjectError as exc:
        raise _error(exc) from exc


@router.delete("/{slug}/members/{user_id}")
async def remove_member(
    slug: str,
    user_id: str,
    auth: ChatAuthIdentity = Depends(require_chat_feature(FEATURE)),
) -> Dict[str, Any]:
    """Owner removes a member, or a member leaves (``user_id`` = self)."""
    principal = await _principal(auth)
    project = await _enter(slug, principal)
    leaving = user_id == principal.user_row_id
    if not leaving and not await service.can_manage(principal, project):
        raise HTTPException(403, detail={"code": "project_owner_only"})
    try:
        removed = await service.remove_member(project.id, user_id)
    except service.ProjectError as exc:
        raise _error(exc) from exc
    if not removed:
        raise HTTPException(404, detail={"code": "member_not_found"})
    return {"ok": True}


@router.post("/{slug}/owner")
async def transfer_owner(
    slug: str,
    body: OwnerTransfer,
    auth: ChatAuthIdentity = Depends(require_chat_feature(FEATURE)),
) -> Dict[str, Any]:
    """Give the project to another user (owner only); the previous owner
    stays as admin."""
    principal = await _principal(auth)
    project = await _own(slug, principal)
    if not await _user_can_join(body.user_id, project.tenant_id):
        raise HTTPException(400, detail={"code": "user_without_projects_permission"})
    try:
        await service.transfer_ownership(project.id, body.user_id)
    except service.ProjectError as exc:
        raise _error(exc) from exc
    return await _project_out(await service.get_project(project.id), principal)


# --- chats of the project ----------------------------------------------------------------


@router.get("/{slug}/conversations")
async def list_conversations(
    slug: str,
    limit: int = Query(default=100, ge=1, le=500),
    auth: ChatAuthIdentity = Depends(require_chat_feature(FEATURE)),
) -> List[Dict[str, Any]]:
    """The caller's **own** chats in the project (chats are private, D3).

    ``source`` is the origin of the chat from its metadata: ``scheduled_job``
    for the runs of the caller's project automations (phase 5), so chat-ui
    marks them with an icon on the project page and keeps them out of the
    sidebar, like the classic scheduled chats. ``cron_job_name`` names the
    automation. Both are null for ordinary chats.
    """
    principal = await _principal(auth)
    project = await _enter(slug, principal)
    uid = effective_user_id(auth)
    async with get_async_session_maker()() as session:
        rows = (
            (
                await session.execute(
                    select(Conversation)
                    .where(
                        Conversation.project_id == project.id,
                        Conversation.user_id == uid,
                        Conversation.archived_at.is_(None),
                        Conversation.parent_conversation_id.is_(None),
                        Conversation.spawned_by_conversation_id.is_(None),
                        # The project assistant lives on the home, not in lists.
                        overview.not_overview_clause(),
                    )
                    .order_by(Conversation.updated_at.desc())
                    .limit(limit)
                )
            )
            .scalars()
            .all()
        )

    def _meta(c: Conversation) -> Dict[str, Any]:
        try:
            meta = json.loads(c.metadata_json or "{}")
        except (TypeError, ValueError):
            return {}
        return meta if isinstance(meta, dict) else {}

    out: List[Dict[str, Any]] = []
    for c in rows:
        meta = _meta(c)
        out.append(
            {
                "id": c.id,
                "title": c.title,
                "profile_slug": c.profile_slug,
                # Project folder of the chat (``/v1/projects/<slug>/folders``), null = none.
                "folder_id": c.folder_id,
                "message_count": c.message_count,
                "created_at": c.created_at,
                "updated_at": c.updated_at,
                # Branch of a project chat (fork on message edit): the project
                # page nests it under the chat it was forked from.
                "forked_from_id": c.forked_from_id,
                "source": meta.get("source"),
                "cron_job_name": meta.get("cron_job_name"),
                "visibility": getattr(c, "visibility", "private") or "private",
                "shared_at": c.shared_at,
                "revision": int(getattr(c, "revision", 0) or 0),
                "is_owner": True,
            }
        )
    return out


@router.get("/{slug}/shared-conversations")
async def list_shared_conversations(
    slug: str,
    limit: int = Query(default=100, ge=1, le=500),
    auth: ChatAuthIdentity = Depends(require_chat_feature(FEATURE)),
) -> List[Dict[str, Any]]:
    """Chats shared with every participant of the project.

    All members see the same list (the owner's own shared chats included, with
    ``is_owner: true``); chats stay private until their owner sets
    ``visibility=project``. The owner can still manage the chat from here;
    other members can open and collaborate (see ``src/access/conversations.py``).
    """
    principal = await _principal(auth)
    project = await _enter(slug, principal)
    uid = effective_user_id(auth)
    async with get_async_session_maker()() as session:
        rows = (
            (
                await session.execute(
                    select(Conversation)
                    .where(
                        Conversation.project_id == project.id,
                        Conversation.visibility == "project",
                        Conversation.archived_at.is_(None),
                        Conversation.parent_conversation_id.is_(None),
                        Conversation.spawned_by_conversation_id.is_(None),
                        # The project assistant lives on the home, not in lists.
                        overview.not_overview_clause(),
                    )
                    .order_by(Conversation.updated_at.desc())
                    .limit(limit)
                )
            )
            .scalars()
            .all()
        )
        # Display data of the owners (never emails/identifiers in the list).
        owner_identifiers = {c.user_id for c in rows}
        users_by_identifier: Dict[str, Any] = {}
        if owner_identifiers:
            from src.data.models import User

            for u in (
                (
                    await session.execute(
                        select(User).where(
                            User.tenant_id == project.tenant_id,
                            User.identifier.in_(owner_identifiers),
                        )
                    )
                )
                .scalars()
                .all()
            ):
                users_by_identifier[u.identifier] = u

    out: List[Dict[str, Any]] = []
    for c in rows:
        owner = users_by_identifier.get(c.user_id)
        try:
            meta = json.loads(c.metadata_json or "{}")
        except (TypeError, ValueError):
            meta = {}
        if not isinstance(meta, dict):
            meta = {}
        out.append(
            {
                "id": c.id,
                "title": c.title,
                "profile_slug": c.profile_slug,
                "message_count": c.message_count,
                "created_at": c.created_at,
                "updated_at": c.updated_at,
                "project_id": c.project_id,
                "visibility": "project",
                "is_owner": c.user_id == uid,
                "owner": {
                    "display_name": (
                        (getattr(owner, "display_name", None) or c.user_id)
                        if owner
                        else c.user_id
                    ),
                },
                "source": meta.get("source"),
                "revision": int(getattr(c, "revision", 0) or 0),
                "shared_at": c.shared_at,
            }
        )
    return out


@router.post("/{slug}/conversations", status_code=201)
async def create_conversation(
    slug: str,
    body: ConversationCreate,
    auth: ChatAuthIdentity = Depends(require_chat_feature(FEATURE)),
) -> Dict[str, Any]:
    """Open a new chat inside the project.

    The conversation row is created with ``project_id`` set, so the chat is
    bound to the project from its first byte: its folder is
    ``data/projects/<slug>/sessions/<id>/`` and the project cannot change
    afterwards (§5.5). chat-ui then opens ``/c/<id>``.

    ``id`` (optional) lets the client choose the chat id; calling again with
    the id of the caller's own chat of this project is a no-op that returns
    it, any other existing id answers ``409 conversation_exists``.
    """
    from src.access.policy import ProfileAccessDenied, resolve_profile_for
    from src.session_workspace import bind_session_project, ensure_session_dirs

    principal = await _principal(auth)
    project = await _enter(slug, principal)
    try:
        profile = resolve_profile_for(principal, body.profile)
    except ProfileAccessDenied as exc:
        raise HTTPException(
            403, detail={"code": "profile_not_allowed", "allowed": exc.allowed}
        ) from exc
    uid = effective_user_id(auth)
    cid = new_uuid7_str()
    if body.id:
        # Only canonical UUIDs: the id becomes a folder name on disk.
        try:
            cid = str(uuid.UUID(body.id))
        except ValueError as exc:
            raise HTTPException(422, detail="invalid_conversation_id") from exc
        async with get_async_session_maker()() as session:
            existing = await session.get(Conversation, cid)
        if existing is not None:
            # Retry of the same create (upload then send): same caller, same
            # project -> answer with the chat as it is. Anything else is taken.
            if existing.user_id == uid and existing.project_id == project.id:
                return {
                    "id": cid,
                    "project_slug": project.slug,
                    "profile_slug": existing.profile_slug,
                }
            raise HTTPException(409, detail="conversation_exists")
    default_visibility = (
        getattr(project, "default_chat_visibility", "private") or "private"
    )
    if default_visibility not in ("private", "project"):
        default_visibility = "private"
    async with get_async_session_maker()() as session:
        session.add(
            Conversation(
                id=cid,
                tenant_id=project.tenant_id,
                user_id=uid,
                profile_slug=profile,
                title=body.title,
                project_id=project.id,
                visibility=default_visibility,
                shared_at=(
                    datetime.now(timezone.utc)
                    if default_visibility == "project"
                    else None
                ),
                shared_by_user_id=(uid if default_visibility == "project" else None),
                metadata_json=json.dumps({}),
                tags_json=json.dumps([]),
            )
        )
        await session.commit()
    bind_session_project(cid, project.slug)
    ensure_session_dirs(cid)
    return {
        "id": cid,
        "project_slug": project.slug,
        "profile_slug": profile,
        "visibility": default_visibility,
    }


# --- project assistant (one private chat per member) --------------------------------


class OverviewChatBody(BaseModel):
    #: Archive the current assistant chat and start an empty one.
    reset: bool = False
    #: Starting agent; the default (or first allowed) one when omitted.


# One lock per (project, user): the page may ask twice at once (two tabs, React
# double effects) and must get the same chat. The backend runs one worker.
_OVERVIEW_LOCKS: Dict[tuple, asyncio.Lock] = {}


@router.post("/{slug}/overview-chat")
async def open_overview_chat(
    slug: str,
    body: OverviewChatBody,
    auth: ChatAuthIdentity = Depends(require_chat_feature(FEATURE)),
) -> Dict[str, Any]:
    """The caller's project assistant chat (``src/projects/overview.py``),
    created on first use. Idempotent unless ``reset`` is set. chat-ui shows it
    on the project home; it is always private.
    """
    from src.access.policy import ProfileAccessDenied, resolve_profile_for
    from src.session_workspace import bind_session_project, ensure_session_dirs

    principal = await _principal(auth)
    project = await _enter(slug, principal)
    uid = effective_user_id(auth)
    async with _OVERVIEW_LOCKS.setdefault((project.id, uid), asyncio.Lock()):
        row = await overview.get_overview_chat(project.id, uid)
        if row is not None and body.reset:
            await overview.archive_overview_chats(project.id, uid)
            row = None
        if row is None:
            try:
                # The assistant has its own fixed behaviour
                # (``overview.assistant_profile``): the row only needs an agent
                # the member may use, the default or the first allowed one.
                profile = resolve_profile_for(principal, "aion_std")
            except ProfileAccessDenied as exc:
                raise HTTPException(
                    403, detail={"code": "profile_not_allowed", "allowed": exc.allowed}
                ) from exc
            row = await overview.create_overview_chat(project, uid, profile)
            bind_session_project(row.id, project.slug)
            ensure_session_dirs(row.id)
    return {"id": row.id, "profile_slug": row.profile_slug}


# --- folders of the caller's chats in the project ------------------------------------
#
# Same folders as the classic chat-ui sidebar (``src/api/chat_folders.py``),
# scoped to the project: each member organises **their own** chats (chats are
# private, D3), one level only. Reading and writing only needs access to the
# project, not ownership.


@router.get("/{slug}/folders")
async def list_project_folders(
    slug: str,
    auth: ChatAuthIdentity = Depends(require_chat_feature(FEATURE)),
) -> List[Dict[str, Any]]:
    """The caller's folders in the project, in sidebar order, with chat counts."""
    project = await _enter(slug, await _principal(auth))
    return await chat_folders.list_folders(effective_user_id(auth), project.id)


@router.post("/{slug}/folders", status_code=201)
async def create_project_folder(
    slug: str,
    body: chat_folders.FolderCreateBody,
    auth: ChatAuthIdentity = Depends(require_chat_feature(FEATURE)),
) -> Dict[str, Any]:
    """Create a folder in the project (409 ``folder_name_taken`` within the project)."""
    project = await _enter(slug, await _principal(auth))
    return await chat_folders.create_folder(
        effective_user_id(auth), body.name, project.id
    )


@router.patch("/{slug}/folders/{folder_id}")
async def update_project_folder(
    slug: str,
    folder_id: str,
    body: chat_folders.FolderUpdateBody,
    auth: ChatAuthIdentity = Depends(require_chat_feature(FEATURE)),
) -> Dict[str, Any]:
    """Rename / reorder one of the caller's folders of the project."""
    project = await _enter(slug, await _principal(auth))
    return await chat_folders.update_folder(
        effective_user_id(auth), folder_id, body, project.id
    )


@router.delete("/{slug}/folders/{folder_id}")
async def delete_project_folder(
    slug: str,
    folder_id: str,
    auth: ChatAuthIdentity = Depends(require_chat_feature(FEATURE)),
) -> Dict[str, Any]:
    """Delete one of the caller's folders; its chats stay in the project, folder-less."""
    project = await _enter(slug, await _principal(auth))
    return await chat_folders.delete_folder(
        effective_user_id(auth), folder_id, project.id
    )


@router.put("/{slug}/conversations/{conv_id}/folder")
async def move_project_conversation(
    slug: str,
    conv_id: str,
    body: chat_folders.ConversationFolderBody,
    auth: ChatAuthIdentity = Depends(require_chat_feature(FEATURE)),
) -> Dict[str, Any]:
    """File one of the caller's project chats in a project folder (``null`` = none).

    ``422 folder_project_mismatch`` when the chat is not a chat of this project.
    """
    project = await _enter(slug, await _principal(auth))
    return await chat_folders.move_conversation(
        effective_user_id(auth), conv_id, body.folder_id, project.id
    )
