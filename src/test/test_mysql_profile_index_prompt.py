"""Agents use index mode + critical_skills in the prompt (not a full skill dump)."""

from __future__ import annotations


import pytest

from src.agent_profile import AgentProfile


@pytest.fixture(autouse=True)
def prompt_env(monkeypatch):
    monkeypatch.setenv("AION_SKILL_SYSTEM_PROMPT_MODE", "index")
    monkeypatch.setenv("AION_SOUL_MEMORY_USER_SPLIT", "0")


def test_sql_agent_critical_only_full_bodies():
    """Critical skills are inlined, the others only listed for ``skill_view``."""
    body = AgentProfile(
        name="SQL",
        description="",
        instructions="Hi",
        slug="sql_assistant",
        skills=[
            "core_protocol",
            "datasource_memory_protocol",
            "charts_generation",
            "xlsx",
        ],
        critical_skills=["core_protocol", "datasource_memory_protocol"],
    ).generate_system_prompt()
    assert "### Protocol rules (core_protocol)" in body
    assert "### Protocol rules (datasource_memory_protocol)" in body
    assert "## Other available skills" in body
    assert "`charts_generation`" in body and "`xlsx`" in body
    assert body.count("# Interactive Dynamic Charts") == 0
    assert body.count("# Excel workbooks") == 0
    assert len(body) < 24_000
