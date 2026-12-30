"""Skill files on disk: which copy wins and which scripts reach a chat."""

from __future__ import annotations

from src.skill_registry import SkillRegistry
from src.tools.skill_materialize import MaterializeResult, format_materialize_footer


def test_non_package_skill_has_no_companion_suffix():
    """A single-file skill is returned as written."""
    reg = SkillRegistry()
    reg.reload()
    body = reg.get_skill_full("artifact_protocol")
    assert body
    assert "Package reference:" not in body


def test_shipped_document_skill_replaces_the_older_package(tmp_path):
    """Installations that still have the older third-party package get AION's
    text, and the scripts of that package are not copied into chats."""
    std, local = tmp_path / "std", tmp_path / "local"
    (local / "docx" / "scripts").mkdir(parents=True)
    (local / "docx" / "SKILL.md").write_text("---\nname: docx\nversion: 2\n---\nold")
    std.mkdir()
    text = "---\nname: docx\nversion: 10\n---\nours"
    # The sync copies the file next to the older folder too.
    for folder in (std, local):
        (folder / "docx.md").write_text(text)
    reg = SkillRegistry()
    reg.curated_fallback_dir, reg.curated_dir = std, local
    reg.generated_dir = tmp_path / "none"
    reg.reload()
    assert reg.get_skill_full("docx") == "ours"
    assert reg.get_skill_scripts_dir("docx") is None


def test_skill_without_scripts_says_nothing_about_them():
    """Only copied files are worth a note at the end of the text."""
    assert format_materialize_footer(MaterializeResult("no_scripts", "x")) == ""
    assert "x" in format_materialize_footer(MaterializeResult("copied", "x"))
