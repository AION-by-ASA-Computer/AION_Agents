"""Persistence for user groups, memberships and access rules.

All writes to ``user_groups``, ``user_group_members`` and ``access_grants`` go
through this module so that every change also invalidates the cached
principals of the affected users (``src.access.principal``). Callers (the
``/admin/groups`` and ``/admin/users/{id}/groups`` endpoints) add auditing.

Permission model (``docs/security/groups-and-permissions.md``):

- Rules belong to **groups only**: users have no personal rules and inherit
  everything from their groups.
- For each resource (one profile, one skill, one MCP server, one native tool
  group, one admin area) a group either **allows** it, **denies** it or says
  nothing. Stored as ``access_grants`` rows with ``subject_type="group"`` and
  ``action`` ``allow`` / ``deny``; no row = says nothing.
- For a user, a resource is usable when at least one of their groups allows
  it and **none** denies it (deny always wins). With no allow anywhere the
  answer is no: by default a user can do nothing.
- Every non-super-admin user belongs to at least one group. Users created
  without an explicit group (SSO first login, service accounts, demoted
  admins) join the system group "Nuovi utenti" (``DEFAULT_GROUP_SLUG``),
  which grants nothing until an admin changes it and cannot be deleted.
- Super-admins (``admin`` role) are never in a group: rules do not apply to
  them, they can do everything.

In the API a group's rules are ``{resource_type: {"allow": [ids], "deny":
[ids]}}``; types without rows are absent.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional, Sequence

from sqlalchemy import delete, func, select

from src.access.principal import SUPERADMIN_ROLE, invalidate_principal
from src.data.engine import get_async_session_maker
from src.data.ids import new_uuid7_str
from src.data.models import AccessGrant, User, UserGroup, UserGroupMember

logger = logging.getLogger("aion.access.store")

SUBJECT_GROUP = "group"
ACTION_ALLOW = "allow"
ACTION_DENY = "deny"
ACTIONS = (ACTION_ALLOW, ACTION_DENY)

# Resource types a group can have rules for. ``admin_section`` ids are the
# admin panel permissions (``src/access/admin_areas.py``: ``profiles``,
# ``accounts``…), ``chat_feature`` ids the chat-ui functions
# (``src/access/policy.py`` ``CHAT_FEATURES``); both are shown side by side in
# the "Autorizzazioni" tab of the admin-ui.
EDITABLE_RESOURCE_TYPES = (
    "profile",
    "skill",
    "mcp_server",
    "native_tool_group",
    "admin_section",
    "chat_feature",
)

# System group for users created without an explicit group. It exists in every
# tenant (created on demand), cannot be deleted or renamed to another slug and
# starts with no rules, so its members can do nothing until an admin decides.
DEFAULT_GROUP_SLUG = "new-users"
DEFAULT_GROUP_NAME = "Nuovi utenti"

_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")


class GroupNotFound(Exception):
    """No group with that id in the tenant."""


class GroupSlugTaken(Exception):
    """Another group of the tenant already uses that slug."""


class InvalidSlug(ValueError):
    """Group slug outside ``[a-z0-9][a-z0-9_-]{0,63}``."""


class SystemGroupProtected(Exception):
    """The default group cannot be deleted or get another slug."""


class GroupRequired(Exception):
    """The change would leave these users without any group.

    ``user_ids`` lists them so the API can tell the admin who is affected.
    """

    def __init__(self, user_ids: Sequence[str]):
        super().__init__(", ".join(user_ids))
        self.user_ids = list(user_ids)


class SuperadminNotAllowed(Exception):
    """Super-admins are never members of a group (rules do not apply to them)."""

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

    @property
    def is_system(self) -> bool:
        """True for the default group "Nuovi utenti"."""
        return self.slug == DEFAULT_GROUP_SLUG


def normalize_rule(
    raw: Optional[Dict[str, Iterable[str]]],
) -> Optional[Dict[str, List[str]]]:
    """Canonical rule of one type: ``{"allow": [...], "deny": [...]}``.

    Blank and duplicate ids are dropped; an id both allowed and denied is kept
    as denied only (deny wins anyway). ``None`` or two empty lists -> ``None``
    (the group says nothing about this type).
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


# --- rules -------------------------------------------------------------------


async def get_rules(
    group_id: str, *, tenant_id: str = "default"
) -> Dict[str, Dict[str, List[str]]]:
    """Rules of one group: ``{resource_type: {"allow": [...], "deny": [...]}}``.

    Types the group says nothing about are absent.
    """
    async with get_async_session_maker()() as session:
        rows = (
            (
                await session.execute(
                    select(AccessGrant)
                    .where(
                        AccessGrant.tenant_id == tenant_id,
                        AccessGrant.subject_type == SUBJECT_GROUP,
                        AccessGrant.subject_id == group_id,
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
    async with get_async_session_maker()() as session:
        for resource_type, raw in rules.items():
            await session.execute(
                delete(AccessGrant).where(
                    AccessGrant.tenant_id == tenant_id,
                    AccessGrant.subject_type == SUBJECT_GROUP,
                    AccessGrant.subject_id == group_id,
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
                            subject_type=SUBJECT_GROUP,
                            subject_id=group_id,
                            resource_type=resource_type,
                            resource_id=rid,
                            action=action,
                            created_by=actor,
                        )
                    )
        await session.commit()
    for uid in await list_member_ids(group_id):
        invalidate_principal(uid)


# --- groups ------------------------------------------------------------------


async def list_groups(tenant_id: str = "default") -> List[GroupInfo]:
    """All groups of the tenant with member counts, sorted by name.

    The default group is created here if missing, so it is always listed.
    """
    await ensure_default_group(tenant_id)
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
    out = [
        GroupInfo(
            g.id,
            g.slug,
            g.name,
            g.description,
            int(counts.get(g.id, 0)),
            bool(getattr(g, "members_can_edit", False)),
        )
        for g in groups
    ]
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


async def default_group_id_in(session, tenant_id: str) -> str:
    """Id of the default group inside an open session (created if missing).

    Used where a user is created in a caller's transaction (SSO first login)
    so the membership is committed together with the user row.
    """
    row = (
        await session.execute(
            select(UserGroup.id).where(
                UserGroup.tenant_id == tenant_id,
                UserGroup.slug == DEFAULT_GROUP_SLUG,
            )
        )
    ).first()
    if row:
        return row[0]
    g = UserGroup(
        id=new_uuid7_str(),
        tenant_id=tenant_id,
        slug=DEFAULT_GROUP_SLUG,
        name=DEFAULT_GROUP_NAME,
        description="Gruppo di sistema per i nuovi account: non concede nulla "
        "finché un amministratore non lo modifica.",
        created_by="system",
    )
    session.add(g)
    await session.flush()
    return g.id


async def ensure_default_group(tenant_id: str = "default") -> str:
    """Id of the default group "Nuovi utenti" of the tenant (created if missing)."""
    async with get_async_session_maker()() as session:
        gid = await default_group_id_in(session, tenant_id)
        await session.commit()
    return gid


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
    tenant_id: str = "default",
    actor: Optional[str] = None,
) -> GroupInfo:
    """Create an empty group (no members, no rules).

    ``members_can_edit`` lets members holding the "groups" admin permission edit the
    group (off by default, see ``src/access/escalation.py``).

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
            created_by=actor,
        )
        session.add(g)
        await session.commit()
        return GroupInfo(g.id, g.slug, g.name, g.description, 0, g.members_can_edit)


async def update_group(
    group_id: str,
    *,
    slug: Optional[str] = None,
    name: Optional[str] = None,
    description: Optional[str] = None,
    members_can_edit: Optional[bool] = None,
    tenant_id: str = "default",
) -> GroupInfo:
    """Rename / re-describe a group or change its ``members_can_edit`` flag.
    Membership and rules are unchanged.

    The default group keeps its slug (``SystemGroupProtected``): it is how the
    system finds it.
    """
    async with get_async_session_maker()() as session:
        g = await session.get(UserGroup, group_id)
        if g is None or g.tenant_id != tenant_id:
            raise GroupNotFound(group_id)
        if slug is not None:
            s = _check_slug(slug)
            if g.slug == DEFAULT_GROUP_SLUG and s != DEFAULT_GROUP_SLUG:
                raise SystemGroupProtected(group_id)
            if await _slug_in_use(session, tenant_id, s, exclude_id=group_id):
                raise GroupSlugTaken(s)
            g.slug = s
        if name is not None and name.strip():
            g.name = name.strip()
        if description is not None:
            g.description = description.strip() or None
        if members_can_edit is not None:
            g.members_can_edit = bool(members_can_edit)
        await session.commit()
    # Group slugs are part of the principal (``groups``).
    for uid in await list_member_ids(group_id):
        invalidate_principal(uid)
    return await get_group(group_id, tenant_id)


async def _only_group_members(
    session, group_id: str, user_ids: Iterable[str]
) -> List[str]:
    """Those of ``user_ids`` (members of ``group_id``) with no other group."""
    ids = list(user_ids)
    if not ids:
        return []
    others = set(
        (
            await session.execute(
                select(UserGroupMember.user_id).where(
                    UserGroupMember.user_id.in_(ids),
                    UserGroupMember.group_id != group_id,
                )
            )
        ).scalars()
    )
    return [u for u in ids if u not in others]


async def delete_group(group_id: str, tenant_id: str = "default") -> None:
    """Delete a group with its memberships and rules.

    Refused for the default group (``SystemGroupProtected``) and when some
    members would be left without any group (``GroupRequired``).
    """
    member_ids = await list_member_ids(group_id)
    async with get_async_session_maker()() as session:
        g = await session.get(UserGroup, group_id)
        if g is None or g.tenant_id != tenant_id:
            raise GroupNotFound(group_id)
        if g.slug == DEFAULT_GROUP_SLUG:
            raise SystemGroupProtected(group_id)
        orphans = await _only_group_members(session, group_id, member_ids)
        if orphans:
            raise GroupRequired(orphans)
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


async def set_members(
    group_id: str,
    user_ids: Sequence[str],
    *,
    tenant_id: str = "default",
    actor: Optional[str] = None,
) -> Dict[str, List[str]]:
    """Replace the members of a group. Returns ``{"added": [...], "removed": [...]}``.

    Raises ``ValueError`` for unknown user ids, ``SuperadminNotAllowed`` when a
    super-admin is added and ``GroupRequired`` when a removed member would be
    left without any group.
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
        admins = await _superadmins_in(session, added)
        if admins:
            raise SuperadminNotAllowed(admins)
        orphans = await _only_group_members(session, group_id, removed)
        if orphans:
            raise GroupRequired(orphans)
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
    ``set_members``).

    Raises ``GroupNotFound`` for unknown ids, ``GroupRequired`` for an empty
    list (every user needs a group) and ``SuperadminNotAllowed`` for a
    super-admin.
    """
    wanted = list(dict.fromkeys(g.strip() for g in group_ids if g and g.strip()))
    known = {g.id for g in await list_groups(tenant_id)}
    for gid in wanted:
        if gid not in known:
            raise GroupNotFound(gid)
    async with get_async_session_maker()() as session:
        if await _superadmins_in(session, [user_id]):
            raise SuperadminNotAllowed([user_id])
        if not wanted:
            raise GroupRequired([user_id])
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


async def rule_conflicts(tenant_id: str = "default") -> List[Dict[str, object]]:
    """Items allowed by one group and denied by another group of the same user.

    Deny always wins, so these users simply cannot use the item, but the
    admin probably did not mean it. One entry per ``(resource_type,
    resource_id)`` that affects at least one user: the allowing / denying
    groups those users belong to (names) and the affected users (``id``,
    ``identifier``, ``display_name``). Listing the users prepares for personal
    rules, where the conflict will be per user.
    """
    groups = {g.id: g for g in await list_groups(tenant_id)}
    rules = {gid: await get_rules(gid, tenant_id=tenant_id) for gid in groups}
    # (resource_type, id) -> group ids that allow / deny it.
    allow: Dict[tuple, set] = {}
    deny: Dict[tuple, set] = {}
    for gid, by_type in rules.items():
        for rt, rule in by_type.items():
            for rid in rule.get(ACTION_ALLOW, []):
                allow.setdefault((rt, rid), set()).add(gid)
            for rid in rule.get(ACTION_DENY, []):
                deny.setdefault((rt, rid), set()).add(gid)
    contested = [key for key in allow if key in deny]
    if not contested:
        return []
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
        user_rows = {
            u.id: u
            for u in (
                await session.execute(
                    select(User).where(User.id.in_(list(users_of) or [""]))
                )
            )
            .scalars()
            .all()
        }
    out: List[Dict[str, object]] = []
    for rt, rid in sorted(contested):
        allowing, denying = allow[(rt, rid)], deny[(rt, rid)]
        affected = sorted(
            uid
            for uid, gids in users_of.items()
            if gids & allowing and gids & denying and uid in user_rows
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
                "users": [
                    {
                        "id": u,
                        "identifier": user_rows[u].identifier,
                        "display_name": user_rows[u].display_name,
                    }
                    for u in affected
                ],
            }
        )
    return out


async def add_to_default_group(user_id: str, tenant_id: str = "default") -> None:
    """Put a user without groups in "Nuovi utenti" (no-op if already in a group).

    Called when an account is created without an explicit group (service
    accounts, demoted super-admins) so the "every user has a group" rule holds.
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
            return
        gid = await default_group_id_in(session, tenant_id)
        session.add(
            UserGroupMember(
                group_id=gid, user_id=user_id, tenant_id=tenant_id, added_by="system"
            )
        )
        await session.commit()
    invalidate_principal(user_id)


async def remove_from_all_groups(user_id: str) -> None:
    """Drop every membership of a user (promotion to super-admin)."""
    async with get_async_session_maker()() as session:
        await session.execute(
            delete(UserGroupMember).where(UserGroupMember.user_id == user_id)
        )
        await session.commit()
    invalidate_principal(user_id)


async def delete_user_access(user_id: str) -> None:
    """Remove a deleted user's memberships (explicit cleanup: FK cascades are
    not enforced on patched SQLite databases)."""
    await remove_from_all_groups(user_id)
