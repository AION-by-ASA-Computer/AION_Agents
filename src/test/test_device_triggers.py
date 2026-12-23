"""Device triggers: an agent starts when a device notices something.

Covers the catalogue and its availability, who may create and read rules, the
engine's decisions, the picture check, the observe-only turn and the delivery,
all against the fake node. See ``docs/devices/triggers.md``.
"""

from __future__ import annotations

import json

import pytest

from src.devices import readiness
from src.test.device_fake_node import CAMERA
from src.test.test_device_ports import (  # noqa: F401 - fixtures
    _children,
    _connect,
    _phone,
    agents,
    env,
)
from src.test.test_device_views import _set, _wait_online
from src.test.test_devices import AGENT, _allow, _define

EVENTS = [
    "vision.motion",
    "vision.person_entered",
    "vision.person_left",
    "vision.object_detected",
]
SEEING = {
    **CAMERA,
    "events": EVENTS,
    "detects": [
        {"model": "coco", "kind": "object", "labels": ["car", "dog", "Bad Label"]}
    ],
}
BASE = "/v1/me/device-triggers"


def _grant(env, child, events=(), capabilities=("camera.snapshot",)):  # noqa: F811
    granted = {"capabilities": list(capabilities), "events": list(events)}
    _set(env, child, granted_json=json.dumps(granted))


def _features(env, who="alice", names=("devices", "schedules")):  # noqa: F811
    env.call(
        _allow,
        env.ids[who],
        {"chat_feature": {"allow": list(names)}, "profile": {"allow": [AGENT]}},
    )


@pytest.fixture()
def eyes(agents, monkeypatch):  # noqa: F811
    """Alice's phone camera on the user port ``eyes``, online."""
    _features(agents)
    _define(agents, "eyes", "user")
    node = _phone(agents, children=(SEEING,))
    assert _connect(agents, node).status_code == 200
    node.child = _children(agents, node)[SEEING["id"]]["id"]
    node.session()
    node.connect()
    _wait_online(agents, node)

    async def vision_ok(*_args):
        return {"status": "ok"}

    monkeypatch.setattr(readiness, "_vision_check", vision_ok)
    return node


def _body(**extra):
    return {
        "name": "Door",
        "agent_slug": AGENT,
        "port": "eyes",
        "kind": "person_entered",
        "instructions": "Tell me who is there.",
        **extra,
    }


def _create(env, who="alice", **extra):  # noqa: F811
    return env.client.post(BASE, headers=env.h[who], json=_body(**extra))


def _made(env, **extra) -> dict:  # noqa: F811
    res = _create(env, grant_events=True, **extra)
    assert res.status_code == 201, res.text
    return res.json()


def _catalogue(env, who="alice") -> dict:  # noqa: F811
    res = env.client.get(
        f"{BASE}/catalogue", headers=env.h[who], params={"agent": AGENT, "port": "eyes"}
    )
    assert res.status_code == 200, res.text
    return res.json()


# -- catalogue and rules --------------------------------------------------------


def test_catalogue_says_what_the_port_can_do_and_why_not(eyes, agents):  # noqa: F811
    """Camera kinds only, each with its availability and the labels offered."""
    out = _catalogue(agents)
    items = {i["id"]: i for i in out["items"]}
    assert "speech_started" not in items and "button" not in items
    assert out["device"]["online"] is True
    assert items["pose"]["availability"] == "not_supported"
    assert items["device_offline"]["availability"] == "ready"
    assert items["object_detected"]["labels"] == ["car", "dog"]
    assert items["person_entered"]["availability"] in ("ready", "needs_approval")
    # The device asks before each photo, so nothing can look on its own.
    assert out["check"]["availability"] in ("needs_station", "needs_approval")


def test_create_asks_before_granting_an_event(eyes, agents):  # noqa: F811
    """Without ``grant_events`` nothing is granted; with it the rule exists."""
    _grant(agents, eyes.child)
    res = _create(agents)
    assert res.status_code == 409
    assert res.json()["detail"]["code"] == "event_grant_required"
    assert res.json()["detail"]["events"] == ["vision.person_entered"]
    made = _made(agents)
    assert made["agent_slug"] == AGENT and made["port"] == "eyes"
    assert made["deliver"] == {"chat": True, "telegram": False, "email": False}
    child = _children(agents, eyes)[SEEING["id"]]
    assert child["granted_events"] == ["vision.person_entered"]


def test_rules_need_both_features_and_stay_private(eyes, agents):  # noqa: F811
    """``schedules`` is required to create; another person sees nothing."""
    made = _made(agents)
    _features(agents, names=("devices",))
    res = _create(agents, grant_events=True)
    assert res.status_code == 403, res.text
    # A rule can still be stopped without the feature.
    off = agents.client.post(f"{BASE}/{made['id']}/disable", headers=agents.h["alice"])
    assert off.status_code == 200 and off.json()["enabled"] is False
    other = agents.client.get(f"{BASE}/{made['id']}", headers=agents.h["bob"])
    assert other.status_code == 404
    assert agents.client.get(BASE, headers=agents.h["bob"]).json() == {"items": []}


@pytest.mark.parametrize(
    "extra, code",
    [
        ({"kind": "nope"}, "unknown_trigger_kind"),
        ({"kind": "person_stays"}, "invalid_params"),
        ({"params": {"min_confidence": 2}}, "invalid_params"),
        ({"cooldown_sec": 1}, "invalid_cooldown_sec"),
        (
            {"schedule": {"days": [1], "from": "25:00", "to": "1", "tz": "X"}},
            "invalid_schedule",
        ),
        ({"kind": "speech_started"}, "wrong_port_kind"),
        ({"kind": "pose", "params": {"states": ["fallen"]}}, "trigger_unavailable"),
    ],
)
def test_invalid_rules_are_refused(eyes, agents, extra, code):  # noqa: F811
    """Unknown kinds, bad parameters and what the port cannot do."""
    res = _create(agents, **extra)
    assert res.status_code >= 400
    assert res.json()["detail"]["code"] == code, res.text


def test_admin_sees_rules_without_their_text_and_pauses(eyes, agents):  # noqa: F811
    """No name or instructions in the admin list; the owner cannot lift a pause."""
    made = _made(agents)
    listed = agents.client.get("/admin/device-triggers", headers=agents.h["boss"])
    assert listed.status_code == 200, listed.text
    item = listed.json()["items"][0]
    assert item["owner"] == "alice" and item["kind"] == "person_entered"
    assert "instructions" not in item and "name" not in item
    assert (
        agents.client.get("/admin/device-triggers", headers=agents.h["bob"]).status_code
        == 403
    )
    url = f"/admin/device-triggers/{made['id']}"
    assert agents.client.post(f"{url}/pause", headers=agents.h["boss"]).is_success
    res = agents.client.post(f"{BASE}/{made['id']}/enable", headers=agents.h["alice"])
    assert res.json()["detail"]["code"] == "paused_by_admin"
    assert agents.client.post(f"{url}/resume", headers=agents.h["boss"]).is_success
    again = agents.client.get(f"{BASE}/{made['id']}", headers=agents.h["alice"])
    assert again.json()["enabled"] is True


def test_deleting_removes_the_rule(eyes, agents):  # noqa: F811
    made = _made(agents)
    res = agents.client.delete(f"{BASE}/{made['id']}", headers=agents.h["alice"])
    assert res.status_code == 200
    assert agents.client.get(BASE, headers=agents.h["alice"]).json() == {"items": []}
