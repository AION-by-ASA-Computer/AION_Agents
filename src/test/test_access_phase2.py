"""Rules on skills, MCP servers and native tools (group allow / deny).

Covers:
- the policy helpers (``filter_allowed``: allowed by a group, deny wins,
  nothing by default, exact ids only);
- rule validation in the admin API (catalogue check, ``unknown_resources``,
  types that cannot have rules) and ``/admin/access/catalog``;
- the product rule: skill/MCP rules never restrict a profile the user may use,
  and the MCP servers of usable profiles stay configurable in Integrations;
- enforcement in ``/v1/integrations`` (list, activation, credentials) and the
  ``/v1/me/access`` view.

Reuses the isolated-DB fixture helpers of ``test_access_groups.py``.
"""

from __future__ import annotations

import pytest
from fastapi import HTTPException

from src.access import store
from src.access.policy import can, filter_allowed, resolve_profile_for
from src.access.principal import load_principal
from test_access_groups import ANNA, BRUNO, _admin, _group, _setup

# data_agent uses session_sandbox, skills_hub, query_memory (config/profiles).
PROFILE = "data_agent"
PROFILE_MCP = {"session_sandbox", "skills_hub", "query_memory"}


def _chat(row_id: str, ident: str):
    """Chat-token identity of a plain user."""
    from src.api.auth_login import ChatAuthIdentity

    return ChatAuthIdentity(
        user_row_id=row_id, identifier=ident, via="chat_token", roles=[]
    )


async def _add_mcp_configs(slugs):
    """Integration rows enabled for users (what ``/v1/integrations`` lists)."""
    from src.data.engine import get_async_session_maker
    from src.data.models import McpServerConfig

    async with get_async_session_maker()() as session:
        for slug in slugs:
            session.add(
                McpServerConfig(
                    id=f"cfg-{slug}",
                    server_slug=slug,
                    display_name=slug,
                    is_enabled_for_users=True,
                )
            )
        await session.commit()


# --- policy ------------------------------------------------------------------


@pytest.mark.anyio
async def test_skill_rules_allow_and_deny(monkeypatch, tmp_path):
    """Nothing by default; allowed by any group; denied by any group wins."""
    await _setup(monkeypatch, tmp_path)
    names = ["sql_select", "sql_join", "web_search", "pdf_tools"]

    assert filter_allowed(await load_principal(ANNA), "skill", names) == []

    await _group(
        "analysts", [ANNA, BRUNO], allow=["sql_select", "sql_join"], rt="skill"
    )
    await _group("docs", [ANNA], allow=["pdf_tools"], rt="skill")
    await _group("interns", [BRUNO], deny=["sql_join"], rt="skill")

    anna = await load_principal(ANNA)
    assert filter_allowed(anna, "skill", names) == [
        "sql_select",
        "sql_join",
        "pdf_tools",
    ]
    assert can(anna, "use", "skill", "sql_join")
    assert not can(anna, "use", "skill", "web_search")
    assert not can(anna, "use", "mcp_server", "charts")
    bruno = await load_principal(BRUNO)
    assert filter_allowed(bruno, "skill", names) == ["sql_select"]


@pytest.mark.anyio
async def test_skill_and_mcp_rules_never_restrict_usable_profiles(
    monkeypatch, tmp_path
):
    """Product rule: a profile the user may use works even when no skill, MCP
    server or native tool is allowed to them."""
    await _setup(monkeypatch, tmp_path)
    await _group("data", [ANNA], allow=[PROFILE])
    anna = await load_principal(ANNA)
    assert resolve_profile_for(anna, PROFILE) == PROFILE
    assert not can(anna, "use", "mcp_server", "query_memory")

    from src.access.mcp_filter import configurable_mcp_servers

    # The profile's servers stay configurable although no MCP server is allowed.
    assert await configurable_mcp_servers(anna) == PROFILE_MCP


# --- admin API -----------------------------------------------------------------


@pytest.mark.anyio
async def test_admin_rules_validate_against_catalogue(monkeypatch, tmp_path):
    """Known ids are accepted; patterns, ``*`` and unknown ids are a 422."""
    await _setup(monkeypatch, tmp_path)
    from src.access.catalog import resource_ids
    from src.api import admin_groups as api

    auth = _admin()
    g = await api.create_group(api.GroupCreate(slug="ops", name="Ops"), auth=auth)
    skill = resource_ids("skill")[0]
    native = resource_ids("native_tool_group")[0]
    ok = {
        "skill": api.RuleIn(allow=[skill]),
        "mcp_server": api.RuleIn(allow=["charts"], deny=["geocoding"]),
        "native_tool_group": api.RuleIn(deny=[native]),
    }
    res = await api.set_group_rules(g["id"], api.RulesUpdate(rules=ok), auth=auth)
    assert res["rules"]["mcp_server"] == {"allow": ["charts"], "deny": ["geocoding"]}
    assert res["rules"]["native_tool_group"] == {"allow": [], "deny": [native]}

    for bad, code in (
        ({"skill": api.RuleIn(allow=["no_such_skill"])}, "unknown_resources"),
        ({"skill": api.RuleIn(allow=["*"])}, "unknown_resources"),
        ({"skill": api.RuleIn(allow=["sql_*"])}, "unknown_resources"),
        ({"mcp_server": api.RuleIn(deny=["nope"])}, "unknown_resources"),
        ({"billing": api.RuleIn(allow=["x"])}, "resource_type_not_editable"),
    ):
        with pytest.raises(HTTPException) as exc:
            await api.set_group_rules(g["id"], api.RulesUpdate(rules=bad), auth=auth)
        assert exc.value.status_code == 422
        assert exc.value.detail["code"] == code

    # The member sees the result in the effective-access view.
    await api.set_group_members(g["id"], api.MembersUpdate(user_ids=[ANNA]), auth=auth)
    eff = (await api.get_effective_access(ANNA))["access"]
    assert eff["mcp_server"]["allowed"] == ["charts"]
    assert eff["profile"] == {"allowed": [], "items": []}


@pytest.mark.anyio
async def test_admin_access_catalog_lists_every_editable_type(monkeypatch, tmp_path):
    """``/admin/access/catalog`` feeds the rule editors of the admin-ui."""
    await _setup(monkeypatch, tmp_path)
    from src.api import admin_groups as api

    types = (await api.get_access_catalog())["types"]
    assert set(types) == set(store.EDITABLE_RESOURCE_TYPES)
    assert any(x["id"] == PROFILE for x in types["profile"])
    assert any(x["id"] == "charts" for x in types["mcp_server"])
    assert all({"id", "name", "description"} <= set(x) for x in types["skill"])
    # Phase 6: fine-grained admin permissions and chat-ui features, in the
    # order of the "Autorizzazioni" tab.
    from src.access.admin_areas import AREAS
    from src.access.policy import CHAT_FEATURES

    assert [x["id"] for x in types["admin_section"]] == list(AREAS)
    assert [x["id"] for x in types["chat_feature"]] == list(CHAT_FEATURES)
    assert set(CHAT_FEATURES) == {
        "private_profiles",
        "schedules",
        "whatsapp",
        "telegram",
        "projects",
        "api_keys",
    }


# --- user endpoints --------------------------------------------------------------


@pytest.mark.anyio
async def test_integrations_follow_mcp_rules(monkeypatch, tmp_path):
    """List, activation and credentials honour the allowed MCP servers plus
    the servers of usable profiles; switching off is always possible."""
    await _setup(monkeypatch, tmp_path)
    await _add_mcp_configs(["charts", "geocoding", "stt", "query_memory"])
    g = await _group("data", [ANNA], allow=[PROFILE])
    await store.set_rules(g.id, {"mcp_server": {"allow": ["geocoding"]}})
    from src.api.v1 import mcp_integrations as api

    api.clear_integrations_cache()
    anna, bruno = _chat(ANNA, "anna"), _chat(BRUNO, "bruno")

    listed = {
        i["server_slug"]
        for i in (await api.list_available_integrations(anna))["integrations"]
    }
    assert listed == {"geocoding", "query_memory"}
    # Bruno has no group rule at all: nothing to set up.
    listed_b = {
        i["server_slug"]
        for i in (await api.list_available_integrations(bruno))["integrations"]
    }
    assert listed_b == set()

    with pytest.raises(HTTPException) as exc:
        await api.patch_integration_preference(
            "charts", api.PreferenceBody(is_active=True), auth=anna
        )
    assert exc.value.status_code == 403
    assert exc.value.detail["code"] == "mcp_server_not_allowed"
    # Switching off is always possible, allowed servers can be switched on.
    await api.patch_integration_preference(
        "charts", api.PreferenceBody(is_active=False), auth=anna
    )
    await api.patch_integration_preference(
        "geocoding", api.PreferenceBody(is_active=True), auth=anna
    )

    monkeypatch.setenv("AION_MCP_USER_CREDENTIALS", "1")
    with pytest.raises(HTTPException) as exc:
        await api.save_credentials(
            api.CredentialSetBody(server_slug="stt", credentials={"K": "v"}),
            auth=anna,
        )
    assert exc.value.status_code == 403

    # A rule change shows up at once (the scope is part of the cache key).
    await store.set_rules(g.id, {"mcp_server": {"allow": ["geocoding", "stt"]}})
    listed = {
        i["server_slug"]
        for i in (await api.list_available_integrations(anna))["integrations"]
    }
    assert listed == {"geocoding", "stt", "query_memory"}


@pytest.mark.anyio
async def test_me_access_view(monkeypatch, tmp_path):
    """``/v1/me/access`` lists the usable ids for the client."""
    await _setup(monkeypatch, tmp_path)
    g = await _group("sre", [ANNA], allow=[PROFILE])
    await store.set_rules(g.id, {"mcp_server": {"allow": ["charts"]}})
    from src.api.v1.me_access import get_my_access

    mine = await get_my_access(_chat(ANNA, "anna"))
    assert mine["groups"] == ["sre"]
    acc = mine["access"]
    assert acc["profile"] == {"limited": True, "allowed": [PROFILE]}
    assert acc["mcp_server"]["allowed"] == ["charts"]
    assert set(acc["mcp_server"]["configurable"]) == PROFILE_MCP | {"charts"}
    assert acc["skill"] == {"limited": True, "allowed": []}


def test_skill_catalogue_hides_distiller_drafts(monkeypatch):
    """Draft skills (written by the skill distiller, not yet promoted) never
    appear in the rule editors or private-profile pickers: same list as the
    admin-ui Skills page (``status=verified``)."""
    from src.access.catalog import resource_ids
    from src.skill_registry import skill_registry

    metas = {
        "real_skill": {"status": "verified", "description": "kept"},
        "promoted_skill": {"status": "verified", "source": "generated"},
        "draft_skill": {"status": "draft", "source": "generated"},
    }
    monkeypatch.setattr(skill_registry, "reload_if_stale", lambda **_: None)
    monkeypatch.setattr(skill_registry, "get_all_names", lambda: list(metas))
    monkeypatch.setattr(skill_registry, "get_meta", lambda n: metas.get(n))
    assert sorted(resource_ids("skill")) == ["promoted_skill", "real_skill"]
