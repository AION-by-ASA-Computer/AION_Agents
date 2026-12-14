"""Personal (per-user) allow / deny rules on top of the group rules.

Covers the two-level model of ``src/access/principal.py`` (``combine_rules``):

- truth table: a personal rule always decides, in both directions; without
  one the groups decide and deny wins between groups;
- users without groups, the default-profile fallback (personal allows first);
- the store guards (super-admins / service accounts refused), clean-up on
  promotion and deletion, the rule-conflict list ignoring users whose
  personal rule decides, and the "personal exceptions" list;
- the admin API ``GET/PUT /admin/users/{id}/rules``: validation, the
  anti-escalation guards (``groups`` permission, never oneself, never a
  super-admin), the ``user.rules.update`` audit and ``effective-access``;
- the ``api_keys`` chat feature and the ``z4w5c6u054`` data migration.

Reuses the isolated SQLite setup of ``test_access_groups.py``.
See ``docs/security/groups-and-permissions.md``.
"""

from __future__ import annotations

import importlib
import json

import pytest
from fastapi import HTTPException

from src.access import store
from src.access.policy import ProfileAccessDenied, can_use_feature, resolve_profile_for
from src.access.principal import combine_rules, load_principal
from src.test.test_access_groups import (
    ADMIN,
    ANNA,
    BRUNO,
    P1,
    P2,
    P3,
    _admin,
    _group,
    _setup,
)


def _ctx(row_id: str, ident: str):
    """Chat-token identity of a non-super-admin caller."""
    from src.api.auth_login import ChatAuthIdentity

    return ChatAuthIdentity(
        user_row_id=row_id, identifier=ident, via="chat_token", roles=[]
    )


# --- truth table (pure) ------------------------------------------------------------


@pytest.mark.parametrize(
    "group_allow, group_deny, personal, usable",
    [
        # No personal rule: the groups decide, deny wins between groups.
        (set(), set(), None, False),
        ({"x"}, set(), None, True),
        (set(), {"x"}, None, False),
        ({"x"}, {"x"}, None, False),
        # A personal allow wins over any group outcome.
        (set(), set(), "allow", True),
        (set(), {"x"}, "allow", True),
        ({"x"}, {"x"}, "allow", True),
        # A personal deny wins over any group outcome.
        ({"x"}, set(), "deny", False),
        (set(), set(), "deny", False),
    ],
)
def test_combine_rules_truth_table(group_allow, group_deny, personal, usable):
    """Every combination of group outcome and personal rule for one item."""
    allowed = combine_rules(
        {"t": ["x"] if group_allow else []},
        {"t": list(group_deny)},
        {"t": {"x": personal}} if personal else {},
    ).get("t", ())
    assert ("x" in allowed) is usable


def test_combine_rules_lists_personal_allows_first():
    """Personal allows come first (they lead the default-profile fallback)."""
    out = combine_rules({"t": ["a", "b"]}, {}, {"t": {"c": "allow", "a": "deny"}})
    assert out["t"] == ("c", "b")


# --- store + principal ---------------------------------------------------------------


@pytest.mark.anyio
async def test_personal_rules_win_over_groups(monkeypatch, tmp_path):
    """A personal allow re-opens an item a group denies, a personal deny closes
    an item a group allows; removing the rule restores the group outcome."""
    await _setup(monkeypatch, tmp_path)
    await _group("sales", [ANNA], allow=[P1, P2])
    await _group("interns", [ANNA], deny=[P3])
    await store.set_user_rules(ANNA, {"profile": {"allow": [P3], "deny": [P1]}})

    anna = await load_principal(ANNA)
    assert set(anna.profile_grants) == {P2, P3}
    assert anna.personal["profile"] == {P3: "allow", P1: "deny"}
    assert await store.get_user_rules(ANNA) == {
        "profile": {"allow": [P3], "deny": [P1]}
    }

    await store.set_user_rules(ANNA, {"profile": None})
    assert (await load_principal(ANNA)).profile_grants == (P1, P2)


@pytest.mark.anyio
async def test_user_without_groups_uses_personal_rules_only(monkeypatch, tmp_path):
    """No group at all: the personal allows are everything the user gets, and
    they lead the default-profile fallback."""
    await _setup(monkeypatch, tmp_path)
    await _group("sales", [BRUNO], allow=[P1])
    await store.set_user_rules(
        ANNA, {"profile": {"allow": [P2]}, "skill": {"allow": [P3]}}
    )
    anna = await load_principal(ANNA)
    assert anna.groups == () and anna.profile_grants == (P2,)
    assert anna.allowed_ids("skill") == (P3,)
    assert resolve_profile_for(anna, "aion_std") == P2
    with pytest.raises(ProfileAccessDenied):
        resolve_profile_for(anna, P1)

    # With a group too, the personal allow is still the fallback.
    await store.set_user_groups(ANNA, [(await store.list_groups())[0].id])
    assert resolve_profile_for(await load_principal(ANNA), "aion_std") == P2


@pytest.mark.anyio
async def test_store_refuses_rules_for_superadmins_and_service_accounts(
    monkeypatch, tmp_path
):
    """Rules never apply to super-admins and service accounts."""
    sm = await _setup(monkeypatch, tmp_path)
    from src.data.models import User

    async with sm() as session:
        session.add(
            User(
                id="row-svc",
                tenant_id="default",
                identifier="svc-bot",
                account_type="service",
                roles_json="[]",
            )
        )
        await session.commit()
    with pytest.raises(store.SuperadminNotAllowed):
        await store.set_user_rules(ADMIN, {"profile": {"allow": [P1]}})
    with pytest.raises(store.ServiceAccountNotAllowed):
        await store.set_user_rules("row-svc", {"profile": {"allow": [P1]}})
    g = await _group("bots")
    with pytest.raises(store.ServiceAccountNotAllowed):
        await store.set_members(g.id, ["row-svc"])


@pytest.mark.anyio
async def test_clear_on_promotion_and_deletion(monkeypatch, tmp_path):
    """Promotion and deletion drop groups and personal rules; the counts and
    the principal follow at once."""
    await _setup(monkeypatch, tmp_path)
    await _group("sales", [ANNA, BRUNO], allow=[P1])
    await store.set_user_rules(ANNA, {"profile": {"allow": [P2]}})
    await store.set_user_rules(
        BRUNO, {"profile": {"deny": [P1]}, "skill": {"allow": [P3]}}
    )
    assert await store.personal_rule_counts() == {ANNA: 1, BRUNO: 2}

    await store.clear_user_access(ANNA)
    assert await store.list_user_groups(ANNA) == []
    assert await store.get_user_rules(ANNA) == {}
    await store.delete_user_access(BRUNO)
    assert await store.personal_rule_counts() == {}
    assert (await load_principal(BRUNO)).profile_grants == ()


@pytest.mark.anyio
async def test_conflicts_skip_personal_decisions_and_overrides_are_listed(
    monkeypatch, tmp_path
):
    """A group conflict is not reported for a user whose personal rule decides
    the item; a personal rule that reverses the groups is an "exception",
    one that agrees with them is not."""
    await _setup(monkeypatch, tmp_path)
    await _group("sales", [ANNA, BRUNO], allow=[P1, P2])
    await _group("interns", [ANNA, BRUNO], deny=[P1])
    await store.set_user_rules(ANNA, {"profile": {"allow": [P1, P2]}})

    conflicts = await store.rule_conflicts()
    assert [c["resource_id"] for c in conflicts] == [P1]
    assert [u["id"] for u in conflicts[0]["users"]] == [BRUNO]

    overrides = await store.personal_overrides()
    assert overrides == [
        {
            "user": {"id": ANNA, "identifier": "anna", "display_name": None},
            "resource_type": "profile",
            "resource_id": P1,
            "personal": "allow",
            "groups_state": "denied",
            "allowed_by": ["Sales"],
            "denied_by": ["Interns"],
        }
    ]


# --- admin API ------------------------------------------------------------------------


@pytest.mark.anyio
async def test_api_rules_effective_access_and_audit(monkeypatch, tmp_path):
    """``PUT /admin/users/{id}/rules`` validates ids, writes, audits the change
    with the overrides; ``effective-access`` shows source and override."""
    sm = await _setup(monkeypatch, tmp_path)
    from sqlalchemy import select

    from src.api import admin_groups as api
    from src.data.models import AuditLog

    auth = _admin()
    await _group("interns", [ANNA], deny=[P1])
    with pytest.raises(HTTPException) as exc:
        await api.set_user_rules(
            ANNA,
            api.RulesUpdate(rules={"profile": api.RuleIn(allow=["nope"])}),
            auth=auth,
        )
    assert exc.value.status_code == 422

    res = await api.set_user_rules(
        ANNA, api.RulesUpdate(rules={"profile": api.RuleIn(allow=[P1, P2])}), auth=auth
    )
    assert res["rules"] == {"profile": {"allow": [P1, P2], "deny": []}}
    assert (await api.get_user_rules(ANNA))["rules"] == res["rules"]

    eff = await api.get_effective_access(ANNA)
    items = {x["id"]: x for x in eff["access"]["profile"]["items"]}
    assert items[P1]["source"] == "personal" and items[P1]["overrides"] is True
    assert items[P1]["groups_state"] == "denied" and items[P1]["state"] == "allowed"
    assert items[P2]["overrides"] is False and items[P2]["groups_state"] == "none"
    assert set(eff["access"]["profile"]["allowed"]) == {P1, P2}

    async with sm() as session:
        rows = (
            (
                await session.execute(
                    select(AuditLog).where(AuditLog.operation == "user.rules.update")
                )
            )
            .scalars()
            .all()
        )
    assert len(rows) == 1 and rows[0].resource_id == ANNA
    payload = json.loads(rows[0].payload)
    assert payload["changes"] and payload["overrides"]
    assert (await api.get_personal_overrides())["items"][0]["resource_id"] == P1

    with pytest.raises(HTTPException) as exc:
        await api.set_user_rules(
            ADMIN, api.RulesUpdate(rules={"profile": None}), auth=auth
        )
    assert exc.value.status_code in (403, 409)


@pytest.mark.anyio
async def test_api_rules_anti_escalation(monkeypatch, tmp_path):
    """Personal rules need the ``groups`` permission and are never set on
    oneself or on a super-admin."""
    await _setup(monkeypatch, tmp_path)
    monkeypatch.setenv("AION_ADMIN_PASSWORD_AUTH", "1")
    from src.access.principal import clear_principal_cache
    from src.api import admin_groups as api

    staff = await _group("staff", [ANNA], allow=["accounts"], rt="admin_section")
    anna = _ctx(ANNA, "anna")
    body = api.RulesUpdate(rules={"profile": api.RuleIn(allow=[P1])})
    with pytest.raises(HTTPException) as exc:
        await api.set_user_rules(BRUNO, body, auth=anna)
    assert exc.value.detail["reason"] == "groups_permission_required"

    await store.set_rules(
        staff.id, {"admin_section": {"allow": ["accounts", "groups"]}}
    )
    clear_principal_cache()
    await api.set_user_rules(BRUNO, body, auth=anna)
    assert (await load_principal(BRUNO)).profile_grants == (P1,)
    for target, reason in ((ANNA, "self"), (ADMIN, "superadmin_target")):
        with pytest.raises(HTTPException) as exc:
            await api.set_user_rules(target, body, auth=anna)
        assert exc.value.detail["reason"] == reason


# --- api_keys feature + migration -------------------------------------------------------


@pytest.mark.anyio
async def test_api_keys_is_a_chat_feature(monkeypatch, tmp_path):
    """Nobody may create API keys by default; a group or personal allow grants
    it, a personal deny takes it away again."""
    await _setup(monkeypatch, tmp_path)
    assert not can_use_feature(await load_principal(ANNA), "api_keys")
    await _group("devs", [ANNA], allow=["api_keys"], rt="chat_feature")
    assert can_use_feature(await load_principal(ANNA), "api_keys")
    await store.set_user_rules(ANNA, {"chat_feature": {"deny": ["api_keys"]}})
    assert not can_use_feature(await load_principal(ANNA), "api_keys")
    assert can_use_feature(await load_principal(ADMIN), "api_keys")


@pytest.mark.anyio
async def test_migration_personal_rules_step(monkeypatch, tmp_path):
    """z4w5c6u054 marks "new-users" as default group, moves the API key flag
    into personal rules and takes service accounts out of groups and the
    ``admin:areas`` scope out of their keys."""
    sm = await _setup(monkeypatch, tmp_path)
    from alembic.operations import Operations
    from alembic.runtime.migration import MigrationContext
    from sqlalchemy import create_engine, text

    from src.data.models import ApiKey, User

    new_users = await store.create_group(slug="new-users", name="Nuovi utenti")
    async with sm() as session:
        session.add(
            User(
                id="row-svc",
                tenant_id="default",
                identifier="svc-bot",
                account_type="service",
                roles_json="[]",
            )
        )
        await session.commit()
        session.add(
            ApiKey(
                id="k1",
                tenant_id="default",
                user_id="row-svc",
                name="k",
                prefix="abcdefgh",
                hash="h",
                scopes_json=json.dumps(["chat", "admin:areas"]),
            )
        )
        await session.commit()
        await session.execute(
            text("UPDATE users SET can_create_api_keys = 1 WHERE id IN (:a, :s, :b)"),
            {"a": ANNA, "s": "row-svc", "b": ADMIN},
        )
        await session.execute(
            text(
                "INSERT INTO user_group_members (group_id, user_id, tenant_id) VALUES (:g, :u, 'default')"
            ),
            {"g": new_users.id, "u": "row-svc"},
        )
        await session.execute(text("UPDATE user_groups SET is_default = 0"))
        await session.commit()

    mod = importlib.import_module(
        "migrations.versions.z4w5c6u054_personal_access_rules"
    )
    sync_engine = create_engine(f"sqlite:///{tmp_path}/t.db")
    try:
        with sync_engine.begin() as conn:
            with Operations.context(MigrationContext.configure(conn)):
                mod.upgrade()  # the column exists already (bootstrap): data step only
    finally:
        sync_engine.dispose()

    store_default = await store.default_group_id()
    assert store_default == new_users.id
    assert await store.get_user_rules(ANNA) == {
        "chat_feature": {"allow": ["api_keys"], "deny": []}
    }
    assert await store.get_user_rules(ADMIN) == {}
    assert await store.list_member_ids(new_users.id) == []
    async with sm() as session:
        scopes = (
            await session.execute(text("SELECT scopes FROM api_keys WHERE id = 'k1'"))
        ).scalar()
    assert json.loads(scopes) == ["chat"]
