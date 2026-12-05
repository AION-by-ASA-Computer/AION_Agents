"""Group-only allow / deny permissions (``src/access/store.py``).

Covers the permission model (by default nothing, allow from any group,
deny always wins, super-admins unrestricted and never in a group), the
membership invariants (every normal user has a group, the system group
"Nuovi utenti" cannot be deleted), the default-profile fallback, principal
cache invalidation, the ``/admin/groups`` + ``/admin/users/{id}/...``
endpoints, user creation / promotion / demotion and the Alembic data step.
"""

from __future__ import annotations

import importlib
import json

import pytest
from fastapi import HTTPException

from src.access import store
from src.access.policy import ProfileAccessDenied, resolve_profile_for
from src.access.principal import load_principal

ADMIN = "row-admin"
ANNA = "row-anna"
BRUNO = "row-bruno"
P1, P2, P3 = "coding_workspace", "infra_sre", "data_agent"


async def _setup(monkeypatch, tmp_path):
    """Isolated SQLite DB with a super-admin and two plain users, no groups."""
    monkeypatch.setenv("AION_DB_URL", f"sqlite+aiosqlite:///{tmp_path}/t.db")
    monkeypatch.setenv("AION_UNIFIED_DB", "1")
    monkeypatch.setenv("AION_DEFAULT_TENANT_ID", "default")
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
            (ANNA, "anna", []),
            (BRUNO, "bruno", []),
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
    return get_async_session_maker()


def _admin():
    from src.api.auth_login import ChatAuthIdentity

    return ChatAuthIdentity(
        user_row_id=ADMIN, identifier="boss", via="chat_token", roles=["admin"]
    )


async def _group(slug: str, members=(), allow=None, deny=None, rt="profile"):
    """Group with members and one rule on ``rt``."""
    g = await store.create_group(slug=slug, name=slug.title())
    if members:
        await store.set_members(g.id, list(members))
    if allow or deny:
        await store.set_rules(g.id, {rt: {"allow": allow or [], "deny": deny or []}})
    return g


# --- permission model ----------------------------------------------------------


@pytest.mark.anyio
async def test_by_default_a_user_can_do_nothing(monkeypatch, tmp_path):
    """No group / no allow -> nothing usable; super-admins are unrestricted."""
    await _setup(monkeypatch, tmp_path)
    anna = await load_principal(ANNA)
    assert anna.profile_grants == () and anna.allowed_ids("skill") == ()
    with pytest.raises(ProfileAccessDenied):
        resolve_profile_for(anna, P1)
    boss = await load_principal(ADMIN)
    assert boss.allowed_ids("profile") is None and boss.allowed_ids("skill") is None


@pytest.mark.anyio
async def test_allow_from_any_group_and_deny_always_wins(monkeypatch, tmp_path):
    """Allowed by one group -> usable; denied by any group -> never usable."""
    await _setup(monkeypatch, tmp_path)
    await _group("sales", [ANNA, BRUNO], allow=[P1, P2])
    await _group("interns", [BRUNO], deny=[P1])
    await _group("ops", [ANNA], allow=[P3], rt="skill")

    anna = await load_principal(ANNA)
    assert anna.profile_grants == (P1, P2)
    assert anna.allowed_ids("skill") == (P3,)
    bruno = await load_principal(BRUNO)
    assert bruno.profile_grants == (P2,)
    assert bruno.denied["profile"] == (P1,)
    # Allow and deny inside the same group: stored as deny only.
    g = await _group("mixed", [ANNA])
    await store.set_rules(g.id, {"profile": {"allow": [P2], "deny": [P2]}})
    assert await store.get_rules(g.id) == {"profile": {"allow": [], "deny": [P2]}}
    assert (await load_principal(ANNA)).profile_grants == (P1,)


@pytest.mark.anyio
async def test_default_profile_falls_back_to_first_allowed(monkeypatch, tmp_path):
    """Asking for ``aion_std`` without access -> first allowed profile, in
    group membership order; nothing allowed -> denied."""
    await _setup(monkeypatch, tmp_path)
    await _group("first", [ANNA], allow=[P2])
    await _group("second", [ANNA], allow=[P1])
    assert resolve_profile_for(await load_principal(ANNA), "aion_std") == P2
    with pytest.raises(ProfileAccessDenied):
        resolve_profile_for(await load_principal(BRUNO), "aion_std")


@pytest.mark.anyio
async def test_membership_invariants(monkeypatch, tmp_path):
    """Every normal user keeps a group; super-admins never join one; the
    system group cannot be deleted or get another slug."""
    await _setup(monkeypatch, tmp_path)
    g = await _group("sales", [ANNA])
    with pytest.raises(store.SuperadminNotAllowed):
        await store.set_members(g.id, [ANNA, ADMIN])
    with pytest.raises(store.SuperadminNotAllowed):
        await store.set_user_groups(ADMIN, [g.id])
    with pytest.raises(store.GroupRequired):
        await store.set_user_groups(ANNA, [])
    with pytest.raises(store.GroupRequired) as exc:
        await store.set_members(g.id, [])
    assert exc.value.user_ids == [ANNA]
    with pytest.raises(store.GroupRequired):
        await store.delete_group(g.id)

    default_id = await store.ensure_default_group()
    await store.set_user_groups(ANNA, [g.id, default_id])
    await store.set_members(g.id, [])  # Anna still has "Nuovi utenti"
    await store.delete_group(g.id)
    with pytest.raises(store.SystemGroupProtected):
        await store.delete_group(default_id)
    with pytest.raises(store.SystemGroupProtected):
        await store.update_group(default_id, slug="other")
    listed = {x.slug: x for x in await store.list_groups()}
    assert listed[store.DEFAULT_GROUP_SLUG].is_system


@pytest.mark.anyio
async def test_writes_invalidate_member_principals(monkeypatch, tmp_path):
    """Rule and membership writes apply at once (cached principals dropped)."""
    await _setup(monkeypatch, tmp_path)
    g = await _group("sales", [ANNA], allow=[P1])
    assert (await load_principal(ANNA)).profile_grants == (P1,)
    await store.set_rules(g.id, {"profile": {"allow": [P2]}})
    assert (await load_principal(ANNA)).profile_grants == (P2,)
    await store.set_rules(g.id, {"profile": None})
    assert (await load_principal(ANNA)).profile_grants == ()


# --- admin API -------------------------------------------------------------------


@pytest.mark.anyio
async def test_admin_api_rules_validation_and_effective_access(monkeypatch, tmp_path):
    """Rules are validated against the catalogue; effective access says which
    group allows or denies each resource."""
    await _setup(monkeypatch, tmp_path)
    from src.api import admin_groups as api

    auth = _admin()
    g = await api.create_group(api.GroupCreate(slug="sales", name="Sales"), auth=auth)
    i = await api.create_group(
        api.GroupCreate(slug="interns", name="Interns"), auth=auth
    )
    await api.set_group_members(g["id"], api.MembersUpdate(user_ids=[ANNA]), auth=auth)
    await api.set_group_members(i["id"], api.MembersUpdate(user_ids=[ANNA]), auth=auth)

    for bad in (
        {"profile": api.RuleIn(allow=["no_such_profile"])},
        {"admin_section": api.RuleIn(allow=["profiles:write"])},
        {"capability": api.RuleIn(allow=["x"])},
    ):
        with pytest.raises(HTTPException) as exc:
            await api.set_group_rules(g["id"], api.RulesUpdate(rules=bad), auth=auth)
        assert exc.value.status_code == 422

    await api.set_group_rules(
        g["id"],
        api.RulesUpdate(
            rules={
                "profile": api.RuleIn(allow=[P1, P2]),
                "admin_section": api.RuleIn(allow=["profiles"]),
            }
        ),
        auth=auth,
    )
    await api.set_group_rules(
        i["id"], api.RulesUpdate(rules={"profile": api.RuleIn(deny=[P1])}), auth=auth
    )
    eff = await api.get_effective_access(ANNA)
    items = {x["id"]: x for x in eff["access"]["profile"]["items"]}
    assert items[P1] == {
        "id": P1,
        "allowed_by": ["Sales"],
        "denied_by": ["Interns"],
        "state": "denied",
    }
    assert items[P2]["state"] == "allowed"
    assert eff["access"]["profile"]["allowed"] == [P2]
    assert eff["access"]["admin_section"]["allowed"] == ["profiles"]
    assert (await api.get_effective_access(ADMIN))["superadmin"] is True

    # Membership errors become 409 with the affected users.
    with pytest.raises(HTTPException) as exc:
        await api.set_group_members(
            g["id"], api.MembersUpdate(user_ids=[ADMIN]), auth=auth
        )
    assert exc.value.detail["code"] == "superadmin_no_groups"
    with pytest.raises(HTTPException) as exc:
        await api.set_user_groups(ANNA, api.UserGroupsUpdate(group_ids=[]), auth=auth)
    assert exc.value.detail["code"] == "group_required"
    default = next(x for x in (await api.list_groups())["items"] if x["is_system"])
    with pytest.raises(HTTPException) as exc:
        await api.delete_group(default["id"], auth=auth)
    assert exc.value.detail["code"] == "system_group"


@pytest.mark.anyio
async def test_user_creation_promotion_and_demotion(monkeypatch, tmp_path):
    """A new normal user needs a group; super-admins get none; a promotion
    drops the groups and a demotion puts the user in "Nuovi utenti"."""
    await _setup(monkeypatch, tmp_path)
    from src.api.admin import UserCreate, UserUpdate, create_user, update_user

    g = await _group("sales")
    with pytest.raises(HTTPException) as exc:
        await create_user(
            UserCreate(identifier="mario", email="m@x.io"), request=None, auth=_admin()
        )
    assert exc.value.detail == {"code": "group_required"}
    res = await create_user(
        UserCreate(identifier="mario", email="m@x.io", group_ids=[g.id]),
        request=None,
        auth=_admin(),
    )
    assert [x.id for x in await store.list_user_groups(res["id"])] == [g.id]
    root = await create_user(
        UserCreate(identifier="root2", email="r@x.io", roles=["admin"]),
        request=None,
        auth=_admin(),
    )
    assert await store.list_user_groups(root["id"]) == []

    await update_user(res["id"], UserUpdate(roles=["admin"]), auth=_admin())
    assert await store.list_user_groups(res["id"]) == []
    await update_user(res["id"], UserUpdate(roles=[]), auth=_admin())
    assert [x.slug for x in await store.list_user_groups(res["id"])] == [
        store.DEFAULT_GROUP_SLUG
    ]


@pytest.mark.anyio
async def test_delete_user_access_cleans_memberships(monkeypatch, tmp_path):
    """Deleting a user drops their memberships."""
    await _setup(monkeypatch, tmp_path)
    g = await _group("sales", [ANNA, BRUNO])
    await store.delete_user_access(ANNA)
    assert await store.list_member_ids(g.id) == [BRUNO]


# --- Alembic data step -------------------------------------------------------


@pytest.mark.anyio
async def test_migration_resets_rules_and_assigns_default_group(monkeypatch, tmp_path):
    """m1j2p3h041 deletes the old rules, creates "Nuovi utenti", removes
    super-admins from groups and gives every other user a group."""
    sm = await _setup(monkeypatch, tmp_path)
    from alembic.operations import Operations
    from alembic.runtime.migration import MigrationContext
    from sqlalchemy import create_engine, func, select

    from src.data.models import AccessGrant, UserGroupMember, UserProfileAccess

    g = await _group("sales", [ANNA], allow=[P1])
    async with sm() as session:
        # Old-model leftovers: personal rule, legacy allow-list, admin member.
        session.add(
            AccessGrant(
                tenant_id="default",
                subject_type="user",
                subject_id=BRUNO,
                resource_type="profile",
                resource_id=P1,
                action="use",
            )
        )
        session.add(
            UserProfileAccess(user_id=BRUNO, tenant_id="default", profile_slug=P2)
        )
        session.add(UserGroupMember(group_id=g.id, user_id=ADMIN, tenant_id="default"))
        await session.commit()

    mod = importlib.import_module(
        "migrations.versions.m1j2p3h041_group_allow_deny_rules"
    )
    sync_engine = create_engine(f"sqlite:///{tmp_path}/t.db")
    try:
        for _ in range(2):  # idempotent
            with sync_engine.begin() as conn:
                with Operations.context(MigrationContext.configure(conn)):
                    mod.upgrade()
    finally:
        sync_engine.dispose()

    async with sm() as session:
        assert (await session.execute(select(func.count(AccessGrant.id)))).scalar() == 0
        assert (
            await session.execute(select(func.count(UserProfileAccess.id)))
        ).scalar() == 0
    assert [x.slug for x in await store.list_user_groups(ANNA)] == ["sales"]
    assert [x.slug for x in await store.list_user_groups(BRUNO)] == [
        store.DEFAULT_GROUP_SLUG
    ]
    assert await store.list_user_groups(ADMIN) == []
    assert (await load_principal(BRUNO)).profile_grants == ()


@pytest.mark.anyio
async def test_principal_without_group_tables_gets_nothing(monkeypatch, tmp_path):
    """A database not migrated yet (no group tables) must not break requests:
    the user simply gets nothing."""
    sm = await _setup(monkeypatch, tmp_path)
    from sqlalchemy import text

    async with sm() as session:
        for table in ("access_grants", "user_group_members", "user_groups"):
            await session.execute(text(f"DROP TABLE {table}"))
        await session.commit()
    p = await load_principal(ANNA)
    assert p.profile_grants == () and p.groups == ()


@pytest.mark.anyio
async def test_group_slug_is_derived_from_the_name(monkeypatch, tmp_path):
    """The admin-ui never sends a slug: it is derived from the name (accents
    folded) and made unique with a numeric suffix."""
    await _setup(monkeypatch, tmp_path)
    from src.api import admin_groups as api

    auth = _admin()
    first = await api.create_group(api.GroupCreate(name="Vendite Nord è"), auth=auth)
    second = await api.create_group(api.GroupCreate(name="Vendite Nord è"), auth=auth)
    assert first["slug"] == "vendite-nord-e"
    assert second["slug"] == "vendite-nord-e-2"
    odd = await api.create_group(api.GroupCreate(name="!!!"), auth=auth)
    assert odd["slug"] == "group"


@pytest.mark.anyio
async def test_rule_conflicts_list_items_and_affected_users(monkeypatch, tmp_path):
    """An item allowed by one group and denied by another group of the same
    user is reported with the groups involved and the affected users; groups
    without shared members are not a conflict."""
    await _setup(monkeypatch, tmp_path)
    await _group("sales", [ANNA, BRUNO], allow=[P1, P2])
    await _group("interns", [BRUNO], deny=[P1])
    await _group("audit", [], deny=[P2])  # no member in common: no conflict

    items = await store.rule_conflicts()
    assert items == [
        {
            "resource_type": "profile",
            "resource_id": P1,
            "allowed_by": ["Sales"],
            "denied_by": ["Interns"],
            "users": [{"id": BRUNO, "identifier": "bruno", "display_name": None}],
        }
    ]
    from src.api import admin_groups as api

    assert (await api.get_rule_conflicts())["items"] == items


@pytest.mark.anyio
async def test_members_can_edit_flag_controls_own_group_edits(monkeypatch, tmp_path):
    """A member with the access area cannot edit their own group unless the
    group has ``members_can_edit``; they still cannot add themself anywhere."""
    await _setup(monkeypatch, tmp_path)
    monkeypatch.setenv("AION_ADMIN_PASSWORD_AUTH", "1")
    from src.api import admin_groups as api
    from src.api.auth_login import ChatAuthIdentity

    anna = ChatAuthIdentity(
        user_row_id=ANNA, identifier="anna", via="chat_token", roles=[]
    )
    own = await _group("team", [ANNA, BRUNO], allow=["access"], rt="admin_section")
    rules = api.RulesUpdate(rules={"profile": api.RuleIn(allow=[P1])})
    with pytest.raises(HTTPException) as exc:
        await api.set_group_rules(own.id, rules, auth=anna)
    assert exc.value.detail["reason"] == "own_group"

    await api.update_group(
        own.id, api.GroupUpdate(members_can_edit=True), auth=_admin()
    )
    assert (await api.get_group(own.id))["members_can_edit"] is True
    await api.set_group_rules(own.id, rules, auth=anna)
    other = await _group("other", [BRUNO])  # Bruno keeps a group when removed below
    await api.set_group_members(own.id, api.MembersUpdate(user_ids=[ANNA]), auth=anna)
    with pytest.raises(HTTPException) as exc:
        await api.set_group_members(
            other.id, api.MembersUpdate(user_ids=[BRUNO, ANNA]), auth=anna
        )
    assert exc.value.detail["reason"] == "own_group"
