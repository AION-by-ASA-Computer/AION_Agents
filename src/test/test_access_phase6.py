"""Phase 6 of the access-control plan: granular admin permissions and chat-ui
features (``PLAN_access_control.md`` §6).

Covers:
- ``chat_feature`` gates: private profiles, own scheduled jobs (API and the
  agent's cron tools), with ``403 feature_not_allowed`` / a refusal message;
- scoping of the ``profiles`` / ``skills`` admin permissions
  (``src/access/manage.py``): only allowed or self-created items are
  manageable, creating records the creator, deleting forgets it, and the
  profile editor refuses items the delegated user may not use;
- group assignment needs the ``groups`` permission: without it a new account
  joins "Nuovi utenti", choosing groups is refused.

Reuses the isolated-DB helpers of ``test_access_groups.py``.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from fastapi import HTTPException

from src.access import store
from test_access_groups import ANNA, BRUNO, _admin, _group, _setup


def _ctx(row_id: str, ident: str):
    """Chat-token identity as built by ``require_chat_auth``."""
    from src.api.auth_login import ChatAuthIdentity

    return ChatAuthIdentity(
        user_row_id=row_id, identifier=ident, via="chat_token", roles=[]
    )


# --- chat features -------------------------------------------------------------------


@pytest.mark.anyio
async def test_chat_features_are_denied_by_default(monkeypatch, tmp_path):
    """Without a group allowing them, the chat-ui functions are refused; a
    group rule turns them on one by one."""
    await _setup(monkeypatch, tmp_path)
    from src.access.principal import clear_principal_cache
    from src.api.chat_features import ensure_chat_feature
    from src.runtime import cron_tools

    anna = _ctx(ANNA, "anna")
    for feature in ("schedules", "whatsapp", "telegram", "private_profiles"):
        with pytest.raises(HTTPException) as exc:
            await ensure_chat_feature(anna, feature)
        assert exc.value.status_code == 403
        assert exc.value.detail["code"] == "feature_not_allowed"
        assert exc.value.detail["feature"] == feature
    assert not await cron_tools._schedules_allowed(ANNA)

    await _group("chatters", [ANNA], allow=["schedules"], rt="chat_feature")
    clear_principal_cache()
    await ensure_chat_feature(anna, "schedules")
    assert await cron_tools._schedules_allowed(ANNA)
    with pytest.raises(HTTPException):
        await ensure_chat_feature(anna, "telegram")


@pytest.mark.anyio
async def test_private_profiles_need_the_chat_feature(monkeypatch, tmp_path):
    """``can_create`` follows the ``private_profiles`` chat feature; the
    create endpoint answers 403 without it."""
    await _setup(monkeypatch, tmp_path)
    from src.access import private_profiles as pp
    from src.access.principal import clear_principal_cache, load_principal
    from src.api.v1 import me_profiles as api

    assert not pp.can_create(await load_principal(ANNA))
    with pytest.raises(HTTPException) as exc:
        await api.create_my_profile(
            api.ProfileBody(name="Mio", instructions="x"), auth=_ctx(ANNA, "anna")
        )
    assert exc.value.status_code == 403
    assert exc.value.detail["code"] == "private_profiles_not_allowed"

    await _group("creators", [ANNA], allow=["private_profiles"], rt="chat_feature")
    clear_principal_cache()
    assert pp.can_create(await load_principal(ANNA))


# --- scoped profiles / skills ----------------------------------------------------------


@pytest.fixture
def profiles_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Isolated profile directory with two profiles, ``alpha`` and ``beta``."""
    import src.agent_profile as ap
    import src.api.admin as admin
    import src.runtime.profile_sync_state as pss

    pdir = tmp_path / "profiles"
    pdir.mkdir()
    for slug in ("alpha", "beta"):
        (pdir / f"{slug}.yaml").write_text(
            yaml.dump(
                {
                    "name": slug.title(),
                    "description": "",
                    "instructions": "x",
                    "skills": [],
                    "mcp_servers": [],
                }
            ),
            encoding="utf-8",
        )
    monkeypatch.setattr(ap, "migrate_profiles_to_write_dir", lambda: None)
    mgr = ap.ProfileManager(str(pdir))
    monkeypatch.setattr(admin, "profile_manager", mgr)
    monkeypatch.setattr(pss, "record_profile_after_admin_save", lambda _p: None)
    return mgr


@pytest.mark.anyio
async def test_profiles_permission_manages_only_allowed_or_created(
    monkeypatch, tmp_path, profiles_dir
):
    """A delegated ``profiles`` user sees every profile flagged
    ``manageable`` only for the allowed / self-created ones, cannot open or
    change the others, keeps managing what they create and loses the
    creator row when the profile is deleted."""
    await _setup(monkeypatch, tmp_path)
    monkeypatch.setenv("AION_ADMIN_PASSWORD_AUTH", "1")
    import src.api.admin as admin
    from src.access import manage

    await _group("editors", [ANNA], allow=["profiles"], rt="admin_section")
    await _group("users-alpha", [ANNA], allow=["alpha"], rt="profile")
    anna = _ctx(ANNA, "anna")

    listing = {p["slug"]: p["manageable"] for p in await admin.list_profiles(auth=anna)}
    assert listing == {"alpha": True, "beta": False}
    assert (await admin.get_profile("alpha", auth=anna))["slug"] == "alpha"
    with pytest.raises(HTTPException) as exc:
        await admin.get_profile("beta", auth=anna)
    assert exc.value.detail["code"] == "resource_not_manageable"
    with pytest.raises(HTTPException):
        await admin.delete_profile("beta", auth=anna)

    # A new profile is recorded as created by Anna and stays manageable.
    await admin.save_profile(
        admin.ProfileUpdate(
            slug="gamma",
            name="Gamma",
            description="",
            instructions="x",
            skills=[],
            mcp_servers=[],
        ),
        auth=anna,
    )
    assert "gamma" in await manage.manageable_ids(anna, manage.RT_PROFILE)
    await admin.delete_profile("gamma", auth=anna)
    assert "gamma" not in await manage.created_by(ANNA, manage.RT_PROFILE)

    # Super-admins manage everything.
    assert await manage.manageable_ids(_admin(), manage.RT_PROFILE) is None


@pytest.mark.anyio
async def test_profile_editor_refuses_items_the_user_cannot_use(monkeypatch, tmp_path):
    """Anti-escalation: a delegated user may add to a profile only skills /
    MCP servers they may use; items already there are kept."""
    await _setup(monkeypatch, tmp_path)
    monkeypatch.setenv("AION_ADMIN_PASSWORD_AUTH", "1")
    from src.access import manage

    await _group("tools", [ANNA], allow=["grafana"], rt="mcp_server")
    anna = _ctx(ANNA, "anna")

    with pytest.raises(HTTPException) as exc:
        await manage.ensure_profile_items_allowed(
            anna,
            new={"mcp_server": ["grafana", "prometheus"], "skill": []},
            old={"mcp_server": [], "skill": []},
        )
    assert exc.value.detail["code"] == "resource_not_allowed"
    assert exc.value.detail["items"] == {"mcp_server": ["prometheus"]}
    # "prometheus" was already in the profile: keeping it is fine.
    await manage.ensure_profile_items_allowed(
        anna,
        new={"mcp_server": ["grafana", "prometheus"]},
        old={"mcp_server": ["prometheus"]},
    )
    # Super-admins are never limited.
    await manage.ensure_profile_items_allowed(
        _admin(), new={"mcp_server": ["prometheus"]}, old={}
    )


@pytest.mark.anyio
async def test_skills_scope_includes_drafts_and_created(monkeypatch, tmp_path):
    """The ``skills`` scope = allowed skills + self-created + drafts."""
    await _setup(monkeypatch, tmp_path)
    monkeypatch.setenv("AION_ADMIN_PASSWORD_AUTH", "1")
    from src.access import manage
    from src.access.catalog import resource_ids

    allowed = resource_ids("skill")[:1]
    await _group("skillers", [ANNA], allow=allowed, rt="skill")
    monkeypatch.setattr(manage, "_draft_skills", lambda: {"draft_one"})
    anna = _ctx(ANNA, "anna")
    await manage.record_created(anna, manage.RT_SKILL, "mine")
    scope = await manage.manageable_ids(anna, manage.RT_SKILL)
    assert scope == {*allowed, "mine", "draft_one"}
    await manage.rename(manage.RT_SKILL, "mine", "mine2")
    assert "mine2" in await manage.manageable_ids(anna, manage.RT_SKILL)


# --- group assignment ------------------------------------------------------------------


@pytest.mark.anyio
async def test_group_assignment_needs_groups_permission(monkeypatch, tmp_path):
    """With ``accounts`` only, a new user joins the default group and choosing
    groups (or personal rules) is refused (``groups_permission_required``);
    with ``groups`` too the chosen group is used."""
    await _setup(monkeypatch, tmp_path)
    monkeypatch.setenv("AION_ADMIN_PASSWORD_AUTH", "1")
    from src.access.principal import clear_principal_cache
    from src.api.admin import UserCreate, create_user

    target = await _group("sales", [BRUNO])
    default = await store.create_group(
        slug="staff-default", name="Default", is_default=True
    )
    staff = await _group("staff", [ANNA], allow=["accounts"], rt="admin_section")
    anna = _ctx(ANNA, "anna")

    res = await create_user(
        UserCreate(identifier="mario", email="m@x.io"), request=None, auth=anna
    )
    assert [g.id for g in await store.list_user_groups(res["id"])] == [default.id]
    with pytest.raises(HTTPException) as exc:
        await create_user(
            UserCreate(identifier="luigi", email="l@x.io", group_ids=[target.id]),
            request=None,
            auth=anna,
        )
    assert exc.value.detail["reason"] == "groups_permission_required"
    with pytest.raises(HTTPException) as exc:
        await create_user(
            UserCreate(
                identifier="luigi",
                email="l@x.io",
                rules={"chat_feature": {"allow": ["api_keys"]}},
            ),
            request=None,
            auth=anna,
        )
    assert exc.value.detail["reason"] == "groups_permission_required"

    await store.set_rules(
        staff.id, {"admin_section": {"allow": ["accounts", "groups"]}}
    )
    clear_principal_cache()
    res = await create_user(
        UserCreate(identifier="luigi", email="l@x.io", group_ids=[target.id]),
        request=None,
        auth=anna,
    )
    assert [g.id for g in await store.list_user_groups(res["id"])] == [target.id]
