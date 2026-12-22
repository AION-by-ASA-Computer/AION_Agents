"""``device_watch``: a few seconds of a scene as pictures for the vision model.

Covers the burst round trip (frames saved together, sent in one request with
their times), who may watch (grant, consent, unattended rules), the single-photo
fallback, a model that cannot compare pictures, a stopped turn in the middle of
a burst, the media rate limit and the readiness check. See ``docs/devices/``.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.devices import actions, readiness, registry, vision, watch
from src.devices.errors import DeviceError
from src.test.device_fake_node import CAMERA, jpeg
from src.test.test_device_ports import (  # noqa: F401 - fixtures
    _children,
    _connect,
    _phone,
    agents,
    env,
)
from src.test.test_device_views import _set, _tools, _wait_online
from src.test.test_devices import _define, _turn

BURST = {**CAMERA, "capabilities": {"camera.snapshot": {}, "camera.burst": {}}}


def _burst(node, frames=3, **extra):
    """Handler: upload ``frames`` pictures and answer as ADL says."""

    def handle(params):
        target = params["arguments"]["target"]
        out = [
            {
                "mediaId": node.upload(jpeg(), target=target).json()["mediaId"],
                "offsetMs": i * 1000,
            }
            for i in range(frames)
        ]
        return {"frames": out, "seconds": frames - 1, "capturedAt": "x", **extra}

    return handle


@pytest.fixture()
def camera(agents, monkeypatch):  # noqa: F811
    """A connected phone camera that can burst, on the user port ``eyes``."""
    _define(agents, "eyes", "user")
    node = _phone(agents, children=(BURST,))
    assert _connect(agents, node).status_code == 200
    node.handlers["camera.burst"] = _burst(node)
    child = _children(agents, node)[BURST["id"]]["id"]
    # Tools are called outside a turn here, so nobody can be asked.
    _set(agents, child, consent_policy="station")
    node.session()
    node.connect()
    _wait_online(agents, node)

    async def yes(*_args):
        return True

    monkeypatch.setattr(readiness, "can_compare", yes)
    node.child = child
    return node


def _watch(env, **arguments):  # noqa: F811
    tool = _tools(env)["device_watch"]
    return json.loads(tool.function(question="what happens?", **arguments))


def _model(monkeypatch):
    """A fake vision model; returns the content of each request."""
    seen = []

    async def ask(content, system, provider):
        seen.append(content)
        return "a hand waves"

    monkeypatch.setattr(vision, "ask", ask)
    return seen


def test_watching_sends_all_frames_in_one_request(camera, agents, monkeypatch):  # noqa: F811
    """One burst, one model call, times in order, pictures in one folder."""
    seen = _model(monkeypatch)
    out = _watch(agents, seconds=8)
    assert out.get("answer") == "a hand waves", out
    assert (out["frames"], out["seconds"]) == (3, 2.0) and "partial" not in out
    assert len({str(Path(p).parent) for p in out["files"]}) == 1
    (content,) = seen
    times = [c["text"] for c in content if c.get("text", "").startswith("t=")]
    assert times == ["t=0.0s", "t=1.0s", "t=2.0s"]
    assert sum(c["type"] == "image_url" for c in content) == 3
    sent = camera.calls[-1]["arguments"]
    assert (sent["seconds"], sent["count"], sent["maxWidth"]) == (8, 8, 768)


@pytest.mark.parametrize("asked, sent", [(1, (2, 6)), (99, (15, 15))])
def test_duration_and_count_are_bounded(camera, agents, monkeypatch, asked, sent):  # noqa: F811
    """A phone watches 2 to 15 seconds, 6 to 16 pictures."""
    _model(monkeypatch)
    _watch(agents, seconds=asked)
    arguments = camera.calls[-1]["arguments"]
    assert (arguments["seconds"], arguments["count"]) == sent


def test_partial_and_black_are_passed_on(camera, agents, monkeypatch):  # noqa: F811
    """A burst stopped on the device still answers, and says so."""
    _model(monkeypatch)
    camera.handlers["camera.burst"] = _burst(
        camera, 2, partial=True, warning="picture_black"
    )
    out = _watch(agents)
    assert out["partial"] is True and out["warning"] == "picture_black", out


@pytest.mark.parametrize(
    "answer",
    [
        {"frames": []},
        {"frames": [{"mediaId": "x", "offsetMs": 0}] * 2},
        {"frames": [{"mediaId": "med_no", "offsetMs": 0}, {"mediaId": 3}]},
    ],
)
def test_a_bad_burst_answer_is_refused(camera, agents, monkeypatch, answer):  # noqa: F811
    """The Node is not trusted with the shape, nor with someone else's media."""
    seen = _model(monkeypatch)
    camera.handlers["camera.burst"] = lambda _p: answer
    assert _watch(agents)["ok"] is False and not seen


def test_the_declared_limits_are_respected(agents, monkeypatch):  # noqa: F811
    """A camera that takes shorter bursts is not asked for more."""
    short = {"maxSeconds": 4, "maxCount": 3}
    spec = {**BURST, "capabilities": {**BURST["capabilities"], "camera.burst": short}}
    _define(agents, "eyes", "user")
    node = _phone(agents, children=(spec,))
    assert _connect(agents, node).status_code == 200
    node.handlers["camera.burst"] = _burst(node)
    _set(agents, _children(agents, node)[spec["id"]]["id"], consent_policy="station")
    node.session()
    node.connect()
    _wait_online(agents, node)

    async def yes(*_args):
        return True

    monkeypatch.setattr(readiness, "can_compare", yes)
    _model(monkeypatch)
    assert _watch(agents, seconds=12)["ok"] is True
    (asked,) = [
        p for p in (c.get("params") or c for c in node.calls) if "count" in str(p)
    ]
    assert "'seconds': 4" in str(asked) and "'count': 3" in str(asked), asked


def test_an_earlier_approval_does_not_gain_watching(camera, agents):  # noqa: F811
    """Granted a photo only: refused, and single photos do not stand in."""
    granted = {"capabilities": ["camera.snapshot"], "events": []}
    _set(agents, camera.child, granted_json=json.dumps(granted))
    before = len(camera.calls)
    out = _watch(agents)
    assert out["error"] == "unsupported" and "allowed" in out["message"], out
    assert len(camera.calls) == before


def test_connect_grants_watching_to_a_new_camera(camera, agents):  # noqa: F811
    """Connecting a new phone includes the burst."""
    child = _children(agents, camera)[BURST["id"]]
    assert child["granted_capabilities"] == ["camera.burst", "camera.snapshot"]


def test_unattended_and_never_refuse_before_the_node(camera, agents):  # noqa: F811
    """The same consent rules as a photo."""
    before = len(camera.calls)
    _set(agents, camera.child, consent_policy="ask")
    assert _watch(agents)["error"] == "user_declined"
    _set(agents, camera.child, consent_policy="never")
    assert _watch(agents)["error"] == "permission_denied"
    assert len(camera.calls) == before


def test_single_photos_only_where_nobody_is_asked(agents, monkeypatch):  # noqa: F811
    """No ``camera.burst``: repeated photos under ``station``, else not supported."""
    _define(agents, "eyes", "user")
    node = _phone(agents, children=(CAMERA,))
    assert _connect(agents, node).status_code == 200
    child = _children(agents, node)[CAMERA["id"]]["id"]
    port = agents.call(actions.resolve, _turn(agents), "eyes", ())
    with pytest.raises(DeviceError) as err:
        watch.check(port)
    assert err.value.code == "unsupported"
    _set(agents, child, consent_policy="station")
    node.session()
    node.connect()
    _wait_online(agents, node)
    _model(monkeypatch)

    async def yes(*_args):
        return True

    async def no_wait(_seconds):
        return None

    monkeypatch.setattr(readiness, "can_compare", yes)
    monkeypatch.setattr(watch.asyncio, "sleep", no_wait)
    out = _watch(agents, seconds=6)
    assert out.get("frames") == 6, out
    assert [c["name"] for c in node.calls] == ["camera.snapshot"] * 6


def test_a_model_that_cannot_compare_records_nothing(camera, agents, monkeypatch):  # noqa: F811
    """Asked before the capture."""

    async def no(*_args):
        return False

    monkeypatch.setattr(readiness, "can_compare", no)
    before = len(camera.calls)
    assert _watch(agents)["error"] == "watching_unavailable"
    assert len(camera.calls) == before


def test_a_long_burst_costs_one_upload_of_the_limit(camera, agents, monkeypatch):  # noqa: F811
    """Its pictures are free only while it runs and only as many as asked."""
    from src.api.v1 import devices as node_api

    hits = []

    async def count(bucket, limit):
        hits.append(bucket)

    monkeypatch.setattr(node_api, "_limit", count)
    _model(monkeypatch)
    camera.handlers["camera.burst"] = _burst(camera, 8)
    assert _watch(agents, seconds=8)["frames"] == 8
    assert len([h for h in hits if h.startswith("devmedia:")]) == 1
    camera.upload(jpeg(), target=BURST["id"])
    assert len([h for h in hits if h.startswith("devmedia:")]) == 2


# --- readiness ----------------------------------------------------------------------


def _answers(monkeypatch, *replies):
    queue, seen = list(replies), []

    async def ask(content, system, provider):
        seen.append(content)
        return queue.pop(0)

    async def endpoint(_slug):
        return "http://llm", "hosted_vllm/qwen", "k", 5

    monkeypatch.setattr(vision, "ask", ask)
    monkeypatch.setattr(vision, "_endpoint", endpoint)
    return seen


@pytest.mark.parametrize(
    "reply, expected", [("red, blue", True), ("Blue then red", False), ("red", False)]
)
def test_the_compare_test_needs_both_in_order(agents, monkeypatch, reply, expected):  # noqa: F811
    """Tried once before the first watch, then remembered."""
    _define(agents, "eyes", "user")
    agents.client.put(
        "/admin/device-settings", headers=agents.h["boss"], json={"enabled": True}
    )
    seen = _answers(monkeypatch, reply)
    for _ in range(2):
        assert agents.call(readiness.can_compare, "default", None) is expected
    assert len(seen) == 1


def test_stopping_in_the_middle_of_a_burst(camera, agents):  # noqa: F811
    """The Node is told, and pictures it sends afterwards are refused."""
    uploaded = []

    def half(params):
        res = camera.upload(jpeg(), target=params["arguments"]["target"])
        uploaded.append(res.status_code)
        return None  # still taking the others

    camera.handlers["camera.burst"] = half

    async def stop_midway():
        port = await actions.resolve(_turn(agents), "eyes", ())
        task = asyncio.ensure_future(watch.capture(_turn(agents), port, 8))
        while not uploaded:
            await asyncio.sleep(0.02)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    agents.call(stop_midway)
    camera.wait(lambda: camera.cancelled)
    late = camera.upload(jpeg(), target=BURST["id"])
    assert uploaded == [200]
    assert (late.status_code, late.json()["detail"]["code"]) == (
        409,
        "request_cancelled",
    )


# --- servers that take few pictures --------------------------------------------------


def _few_pictures(monkeypatch, limit):
    """A server refusing requests with more than ``limit`` pictures."""
    import litellm

    sent = []

    async def acompletion(**request):
        content = request["messages"][1]["content"]
        count = sum(c["type"] == "image_url" for c in content)
        sent.append([c["text"] for c in content if c.get("text", "").startswith("t=")])
        if count > limit:
            raise litellm.BadRequestError(
                f"at most {limit} images", model="m", llm_provider="openai"
            )
        choice = SimpleNamespace(
            message=SimpleNamespace(content="a hand waves"), finish_reason="stop"
        )
        return SimpleNamespace(choices=[choice])

    async def endpoint(_slug):
        return "http://llm", "anthropic/model", "k", 5

    monkeypatch.setattr(litellm, "acompletion", acompletion)
    monkeypatch.setattr(vision, "_endpoint", endpoint)
    monkeypatch.setattr(vision, "_limited", {})
    return sent


def _describe(count):
    frames = [(float(i), jpeg(), "image/jpeg") for i in range(count)]
    return asyncio.run(vision.describe_frames(frames, "Scene.", "what?", None, side=64))


def test_a_refused_request_is_retried_with_four_pictures_and_remembered(monkeypatch):
    """First and last kept, with their times; next time only four are sent."""
    sent = _few_pictures(monkeypatch, 4)
    assert _describe(8) == ("a hand waves", 4)
    assert sent[-1] == ["t=0.0s", "t=2.0s", "t=5.0s", "t=7.0s"]
    assert len(sent) == 2
    assert _describe(8) == ("a hand waves", 4)
    assert len(sent) == 3


def test_a_server_that_refuses_four_too_is_an_error_and_not_remembered(monkeypatch):
    """Today's error; the next watch tries everything again."""
    sent = _few_pictures(monkeypatch, 1)
    with pytest.raises(DeviceError) as err:
        _describe(8)
    assert err.value.code == "vision_unavailable"
    assert [len(s) for s in sent] == [8, 4]
    assert vision._limited == {}


def test_the_agent_is_told_how_many_pictures_were_compared(camera, agents, monkeypatch):  # noqa: F811
    """Eight taken and saved, four looked at."""
    camera.handlers["camera.burst"] = _burst(camera, frames=8)
    _few_pictures(monkeypatch, 4)
    out = _watch(agents, seconds=8)
    assert (out["frames"], out["frames_compared"], len(out["files"])) == (8, 4, 8), out
