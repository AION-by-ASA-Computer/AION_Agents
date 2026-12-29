"""Access decision point (``src.access.policy`` / ``principal``).

Covers: profile decisions and the default-profile fallback, super-admins and
anonymous identities being unrestricted while real users get only what their
groups allow, roles read from the DB instead of the login token, principal
cache invalidation, the generic ``can`` / ``require_permission`` checks and
the per-user MCP server filter applied at agent build (resident + deferred).
"""

from __future__ import annotations

import copy
import json
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from src.access.policy import (
    ProfileAccessDenied,
    can,
    effective_permissions,
    filter_profiles,
    resolve_profile_for,
)
from src.access.principal import (
    Principal,
    invalidate_principal,
    load_principal,
    load_principal_for,
)

ADMIN = "row-admin"
RESTRICTED = "row-restricted"
FREE = "row-free"


async def _setup(monkeypatch, tmp_path):
    """Isolated SQLite DB with a super-admin, a user whose group allows two
    profiles and a user in no group (who can use nothing)."""
    monkeypatch.setenv("AION_DB_URL", f"sqlite+aiosqlite:///{tmp_path}/t.db")
    monkeypatch.setenv("AION_UNIFIED_DB", "1")
    from src.data import engine as engine_mod
    from src.data.bootstrap import ensure_bootstrap_schema
    from src.data.engine import get_async_session_maker, init_engine
    from src.data.models import User

    monkeypatch.setattr(engine_mod, "_engine", None)
    monkeypatch.setattr(engine_mod, "_session_factory", None)
    await ensure_bootstrap_schema(init_engine())
    async with get_async_session_maker()() as session:
        for uid, ident, roles in (
            (ADMIN, "boss", ["admin"]),
            (RESTRICTED, "Mario_Rossi", []),
            (FREE, "free", []),
        ):
            session.add(
                User(
                    id=uid,
                    tenant_id="default",
                    identifier=ident,
                    roles_json=json.dumps(roles),
                )
            )
        await session.commit()
    from src.access import store

    g = await store.create_group(slug="sre", name="SRE")
    await store.set_members(g.id, [RESTRICTED])
    await store.set_rules(
        g.id, {"profile": {"allow": ["coding_workspace", "orchestrator"]}}
    )
    return get_async_session_maker()


# --- pure policy (no DB) -----------------------------------------------------


def test_unrestricted_principal_keeps_requested_profile():
    """Identities without a users row (anonymous / single-user mode) are not
    restricted: the requested name is returned unchanged."""
    p = Principal(user_row_id="u", exists=False)
    assert resolve_profile_for(p, "orchestrator") == "orchestrator"
    profiles = [{"slug": "a"}, {"slug": "b"}]
    assert filter_profiles(p, profiles) == profiles


def test_restricted_principal_fallback_and_denial():
    """Default profile falls back to the first grant; others are denied."""
    p = Principal(user_row_id="u", exists=True, profile_grants=("coding_workspace",))
    nothing = Principal(user_row_id="n", exists=True)
    with pytest.raises(ProfileAccessDenied):
        resolve_profile_for(nothing, "aion_std")
    assert resolve_profile_for(p, "coding_workspace") == "coding_workspace"
    assert resolve_profile_for(p, "aion_std") == "coding_workspace"
    with pytest.raises(ProfileAccessDenied) as exc:
        resolve_profile_for(p, "orchestrator")
    assert exc.value.allowed == ["coding_workspace"]
    assert filter_profiles(
        p, [{"slug": "orchestrator"}, {"slug": "coding_workspace"}]
    ) == [{"slug": "coding_workspace"}]


def test_can_admin_section_and_unknown_resource():
    """Admin permissions: the super-admin holds them all, a user without an
    allowed permission none, an allowed one is full access; skills and chat
    features follow the groups too; unknown types and the Phase-5 area names
    are denied."""
    admin = Principal(user_row_id="a", roles=("admin",), exists=True)
    user = Principal(user_row_id="u", exists=True)
    assert can(admin, "write", "admin_section", "profiles")
    assert not can(user, "read", "admin_section", "profiles")
    member = Principal(
        user_row_id="r",
        exists=True,
        allowed={
            "admin_section": ("profiles", "agents"),
            "chat_feature": ("telegram",),
        },
    )
    assert can(member, "read", "admin_section", "profiles")
    assert can(member, "write", "admin_section", "profiles")
    assert not can(member, "read", "admin_section", "accounts")
    assert not can(member, "read", "admin_section", "agents")  # old area id
    assert not can(user, "use", "skill", "anything")
    assert can(admin, "use", "skill", "anything")
    assert not can(admin, "use", "typo_resource", "x")


def test_chat_features():
    """chat-ui functions: nothing by default, allowed by a group rule,
    everything for super-admins and identities without a ``users`` row."""
    from src.access.policy import CHAT_FEATURES, can_use_feature, chat_features

    user = Principal(user_row_id="u", exists=True)
    assert chat_features(user) == []
    member = Principal(
        user_row_id="m",
        exists=True,
        allowed={"chat_feature": ("telegram", "schedules")},
    )
    # Order follows CHAT_FEATURES, not the rule order.
    assert chat_features(member) == ["schedules", "telegram"]
    assert can_use_feature(member, "telegram")
    assert not can_use_feature(member, "whatsapp")
    admin = Principal(user_row_id="a", roles=("admin",), exists=True)
    assert chat_features(admin) == list(CHAT_FEATURES)
    assert chat_features(Principal(user_row_id=None)) == list(CHAT_FEATURES)


def test_superadmin_is_never_restricted():
    """Super-admins are outside the group rules: every profile is usable."""
    p = Principal(user_row_id="a", roles=("admin",), exists=True, profile_grants=("x",))
    assert can(p, "use", "profile", "orchestrator")


def test_effective_permissions_shape():
    """``/auth/me`` permission strings for restricted users and admins."""
    p = Principal(user_row_id="u", exists=True, profile_grants=("a", "b"))
    perms = effective_permissions(p)
    assert "profile:a:use" in perms and "profile:*:use" not in perms
    assert not any(x.startswith("admin_section") for x in perms)
    admin = effective_permissions(
        Principal(user_row_id="x", roles=("admin",), exists=True)
    )
    assert "admin_section:profiles:write" in admin and "profile:*:use" in admin
    assert "admin_section:observability:read" in admin
    assert "chat_feature:*:use" in admin


# --- DB-backed principal -----------------------------------------------------


@pytest.mark.anyio
async def test_principal_loads_grants_roles_and_identifier(monkeypatch, tmp_path):
    """Grants keep rule order (fallback stability); identifier lookup works;
    a user in no group can use nothing."""
    await _setup(monkeypatch, tmp_path)
    p = await load_principal(RESTRICTED)
    assert p.exists and p.profile_grants == ("coding_workspace", "orchestrator")
    assert (await load_principal(ADMIN)).is_superadmin
    assert (await load_principal_for("mario_rossi")).user_row_id == RESTRICTED
    assert (await load_principal(FREE)).profile_grants == ()
    missing = await load_principal("ghost")
    assert not missing.exists and missing.profile_grants is None


@pytest.mark.anyio
async def test_principal_cache_and_invalidation(monkeypatch, tmp_path):
    """Writes are invisible until ``invalidate_principal`` (or the TTL)."""
    monkeypatch.setenv("AION_ACCESS_CACHE_TTL_SEC", "300")
    sm = await _setup(monkeypatch, tmp_path)
    from src.data.models import User

    assert not (await load_principal(FREE)).is_superadmin
    async with sm() as session:
        (await session.get(User, FREE)).roles_json = '["admin"]'
        await session.commit()
    assert not (await load_principal(FREE)).is_superadmin  # cached
    invalidate_principal(FREE)
    assert (await load_principal(FREE)).is_superadmin


@pytest.mark.anyio
async def test_chat_token_roles_come_from_db(monkeypatch, tmp_path):
    """A demoted admin loses admin access without re-login; a missing user
    row keeps the token roles (legacy behaviour)."""
    sm = await _setup(monkeypatch, tmp_path)
    from src.api.auth_login import _current_roles
    from src.data.models import User

    assert await _current_roles(FREE, ["admin"]) == []
    assert await _current_roles(ADMIN, []) == ["admin"]
    assert await _current_roles("ghost", ["admin"]) == ["admin"]

    async with sm() as session:
        (await session.get(User, ADMIN)).roles_json = "[]"
        await session.commit()
    invalidate_principal(ADMIN)
    assert await _current_roles(ADMIN, ["admin"]) == []


@pytest.mark.anyio
async def test_require_permission_ignores_owner_roles_for_api_keys(
    monkeypatch, tmp_path
):
    """An API key of an admin carries no roles: admin sections stay closed."""
    await _setup(monkeypatch, tmp_path)
    monkeypatch.setenv("AION_ADMIN_PASSWORD_AUTH", "1")
    from src.api.auth_login import (
        ChatAuthIdentity,
        require_admin_role,
        require_permission,
    )

    key_ctx = ChatAuthIdentity(user_row_id=ADMIN, via="api_key", roles=[])
    with pytest.raises(HTTPException) as exc:
        await require_admin_role(key_ctx)
    assert exc.value.status_code == 403

    admin_ctx = ChatAuthIdentity(user_row_id=ADMIN, via="chat_token", roles=["admin"])
    assert await require_admin_role(admin_ctx) is admin_ctx

    dep = require_permission("profile", "use", "orchestrator")
    user_ctx = ChatAuthIdentity(user_row_id=RESTRICTED, via="chat_token")
    assert await dep(user_ctx) is user_ctx
    with pytest.raises(HTTPException) as exc:
        await require_permission("profile", "use", "aion_tutor")(user_ctx)
    assert exc.value.detail["code"] == "permission_denied"


# --- per-user MCP filter -----------------------------------------------------


@pytest.mark.anyio
async def test_mcp_filter_drops_servers_disabled_by_user(monkeypatch, tmp_path):
    """Disabled + ``user_may_disable`` -> removed (also from deferred groups);
    ``user_may_disable=False`` -> kept; the shared profile is never mutated."""
    sm = await _setup(monkeypatch, tmp_path)
    from src.access.mcp_filter import effective_profile_for_user
    from src.data.models import McpServerConfig, UserMcpPreference

    async with sm() as session:
        for slug, may_disable in (("grafana", True), ("prometheus", False)):
            session.add(
                McpServerConfig(
                    id=f"cfg-{slug}",
                    server_slug=slug,
                    display_name=slug,
                    user_may_disable=may_disable,
                )
            )
            session.add(
                UserMcpPreference(
                    id=f"pref-{slug}",
                    user_id="free",
                    tenant_id="default",
                    server_slug=slug,
                    is_active=False,
                )
            )
        await session.commit()

    profile = SimpleNamespace(
        slug="p", mcp_servers=["grafana", "prometheus", "skills_hub"]
    )
    original = copy.deepcopy(profile.mcp_servers)
    eff = await effective_profile_for_user(profile, "free", "default")
    assert eff.mcp_servers == ["prometheus", "skills_hub"]
    assert profile.mcp_servers == original

    from src.runtime.tool_exposure import activatable_groups

    assert "grafana" not in activatable_groups(eff)
    # Another user without preferences gets the very same object back.
    assert await effective_profile_for_user(profile, "boss", "default") is profile
