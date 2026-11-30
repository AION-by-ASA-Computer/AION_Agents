"""The calling user as seen by the access layer (``Principal``).

A ``Principal`` bundles everything a permission decision needs: the user row,
its roles **read from the DB** (not from the login token, so promotions and
revocations apply without re-login), its groups and its effective access per
resource type, computed from the rules of its groups (``src.access.store``):
a resource is usable when one group allows it and no group denies it.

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
from typing import Dict, FrozenSet, List, Optional, Tuple

logger = logging.getLogger("aion.access.principal")

# Role that grants everything (super-admin). Kept as a role on ``users.roles``
# so the admin can never lock themself out via rules; super-admins are never
# members of a group and rules do not apply to them.
SUPERADMIN_ROLE = "admin"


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


@dataclass(frozen=True)
class Principal:
    """Effective identity + access data of one user.

    ``unrestricted`` principals (super-admins, identities without a ``users``
    row such as the anonymous / single-user mode) can use everything:
    ``allowed_ids`` returns ``None`` for them. Everybody else gets, per
    resource type, the ordered tuple of usable ids (empty = nothing), i.e.
    the ids allowed by at least one of their groups and denied by none.

    ``profile_grants`` is that tuple for profiles; the order matters (groups in
    membership order, then rule order) because the first slug is the fallback
    for the default profile. ``allowed`` holds the other types and
    ``denied`` the ids explicitly denied by a group (for effective views).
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

    @property
    def is_superadmin(self) -> bool:
        """True for users holding the ``admin`` role (full admin panel)."""
        return SUPERADMIN_ROLE in self.roles

    @property
    def unrestricted(self) -> bool:
        """Rules do not apply: super-admin or no ``users`` row."""
        return self.is_superadmin or not self.exists

    def allowed_ids(self, resource_type: str) -> Optional[Tuple[str, ...]]:
        """Usable ids for a resource type (``None`` = everything)."""
        if self.unrestricted:
            return None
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


async def _load_from_db(user_row_id: str, tenant: str) -> Principal:
    """Read the user row, its groups and the groups' allow / deny rules.

    Super-admins skip the rules entirely (they are never in a group). For the
    others: per resource type, ids allowed by any group minus ids denied by
    any group (deny always wins), in group membership order.
    """
    from sqlalchemy import select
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
        if SUPERADMIN_ROLE in user_fields["roles"]:
            return Principal(**user_fields, tenant_id=user_tenant, exists=True)
        # The group tables exist once the backend has started (create_all +
        # Alembic). On a database not migrated yet there are no groups: the
        # user gets nothing, like any user without groups.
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
            grant_rows = (
                (
                    await session.execute(
                        select(AccessGrant)
                        .where(
                            AccessGrant.tenant_id == user_tenant,
                            AccessGrant.subject_type == "group",
                            AccessGrant.subject_id.in_(group_ids or [""]),
                            AccessGrant.action.in_(("allow", "deny")),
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

    # Allowed ids in group membership order, then rule order; denied apart.
    order = {gid: i for i, gid in enumerate(group_ids)}
    allow: Dict[str, List[str]] = {}
    deny: Dict[str, List[str]] = {}
    for g in sorted(grant_rows, key=lambda r: (order.get(r.subject_id, 0), r.id)):
        bucket = allow if g.action == "allow" else deny
        ids = bucket.setdefault(g.resource_type, [])
        if g.resource_id not in ids:
            ids.append(g.resource_id)
    # Deny always wins: drop every id denied by any group.
    effective = {
        rt: tuple(i for i in ids if i not in deny.get(rt, ()))
        for rt, ids in allow.items()
    }
    return Principal(
        **user_fields,
        tenant_id=user_tenant,
        exists=True,
        profile_grants=effective.pop("profile", ()),
        groups=tuple(g[1] for g in group_rows),
        allowed=effective,
        denied={rt: tuple(ids) for rt, ids in deny.items()},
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
