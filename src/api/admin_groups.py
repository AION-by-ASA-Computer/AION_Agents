"""Admin API for user groups and their access rules.

Endpoints (``groups`` permission of the admin panel, see ``src/access/admin_areas.py``):

- ``/admin/groups``: list / create; ``/admin/groups/{id}``: read / update /
  delete; ``/admin/groups/{id}/members``: replace members;
  ``/admin/groups/{id}/rules``: read / replace the group's rules.
- ``/admin/users/{id}/groups``: read / replace a user's groups;
  ``/admin/users/{id}/rules``: read / replace a user's personal rules;
  ``/admin/users/{id}/effective-access``: what the user can use and *why*.
- ``/admin/access/catalog``: ids that can go in a rule, per resource type;
  ``/admin/access/conflicts``: group-vs-group contradictions;
  ``/admin/access/overrides``: personal rules that reverse the groups.

Permission model (``src/access/store.py``): rules exist for groups and for
single users; for each resource a subject allows it, denies it or says
nothing. A personal rule, when present, decides; otherwise a user can use a
resource when one of their groups allows it and none denies it. Rules are
``{resource_type: {"allow": [ids], "deny": [ids]} | null}`` (``null`` clears
the type). Groups are optional; at most one is the default group of new
accounts. Super-admins and service accounts have neither groups nor
personal rules.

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
from src.access.catalog import resource_catalog_async, resource_ids_async
from src.access.plugin_rules import ITEM_TYPES, PLUGIN, group_outcomes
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
    # Default group of new accounts (moves the flag from any other group).
    is_default: bool = False


class GroupUpdate(BaseModel):
    slug: Optional[str] = Field(None, min_length=1, max_length=64)
    name: Optional[str] = Field(None, min_length=1, max_length=128)
    description: Optional[str] = Field(None, max_length=2000)
    members_can_edit: Optional[bool] = None
    is_default: Optional[bool] = None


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
        # New accounts join this group automatically (at most one per tenant).
        "is_default": g.is_default,
        "members_can_edit": g.members_can_edit,
    }


async def _validate_rules(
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
            known = set(await resource_ids_async(rt))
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
    """HTTP error for the accounts rules never apply to (``src.access.store``)."""
    if isinstance(exc, store.SuperadminNotAllowed):
        return HTTPException(
            409, detail={"code": "superadmin_no_groups", "user_ids": exc.user_ids}
        )
    if isinstance(exc, store.ServiceAccountNotAllowed):
        return HTTPException(
            409, detail={"code": "service_account_no_rules", "user_ids": exc.user_ids}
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
    import asyncio

    pairs = await asyncio.gather(
        *[resource_catalog_async(rt) for rt in store.EDITABLE_RESOURCE_TYPES]
    )
    return {"types": dict(zip(store.EDITABLE_RESOURCE_TYPES, pairs))}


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
            is_default=body.is_default,
            tenant_id=_tenant_id(),
            actor=auth.identifier,
        )
    except store.InvalidSlug:
        raise HTTPException(422, detail={"code": "invalid_group_slug"}) from None
    except store.GroupSlugTaken:
        raise HTTPException(409, detail={"code": "group_slug_taken"}) from None
    await _audit(
        auth,
        "group.create",
        "group",
        g.id,
        {"slug": g.slug, "name": g.name, "is_default": g.is_default},
    )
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
    """Rename / re-describe a group, change its flags. ``is_default: true``
    moves the default flag here from any other group."""
    await escalation.ensure_can_manage_group(auth, group_id)
    try:
        g = await store.update_group(
            group_id,
            slug=body.slug,
            name=body.name,
            description=body.description,
            members_can_edit=body.members_can_edit,
            is_default=body.is_default,
            tenant_id=_tenant_id(),
        )
    except store.GroupNotFound:
        raise HTTPException(404, detail={"code": "group_not_found"}) from None
    except store.InvalidSlug:
        raise HTTPException(422, detail={"code": "invalid_group_slug"}) from None
    except store.GroupSlugTaken:
        raise HTTPException(409, detail={"code": "group_slug_taken"}) from None
    await _audit(
        auth, "group.update", "group", g.id, body.model_dump(exclude_none=True)
    )
    return _group_out(g)


@router.delete("/groups/{group_id}")
async def delete_group(
    group_id: str, auth: ChatAuthIdentity = Depends(require_admin_role)
) -> Dict[str, Any]:
    """Delete a group: its members lose the group's rules immediately.

    Members keep their personal rules and other groups and may be left with
    no group (allowed). Deleting the default group leaves none.
    """
    await escalation.ensure_can_manage_group(auth, group_id)
    g = await _group_or_404(group_id)
    try:
        members = await store.delete_group(group_id, _tenant_id())
    except store.GroupNotFound:
        raise HTTPException(404, detail={"code": "group_not_found"}) from None
    await _audit(
        auth,
        "group.delete",
        "group",
        group_id,
        {"slug": g.slug, "was_default": g.is_default, "members": members},
    )
    return {"status": "success"}


@router.put("/groups/{group_id}/members")
async def set_group_members(
    group_id: str,
    body: MembersUpdate,
    auth: ChatAuthIdentity = Depends(require_admin_role),
) -> Dict[str, Any]:
    """Replace the members of a group (``users.id`` list).

    409 ``superadmin_no_groups`` / ``service_account_no_rules`` when such an
    account is added. Removed members may be left without groups.
    """
    await escalation.ensure_can_set_members(auth, group_id, body.user_ids)
    try:
        diff = await store.set_members(
            group_id, body.user_ids, tenant_id=_tenant_id(), actor=auth.identifier
        )
    except store.GroupNotFound:
        raise HTTPException(404, detail={"code": "group_not_found"}) from None
    except (store.SuperadminNotAllowed, store.ServiceAccountNotAllowed) as e:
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
    rules = await _validate_rules(body.rules)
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
    """Replace the groups of a user (may be empty; never for super-admins or
    service accounts)."""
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
    except (store.SuperadminNotAllowed, store.ServiceAccountNotAllowed) as e:
        raise _membership_error(e) from None
    await _audit(auth, "user.groups.update", "user", user_id, diff)
    return {"status": "success", **diff}


@router.get("/users/{user_id}/rules")
async def get_user_rules(user_id: str) -> Dict[str, Any]:
    """Personal rules of a user (types without rules are absent)."""
    await _get_user_or_404(user_id)
    return {"rules": await store.get_user_rules(user_id, tenant_id=_tenant_id())}


async def _overrides_of(
    user_id: str, rules: Dict[str, Dict[str, List[str]]]
) -> List[Dict[str, Any]]:
    """Items where the personal ``rules`` reverse the outcome of the user's
    groups, with the group names behind it (audit payload)."""
    tenant = _tenant_id()
    groups = await store.list_user_groups(user_id, tenant)
    group_rules = {g.id: await store.get_rules(g.id, tenant_id=tenant) for g in groups}
    names = {g.id: g.name for g in groups}
    out: List[Dict[str, Any]] = []
    for rt, rule in rules.items():
        for action in store.ACTIONS:
            for rid in rule.get(action, []):
                allowed_by = [
                    names[gid]
                    for gid, gr in group_rules.items()
                    if rid in (gr.get(rt) or {}).get(store.ACTION_ALLOW, [])
                ]
                denied_by = [
                    names[gid]
                    for gid, gr in group_rules.items()
                    if rid in (gr.get(rt) or {}).get(store.ACTION_DENY, [])
                ]
                state = "denied" if denied_by else ("allowed" if allowed_by else "none")
                if (action == store.ACTION_ALLOW and state == "denied") or (
                    action == store.ACTION_DENY and state == "allowed"
                ):
                    out.append(
                        {
                            "resource_type": rt,
                            "resource_id": rid,
                            "personal": action,
                            "groups_state": state,
                            "allowed_by": allowed_by,
                            "denied_by": denied_by,
                        }
                    )
    return out


def _rule_diff(
    before: Dict[str, Dict[str, List[str]]],
    after: Dict[str, Dict[str, List[str]]],
    types: List[str],
) -> List[Dict[str, Any]]:
    """Per-item ``{resource_type, resource_id, before, after}`` changes of the
    given types (``None`` = no personal rule, i.e. inherit from groups)."""

    def state_map(rules: Dict[str, Dict[str, List[str]]], rt: str) -> Dict[str, str]:
        rule = rules.get(rt) or {}
        return {
            **{i: store.ACTION_ALLOW for i in rule.get(store.ACTION_ALLOW, [])},
            **{i: store.ACTION_DENY for i in rule.get(store.ACTION_DENY, [])},
        }

    diff: List[Dict[str, Any]] = []
    for rt in types:
        old, new = state_map(before, rt), state_map(after, rt)
        for rid in sorted(set(old) | set(new)):
            if old.get(rid) != new.get(rid):
                diff.append(
                    {
                        "resource_type": rt,
                        "resource_id": rid,
                        "before": old.get(rid),
                        "after": new.get(rid),
                    }
                )
    return diff


async def apply_user_rules(
    auth: ChatAuthIdentity,
    user_id: str,
    raw_rules: Dict[str, Optional[RuleIn]],
) -> Dict[str, Dict[str, List[str]]]:
    """Validate, guard, write and audit personal rules (shared by
    ``PUT /admin/users/{id}/rules`` and user creation in ``src/api/admin.py``).

    Audit event ``user.rules.update``: ``changes`` (per-item before / after)
    and ``overrides`` (items where the new rules reverse the groups, with the
    group names), so the log shows who opened an exception to a group denial.
    Returns the user's rules after the write.
    """
    await escalation.ensure_can_set_user_rules(auth, user_id)
    rules = await _validate_rules(raw_rules)
    tenant = _tenant_id()
    before = await store.get_user_rules(user_id, tenant_id=tenant)
    try:
        await store.set_user_rules(
            user_id, rules, tenant_id=tenant, actor=auth.identifier
        )
    except (store.SuperadminNotAllowed, store.ServiceAccountNotAllowed) as e:
        raise _membership_error(e) from None
    after = await store.get_user_rules(user_id, tenant_id=tenant)
    changes = _rule_diff(before, after, list(rules))
    if changes:
        await _audit(
            auth,
            "user.rules.update",
            "user",
            user_id,
            {"changes": changes, "overrides": await _overrides_of(user_id, after)},
        )
    return after


@router.put("/users/{user_id}/rules")
async def set_user_rules(
    user_id: str,
    body: RulesUpdate,
    auth: ChatAuthIdentity = Depends(require_admin_role),
) -> Dict[str, Any]:
    """Replace the user's personal rules for the resource types in the body.

    Personal rules win over every group rule. ``groups`` permission; never on
    oneself or a super-admin (403), 409 for super-admins / service accounts.
    """
    await _get_user_or_404(user_id)
    rules = await apply_user_rules(auth, user_id, body.rules)
    return {"status": "success", "rules": rules}


@router.get("/access/overrides")
async def get_personal_overrides() -> Dict[str, Any]:
    """Personal rules that reverse the outcome of the user's groups.

    ``{"items": [{user, resource_type, resource_id, personal, groups_state,
    allowed_by, denied_by}]}`` (``src.access.store.personal_overrides``):
    the "Eccezioni personali" list of the Groups tab.
    """
    return {"items": await store.personal_overrides(_tenant_id())}


def _plugin_outcomes(
    group_rules: Dict[str, Dict[str, Any]], groups: List[store.GroupInfo]
) -> Dict[str, Dict[str, Any]]:
    """``group_outcomes`` for the groups of a user, from their stored rules."""
    from src.plugins.catalog import plugin_catalog

    return group_outcomes(
        {
            g.name: {
                (rt, rid): action
                for rt, rule in group_rules[g.id].items()
                for action in store.ACTIONS
                for rid in rule.get(action, [])
            }
            for g in groups
        },
        plugin_catalog(),
    )


@router.get("/users/{user_id}/effective-access")
async def get_effective_access(user_id: str) -> Dict[str, Any]:
    """What the user may use, per resource type, and which rule decides it.

    Computed on the fly (nothing is stored): the rules are the input, this is
    the output. For each editable type: ``allowed`` (usable ids, ``null`` =
    everything) and ``items``: every id with a personal rule or a group rule,
    with

    - ``state``: final outcome, ``allowed`` / ``denied``;
    - ``source``: ``personal`` (a personal rule decides) or ``groups``;
    - ``personal``: ``allow`` / ``deny`` / ``null`` (inherit from groups);
    - ``groups_state``: outcome of the groups alone (``allowed`` /
      ``denied`` / ``none``, for plugins also ``partial``: only some parts)
      and the group names (``allowed_by`` / ``denied_by``);
    - ``overrides``: true when the personal rule reverses the groups.

    Ids nobody mentions are not usable and are not listed. ``superadmin`` and
    ``service_account`` tell the admin-ui that rules do not apply.
    """
    user = await _get_user_or_404(user_id)
    tenant = _tenant_id()
    principal = await load_principal(user_id, tenant)
    groups = await store.list_user_groups(user_id, tenant)
    group_rules = {g.id: await store.get_rules(g.id, tenant_id=tenant) for g in groups}
    personal_rules = await store.get_user_rules(user_id, tenant_id=tenant)
    out: Dict[str, Any] = {}
    for rt in store.EDITABLE_RESOURCE_TYPES:
        items: Dict[str, Dict[str, Any]] = {}

        def entry(rid: str) -> Dict[str, Any]:
            return items.setdefault(
                rid,
                {"id": rid, "personal": None, "allowed_by": [], "denied_by": []},
            )

        for g in groups:
            rule = group_rules[g.id].get(rt) or {}
            for action, key in (
                (store.ACTION_ALLOW, "allowed_by"),
                (store.ACTION_DENY, "denied_by"),
            ):
                for rid in rule.get(action, []):
                    entry(rid)[key].append(g.name)
        mine = personal_rules.get(rt) or {}
        for action in store.ACTIONS:
            for rid in mine.get(action, []):
                entry(rid)["personal"] = action
        # Groups may still hold older rules on the parts of a plugin: say what
        # they decide about the whole plugin.
        whole = _plugin_outcomes(group_rules, groups) if rt == "plugin" else {}
        for pid, found in whole.items():
            entry(pid).update(
                allowed_by=found["allowed_by"], denied_by=found["denied_by"]
            )
        for e in items.values():
            e["groups_state"] = (
                whole[e["id"]]["state"]
                if e["id"] in whole
                else "denied"
                if e["denied_by"]
                else ("allowed" if e["allowed_by"] else "none")
            )
            if e["personal"]:
                e["source"] = "personal"
                e["state"] = (
                    "allowed" if e["personal"] == store.ACTION_ALLOW else "denied"
                )
            else:
                e["source"] = "groups"
                e["state"] = "allowed" if e["groups_state"] == "allowed" else "denied"
            # The personal rule reverses what the groups alone would decide.
            e["overrides"] = (
                bool(e["personal"])
                and e["groups_state"] in ("allowed", "denied")
                and e["state"] != e["groups_state"]
            )
        allowed = principal.allowed_ids(rt)
        if rt in (PLUGIN, *ITEM_TYPES) and allowed is not None:
            # Rules on plugins and older rules on their parts decide together:
            # the final outcome is the one computed for the user.
            for e in items.values():
                e["state"] = "allowed" if e["id"] in allowed else "denied"
        out[rt] = {
            "allowed": list(allowed) if allowed is not None else None,
            "items": list(items.values()),
        }
    return {
        "user_id": user_id,
        "superadmin": principal.is_superadmin,
        "service_account": (user.account_type or "human") == "service",
        "groups": [_group_out(g) for g in groups],
        "access": out,
    }
