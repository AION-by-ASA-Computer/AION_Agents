"""Plugins assembled in the admin panel (``src/plugins/compose.py``).

Covers: a plugin made of parts of others, which keep their home; adding skills and
servers inside own, installed and older plugins; ``.mcp.json`` following the servers
without secrets; parts taken out never left without a plugin; agents that follow;
the switch of an agent and the permissions with shared parts; removals that would
break another plugin; editing imported skills.
"""

from __future__ import annotations

import json

import pytest
import yaml
from fastapi import HTTPException

from src.access.admin_areas import route_requirement
from src.access.plugin_rules import apply_plugin_rules
from src.api import admin, admin_plugins
from src.plugins import catalog, compose, install, staging, store
from src.plugins.catalog import Plugin, parts_to_remove
from src.plugins.errors import PluginError
from test_access_groups import _admin
from test_plugins_format import SKILL
from test_plugins_install import SLUG, _install, env  # noqa: F401  (fixture)


@pytest.fixture
async def home(env, monkeypatch, tmp_path):  # noqa: F811
    """The installation of ``env`` with its own empty ``config/plugins`` and two
    skills of the organisation; ``env`` is the file of the only agent."""
    from src.skill_registry import skill_registry

    monkeypatch.setattr(skill_registry, "curated_dir", tmp_path / "config/skills")
    monkeypatch.setattr(skill_registry, "generated_dir", tmp_path / "generated")
    monkeypatch.setattr(skill_registry, "hidden_path", tmp_path / "hidden.json")
    for name in ("prices", "orders"):
        skill_registry.write_skill(name, SKILL.replace("name: hello", f"name: {name}"))
    yield tmp_path / "config/plugins"
    monkeypatch.undo()
    skill_registry.reload()


def _items():
    return {p.id: p for p in catalog.plugin_catalog()}


def _agent(file, **lists):
    file.write_text(
        yaml.safe_dump({"name": "Agent", "skills": [], "mcp_servers": [], **lists})
    )


async def _sales(skills=("prices",), servers=("legacy_srv",)) -> str:
    return await compose.create(
        "Sales", "For sales", list(skills), list(servers), actor="boss"
    )


async def _set(pid, skills=(), servers=(), **text):
    await compose.update(
        pid,
        name=text.get("name"),
        description=text.get("description"),
        skills=list(skills),
        mcp_servers=list(servers),
        actor="boss",
    )


def _mcp(home, folder):
    file = home / folder / ".mcp.json"
    return json.loads(file.read_text())["mcpServers"] if file.exists() else {}


@pytest.mark.anyio
async def test_new_plugin_links_parts_that_stay_where_they_are(home):
    """The same server and skill are in two new plugins and in their own; the
    Claude file lists the server without the values of its environment."""
    assert await _sales() == "own-sales"
    await compose.create("Buying", "", ["orders"], ["legacy_srv"], actor="boss")
    items = _items()
    assert items["own-sales"].skills == ("prices",)
    assert items["own-sales"].mcp_servers == ("legacy_srv",)
    assert items["own-buying"].mcp_servers == ("legacy_srv",)
    assert {"own-prices", "own-orders", "legacy_srv"} <= set(items)
    assert _mcp(home, "sales") == {
        "legacy_srv": {"command": "python", "args": ["old.py"], "env": {"A": "${A}"}}
    }


@pytest.mark.anyio
async def test_unknown_parts_and_empty_names_are_refused(home):
    """Only what is installed can be put in a plugin."""
    for args in (("X", "", ["nope"], []), (" ", "", [], [])):
        with pytest.raises(PluginError) as err:
            await compose.create(*args, actor="boss")
        assert err.value.code == "plugin_invalid"


@pytest.mark.anyio
async def test_empty_plugin_and_its_name(home):
    """A plugin may start empty, be filled later and be renamed: its id stays."""
    pid = await _sales((), ())
    assert _items()[pid].skills == ()
    await _set(pid, ["prices"], name="Sales team", description="New")
    p = _items()[pid]
    assert (p.name, p.description, p.skills) == ("Sales team", "New", ("prices",))


@pytest.mark.anyio
async def test_skill_written_inside_a_plugin(home, env):  # noqa: F811
    """It lives there, in no other plugin, and the agents with the whole plugin get
    it. A name already taken is refused instead of replacing the other skill."""
    pid = await _sales()
    _agent(env, skills=["prices"], mcp_servers=["legacy_srv"])
    new = admin.SkillUpdate(name="quotes", content="# Q", plugin=pid)
    await admin.save_skill(new, _admin())
    p = _items()[pid]
    assert p.home_skills == ("quotes",) and "own-quotes" not in _items()
    assert (home / "sales/skills/quotes/SKILL.md").is_file()
    assert set(yaml.safe_load(env.read_text())["skills"]) == {"prices", "quotes"}
    with pytest.raises(HTTPException) as err:
        await admin.save_skill(
            admin.SkillUpdate(name="orders", content="x", plugin=pid), _admin()
        )
    assert err.value.detail["code"] == "skill_exists"


@pytest.mark.anyio
async def test_older_server_gets_a_skill_and_keeps_its_id(home):
    """Permissions name the plugin by id, so adding to it must not change it."""
    await compose.add_skill("legacy_srv", "guide", SKILL, actor="boss")
    p = _items()["legacy_srv"]
    assert p.mcp_servers == ("legacy_srv",) == p.fixed_mcp_servers
    assert p.kind == "server" and p.skills == ("hello",)  # the name in the text
    # The server the plugin stands for cannot be taken out.
    await _set("legacy_srv", ["hello"], [])
    assert _items()["legacy_srv"].mcp_servers == ("legacy_srv",)


@pytest.mark.anyio
async def test_server_installed_inside_a_plugin(home, env):  # noqa: F811
    """It shows only there, in the Claude file too; the agents follow, and its
    settings can still be read. Taken out, it is a plugin of its own."""
    pid = await _sales()
    _agent(env, skills=["prices"], mcp_servers=["legacy_srv"])
    p = staging.stage_mcp("Crm", '{"url": "https://crm.example.com/mcp"}', pid)
    assert await install.install(p["staging_id"], actor="boss") == "crm"
    slug = "plugin_crm"
    items = _items()
    assert "crm" not in items and items[pid].children == ("crm",)
    assert slug in items[pid].mcp_servers
    assert _mcp(home, "sales")[slug] == {"url": "https://crm.example.com/mcp"}
    assert slug in yaml.safe_load(env.read_text())["mcp_servers"]
    detail = await admin_plugins.get_plugin(pid, _admin())
    assert [c["id"] for c in detail["contents"]] == ["crm"]

    await _set(pid, ["prices"], ["legacy_srv"])
    items = _items()
    assert items["crm"].mcp_servers == (slug,)
    assert slug not in items[pid].mcp_servers and slug not in _mcp(home, "sales")
    assert slug not in yaml.safe_load(env.read_text())["mcp_servers"]


@pytest.mark.anyio
async def test_same_name_never_replaces_the_content_of_another_plugin(home):
    """An import from the main page does not take the place of one inside a plugin."""
    pid = await _sales()
    p = staging.stage_mcp("Crm", '{"url": "https://crm.example.com/mcp"}', pid)
    await install.install(p["staging_id"], actor="boss")
    other = staging.stage_mcp("Crm", '{"url": "https://other.example.com/mcp"}')
    assert other["id"] != "crm" and not other["update"]
    again = staging.stage_mcp("Crm", '{"url": "https://crm.example.com/v2"}', pid)
    assert again["id"] == "crm" and again["update"]


@pytest.mark.anyio
async def test_parts_taken_out_get_a_plugin(home):
    """A skill and a server that lived in a plugin are never left without one."""
    pid = await _sales((), ())
    await compose.add_skill(
        pid, "quotes", SKILL.replace("name: hello", "name: quotes"), actor="boss"
    )
    await compose.add_server(pid, "legacy_srv", actor="boss")
    code = home / "sales/servers"  # not the code of this server: it stays
    code.mkdir()
    assert "legacy_srv" not in _items()
    await _set(pid)
    items = _items()
    assert items[pid].skills == () == items[pid].mcp_servers
    assert items["own-quotes"].skills == ("quotes",)
    assert items["legacy_srv"].mcp_servers == ("legacy_srv",)
    assert code.is_dir() and _mcp(home, "sales") == {}


@pytest.mark.anyio
async def test_code_of_a_server_follows_it(home):
    """The copy in the backups moves with the server taken out."""
    from src.mcp_manager import mcp_manager

    mcp_manager._registry_local["crm"] = {
        "command": "python",
        "args": ["crm/server.py"],
    }
    mcp_manager.save_registry()
    pid = await _sales((), ())
    await compose.add_server(pid, "crm", actor="boss")
    code = home / "sales/servers/crm/server.py"
    code.parent.mkdir(parents=True)
    code.write_text("own")
    await _set(pid)
    assert not code.exists()
    assert (home / "crm/servers/crm/server.py").read_text() == "own"
    assert _items()["crm"].kind == "server"


@pytest.mark.anyio
async def test_installed_plugin_keeps_what_was_added(home):
    """Its files are not touched, so an update leaves the additions in place."""
    await _install()
    await _set("kit", ["prices"], ["legacy_srv"])
    before = _items()["kit"]
    assert before.fixed_skills == ("kit__hello",) and before.linked_skills == (
        "prices",
    )
    await _install()
    after = _items()["kit"]
    assert after.parts == before.parts and SLUG in after.mcp_servers
    # Gone the installed plugin, what lived in the extension is still in a plugin.
    await compose.add_skill(
        "kit", "quotes", SKILL.replace("name: hello", "name: quotes"), actor="boss"
    )
    store.save("kit", None)
    assert any("quotes" in p.skills for p in _items().values())


@pytest.mark.anyio
async def test_shipped_plugins_do_not_change(home):
    """AION decides their content; their parts can be used elsewhere."""
    items = _items()
    shipped = next(p for p in items.values() if p.kind == "builtin" and p.skills)
    with pytest.raises(PluginError) as err:
        await _set(shipped.id, ["prices"])
    assert err.value.code == "plugin_builtin"
    pid = await _sales(shipped.skills[:1], ())
    assert _items()[pid].skills == shipped.skills[:1]


@pytest.mark.anyio
async def test_removals(home, env):  # noqa: F811
    """Refused while another plugin links a part or an agent uses one; removing the
    assembled plugin leaves the linked parts alone."""
    pid = await _sales()
    boss = _admin()
    for wrong in ("own-prices", "legacy_srv"):
        with pytest.raises(PluginError) as err:
            await compose.remove(wrong, boss, actor="boss")
        assert err.value.code == "plugin_linked" and err.value.extra["plugins"] == [
            "Sales"
        ]
    with pytest.raises(HTTPException):
        await admin.delete_skill("prices", boss)
    with pytest.raises(HTTPException):
        await admin.delete_mcp("legacy_srv", boss)

    await compose.add_skill(
        pid, "quotes", SKILL.replace("name: hello", "name: quotes"), actor="boss"
    )
    _agent(env, skills=["quotes", "prices"], mcp_servers=["legacy_srv"])
    with pytest.raises(PluginError) as err:
        await compose.remove(pid, boss, actor="boss")
    assert err.value.code == "plugin_in_use"
    _agent(env, skills=["prices"], mcp_servers=["legacy_srv"])
    await compose.remove(pid, boss, actor="boss")
    items = _items()
    assert pid not in items and {"own-prices", "legacy_srv"} <= set(items)
    assert not any("quotes" in p.skills for p in items.values())
    assert not (home / "sales").exists()
    _agent(env)
    await compose.remove("legacy_srv", boss, actor="boss")
    assert "legacy_srv" not in _items()


@pytest.mark.anyio
async def test_unlinked_part_stays_with_an_agent_that_needs_it(home, env):  # noqa: F811
    """An agent loses a part taken out of its plugin, unless another plugin it has
    in full contains it; an agent with only some parts is left alone."""
    pid = await _sales(("prices",), ("legacy_srv",))
    _agent(env, skills=["prices"], mcp_servers=["legacy_srv"])
    await _set(pid, ["prices"])
    assert yaml.safe_load(env.read_text())["mcp_servers"] == []

    await _set(pid, ["prices"], ["legacy_srv"])
    await compose.create("Buying", "", ["orders"], ["legacy_srv"], actor="boss")
    _agent(env, skills=["prices", "orders"], mcp_servers=["legacy_srv"])
    await _set(pid, ["prices"])
    assert yaml.safe_load(env.read_text())["mcp_servers"] == ["legacy_srv"]


@pytest.mark.anyio
async def test_imported_skill_can_be_edited(home):
    """The text changes under the same name; a marketplace's stays read-only."""
    await _install()
    boss = _admin()
    edit = admin.SkillUpdate(
        name="kit__hello", content="# New title\nNew", metadata={"description": "D2"}
    )
    await admin.save_skill(edit, boss)
    skill = store.loaded("kit").skills[0]
    assert (skill.name, skill.title, skill.description) == ("hello", "New title", "D2")
    record = store.record("kit")
    store.save("kit", {**record, "origin": {"kind": "market", "marketplace": "m"}})
    with pytest.raises(HTTPException) as err:
        await admin.save_skill(edit, boss)
    assert err.value.status_code == 409


@pytest.mark.anyio
async def test_renamed_skill_stays_linked(home):
    """The link follows the new name."""
    pid = await _sales()
    await admin.rename_skill("prices", admin.SkillRename(new_name="fees"), _admin())
    assert _items()[pid].skills == ("fees",)


SALES = Plugin("sales", "skill", "Sales", skills=("s1",), mcp_servers=("m",))
BUYING = Plugin("buying", "skill", "Buying", skills=("s2",), mcp_servers=("m",))
ONE = Plugin("m", "server", "M", mcp_servers=("m",))


def test_turning_off_a_plugin_with_shared_parts():
    """The shared server stays while the other plugin needs it; a plugin that is
    only that server does not keep it; an explicit switch never does nothing."""
    s1, s2, m = ("skills", "s1"), ("skills", "s2"), ("mcp_servers", "m")
    items = [SALES, BUYING, ONE]
    assert parts_to_remove({s1, s2, m}, SALES, items) == {s1}
    assert parts_to_remove({s1, m}, SALES, items) == {s1, m}
    assert parts_to_remove({s1, m}, ONE, items) == {m}


def test_deny_wins_on_a_shared_part():
    """Whatever the order of the catalog."""
    rules = {("plugin", "sales"): "allow", ("plugin", "buying"): "deny"}
    for items in ([SALES, BUYING], [BUYING, SALES]):
        out = apply_plugin_rules(rules, items)
        assert out["mcp_server", "m"] == "deny" and out["skill", "s1"] == "allow"


def test_only_super_admins_assemble():
    """Creating a plugin or choosing its servers is not delegable."""
    for method, path in (
        ("POST", "/admin/plugins"),
        ("PUT", "/admin/plugins/x/content"),
    ):
        assert route_requirement(method, path).kind == "superadmin"
    assert route_requirement("POST", "/admin/plugins/icons").kind != "superadmin"


def test_extended_server_is_not_converted(tmp_path):
    """At start an older server moves into a plugin, unless something was added to
    it: its id, which the addition names, must not change."""
    from src.plugins import own
    from test_skills_to_plugins import DbUsage, script

    code = tmp_path / "mcp_servers/crm/server.py"
    code.parent.mkdir(parents=True)
    code.write_text("x")
    (tmp_path / "config").mkdir()
    (tmp_path / "config/mcp_registry.yaml").write_text(
        yaml.safe_dump({"crm": {"command": "python", "args": ["crm/server.py"]}})
    )
    own_dir = tmp_path / "config/plugins"
    assert list(script._own_servers(tmp_path, DbUsage(), own_dir)) == ["crm"]
    own.create(own_dir, "Crm", "", {}, more={"id": "crm"})
    assert script._own_servers(tmp_path, DbUsage(), own_dir) == {}


@pytest.mark.anyio
@pytest.mark.parametrize("extended", [False, True])
async def test_removing_an_installed_plugin_with_skills(home, extended):
    """Its skills go away with its files: they are not deleted a second time, which
    failed with "not found" after the plugin was already gone. A skill added to it
    is removed too."""
    await _install()
    if extended:
        text = SKILL.replace("name: hello", "name: quotes")
        await compose.add_skill("kit", "quotes", text, actor="boss")
    await compose.remove("kit", _admin(), actor="boss")
    items = _items()
    assert "kit" not in items and "kit" not in store.records()
    assert not any({"kit__hello", "quotes"} & set(p.skills) for p in items.values())


@pytest.mark.anyio
async def test_removing_a_plugin_that_contains_an_installed_one(home):
    """The plugin installed inside it goes away with its skills."""
    pid = await _sales()
    await _install()
    store.save("kit", {**store.record("kit"), "parent": pid})
    assert "kit__hello" in _items()[pid].skills
    await compose.remove(pid, _admin(), actor="boss")
    assert pid not in _items() and "kit" not in store.records()
