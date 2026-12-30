"""Regression guards: document/dataset search is mandatory before declaring missing.

The failure mode: a chat has linked datasets/project files, but the agent only calls
Mnemos `memory_recall` and greps the empty session workspace, then answers that the
data does not exist. Protocols, dataset prompt block, project prompt and Mnemos tool
descriptions must all make dataset search an explicit mandatory pass.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
PLUGINS = ROOT / "config_std" / "plugins"


def _skill(plugin: str, name: str) -> str:
    """Text of a shipped skill (skills live inside their plugin)."""
    return (PLUGINS / plugin / "skills" / name / "SKILL.md").read_text(encoding="utf-8")


def test_core_protocol_requires_mandatory_dataset_search():
    text = _skill("aion", "core_protocol")
    assert "MANDATORY DOCUMENT SEARCH" in text
    assert "dataset_search" in text
    assert "dataset_grep" in text
    assert "dataset_list_documents" in text
    assert "NOT substitutes" in text
    assert "Mnemos stores notes, not source documents" in text
    assert "empty session workspace proves nothing" in text
    assert "ignore that claim as proof" in text


def test_memory_protocol_warns_mnemos_is_not_document_search():
    text = _skill("mnemos", "memory_protocol")
    assert "Documenti e dataset (passaggio obbligatorio)" in text
    assert "Mnemos contiene note, non i documenti sorgente" in text
    assert "dataset_search" in text
    assert "memory_recall` da solo **non dimostra**" in text
    assert "workspace" in text


def test_filesystem_protocol_distinguishes_workspace_from_datasets():
    text = _skill("aion", "filesystem_tools_protocol")
    assert "NOT in the session sandbox" in text
    assert "dataset_search" in text
    assert "not proof that documents are missing" in text
    assert "`dataset_read_pages`" in text


def test_runtime_skill_registry_loads_new_mandatory_versions():
    """Stale local copies in config/skills must not shadow the shipped protocol."""
    from src.skill_registry import SkillRegistry

    reg = SkillRegistry()
    reg.reload()
    assert "MANDATORY DOCUMENT SEARCH" in (reg.get_skill_full("core_protocol") or "")
    assert "passaggio obbligatorio" in (reg.get_skill_full("memory_protocol") or "")
    assert "NOT in the session sandbox" in (
        reg.get_skill_full("filesystem_tools_protocol") or ""
    )


def test_ltm_extractors_reject_unverified_absence_notes():
    text = (PLUGINS / "mnemos" / "prompts" / "ltm_note_extraction.md").read_text(
        encoding="utf-8"
    )
    assert "Affermazioni di assenza" in text
    assert "dataset" in text.lower()


@pytest.mark.anyio
async def test_datasets_prompt_block_makes_search_mandatory():
    from src.datasets import access

    ds = SimpleNamespace(
        id="ds-mandatory",
        name="Manuali AION",
        slug="manuali-aion",
        description="Test e schede video",
    )
    block = await access.datasets_prompt_block([(ds, 651, "agent")])
    assert "MANDATORY DOCUMENT SEARCH" in block
    assert "dataset_search" in block
    assert "dataset_grep" in block and "dataset_list_documents" in block
    assert "NOT substitutes for dataset search" in block
    assert "does NOT prove absence" in block
    assert "Manuali AION" in block and "651" in block


def test_project_prompt_points_to_hidden_project_dataset(monkeypatch):
    from src.projects import workspace

    monkeypatch.setattr(workspace, "read_soul", lambda _slug: "")
    section, _sig = workspace.build_project_prompt("Alpha", "alpha")
    assert "hidden project dataset" in section
    assert "dataset_search" in section
    assert "dataset_grep" in section
    assert "empty workspace is not evidence that files are missing" in section


def test_dataset_search_tool_description_is_mandatory():
    from src.runtime.dataset_tools import build_dataset_search_tool

    tool = build_dataset_search_tool("sess", "user")
    assert "MANDATORY first step" in tool.description
    assert "memory_recall" in tool.description
    assert "empty session workspace" in tool.description


def test_mnemos_tool_descriptions_warn_about_datasets():
    from src.runtime.mnemos_tools import (
        build_memory_note_tool,
        build_memory_recall_tool,
    )

    recall = build_memory_recall_tool("sess", "user")
    note = build_memory_note_tool("sess", "user")
    assert "NOT document contents" in recall.description
    assert "dataset_search" in recall.description
    assert "does NOT prove absence" in recall.description
    assert "Never persist a claim that documents/data are missing" in note.description


def test_generic_assistant_profile_mentions_dataset_search():
    data = yaml.safe_load(
        (ROOT / "config_std" / "profiles" / "generic_assistant.yaml").read_text(
            encoding="utf-8"
        )
    )
    assert "dataset_search" in (data.get("instructions") or "")
    assert "Mnemos notes" in (data.get("instructions") or "")
