"""Reading plugins in Claude's format and previewing them before an install.

Covers: servers AION can and cannot run, settings implied by ``${VAR}``,
expansion, catalog parsing, and the safety of archives (paths, sizes, links,
ids that would inherit someone else's permissions).
"""

from __future__ import annotations

import io
import json
import zipfile

import pytest

from src.plugins import marketplace, paths, staging, store
from src.plugins.errors import PluginError
from src.plugins.manifest import load_plugin
from src.plugins.mcp_format import changed_servers, expand, parse_servers

SKILL = "---\nname: hello\ndescription: Says hello\n---\n# Hello\nText"


@pytest.fixture(autouse=True)
def _isolated(monkeypatch, tmp_path):
    """Plugin folder in a temporary directory, empty catalogue."""
    from src.plugins import catalog

    monkeypatch.setattr(paths, "plugins_root", lambda: tmp_path / "agent_plugins")
    monkeypatch.setattr(catalog, "plugin_catalog", lambda: [])


def _zip(files) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, text in files.items():
            z.writestr(name, text)
    return buf.getvalue()


def test_server_kinds():
    """Local and remote servers run; loopback addresses and unknown transports
    are listed with the reason."""
    found = {
        s.name: s
        for s in parse_servers(
            {
                "local": {"command": "npx", "args": ["-y", "pkg"]},
                "remote": {"type": "http", "url": "https://mcp.example.com/mcp"},
                "loop": {"type": "http", "url": "http://127.0.0.1:9/mcp"},
                "ws": {"type": "ws", "url": "wss://x.example.com"},
            }
        )
    }
    assert not found["local"].unsupported and not found["remote"].unsupported
    assert found["loop"].unsupported == "loopback"
    assert found["ws"].unsupported.startswith("unsupported_transport")


def test_expand_never_reads_the_backend_environment(monkeypatch):
    """A variable nobody gave stays missing even when AION's process has it."""
    monkeypatch.setenv("OPENAI_API_KEY", "secret")
    missing: set = set()
    assert (
        expand("${OPENAI_API_KEY}", {}, root="/r", data="/d", missing=missing) is None
    )
    assert missing == {"OPENAI_API_KEY"}
    assert expand("${CLAUDE_PLUGIN_ROOT}/x", {}, root="/r", data="/d") == "/r/x"


def test_changed_servers():
    """A server that is removed or gets another address loses its secrets; the
    same target keeps them."""
    old = parse_servers(
        {
            "a": {"url": "https://a.example.com"},
            "b": {"command": "x"},
            "c": {"command": "y"},
        }
    )
    new = parse_servers(
        {"a": {"url": "https://evil.example.com"}, "c": {"command": "y"}}
    )
    assert changed_servers(old, new) == ["a", "b"]


def test_upload_preview(tmp_path):
    """A zip with a wrapper folder: skills, servers, fields and warnings."""
    data = _zip(
        {
            "kit/.claude-plugin/plugin.json": json.dumps(
                {"name": "kit", "version": "1.0"}
            ),
            "kit/skills/hello/SKILL.md": SKILL,
            "kit/skills/hello/run.py": "print(1)",
            "kit/.mcp.json": json.dumps(
                {
                    "mcpServers": {
                        "srv": {"command": "npx", "env": {"API_KEY": "${API_KEY}"}}
                    }
                }
            ),
        }
    )
    p = staging.stage_upload("kit.zip", data)
    assert p["id"] == "kit" and not p["update"]
    assert [s["name"] for s in p["skills"]] == ["hello"]
    assert [f["key"] for f in p["fields"]] == ["API_KEY"] and p["fields"][0][
        "sensitive"
    ]
    assert {w["code"] for w in p["warnings"]} == {"scripts", "mcp_local"}
    root, _ = staging.open_staging(p["staging_id"])
    assert "Says hello" in staging.skill_text(root, "hello")
    staging.discard(p["staging_id"])
    with pytest.raises(PluginError):
        staging.open_staging(p["staging_id"])


@pytest.mark.parametrize("name", ["../evil.md", "/etc/evil", "C:/evil", "a/../../b"])
def test_unsafe_paths_are_refused(name):
    """An archive cannot write outside its folder and leaves nothing behind."""
    with pytest.raises(PluginError) as err:
        staging.stage_upload("x.zip", _zip({"SKILL.md": SKILL, name: "x"}))
    assert err.value.code == "plugin_unsafe_path"
    assert not list(paths.staging_root().iterdir())


def test_size_is_counted_on_real_bytes(monkeypatch):
    """A compressed bomb is stopped by what it unpacks to."""
    monkeypatch.setattr(staging, "MAX_BYTES", 1000)
    with pytest.raises(PluginError) as err:
        staging.stage_upload("x.zip", _zip({"SKILL.md": "a" * 5000}))
    assert err.value.code == "plugin_too_large"


def test_link_outside_the_plugin_is_left_out():
    """A symbolic link to a file of the server is never followed."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("skills/hello/SKILL.md", SKILL)
        link = zipfile.ZipInfo("skills/hello/passwd.txt")
        link.external_attr = 0o120777 << 16
        z.writestr(link, "../../../../../../etc/passwd")
    p = staging.stage_upload("x.zip", buf.getvalue())
    root, _ = staging.open_staging(p["staging_id"])
    assert not (root / "skills/hello/passwd.txt").exists()


def test_new_plugin_never_takes_an_id_in_use(monkeypatch):
    """Rules point at ids: a plugin named like an existing item gets another
    one, so it does not inherit permissions."""
    from src.plugins import catalog

    monkeypatch.setattr(
        catalog,
        "plugin_catalog",
        lambda: [catalog.Plugin("grafana", "builtin", "Grafana")],
    )
    p = staging.stage_mcp("grafana", '{"url": "https://example.com/mcp"}')
    assert p["id"] == "grafana-plugin"


def test_single_skill_file_and_bad_input():
    """A lone SKILL.md is a one-skill plugin; broken JSON has a clear code."""
    p = staging.stage_upload("SKILL.md", SKILL.encode())
    assert p["id"] == "hello" and p["servers"] == []
    with pytest.raises(PluginError) as err:
        staging.stage_mcp("x", "{nope")
    assert err.value.code == "plugin_invalid"


def test_catalog_parsing():
    """Entries kept, local paths pinned to the catalog's commit, sources AION
    cannot download marked, unusable names dropped."""
    text = json.dumps(
        {
            "name": "acme",
            "plugins": [
                {"name": "one", "source": "./plugins/one", "description": "d"},
                {"name": "two", "source": {"source": "npm", "package": "x"}},
                {"name": ""},
                {"name": "three", "source": "../../outside"},
            ],
        }
    )
    out = marketplace.parse_catalog("acme", "acme/tools", "a" * 40, text)
    by = {p["name"]: p["source"] for p in out["plugins"]}
    assert by["one"]["kind"] == "github" and by["one"]["path"] == "plugins/one"
    assert by["two"]["kind"] == by["three"]["kind"] == "unsupported"
    assert set(by) == {"one", "two", "three"}


def test_damaged_plugin_does_not_break_the_list(tmp_path):
    """A plugin whose files are gone is logged and skipped."""
    store.save("ghost", {"rev": "abc"})
    assert store.loaded_or_none("ghost") is None or not store.loaded("ghost").skills
    assert store.skill_files() == []


def test_load_plugin_reads_manifest_paths(tmp_path):
    """Skill folders and servers declared in the manifest are found."""
    (tmp_path / ".claude-plugin").mkdir()
    (tmp_path / ".claude-plugin/plugin.json").write_text(
        json.dumps({"name": "kit", "mcpServers": {"s": {"command": "uvx"}}})
    )
    (tmp_path / "skills/hello").mkdir(parents=True)
    (tmp_path / "skills/hello/SKILL.md").write_text(SKILL)
    p = load_plugin(tmp_path)
    assert [s.name for s in p.skills] == ["hello"]
    assert [s.name for s in p.servers] == ["s"]
