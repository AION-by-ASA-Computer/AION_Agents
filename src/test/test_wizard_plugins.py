"""AI agent wizard and plugins: the model picks plugins, the draft gets all parts.

Pure rules of ``src/runtime/wizard_plugins.py`` on a small made-up catalogue, and
the two wizard calls with a fake model.
"""

import pytest

from src.plugins.catalog import Plugin
from src.runtime import wizard_generator as wg
from src.runtime import wizard_plugins as wp

BASE = Plugin(
    id="aion",
    kind="builtin",
    name="AION",
    skills=("artifact_protocol", "core_protocol", "docx"),
    mcp_servers=("session_sandbox", "skills_hub"),
    native_tool_groups=("mnemos",),
)
WEB = Plugin(
    id="web",
    kind="builtin",
    name="Web",
    skills=("web_protocol",),
    native_tool_groups=("web_research", "deep_research"),
)
AUDIO = Plugin(
    id="audio",
    kind="builtin",
    name="Audio",
    skills=("audio_protocol",),
    mcp_servers=("stt",),
)
# Holds a skill of its own and links one of WEB.
DESK = Plugin(
    id="desk",
    kind="skill",
    name="Desk",
    skills=("desk_guide", "web_protocol"),
    linked_skills=("web_protocol",),
)
ITEMS = [BASE, WEB, AUDIO, DESK]


def _agent(*plugins, **parts):
    """Lists of an agent with whole ``plugins`` plus single ``parts``."""
    out = {key: [i for p in plugins for i in getattr(p, key)] for key in wp.PARTS}
    for key, ids in parts.items():
        out[key] += ids
    return out


def _held(lists, plugin):
    return plugin.parts <= wp.held_parts(lists, ITEMS)


def test_new_agent_gets_whole_plugins_and_the_basic_one():
    """Native tools included; unknown ids ignored; AION always there, whole."""
    got = wp.parts_for_new({"plugins": ["web", "nope", 3]}, ITEMS)
    assert got == _agent(BASE, WEB)
    assert wp.parts_for_new({"plugins": None}, ITEMS) == _agent(BASE)


def test_single_parts_in_the_answer_bring_their_whole_plugin():
    """Customised wizard instructions may still make the model answer with parts;
    a linked part means the plugin it belongs to, not the one that links it."""
    got = wp.parts_for_new({"skills": ["web_protocol"], "mcp_servers": ["stt"]}, ITEMS)
    assert got == _agent(BASE, WEB, AUDIO)


def test_refine_leaves_partial_plugins_alone():
    """Existing agents keep exactly what they have when nothing is asked."""
    old = _agent(BASE, skills=["audio_protocol", "gone_skill"])
    assert wp.parts_for_refined({}, old, ITEMS) == old
    # Also when the model lists back what the agent already has.
    assert wp.parts_for_refined({"skills": ["audio_protocol"]}, old, ITEMS) == old
    assert wp.held_plugins(old, ITEMS) == {"complete": ["aion"], "partial": ["audio"]}


def test_refine_adds_whole_plugins_and_completes_on_request():
    old = _agent(BASE, skills=["audio_protocol"])
    got = wp.parts_for_refined({"add_plugins": ["audio", "web"]}, old, ITEMS)
    assert _held(got, AUDIO) and _held(got, WEB)


def test_refine_removes_a_plugin_but_never_the_basic_one():
    """A part another whole plugin needs stays."""
    old = _agent(BASE, WEB, AUDIO, skills=["desk_guide"])
    got = wp.parts_for_refined({"remove_plugins": ["web", "aion"]}, old, ITEMS)
    assert _held(got, BASE) and _held(got, AUDIO) and _held(got, DESK)
    assert "web_research" not in got["native_tool_groups"]


def test_refine_restores_the_mandatory_parts():
    """Nothing of AION: the whole plugin. Only some of it: just what is missing."""
    assert _held(wp.parts_for_refined({}, _agent(WEB), ITEMS), BASE)
    got = wp.parts_for_refined({}, _agent(skills=["core_protocol"]), ITEMS)
    assert got["skills"] == ["core_protocol", "artifact_protocol"]
    assert got["native_tool_groups"] == []


def test_refine_with_skill_patterns():
    """Patterns of global agents stay, unless a skill they cover is removed."""
    old = _agent(BASE, skills=["*_protocol"], mcp_servers=["stt"])
    assert wp.parts_for_refined({}, old, ITEMS) == old
    got = wp.parts_for_refined({"remove_plugins": ["audio"]}, old, ITEMS)
    assert "*_protocol" not in got["skills"] and "audio_protocol" not in got["skills"]
    assert "web_protocol" in got["skills"] and got["mcp_servers"] == list(
        BASE.mcp_servers
    )


def test_user_limits(monkeypatch):
    """Only the parts the user may add; plugins with none are not offered."""
    monkeypatch.setattr(wp, "plugin_catalog", lambda: ITEMS)
    got = wp.wizard_plugins({"native_tool_groups": {"web_research"}})
    assert [p.id for p in got] == ["web"]
    assert wp.parts_for_new({"plugins": ["web", "audio"]}, got) == {
        "skills": [],
        "mcp_servers": [],
        "native_tool_groups": ["web_research"],
    }


@pytest.mark.anyio
async def test_wizard_calls_show_and_return_plugins(monkeypatch):
    """Create and improve: the prompt lists plugins, the draft has all parts."""
    monkeypatch.setattr(wp, "plugin_catalog", lambda: ITEMS)
    seen = {}

    def model(system_prompt, prompt, history=None):
        seen["system"] = system_prompt
        return {"name": "Buyer", "plugins": ["web"], "add_plugins": ["audio"]}

    monkeypatch.setattr(wg, "_call_llm_for_json", model)
    draft = await wg.generate_profile_wizard("find suppliers")
    assert {k: draft[k] for k in wp.PARTS} == _agent(BASE, WEB)
    assert '"id": "web"' in seen["system"] and '"deep_research"' in seen["system"]

    better = await wg.refine_profile_wizard("read voice notes too", draft)
    assert {k: better[k] for k in wp.PARTS} == _agent(BASE, WEB, AUDIO)
    assert '"complete": [' in seen["system"]
