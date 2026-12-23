"""What an agent is told about its devices, and the two cameras of a phone.

Covers the ``device`` enum of the tool schemas (from port definitions, never
device labels), ``view: front | back`` on a user camera port and every reason it
must not widen access, ``connect`` approving both cameras, the words for a
switched-off or silent device, and the vision retry. See ``docs/devices/``.
"""

from __future__ import annotations

import json
from functools import partial
from types import SimpleNamespace

import pytest

from src.devices import actions, bindings, ports, registry
from src.devices.errors import DeviceError
from src.test.device_fake_node import CAMERA, FakeNode
from src.test.test_device_ports import (  # noqa: F401 - fixtures
    MIC,
    _children,
    _connect,
    _device,
    _phone,
    agents,
    env,
)
from src.test.test_devices import AGENT, _define, _turn

BACK = {**CAMERA, "id": "camera-back", "label": "Back", "facing": "back"}
FRONT = {**CAMERA, "id": "camera-front", "label": "Front", "facing": "front"}


def _profile(env):  # noqa: F811
    """The stub agent as ``get_agent`` hands it to the tool factories."""
    defined = env.call(partial(ports.list_definitions, "default", profile_slug=AGENT))
    base = SimpleNamespace(slug=AGENT, native_tool_groups=[], llm_provider=None)
    both = env.call(bindings.offers_views, "default", AGENT, defined, env.ids["alice"])
    return ports.with_device_tools(base, defined, both_views=both)


def _tools(env):  # noqa: F811
    """The device tools built as the loader builds them: ``ValueError`` skips."""
    from src.runtime.native_tools.device_tools import DEVICE_TOOL_FACTORIES

    profile, out = _profile(env), {}
    for name, factory in DEVICE_TOOL_FACTORIES.items():
        try:
            out[name] = factory("sess-1", env.ids["alice"], profile)
        except ValueError:
            pass
    return out


def _online(node) -> FakeNode:
    node.session()
    node.connect()
    return node


def _wait_online(env, node):  # noqa: F811
    from src.devices.gateway import gateway

    node.wait(lambda: gateway.is_online(node.node_id))


def _set(env, child_id, **fields):  # noqa: F811
    from src.data.engine import get_async_session_maker
    from src.data.models import Device

    async def write():
        async with get_async_session_maker()() as session:
            row = await session.get(Device, child_id)
            for key, value in fields.items():
                setattr(row, key, value)
            await session.commit()

    env.call(write)


def _view(env, view, device="eyes"):  # noqa: F811
    """``(child key, error code)`` of what a capture with ``view`` would use."""
    try:
        port = env.call(actions.resolve, _turn(env), device, ("camera.snapshot",), view)
    except DeviceError as exc:
        return None, exc.code
    return port.child.child_key, ""


@pytest.fixture()
def phone(agents):  # noqa: F811
    """Alice's phone with both cameras connected to the user port ``eyes``."""
    _define(agents, "eyes", "user", description="Your phone")
    node = _phone(agents, children=(BACK, FRONT))
    assert _connect(agents, node, both=["eyes"]).status_code == 200
    return node


# --- tool schemas -------------------------------------------------------------------


def test_tools_offer_only_the_ports_that_fit(agents):  # noqa: F811
    """Listening offers microphones, looking cameras; nothing fitting, no tool."""
    _define(agents, "gate", "company", description="Watches the gate")
    _define(agents, "eyes", "user")
    _define(agents, "desk", "company", kind="microphone")
    tools = _tools(agents)

    look = tools["device_look"].parameters
    assert look["properties"]["device"]["enum"] == ["eyes", "gate"]
    text = look["properties"]["device"]["description"]
    assert "- gate (camera, company device): Watches the gate" in text
    assert "- eyes (camera, the user's own)" in text
    assert look["required"] == ["device", "question"]
    assert "view" not in look["properties"]  # two camera ports: each its own

    listen = tools["device_listen"].parameters
    assert listen["properties"]["device"]["enum"] == ["desk"]
    assert listen["required"] == []  # one fitting port: optional
    assert "device_ask" not in tools and "device_say" not in tools


def test_view_is_offered_only_when_both_were_chosen(agents):  # noqa: F811
    """One camera port and "both": otherwise the schema has no ``view``."""

    def look():
        return _tools(agents)["device_look"].parameters["properties"]

    _define(agents, "eyes", "user")
    node = _phone(agents, children=(BACK, FRONT))
    assert _connect(agents, node).status_code == 200
    assert "view" not in look()
    assert _connect(agents, node, both=["eyes"]).status_code == 200
    assert look()["view"]["enum"] == ["front", "back"]


def test_labels_never_reach_the_schema(phone, agents):  # noqa: F811
    """Only the definition is described, never what a device calls itself."""
    blob = json.dumps([t.parameters for t in _tools(agents).values()])
    assert "Back" not in blob.replace("back", "") and "Front" not in blob


def test_an_unsupported_port_names_the_ones_that_can(agents):  # noqa: F811
    """The agent is pointed at the port that can do what it tried."""
    _define(agents, "eyes", "user")
    _define(agents, "desk", "user", kind="microphone")
    assert _connect(agents, _phone(agents)).status_code == 200
    with pytest.raises(DeviceError) as err:
        agents.call(actions.resolve, _turn(agents), "eyes", ("mic.record",))
    assert err.value.code == "unsupported" and "desk" in err.value.message


def test_changing_a_description_rebuilds_the_agent(agents):  # noqa: F811
    """The description is part of the schema, so of the cache key."""

    def key():
        defined = agents.call(
            partial(ports.list_definitions, "default", profile_slug=AGENT)
        )
        return ports.signature(defined)

    _define(agents, "eyes", "user", description="one")
    before = key()
    _define(agents, "eyes", "user", description="two")
    assert key() != before


# --- front and back -----------------------------------------------------------------


def test_connect_approves_both_cameras(phone, agents):  # noqa: F811
    """One connect, two views; each camera has its own approval."""
    children = _children(agents, phone)
    assert {c["approval_state"] for c in children.values()} == {registry.APPROVED}
    (entry,) = agents.call(actions.list_devices, _turn(agents))
    assert entry["views"] == ["back", "front"]
    assert _view(agents, "front") == ("camera-front", "")
    assert _view(agents, "back") == ("camera-back", "")
    assert _view(agents, None) == ("camera-back", "")  # the bound camera


def test_view_takes_a_photo_with_that_camera(phone, agents, monkeypatch):  # noqa: F811
    """The call reaches the Node for the chosen child."""
    from src.devices import vision

    async def describe(*_args):
        return "a face"

    monkeypatch.setattr(vision, "describe", describe)
    # Called outside a turn, so there is nobody to ask.
    _set(
        agents,
        _children(agents, phone)["camera-front"]["id"],
        consent_policy="station",
    )
    _wait_online(agents, _online(phone))
    out = json.loads(
        _tools(agents)["device_look"].function(question="who?", view="front")
    )
    assert out.get("answer") == "a face", out
    assert phone.calls[-1]["arguments"]["target"] == "camera-front"


def test_old_phones_are_recognised_by_child_id(agents):  # noqa: F811
    """Manifests from before ``facing`` still give both views."""
    _define(agents, "eyes", "user")
    plain = [{k: v for k, v in c.items() if k != "facing"} for c in (BACK, FRONT)]
    node = _phone(agents, children=plain)
    assert _connect(agents, node, both=["eyes"]).status_code == 200
    assert _view(agents, "front") == ("camera-front", "")


@pytest.mark.parametrize(
    "change",
    [
        {"approval_state": registry.PENDING},
        {"approval_state": "disabled"},
        {"owner_user_id": None},
        {"state": "offline"},
    ],
)
def test_view_never_widens_access(phone, agents, change):  # noqa: F811
    """A camera that could not be used on its own is not a view."""
    _set(agents, _children(agents, phone)["camera-front"]["id"], **change)
    assert _view(agents, "front") == (None, "view_not_connected")
    assert _view(agents, "back") == ("camera-back", "")


def test_view_never_takes_another_owners_camera(phone, agents):  # noqa: F811
    """A row of the same Node owned by somebody else is ignored."""
    front = _children(agents, phone)["camera-front"]["id"]
    _set(agents, front, owner_user_id=agents.ids["bob"])
    assert _view(agents, "front") == (None, "view_not_connected")


def test_view_stays_on_the_same_node(agents):  # noqa: F811
    """A second phone of the same person does not supply the missing view."""
    _define(agents, "eyes", "user")
    second = _phone(agents, children=(FRONT,))
    assert _connect(agents, second, both=["eyes"]).status_code == 200
    first = _phone(agents, children=(BACK,))
    assert _connect(agents, first, both=["eyes"]).status_code == 200
    assert _view(agents, "front") == (None, "view_not_connected")


def test_view_uses_the_camera_own_grant_and_consent(phone, agents):  # noqa: F811
    """No capability, or consent ``never``, on that camera refuses the capture."""
    front = _children(agents, phone)["camera-front"]["id"]
    _set(agents, front, consent_policy="never")
    port = agents.call(actions.resolve, _turn(agents), "eyes", (), "front")
    with pytest.raises(DeviceError) as err:
        agents.call(actions.invoke, _turn(agents), port, "camera.snapshot", {})
    assert err.value.code == "permission_denied"
    _set(agents, front, granted_json=json.dumps({"capabilities": [], "events": []}))
    assert _view(agents, "front") == (None, "unsupported")


def test_a_company_camera_has_no_view(agents):  # noqa: F811
    """``view`` on a company port is refused, not ignored."""
    _define(agents, "gate", "company")
    _node, child = _device(agents, "boss")
    res = agents.client.put(
        f"/admin/devices/ports/{AGENT}/gate",
        headers=agents.h["boss"],
        json={"kind": "camera", "provided_by": "company", "device_id": child},
    )
    assert res.status_code == 200, res.text
    with pytest.raises(DeviceError) as err:
        agents.call(
            actions.resolve,
            _turn(agents, "boss"),
            "gate",
            ("camera.snapshot",),
            "front",
        )
    assert err.value.code == "unsupported"


def test_a_camera_switched_off_on_the_phone_says_so(phone, agents):  # noqa: F811
    """``unknown_target`` from the Node becomes words."""
    phone.handlers["camera.snapshot"] = lambda _p: {"adlError": "unknown_target"}
    _wait_online(agents, _online(phone))
    port = agents.call(actions.resolve, _turn(agents), "eyes", ())
    with pytest.raises(DeviceError) as err:
        agents.call(actions.invoke, _turn(agents), port, "camera.snapshot", {})
    assert err.value.code == "unknown_target"
    assert "switched off" in err.value.message


def test_silence_asks_to_look(phone, agents, monkeypatch):  # noqa: F811
    """A timeout while asking may only mean nobody answered on the device."""
    from src.devices.gateway import gateway

    async def silent(*_args, **_kwargs):
        raise DeviceError("timeout", 504, "The device did not answer in time")

    monkeypatch.setattr(gateway, "call", silent)
    port = agents.call(actions.resolve, _turn(agents), "eyes", ())
    with pytest.raises(DeviceError) as err:
        agents.call(actions.invoke, _turn(agents), port, "camera.snapshot", {})
    assert "waiting" in err.value.message and err.value.code == "timeout"


# --- vision -------------------------------------------------------------------------


def _answers(monkeypatch, *replies, reject_extra=False):
    """A fake model; returns the requests it got."""
    import litellm

    from src.devices import vision

    seen = []
    queue = list(replies)

    async def endpoint(_slug):
        return "http://llm", "hosted_vllm/qwen", "k", 5

    async def complete(**kwargs):
        seen.append(kwargs)
        if reject_extra and "extra_body" in kwargs:
            raise litellm.BadRequestError("unknown field", "qwen", "hosted_vllm")
        content, finish = queue.pop(0)
        choice = SimpleNamespace(
            message=SimpleNamespace(content=content), finish_reason=finish
        )
        return SimpleNamespace(choices=[choice])

    monkeypatch.setattr(vision, "_endpoint", endpoint)
    monkeypatch.setattr(litellm, "acompletion", complete)
    return seen


@pytest.mark.parametrize("first", [("", "length"), ("half", "length"), (None, "stop")])
def test_an_empty_or_cut_answer_is_asked_again(agents, monkeypatch, first):  # noqa: F811
    """One retry with more room, thinking off."""
    from src.devices import vision

    seen = _answers(monkeypatch, first, ("a dog", "stop"))
    assert agents.call(vision.describe, b"x", "image/jpeg", "what?", None) == "a dog"
    assert [c["max_tokens"] for c in seen] == [800, 4000]
    assert seen[0]["extra_body"]["enable_thinking"] is False


def test_a_refused_field_is_dropped(agents, monkeypatch):  # noqa: F811
    """Turning thinking off never costs the answer."""
    from src.devices import vision

    seen = _answers(monkeypatch, ("a dog", "stop"), reject_extra=True)
    assert agents.call(vision.describe, b"x", "image/jpeg", "what?", None) == "a dog"
    assert "extra_body" not in seen[-1]
