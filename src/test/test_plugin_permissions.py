"""Rules on whole plugins next to the older rules on skills and MCP servers.

Covers: a rule on a plugin opens or closes all its parts; the rules written
before plugins existed keep working untouched and can be mixed with the new
ones; deny wins between groups and a personal rule wins over groups, whichever
kind of rule each side uses; warnings compare the two kinds; the older admin
permissions ``skills`` and ``mcp`` keep their half of the Plugins page.
"""

from __future__ import annotations

import pytest

from src.access import store
from src.access.admin_areas import route_requirement
from src.access.plugin_rules import apply_plugin_rules
from src.access.principal import load_principal
from src.plugins import catalog
from src.plugins.catalog import Plugin
from test_access_groups import ANNA, BRUNO, _admin, _group, _setup

KIT = Plugin("kit", "installed", "Kit", skills=("s1", "s2"), mcp_servers=("m1",))
SOLO = Plugin("solo", "server", "Solo", mcp_servers=("m2",))


@pytest.fixture(autouse=True)
def _catalog(monkeypatch):
    """Two plugins: one with two skills and a server, one with a server only."""
    monkeypatch.setattr(catalog, "plugin_catalog", lambda: [KIT, SOLO])


async def _usable(user: str):
    p = await load_principal(user)
    return tuple(set(p.allowed_ids(t)) for t in ("plugin", "skill", "mcp_server"))


@pytest.mark.anyio
async def test_plugin_rule_covers_every_part(monkeypatch, tmp_path):
    """Allowing a plugin allows its skills and servers, and nothing else."""
    await _setup(monkeypatch, tmp_path)
    await _group("g", [ANNA], allow=["kit"], rt="plugin")
    assert await _usable(ANNA) == ({"kit"}, {"s1", "s2"}, {"m1"})
    assert await _usable(BRUNO) == (set(), set(), set())


@pytest.mark.anyio
async def test_older_rules_keep_working(monkeypatch, tmp_path):
    """Rules on single items decide as before; the plugin counts as usable only
    when all its parts are."""
    await _setup(monkeypatch, tmp_path)
    g = await _group("g", [ANNA], allow=["s1", "loose"], rt="skill")
    await store.set_rules(g.id, {"mcp_server": {"allow": ["m1", "m2"], "deny": []}})
    assert await _usable(ANNA) == ({"solo"}, {"s1", "loose"}, {"m1", "m2"})


@pytest.mark.anyio
async def test_plugin_rule_wins_over_older_rules_of_the_same_group(
    monkeypatch, tmp_path
):
    """Once the admin decides on the plugin, the group's older rules on its
    parts no longer count; those on other items do."""
    await _setup(monkeypatch, tmp_path)
    g = await _group("g", [ANNA], allow=["s1", "loose"], rt="skill")
    await store.set_rules(g.id, {"plugin": {"allow": [], "deny": ["kit"]}})
    assert await _usable(ANNA) == (set(), {"loose"}, set())


@pytest.mark.anyio
async def test_deny_wins_between_groups_across_the_two_kinds(monkeypatch, tmp_path):
    """An older deny on one part holds against another group's plugin allow, and
    the admin is warned about the contrast."""
    await _setup(monkeypatch, tmp_path)
    await _group("new", [ANNA], allow=["kit"], rt="plugin")
    await _group("old", [ANNA], deny=["s1"], rt="skill")
    assert await _usable(ANNA) == (set(), {"s2"}, {"m1"})
    found = await store.rule_conflicts()
    assert [(c["resource_type"], c["resource_id"]) for c in found] == [
        ("plugin", "kit")
    ]


@pytest.mark.anyio
async def test_personal_rule_wins_across_the_two_kinds(monkeypatch, tmp_path):
    """A personal plugin rule beats the groups' older rules and the reverse."""
    await _setup(monkeypatch, tmp_path)
    await _group("old", [ANNA], deny=["m1"], rt="mcp_server")
    await store.set_user_rules(ANNA, {"plugin": {"allow": ["kit"], "deny": []}})
    assert (await _usable(ANNA))[0] == {"kit"}
    assert [o["resource_id"] for o in await store.personal_overrides()] == ["kit"]

    await _group("new", [BRUNO], allow=["kit"], rt="plugin")
    await store.set_user_rules(BRUNO, {"skill": {"allow": [], "deny": ["s2"]}})
    assert await _usable(BRUNO) == (set(), {"s1"}, {"m1"})


@pytest.mark.anyio
async def test_unreadable_catalogue_never_opens_a_denied_part(monkeypatch, tmp_path):
    """Without the catalogue a plugin deny cannot be applied: the user gets no
    skill and no server instead of the older allows."""
    await _setup(monkeypatch, tmp_path)
    g = await _group("g", [ANNA], allow=["s1"], rt="skill")
    await store.set_rules(g.id, {"plugin": {"allow": [], "deny": ["kit"]}})

    def _broken():
        raise OSError("disk")

    monkeypatch.setattr(catalog, "plugin_catalog", _broken)
    assert (await _usable(ANNA))[1] == set()


@pytest.mark.anyio
async def test_effective_access_reports_the_combined_outcome(monkeypatch, tmp_path):
    """The Accessi dialog shows the final state, also for an older allow that a
    plugin deny of the same group switched off."""
    from src.api.admin_groups import get_effective_access

    await _setup(monkeypatch, tmp_path)
    g = await _group("g", [ANNA], allow=["s1"], rt="skill")
    await store.set_rules(g.id, {"plugin": {"allow": [], "deny": ["kit"]}})
    access = (await get_effective_access(ANNA))["access"]
    assert [i["state"] for i in access["skill"]["items"]] == ["denied"]
    assert [i["state"] for i in access["plugin"]["items"]] == ["denied"]


@pytest.mark.anyio
async def test_building_blocks_offer_the_usable_parts(monkeypatch, tmp_path):
    """The private agent editor gets whole plugins, or only the parts an older
    rule allows; plugins with nothing usable are left out."""
    from src.api.v1 import me_profiles
    from test_access_phase2 import _chat

    await _setup(monkeypatch, tmp_path)
    await _group("g", [ANNA], allow=["s1"], rt="skill")
    items = {
        "skill": [{"id": "s1"}, {"id": "s2"}],
        "mcp_server": [{"id": "m1"}, {"id": "m2"}],
        "plugin": [KIT.to_dict(), SOLO.to_dict()],
    }
    monkeypatch.setattr(me_profiles, "resource_catalog", lambda rt: items.get(rt, []))
    out = await me_profiles.get_building_blocks(_chat(ANNA, "anna"))
    assert [(p["id"], p["skills"], p["mcp_servers"]) for p in out["plugins"]] == [
        ("kit", ["s1"], [])
    ]


def test_apply_plugin_rules_ignores_unknown_plugins():
    """A rule on a plugin that no longer exists changes nothing."""
    rules = {("plugin", "gone"): "allow", ("skill", "s1"): "allow"}
    assert apply_plugin_rules(rules, [KIT]) == {("skill", "s1"): "allow"}


def test_admin_permissions_of_the_plugin_routes():
    """``plugins`` opens both halves; the older permissions keep theirs; adding
    and removing plugins is for super-admins only."""
    r = route_requirement
    assert set(r("GET", "/admin/plugins/x").areas) == {"plugins", "skills", "mcp"}
    assert set(r("PUT", "/admin/plugins/x/config").areas) == {"plugins", "mcp"}
    assert r("PUT", "/admin/plugins/x/agents/a").areas == ("profiles",)
    assert set(r("POST", "/admin/skills").areas) == {"plugins", "skills"}
    assert set(r("PUT", "/admin/mcp/x").areas) == {"plugins", "mcp"}
    for method, path in (
        ("DELETE", "/admin/plugins/x"),
        ("GET", "/admin/plugin-market"),
        ("POST", "/admin/plugin-market/stage"),
        ("POST", "/admin/plugin-market/stage/x/install"),
    ):
        assert r(method, path).kind == "superadmin", path


@pytest.mark.anyio
async def test_plugin_rules_are_validated(monkeypatch, tmp_path):
    """The admin API accepts rules on plugins and refuses unknown ids."""
    from fastapi import HTTPException

    from src.api.admin_groups import _validate_rules, RuleIn

    await _setup(monkeypatch, tmp_path)
    _admin()
    assert await _validate_rules({"plugin": RuleIn(allow=["kit"], deny=[])})
    with pytest.raises(HTTPException):
        await _validate_rules({"plugin": RuleIn(allow=["nope"], deny=[])})


@pytest.mark.anyio
async def test_effective_access_explains_older_group_rules(monkeypatch, tmp_path):
    """The user dialog shows, per plugin, what the groups decide also when their
    rules are on single items: some parts allowed, a part denied."""
    await _setup(monkeypatch, tmp_path)
    from src.api.admin_groups import get_effective_access

    async def kit():
        access = (await get_effective_access(ANNA))["access"]["plugin"]["items"]
        return next(i for i in access if i["id"] == "kit")

    await _group("sales", [ANNA], allow=["s1"], rt="skill")
    row = await kit()
    assert row["groups_state"] == "partial"
    assert row["state"] == "denied"  # not usable as a whole
    assert row["allowed_by"] == ["Sales"]
    await _group("interns", [ANNA], deny=["m1"], rt="mcp_server")
    row = await kit()
    assert (row["groups_state"], row["denied_by"]) == ("denied", ["Interns"])
    # A personal rule on the plugin reverses them, and is reported as such.
    await store.set_user_rules(ANNA, {"plugin": {"allow": ["kit"], "deny": []}})
    row = await kit()
    assert (row["state"], row["overrides"]) == ("allowed", True)
