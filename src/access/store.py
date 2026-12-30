"""Persistence for user groups, memberships, group rules and personal rules.

All writes to ``user_groups``, ``user_group_members`` and ``access_grants`` go
through this module so that every change also invalidates the cached
principals of the affected users (``src.access.principal``). Callers (the
``/admin/groups`` and ``/admin/users/{id}/...`` endpoints, user creation, SSO
provisioning) add auditing.

Permission model (``docs/security/groups-and-permissions.md``):

- Rules exist on **two levels**, both stored in ``access_grants``:
  group rules (``subject_type="group"``) and personal rules of one user
  (``subject_type="user"``). Every query filters ``subject_type`` explicitly.
- For each resource (one profile, one plugin, one native tool group, one
  admin area, one chat feature) a subject **allows** it,
  **denies** it or says nothing (no row).
- For a user: a personal rule, when present, decides; otherwise a resource
  is usable when at least one of their groups allows it and **none** denies
  it (deny wins between groups). With no allow anywhere the answer is no: by
  default a user can do nothing.
- Rules on single skills and MCP servers (types ``skill`` / ``mcp_server``)
  predate plugins and stay valid; a rule of the same subject on the plugin
  decides instead (``src/access/plugin_rules.py``).
- Groups are optional: a user may belong to none. At most one group per
  tenant is the **default group** (``is_default``): new accounts (admin-ui
  creation, SSO first login) join it. There may be none.
- Super-admins (``admin`` role) and service accounts are never in a group
  and have no personal rules: super-admins can do everything, service
  accounts everything in chat and nothing in the admin panel.

In the API rules are ``{resource_type: {"allow": [ids], "deny": [ids]}}``;
types without rows are absent. Personal rules use the same shape, with the
extra guarantee that an id is never both allowed and denied.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional, Sequence

from sqlalchemy import delete, func, select, update

from src.access.plugin_rules import PLUGIN, implied_plugin_rules
from src.access.principal import (
    ACCOUNT_TYPE_SERVICE,
    SUBJECT_GROUP,
    SUBJECT_USER,
    SUPERADMIN_ROLE,
    invalidate_principal,
)
from src.data.engine import get_async_session_maker
from src.data.ids import new_uuid7_str
from src.data.models import AccessGrant, User, UserGroup, UserGroupMember

logger = logging.getLogger("aion.access.store")

ACTION_ALLOW = "allow"
ACTION_DENY = "deny"
ACTIONS = (ACTION_ALLOW, ACTION_DENY)

# Resource types a group or a user can have rules for. ``admin_section`` ids
# are the admin panel permissions (``src/access/admin_areas.py``:
# ``profiles``, ``accounts``…), ``chat_feature`` ids the chat-ui functions
# (``src/access/policy.py`` ``CHAT_FEATURES``); both are shown side by side in
# the "Autorizzazioni" tab of the admin-ui.
EDITABLE_RESOURCE_TYPES = (
    "profile",
    "dataset",
    "plugin",
    # Older rules on single items (see the module docstring).
    "skill",
    "mcp_server",
    "native_tool_group",
    "admin_section",
    "chat_feature",
)

_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")


class GroupNotFound(Exception):
    """No group with that id in the tenant."""


class GroupSlugTaken(Exception):
    """Another group of the tenant already uses that slug."""


class InvalidSlug(ValueError):
    """Group slug outside ``[a-z0-9][a-z0-9_-]{0,63}``."""


class SuperadminNotAllowed(Exception):
    """Super-admins have no groups and no personal rules (rules do not apply)."""

    def __init__(self, user_ids: Sequence[str]):
        super().__init__(", ".join(user_ids))
        self.user_ids = list(user_ids)


class ServiceAccountNotAllowed(Exception):
    """Service accounts have no groups and no personal rules: they may do
    everything in chat and nothing in the admin panel (product rule)."""

    def __init__(self, user_ids: Sequence[str]):
        super().__init__(", ".join(user_ids))
        self.user_ids = list(user_ids)


@dataclass(frozen=True)
class GroupInfo:
    """Group row plus its member count, as returned to the admin API."""

    id: str
    slug: str
    name: str
    description: Optional[str]
    member_count: int
    # Members with the "groups" admin permission may edit this group (anti-escalation).
    members_can_edit: bool = False
    # New accounts join this group automatically (at most one per tenant).
    is_default: bool = False


def normalize_rule(
    raw: Optional[Dict[str, Iterable[str]]],
) -> Optional[Dict[str, List[str]]]:
    """Canonical rule of one type: ``{"allow": [...], "deny": [...]}``.

    Blank and duplicate ids are dropped; an id both allowed and denied is kept
    as denied only (deny wins anyway for groups, and a personal rule has one
    state per id). ``None`` or two empty lists -> ``None`` (nothing said about
    this type).
    """
    if raw is None:
        return None
    deny: List[str] = []
    for e in raw.get(ACTION_DENY) or []:
        s = str(e or "").strip()
        if s and s not in deny:
            deny.append(s)
    allow: List[str] = []
    for e in raw.get(ACTION_ALLOW) or []:
        s = str(e or "").strip()
        if s and s not in allow and s not in deny:
            allow.append(s)
    if not allow and not deny:
        return None
    return {ACTION_ALLOW: allow, ACTION_DENY: deny}


# --- rules (shared by both levels) -------------------------------------------


async def _read_rules(
    subject_type: str, subject_id: str, tenant_id: str
) -> Dict[str, Dict[str, List[str]]]:
    """Rules of one subject: ``{resource_type: {"allow": [...], "deny": [...]}}``."""
    async with get_async_session_maker()() as session:
        rows = (
            (
                await session.execute(
                    select(AccessGrant)
                    .where(
                        AccessGrant.tenant_id == tenant_id,
                        AccessGrant.subject_type == subject_type,
                        AccessGrant.subject_id == subject_id,
                        AccessGrant.action.in_(ACTIONS),
                    )
                    .order_by(AccessGrant.id)
                )
            )
            .scalars()
            .all()
        )
    rules: Dict[str, Dict[str, List[str]]] = {}
    for r in rows:
        rule = rules.setdefault(r.resource_type, {ACTION_ALLOW: [], ACTION_DENY: []})
        if r.resource_id not in rule[r.action]:
            rule[r.action].append(r.resource_id)
    return rules


async def _write_rules(
    subject_type: str,
    subject_id: str,
    rules: Dict[str, Optional[Dict[str, Iterable[str]]]],
    *,
    tenant_id: str,
    actor: Optional[str],
) -> None:
    """Replace the subject's rules for the resource types present in ``rules``.

    ``None`` (or two empty lists) clears the type; types not in ``rules`` are
    left untouched. ``normalize_rule`` guarantees one state per id.
    """
    async with get_async_session_maker()() as session:
        for resource_type, raw in rules.items():
            await session.execute(
                delete(AccessGrant).where(
                    AccessGrant.tenant_id == tenant_id,
                    AccessGrant.subject_type == subject_type,
                    AccessGrant.subject_id == subject_id,
                    AccessGrant.resource_type == resource_type,
                )
            )
            rule = normalize_rule(raw)
            if rule is None:
                continue
            for action in ACTIONS:
                for rid in rule[action]:
                    session.add(
                        AccessGrant(
                            tenant_id=tenant_id,
                            subject_type=subject_type,
                            subject_id=subject_id,
                            resource_type=resource_type,
                            resource_id=rid,
                            action=action,
                            created_by=actor,
                        )
                    )
        await session.commit()


async def get_rules(
    group_id: str, *, tenant_id: str = "default"
) -> Dict[str, Dict[str, List[str]]]:
    """Rules of one group (types the group says nothing about are absent)."""
    return await _read_rules(SUBJECT_GROUP, group_id, tenant_id)


async def set_rules(
    group_id: str,
    rules: Dict[str, Optional[Dict[str, Iterable[str]]]],
    *,
    tenant_id: str = "default",
    actor: Optional[str] = None,
) -> None:
    """Replace the group's rules for the resource types present in ``rules``.

    ``None`` (or two empty lists) clears the type. Types not in ``rules`` are
    left untouched. Invalidates the cached principals of the members.
    """
    await _write_rules(SUBJECT_GROUP, group_id, rules, tenant_id=tenant_id, actor=actor)
    for uid in await list_member_ids(group_id):
        invalidate_principal(uid)


async def get_user_rules(
    user_id: str, *, tenant_id: str = "default"
) -> Dict[str, Dict[str, List[str]]]:
    """Personal rules of one user (``users.id``); types without rules are absent."""
    return await _read_rules(SUBJECT_USER, user_id, tenant_id)


async def _ensure_rules_apply(session, user_ids: Iterable[str]) -> None:
    """Refuse super-admins and service accounts: rules never apply to them, so
    a group membership or a personal rule would only mislead the admin."""
    admins = await _superadmins_in(session, user_ids)
    if admins:
        raise SuperadminNotAllowed(admins)
    services = await _service_accounts_in(session, user_ids)
    if services:
        raise ServiceAccountNotAllowed(services)


async def set_user_rules(
    user_id: str,
    rules: Dict[str, Optional[Dict[str, Iterable[str]]]],
    *,
    tenant_id: str = "default",
    actor: Optional[str] = None,
) -> None:
    """Replace the user's personal rules for the resource types in ``rules``.

    Same shape and semantics as ``set_rules``. Raises ``SuperadminNotAllowed``
    / ``ServiceAccountNotAllowed``. Invalidates only this user's principal.
    """
    async with get_async_session_maker()() as session:
        await _ensure_rules_apply(session, [user_id])
    await _write_rules(SUBJECT_USER, user_id, rules, tenant_id=tenant_id, actor=actor)
    invalidate_principal(user_id)


async def clear_user_rules(user_id: str) -> None:
    """Delete every personal rule of a user (promotion to super-admin, deletion)."""
    async with get_async_session_maker()() as session:
        await session.execute(
            delete(AccessGrant).where(
                AccessGrant.subject_type == SUBJECT_USER,
                AccessGrant.subject_id == user_id,
            )
        )
        await session.commit()
    invalidate_principal(user_id)


async def personal_rule_counts(tenant_id: str = "default") -> Dict[str, int]:
    """``{users.id: number of personal rules}`` for the users that have some
    (Account list of the admin-ui)."""
    async with get_async_session_maker()() as session:
        rows = (
            await session.execute(
                select(AccessGrant.subject_id, func.count())
                .where(
                    AccessGrant.tenant_id == tenant_id,
                    AccessGrant.subject_type == SUBJECT_USER,
                    AccessGrant.action.in_(ACTIONS),
                )
                .group_by(AccessGrant.subject_id)
            )
        ).all()
    return {uid: int(n) for uid, n in rows}


# --- groups ------------------------------------------------------------------


async def purge_resource_rules(resources: Iterable[tuple]) -> None:
    """Delete every rule, of any tenant, group or user, on items that no longer
    exist (``(resource_type, resource_id)``). Plugin ids can be reused, so a
    removed plugin must leave no permission behind."""
    keys = set(resources)
    if not keys:
        return
    async with get_async_session_maker()() as session:
        for resource_type, resource_id in keys:
            await session.execute(
                delete(AccessGrant).where(
                    AccessGrant.resource_type == resource_type,
                    AccessGrant.resource_id == resource_id,
                )
            )
        await session.commit()


def _info(g: UserGroup, member_count: int) -> GroupInfo:
    return GroupInfo(
        g.id,
        g.slug,
        g.name,
        g.description,
        member_count,
        bool(getattr(g, "members_can_edit", False)),
        bool(getattr(g, "is_default", False)),
    )


async def list_groups(tenant_id: str = "default") -> List[GroupInfo]:
    """All groups of the tenant with member counts, sorted by name."""
    async with get_async_session_maker()() as session:
        counts = dict(
            (
                await session.execute(
                    select(UserGroupMember.group_id, func.count())
                    .where(UserGroupMember.tenant_id == tenant_id)
                    .group_by(UserGroupMember.group_id)
                )
            ).all()
        )
        groups = (
            (
                await session.execute(
                    select(UserGroup).where(UserGroup.tenant_id == tenant_id)
                )
            )
            .scalars()
            .all()
        )
    out = [_info(g, int(counts.get(g.id, 0))) for g in groups]
    return sorted(out, key=lambda g: g.name.lower())


async def get_group(group_id: str, tenant_id: str = "default") -> GroupInfo:
    """One group; ``GroupNotFound`` if missing in the tenant."""
    for g in await list_groups(tenant_id):
        if g.id == group_id:
            return g
    raise GroupNotFound(group_id)


def _check_slug(slug: str) -> str:
    s = (slug or "").strip().lower()
    if not _SLUG_RE.match(s):
        raise InvalidSlug(slug)
    return s


async def _slug_in_use(
    session, tenant_id: str, slug: str, exclude_id: str = ""
) -> bool:
    row = (
        await session.execute(
            select(UserGroup.id).where(
                UserGroup.tenant_id == tenant_id,
                UserGroup.slug == slug,
                UserGroup.id != exclude_id,
            )
        )
    ).first()
    return row is not None


async def default_group_id_in(session, tenant_id: str) -> Optional[str]:
    """Id of the tenant's default group inside an open session, ``None`` if the
    admin chose none. Used where a user is created in a caller's transaction
    (SSO first login) so the membership is committed with the user row."""
    row = (
        await session.execute(
            select(UserGroup.id)
            .where(UserGroup.tenant_id == tenant_id, UserGroup.is_default.is_(True))
            .order_by(UserGroup.created_at)
            .limit(1)
        )
    ).first()
    return row[0] if row else None


async def default_group_id(tenant_id: str = "default") -> Optional[str]:
    """Id of the tenant's default group, ``None`` when there is none."""
    async with get_async_session_maker()() as session:
        return await default_group_id_in(session, tenant_id)


async def _make_only_default(session, tenant_id: str, group_id: str) -> None:
    """Clear the default flag of every other group of the tenant: at most one
    default group exists at a time (setting it on a group moves it)."""
    await session.execute(
        update(UserGroup)
        .where(
            UserGroup.tenant_id == tenant_id,
            UserGroup.id != group_id,
            UserGroup.is_default.is_(True),
        )
        .values(is_default=False)
    )


def slug_from_name(name: str) -> str:
    """Machine slug derived from a group name (``"Vendite Nord"`` -> ``vendite-nord``).

    Accents are folded to ASCII, anything else becomes ``-``; ``group`` when
    nothing usable is left. The slug is internal: the admin-ui never shows it.
    """
    import unicodedata

    ascii_name = (
        unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode()
    )
    s = re.sub(r"[^a-z0-9]+", "-", ascii_name.lower()).strip("-")[:56]
    return s if _SLUG_RE.match(s or "") else "group"


async def _unique_slug(session, tenant_id: str, base: str) -> str:
    """``base``, or ``base-2``, ``base-3``… the first one free in the tenant."""
    candidate, n = base, 1
    while await _slug_in_use(session, tenant_id, candidate):
        n += 1
        candidate = f"{base}-{n}"
    return candidate


async def create_group(
    *,
    name: str,
    slug: Optional[str] = None,
    description: Optional[str] = None,
    members_can_edit: bool = False,
    is_default: bool = False,
    tenant_id: str = "default",
    actor: Optional[str] = None,
) -> GroupInfo:
    """Create an empty group (no members, no rules).

    ``members_can_edit`` lets members holding the "groups" admin permission edit the
    group (off by default, see ``src/access/escalation.py``). ``is_default``
    makes it the group of new accounts, removing the flag from any other group.

    Without ``slug`` (what the admin-ui does) one is derived from the name and
    made unique in the tenant. An explicit slug is validated (``InvalidSlug``)
    and must be free (``GroupSlugTaken``).
    """
    async with get_async_session_maker()() as session:
        if slug is None:
            s = await _unique_slug(session, tenant_id, slug_from_name(name))
        else:
            s = _check_slug(slug)
            if await _slug_in_use(session, tenant_id, s):
                raise GroupSlugTaken(s)
        g = UserGroup(
            id=new_uuid7_str(),
            tenant_id=tenant_id,
            slug=s,
            name=(name or "").strip() or s,
            description=(description or "").strip() or None,
            members_can_edit=bool(members_can_edit),
            is_default=bool(is_default),
            created_by=actor,
        )
        session.add(g)
        await session.flush()
        if is_default:
            await _make_only_default(session, tenant_id, g.id)
        await session.commit()
        return _info(g, 0)


async def update_group(
    group_id: str,
    *,
    slug: Optional[str] = None,
    name: Optional[str] = None,
    description: Optional[str] = None,
    members_can_edit: Optional[bool] = None,
    is_default: Optional[bool] = None,
    tenant_id: str = "default",
) -> GroupInfo:
    """Rename / re-describe a group, change its ``members_can_edit`` flag or
    make it (or stop it being) the default group. Membership and rules are
    unchanged; the default flag only affects accounts created afterwards."""
    async with get_async_session_maker()() as session:
        g = await session.get(UserGroup, group_id)
        if g is None or g.tenant_id != tenant_id:
            raise GroupNotFound(group_id)
        if slug is not None:
            s = _check_slug(slug)
            if await _slug_in_use(session, tenant_id, s, exclude_id=group_id):
                raise GroupSlugTaken(s)
            g.slug = s
        if name is not None and name.strip():
            g.name = name.strip()
        if description is not None:
            g.description = description.strip() or None
        if members_can_edit is not None:
            g.members_can_edit = bool(members_can_edit)
        if is_default is not None:
            g.is_default = bool(is_default)
            if is_default:
                await _make_only_default(session, tenant_id, group_id)
        await session.commit()
    # Group slugs are part of the principal (``groups``).
    for uid in await list_member_ids(group_id):
        invalidate_principal(uid)
    return await get_group(group_id, tenant_id)


async def delete_group(group_id: str, tenant_id: str = "default") -> List[str]:
    """Delete a group with its memberships and rules.

    Members keep their other groups and their personal rules; a member left
    without groups is allowed (groups are optional). Deleting the default
    group leaves the tenant without one. Returns the former member ids.
    """
    member_ids = await list_member_ids(group_id)
    async with get_async_session_maker()() as session:
        g = await session.get(UserGroup, group_id)
        if g is None or g.tenant_id != tenant_id:
            raise GroupNotFound(group_id)
        await session.execute(
            delete(AccessGrant).where(
                AccessGrant.subject_type == SUBJECT_GROUP,
                AccessGrant.subject_id == group_id,
            )
        )
        await session.execute(
            delete(UserGroupMember).where(UserGroupMember.group_id == group_id)
        )
        await session.delete(g)
        await session.commit()
    for uid in member_ids:
        invalidate_principal(uid)
    return member_ids


# --- memberships -------------------------------------------------------------


async def list_member_ids(group_id: str) -> List[str]:
    """``users.id`` of the members of a group (any tenant check is the caller's)."""
    async with get_async_session_maker()() as session:
        return list(
            (
                await session.execute(
                    select(UserGroupMember.user_id)
                    .where(UserGroupMember.group_id == group_id)
                    .order_by(UserGroupMember.id)
                )
            ).scalars()
        )


async def _superadmins_in(session, user_ids: Iterable[str]) -> List[str]:
    """Those of ``user_ids`` that hold the ``admin`` role."""
    from src.data.user_password import get_roles

    ids = [u for u in user_ids if u]
    if not ids:
        return []
    rows = (await session.execute(select(User).where(User.id.in_(ids)))).scalars().all()
    return [u.id for u in rows if SUPERADMIN_ROLE in get_roles(u)]


async def _service_accounts_in(session, user_ids: Iterable[str]) -> List[str]:
    """Those of ``user_ids`` that are service accounts."""
    ids = [u for u in user_ids if u]
    if not ids:
        return []
    return list(
        (
            await session.execute(
                select(User.id).where(
                    User.id.in_(ids), User.account_type == ACCOUNT_TYPE_SERVICE
                )
            )
        ).scalars()
    )


async def set_members(
    group_id: str,
    user_ids: Sequence[str],
    *,
    tenant_id: str = "default",
    actor: Optional[str] = None,
) -> Dict[str, List[str]]:
    """Replace the members of a group. Returns ``{"added": [...], "removed": [...]}``.

    Raises ``ValueError`` for unknown user ids, ``SuperadminNotAllowed`` /
    ``ServiceAccountNotAllowed`` when such an account is added. Removed
    members may be left without groups.
    """
    wanted = list(dict.fromkeys(u.strip() for u in user_ids if u and u.strip()))
    async with get_async_session_maker()() as session:
        g = await session.get(UserGroup, group_id)
        if g is None or g.tenant_id != tenant_id:
            raise GroupNotFound(group_id)
        if wanted:
            found = set(
                (
                    await session.execute(
                        select(User.id).where(
                            User.id.in_(wanted), User.tenant_id == tenant_id
                        )
                    )
                ).scalars()
            )
            missing = [u for u in wanted if u not in found]
            if missing:
                raise ValueError(f"unknown users: {', '.join(missing)}")
        current = set(
            (
                await session.execute(
                    select(UserGroupMember.user_id).where(
                        UserGroupMember.group_id == group_id
                    )
                )
            ).scalars()
        )
        added = [u for u in wanted if u not in current]
        removed = sorted(current - set(wanted))
        await _ensure_rules_apply(session, added)
        if removed:
            await session.execute(
                delete(UserGroupMember).where(
                    UserGroupMember.group_id == group_id,
                    UserGroupMember.user_id.in_(removed),
                )
            )
        for uid in added:
            session.add(
                UserGroupMember(
                    group_id=group_id, user_id=uid, tenant_id=tenant_id, added_by=actor
                )
            )
        await session.commit()
    for uid in added + removed:
        invalidate_principal(uid)
    return {"added": added, "removed": removed}


async def list_user_groups(user_id: str, tenant_id: str = "default") -> List[GroupInfo]:
    """Groups a user belongs to, in membership order."""
    async with get_async_session_maker()() as session:
        gids = list(
            (
                await session.execute(
                    select(UserGroupMember.group_id)
                    .where(
                        UserGroupMember.user_id == user_id,
                        UserGroupMember.tenant_id == tenant_id,
                    )
                    .order_by(UserGroupMember.id)
                )
            ).scalars()
        )
    by_id = {g.id: g for g in await list_groups(tenant_id)}
    return [by_id[g] for g in gids if g in by_id]


async def set_user_groups(
    user_id: str,
    group_ids: Sequence[str],
    *,
    tenant_id: str = "default",
    actor: Optional[str] = None,
) -> Dict[str, List[str]]:
    """Replace the groups of one user (the user-page counterpart of
    ``set_members``). An empty list removes every group (allowed).

    Raises ``GroupNotFound`` for unknown ids, ``SuperadminNotAllowed`` /
    ``ServiceAccountNotAllowed`` when groups are given to such an account.
    """
    wanted = list(dict.fromkeys(g.strip() for g in group_ids if g and g.strip()))
    known = {g.id for g in await list_groups(tenant_id)}
    for gid in wanted:
        if gid not in known:
            raise GroupNotFound(gid)
    async with get_async_session_maker()() as session:
        if wanted:
            await _ensure_rules_apply(session, [user_id])
        current = set(
            (
                await session.execute(
                    select(UserGroupMember.group_id).where(
                        UserGroupMember.user_id == user_id,
                        UserGroupMember.tenant_id == tenant_id,
                    )
                )
            ).scalars()
        )
        added = [g for g in wanted if g not in current]
        removed = sorted(current - set(wanted))
        if removed:
            await session.execute(
                delete(UserGroupMember).where(
                    UserGroupMember.user_id == user_id,
                    UserGroupMember.group_id.in_(removed),
                )
            )
        for gid in added:
            session.add(
                UserGroupMember(
                    group_id=gid, user_id=user_id, tenant_id=tenant_id, added_by=actor
                )
            )
        await session.commit()
    invalidate_principal(user_id)
    return {"added": added, "removed": removed}


async def _user_rows(session, user_ids: Iterable[str]) -> Dict[str, User]:
    ids = list(user_ids)
    if not ids:
        return {}
    return {
        u.id: u
        for u in (await session.execute(select(User).where(User.id.in_(ids))))
        .scalars()
        .all()
    }


def _user_out(u: User) -> Dict[str, object]:
    return {"id": u.id, "identifier": u.identifier, "display_name": u.display_name}


async def _personal_by_user(tenant_id: str) -> Dict[str, Dict[tuple, str]]:
    """``{users.id: {(resource_type, resource_id): "allow"|"deny"}}``."""
    async with get_async_session_maker()() as session:
        rows = (
            await session.execute(
                select(
                    AccessGrant.subject_id,
                    AccessGrant.resource_type,
                    AccessGrant.resource_id,
                    AccessGrant.action,
                ).where(
                    AccessGrant.tenant_id == tenant_id,
                    AccessGrant.subject_type == SUBJECT_USER,
                    AccessGrant.action.in_(ACTIONS),
                )
            )
        ).all()
    out: Dict[str, Dict[tuple, str]] = {}
    for uid, rt, rid, action in rows:
        mine = out.setdefault(uid, {})
        # A stray duplicate resolves to deny (same rule as the Principal).
        if mine.get((rt, rid)) != ACTION_DENY:
            mine[(rt, rid)] = action
    return out


def _with_implied_plugins(
    subjects: Dict[str, Dict[tuple, str]], catalog: Sequence[object]
) -> Dict[str, Dict[tuple, str]]:
    """Add what older rules on parts imply for whole plugins, so that they can
    be compared with rules written on plugins (warnings only)."""
    return {
        sid: {**rules, **implied_plugin_rules(rules, catalog)}
        for sid, rules in subjects.items()
    }


async def _plugins_with_rules(tenant_id: str) -> List[object]:
    """Plugins some group or user has a rule on. Older rules on the parts are
    compared as plugins only for these; elsewhere they already match by item."""
    async with get_async_session_maker()() as session:
        ids = set(
            await session.scalars(
                select(AccessGrant.resource_id).where(
                    AccessGrant.tenant_id == tenant_id,
                    AccessGrant.resource_type == PLUGIN,
                )
            )
        )
    if not ids:
        return []
    from src.plugins.catalog import plugin_catalog

    return [p for p in plugin_catalog() if p.id in ids]


async def _group_index(tenant_id: str, catalog: Sequence[object]):
    """Groups, their rules as ``(type, id) -> group ids`` and memberships."""
    groups = {g.id: g for g in await list_groups(tenant_id)}
    rules = {gid: await get_rules(gid, tenant_id=tenant_id) for gid in groups}
    allow: Dict[tuple, set] = {}
    deny: Dict[tuple, set] = {}
    flat = {
        gid: {
            (rt, rid): action
            for rt, rule in by_type.items()
            for action in ACTIONS
            for rid in rule.get(action, [])
        }
        for gid, by_type in rules.items()
    }
    for gid, own in _with_implied_plugins(flat, catalog).items():
        for key, action in own.items():
            (allow if action == ACTION_ALLOW else deny).setdefault(key, set()).add(gid)
    async with get_async_session_maker()() as session:
        rows = (
            await session.execute(
                select(UserGroupMember.user_id, UserGroupMember.group_id).where(
                    UserGroupMember.tenant_id == tenant_id
                )
            )
        ).all()
    users_of: Dict[str, set] = {}
    for uid, gid in rows:
        users_of.setdefault(uid, set()).add(gid)
    return groups, allow, deny, users_of


async def rule_conflicts(tenant_id: str = "default") -> List[Dict[str, object]]:
    """Items allowed by one group and denied by another group of the same user.

    Deny wins between groups, so these users cannot use the item, but the
    admin probably did not mean it. One entry per ``(resource_type,
    resource_id)`` that affects at least one user: the allowing / denying
    groups those users belong to (names) and the affected users (``id``,
    ``identifier``, ``display_name``). Users with a personal rule on the item
    are not affected (their rule decides) and are left out; they appear in
    ``personal_overrides`` instead.
    """
    catalog = await _plugins_with_rules(tenant_id)
    groups, allow, deny, users_of = await _group_index(tenant_id, catalog)
    contested = [key for key in allow if key in deny]
    if not contested:
        return []
    personal = _with_implied_plugins(await _personal_by_user(tenant_id), catalog)
    async with get_async_session_maker()() as session:
        user_rows = await _user_rows(session, users_of)
    out: List[Dict[str, object]] = []
    for rt, rid in sorted(contested):
        allowing, denying = allow[(rt, rid)], deny[(rt, rid)]
        affected = sorted(
            uid
            for uid, gids in users_of.items()
            if gids & allowing
            and gids & denying
            and uid in user_rows
            and (rt, rid) not in personal.get(uid, {})
        )
        if not affected:
            continue
        involved = set().union(*(users_of[u] for u in affected))
        out.append(
            {
                "resource_type": rt,
                "resource_id": rid,
                "allowed_by": sorted(groups[g].name for g in allowing & involved),
                "denied_by": sorted(groups[g].name for g in denying & involved),
                "users": [_user_out(user_rows[u]) for u in affected],
            }
        )
    return out


def group_state(
    key: tuple, gids: set, allow: Dict[tuple, set], deny: Dict[tuple, set]
) -> str:
    """Outcome of the groups alone for one item: ``allowed``, ``denied`` or
    ``none`` (no group of the user says anything)."""
    if gids & deny.get(key, set()):
        return "denied"
    if gids & allow.get(key, set()):
        return "allowed"
    return "none"


async def personal_overrides(tenant_id: str = "default") -> List[Dict[str, object]]:
    """Personal rules that reverse the outcome of the user's groups.

    A personal ``allow`` on an item the groups deny, or a personal ``deny``
    on an item the groups allow. One entry per (user, item): ``user``,
    ``resource_type``, ``resource_id``, ``personal`` (``allow``/``deny``),
    ``groups_state`` and the group names behind it (``allowed_by`` /
    ``denied_by``). Shown as "Eccezioni personali" on the Groups tab.
    """
    personal = await _personal_by_user(tenant_id)
    if not personal:
        return []
    catalog = await _plugins_with_rules(tenant_id)
    personal = _with_implied_plugins(personal, catalog)
    groups, allow, deny, users_of = await _group_index(tenant_id, catalog)
    async with get_async_session_maker()() as session:
        user_rows = await _user_rows(session, personal)
    out: List[Dict[str, object]] = []
    for uid in sorted(
        personal, key=lambda u: (user_rows[u].identifier or "") if u in user_rows else u
    ):
        if uid not in user_rows:
            continue
        gids = users_of.get(uid, set())
        for (rt, rid), action in sorted(personal[uid].items()):
            state = group_state((rt, rid), gids, allow, deny)
            reverses = (action == ACTION_ALLOW and state == "denied") or (
                action == ACTION_DENY and state == "allowed"
            )
            if not reverses:
                continue
            out.append(
                {
                    "user": _user_out(user_rows[uid]),
                    "resource_type": rt,
                    "resource_id": rid,
                    "personal": action,
                    "groups_state": state,
                    "allowed_by": sorted(
                        groups[g].name for g in gids & allow.get((rt, rid), set())
                    ),
                    "denied_by": sorted(
                        groups[g].name for g in gids & deny.get((rt, rid), set())
                    ),
                }
            )
    return out


async def add_to_default_group(
    user_id: str, tenant_id: str = "default"
) -> Optional[str]:
    """Put a new account in the tenant's default group, if the admin set one.

    No-op (returns ``None``) when there is no default group or the user is
    already in some group. Called when a person is created without an
    explicit group list. Returns the group id joined.
    """
    async with get_async_session_maker()() as session:
        has_group = (
            await session.execute(
                select(UserGroupMember.id)
                .where(UserGroupMember.user_id == user_id)
                .limit(1)
            )
        ).first()
        if has_group:
            return None
        gid = await default_group_id_in(session, tenant_id)
        if gid is None:
            return None
        session.add(
            UserGroupMember(
                group_id=gid, user_id=user_id, tenant_id=tenant_id, added_by="system"
            )
        )
        await session.commit()
    invalidate_principal(user_id)
    return gid


async def remove_from_all_groups(user_id: str) -> None:
    """Drop every membership of a user."""
    async with get_async_session_maker()() as session:
        await session.execute(
            delete(UserGroupMember).where(UserGroupMember.user_id == user_id)
        )
        await session.commit()
    invalidate_principal(user_id)


async def clear_user_access(user_id: str) -> None:
    """Drop every membership and personal rule of a user.

    Called on promotion to super-admin (rules no longer apply; a later
    demotion starts from nothing, like a new user without groups) and on
    service-account creation.
    """
    await remove_from_all_groups(user_id)
    await clear_user_rules(user_id)


async def delete_user_access(user_id: str) -> None:
    """Remove a deleted user's memberships and personal rules (explicit
    cleanup: FK cascades are not enforced on patched SQLite databases)."""
    await clear_user_access(user_id)
