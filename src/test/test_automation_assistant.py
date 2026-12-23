"""Automations written by a model: the draft of the form and the agents' tools.

The model is replaced by fixed answers. What matters is that a draft obeys the
rules of a real automation, that nothing is created without the person, and
that a turn nobody attends cannot create anything.
"""

from __future__ import annotations

# Fixtures imported from the other device tests are redefined as parameters.
# ruff: noqa: F811
import asyncio
import json

import pytest

from src import main as main_module
from src.devices import vision
from src.devices import turn as device_turn
from src.runtime import automation_tools
from src.runtime.context import set_context
from src.test.test_device_ports import agents, env  # noqa: F401 - fixtures
from src.test.test_device_triggers import (  # noqa: F401 - fixtures
    AGENT,
    BASE,
    _features,
    eyes,
)

URL = "/v1/me/automations/draft"
EVENT = {
    "name": "Something in the hand",
    "agent_slug": AGENT,
    "port": "eyes",
    "events": [{"kind": "person_entered", "params": None}, {"kind": "motion_started"}],
    "check_text": None,
    "keep_looking": True,
    "instructions": "Warn them.",
    "cooldown_sec": 30,
    "reasoning": "off",
}


def _model(monkeypatch, *answers):
    """The model gives these answers in turn; returns what it was asked."""
    asked = []
    left = list(answers)

    async def ask(content, system, provider):
        asked.append((content[0]["text"], system))
        answer = left.pop(0)
        return answer if isinstance(answer, str) else json.dumps(answer)

    monkeypatch.setattr(vision, "ask", ask)
    return asked


def _draft(env, text="Warn whoever holds something", **extra):
    return env.client.post(
        URL,
        headers=env.h["alice"],
        json={"text": text, "timezone": "Europe/Rome", "language": "it", **extra},
    )


def test_a_sentence_becomes_a_checked_draft_and_nothing_is_saved(
    eyes, agents, monkeypatch
):
    answer = {"type": "event", "message": "Pronta.", "event": EVENT}
    asked = _model(monkeypatch, "```json\n" + json.dumps(answer) + "\n```")
    out = _draft(agents)
    assert out.status_code == 200, out.text
    draft = out.json()["draft"]
    assert [e["kind"] for e in draft["events"]] == ["person_entered", "motion_started"]
    assert draft["cooldown_sec"] == 30 and draft["reasoning"] == "off"
    # The model saw the port and what it cannot do.
    options = json.loads(asked[0][1].split("What is available:\n")[1])
    (port,) = [p for p in options["ports"] if p["port"] == "eyes"]
    assert "pose" in port["unavailable"]
    listed = agents.client.get(BASE, headers=agents.h["alice"]).json()
    assert listed == {"items": []}


def test_an_invalid_draft_is_sent_back_once_and_then_refused(eyes, agents, monkeypatch):
    """A kind the port does not have is corrected; two bad answers are an error."""
    bad = {
        "type": "event",
        "message": "x",
        "event": {
            **EVENT,
            "events": [{"kind": "pose", "params": {"states": ["fallen"]}}],
        },
    }
    good = {"type": "event", "message": "x", "event": EVENT}
    asked = _model(monkeypatch, bad, good)
    assert _draft(agents).status_code == 200
    assert "pose is not available" in asked[1][0]
    _model(monkeypatch, "I cannot", "I still cannot")
    res = _draft(agents)
    assert res.status_code == 422 and res.json()["detail"]["code"] == "draft_failed"


def test_a_time_a_question_and_a_change(eyes, agents, monkeypatch):
    when = {
        "name": "Morning",
        "profile_slug": AGENT,
        "cron_expression": "0 8 * * 1-5",
        "prompt": "Summarise the news.",
    }
    _model(monkeypatch, {"type": "time", "message": "Ok", "time": when})
    out = _draft(agents, "Every weekday at 8").json()
    assert out["type"] == "time" and out["draft"]["timezone"] == "Europe/Rome"
    _model(monkeypatch, {"type": None, "message": "Which camera?"})
    assert _draft(agents).json() == {
        "type": None,
        "message": "Which camera?",
        "draft": None,
    }
    asked = _model(monkeypatch, {"type": "event", "message": "Ok", "event": EVENT})
    assert _draft(agents, "Only at night", current=EVENT).status_code == 200
    assert "Current draft:" in asked[0][0]


def test_a_draft_needs_the_schedules_feature(eyes, agents, monkeypatch):
    _features(agents, names=("devices",))
    _model(monkeypatch)
    assert _draft(agents).json()["detail"]["code"] == "feature_not_allowed"


@pytest.fixture()
def tools(eyes, agents, monkeypatch):
    """Call a tool of Alice's agent from a worker thread, as the agent does."""
    loop = agents.call(_running_loop)
    monkeypatch.setattr(main_module, "_GLOBAL_LOOP", loop)
    built = {t.name: t for t in automation_tools.build_automation_tools("s1", "alice")}
    assert tuple(built) == automation_tools.AUTOMATIONS_TOOL_NAMES

    def call(tool, source="user_input", **args):
        set_context("s1", None, None, None, message_source=source)
        return json.loads(built[tool].function(**args))

    return call


async def _running_loop():
    return asyncio.get_running_loop()


def test_an_agent_creates_changes_and_deletes_an_automation(tools, agents):
    """As the person, with the device asked for only after their yes."""
    options = tools("automation_options")
    assert options["ok"] and options["ports"][0]["port"] == "eyes"
    args = {k: v for k, v in EVENT.items() if v is not None}
    args["events"] = [{"kind": "person_entered"}]
    refused = tools("save_event_automation", **args)
    assert refused["error"] == "event_grant_required"
    made = tools("save_event_automation", **args, allow_device_events=True)
    assert made["ok"], made
    automation_id = made["automation"]["id"]
    changed = tools(
        "save_event_automation", automation_id=automation_id, cooldown_sec=120
    )
    assert changed["automation"]["cooldown_sec"] == 120
    paused = tools(
        "manage_event_automation", action="pause", automation_id=automation_id
    )
    assert paused["automation"]["enabled"] is False
    listed = tools("manage_event_automation", action="list")
    assert [a["id"] for a in listed["automations"]] == [automation_id]
    tools("manage_event_automation", action="delete", automation_id=automation_id)
    assert tools("manage_event_automation", action="list")["automations"] == []


@pytest.mark.parametrize("source", ["scheduled_job", device_turn.DEVICE_TRIGGER, ""])
def test_nothing_is_created_when_nobody_is_in_the_chat(tools, source):
    out = tools("save_event_automation", source=source, name="x")
    assert out["error"] == "needs_person"
    assert tools("manage_event_automation", source=source, action="list")["ok"]


def test_the_error_of_a_bad_automation_reaches_the_agent(tools):
    out = tools("save_event_automation", name="x", events=[{"kind": "nope"}])
    assert out["ok"] is False and out["error"] == "unknown_trigger_kind"
