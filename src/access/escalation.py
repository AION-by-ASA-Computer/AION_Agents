"""Anti-escalation rules of the admin panel (access control, Phases 5-6).

Holders of the ``accounts`` permission manage accounts; holders of
``groups`` manage groups, their rules, who is in them and the **personal
rules** of each user, and may therefore give **any** permission to anyone,
with these exceptions for non-super-admins (``PLAN_access_control.md`` §5.2,
§6.3, ``STUDIO_permessi_utente.md``):

- ``self``               never on their own account, personal rules or groups;
- ``own_group``          never on a group they belong to (otherwise they could
                         grant themselves permissions through the group) unless
                         that group has ``members_can_edit`` on, and they cannot
                         join a group;
- ``superadmin_target``  never on a super-admin (account, rules, groups,
                         password, 2FA, SSO identities), never on a group
                         containing a super-admin;
- ``admin_role_reserved`` only super-admins give or remove the ``admin`` role
                         (users are created as normal users);
- ``groups_permission_required`` choosing the groups or the personal rules
                         of an account (also at creation) needs the
                         ``groups`` permission; without it new accounts join
                         the default group, if the admin set one.

Super-admins (and the ``AION_ADMIN_PASSWORD_AUTH=0`` dev escape hatch) are
never limited. Endpoints call these guards *after* the route permission
check of ``require_admin_role``; a refusal is ``403`` with
``{"code": "permission_denied", "reason": ...}``.

Used by ``src/api/admin.py`` (users), ``src/api/admin_groups.py`` and
``src/api/admin_auth_mode.py``.
"""

from __future__ import annotations

from typing import Iterable, List, Optional, Set

from fastapi import HTTPException
from sqlalchemy import select

from src.access.principal import SUPERADMIN_ROLE
from src.data.engine import get_async_session_maker
from src.data.models import User, UserGroupMember

REASON_SELF = "self"
REASON_OWN_GROUP = "own_group"
REASON_SUPERADMIN = "superadmin_target"
REASON_ADMIN_ROLE = "admin_role_reserved"
# Assigning accounts to groups needs the ``groups`` permission (Phase 6).
REASON_GROUPS_PERMISSION = "groups_permission_required"


def _deny(reason: str) -> HTTPException:
    return HTTPException(
        403,
        detail={
            "code": "permission_denied",
            "reason": reason,
            "message": "This change is reserved to super-admins",
        },
    )


def _is_unrestricted(auth) -> bool:
    """Super-admin caller, or admin auth disabled (dev escape hatch)."""
    from src.api.auth_login import admin_password_auth_enabled

    if not admin_password_auth_enabled():
        return True
    return SUPERADMIN_ROLE in (auth.roles or [])


async def superadmin_ids(user_ids: Iterable[str]) -> Set[str]:
    """Those of ``user_ids`` that hold the ``admin`` role (read from the DB)."""
    from src.data.user_password import get_roles

    ids = [u for u in user_ids if u]
    if not ids:
        return set()
    async with get_async_session_maker()() as session:
        rows = (
            (await session.execute(select(User).where(User.id.in_(ids))))
            .scalars()
            .all()
        )
    return {u.id for u in rows if SUPERADMIN_ROLE in get_roles(u)}


async def _group_member_ids(group_id: str) -> List[str]:
    async with get_async_session_maker()() as session:
        return list(
            (
                await session.execute(
                    select(UserGroupMember.user_id).where(
                        UserGroupMember.group_id == group_id
                    )
                )
            ).scalars()
        )


async def ensure_can_manage_user(auth, target_user_id: str) -> None:
    """Refuse changes to the caller's own account or to a super-admin."""
    if _is_unrestricted(auth):
        return
    if target_user_id and target_user_id == auth.user_row_id:
        raise _deny(REASON_SELF)
    if await superadmin_ids([target_user_id]):
        raise _deny(REASON_SUPERADMIN)


def ensure_can_set_roles(
    auth, roles: Optional[Iterable[str]], current: Iterable[str] = ()
) -> None:
    """Only super-admins add or remove the ``admin`` role (create admins)."""
    if roles is None or _is_unrestricted(auth):
        return
    if (SUPERADMIN_ROLE in set(roles)) != (SUPERADMIN_ROLE in set(current)):
        raise _deny(REASON_ADMIN_ROLE)


async def _members_can_edit(group_id: str) -> bool:
    """The group's ``members_can_edit`` flag (False when the group is missing)."""
    from src.data.models import UserGroup

    async with get_async_session_maker()() as session:
        g = await session.get(UserGroup, group_id)
    return bool(g is not None and g.members_can_edit)


async def ensure_can_manage_group(auth, group_id: str) -> None:
    """Refuse changes to a group with a super-admin, and to a group the caller
    belongs to unless that group lets its members edit it
    (``members_can_edit``, off by default)."""
    if _is_unrestricted(auth):
        return
    members = await _group_member_ids(group_id)
    if auth.user_row_id in members and not await _members_can_edit(group_id):
        raise _deny(REASON_OWN_GROUP)
    if await superadmin_ids(members):
        raise _deny(REASON_SUPERADMIN)


async def ensure_can_set_members(
    auth, group_id: Optional[str], new_member_ids: Iterable[str]
) -> None:
    """Membership changes: the group must be manageable and the new member
    list must not add the caller (joining a group is never allowed; staying
    in a group whose members may edit it is) or a super-admin."""
    if _is_unrestricted(auth):
        return
    current: List[str] = []
    if group_id:
        await ensure_can_manage_group(auth, group_id)
        current = await _group_member_ids(group_id)
    new_ids = set(new_member_ids)
    if auth.user_row_id in new_ids and auth.user_row_id not in current:
        raise _deny(REASON_OWN_GROUP)
    if await superadmin_ids(new_ids):
        raise _deny(REASON_SUPERADMIN)


async def can_assign_groups(auth) -> bool:
    """True if the caller may put accounts into groups and set personal rules:
    super-admins and holders of the ``groups`` admin permission (Phase 6).
    Accounts created by a caller without it join the default group, if any."""
    from src.access.admin_areas import AREA_GROUPS, LEVEL_WRITE, level_allows
    from src.api.auth_login import admin_caller_areas

    if _is_unrestricted(auth):
        return True
    areas = await admin_caller_areas(auth)
    return areas is None or level_allows(areas.get(AREA_GROUPS), LEVEL_WRITE)


async def ensure_can_assign_groups(auth, group_ids: Iterable[str]) -> None:
    """Choosing the groups of a new / existing account (users, service
    accounts): needs the ``groups`` permission (``reason=groups_permission_required``)
    and every chosen group must be manageable (no own group, no super-admin)."""
    ids = [g for g in group_ids if g]
    if not ids or _is_unrestricted(auth):
        return
    if not await can_assign_groups(auth):
        raise _deny(REASON_GROUPS_PERMISSION)
    for gid in ids:
        await ensure_can_manage_group(auth, gid)


async def ensure_can_set_user_groups(
    auth, user_id: str, group_ids: Iterable[str]
) -> None:
    """Changing a user's groups: the user must be manageable and every group
    added or removed must be manageable too (no group with a super-admin)."""
    if _is_unrestricted(auth):
        return
    await ensure_can_manage_user(auth, user_id)
    from src.access import store

    import os

    tenant = (os.getenv("AION_DEFAULT_TENANT_ID") or "default").strip() or "default"
    current = {g.id for g in await store.list_user_groups(user_id, tenant)}
    for gid in current.symmetric_difference(set(group_ids)):
        await ensure_can_manage_group(auth, gid)


async def ensure_can_set_user_rules(auth, user_id: str) -> None:
    """Setting the personal rules of an account (also at creation): needs the
    ``groups`` permission (``groups_permission_required``) and a manageable
    target: never oneself (``self``), never a super-admin
    (``superadmin_target``). Personal rules win over every group rule, so this
    is the same power as editing a group the target belongs to."""
    if _is_unrestricted(auth):
        return
    if not await can_assign_groups(auth):
        raise _deny(REASON_GROUPS_PERMISSION)
    if user_id:
        await ensure_can_manage_user(auth, user_id)
