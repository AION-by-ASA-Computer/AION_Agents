"""Which device serves which port when a person connects a phone.

Covers the proposal (never one camera on two ports while another is free, the
designer's ``facing`` hint, the reason a port stays empty), the stored "both
cameras" choice, what gets approved, the candidate list and the refusal of
another person's device. See ``docs/devices/``.
"""

from __future__ import annotations

import pytest

from src.devices import actions, registry
from src.devices.errors import DeviceError
from src.test.test_device_ports import (  # noqa: F401 - fixtures
    MINE,
    _agent_list,
    _children,
    _code_of,
    _connect,
    _phone,
    agents,
    env,
)
from src.test.test_device_views import BACK, FRONT
from src.test.test_devices import AGENT, _define, _turn


def _ok(res) -> dict:
    assert res.status_code == 200, res.text
    return res.json()


def _mapping(env, who="alice") -> dict:  # noqa: F811
    """``{port: facing of the device it reaches}``."""
    (agent,) = _agent_list(env, who)["items"]
    return {
        p["name"]: p["connected"] and p["connected"]["facing"] for p in agent["ports"]
    }


def _approved(env, node) -> set:  # noqa: F811
    return {
        key
        for key, c in _children(env, node).items()
        if c["approval_state"] == registry.APPROVED
    }


@pytest.fixture()
def phone(agents):  # noqa: F811
    """A phone with a back and a front camera, not connected yet."""
    return _phone(agents, children=(BACK, FRONT))


def test_two_ports_get_two_cameras(phone, agents):  # noqa: F811
    """Without any hint the two ports never share a camera."""
    _define(agents, "eyes", "user")
    _define(agents, "second", "user")
    body = _ok(_connect(agents, phone))
    assert body["missing"] == [] and sorted(_mapping(agents).values()) == [
        "back",
        "front",
    ]


def test_the_facing_hint_guides_the_proposal(phone, agents):  # noqa: F811
    """The hint wins over the declaration order; the name is never read."""
    _define(agents, "a back", "user", facing="front")
    _define(agents, "b front", "user", facing="back")
    proposal = _ok(_connect(agents, phone, dry_run=True))
    assert _approved(agents, phone) == set()  # a proposal changes nothing
    _ok(_connect(agents, phone, ports=proposal["proposal"]))
    assert _mapping(agents) == {"a back": "front", "b front": "back"}


def test_the_same_camera_twice_only_on_purpose(phone, agents):  # noqa: F811
    """Explicit choices are followed; a new proposal would separate them."""
    _define(agents, "eyes", "user")
    _define(agents, "second", "user")
    back = _children(agents, phone)["camera-back"]["id"]
    _ok(_connect(agents, phone, ports={"eyes": back, "second": back}))
    assert _mapping(agents) == {"eyes": "back", "second": "back"}
    assert _approved(agents, phone) == {"camera-back"}
    _ok(_connect(agents, phone))
    assert sorted(_mapping(agents).values()) == ["back", "front"]


def test_three_ports_and_two_cameras(phone, agents):  # noqa: F811
    """The third port says why it stays empty."""
    for name in ("one", "three", "two"):
        _define(agents, name, "user")
    body = _ok(_connect(agents, phone))
    assert len(body["connected"]) == 2
    assert body["reasons"] == {body["missing"][0]: "no_free_device"}


def test_one_camera_port_approves_one_camera(phone, agents):  # noqa: F811
    """Only what is mapped is approved, unless both were chosen."""
    _define(agents, "eyes", "user", facing="front")
    _ok(_connect(agents, phone))
    assert _approved(agents, phone) == {"camera-front"}
    _ok(_connect(agents, phone, both=["eyes"]))
    assert _approved(agents, phone) == {"camera-front", "camera-back"}


def test_both_is_stored_and_kept(phone, agents):  # noqa: F811
    """Omitted keeps the choice for the same camera; an empty list drops it."""
    _define(agents, "eyes", "user")

    def both():
        (agent,) = _agent_list(agents)["items"]
        return agent["ports"][0]["connected"]["both"]

    _ok(_connect(agents, phone))
    assert both() is False  # what a binding from before means
    _ok(_connect(agents, phone, both=["eyes"]))
    _ok(_connect(agents, phone))
    assert both() is True
    _ok(_connect(agents, phone, both=[]))
    assert both() is False


def test_both_needs_a_single_camera_port(phone, agents):  # noqa: F811
    """With two camera ports each reaches its own device."""
    _define(agents, "eyes", "user")
    _define(agents, "second", "user")
    res = _connect(agents, phone, both=["eyes"])
    assert (res.status_code, _code_of(res)) == (422, "both_views_not_possible")
    _ok(_connect(agents, phone))
    device = _children(agents, phone)["camera-back"]["id"]
    res = agents.client.put(
        f"{MINE}/eyes",
        headers=agents.h["alice"],
        json={"device_id": device, "both_views": True},
    )
    assert (res.status_code, _code_of(res)) == (422, "both_views_not_possible")


def test_a_bound_port_cannot_reach_the_other_camera(phone, agents):  # noqa: F811
    """``view`` never moves a port that did not choose both."""
    _define(agents, "eyes", "user", facing="back")
    _ok(_connect(agents, phone, both=["eyes"]))
    _ok(_connect(agents, phone, both=[]))  # the front camera stays approved
    with pytest.raises(DeviceError) as err:
        agents.call(actions.resolve, _turn(agents), "eyes", (), "front")
    assert err.value.code == "unsupported"
    # A second camera port also takes ``view`` away from a port that had both.
    _ok(_connect(agents, phone, both=["eyes"]))
    _define(agents, "second", "user")
    with pytest.raises(DeviceError):
        agents.call(actions.resolve, _turn(agents), "eyes", (), "front")


def test_another_persons_device_is_refused(phone, agents):  # noqa: F811
    """Bob neither sees Alice's cameras nor can he map them."""
    _define(agents, "eyes", "user")
    mine = _children(agents, phone)["camera-back"]["id"]
    res = _connect(agents, phone, "bob", ports={"eyes": mine})
    assert res.status_code == 404
    res = agents.client.put(
        f"{MINE}/eyes", headers=agents.h["bob"], json={"device_id": mine}
    )
    assert res.status_code == 404
    items = _agent_list(agents, "bob")["items"]
    assert all(a["candidates"] == [] for a in items)


def test_candidates_list_every_camera(phone, agents):  # noqa: F811
    """What the person can choose from, with front or back."""
    _define(agents, "eyes", "user")
    (agent,) = _agent_list(agents)["items"]
    found = {(c["facing"], c["approved"], c["kind"]) for c in agent["candidates"]}
    assert found == {("back", False, "camera"), ("front", False, "camera")}
    assert agent["ports"][0]["facing"] is None


def test_facing_is_for_cameras_only(agents):  # noqa: F811
    """Any other kind, or value, is refused."""
    for body in (
        {"kind": "microphone", "facing": "front"},
        {"kind": "camera", "facing": "left"},
    ):
        res = agents.client.put(
            f"/admin/devices/ports/{AGENT}/x",
            headers=agents.h["boss"],
            json={"provided_by": "user", **body},
        )
        assert (res.status_code, _code_of(res)) == (422, "invalid_facing")
