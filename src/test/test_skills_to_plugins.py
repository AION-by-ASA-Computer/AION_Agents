"""Upgrade of an existing installation: its skills move into plugins and nobody
notices (``scripts/skills_to_plugins.py``, ``src/plugins/own.py``)."""

from __future__ import annotations

import importlib.util
import json
import shutil
import sys
from pathlib import Path

import pytest
import yaml

from src.plugins import catalog
from src.plugins.shipped import SHIPPED_DIR

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location(
    "skills_to_plugins", ROOT / "scripts" / "skills_to_plugins.py"
)
script = importlib.util.module_from_spec(_spec)
sys.modules["skills_to_plugins"] = script
_spec.loader.exec_module(script)
convert, undo, DbUsage = script.convert, script.undo, script.DbUsage


def _skill(name, body="Text", **meta):
    return f"---\n{yaml.safe_dump({'name': name, **meta})}---\n\n{body}\n"


def _agent(root, slug, *skills, **data):
    path = root / "config" / "profiles" / slug / f"{slug}.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump({"name": slug.title(), "skills": [*skills], **data}))


@pytest.fixture
def root(tmp_path):
    """An older installation: two skills of the sales agent, one of the desk
    agent, one nobody uses, one package, stale copies of shipped ones."""
    skills = tmp_path / "config" / "skills"
    skills.mkdir(parents=True)
    for name in ("invoices", "orders", "tickets", "spare"):
        (skills / f"{name}.md").write_text(_skill(name, name.upper(), tags=["x"]))
    pack = skills / "brand"
    (pack / "scripts").mkdir(parents=True)
    (pack / "SKILL.md").write_text(_skill("brand"))
    (pack / "scripts" / "run.py").write_text("print(1)")
    (skills / "docx.md").write_text(_skill("docx", "stale", version=1))
    _agent(tmp_path, "sales", "invoices", "orders", "docx")
    _agent(tmp_path, "desk", "tickets", "docx")
    return tmp_path


def _state(root):
    """What agents see: text and data of every skill, wherever it is."""
    return {
        n: (s["body"], {k: v for k, v in s["meta"].items() if k != "source"})
        for n, s in script._registry(root)._skills.items()
    }


def _files(root):
    return {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()}


def test_agents_see_the_same_skills(root):
    """Names, texts and data are unchanged; ``config/skills`` is empty."""
    before = _state(root)
    done = convert(root, DbUsage())
    assert _state(root) == before
    assert not list((root / "config" / "skills").iterdir())
    assert done["left"] == [] and done["archived"] == ["docx"]
    assert (root / "config/plugins/brand/skills/brand/scripts/run.py").is_file()
    archived = {p.name for p in (root / "data" / "retired").rglob("*.md")}
    assert {"docx.md", "invoices.md", "spare.md"} <= archived


def test_only_skills_of_one_agent_share_a_plugin(root):
    """The two of the sales agent; the unused ones have nothing in common."""
    plugins = convert(root, DbUsage())["plugins"]
    assert plugins == {
        "Sales": ["invoices", "orders"],
        "Tickets": ["tickets"],
        "Spare": ["spare"],
        "Brand": ["brand"],
    }


@pytest.mark.parametrize("mark", ["deny:user:7", "private:usr_1", "by:3"])
def test_skills_with_different_permissions_stay_apart(root, mark):
    """A plugin is allowed, denied and managed as a whole."""
    done = convert(root, DbUsage(skill_marks={"orders": {mark}}))
    assert done["plugins"]["Invoices"] == ["invoices"]
    assert done["plugins"]["Orders"] == ["orders"]


def test_skill_of_two_agents_is_alone(root):
    """Patterns count: ``ord*`` is a use of ``orders``."""
    _agent(root, "desk", "tickets", "ord*")
    plugins = convert(root, DbUsage())["plugins"]
    assert plugins["Orders"] == ["orders"] and plugins["Invoices"] == ["invoices"]


def test_second_run_changes_nothing(root):
    """It runs at every boot."""
    convert(root, DbUsage())
    before = _files(root)
    assert not any(convert(root, DbUsage()).values())
    assert _files(root) == before


def test_interrupted_run_is_completed(root):
    """Stopped after a plugin was written and before the original was moved: the
    next run archives the original instead of making a second plugin."""
    text = (root / "config/skills/invoices.md").read_text()
    convert(root, DbUsage())
    (root / "config/skills/invoices.md").write_text(text)
    (root / "config/plugins/.tmp-1/skills/x").mkdir(parents=True)
    (root / "config/plugins/.tmp-1/skills/x/SKILL.md").write_text(_skill("ghost"))
    before = _state(root)
    assert "ghost" not in before
    done = convert(root, DbUsage())
    assert done["plugins"] == {} and done["archived"] == ["invoices"]
    assert _state(root) == before


def test_failed_copy_leaves_the_original(root, monkeypatch):
    """A plugin that does not read back like the original is thrown away."""
    before = _state(root)
    monkeypatch.setattr(script, "_same", lambda a, b: False)
    done = convert(root, DbUsage())
    assert done["plugins"] == {} and "invoices" in done["left"]
    assert (root / "config/skills/invoices.md").is_file()
    assert not list((root / "config" / "plugins").iterdir())
    assert _state(root) == before


@pytest.mark.parametrize("why", ["database", "agent", "dry"])
def test_nothing_changes_without_certainty(root, why):
    """Database or agent unreadable: usage is unknown. A dry run only reports."""
    if why == "agent":
        (root / "config/profiles/sales/sales.yaml").write_text("a: [")
    before = _files(root)
    done = convert(root, None if why == "database" else DbUsage(), dry_run=why == "dry")
    assert _files(root) == before
    assert bool(done["plugins"]) == (why == "dry")


def test_file_without_frontmatter_keeps_its_name(root):
    """Hand-made files are named after themselves; the new file is SKILL.md."""
    skills = root / "config" / "skills"
    (skills / "plain.md").write_text("# Title\n\nÀ text", encoding="utf-8")
    (skills / "half.md").write_text("---\ndescription: d\n---\nbody")
    before = _state(root)
    convert(root, DbUsage())
    assert _state(root) == before and {"plain", "half"} <= set(before)


def test_unreadable_file_is_left_alone(root):
    """Not UTF-8: it never loaded, and it is not ours to throw away."""
    path = root / "config" / "skills" / "old.md"
    path.write_bytes("# Città".encode("cp1252"))
    convert(root, DbUsage())
    assert path.is_file()


def test_learned_skills_move_only_when_approved(root):
    """Drafts stay where they are, and one with the name of an approved skill no
    longer replaces it."""
    learned = root / "data" / "skills" / "generated"
    learned.mkdir(parents=True)
    (learned / "good.md").write_text(_skill("good", status="verified"))
    (learned / "draft.md").write_text(_skill("draft", status="draft"))
    (learned / "orders.md").write_text(_skill("orders", "LEARNED", status="draft"))
    assert _state(root)["orders"][0] == "ORDERS"
    assert convert(root, DbUsage())["plugins"]["Good"] == ["good"]
    assert {p.name for p in learned.iterdir()} == {"draft.md", "orders.md"}


def test_skills_that_already_have_a_plugin_stay(root):
    """A guide with the name of its MCP server, an older part of a shipped
    plugin, a skill some plugin rule names, a package written by another sync."""
    config = root / "config"
    (config / "mcp_registry.yaml").write_text("crm: {command: x}\n")
    for name in ("crm", "promql_library"):
        (config / "skills" / f"{name}.md").write_text(_skill(name))
    (root / "config_proprietary" / "skills" / "brand").mkdir(parents=True)
    convert(root, DbUsage(plugin_rules={"spare"}))
    left = {p.name for p in (config / "skills").iterdir()}
    assert left == {"crm.md", "promql_library.md", "spare.md", "brand"}


def test_newer_local_copy_of_a_shipped_skill_wins(root):
    """As before plugins: the highest version is used, a tie goes to AION."""
    path = root / "config" / "skills" / "docx.md"
    path.write_text(_skill("docx", "mine", version=99))
    assert _state(root)["docx"][0] == "mine"
    convert(root, DbUsage())
    assert path.is_file() and _state(root)["docx"][0] == "mine"


def test_undo_gives_the_older_layout_back(root):
    """Before going back to a version without ``config/plugins``; a skill edited
    in the meantime keeps its new text, and the upgrade can be done again."""
    convert(root, DbUsage())
    file = root / "config/plugins/tickets/skills/tickets/SKILL.md"
    file.write_text(_skill("tickets", "NEW", tags=["x"]))
    after = _state(root)
    assert set(undo(root)) == {
        "invoices",
        "orders",
        "tickets",
        "spare",
        "brand",
        "docx",
    }
    assert "stale" in (root / "config/skills/docx.md").read_text()
    assert not list((root / "config" / "plugins").iterdir())
    assert "NEW" in (root / "config/skills/tickets.md").read_text()
    assert (root / "config/skills/brand/scripts/run.py").is_file()
    assert _state(root) == after
    convert(root, DbUsage())
    assert _state(root) == after


def test_undo_does_not_bring_deleted_skills_back(root):
    """Deleted in the panel after the upgrade: its archived original stays there."""
    convert(root, DbUsage())
    script._registry(root).delete_skill("spare")
    assert "spare" not in undo(root)
    assert not (root / "config/skills/spare.md").exists()


def test_copies_of_shipped_plugins_are_ignored(root):
    """The boot scripts of an older image copy ``config_std/plugins`` too."""
    copy = root / "config/plugins/aion/skills/docx/SKILL.md"
    copy.parent.mkdir(parents=True)
    copy.write_text(_skill("docx", "copy", version=99))
    path = script._registry(root).get_skill_path("docx")
    assert SHIPPED_DIR in path.parents


def test_own_plugin_holds_its_server(root, monkeypatch):
    """A server of the organisation shows inside the plugin that declares it; a
    slug not in the registry, or of another plugin, is not taken."""
    from src import skill_registry as module
    from src.plugins import own

    reg = script._registry(root)
    text = {"crm_guide": _skill("crm_guide")}
    own.create(reg.own_dir, "CRM", "d", text, ["crm_gateway", "gone", "charts"])
    reg.load_all()
    monkeypatch.setattr(module, "skill_registry", reg)
    live = {"crm_gateway": {}, "charts": {}}
    monkeypatch.setattr(catalog, "_live_servers", lambda: live)
    monkeypatch.setattr(catalog.store, "records", dict)
    items = {p.id: p for p in catalog.plugin_catalog()}
    assert items["own-crm"].mcp_servers == ("crm_gateway",)
    assert "crm_gateway" not in items and "charts" in items["aion"].mcp_servers


def test_own_plugin_keeps_and_installs_its_server(root):
    """The code in the plugin is copied where the registry runs it, never over a
    server of AION, and deleting the last skill does not delete it."""
    from src.plugins import own
    from sync_mcp_servers import sync_mcp_servers

    reg = script._registry(root)
    pid = own.create(reg.own_dir, "CRM", "d", {"crm_guide": _skill("crm_guide")})
    for folder in ("crm_gateway", "charts"):
        file = reg.own_dir / pid / "servers" / folder / "server.py"
        file.parent.mkdir(parents=True)
        file.write_text("own")
    aion = root / "config_std/plugins/aion/servers/charts/server.py"
    aion.parent.mkdir(parents=True, exist_ok=True)
    aion.write_text("aion")
    sync_mcp_servers(force=True, root=root)
    run = root / "mcp_servers"
    assert (run / "crm_gateway/server.py").read_text() == "own"
    assert (run / "charts/server.py").read_text() == "aion"
    own.remove_skill(
        reg.own_dir, reg.own_dir / pid / "skills" / "crm_guide" / "SKILL.md"
    )
    assert (reg.own_dir / pid / "servers/crm_gateway/server.py").is_file()


def test_catalogue_shows_only_plugins(root, monkeypatch):
    """Every skill is in exactly one plugin and the organisation's have a name
    and an id that cannot meet one of a marketplace."""
    from src import skill_registry as module

    convert(root, DbUsage())
    monkeypatch.setattr(module, "skill_registry", script._registry(root))
    monkeypatch.setattr(catalog, "_live_servers", dict)
    monkeypatch.setattr(catalog.store, "records", dict)
    items = catalog.plugin_catalog()
    sales = next(p for p in items if p.id == "own-sales")
    assert sales.skills == ("invoices", "orders") and sales.name == "Sales"
    parts = [s for p in items for s in p.skills]
    assert len(parts) == len(set(parts))
    assert {p.kind for p in items if "spare" in p.skills} == {"skill"}
    manifest = root / "config/plugins/sales/.claude-plugin/plugin.json"
    assert json.loads(manifest.read_text())["displayName"] == "Sales"


# --- servers the organisation wrote itself ----------------------------------------


def _server(root, slug, folder=None, args=None, **entry):
    """A server of the customer: code in ``mcp_servers/`` and registry entry."""
    folder = folder or slug
    code = root / "mcp_servers" / folder
    code.mkdir(parents=True, exist_ok=True)
    (code / "server.py").write_text(f"# {folder}")
    file = root / "config" / "mcp_registry.local.yaml"
    data = yaml.safe_load(file.read_text()) if file.is_file() else {}
    args = args or ["-u", f"{folder}/server.py"]
    data[slug] = {"command": "python", "args": args, **entry}
    file.write_text(yaml.safe_dump(data))
    return code


def _own(root):
    """``{plugin: (skills, servers, code folders)}`` on disk."""
    return {
        p.name: (
            sorted(d.name for d in (p / "skills").glob("*")),
            script.own.mcp_servers(p.parent, p.name),
            sorted(d.name for d in (p / "servers").glob("*")),
        )
        for p in (root / "config" / "plugins").glob("*")
    }


def test_server_joins_the_skills_of_its_agent(root):
    """One agent uses them, same rules: one plugin. Registry and running code are
    untouched, and a second start changes nothing."""
    code = _server(root, "crm")
    (code / "__pycache__").mkdir()
    (code / "__pycache__" / "x.pyc").write_text("x")
    _agent(root, "sales", "invoices", "orders", "docx", mcp_servers=["crm"])
    registry = (root / "config/mcp_registry.local.yaml").read_text()
    done = convert(root, DbUsage())
    assert done["servers"] == {"Sales": ["crm"]} and done["left"] == []
    assert _own(root)["sales"] == (["invoices", "orders"], ["crm"], ["crm"])
    assert (root / "config/mcp_registry.local.yaml").read_text() == registry
    assert (code / "server.py").read_text() == "# crm"
    assert not list((root / "config/plugins").rglob("__pycache__"))
    before = _files(root)
    assert convert(root, DbUsage())["plugins"] == {} and _files(root) == before


def test_server_with_other_rules_stays_apart(root):
    """Allowing the skills must not allow the server."""
    _server(root, "crm")
    _agent(root, "sales", "invoices", "orders", mcp_servers=["crm"])
    convert(root, DbUsage(server_marks={"crm": {"deny:user:7"}}))
    assert _own(root)["sales"][1:] == ([], [])
    assert _own(root)["crm"] == ([], ["crm"], ["crm"])


def test_server_and_skill_of_the_same_name(root):
    """They already showed as one plugin, whoever uses them; with different rules
    both stay where they are."""
    _server(root, "tickets")
    _agent(root, "sales", "invoices", mcp_servers=["tickets"])
    usage = DbUsage(skill_marks={"tickets": {"allow:group:1"}})
    convert(root, usage)
    assert _own(root)["tickets"][0] == []
    assert (root / "config/skills/tickets.md").is_file()
    shutil.rmtree(root / "config/plugins")
    convert(root, DbUsage())
    assert _own(root)["tickets"] == (["tickets"], ["tickets"], ["tickets"])


def test_servers_that_are_not_the_customers(root):
    """No plugin for: remote or ``npx`` servers, connectors of the catalog, uploads,
    servers AION shipped, those a plugin rule names, folders with links."""
    _server(root, "remote", args=["-y", "@scope/pkg"], command="npx")
    _server(root, "hub", aion_connector_id="github")
    _server(root, "upload", aion_custom={"name": "x"})
    _server(root, "code", folder="code_executor")
    _server(root, "ruled")
    done = convert(root, DbUsage(plugin_rules={"ruled"}))
    assert done["servers"] == {} and done["left"] == []


def test_servers_of_the_same_folder_go_together(root):
    """Two entries started from one folder: its code is in one plugin only."""
    _server(root, "crm_read", folder="crm")
    _server(root, "crm_write", folder="crm", args=["-m", "crm.server"])
    convert(root, DbUsage())
    assert _own(root)["crm-read"] == ([], ["crm_read", "crm_write"], ["crm"])


def test_code_of_a_server_is_never_a_skill(root):
    """An ``index.md`` or ``SKILL.md`` next to the code is only documentation."""
    code = _server(root, "crm")
    (code / "docs").mkdir()
    for name in ("SKILL.md", "docs/index.md"):
        (code / name).write_text("about")
    before = _state(root)
    convert(root, DbUsage())
    assert _state(root) == before


def test_changes_of_the_code_go_both_ways(root):
    """Customers keep editing ``mcp_servers/``; an updated plugin goes there."""
    from sync_mcp_servers import sync_own_servers

    code = _server(root, "crm")
    convert(root, DbUsage())
    plugin = root / "config/plugins/crm/servers/crm"
    assert sync_own_servers(root) == []
    (code / "server.py").write_text("edited here")
    (code / "new.py").write_text("new")
    sync_own_servers(root)
    assert (plugin / "server.py").read_text() == "edited here"
    assert (plugin / "new.py").read_text() == "new"
    (plugin / "server.py").write_text("update")
    sync_own_servers(root)
    assert (code / "server.py").read_text() == "update"
    # Both changed: the update runs, the other text is kept.
    (plugin / "server.py").write_text("update 2")
    (code / "server.py").write_text("lost?")
    sync_own_servers(root)
    assert (code / "server.py").read_text() == "update 2"
    (saved,) = (root / "data/retired").glob("*/mcp_servers/crm/server.py")
    assert saved.read_text() == "lost?"
    # A new machine has only config/ (as with backups older than 2.4, without mcp_servers/).
    shutil.rmtree(root / "mcp_servers")
    sync_own_servers(root)
    assert (code / "new.py").read_text() == "new"


def test_undo_with_servers(root):
    """Back to an older version: skills in their old place, servers never moved."""
    before = _state(root)
    code = _server(root, "crm")
    _server(root, "erp")
    _agent(root, "sales", "invoices", "orders", mcp_servers=["crm"])
    convert(root, DbUsage())
    undo(root)
    assert _own(root) == {} and _state(root) == before
    assert (code / "server.py").is_file()


def test_server_only_plugin_shows_as_before(root, monkeypatch):
    """Same id, kind and name: rules and pages do not notice."""
    from src import skill_registry as module

    _server(root, "erp")
    monkeypatch.setattr(catalog, "_live_servers", lambda: {"erp": {}})
    monkeypatch.setattr(catalog.store, "records", dict)
    monkeypatch.setattr(module, "skill_registry", script._registry(root))
    before = next(p for p in catalog.plugin_catalog() if p.id == "erp")
    convert(root, DbUsage())
    monkeypatch.setattr(module, "skill_registry", script._registry(root))
    assert next(p for p in catalog.plugin_catalog() if p.id == "erp") == before


# --- preview -----------------------------------------------------------------------


def test_preview_does_what_the_start_does(root, tmp_path_factory):
    """The rehearsal names what the real run then does, and changes nothing."""
    import asyncio

    import preview_migration as preview

    _server(root, "crm")
    _agent(root, "sales", "invoices", "orders", mcp_servers=["crm"])
    (root / "config_std" / "plugins").mkdir(parents=True)
    (root / "config_std" / "mcp_registry.yaml").write_text("{}")
    before = _files(root)
    work = tmp_path_factory.mktemp("copy")
    preview.copy_installation(root, work)

    async def usage():
        return DbUsage()

    preview.read_db_usage, real = usage, preview.read_db_usage
    try:
        result = asyncio.run(preview.rehearse(work))
    finally:
        preview.read_db_usage = real
    text = "\n".join(preview.report(result))
    assert "Sales: invoices, orders, crm (server)" in text
    assert _files(root) == before
    assert (
        convert(root, DbUsage())["plugins"].items()
        <= {**result["moved"]["plugins"]}.items()
    )
