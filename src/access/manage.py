"""Which profiles, skills and MCP servers a delegated admin may manage (Phase 6).

The admin permissions ``profiles`` and ``plugins`` (older: ``skills``, ``mcp``)
(``src/access/admin_areas.py``) open the matching admin pages, but a user who
is not a super-admin may only change the **manageable** items:

    manageable(type) = ids their groups allow for ``type`` (tabs Profili,
                       Skill, MCP of the group rules)
                     ∪ ids they created from the admin panel
                       (``managed_resources``, profiles and skills only)
                     ∪ draft skills (for ``skill``: waiting drafts are
                       there to be reviewed by whoever manages skills).

MCP servers are never "created" by a delegated user: installing and removing
them is super-admin only (route table), so for ``mcp_server`` only the group
rules count.

Two more anti-escalation rules live here:

- ``ensure_profile_items_allowed``: in the profile editor a delegated user may
  add only skills / MCP servers / native tool groups they may use themself,
  otherwise they could reach a server they are not allowed to by putting it
  in a profile they can use (items already in the profile stay untouched);
- super-admins and the ``AION_ADMIN_PASSWORD_AUTH=0`` dev escape hatch are
  never limited.

Called by the profile, skill and MCP endpoints of ``src/api/admin.py``.
Refusals are ``403 {"code": "resource_not_manageable" | "resource_not_allowed"}``.
"""

from __future__ import annotations

import logging
import os
from typing import Dict, Iterable, List, Optional, Set

from fastapi import HTTPException
from sqlalchemy import delete, select, update
from sqlalchemy.exc import OperationalError, ProgrammingError

from src.data.engine import get_async_session_maker
from src.data.models import ManagedResource

logger = logging.getLogger("aion.access.manage")

RT_PROFILE = "profile"
RT_SKILL = "skill"
RT_MCP = "mcp_server"
# Library datasets: a delegated admin manages the ones created or allowed.
RT_DATASET = "dataset"
RT_PLUGIN = "plugin"


def _tenant() -> str:
    return (os.getenv("AION_DEFAULT_TENANT_ID") or "default").strip() or "default"


# Raised when ``managed_resources`` does not exist yet (database not migrated,
# isolated test DBs): creator tracking then degrades to "nobody created
# anything" instead of breaking the admin endpoints.
_MISSING_TABLE = (OperationalError, ProgrammingError)


async def _principal(auth):
    """Admin principal of the caller, ``None`` when unrestricted (super-admin,
    admin auth disabled, or a direct call without an identity: helpers and
    tests, same rule as ``require_admin_role`` called without a request)."""
    from src.api.auth_login import (
        ChatAuthIdentity,
        _admin_principal,
        admin_password_auth_enabled,
    )

    if not admin_password_auth_enabled() or not isinstance(auth, ChatAuthIdentity):
        return None
    principal = await _admin_principal(auth)
    if principal.is_superadmin:
        return None
    return principal


async def created_by(user_row_id: Optional[str], resource_type: str) -> Set[str]:
    """Ids of ``resource_type`` created by ``user_row_id`` from the admin panel."""
    if not user_row_id:
        return set()
    try:
        async with get_async_session_maker()() as session:
            rows = await session.execute(
                select(ManagedResource.resource_id).where(
                    ManagedResource.tenant_id == _tenant(),
                    ManagedResource.resource_type == resource_type,
                    ManagedResource.created_by == user_row_id,
                )
            )
            return set(rows.scalars())
    except _MISSING_TABLE as exc:
        logger.warning("managed_resources unavailable: %s", exc)
        return set()


def _draft_skills() -> Set[str]:
    """Names of the draft skills waiting for approval (skill managers review them)."""
    from src.skill_registry import skill_registry

    skill_registry.reload_if_stale()
    return {
        n
        for n in skill_registry.get_all_names()
        if (skill_registry.get_meta(n) or {}).get("status") == "draft"
    }


async def manageable_ids(auth, resource_type: str) -> Optional[Set[str]]:
    """Ids of ``resource_type`` the caller may manage; ``None`` = all of them."""
    principal = await _principal(auth)
    if principal is None:
        return None
    out = set(principal.allowed_ids(resource_type) or ())
    if resource_type in (RT_PROFILE, RT_SKILL, RT_DATASET):
        out |= await created_by(principal.user_row_id, resource_type)
    if resource_type == RT_SKILL:
        out |= _draft_skills()
    return out


async def ensure_can_manage(auth, resource_type: str, resource_id: str) -> None:
    """403 ``resource_not_manageable`` unless the caller may manage the item."""
    scope = await manageable_ids(auth, resource_type)
    if scope is None or resource_id in scope:
        return
    raise HTTPException(
        403,
        detail={
            "code": "resource_not_manageable",
            "resource_type": resource_type,
            "resource_id": resource_id,
            "message": "You can manage only the items allowed to you or created by you",
        },
    )


async def ensure_profile_items_allowed(
    auth, new: Dict[str, Iterable[str]], old: Dict[str, Iterable[str]]
) -> None:
    """Profile editor anti-escalation: the items *added* to a profile (``new``
    minus ``old``, per type ``skill`` / ``mcp_server`` / ``native_tool_group``)
    must be usable by the caller. 403 ``resource_not_allowed`` with the list."""
    principal = await _principal(auth)
    if principal is None:
        return
    refused: Dict[str, List[str]] = {}
    for rt, ids in new.items():
        allowed = principal.allowed_ids(rt)
        if allowed is None:
            continue
        added = [i for i in ids if i not in set(old.get(rt) or ())]
        bad = [i for i in added if i not in allowed]
        if bad:
            refused[rt] = bad
    if refused:
        raise HTTPException(
            403,
            detail={
                "code": "resource_not_allowed",
                "items": refused,
                "message": "You can add only skills and tools you may use yourself",
            },
        )


async def record_created(auth, resource_type: str, resource_id: str) -> None:
    """Remember that the caller created ``resource_id`` (idempotent: an
    existing row keeps its first creator)."""
    user_row_id = getattr(auth, "user_row_id", None)
    if not isinstance(user_row_id, str) or not user_row_id:
        return
    try:
        async with get_async_session_maker()() as session:
            exists = (
                await session.execute(
                    select(ManagedResource.id).where(
                        ManagedResource.tenant_id == _tenant(),
                        ManagedResource.resource_type == resource_type,
                        ManagedResource.resource_id == resource_id,
                    )
                )
            ).first()
            if exists:
                return
            session.add(
                ManagedResource(
                    tenant_id=_tenant(),
                    resource_type=resource_type,
                    resource_id=resource_id,
                    created_by=user_row_id,
                )
            )
            await session.commit()
    except _MISSING_TABLE as exc:
        logger.warning("managed_resources unavailable, creator not saved: %s", exc)


async def forget(resource_type: str, resource_id: str) -> None:
    """Drop the creator row of a deleted item (a new item with the same id
    must not inherit it)."""
    try:
        async with get_async_session_maker()() as session:
            await session.execute(
                delete(ManagedResource).where(
                    ManagedResource.tenant_id == _tenant(),
                    ManagedResource.resource_type == resource_type,
                    ManagedResource.resource_id == resource_id,
                )
            )
            await session.commit()
    except _MISSING_TABLE as exc:
        logger.warning("managed_resources unavailable: %s", exc)


async def rename(resource_type: str, old_id: str, new_id: str) -> None:
    """Keep the creator row of a renamed item (skill rename)."""
    try:
        async with get_async_session_maker()() as session:
            await session.execute(
                update(ManagedResource)
                .where(
                    ManagedResource.tenant_id == _tenant(),
                    ManagedResource.resource_type == resource_type,
                    ManagedResource.resource_id == old_id,
                )
                .values(resource_id=new_id)
            )
            await session.commit()
    except _MISSING_TABLE as exc:
        logger.warning("managed_resources unavailable: %s", exc)
