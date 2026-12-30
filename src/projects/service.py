"""Projects, members and the project access rule (``PLAN_projects.md`` §3-§4).

Single entry point for project data: every caller (the legacy SQL
QueryMemory service today, the ``/v1/projects`` and ``/admin/projects`` APIs
from phase 2) goes through these functions instead of querying
``projects`` / ``project_members`` directly, so the rules live in one place:

- membership is keyed by ``users.id`` (``project_members``); only existing,
  active, human users can be invited (service accounts cannot);
- three roles: ``owner``, ``admin`` and ``member``. ``projects.owner_user_id``
  is *the* owner, who cannot be removed (ownership is transferred first) and
  is the only one who deletes the project or hands it over. ``admin`` members
  are co-managers chosen by the owner (or another admin): they edit the
  project, its documents, members and memory like the owner, so a project is
  not stuck when its owner is away;
- access rule, evaluated on every request (§3)::

      super-admin  OR  (chat feature "projects"  AND  member or owner)

- the slug is generated once from the name and never changes (it will name
  the project folder, phase 1).

Errors are raised as :class:`ProjectError` (a ``ValueError`` whose message is
a stable code, e.g. ``already_member``), which the APIs map to HTTP statuses.
"""

from __future__ import annotations

import logging
import re
import unicodedata
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from sqlalchemy import case, delete, func, select

from src.data.engine import get_async_session_maker
from src.data.models import ChatFolder, Project, ProjectMember, User
from src.ui_look import clean_color

logger = logging.getLogger("aion.projects")

ROLE_OWNER = "owner"
ROLE_ADMIN = "admin"
#: Project maintainer (plan §16.1): uploads/manages files, no member/settings
#: management and no project lifecycle rights.
ROLE_MAINTAINER = "maintainer"
ROLE_MEMBER = "member"
ROLES = (ROLE_OWNER, ROLE_ADMIN, ROLE_MAINTAINER, ROLE_MEMBER)
#: Roles that may be given by an invite or a role change. ``owner`` is never
#: assignable this way: there is one owner, changed only by
#: :func:`transfer_ownership`.
ASSIGNABLE_ROLES = (ROLE_ADMIN, ROLE_MAINTAINER, ROLE_MEMBER)
#: Roles that manage the project (``can_manage``).
MANAGER_ROLES = frozenset({ROLE_OWNER, ROLE_ADMIN})

# Chat feature id that grants creating and joining projects
# (``src.access.policy.FEATURE_PROJECTS``; repeated as a literal to keep this
# module importable without the access layer at import time).
FEATURE_PROJECTS = "projects"

_SLUG_MAX = 64


class ProjectError(ValueError):
    """A refused project operation; ``str(exc)`` is a stable error code.

    Codes: ``not_found``, ``forbidden``, ``already_member``,
    ``user_not_found``, ``user_not_invitable``, ``project_members_limit``,
    ``cannot_remove_owner``, ``cannot_change_owner_role``, ``invalid_role``,
    ``member_not_found``, ``project_exists``, ``invalid_name``.
    """

    def __init__(self, code: str, **details: Any):
        super().__init__(code)
        self.code = code
        self.details = details


def _tenant(tenant_id: Optional[str] = None) -> str:
    """Effective tenant: explicit value, else ``AION_DEFAULT_TENANT_ID``."""
    import os

    t = (tenant_id or os.getenv("AION_DEFAULT_TENANT_ID") or "default").strip()
    return t or "default"


def _now() -> datetime:
    return datetime.now(timezone.utc)


# --- slugs ----------------------------------------------------------------------


def slugify(name: str) -> str:
    """URL/folder-safe slug from a project name: ascii, lower case,
    ``[a-z0-9-]``, at most 64 chars (``project`` when nothing is left)."""
    ascii_name = (
        unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode()
    )
    s = re.sub(r"[^a-z0-9]+", "-", ascii_name.lower()).strip("-")
    return s[:_SLUG_MAX].strip("-") or "project"


# Slugs a project never gets: ``default`` was the legacy shared project every
# user was auto-joined to (deleted in phase 6, migration ``w1t2z3r051``). Its
# folder may still be on disk and Mnemos ignores ``project:default``
# (``src.memory.mnemos.scope.LEGACY_SHARED_PROJECT``), so a new project named
# "Default" gets ``default-2``.
RESERVED_SLUGS = frozenset({"default"})


async def _unique_slug(session, tenant: str, base: str) -> str:
    """``base`` or ``base-2``, ``base-3``… the first one free in the tenant
    and not reserved (``RESERVED_SLUGS``)."""
    taken = set(
        (
            await session.execute(
                select(Project.slug).where(
                    Project.tenant_id == tenant,
                    Project.slug.like(f"{base[: _SLUG_MAX - 4]}%"),
                )
            )
        )
        .scalars()
        .all()
    )
    taken |= RESERVED_SLUGS
    if base not in taken:
        return base
    n = 2
    while True:
        suffix = f"-{n}"
        candidate = base[: _SLUG_MAX - len(suffix)] + suffix
        if candidate not in taken:
            return candidate
        n += 1


# --- lookups ----------------------------------------------------------------------


async def resolve_user(
    key: Optional[str], tenant_id: Optional[str] = None
) -> Optional[str]:
    """``users.id`` from a chat identifier or a row id (``None`` = no user,
    e.g. the anonymous / single-user mode)."""
    from src.access.principal import resolve_user_row_id

    return await resolve_user_row_id(key, _tenant(tenant_id))


async def get_project(
    project_id: Optional[int] = None,
    *,
    slug: Optional[str] = None,
    tenant_id: Optional[str] = None,
) -> Optional[Project]:
    """Project by id, or by slug within the tenant (detached row)."""
    async with get_async_session_maker()() as session:
        if project_id is not None:
            return await session.get(Project, project_id)
        if not slug:
            return None
        return (
            (
                await session.execute(
                    select(Project).where(
                        Project.tenant_id == _tenant(tenant_id),
                        Project.slug == slug.strip().lower(),
                    )
                )
            )
            .scalars()
            .first()
        )


async def member_role(project_id: int, user_row_id: Optional[str]) -> Optional[str]:
    """Role of a user in a project, ``None`` when not a member."""
    if not user_row_id:
        return None
    async with get_async_session_maker()() as session:
        return (
            await session.execute(
                select(ProjectMember.role).where(
                    ProjectMember.project_id == project_id,
                    ProjectMember.user_id == user_row_id,
                )
            )
        ).scalar_one_or_none()


async def member_count(project_id: int) -> int:
    """Number of members of a project (owner included)."""
    async with get_async_session_maker()() as session:
        return int(
            (
                await session.execute(
                    select(func.count())
                    .select_from(ProjectMember)
                    .where(ProjectMember.project_id == project_id)
                )
            ).scalar()
            or 0
        )


async def list_members(project_id: int) -> List[Dict[str, Any]]:
    """Members with their identifier and display name: owner first, then
    admins, then members (alphabetical inside each role)."""
    # Explicit rank: the role strings do not sort in the wanted order.
    rank = case(
        (ProjectMember.role == ROLE_OWNER, 0),
        (ProjectMember.role == ROLE_ADMIN, 1),
        (ProjectMember.role == ROLE_MAINTAINER, 2),
        else_=3,
    )
    async with get_async_session_maker()() as session:
        rows = (
            await session.execute(
                select(ProjectMember, User.identifier, User.display_name)
                .join(User, User.id == ProjectMember.user_id)
                .where(ProjectMember.project_id == project_id)
                .order_by(rank, User.identifier)
            )
        ).all()
    return [
        {
            "user_id": m.user_id,
            "identifier": ident,
            "display_name": display,
            "role": m.role,
            "added_by": m.added_by,
            "added_at": m.added_at,
        }
        for m, ident, display in rows
    ]


# --- access rule ------------------------------------------------------------------


def _feature_allowed(principal) -> bool:
    from src.access.policy import can_use_feature

    return can_use_feature(principal, FEATURE_PROJECTS)


async def can_access(principal, project: Project) -> bool:
    """May ``principal`` enter ``project`` (§3)?

    Super-admins always may. Everybody else needs the ``projects`` chat
    feature *and* to be the owner or a member. Losing the feature hides every
    project but keeps the membership, so it comes back with the permission.
    """
    if principal.is_superadmin:
        return True
    if not _feature_allowed(principal):
        return False
    if principal.user_row_id and project.owner_user_id == principal.user_row_id:
        return True
    return await member_role(project.id, principal.user_row_id) is not None


async def is_owner(principal, project: Project) -> bool:
    """True if the principal is the project's owner (role, not super-admin)."""
    uid = principal.user_row_id
    if not uid:
        return False
    if project.owner_user_id == uid:
        return True
    return await member_role(project.id, uid) == ROLE_OWNER


async def is_manager(principal, project: Project) -> bool:
    """True if the principal is the owner or an ``admin`` member of the
    project (role only: super-admin and feature are checked by callers)."""
    if await is_owner(principal, project):
        return True
    return await member_role(project.id, principal.user_row_id) == ROLE_ADMIN


async def can_manage(principal, project: Project) -> bool:
    """May the principal edit the project, its documents and members?
    Owner or project admin (with the feature), or super-admin (D1, D4)."""
    if principal.is_superadmin:
        return True
    return _feature_allowed(principal) and await is_manager(principal, project)


async def can_manage_files(principal, project: Project) -> bool:
    """May the principal upload/replace/move/delete/retry project files?

    Owner, project admin, **maintainer** and super-admin (plan §16.1). The
    maintainer role can manage files but not members, roles, settings or the
    project lifecycle."""
    if principal.is_superadmin:
        return True
    if not _feature_allowed(principal):
        return False
    if await is_manager(principal, project):
        return True
    return await member_role(project.id, principal.user_row_id) == ROLE_MAINTAINER


async def can_own(principal, project: Project) -> bool:
    """May the principal delete the project or transfer its ownership?
    Only the owner (with the feature) or a super-admin: project admins manage
    the project but cannot destroy it or give it away."""
    if principal.is_superadmin:
        return True
    return _feature_allowed(principal) and await is_owner(principal, project)


async def can_edit_project_memory(
    user_key: Optional[str], slug: Optional[str], tenant_id: Optional[str] = None
) -> bool:
    """May this caller add or delete project-memory notes *by hand* (D9)?

    The project memory is shared by every member but written by the agent;
    by hand (chat-ui buttons, ``POST`` / ``DELETE`` notes, the agent's
    ``memory_forget``) only the project **owner** or a project **admin** may
    add or remove notes.
    Super-admins and the anonymous single-user mode (no ``users`` row) count
    as owners, like everywhere in the access layer. ``user_key`` is the chat
    identifier or the ``users.id``. Unknown project -> False.
    """
    from src.access.principal import load_principal_for

    principal = await load_principal_for(user_key, _tenant(tenant_id))
    if principal.unrestricted:
        return True
    project = await get_project(slug=slug, tenant_id=tenant_id) if slug else None
    if project is None:
        return False
    return await is_manager(principal, project)


async def projects_for(principal, tenant_id: Optional[str] = None) -> List[Project]:
    """Non-archived projects the principal owns or is a member of.

    Used by the chat-ui list (sidebar, ``/projects`` page). Super-admins too
    see only their own projects here: the whole tenant list belongs to the
    admin panel (``/admin/projects``), not to the chat. They skip the feature
    check and keep entering any project by link (``can_access``).
    """
    tenant = _tenant(tenant_id)
    if not principal.user_row_id:
        return []
    if not principal.is_superadmin and not _feature_allowed(principal):
        return []
    async with get_async_session_maker()() as session:
        member_ids = select(ProjectMember.project_id).where(
            ProjectMember.user_id == principal.user_row_id
        )
        q = select(Project).where(
            Project.tenant_id == tenant,
            Project.archived_at.is_(None),
            (Project.owner_user_id == principal.user_row_id)
            | Project.id.in_(member_ids),
        )
        return list((await session.execute(q.order_by(Project.slug))).scalars().all())


# --- members ----------------------------------------------------------------------


async def validate_invitee(
    user_row_id: Optional[str], tenant_id: Optional[str] = None
) -> User:
    """The user to invite, if invitable: existing, same tenant, human, not
    disabled. Raises ``user_not_found`` / ``user_not_invitable``.

    Service accounts cannot join projects: they have no chat-ui and would
    read the members' shared memory through API keys.
    """
    tenant = _tenant(tenant_id)
    if not user_row_id:
        raise ProjectError("user_not_found")
    async with get_async_session_maker()() as session:
        user = await session.get(User, user_row_id)
    if user is None or user.tenant_id != tenant:
        raise ProjectError("user_not_found")
    if (user.account_type or "human") != "human" or user.disabled_at is not None:
        raise ProjectError("user_not_invitable")
    return user


async def invitable_users(project_id: int) -> List[Dict[str, Any]]:
    """Users that may join ``project_id``: same tenant, human, not disabled,
    not already a member; sorted by identifier. Feeds the member pickers."""
    project = await get_project(project_id)
    if project is None:
        raise ProjectError("not_found")
    async with get_async_session_maker()() as session:
        members = select(ProjectMember.user_id).where(
            ProjectMember.project_id == project_id
        )
        rows = (
            await session.execute(
                select(User.id, User.identifier, User.display_name, User.email)
                .where(
                    User.tenant_id == project.tenant_id,
                    User.account_type == "human",
                    User.disabled_at.is_(None),
                    User.id.not_in(members),
                )
                .order_by(func.lower(User.identifier))
            )
        ).all()
    return [
        {"user_id": uid, "identifier": ident, "display_name": name, "email": email}
        for uid, ident, name, email in rows
    ]


async def add_member(
    project_id: int,
    user_row_id: str,
    *,
    role: str = ROLE_MEMBER,
    added_by: Optional[str] = None,
    validate: bool = True,
) -> Dict[str, Any]:
    """Add a user to a project (immediately, no acceptance step: D6).

    Checks the invitee (``validate_invitee``) and the per-project members
    limit (``project_settings.max_members``). ``role`` is ``member`` or
    ``admin`` (``invalid_role`` otherwise; the owner is set only by
    ``create_project`` / ``transfer_ownership``). Returns the member row as a
    dict.
    """
    if role not in ASSIGNABLE_ROLES:
        raise ProjectError("invalid_role")
    project = await get_project(project_id)
    if project is None:
        raise ProjectError("not_found")
    if validate:
        await validate_invitee(user_row_id, project.tenant_id)
    from src.projects.settings import get_settings

    limits = await get_settings(project.tenant_id)
    async with get_async_session_maker()() as session:
        existing = (
            (
                await session.execute(
                    select(ProjectMember).where(
                        ProjectMember.project_id == project_id,
                        ProjectMember.user_id == user_row_id,
                    )
                )
            )
            .scalars()
            .first()
        )
        if existing is not None:
            raise ProjectError("already_member")
        count = int(
            (
                await session.execute(
                    select(func.count())
                    .select_from(ProjectMember)
                    .where(ProjectMember.project_id == project_id)
                )
            ).scalar()
            or 0
        )
        if count >= limits.max_members:
            raise ProjectError("project_members_limit", limit=limits.max_members)
        row = ProjectMember(
            project_id=project_id,
            user_id=user_row_id,
            role=role,
            added_by=added_by,
        )
        session.add(row)
        await session.commit()
        await session.refresh(row)
        return {
            "user_id": row.user_id,
            "role": row.role,
            "added_by": row.added_by,
            "added_at": row.added_at,
        }


async def remove_member(project_id: int, user_row_id: str) -> bool:
    """Remove a member. The owner cannot be removed (``cannot_remove_owner``):
    transfer the ownership first. Returns False when not a member.

    The removed user's automations of the project are paused (phase 5,
    ``pause_reason = project_access_lost``): they are private to their
    creator, so nobody else could run or see them anyway."""
    project = await get_project(project_id)
    if project is None:
        raise ProjectError("not_found")
    if project.owner_user_id and project.owner_user_id == user_row_id:
        raise ProjectError("cannot_remove_owner")
    async with get_async_session_maker()() as session:
        res = await session.execute(
            delete(ProjectMember).where(
                ProjectMember.project_id == project_id,
                ProjectMember.user_id == user_row_id,
            )
        )
        await session.commit()
        removed = (res.rowcount or 0) > 0
    if removed:
        from src.projects.automations import pause_member_jobs

        await pause_member_jobs(project_id, user_row_id)
    return removed


async def set_member_role(
    project_id: int, user_row_id: str, role: str
) -> Dict[str, Any]:
    """Promote a member to ``admin`` or demote an admin to ``member``.

    The owner's role never changes here (``cannot_change_owner_role``:
    transfer the ownership instead); ``owner`` is not an assignable role
    (``invalid_role``). Raises ``member_not_found`` when the user is not a
    member. Returns the updated member row as a dict.
    """
    if role not in ASSIGNABLE_ROLES:
        raise ProjectError("invalid_role")
    project = await get_project(project_id)
    if project is None:
        raise ProjectError("not_found")
    if project.owner_user_id and project.owner_user_id == user_row_id:
        raise ProjectError("cannot_change_owner_role")
    async with get_async_session_maker()() as session:
        row = (
            (
                await session.execute(
                    select(ProjectMember).where(
                        ProjectMember.project_id == project_id,
                        ProjectMember.user_id == user_row_id,
                    )
                )
            )
            .scalars()
            .first()
        )
        if row is None:
            raise ProjectError("member_not_found")
        # A stray ``owner`` row that is not ``projects.owner_user_id`` (legacy
        # data) is treated like the owner: never demoted from here.
        if row.role == ROLE_OWNER:
            raise ProjectError("cannot_change_owner_role")
        row.role = role
        await session.commit()
        await session.refresh(row)
        return {
            "user_id": row.user_id,
            "role": row.role,
            "added_by": row.added_by,
            "added_at": row.added_at,
        }


async def transfer_ownership(project_id: int, new_owner_user_id: str) -> None:
    """Make ``new_owner_user_id`` the owner; the previous owner stays as an
    ``admin`` (they managed the project until now, so they keep managing it;
    the new owner can demote them). The new owner must be invitable (joined
    if needed)."""
    project = await get_project(project_id)
    if project is None:
        raise ProjectError("not_found")
    await validate_invitee(new_owner_user_id, project.tenant_id)
    async with get_async_session_maker()() as session:
        row = await session.get(Project, project_id)
        previous = row.owner_user_id
        members = {
            m.user_id: m
            for m in (
                await session.execute(
                    select(ProjectMember).where(ProjectMember.project_id == project_id)
                )
            ).scalars()
        }
        if previous and previous in members:
            members[previous].role = ROLE_ADMIN
        if new_owner_user_id in members:
            members[new_owner_user_id].role = ROLE_OWNER
        else:
            session.add(
                ProjectMember(
                    project_id=project_id, user_id=new_owner_user_id, role=ROLE_OWNER
                )
            )
        row.owner_user_id = new_owner_user_id
        row.updated_at = _now()
        await session.commit()


# --- projects ---------------------------------------------------------------------


def _color(value: Optional[str]) -> Optional[str]:
    """Valid card colour id, or the ``invalid_color`` domain error."""
    try:
        return clean_color(value)
    except ValueError:
        raise ProjectError("invalid_color") from None


async def create_project(
    *,
    name: str,
    owner_user_id: Optional[str],
    tenant_id: Optional[str] = None,
    description: Optional[str] = None,
    created_by: Optional[str] = None,
    color: Optional[str] = None,
) -> Project:
    """Create a project and register its owner as ``owner`` member.

    The slug is generated from ``name`` (unique in the tenant, never a
    reserved one) and never changes. ``owner_user_id`` may be ``None`` only
    in the anonymous mode (no users table rows): the ``created_by`` string
    then identifies the creator.
    """
    tenant = _tenant(tenant_id)
    clean_name = (name or "").strip()
    if not clean_name:
        raise ProjectError("invalid_name")
    async with get_async_session_maker()() as session:
        final_slug = await _unique_slug(session, tenant, slugify(clean_name))
        row = Project(
            tenant_id=tenant,
            slug=final_slug,
            name=clean_name,
            description=(description or "").strip() or None,
            color=_color(color),
            owner_user_id=owner_user_id,
            created_by=created_by or owner_user_id,
            updated_at=_now(),
        )
        session.add(row)
        await session.flush()
        if owner_user_id:
            session.add(
                ProjectMember(
                    project_id=row.id,
                    user_id=owner_user_id,
                    role=ROLE_OWNER,
                    added_by=owner_user_id,
                )
            )
        await session.commit()
        await session.refresh(row)
        return row


async def update_project(
    project_id: int,
    *,
    name: Optional[str] = None,
    description: Optional[str] = None,
    default_chat_visibility: Optional[str] = None,
    color: Optional[str] = None,
) -> Project:
    """Rename / describe a project and set the default visibility of new chats.

    The slug never changes. ``default_chat_visibility`` accepts ``private`` or
    ``project`` and applies only to chats created afterwards; the API validates
    the caller (owner/admin) and the value before calling this helper.
    """
    async with get_async_session_maker()() as session:
        row = await session.get(Project, project_id)
        if row is None:
            raise ProjectError("not_found")
        if name is not None and name.strip():
            row.name = name.strip()
        if description is not None:
            row.description = description.strip() or None
        if default_chat_visibility is not None:
            if default_chat_visibility not in ("private", "project"):
                raise ProjectError("invalid_visibility")
            row.default_chat_visibility = default_chat_visibility
        if color is not None:
            row.color = _color(color)
        row.updated_at = _now()
        await session.commit()
        await session.refresh(row)
        return row


async def delete_project(project_id: int) -> bool:
    """Delete a project and everything it owns (A5): its chats (DB rows and
    session folders), the members' chat folders of the project and the
    ``data/projects/<slug>/`` folder
    (``src.runtime.conversation_purge.purge_project``), then the row with
    members, documents and cached queries (FK cascade) and its Mnemos project memory
    (notes are keyed by slug, without FK). The members' automations of the
    project go first (phase 5), so no run can start in a half-deleted project."""
    project = await get_project(project_id)
    if project is None:
        return False
    from src.projects.automations import delete_project_jobs
    from src.runtime.conversation_purge import purge_project

    await delete_project_jobs(project_id)
    await purge_project(project_id, tenant_id=project.tenant_id)
    # Hidden project dataset: fetch and delete Qdrant points, files and DB
    # rows BEFORE deleting the Project row (the FK cascade would otherwise
    # remove the dataset row first and leave vectors/files orphaned).
    try:
        from src.datasets import service as dataset_service
        from src.datasets import worker as dataset_worker

        ds = await dataset_service.dataset_for_project(project_id)
        if ds is not None:
            await dataset_worker.handle_delete_dataset({"dataset_id": ds.id})
    except Exception as exc:  # noqa: BLE001 - never block project deletion
        logger.warning("project dataset cleanup failed for %s: %s", project.slug, exc)
    async with get_async_session_maker()() as session:
        # Members' chat folders of the project: explicit, because SQLite may
        # run without foreign keys (the FK is ON DELETE CASCADE).
        await session.execute(
            delete(ChatFolder).where(ChatFolder.project_id == project_id)
        )
        await session.execute(delete(Project).where(Project.id == project_id))
        await session.commit()
    await delete_project_memory(project.tenant_id, project.slug)
    return True


async def delete_project_memory(tenant_id: str, slug: str) -> int:
    """Remove every Mnemos note and digest of ``project:<slug>``.

    Called on project deletion: notes have no FK to ``projects`` and would
    otherwise reappear in a future project reusing the slug. Returns the
    number of deleted notes; failures are logged, never raised (the project
    row is already gone).
    """
    try:
        from src.memory.mnemos.scope import project_scope
        from src.memory.mnemos.store import delete_scope

        return await delete_scope(project_scope(tenant_id, slug))
    except Exception as exc:  # pragma: no cover - defensive
        logger.warning("project memory cleanup failed for %s: %s", slug, exc)
        return 0
