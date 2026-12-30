"""The calling user as seen by the access layer (``Principal``).

A ``Principal`` bundles everything a permission decision needs: the user row,
its roles **read from the DB** (not from the login token, so promotions and
revocations apply without re-login), its groups and its effective access per
resource type, computed from two levels of rules (``src.access.store``):

1. **group rules**: a resource is usable when one of the user's groups allows
   it and no group denies it (deny wins between groups);
2. **personal rules** (``access_grants.subject_type='user'``): when the user
   has one on a resource it wins over the groups, in both directions.

Super-admins are unrestricted. Service accounts are unrestricted in chat
(profiles, skills, MCP, tools, chat features) and never get admin-panel
permissions. Identities without a ``users`` row (anonymous / single-user mode)
are unrestricted.

Principals are cached in-process for a short TTL (``AION_ACCESS_CACHE_TTL_SEC``,
default 15s) because they are read on every chat request; every write that
changes roles or access must call ``invalidate_principal`` so changes apply
immediately. The backend runs with ``--workers 1`` (see CLAUDE.md), so an
in-process cache is coherent.

Used by ``src.access.policy``, ``src.api.auth_login`` (roles refresh) and the
``/auth/me`` payload.
"""

from __future__ import annotations

import logging
import os
import time
from dataclasses import dataclass, field
from typing import Any, Dict, FrozenSet, List, NamedTuple, Optional, Sequence, Tuple

from src.access.plugin_rules import (
    ITEM_TYPES,
    PLUGIN,
    apply_plugin_rules,
    usable_plugins,
)

logger = logging.getLogger("aion.access.principal")

# Role that grants everything (super-admin). Kept as a role on ``users.roles``
# so the admin can never lock themself out via rules; super-admins are never
# members of a group, have no personal rules and rules do not apply to them.
SUPERADMIN_ROLE = "admin"

# ``access_grants.subject_type`` values. Every read of the table filters on
# one of them explicitly, so a personal rule is never read as a group rule.
SUBJECT_GROUP = "group"
SUBJECT_USER = "user"

# Resource type of the admin panel permissions: the only type service accounts
# never get (they are unrestricted for every other type).
ADMIN_SECTION = "admin_section"

# ``users.account_type`` of service accounts (``src/data/service_accounts.py``).
ACCOUNT_TYPE_SERVICE = "service"


def _tenant(tenant_id: Optional[str] = None) -> str:
    """Effective tenant: explicit value, else ``AION_DEFAULT_TENANT_ID``."""
    t = (tenant_id or os.getenv("AION_DEFAULT_TENANT_ID") or "default").strip()
    return t or "default"


def _cache_ttl() -> float:
    """Principal cache TTL in seconds; ``0`` disables the cache."""
    try:
        return max(0.0, float(os.getenv("AION_ACCESS_CACHE_TTL_SEC", "15")))
    except ValueError:
        return 15.0


class RuleRow(NamedTuple):
    """One rule, detached from the database session."""

    subject_type: str
    subject_id: str
    resource_type: str
    resource_id: str
    action: str


@dataclass(frozen=True)
class Principal:
    """Effective identity + access data of one user.

    ``unrestricted`` principals (super-admins, identities without a ``users``
    row such as the anonymous / single-user mode) can use everything:
    ``allowed_ids`` returns ``None`` for them. Service accounts get ``None``
    for every type except ``admin_section`` (nothing there). Everybody else
    gets, per resource type, the ordered tuple of usable ids (empty =
    nothing): the ids the user allows personally, then those allowed by at
    least one group, denied by no group and not denied personally.

    ``profile_grants`` is that tuple for profiles; the order matters
    (personal allows first, then groups in membership order, then rule order)
    because the first slug is the fallback for the default profile.
    ``allowed`` holds the other types, ``denied`` the ids denied by a group
    and ``personal`` the user's own rules (for effective views).
    """

    user_row_id: Optional[str]
    identifier: Optional[str] = None
    tenant_id: str = "default"
    roles: Tuple[str, ...] = ()
    account_type: str = "human"
    exists: bool = False
    profile_grants: Optional[Tuple[str, ...]] = None
    # Slugs of the user's groups, in membership order.
    groups: Tuple[str, ...] = field(default_factory=tuple)
    # resource_type -> usable ids, except profiles (missing type = nothing).
    allowed: Dict[str, Tuple[str, ...]] = field(
        default_factory=dict, compare=False, hash=False
    )
    # resource_type -> ids denied by at least one group.
    denied: Dict[str, Tuple[str, ...]] = field(
        default_factory=dict, compare=False, hash=False
    )
    # resource_type -> {id: "allow" | "deny"}: the user's personal rules.
    personal: Dict[str, Dict[str, str]] = field(
        default_factory=dict, compare=False, hash=False
    )

    @property
    def is_superadmin(self) -> bool:
        """True for users holding the ``admin`` role (full admin panel)."""
        return SUPERADMIN_ROLE in self.roles

    @property
    def is_service(self) -> bool:
        """True for service accounts (``users.account_type='service'``)."""
        return self.account_type == ACCOUNT_TYPE_SERVICE

    @property
    def unrestricted(self) -> bool:
        """Rules do not apply: super-admin or no ``users`` row."""
        return self.is_superadmin or not self.exists

    def allowed_ids(self, resource_type: str) -> Optional[Tuple[str, ...]]:
        """Usable ids for a resource type (``None`` = everything)."""
        if self.unrestricted:
            return None
        if self.is_service:
            # Product rule: service accounts may do everything in chat and
            # nothing in the admin panel (no groups, no personal rules).
            return () if resource_type == ADMIN_SECTION else None
        if resource_type == "profile":
            return self.profile_grants or ()
        return self.allowed.get(resource_type, ())

    @property
    def allowed_profile_set(self) -> Optional[FrozenSet[str]]:
        """Usable profile slugs as a set, ``None`` = unrestricted."""
        grants = self.allowed_ids("profile")
        return None if grants is None else frozenset(grants)


# (engine id, tenant, user_row_id) -> (expires_at monotonic, Principal).
# The engine id keeps isolated test DBs (re-created engines) from sharing
# entries; in production there is a single engine.
_CACHE: Dict[Tuple[int, str, str], Tuple[float, Principal]] = {}


def _engine_key() -> int:
    """Identity of the current session factory, read WITHOUT side effects.

    ``get_engine()`` would lazily create an engine (and replace the session
    factory) when none exists, silently switching the DB under callers that
    installed their own factory; here we only look at the module globals.
    """
    from src.data import engine as engine_mod

    return id(getattr(engine_mod, "_session_factory", None))


def clear_principal_cache() -> None:
    """Drop every cached principal (tests, bulk changes)."""
    _CACHE.clear()


def invalidate_principal(user_row_id: Optional[str] = None) -> None:
    """Forget the cached principal of one user (all of them when ``None``).

    Call after any write that changes roles, group membership or rules, so the
    next request sees the new state.
    """
    if not user_row_id:
        _CACHE.clear()
        return
    for key in [k for k in _CACHE if k[2] == user_row_id]:
        _CACHE.pop(key, None)


async def resolve_user_row_id(
    user_id: Optional[str], tenant_id: Optional[str] = None
) -> Optional[str]:
    """``users.id`` from the identifier used in chat, or from the row id itself.

    Many tables store the identifier (``Mario_Rossi``) while access tables store
    the row id: this is the one helper that bridges them. ``"default"`` and
    empty values map to ``None`` (anonymous / single-user mode). Case-insensitive
    fallback on the identifier, without LIKE wildcards.
    """
    key = (user_id or "").strip()
    if not key or key == "default":
        return None
    from sqlalchemy import func, or_, select

    from src.data.engine import get_async_session_maker
    from src.data.models import User

    tenant = _tenant(tenant_id)
    async with get_async_session_maker()() as session:
        for cond in (
            or_(User.identifier == key, User.id == key),
            func.lower(User.identifier) == key.lower(),
        ):
            row = (
                await session.execute(
                    select(User.id).where(User.tenant_id == tenant, cond).limit(1)
                )
            ).first()
            if row:
                return row[0]
    return None


def combine_rules(
    group_allow: Dict[str, List[str]],
    group_deny: Dict[str, List[str]],
    personal: Dict[str, Dict[str, str]],
) -> Dict[str, Tuple[str, ...]]:
    """Effective usable ids per resource type from the two levels of rules.

    ``group_allow`` / ``group_deny``: ids allowed / denied by the user's
    groups, in membership then rule order. ``personal``: ``{type: {id:
    "allow"|"deny"}}`` in rule order. Rules
    (``docs/security/groups-and-permissions.md``):

    - between groups the deny wins: ``allow - deny``;
    - a personal rule wins over the groups: a personal ``allow`` adds the id
      even if a group denies it, a personal ``deny`` removes it even if a
      group allows it;
    - personal allows come first, so the default-profile fallback prefers
      what the admin granted to this very user.

    Pure function, shared with the effective-access view and the tests.
    """
    out: Dict[str, Tuple[str, ...]] = {}
    for rt in set(group_allow) | set(personal):
        mine = personal.get(rt, {})
        ids: List[str] = [i for i, a in mine.items() if a == "allow"]
        denied = set(group_deny.get(rt, ()))
        for i in group_allow.get(rt, ()):
            if i in mine or i in denied or i in ids:
                continue
            ids.append(i)
        out[rt] = tuple(ids)
    return out


def _expand_plugin_rules(
    rows: Sequence[Any],
) -> Tuple[List[RuleRow], List[Any]]:
    """Rule rows with the ones on plugins turned into rules on their parts
    (``src/access/plugin_rules.py``), and the plugin catalogue used.

    When the catalogue cannot be read, a user with plugin rules gets no skill,
    MCP server or native tool: an unreadable ``deny`` must not open anything.
    """
    plain = [
        RuleRow(r.subject_type, r.subject_id, r.resource_type, r.resource_id, r.action)
        for r in rows
    ]
    if not any(r.resource_type in (PLUGIN, *ITEM_TYPES) for r in plain):
        return plain, []
    try:
        from src.plugins.catalog import plugin_catalog

        catalog = plugin_catalog()
    except Exception:
        logger.exception("plugin catalogue unavailable")
        if any(r.resource_type == PLUGIN for r in plain):
            plain = [r for r in plain if r.resource_type not in (PLUGIN, *ITEM_TYPES)]
        return plain, []
    subjects: Dict[Tuple[str, str], Dict[Tuple[str, str], str]] = {}
    for r in plain:
        rules = subjects.setdefault((r.subject_type, r.subject_id), {})
        # A stray duplicate resolves to deny, the safer reading.
        if rules.get((r.resource_type, r.resource_id)) != "deny":
            rules[r.resource_type, r.resource_id] = r.action
    return [
        RuleRow(*subject, *key, action)
        for subject, rules in subjects.items()
        for key, action in apply_plugin_rules(rules, catalog).items()
    ], catalog


async def _load_from_db(user_row_id: str, tenant: str) -> Principal:
    """Read the user row, its groups and both levels of rules.

    Super-admins and service accounts skip the rules entirely (they are never
    in a group and have no personal rules). For the others one query reads
    the group rules (``subject_type='group'``) and the personal rules
    (``subject_type='user'``); ``combine_rules`` applies the priorities.
    """
    from sqlalchemy import and_, or_, select
    from sqlalchemy.exc import OperationalError, ProgrammingError

    from src.data.engine import get_async_session_maker
    from src.data.models import AccessGrant, User, UserGroup, UserGroupMember
    from src.data.user_password import get_roles

    async with get_async_session_maker()() as session:
        user = await session.get(User, user_row_id)
        if user is None:
            # No row: anonymous / single-user mode, not restricted.
            return Principal(user_row_id=user_row_id, tenant_id=tenant, exists=False)
        user_tenant = user.tenant_id or tenant
        # Snapshot the row now: a rollback below (missing tables) expires it.
        user_fields = {
            "user_row_id": user.id,
            "identifier": user.identifier,
            "roles": tuple(get_roles(user)),
            "account_type": getattr(user, "account_type", None) or "human",
        }
        if (
            SUPERADMIN_ROLE in user_fields["roles"]
            or user_fields["account_type"] == ACCOUNT_TYPE_SERVICE
        ):
            return Principal(**user_fields, tenant_id=user_tenant, exists=True)
        # The access tables exist once the backend has started (create_all +
        # Alembic). On a database not migrated yet there are no rules: the
        # user gets nothing, like any user without rules.
        try:
            group_rows = (
                await session.execute(
                    select(UserGroup.id, UserGroup.slug)
                    .join(UserGroupMember, UserGroupMember.group_id == UserGroup.id)
                    .where(
                        UserGroupMember.user_id == user_row_id,
                        UserGroup.tenant_id == user_tenant,
                    )
                    .order_by(UserGroupMember.id)
                )
            ).all()
            group_ids = [g[0] for g in group_rows]
            # One query for both levels; subject_type is always explicit.
            subject_filter = and_(
                AccessGrant.subject_type == SUBJECT_USER,
                AccessGrant.subject_id == user_row_id,
            )
            if group_ids:
                subject_filter = or_(
                    subject_filter,
                    and_(
                        AccessGrant.subject_type == SUBJECT_GROUP,
                        AccessGrant.subject_id.in_(group_ids),
                    ),
                )
            grant_rows = (
                (
                    await session.execute(
                        select(AccessGrant)
                        .where(
                            AccessGrant.tenant_id == user_tenant,
                            AccessGrant.action.in_(("allow", "deny")),
                            subject_filter,
                        )
                        .order_by(AccessGrant.id)
                    )
                )
                .scalars()
                .all()
            )
        except (OperationalError, ProgrammingError) as exc:
            await session.rollback()
            logger.warning("access tables unavailable, user gets nothing: %s", exc)
            group_rows, grant_rows = [], []
        group_ids = [g[0] for g in group_rows]

    grant_rows, catalog = _expand_plugin_rules(grant_rows)
    # Split the rows by level. Group rules in membership order, then rule order.
    order = {gid: i for i, gid in enumerate(group_ids)}
    group_allow: Dict[str, List[str]] = {}
    group_deny: Dict[str, List[str]] = {}
    personal: Dict[str, Dict[str, str]] = {}
    group_grants = [g for g in grant_rows if g.subject_type == SUBJECT_GROUP]
    # Stable sort: the rows of one group keep their rule order.
    for g in sorted(group_grants, key=lambda r: order.get(r.subject_id, 0)):
        bucket = group_allow if g.action == "allow" else group_deny
        ids = bucket.setdefault(g.resource_type, [])
        if g.resource_id not in ids:
            ids.append(g.resource_id)
    for g in grant_rows:
        if g.subject_type != SUBJECT_USER:
            continue
        # One state per resource (enforced by the store); a stray duplicate
        # resolves to deny, the safer reading.
        rules = personal.setdefault(g.resource_type, {})
        if rules.get(g.resource_id) != "deny":
            rules[g.resource_id] = g.action
    effective = combine_rules(group_allow, group_deny, personal)
    # A plugin is usable when all its parts are, whichever rules allowed them.
    effective["plugin"] = usable_plugins(effective, catalog)
    return Principal(
        **user_fields,
        tenant_id=user_tenant,
        exists=True,
        profile_grants=effective.pop("profile", ()),
        groups=tuple(g[1] for g in group_rows),
        allowed=effective,
        denied={rt: tuple(ids) for rt, ids in group_deny.items()},
        personal=personal,
    )


async def load_principal(
    user_row_id: Optional[str], tenant_id: Optional[str] = None
) -> Principal:
    """Principal for a ``users.id`` (cached). ``None`` -> anonymous principal.

    Callers holding only an identifier should use ``load_principal_for``.
    """
    tenant = _tenant(tenant_id)
    if not user_row_id:
        return Principal(user_row_id=None, tenant_id=tenant)
    ttl = _cache_ttl()
    key = (_engine_key(), tenant, user_row_id)
    now = time.monotonic()
    if ttl > 0:
        hit = _CACHE.get(key)
        if hit is not None and hit[0] > now:
            return hit[1]
    principal = await _load_from_db(user_row_id, tenant)
    if ttl > 0:
        _CACHE[key] = (now + ttl, principal)
    return principal


async def load_principal_for(
    user_id: Optional[str], tenant_id: Optional[str] = None
) -> Principal:
    """Principal from an identifier *or* a row id (chat, cron, channels)."""
    row_id = await resolve_user_row_id(user_id, tenant_id)
    return await load_principal(row_id, tenant_id)
