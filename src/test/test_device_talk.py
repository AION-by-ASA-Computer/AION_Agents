"""Talk to the agent: turns started from a paired personal node.

Drives the real node endpoints with the fake Node of the device tests. The
speech engine and the agent are faked; pairing, permissions, ports, media,
conversations and the headless turn are real.
"""

from __future__ import annotations

import hashlib
import io
import json
import threading
import time
import wave
from types import SimpleNamespace
from typing import Any, Dict, List

import pytest

from src.devices import talk
from src.devices.gateway import gateway
from src.devices import turn as device_turn
from src.test.device_fake_node import FakeNode, jpeg
from src.test.test_devices import (  # noqa: F401 - ``env`` is a fixture
    AGENT,
    _allow,
    _approve_child,
    _approved_node,
    _audit,
    _bind,
    _online_node,
    _turn,
    env,
)

OTHER_AGENT = "other_agent"
PRIVATE_AGENT = "usr_alice_helper"
MIC = {
    "id": "mic-1",
    "class": "microphone",
    "label": "Phone microphone",
    "bus": "usb",
    "stableId": "serial",
    "state": "online",
    "capabilities": {"mic.record": {}},
    "events": [],
    "indicator": "screen",
}
SAID = "what is on my calendar"
ANSWER = "You have one meeting."


def wav(seconds: float = 1.0) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as clip:
        clip.setnchannels(1)
        clip.setsampwidth(2)
        clip.setframerate(16000)
        clip.writeframes(b"\x00\x01" * int(16000 * seconds))
    return out.getvalue()


@pytest.fixture()
def fakes(env, monkeypatch):  # noqa: F811
    """Fake speech engine and agent. ``release`` holds the agent's answer and
    ``heard`` holds the transcription until the test lets them go."""
    import asyncio

    from src.agent_profile import profile_manager
    from src.api.v1 import device_talk as api
    from src.runtime import headless_turn
    from src.runtime.context import clear_context, set_context
    from src.tools import audio_transcribe as stt

    state = SimpleNamespace(
        said=SAID,
        chunks=[{"type": "final", "text": ANSWER}],
        release=threading.Event(),
        heard=threading.Event(),
        runs=[],
        transcribed=0,
        languages=[],
    )
    state.release.set()
    state.heard.set()

    async def wait(gate: threading.Event) -> None:
        while not gate.is_set():
            await asyncio.sleep(0.01)

    async def transcribe_chunk(_pcm, language):
        state.transcribed += 1
        state.languages.append(language)
        await wait(state.heard)
        segments = [(0.0, 1.0, state.said)] if state.said else []
        return stt.ChunkResult(segments=segments)

    async def fake_get_agent(profile: str, **_kw: Any):
        return object(), profile

    class FakePipeline:
        def __init__(self, **kw: Any) -> None:
            self.session_id = kw["session_id"]
            self.user_id = kw["user_id"]

        async def run_stream(self, prompt: str, **kw: Any):
            # As the real pipeline does around the agent.
            set_context(
                self.session_id,
                None,
                None,
                None,
                message_source=kw["message_source"],
            )
            state.runs.append(
                {
                    "prompt": prompt,
                    "session_id": self.session_id,
                    "user_id": self.user_id,
                    "message_source": kw["message_source"],
                    "attended_node": device_turn.attended_node(),
                    "attended": device_turn.turn_is_attended(),
                }
            )
            clear_context()
            await wait(state.release)
            for chunk in state.chunks:
                yield chunk

    profiles = {
        slug: SimpleNamespace(slug=slug, name=slug.replace("_", " ").title())
        for slug in (AGENT, OTHER_AGENT, PRIVATE_AGENT)
    }
    monkeypatch.setattr(profile_manager, "get_profile", profiles.get)
    monkeypatch.setattr(profile_manager, "load_all_if_stale", lambda **_kw: None)
    monkeypatch.setattr(headless_turn, "get_agent", fake_get_agent)
    monkeypatch.setattr(headless_turn, "AgentPipeline", FakePipeline)
    monkeypatch.setattr(stt, "is_remote_stt_enabled", lambda: True)
    monkeypatch.setattr(
        stt,
        "build_engine_from_env",
        lambda *_a: stt.SttEngine("fake", "fake", 60.0, transcribe_chunk),
    )
    for limit in ("START_LIMIT", "READ_LIMIT", "STOP_LIMIT"):
        monkeypatch.setattr(api, limit, (10_000, 60))
    monkeypatch.setattr(talk, "WATCH_INTERVAL_SEC", 0.05)
    monkeypatch.setattr(talk, "STOP_GRACE_SEC", 0.5)
    talk.reset_state()
    yield state
    state.release.set()
    state.heard.set()
    env.call(talk.shutdown)


def _define(env, agent=AGENT, port="voice", **body):  # noqa: F811
    """Declare a port of an agent; a private agent is declared by its owner."""
    fields = {"kind": "microphone", "provided_by": "user", **body}
    if agent.startswith("usr_"):
        url, who = f"/v1/me/devices/agents/{agent}/ports/{port}", "alice"
    else:
        url, who = f"/admin/devices/ports/{agent}/{port}", "boss"
    res = env.client.put(url, headers=env.h[who], json=fields)
    assert res.status_code == 200, res.text


def _phone(env, who="alice", agent=AGENT, port="voice") -> FakeNode:  # noqa: F811
    """A personal node whose microphone is connected to ``agent``."""
    node = _approved_node(env, who, children=[dict(MIC)])
    child = _approve_child(
        env, node, who, capabilities=["mic.record"], events=[], name="Mic"
    )
    _define(env, agent, port)
    res = env.client.put(
        f"/v1/me/devices/ports/{agent}/{port}",
        headers=env.h[who],
        json={"device_id": child},
    )
    assert res.status_code == 200, res.text
    node.child_row_id = child
    assert node.session().status_code == 200
    return node


def _h(node: FakeNode) -> Dict[str, str]:
    return {"Authorization": f"Bearer {node.ticket}"}


def _upload(node: FakeNode, data: bytes, *, mime="audio/wav", target="mic-1", **extra):
    """An upload as the phone page makes it; ``extra`` adds or removes headers."""
    headers = {
        "Authorization": f"Bearer {node.ticket}",
        "Content-Type": mime,
        "X-ADL-SHA256": hashlib.sha256(data).hexdigest(),
        "X-ADL-Target": target,
        "X-ADL-Purpose": "talk",
        **extra,
    }
    headers = {k: v for k, v in headers.items() if v is not None}
    return node.client.post("/v1/devices/media", headers=headers, content=data)


def _cancelled_call(node: FakeNode, child: str = "mic-1") -> None:
    """As after a stopped tool call on this child."""
    gateway._abandoned[(node.node_id, child)] = time.monotonic() + 60


def _record(node: FakeNode, seconds: float = 1.0, **extra) -> str:
    res = _upload(node, wav(seconds), **extra)
    assert res.status_code == 200, res.text
    return res.json()["mediaId"]


def _start(env, node, agent=AGENT, media_id=None, **body):  # noqa: F811
    return env.client.post(
        "/v1/devices/talk",
        headers=_h(node),
        json={"agent": agent, "mediaId": media_id or _record(node), **body},
    )


def _read(env, node, turn_id):  # noqa: F811
    return env.client.get(f"/v1/devices/talk/{turn_id}", headers=_h(node))


def _until(check, timeout: float = 5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        value = check()
        if value:
            return value
        time.sleep(0.02)
    raise AssertionError("timed out")


def _final(env, node, turn_id) -> Dict[str, Any]:  # noqa: F811
    def ended():
        body = _read(env, node, turn_id).json()
        return body if body["state"] in ("done", "error") else None

    return _until(ended)


def _code_of(res) -> tuple:
    return res.status_code, res.json()["detail"]["code"]


def _recordings(env) -> List[str]:  # noqa: F811
    """Audio files and rows still kept."""

    async def rows():
        from sqlalchemy import select

        from src.data.engine import get_async_session_maker
        from src.data.models import DeviceMedia
        from src.devices import media

        async with get_async_session_maker()() as session:
            found = (await session.execute(select(DeviceMedia))).scalars().all()
        folder = media.media_dir("default")
        files = [p.name for p in folder.glob("*")] if folder.exists() else []
        return [r.id for r in found] + files

    return env.call(rows)


def _active(env, conversation_id):  # noqa: F811
    from src.api.v1.chat import _background_runs
    from src.runtime.redis_client import redis_get_stream_active

    flag = env.call(redis_get_stream_active, conversation_id)
    return flag is not None or conversation_id in _background_runs


def _conversation(env, conversation_id):  # noqa: F811
    async def read():
        from src.data.engine import get_async_session_maker
        from src.data.models import Conversation

        async with get_async_session_maker()() as session:
            return await session.get(Conversation, conversation_id)

    return env.call(read)


def _waiting_turn(env, fakes, node) -> Dict[str, str]:  # noqa: F811
    """A turn whose agent has not answered yet."""
    fakes.release.clear()
    ids = _start(env, node).json()
    _until(lambda: fakes.runs)
    return ids


def test_happy_path(env, fakes):  # noqa: F811
    """Recording -> transcript -> answer; a normal conversation of the owner,
    an attended turn for this node, no audio left, nothing said in the audit."""
    node = _phone(env)

    overview = env.client.get("/v1/devices/talk", headers=_h(node)).json()
    assert overview == {
        "available": True,
        "agents": [
            {
                "slug": AGENT,
                "name": "Aion Std",
                "available": True,
                "transcription": "server",
            }
        ],
    }
    res = _start(env, node)
    assert res.status_code == 202, res.text
    ids = res.json()
    body = _final(env, node, ids["turnId"])

    assert body == {"state": "done", "transcript": SAID, "text": ANSWER}
    run = fakes.runs[0]
    assert run["prompt"] == SAID and run["user_id"] == "alice"
    assert run["message_source"] == "device_voice"
    assert run["attended_node"] == node.node_id and run["attended"] is False
    conv = _conversation(env, ids["conversationId"])
    assert (conv.user_id, conv.profile_slug, conv.title) == ("alice", AGENT, SAID)
    assert json.loads(conv.metadata_json) == {
        "source": "device_voice",
        "device_node_id": node.node_id,
    }
    assert _recordings(env) == []
    assert not _active(env, ids["conversationId"])
    audit = _audit(env)
    assert "device.talk" in [op for op, _ in audit]
    assert not any(SAID in p or ANSWER in p for _, p in audit)


@pytest.mark.parametrize(
    "configured,expected", [("it", "it"), ("de", "de"), ("auto", None)]
)
def test_transcribes_in_the_configured_language(
    env,  # noqa: F811
    fakes,
    monkeypatch,
    configured,
    expected,
):
    """The engine gets ``AION_STT_LANGUAGE``; it only detects when told to."""
    monkeypatch.setenv("AION_STT_LANGUAGE", configured)
    node = _phone(env)

    ids = _start(env, node).json()
    assert _final(env, node, ids["turnId"])["state"] == "done"

    assert fakes.languages == [expected]


def test_marked_recording_is_accepted_after_a_stopped_call(env, fakes):  # noqa: F811
    node = _phone(env)
    _cancelled_call(node)

    for purpose in (None, "other"):
        res = _upload(node, wav(), **{"X-ADL-Purpose": purpose})
        assert _code_of(res) == (409, "request_cancelled")
    res = _start(env, node)
    assert res.status_code == 202, res.text
    assert _final(env, node, res.json()["turnId"])["state"] == "done"


def test_marked_recording_is_only_for_talking(env, fakes):  # noqa: F811
    """Tools, port tests and downloads do not see it."""
    from src.devices import media

    node = _phone(env)
    media_id = _record(node)

    assert env.call(media.get_media, media_id, "default") is None
    res = env.client.get(f"/v1/me/devices/media/{media_id}", headers=env.h["alice"])
    assert res.status_code == 404
    assert _start(env, node, media_id=media_id).status_code == 202


def test_unmarked_recording_is_refused_after_a_stopped_call(env, fakes):  # noqa: F811
    """Uploaded before the call was stopped, it may still be that call's."""
    node = _phone(env)
    media_id = _record(node, **{"X-ADL-Purpose": None})
    _cancelled_call(node)

    res = _start(env, node, media_id=media_id)
    assert _code_of(res) == (409, "request_cancelled")


def test_who_may_mark_a_recording(env, fakes):  # noqa: F811
    """Only audio from a personal microphone; otherwise the header is ignored."""
    node = _phone(env)
    company = _approved_node(env, "boss", children=[dict(MIC)])
    _approve_child(env, company, "boss", capabilities=["mic.record"], events=[])
    assert company.session().status_code == 200
    _cancelled_call(company)
    res = _upload(company, wav())
    assert _code_of(res) == (409, "request_cancelled")

    _cancelled_call(node)
    picture = _upload(node, jpeg(), mime="image/jpeg")
    assert _code_of(picture) == (409, "request_cancelled")


def test_browser_may_send_the_purpose_header(env):  # noqa: F811
    res = env.client.options(
        "/v1/devices/media",
        headers={
            "Origin": "http://localhost:8003",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "authorization,x-adl-purpose",
        },
    )
    assert res.status_code == 200, res.text
    assert "x-adl-purpose" in res.headers["access-control-allow-headers"].lower()


def test_attended_only_for_devices_of_the_speaking_node(env, fakes):  # noqa: F811
    """A capture that asks for consent is possible on the node that started the
    turn and refused, as unattended, on any other."""
    from src.devices import actions
    from src.devices.errors import DeviceError

    node, _ = _online_node(env)

    async def snapshot(node_id):
        turn = actions.Turn("sess-v", env.ids["alice"], AGENT, False, node_id)
        port = await actions.resolve(turn, "door", ("camera.snapshot",))
        await actions.invoke(turn, port, "camera.snapshot", {})

    env.call(snapshot, node.node_id)
    assert node.calls[-1]["_meta"]["com.aion-asa/consent"] == "ask"
    with pytest.raises(DeviceError) as refused:
        env.call(snapshot, "another-node")
    assert refused.value.code == "user_declined"
    assert not _turn(env, attended=False).attended_for(node.node_id)


def test_refusals_at_start(env, fakes, monkeypatch):  # noqa: F811
    """Each thing checked at start has a stable code and starts nothing."""
    node = _phone(env)
    media_id = _record(node)

    def refusal(**kw):
        return _code_of(_start(env, node, media_id=kw.pop("media", media_id), **kw))

    assert refusal(agent=OTHER_AGENT) == (403, "agent_not_available")
    assert refusal(agent="nope") == (403, "agent_not_available")
    assert refusal(media="med_missing") == (404, "media_not_found")

    from src.tools import audio_transcribe as stt

    with monkeypatch.context() as patch:
        patch.setattr(stt, "transcription_ready", lambda: False)
        assert refusal() == (503, "transcription_unavailable")
        overview = env.client.get("/v1/devices/talk", headers=_h(node)).json()
        assert overview["reason"] == "transcription_unavailable"
        assert overview["available"] is False

    _personal_kinds(env, [])
    assert refusal() == (403, "personal_devices_disabled")
    _personal_kinds(env, ["camera", "microphone"])

    env.call(
        _allow,
        env.ids["alice"],
        {"chat_feature": {"allow": ["devices"]}, "profile": {"allow": [OTHER_AGENT]}},
    )
    assert refusal() == (403, "agent_not_available")

    env.call(
        _allow,
        env.ids["alice"],
        {"chat_feature": {"deny": ["devices"]}, "profile": {"allow": [AGENT]}},
    )
    assert refusal() == (403, "feature_not_allowed")
    overview = env.client.get("/v1/devices/talk", headers=_h(node)).json()
    assert overview == {"available": False, "reason": "disabled", "agents": []}

    # Chat logins are not accepted here.
    res = env.client.get("/v1/devices/talk", headers=env.h["alice"])
    assert res.status_code == 401
    assert fakes.runs == [] and fakes.transcribed == 0


def test_private_agent_of_somebody_else_and_company_node(env, fakes):  # noqa: F811
    """A private agent of another user is refused even with a binding in place;
    a company node cannot talk."""
    from src.agent_profile import profile_manager

    node = _phone(env)
    profile_manager._private_owner[AGENT] = env.ids["bob"]
    try:
        assert _code_of(_start(env, node)) == (403, "agent_not_available")
    finally:
        del profile_manager._private_owner[AGENT]

    company = _approved_node(env, "boss", children=[dict(MIC)])
    assert company.session().status_code == 200
    res = env.client.get("/v1/devices/talk", headers=_h(company))
    assert _code_of(res) == (403, "personal_device_required")


def test_revoked_node_cannot_talk(env, fakes):  # noqa: F811
    node = _phone(env)
    media_id = _record(node)
    env.client.post(f"/v1/me/devices/{node.node_id}/revoke", headers=env.h["alice"])

    res = _start(env, node, media_id=media_id)

    assert _code_of(res) == (401, "invalid_ticket")
    assert fakes.runs == []


def test_another_nodes_turn_and_recording_do_not_exist(env, fakes):  # noqa: F811
    """Reading, stopping and using recordings are limited to the own node."""
    alice = _phone(env)
    bob = _phone(env, "bob")
    ids = _start(env, alice).json()
    _final(env, alice, ids["turnId"])

    assert _code_of(_read(env, bob, ids["turnId"])) == (404, "turn_not_found")
    res = env.client.post(f"/v1/devices/talk/{ids['turnId']}/stop", headers=_h(bob))
    assert _code_of(res) == (404, "turn_not_found")
    res = _start(env, bob, media_id=_record(alice))
    assert _code_of(res) == (404, "media_not_found")


def test_conversation_is_continued_only_by_its_node_and_agent(
    env,  # noqa: F811
    fakes,
):
    """Another user's, another node's, another agent's or an unknown
    conversation gets a new one instead."""
    phone = _phone(env)
    tablet = _phone(env, port="tablet")
    bob = _phone(env, "bob")

    def talk_once(node, **body):
        ids = _start(env, node, **body).json()
        assert _final(env, node, ids["turnId"])["state"] == "done"
        return ids["conversationId"]

    first = talk_once(phone)
    assert talk_once(phone, conversationId=first) == first
    assert talk_once(bob, conversationId=first) != first
    assert talk_once(tablet, conversationId=first) != first
    assert talk_once(phone, conversationId="not-a-conversation") != (
        "not-a-conversation"
    )
    env.call(
        _allow,
        env.ids["alice"],
        {
            "chat_feature": {"allow": ["devices"]},
            "profile": {"allow": [AGENT, OTHER_AGENT]},
        },
    )
    _define(env, OTHER_AGENT)
    res = env.client.put(
        f"/v1/me/devices/ports/{OTHER_AGENT}/voice",
        headers=env.h["alice"],
        json={"device_id": phone.child_row_id},
    )
    assert res.status_code == 200, res.text
    assert talk_once(phone, agent=OTHER_AGENT, conversationId=first) != first


def test_one_turn_at_a_time_per_node(env, fakes):  # noqa: F811
    node = _phone(env)
    ids = _waiting_turn(env, fakes, node)
    media_id = _record(node)

    assert _code_of(_start(env, node, media_id=media_id)) == (409, "capability_busy")

    fakes.release.set()
    assert _final(env, node, ids["turnId"])["state"] == "done"
    assert _start(env, node, media_id=media_id).status_code == 202


def test_stop_while_answering(env, fakes):  # noqa: F811
    node = _phone(env)
    ids = _waiting_turn(env, fakes, node)
    assert _active(env, ids["conversationId"])

    res = env.client.post(f"/v1/devices/talk/{ids['turnId']}/stop", headers=_h(node))

    assert res.json() == {
        "state": "error",
        "transcript": SAID,
        "error": {"code": "stopped"},
    }
    assert not _active(env, ids["conversationId"])
    fakes.release.set()
    assert _start(env, node).status_code == 202


def test_stop_while_transcribing_deletes_the_audio(env, fakes):  # noqa: F811
    """The turn ends at once; the recording goes when the engine lets go."""
    node = _phone(env)
    fakes.heard.clear()
    ids = _start(env, node).json()
    _until(lambda: fakes.transcribed)

    res = env.client.post(f"/v1/devices/talk/{ids['turnId']}/stop", headers=_h(node))

    assert res.json() == {"state": "error", "error": {"code": "stopped"}}
    fakes.heard.set()
    _until(lambda: _recordings(env) == [])
    assert fakes.runs == []
    assert _conversation(env, ids["conversationId"]) is None


def _personal_kinds(env, kinds):  # noqa: F811
    res = env.client.put(
        "/admin/device-settings",
        headers=env.h["boss"],
        json={"personal_kinds": kinds},
    )
    assert res.status_code == 200, res.text


# How an admin can take the microphone port away, and the code each one gives.
_PORT_CHANGES = {
    "company": "agent_not_available",
    "kind": "agent_not_available",
    "deleted": "agent_not_available",
    "kind_disallowed": "personal_devices_disabled",
}


def _change_port(env, change):  # noqa: F811
    if change == "company":
        _define(env, provided_by="company")
    elif change == "kind":
        _define(env, kind="camera")
    elif change == "deleted":
        res = env.client.delete(
            f"/admin/devices/ports/{AGENT}/voice", headers=env.h["boss"]
        )
        assert res.status_code == 200, res.text
    else:
        _personal_kinds(env, ["camera"])


def _keep_binding(monkeypatch):
    """Leave the old connection in the table when its definition changes, so
    that only the check made at use time can refuse it."""
    from src.devices import ports

    monkeypatch.setattr(ports, "fits", lambda *_a: True)


@pytest.mark.parametrize("change", sorted(_PORT_CHANGES))
def test_port_changed_before_the_start(env, fakes, change):  # noqa: F811
    """A connection that no longer matches its definition cannot talk."""
    node = _phone(env)
    media_id = _record(node)
    _change_port(env, change)

    res = _start(env, node, media_id=media_id)
    assert _code_of(res) == (403, _PORT_CHANGES[change])
    overview = env.client.get("/v1/devices/talk", headers=_h(node)).json()
    assert overview["agents"] == []
    assert fakes.runs == [] and fakes.transcribed == 0


@pytest.mark.parametrize("change", ["company", "kind", "deleted"])
def test_stale_connection_is_not_enough(env, fakes, monkeypatch, change):  # noqa: F811
    """The definition is checked at use time, not only when it is saved."""
    node = _phone(env)
    media_id = _record(node)
    with monkeypatch.context() as patch:
        _keep_binding(patch)
        if change == "deleted":
            _delete_definition_only(env)
        else:
            _change_port(env, change)

    res = _start(env, node, media_id=media_id)
    assert _code_of(res) == (403, "agent_not_available")


def _delete_definition_only(env):  # noqa: F811
    async def remove():
        from sqlalchemy import delete

        from src.data.engine import get_async_session_maker
        from src.data.models import DevicePort

        async with get_async_session_maker()() as session:
            await session.execute(delete(DevicePort))
            await session.commit()

    env.call(remove)


@pytest.mark.parametrize("change", sorted(_PORT_CHANGES))
def test_port_changed_during_a_turn_stops_it(env, fakes, change):  # noqa: F811
    node = _phone(env)
    ids = _waiting_turn(env, fakes, node)

    _change_port(env, change)

    _until(lambda: talk._turns[ids["turnId"]].state == "error")
    assert talk._turns[ids["turnId"]].error == _PORT_CHANGES[change]
    _until(lambda: not _active(env, ids["conversationId"]))
    assert node.node_id not in talk._busy


def test_private_agent_of_the_owner(env, fakes):  # noqa: F811
    """The owner's private agent works with their own phone."""
    from src.agent_profile import profile_manager

    profile_manager._private_owner[PRIVATE_AGENT] = env.ids["alice"]
    try:
        node = _phone(env, agent=PRIVATE_AGENT)
        overview = env.client.get("/v1/devices/talk", headers=_h(node)).json()
        assert [a["slug"] for a in overview["agents"]] == [PRIVATE_AGENT]
        res = _start(env, node, agent=PRIVATE_AGENT)
        assert res.status_code == 202, res.text
        assert _final(env, node, res.json()["turnId"])["text"] == ANSWER
    finally:
        del profile_manager._private_owner[PRIVATE_AGENT]


@pytest.mark.parametrize("lose", ["node", "permission"])
def test_revocation_during_a_turn_stops_it(env, fakes, lose):  # noqa: F811
    node = _phone(env)
    ids = _waiting_turn(env, fakes, node)

    if lose == "node":
        env.client.post(f"/v1/me/devices/{node.node_id}/revoke", headers=env.h["alice"])
    else:
        env.call(_allow, env.ids["alice"], {"profile": {"allow": [OTHER_AGENT]}})

    _until(lambda: talk._turns[ids["turnId"]].state == "error")
    expected = "device_not_approved" if lose == "node" else "agent_not_available"
    assert talk._turns[ids["turnId"]].error == expected
    _until(lambda: not _active(env, ids["conversationId"]))
    assert node.node_id not in talk._busy


@pytest.mark.parametrize(
    "said,seconds,chunks,code",
    [
        ("", 1.0, None, "no_speech"),
        (SAID, 70.0, None, "recording_too_long"),
        (SAID, 1.0, [{"type": "error", "content": "secret detail"}], "turn_failed"),
    ],
)
def test_failures_are_codes(env, fakes, said, seconds, chunks, code):  # noqa: F811
    """Errors reach the node as a code only, and the audio is deleted."""
    node = _phone(env)
    fakes.said = said
    if chunks:
        fakes.chunks = chunks
    ids = _start(env, node, media_id=_record(node, seconds)).json()

    body = _final(env, node, ids["turnId"])

    assert body["error"] == {"code": code} and "text" not in body
    assert _recordings(env) == []
    assert not _active(env, ids["conversationId"])


def test_spoken_command_is_not_a_chat_command(env, fakes):  # noqa: F811
    fakes.said = "/compact please"
    node = _phone(env)
    ids = _start(env, node).json()
    _final(env, node, ids["turnId"])
    assert fakes.runs[0]["prompt"] == "compact please"


def test_timeout(env, fakes, monkeypatch):  # noqa: F811
    monkeypatch.setattr(talk, "TURN_TIMEOUT_SEC", 0.5)
    node = _phone(env)
    ids = _waiting_turn(env, fakes, node)

    assert _final(env, node, ids["turnId"])["error"] == {"code": "timeout"}
    assert not _active(env, ids["conversationId"])


def test_shutdown_and_crash_leave_nothing_running(env, fakes):  # noqa: F811
    """Shutdown cancels the turns; after a kill, startup clears the flag."""
    from src.runtime.redis_client import redis_set_stream_active

    node = _phone(env)
    ids = _waiting_turn(env, fakes, node)

    env.call(talk.shutdown)

    assert _final(env, node, ids["turnId"])["error"] == {"code": "interrupted"}
    assert not _active(env, ids["conversationId"])

    async def killed():
        await redis_set_stream_active(
            "conv-killed", assistant_message_id="a", user_message_id="u"
        )
        await talk._remember_running("conv-killed")
        await talk.recover()

    env.call(killed)
    assert not _active(env, "conv-killed")


def test_finished_turns_are_forgotten(env, fakes, monkeypatch):  # noqa: F811
    node = _phone(env)
    ids = _start(env, node).json()
    _final(env, node, ids["turnId"])

    monkeypatch.setattr(talk, "KEEP_SEC", 0)
    time.sleep(0.01)

    assert _code_of(_read(env, node, ids["turnId"])) == (404, "turn_not_found")


def test_spoken_turns_never_plan(monkeypatch):
    """The phone cannot approve a plan, whatever the default mode says."""
    from src.runtime.agent_mode_resolve import resolve_agent_mode

    monkeypatch.setenv("AION_DEFAULT_AGENT_MODE", "plan")
    assert resolve_agent_mode("plan", None, message_source="device_voice") == "normal"
