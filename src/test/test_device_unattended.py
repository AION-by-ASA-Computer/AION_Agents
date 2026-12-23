"""Station mode: the person holding a phone switches the question off.

A personal node may declare ``unattended`` on a child. Covers what it changes
(``ask`` / ``session`` become ``station``), what stays stricter (``never``, the
port, the binding, company nodes), that it takes effect on a live connection in
both directions without a new approval, and what the views and the audit say.
See ``docs/devices/``.
"""

from __future__ import annotations

import json

import pytest

from src.devices import actions, consent, registry
from src.devices.errors import DeviceError
from src.test.device_fake_node import CAMERA
from src.test.test_device_ports import (  # noqa: F401 - fixtures
    _children,
    _connect,
    _phone,
    agents,
    env,
)
from src.test.test_device_views import _wait_online
from src.test.test_devices import _audit, _define, _turn

QUIET = {**CAMERA, "unattended": True}


@pytest.mark.parametrize(
    "device, phone, binding, port, expected",
    [
        ("ask", False, None, None, ("ask", "device")),
        ("ask", True, None, None, ("station", "phone")),
        ("session", True, None, None, ("station", "phone")),
        ("station", True, None, None, ("station", "device")),
        ("never", True, None, None, ("never", "device")),
        ("ask", True, "ask", None, ("ask", "binding")),
        ("ask", True, None, "session", ("session", "port")),
        ("ask", True, "never", "ask", ("never", "binding")),
        ("ask", True, "station", "station", ("station", "phone")),
        ("station", False, None, "ask", ("ask", "port")),
    ],
)
def test_the_one_rule(device, phone, binding, port, expected):
    """Phone only lifts a question; the binding and the port only tighten."""
    assert (
        consent.resolve(
            device, phone_unattended=phone, binding_policy=binding, port_min=port
        )
        == expected
    )


def _online_phone(agents, child=CAMERA):  # noqa: F811
    """A connected phone whose camera was approved by "Connect" (``ask``)."""
    _define(agents, "eyes", "user")
    node = _phone(agents, children=(dict(child),))
    assert _connect(agents, node).status_code == 200
    node.session()
    node.connect()
    _wait_online(agents, node)
    return node


def _declare(agents, node, unattended: bool):  # noqa: F811
    """The person flips the switch: new manifest on the open connection."""
    node.children = [dict(QUIET if unattended else CAMERA)]
    node.send({"jsonrpc": "2.0", "method": "notifications/com.aion-asa/device_changed"})

    async def stored():
        port = await actions.resolve(_turn(agents), "eyes", ())
        return registry.unattended(port.child)

    node.wait(lambda: agents.call(stored) is unattended)


def _capture(agents, attended=True):  # noqa: F811
    turn = _turn(agents, attended=attended)

    async def run():
        port = await actions.resolve(turn, "eyes", ("camera.snapshot",))
        await actions.invoke(turn, port, "camera.snapshot", {})

    agents.call(run)


def _sent(node) -> str:
    return node.calls[-1]["_meta"]["com.aion-asa/consent"]


def test_the_switch_works_on_a_live_connection_both_ways(agents):  # noqa: F811
    """No reconnect, no new approval, nothing gained; withdrawal is immediate."""
    node = _online_phone(agents)
    before = _children(agents, node)[CAMERA["id"]]
    _capture(agents)
    assert _sent(node) == "ask"

    _declare(agents, node, True)
    child = _children(agents, node)[CAMERA["id"]]
    assert child["effective_consent"] == {"policy": "station", "source": "phone"}
    assert child["consent_policy"] == "ask"  # the stored rule is untouched
    assert child["approval_state"] == "approved"
    assert child["granted_capabilities"] == before["granted_capabilities"]
    # Also a turn nobody watches, exactly as under ``station``.
    _capture(agents, attended=False)
    assert _sent(node) == "granted"
    payload = [p for op, p in _audit(agents) if op == "device.capture"][-1]
    payload = json.loads(payload)
    assert (payload["consent"], payload["consent_source"]) == ("granted", "phone")

    _declare(agents, node, False)
    _capture(agents)
    assert _sent(node) == "ask"
    with pytest.raises(DeviceError) as refused:
        _capture(agents, attended=False)
    assert refused.value.code == "user_declined"


def test_a_company_node_cannot_lift_the_question(agents):  # noqa: F811
    """The field is ignored where the policy is the administrator's."""
    node = _online_phone(agents, QUIET)

    async def company():
        port = await actions.resolve(_turn(agents), "eyes", ())
        port.child.owner_user_id = None
        return registry.child_consent(port.child)

    assert agents.call(company) == {"policy": "ask", "source": "device"}
    assert node.children[0]["unattended"] is True


def test_views_say_the_rule_and_why(agents):  # noqa: F811
    """Agent list and own bindings show the effective rule of the port."""
    node = _online_phone(agents, QUIET)

    def rules():
        agent = agents.client.get(
            "/v1/me/devices/agents", headers=agents.h["alice"]
        ).json()["items"][0]
        mine = agents.client.get(
            "/v1/me/devices/ports", headers=agents.h["alice"]
        ).json()["items"]
        return [agent["ports"][0]["effective_consent"], mine[0]["effective_consent"]]

    node.wait(lambda: rules() == [{"policy": "station", "source": "phone"}] * 2)
    _define(agents, "eyes", "user", consent_min="ask")
    assert rules() == [{"policy": "ask", "source": "port"}] * 2
