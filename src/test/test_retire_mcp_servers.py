"""Upgrade of an existing installation: what AION no longer ships goes away only
where nobody uses it (``scripts/retire_mcp_servers.py``)."""

from __future__ import annotations

import copy
import importlib.util
import json
import sys
from pathlib import Path

import pytest
import yaml

from src.runtime.profile_sync_state import (
    file_sha256,
    load_profile_sync_state,
    save_profile_sync_state,
)

_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "retire_mcp_servers.py"
_spec = importlib.util.spec_from_file_location("retire_mcp_servers", _SCRIPT)
script = importlib.util.module_from_spec(_spec)
sys.modules["retire_mcp_servers"] = script  # dataclasses look their module up
_spec.loader.exec_module(script)
# A text AION really shipped: only those may be taken away.
INFRA_AUDIT = b"---\nname: infra_audit\n---\nOld guide"
RETIRED_SERVERS, DbUsage, retire = script.RETIRED_SERVERS, script.DbUsage, script.retire


@pytest.fixture(autouse=True)
def _no_plane_key(monkeypatch):
    """A developer's own ``.env`` (litellm loads it on import) must not count as use."""
    monkeypatch.delenv("PLANE_API_KEY", raising=False)


@pytest.fixture
def root(tmp_path, monkeypatch):
    """An installation as last shipped: the four servers, one retired agent that
    uses Prometheus, one agent of the customer that uses nothing retired."""
    known = tmp_path / "retired_skills.json"
    known.write_text(json.dumps({"infra_audit": [script.text_sha256(INFRA_AUDIT)]}))
    monkeypatch.setattr(script, "RETIRED_SKILLS_FILE", known)
    config = tmp_path / "config"
    (config / "profiles" / "infra_sre").mkdir(parents=True)
    (config / "skills").mkdir()
    _registry(tmp_path, {**copy.deepcopy(RETIRED_SERVERS), "ocr": {"command": "x"}})
    sre = config / "profiles" / "infra_sre" / "infra_sre.yaml"
    sre.write_text(yaml.safe_dump({"mcp_servers": ["prometheus"]}))
    save_profile_sync_state({"profiles/infra_sre.yaml": file_sha256(sre)}, config)
    _agent(tmp_path, "sales", mcp_servers=["ocr"], skills=["core_protocol"])
    (config / "skills" / "infra_audit.md").write_bytes(INFRA_AUDIT)
    return tmp_path


def _registry(root, data):
    (root / "config" / "mcp_registry.yaml").write_text(yaml.safe_dump(data))


def _servers(root):
    return set(yaml.safe_load((root / "config" / "mcp_registry.yaml").read_text()))


def _agent(root, slug, **data):
    (root / "config" / "profiles" / f"{slug}.yaml").write_text(yaml.safe_dump(data))


def test_unused_items_are_archived(root):
    """Nothing uses them: they leave the configuration but stay on disk."""
    done = retire(root, DbUsage())
    assert done["removed"] == sorted(RETIRED_SERVERS) and done["kept"] == []
    assert done["agents"] == ["infra_sre"] and done["skills"] == ["infra_audit"]
    assert _servers(root) == {"ocr"}
    (archive,) = (root / "data" / "retired").iterdir()
    saved = yaml.safe_load((archive / "config" / "mcp_registry.yaml").read_text())
    assert saved == RETIRED_SERVERS
    assert (archive / "profiles" / "infra_sre" / "infra_sre.yaml").is_file()
    assert (archive / "skills" / "infra_audit.md").is_file()
    assert load_profile_sync_state(root / "config") == {}


def test_second_run_changes_nothing(root):
    """It runs at every boot."""
    retire(root, DbUsage())
    assert not any(retire(root, DbUsage()).values())
    assert len(list((root / "data" / "retired").iterdir())) == 1


def test_dry_run_only_reports(root):
    before = _servers(root)
    assert retire(root, DbUsage(), dry_run=True)["removed"]
    assert _servers(root) == before and not (root / "data").exists()


def test_unreadable_database_keeps_everything(root):
    """Usage is unknown, so every server is treated as in use."""
    done = retire(root, None)
    assert done == {
        "removed": [],
        "agents": [],
        "skills": [],
        "kept": sorted(RETIRED_SERVERS),
    }


@pytest.mark.parametrize("how", ["edited", "pattern", "critical", "rule"])
def test_skill_in_use_or_changed_stays(root, how):
    """A text the customer changed is theirs; an agent may name it with a pattern
    or only among the critical ones; a rule in the database counts as use."""
    path = root / "config" / "skills" / "infra_audit.md"
    if how == "edited":
        path.write_bytes(INFRA_AUDIT + b"\nOur note")
    if how == "pattern":
        _agent(root, "ops", skills=["infra_*"])
    if how == "critical":
        _agent(root, "ops", critical_skills=["infra_audit"])
    usage = DbUsage(skills={"infra_audit"} if how == "rule" else set())
    assert retire(root, usage)["skills"] == [] and path.is_file()


def test_old_texts_never_loaded_are_archived_in_any_case(root):
    """Also changed or still named by an agent: the name is translated on load, so
    the copy is of no use to anybody. It can be found again in the archive."""
    path = root / "config" / "skills" / "artifact_protocol_xml.md"
    path.write_bytes(b"Our own version")
    _agent(root, "ops", skills=["artifact_protocol_xml"])
    assert "artifact_protocol_xml" in retire(root, DbUsage())["skills"]
    assert not path.exists()
    (copy_,) = (root / "data" / "retired").rglob("artifact_protocol_xml.md")
    assert copy_.read_bytes() == b"Our own version"


def test_line_endings_do_not_make_a_change(root):
    """The same file checked out on Windows is still the shipped one."""
    path = root / "config" / "skills" / "infra_audit.md"
    path.write_bytes(INFRA_AUDIT.replace(b"\n", b"\r\n") + b"\r\n")
    assert retire(root, DbUsage())["skills"] == ["infra_audit"]


def test_unreadable_agent_keeps_everything(root):
    (root / "config" / "profiles" / "broken.yaml").write_text("a: [")
    assert retire(root, DbUsage())["removed"] == []


def test_server_in_use_stays(root):
    """An agent, saved credentials or a changed entry each keep a server."""
    _agent(root, "ops", mcp_servers=["grafana"], skills=["infra_audit"])
    entries = {**copy.deepcopy(RETIRED_SERVERS), "ocr": {"command": "x"}}
    entries["code"]["args"] = ["-u", "mine.py"]
    _registry(root, entries)
    done = retire(root, DbUsage(servers={"mssql"}))
    assert done["kept"] == ["code", "grafana", "mssql"]
    assert done["removed"] == ["plane", "prometheus"] and done["skills"] == []


@pytest.mark.parametrize("how", ["used", "edited", "delegated"])
def test_retired_agent_in_use_stays_with_its_server(root, how):
    """Chats or rules in the database, a change by the admin, or another agent
    that delegates to it: the agent stays and its server keeps working."""
    usage = DbUsage(agents={"infra_sre"} if how == "used" else set())
    if how == "edited":
        path = root / "config" / "profiles" / "infra_sre" / "infra_sre.yaml"
        path.write_text(path.read_text() + "name: Mine\n")
    if how == "delegated":
        _agent(root, "lead", subagents=["infra_sre"])
    done = retire(root, usage)
    assert done["agents"] == [] and done["kept"] == ["prometheus"]


@pytest.fixture
def plane_agent(root):
    """The Plane agent as shipped, never used."""
    path = root / "config" / "profiles" / "plane_assistant" / "plane_assistant.yaml"
    path.parent.mkdir()
    path.write_text(yaml.safe_dump({"mcp_servers": ["plane"]}))
    config = root / "config"
    state = load_profile_sync_state(config)
    state["profiles/plane_assistant.yaml"] = file_sha256(path)
    save_profile_sync_state(state, config)
    return path


def test_plane_nobody_set_up_goes_away(root, plane_agent):
    """Every installation had it, few had an account."""
    done = retire(root, DbUsage())
    assert "plane" in done["removed"] and "plane_assistant" in done["agents"]


@pytest.mark.parametrize("how", ["key", "credentials", "entry", "chats"])
def test_plane_set_up_or_used_stays(root, plane_agent, monkeypatch, how):
    """With a key or an account the agent stays, even before the first chat."""
    usage = DbUsage()
    if how == "key":
        monkeypatch.setenv("PLANE_API_KEY", "x")
    elif how == "credentials":
        usage.servers.add("plane")
    elif how == "chats":
        usage.agents.add("plane_assistant")
    else:
        entry = {**RETIRED_SERVERS["plane"], "args": ["other"]}
        _registry(root, {**copy.deepcopy(RETIRED_SERVERS), "plane": entry})
    done = retire(root, usage)
    assert "plane" in done["kept"] and "plane_assistant" not in done["agents"]
    assert plane_agent.is_file() and "plane" in _servers(root)


# --- agents the sync would replace (``--protect``) --------------------------------


@pytest.fixture
def shipped_agent(root):
    """The shipped assistant, never edited here, has Prometheus; its new version,
    in ``config_std``, does not."""
    path = root / "config" / "profiles" / "aion_std" / "aion_std.yaml"
    path.parent.mkdir()
    path.write_text(yaml.safe_dump({"mcp_servers": ["ocr", "code", "prometheus"]}))
    std = root / "config_std" / "profiles"
    std.mkdir(parents=True)
    (std / "aion_std.yaml").write_text(yaml.safe_dump({"mcp_servers": ["ocr"]}))
    (root / "config_std" / "mcp_registry.yaml").write_text("ocr: {command: x}")
    config = root / "config"
    save_profile_sync_state(
        {
            **load_profile_sync_state(config),
            "profiles/aion_std.yaml": file_sha256(path),
        },
        config,
    )
    return path


def _boot(root):
    """The steps of ``docker/backend-entrypoint.sh`` about agents and servers."""
    from sync_config import sync_config

    kept = script.protect(root)
    sync_config(force=True, root=root)
    return kept, retire(root, DbUsage())


def test_agent_with_a_working_prometheus_is_kept(root, shipped_agent):
    """The server has an address, so it works: agent and server stay, also at the
    next starts; ``code``, which the agent has too, is not a reason."""
    (root / "config" / "default.yaml").write_text("prometheus: {api_url: 'http://p'}")
    before = shipped_agent.read_text()
    kept, done = _boot(root)
    assert kept == {"aion_std": ["prometheus"]}
    assert shipped_agent.read_text() == before and "prometheus" in done["kept"]
    assert _boot(root)[0] == {} and shipped_agent.read_text() == before
    assert "prometheus" in _servers(root)


@pytest.mark.parametrize("address", ["", "prometheus: {api_url: '${NOT_SET_URL}'}"])
def test_agent_with_an_idle_prometheus_is_updated(root, shipped_agent, address):
    """Without an address the server never worked: the new version is better."""
    (root / "config" / "default.yaml").write_text(address)
    kept, done = _boot(root)
    assert kept == {} and "prometheus" in done["removed"]
    assert yaml.safe_load(shipped_agent.read_text()) == {"mcp_servers": ["ocr"]}


def test_agent_with_a_server_added_here_is_kept(root, shipped_agent):
    """The e-mail connector was installed by the admin, whatever AION ships now."""
    shipped_agent.write_text(yaml.safe_dump({"mcp_servers": ["mcp-email-server"]}))
    config = root / "config"
    key = "profiles/aion_std.yaml"
    save_profile_sync_state({key: file_sha256(shipped_agent)}, config)
    assert script.protect(root) == {}  # named by the agent, but not installed
    (config / "mcp_registry.local.yaml").write_text("mcp-email-server: {command: uvx}")
    assert script.protect(root, dry_run=True) == {"aion_std": ["mcp-email-server"]}
    assert key in load_profile_sync_state(config)  # a dry run writes nothing
    assert _boot(root)[0] and "email" in shipped_agent.read_text()
