"""The plugins shipped with AION (``config_std/plugins``): what is in
them, native tools as parts of a plugin, and the chart server on its own data."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import frontmatter
import pytest
import yaml

from src.access import store
from src.access.principal import load_principal
from src.plugins import catalog
from src.plugins.catalog import Plugin
from src.plugins.manifest import load_plugin
from src.plugins.shipped import server_folders, shipped_plugins
from test_access_groups import ANNA, _admin, _group, _setup

ROOT = Path(__file__).resolve().parents[2]
FOLDER = ROOT / "config_std/plugins"
GROUPS = shipped_plugins()
OLDER = {
    p.name: json.loads((p / "aion.json").read_text("utf-8")) for p in FOLDER.iterdir()
}
SERVERS = yaml.safe_load((ROOT / "config_std/mcp_registry.yaml").read_text("utf-8"))
NATIVE = yaml.safe_load(
    (ROOT / "config_std/native_tool_registry.yaml").read_text("utf-8")
)["bundles"]
KIT = Plugin("kit", "builtin", "Kit", skills=("s1",), native_tool_groups=("mnemos",))


@pytest.fixture
def shipped(monkeypatch):
    """The catalogue of a new installation: only what the image ships."""
    skills = {p.parent.name: {} for p in FOLDER.glob("*/skills/*/SKILL.md")}
    skills.pop("delegation")  # as ``_live_skills`` does with system skills
    monkeypatch.setattr(catalog, "_own_plugins", lambda s: [])
    monkeypatch.setattr(catalog, "_live_skills", lambda: skills)
    monkeypatch.setattr(catalog, "_live_servers", lambda: dict(SERVERS))
    monkeypatch.setattr(catalog, "_live_native_groups", lambda: set(NATIVE))
    monkeypatch.setattr(catalog.store, "records", dict)
    return {p.id: p for p in catalog.plugin_catalog()}


def test_aion_plugin_is_the_working_kit(shipped):
    """Files, documents and charts in one plugin; memory and web search apart."""
    aion = shipped["aion"]
    assert set(aion.mcp_servers) == {
        "session_sandbox",
        "skills_hub",
        "ocr",
        "charts",
    }
    assert aion.native_tool_groups == ()
    memory = shipped["mnemos"]
    assert memory.native_tool_groups == ("mnemos",)
    assert memory.skills == ("memory_protocol",) and not memory.mcp_servers
    assert {"docx", "xlsx", "pptx", "pdf"} <= set(aion.skills)
    assert shipped["web_search"].native_tool_groups == ("web_research", "deep_research")


def test_saved_queries_are_one_plugin(shipped):
    """The server, the automatic search and their guides are together."""
    p = shipped["sql_query_memory"]
    assert p.mcp_servers == ("query_memory",)
    assert p.native_tool_groups == ("sql_query_memory",)
    assert "sql_query_memory_protocol" in p.skills


def test_preinstalled_connectors_are_plugins(shipped, monkeypatch):
    """Gmail and Microsoft 365 are AION's plugins, also when the admin gave the
    server another name; absent until the connector is installed."""
    assert not {"gmail", "ms365"} & set(shipped)
    live = {"posta": {"aion_connector_id": "gmail"}, "ms365": {}}
    monkeypatch.setattr(catalog, "_live_servers", lambda: live)
    found = {p.id: p for p in catalog.plugin_catalog()}
    assert found["gmail"].kind == "builtin" == found["ms365"].kind
    assert found["gmail"].mcp_servers == ("posta",)
    assert found["ms365"].mcp_servers == ("ms365",)
    assert "posta" not in found


def test_connector_plugins_match_the_catalogue():
    """Address and command of the plugin are those AION really installs."""
    from src.mcp_preinstalled import preinstalled_connector_ids

    rows = yaml.safe_load(
        (ROOT / "config_std/mcp_connector_catalog.yaml").read_text("utf-8")
    )
    named = {c: g for g, d in GROUPS.items() for c in d["connectors"]}
    assert set(named) == set(preinstalled_connector_ids(rows))
    for row in (r for r in rows["connectors"] if r["id"] in named):
        data = json.loads((FOLDER / named[row["id"]] / ".mcp.json").read_text("utf-8"))
        entry = data["mcpServers"][row["id"]]
        if row.get("remote_url"):
            assert entry["url"] == row["remote_url"]
        else:
            text = row["example_registry_block"].replace("# ", "")
            run = yaml.safe_load(text)
            assert [entry["command"], *entry["args"]] == [run["command"], *run["args"]]


def test_servers_of_every_agent_are_shown_but_not_assignable(shipped):
    """Automations and plans run in the backend: an agent that listed them as
    servers would fail to load."""
    assert shipped["aion"].always_on == ("cron", "orchestration")
    assert not {"cron", "orchestration"} & {
        s for p in shipped.values() for s in p.mcp_servers
    }


def test_delegation_is_not_offered(shipped):
    """It comes by itself with the sub-agents of an agent."""
    assert (FOLDER / "aion/skills/delegation/SKILL.md").is_file()
    assert "delegation" not in {s for p in shipped.values() for s in p.skills}


def test_mnemos_instructions_are_texts_not_skills():
    """The code finds them in the plugin, and no agent can choose them."""
    from src.memory.mnemos.prompts import prompt_text

    for name in ("ltm_note_extraction", "ltm_digest_compression"):
        assert "JSON" in prompt_text(name)
        assert not list(FOLDER.glob(f"*/skills/{name}"))
    assert prompt_text("missing") == ""


def test_leftover_copies_of_old_skills_are_never_loaded(tmp_path):
    """Whatever their version: they must not come back as skills to choose."""
    from src.runtime.profile_schema import OBSOLETE_SKILLS
    from src.skill_registry import SkillRegistry

    for name in (*OBSOLETE_SKILLS, "ours"):
        text = f"---\nname: {name}\nversion: 99\n---\nOld"
        (tmp_path / f"{name}.md").write_text(text)
    reg = SkillRegistry(str(tmp_path), str(tmp_path / "none"), str(tmp_path / "gen"))
    assert reg.get_all_names() == ["ours"]


@pytest.mark.parametrize("already", [False, True])
def test_rules_on_aion_are_copied_to_mnemos(tmp_path, monkeypatch, already):
    """Who was allowed or denied AION keeps the same answer about the memory; a
    rule already set on Mnemos wins, and a second run adds nothing."""
    import importlib

    import sqlalchemy as sa
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    from src.data.models import AccessGrant

    mig = importlib.import_module("migrations.versions.m1n2e3m067_mnemos_plugin_rules")
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'm.db'}")
    AccessGrant.__table__.create(engine)
    rows = [
        ("group", "g1", "plugin", "aion", "allow"),
        ("user", "anna", "plugin", "aion", "deny"),
        ("group", "g2", "plugin", "web_search", "allow"),
        ("group", "g3", "skill", "aion", "allow"),
    ]
    if already:
        rows.append(("group", "g1", "plugin", "mnemos", "deny"))
    names = ("subject_type", "subject_id", "resource_type", "resource_id", "action")
    with engine.begin() as conn:
        conn.execute(
            sa.insert(AccessGrant.__table__), [dict(zip(names, r)) for r in rows]
        )
        monkeypatch.setattr(mig, "op", Operations(MigrationContext.configure(conn)))
        mig.upgrade()
        mig.upgrade()
        got = conn.execute(
            sa.text(
                "SELECT subject_id, action FROM access_grants "
                "WHERE resource_id = 'mnemos' ORDER BY subject_id"
            )
        ).fetchall()
    assert [tuple(r) for r in got] == [
        ("anna", "deny"),
        ("g1", "deny" if already else "allow"),
    ]


def test_every_shipped_part_exists():
    """No plugin names a server or a native tool group the image lacks."""
    for gid, g in GROUPS.items():
        older = {*(OLDER[gid].get("older_mcp_servers") or []), *g["connectors"]}
        assert set(g["native_tool_groups"]) <= set(NATIVE), gid
        assert set(g["mcp_servers"] + g["always_on"]) - older <= set(SERVERS), gid


def test_folders_are_valid_claude_plugins():
    """The loader of marketplace plugins reads them too, and a skill is called
    like its folder, because agents store that name."""
    seen = set()
    for folder in FOLDER.iterdir():
        content = load_plugin(folder)
        assert content.name == folder.name.replace("_", "-") and content.version
        for file in folder.glob("skills/*/SKILL.md"):
            name = frontmatter.loads(file.read_text("utf-8")).metadata["name"]
            assert name == file.parent.name and name not in seen
            seen.add(name)


def test_declared_servers_are_those_of_the_registry():
    """Installations start servers from their registry (``charts/server.py``): it
    must say the same as the plugins, and the code must be there."""
    declared = {}
    for folder in FOLDER.iterdir():
        if (folder / ".mcp.json").is_file() and not GROUPS[folder.name]["connectors"]:
            data = json.loads((folder / ".mcp.json").read_text("utf-8"))
            declared.update(data["mcpServers"])
    run = {k: v for k, v in SERVERS.items() if v.get("type") != "in_process"}
    assert set(declared) == set(run)
    folders = server_folders()
    for name, entry in declared.items():
        args = [a.replace("${CLAUDE_PLUGIN_ROOT}/servers/", "") for a in entry["args"]]
        assert args == run[name]["args"], name
        assert (entry.get("env") or {}) == (run[name].get("env") or {}), name
        for arg in args:
            if arg.endswith(".py"):
                assert (folders[arg.split("/")[0]] / arg.split("/")[1]).is_file()


def test_shipped_agents_use_only_shipped_servers():
    """Nothing retired is left in them."""
    known = {*SERVERS, "gmail", "ms365"}
    for path in (ROOT / "config_std/profiles").glob("*.yaml"):
        data = yaml.safe_load(path.read_text("utf-8"))
        assert set(data.get("mcp_servers") or []) <= known, path.name


def test_generic_assistant_has_the_whole_plugin(shipped):
    """The default agent shows its plugins as on, not as partial."""
    agent = yaml.safe_load(
        (ROOT / "config_std/profiles/generic_assistant.yaml").read_text("utf-8")
    )
    for pid in ("aion", "mnemos", "web_search"):
        p = shipped[pid]
        assert set(p.skills) <= set(agent["skills"])
        assert set(p.mcp_servers) <= set(agent["mcp_servers"])
        assert set(p.native_tool_groups) <= set(agent["native_tool_groups"])


# --- native tools as parts of a plugin --------------------------------------------


@pytest.mark.anyio
async def test_plugin_rule_covers_native_tools(monkeypatch, tmp_path):
    """A rule on the plugin decides for its native tools and replaces the older
    rule of the same group; alone, the older rule keeps working."""
    monkeypatch.setattr(catalog, "plugin_catalog", lambda: [KIT])
    await _setup(monkeypatch, tmp_path)
    g = await _group("g", [ANNA], allow=["mnemos", "web"], rt="native_tool_group")

    async def usable():
        p = await load_principal(ANNA)
        return set(p.allowed_ids("native_tool_group")), p.allowed_ids("plugin")

    assert await usable() == ({"mnemos", "web"}, ())
    await store.set_rules(g.id, {"plugin": {"allow": ["kit"], "deny": []}})
    assert await usable() == ({"mnemos", "web"}, ("kit",))
    await store.set_rules(g.id, {"plugin": {"allow": [], "deny": ["kit"]}})
    assert await usable() == ({"web"}, ())


@pytest.mark.anyio
async def test_agent_gets_and_loses_the_native_tools(monkeypatch, tmp_path):
    """Adding the plugin to an agent from the Plugins page adds its native tools;
    one part can be changed alone; removing it leaves the agent's own ones."""
    from src import agent_profile
    from src.api import admin, admin_plugins

    await _setup(monkeypatch, tmp_path)
    agent = agent_profile.AgentProfile(
        name="T",
        description="",
        instructions="",
        slug="t",
        skills=[],
        mcp_servers=[],
        native_tool_groups=["web"],
    )

    async def _save(body, auth):
        agent.skills, agent.mcp_servers = body.skills, body.mcp_servers
        agent.native_tool_groups = body.native_tool_groups

    monkeypatch.setattr(catalog, "plugin_catalog", lambda: [KIT])
    monkeypatch.setattr(agent_profile.profile_manager, "get_profile", lambda s: agent)
    monkeypatch.setattr(admin, "save_profile", _save)
    call, body = admin_plugins.set_plugin_agent, admin_plugins.PluginAgentBody
    out = await call("kit", "t", body(enabled=True), _admin())
    assert out["skills"] == ["s1"] and out["native_tool_groups"] == ["web", "mnemos"]
    out = await call("kit", "t", body(enabled=False, part="mnemos"), _admin())
    assert out["skills"] == ["s1"] and out["native_tool_groups"] == ["web"]
    out = await call("kit", "t", body(enabled=False), _admin())
    assert out["skills"] == [] and out["native_tool_groups"] == ["web"]


# --- charts -----------------------------------------------------------------------


@pytest.fixture(scope="module")
def render_chart():
    path = FOLDER / "aion/servers/charts/server.py"
    spec = importlib.util.spec_from_file_location("charts_server_std", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    tool = module.render_chart
    return getattr(tool, "fn", tool)


def test_chart_from_given_rows(render_chart):
    """The payload is what chat-ui draws, also from JSON text."""
    out = render_chart("Sales", '[{"index": "Jan", "A": 1}]', chart_kind="bar")
    assert out["data"] == [{"index": "Jan", "A": 1}]
    assert (out["query"], out["chart_kind"], out["x_key"]) == ("Sales", "bar", "index")


@pytest.mark.parametrize("data", [None, [], "nope", [1, 2], {"a": 1}])
def test_chart_without_rows_explains_what_is_missing(render_chart, data):
    """No data source behind it: the agent is told to pass the rows."""
    assert "data" in render_chart("up", data)["error"]


def test_chart_with_a_wrong_x_key(render_chart):
    out = render_chart("Sales", [{"month": "Jan", "A": 1}])
    assert "month" in out["error"]
