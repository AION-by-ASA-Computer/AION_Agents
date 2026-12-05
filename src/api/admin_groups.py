"""Admin API for user groups and their access rules.

Endpoints (``groups`` permission of the admin panel, see ``src/access/admin_areas.py``):

- ``/admin/groups``: list / create; ``/admin/groups/{id}``: read / update /
  delete; ``/admin/groups/{id}/members``: replace members;
  ``/admin/groups/{id}/rules``: read / replace the group's rules.
- ``/admin/users/{id}/groups``: read / replace a user's groups;
  ``/admin/users/{id}/effective-access``: what the user can use and *why*.
- ``/admin/access/catalog``: ids that can go in a rule, per resource type.

Permission model (``src/access/store.py``): rules belong to groups only; for
each resource a group allows it, denies it or says nothing; a user can use a
resource when one of their groups allows it and none denies it. Rules are
``{resource_type: {"allow": [ids], "deny": [ids]} | null}`` (``null`` clears
the type). Every non-super-admin user belongs to at least one group;
super-admins belong to none.

Writes are refused by ``src.access.escalation`` when a non-super-admin
targets themself, a super-admin or a group containing either.

Persistence (and principal cache invalidation) is in ``src.access.store``;
this module validates input, maps errors to HTTP and writes the audit log.
Used by the admin-ui Users page (tabs "Account" and "Gruppi").
"""

from __future__ import annotations

import logging
import os
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select

from src.access import escalation, store
from src.access.catalog import resource_catalog, resource_ids
from src.access.principal import load_principal
from src.api.auth_login import ChatAuthIdentity, require_admin_role
from src.data.audit import record_admin_action
from src.data.engine import get_async_session_maker
from src.data.models import User

logger = logging.getLogger("aion.api.admin_groups")

router = APIRouter(
    prefix="/admin",
    tags=["admin_groups"],
    dependencies=[Depends(require_admin_role)],
)


def _tenant_id() -> str:
    return (os.getenv("AION_DEFAULT_TENANT_ID") or "default").strip() or "default"


# --- request models ----------------------------------------------------------


class GroupCreate(BaseModel):
    # Optional: derived from the name when omitted (the admin-ui never sends
    # or shows it; it stays an internal machine name).
    slug: Optional[str] = Field(None, min_length=1, max_length=64)
    name: str = Field(..., min_length=1, max_length=128)
    description: Optional[str] = Field(None, max_length=2000)
    # Members with the "groups" permission may edit this group (anti-escalation).
    members_can_edit: bool = False


class GroupUpdate(BaseModel):
    slug: Optional[str] = Field(None, min_length=1, max_length=64)
    name: Optional[str] = Field(None, min_length=1, max_length=128)
    description: Optional[str] = Field(None, max_length=2000)
    members_can_edit: Optional[bool] = None


class MembersUpdate(BaseModel):
    user_ids: List[str] = Field(default_factory=list, max_length=10000)


class UserGroupsUpdate(BaseModel):
    group_ids: List[str] = Field(default_factory=list, max_length=500)


class RuleIn(BaseModel):
    """Rule of one resource type: ids the group allows and ids it denies."""

    allow: List[str] = Field(default_factory=list, max_length=5000)
    deny: List[str] = Field(default_factory=list, max_length=5000)


class RulesUpdate(BaseModel):
    """Only the resource types present are changed; ``null`` clears a type."""

    rules: Dict[str, Optional[RuleIn]] = Field(default_factory=dict)


# --- helpers -----------------------------------------------------------------


def _group_out(g: store.GroupInfo) -> Dict[str, Any]:
    return {
        "id": g.id,
        "slug": g.slug,
        "name": g.name,
        "description": g.description,
        "member_count": g.member_count,
        # The default group "Nuovi utenti": cannot be deleted.
        "is_system": g.is_system,
        "members_can_edit": g.members_can_edit,
    }


def _validate_rules(
    rules: Dict[str, Optional[RuleIn]],
) -> Dict[str, Optional[Dict[str, List[str]]]]:
    """422 on resource types that cannot have rules or ids that do not exist.

    Ids are exact (no ``*``, no patterns) and are checked against
    ``src.access.catalog`` so a typo cannot silently grant or deny nothing.
    """
    out: Dict[str, Optional[Dict[str, List[str]]]] = {}
    for rt, rule in rules.items():
        if rt not in store.EDITABLE_RESOURCE_TYPES:
            raise HTTPException(
                422,
                detail={"code": "resource_type_not_editable", "resource_type": rt},
            )
        normalized = store.normalize_rule(rule.model_dump() if rule else None)
        if normalized:
            known = set(resource_ids(rt))
            unknown = [
                i
                for action in store.ACTIONS
                for i in normalized[action]
                if i not in known
            ]
            if unknown:
                raise HTTPException(
                    422,
                    detail={
                        "code": "unknown_resources",
                        "resource_type": rt,
                        "ids": unknown,
                    },
                )
        out[rt] = normalized
    return out


def _membership_error(exc: Exception) -> HTTPException:
    """HTTP error for the membership invariants of ``src.access.store``."""
    if isinstance(exc, store.SuperadminNotAllowed):
        return HTTPException(
            409, detail={"code": "superadmin_no_groups", "user_ids": exc.user_ids}
        )
    if isinstance(exc, store.GroupRequired):
        return HTTPException(
            409, detail={"code": "group_required", "user_ids": exc.user_ids}
        )
    raise exc


async def _get_user_or_404(user_id: str) -> User:
    async with get_async_session_maker()() as session:
        u = await session.get(User, user_id)
    if u is None or (u.tenant_id or "default") != _tenant_id():
        raise HTTPException(404, detail={"code": "user_not_found"})
    return u


async def _group_or_404(group_id: str) -> store.GroupInfo:
    try:
        return await store.get_group(group_id, _tenant_id())
    except store.GroupNotFound:
        raise HTTPException(404, detail={"code": "group_not_found"}) from None


async def _audit(
    auth: ChatAuthIdentity,
    operation: str,
    rtype: str,
    rid: str,
    payload: Dict[str, Any],
) -> None:
    await record_admin_action(
        tenant_id=_tenant_id(),
        actor=auth.identifier,
        operation=operation,
        resource_type=rtype,
        resource_id=rid,
        payload=payload,
    )


# --- catalogue ---------------------------------------------------------------


@router.get("/access/catalog")
async def get_access_catalog() -> Dict[str, Any]:
    """Ids that can go in a rule, per editable resource type.

    ``{"types": {"profile": [{id, name, description}], "skill": [...], ...}}``,
    used by the rule editors of the admin-ui.
    """
    return {"types": {rt: resource_catalog(rt) for rt in store.EDITABLE_RESOURCE_TYPES}}


@router.get("/access/conflicts")
async def get_rule_conflicts() -> Dict[str, Any]:
    """Items one group allows and another group of the same user denies.

    ``{"items": [{resource_type, resource_id, allowed_by, denied_by, users}]}``
    (see ``src.access.store.rule_conflicts``): shown as a warning banner on
    the Groups tab of the admin-ui.
    """
    return {"items": await store.rule_conflicts(_tenant_id())}


# --- groups ------------------------------------------------------------------


@router.get("/groups")
async def list_groups() -> Dict[str, Any]:
    """All groups with member counts, sorted by name (default group included)."""
    return {"items": [_group_out(g) for g in await store.list_groups(_tenant_id())]}


@router.post("/groups", status_code=201)
async def create_group(
    body: GroupCreate, auth: ChatAuthIdentity = Depends(require_admin_role)
) -> Dict[str, Any]:
    """Create an empty group (no members, no rules -> no effect yet)."""
    try:
        g = await store.create_group(
            slug=body.slug,
            name=body.name,
            description=body.description,
            members_can_edit=body.members_can_edit,
            tenant_id=_tenant_id(),
            actor=auth.identifier,
        )
    except store.InvalidSlug:
        raise HTTPException(422, detail={"code": "invalid_group_slug"}) from None
    except store.GroupSlugTaken:
        raise HTTPException(409, detail={"code": "group_slug_taken"}) from None
    await _audit(auth, "group.create", "group", g.id, {"slug": g.slug, "name": g.name})
    return _group_out(g)


@router.get("/groups/{group_id}")
async def get_group(group_id: str) -> Dict[str, Any]:
    """Group details with members (id, identifier, display name) and rules."""
    g = await _group_or_404(group_id)
    member_ids = await store.list_member_ids(group_id)
    members: List[Dict[str, Any]] = []
    if member_ids:
        async with get_async_session_maker()() as session:
            rows = (
                (await session.execute(select(User).where(User.id.in_(member_ids))))
                .scalars()
                .all()
            )
        by_id = {u.id: u for u in rows}
        members = [
            {
                "id": uid,
                "identifier": by_id[uid].identifier,
                "display_name": by_id[uid].display_name,
                "account_type": by_id[uid].account_type,
            }
            for uid in member_ids
            if uid in by_id
        ]
    rules = await store.get_rules(group_id, tenant_id=_tenant_id())
    return {**_group_out(g), "members": members, "rules": rules}


@router.patch("/groups/{group_id}")
async def update_group(
    group_id: str,
    body: GroupUpdate,
    auth: ChatAuthIdentity = Depends(require_admin_role),
) -> Dict[str, Any]:
    """Rename / re-describe a group (the default group keeps its slug)."""
    await escalation.ensure_can_manage_group(auth, group_id)
    try:
        g = await store.update_group(
            group_id,
            slug=body.slug,
            name=body.name,
            description=body.description,
            members_can_edit=body.members_can_edit,
            tenant_id=_tenant_id(),
        )
    except store.GroupNotFound:
        raise HTTPException(404, detail={"code": "group_not_found"}) from None
    except store.InvalidSlug:
        raise HTTPException(422, detail={"code": "invalid_group_slug"}) from None
    except store.GroupSlugTaken:
        raise HTTPException(409, detail={"code": "group_slug_taken"}) from None
    except store.SystemGroupProtected:
        raise HTTPException(409, detail={"code": "system_group"}) from None
    await _audit(
        auth, "group.update", "group", g.id, body.model_dump(exclude_none=True)
    )
    return _group_out(g)


@router.delete("/groups/{group_id}")
async def delete_group(
    group_id: str, auth: ChatAuthIdentity = Depends(require_admin_role)
) -> Dict[str, Any]:
    """Delete a group: its members lose the group's rules immediately.

    Refused (409) for the default group (``system_group``) and when some
    members have no other group (``group_required`` with their ids).
    """
    await escalation.ensure_can_manage_group(auth, group_id)
    g = await _group_or_404(group_id)
    try:
        await store.delete_group(group_id, _tenant_id())
    except store.SystemGroupProtected:
        raise HTTPException(409, detail={"code": "system_group"}) from None
    except store.GroupRequired as e:
        raise _membership_error(e) from None
    await _audit(auth, "group.delete", "group", group_id, {"slug": g.slug})
    return {"status": "success"}


@router.put("/groups/{group_id}/members")
async def set_group_members(
    group_id: str,
    body: MembersUpdate,
    auth: ChatAuthIdentity = Depends(require_admin_role),
) -> Dict[str, Any]:
    """Replace the members of a group (``users.id`` list).

    409 ``superadmin_no_groups`` when a super-admin is added, 409
    ``group_required`` when a removed member would have no group left.
    """
    await escalation.ensure_can_set_members(auth, group_id, body.user_ids)
    try:
        diff = await store.set_members(
            group_id, body.user_ids, tenant_id=_tenant_id(), actor=auth.identifier
        )
    except store.GroupNotFound:
        raise HTTPException(404, detail={"code": "group_not_found"}) from None
    except (store.SuperadminNotAllowed, store.GroupRequired) as e:
        raise _membership_error(e) from None
    except ValueError as e:
        raise HTTPException(
            422, detail={"code": "unknown_users", "message": str(e)}
        ) from None
    await _audit(auth, "group.members.update", "group", group_id, diff)
    return {"status": "success", **diff}


@router.get("/groups/{group_id}/rules")
async def get_group_rules(group_id: str) -> Dict[str, Any]:
    """Rules of a group (types the group says nothing about are absent)."""
    await _group_or_404(group_id)
    return {"rules": await store.get_rules(group_id, tenant_id=_tenant_id())}


@router.put("/groups/{group_id}/rules")
async def set_group_rules(
    group_id: str,
    body: RulesUpdate,
    auth: ChatAuthIdentity = Depends(require_admin_role),
) -> Dict[str, Any]:
    """Replace the group's rules for the resource types in the body."""
    await escalation.ensure_can_manage_group(auth, group_id)
    await _group_or_404(group_id)
    rules = _validate_rules(body.rules)
    await store.set_rules(
        group_id, rules, tenant_id=_tenant_id(), actor=auth.identifier
    )
    await _audit(auth, "group.rules.update", "group", group_id, {"rules": rules})
    return {
        "status": "success",
        "rules": await store.get_rules(group_id, tenant_id=_tenant_id()),
    }


# --- users -------------------------------------------------------------------


@router.get("/users/{user_id}/groups")
async def get_user_groups(user_id: str) -> Dict[str, Any]:
    """Groups of a user, in membership order."""
    await _get_user_or_404(user_id)
    groups = await store.list_user_groups(user_id, _tenant_id())
    return {"items": [_group_out(g) for g in groups]}


@router.put("/users/{user_id}/groups")
async def set_user_groups(
    user_id: str,
    body: UserGroupsUpdate,
    auth: ChatAuthIdentity = Depends(require_admin_role),
) -> Dict[str, Any]:
    """Replace the groups of a user (at least one; never for super-admins)."""
    await escalation.ensure_can_set_user_groups(auth, user_id, body.group_ids)
    await _get_user_or_404(user_id)
    try:
        diff = await store.set_user_groups(
            user_id, body.group_ids, tenant_id=_tenant_id(), actor=auth.identifier
        )
    except store.GroupNotFound as e:
        raise HTTPException(
            422, detail={"code": "group_not_found", "group_id": str(e)}
        ) from None
    except (store.SuperadminNotAllowed, store.GroupRequired) as e:
        raise _membership_error(e) from None
    await _audit(auth, "user.groups.update", "user", user_id, diff)
    return {"status": "success", **diff}


@router.get("/users/{user_id}/effective-access")
async def get_effective_access(user_id: str) -> Dict[str, Any]:
    """What the user may use, per resource type, and which groups decide it.

    For each editable type: ``allowed`` (usable ids, ``null`` = everything
    for super-admins) and ``items``: every id some group allows or denies,
    with ``state`` (``allowed`` / ``denied``) and the groups behind it
    (``allowed_by`` / ``denied_by``, group names). Ids no group mentions are
    not usable and are not listed.
    """
    await _get_user_or_404(user_id)
    tenant = _tenant_id()
    principal = await load_principal(user_id, tenant)
    groups = await store.list_user_groups(user_id, tenant)
    group_rules = {g.id: await store.get_rules(g.id, tenant_id=tenant) for g in groups}
    out: Dict[str, Any] = {}
    for rt in store.EDITABLE_RESOURCE_TYPES:
        items: Dict[str, Dict[str, Any]] = {}
        for g in groups:
            rule = group_rules[g.id].get(rt) or {}
            for action, key in (
                (store.ACTION_ALLOW, "allowed_by"),
                (store.ACTION_DENY, "denied_by"),
            ):
                for rid in rule.get(action, []):
                    entry = items.setdefault(
                        rid, {"id": rid, "allowed_by": [], "denied_by": []}
                    )
                    entry[key].append(g.name)
        for entry in items.values():
            entry["state"] = "denied" if entry["denied_by"] else "allowed"
        allowed = principal.allowed_ids(rt)
        out[rt] = {
            "allowed": list(allowed) if allowed is not None else None,
            "items": list(items.values()),
        }
    return {
        "user_id": user_id,
        "superadmin": principal.is_superadmin,
        "groups": [_group_out(g) for g in groups],
        "access": out,
    }
