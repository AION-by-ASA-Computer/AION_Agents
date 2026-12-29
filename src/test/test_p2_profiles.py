"""P2 Sprint 1 — profiles, old skill names, mtime reload."""

import textwrap
import time
from pathlib import Path

import pytest

from src.agent_profile import ProfileManager, ProfileNotFoundError
from src.runtime.profile_schema import ProfileSchema


def test_agent_with_old_skill_names_gets_the_current_one():
    """The three older file protocols became one: the saved agent is not rewritten,
    the name is translated on load, once also when the new one is there too."""
    agent = ProfileSchema.from_yaml_dict(
        {
            "name": "A",
            "skills": ["core_protocol", "artifact_protocol_xml", "artifact_protocol"],
            "critical_skills": ["artifact_protocol_markdown"],
        },
        "a",
    )
    assert agent.skills == ["core_protocol", "artifact_protocol"]
    assert agent.critical_skills == ["artifact_protocol"]


def test_get_profile_slug_only(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("AION_PROFILE_LEGACY_NAME_LOOKUP", "0")
    profiles = tmp_path / "profiles"
    profiles.mkdir()
    (profiles / "aion_std.yaml").write_text(
        textwrap.dedent(
            """
            name: AION Standard
            description: ok
            instructions: test
            skills: []
            mcp_servers: []
            """
        ),
        encoding="utf-8",
    )
    mgr = ProfileManager(profiles_dir=str(profiles))
    assert mgr.get_profile("aion_std") is not None
    assert mgr.get_profile("AION Standard") is None


def test_resolve_profile_unknown_raises(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("AION_DEFAULT_PROFILE", "__missing_default__")
    profiles = tmp_path / "profiles"
    profiles.mkdir()
    (profiles / "aion_std.yaml").write_text(
        "name: AION\ninstructions: x\nskills: []\nmcp_servers: []\n",
        encoding="utf-8",
    )
    mgr = ProfileManager(profiles_dir=str(profiles))
    with pytest.raises(ProfileNotFoundError) as exc:
        mgr.resolve_profile("missing_slug")
    assert "missing_slug" in str(exc.value)
    assert "aion_std" in exc.value.available_slugs


def test_profile_mtime_no_reload(tmp_path: Path):
    profiles = tmp_path / "profiles"
    profiles.mkdir()
    path = profiles / "orch.yaml"
    path.write_text(
        "name: Orch\ndescription: v1\ninstructions: x\nskills: []\nmcp_servers: []\n",
        encoding="utf-8",
    )
    mgr = ProfileManager(profiles_dir=str(profiles))
    first_mtime = mgr._dir_mtime
    mgr.load_all_if_stale()
    assert mgr._dir_mtime == first_mtime
    assert mgr.get_profile("orch").description == "v1"
    time.sleep(0.02)
    path.write_text(
        "name: Orch\ndescription: v2\ninstructions: x\nskills: []\nmcp_servers: []\n",
        encoding="utf-8",
    )
    mgr.load_all_if_stale()
    assert mgr.get_profile("orch").description == "v2"
