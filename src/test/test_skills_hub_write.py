"""Automated tests for testing dynamic skill_save and skill_delete tools on AION Skills Hub."""

from __future__ import annotations

import os

# Abilita esplicitamente la scrittura per i test
os.environ["AION_SKILL_WRITE_ENABLED"] = "1"


import pytest

from mcp_servers.skills_hub.server import skill_append, skill_delete, skill_save
from src.skill_registry import skill_registry


@pytest.fixture(autouse=True)
def folders(monkeypatch, tmp_path):
    """Write in a temporary installation, never in the real ``config/``."""
    monkeypatch.setattr(skill_registry, "curated_dir", tmp_path / "skills")
    monkeypatch.setattr(skill_registry, "generated_dir", tmp_path / "learned")
    monkeypatch.setattr(skill_registry, "hidden_path", tmp_path / "hidden.json")
    skill_registry.reload()
    yield tmp_path
    monkeypatch.undo()
    skill_registry.reload()


def test_saved_skill_is_a_plugin(folders):
    """A new skill gets a plugin of its own and keeps its plain name; adding to
    it changes the same file; deleting it takes the plugin away."""
    assert "saved successfully" in skill_save("my_notes", "Notes", "First", ["a"])
    file = folders / "plugins/my-notes/skills/my_notes/SKILL.md"
    assert file.is_file()
    meta = skill_registry.get_meta("my_notes")
    assert meta["description"] == "Notes" and meta["tags"] == ["a"]
    assert "enriched" in skill_append("my_notes", "Second")
    body = skill_registry.get_skill_full("my_notes")
    assert "First" in body and "Second" in body
    assert len(list((folders / "plugins").iterdir())) == 1
    assert "deleted successfully" in skill_delete("my_notes")
    assert not list((folders / "plugins").iterdir())
    assert "not found" in skill_delete("my_notes")


def test_learned_skill_is_a_draft(folders):
    """``generated`` stays out of the plugins until somebody approves it."""
    skill_save("learned", "d", "text", category="generated")
    assert (folders / "learned" / "learned.md").is_file()
    assert skill_registry.get_meta("learned")["status"] == "draft"
    assert "deleted successfully" in skill_delete("learned")


def test_shipped_skills_are_read_only():
    """Their files belong to the image: a change would be lost."""
    before = skill_registry.get_skill_full("docx")
    for answer in (
        skill_save("docx", "d", "mine"),
        skill_append("docx", "mine"),
        skill_delete("docx"),
    ):
        assert "read-only" in answer
    assert skill_registry.get_skill_full("docx") == before


def test_skills_hub_gating_disabled(monkeypatch):
    # Set gating to disabled
    monkeypatch.setenv("AION_SKILL_WRITE_ENABLED", "0")

    # Verify save fails with gating error
    res_save = skill_save(
        name="test-gated-skill",
        description="test",
        content="test",
    )
    assert "Error: skill write/delete" in res_save

    # Verify delete fails with gating error
    res_delete = skill_delete("test-gated-skill")
    assert "Error: skill write/delete" in res_delete
