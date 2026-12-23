"""Stopping a turn during ``device_listen`` also stops the device."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from src.test.test_device_ports import MINE, _mic, agents  # noqa: F401 - fixture
from src.test.test_devices import AGENT, _define, env  # noqa: F401 - fixture
from src.test.turn_cancel_harness import make_pipeline, stop_during_tool

SESSION = "sess-stop"


@pytest.mark.parametrize("how", ["stop", "task"])
def test_stop_during_device_listen(agents, monkeypatch, how):  # noqa: F811
    from src.runtime.native_tools import device_tools

    monkeypatch.setenv("AION_LTM_EXTRACT", "0")
    # Bounds the damage when this test is run against the deadlock.
    monkeypatch.setattr(device_tools, "_TOOL_TIMEOUT_SEC", 4)
    node, child = _mic(agents, "alice")
    node.handlers["mic.record"] = lambda params: None  # still recording
    _define(agents, "ears", "user", kind="microphone")
    res = agents.client.put(
        f"{MINE}/ears", headers=agents.h["alice"], json={"device_id": child}
    )
    assert res.status_code == 200, res.text
    profile = SimpleNamespace(slug=AGENT, llm=None)
    tool = device_tools.build_device_listen_tool(SESSION, agents.ids["alice"], profile)
    pipeline = make_pipeline(monkeypatch, tool, SESSION, {"device": "ears"})

    async def turn():
        return await stop_during_tool(
            pipeline,
            lambda: node.calls,
            stop=(lambda task: task.cancel()) if how == "task" else None,
        )

    worst, second = agents.client.portal.call(turn)

    assert worst < 1.0, f"the loop was blocked for {worst:.1f}s"
    assert "all good" in second
    node.wait(lambda: node.cancelled)
    # A recording that arrives afterwards is refused.
    late = node.upload(
        b"RIFF$\x00\x00\x00WAVEfmt " + b"\x00" * 24, "audio/wav", "mic-1"
    )
    assert late.status_code == 409, late.text
    assert late.json()["detail"]["code"] == "request_cancelled"
