"""Speech engine of an agent's microphone and speaker ports: who may set it,
what is stored, and where a recording or a text goes. The engines are local
fakes.
"""

from __future__ import annotations

import base64
import io
import json
import wave

from src.api.v1 import me_device_ports
from src.data.engine import get_async_session_maker
from src.data.models import Device, DevicePort
from src.test import test_device_talk
from src.test.test_device_talk import (  # noqa: F401
    PRIVATE_AGENT,
    _final,
    _h,
    _phone,
    _record,
    _start,
    fakes,
)
from src.test.test_devices import (  # noqa: F401
    AGENT,
    _allow,
    _approve_child,
    _approved_node,
    _define,
    env,
)
from src.test.test_device_voice import _speak, _speaker
from src.test.test_speech_synthesis import voice  # noqa: F401
from src.tools import audio_transcribe as stt

REMOTE = {
    "mode": "remote",
    "base_url": "http://127.0.0.1:1/v1",
    "api_key": "sk-port-secret",
    "model": "whisper-x",
}


def _set(env, speech, port="voice", kind="microphone", by="user", who="boss"):  # noqa: F811
    body = {"kind": kind, "provided_by": by}
    if speech is not None:
        body["speech"] = speech
    res = env.client.put(
        f"/admin/devices/ports/{AGENT}/{port}", headers=env.h[who], json=body
    )
    assert "sk-" not in res.text
    return res


def _stored(env, name="voice") -> str:  # noqa: F811
    async def read():
        from sqlalchemy import select

        async with get_async_session_maker()() as session:
            row = await session.execute(
                select(DevicePort.speech).where(DevicePort.name == name)
            )
            return row.scalar_one()

    return env.call(read) or ""


def _agents(env, node):  # noqa: F811
    return env.client.get("/v1/devices/talk", headers=_h(node)).json()


def _wav() -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as sound:
        sound.setnchannels(1)
        sound.setsampwidth(2)
        sound.setframerate(16000)
        sound.writeframes(b"\x00\x10" * 16000)
    return out.getvalue()


def test_the_key_is_write_only_and_dies_with_the_address(env):  # noqa: F811
    saved = _set(env, REMOTE).json()["speech"]
    assert saved["mode"] == "remote" and saved["has_key"] and "api_key" not in saved
    assert "sk-" not in _stored(env)
    # Omitted keeps the choice; a form without the key keeps the key.
    assert _set(env, None).json()["speech"] == saved
    assert _set(env, {**REMOTE, "api_key": None}).json()["speech"]["has_key"]
    moved = {**REMOTE, "api_key": None, "base_url": "http://127.0.0.1:2/v1"}
    assert not _set(env, moved).json()["speech"]["has_key"]
    # Leaving "remote" forgets the whole service.
    assert _set(env, {"mode": "integrated"}).json()["speech"]["base_url"] == ""
    assert "127.0.0.1" not in _stored(env)


def test_people_never_see_or_enter_an_address(
    env,  # noqa: F811
    fakes,  # noqa: F811
    monkeypatch,
):
    node = _phone(env)
    assert _set(env, REMOTE).status_code == 200
    mine = env.client.get("/v1/me/devices/agents", headers=env.h["alice"])
    assert "127.0.0.1" not in mine.text
    assert mine.json()["items"][0]["ports"][0]["speech"] == {"mode": "remote"}
    assert "127.0.0.1" not in env.client.get("/v1/devices/talk", headers=_h(node)).text

    # Alice's own agent: private profiles are not set up in this environment.
    monkeypatch.setattr(me_device_ports, "can_use_profile", lambda *_: True)
    url = f"/v1/me/devices/agents/{PRIVATE_AGENT}/ports/ears"
    body = {"kind": "microphone"}
    res = env.client.put(url, headers=env.h["alice"], json={**body, "speech": REMOTE})
    assert res.status_code == 422, res.text
    assert res.json()["detail"]["code"] == "speech_remote_not_allowed"


def test_only_agent_admins_choose_where_speech_goes(env):  # noqa: F811
    """The devices area alone defines ports but not their engine."""
    env.call(_allow, env.ids["bob"], {"admin_section": {"allow": ["devices"]}})
    res = _set(env, REMOTE, who="bob")
    assert res.status_code == 403
    assert res.json()["detail"]["code"] == "speech_needs_agent_admin"
    assert _set(env, None, who="bob").status_code == 200
    # Sending the default back is not a change.
    assert _set(env, {"mode": "integrated"}, who="bob").status_code == 200


def test_a_failing_remote_engine_never_sends_the_recording_elsewhere(
    env,  # noqa: F811
    fakes,  # noqa: F811
    monkeypatch,
):
    async def down(_pcm, _language):
        raise RuntimeError("engine down")

    used = []

    def remote_engine(**kw):
        used.append((kw["base_url"], kw["model"], kw["api_key"]))
        return stt.SttEngine("remote", "x", 30.0, down)

    monkeypatch.setattr(stt, "remote_engine", remote_engine)
    node = _phone(env)
    assert _set(env, REMOTE).status_code == 200
    turn = _start(env, node).json()["turnId"]
    assert _final(env, node, turn)["error"] == {"code": "transcription_failed"}
    assert used == [("http://127.0.0.1:1/v1", "whisper-x", "sk-port-secret")]
    assert fakes.transcribed == 0


def _can_recognise(monkeypatch) -> None:
    monkeypatch.setitem(
        test_device_talk.MIC,
        "capabilities",
        {"mic.record": {}, "mic.transcribe": {}},
    )


def test_each_agent_says_what_the_phone_sends(env, fakes, monkeypatch):  # noqa: F811
    """One phone, two agents: one takes the phone's text, one a recording."""
    _can_recognise(monkeypatch)
    node = _phone(env)
    env.call(
        _allow,
        env.ids["alice"],
        {
            "chat_feature": {"allow": ["devices"]},
            "profile": {"allow": [AGENT, test_device_talk.OTHER_AGENT]},
        },
    )
    other = test_device_talk.OTHER_AGENT
    res = env.client.put(
        f"/admin/devices/ports/{other}/voice",
        headers=env.h["boss"],
        json={"kind": "microphone", "provided_by": "user"},
    )
    assert res.status_code == 200, res.text
    res = env.client.put(
        f"/v1/me/devices/ports/{other}/voice",
        headers=env.h["alice"],
        json={"device_id": node.child_row_id},
    )
    assert res.status_code == 200, res.text
    assert _set(env, {"mode": "device"}).status_code == 200

    modes = {a["slug"]: a["transcription"] for a in _agents(env, node)["agents"]}
    assert modes == {AGENT: "device", other: "server"}

    def say(agent, **body):
        return env.client.post(
            "/v1/devices/talk", headers=_h(node), json={"agent": agent, **body}
        )

    res = say(other, text="hello")
    assert res.status_code == 409
    assert res.json()["detail"] == {
        "code": "speech_engine_changed",
        "message": "The transcription engine changed",
        "transcription": "server",
    }
    body = _final(env, node, say(AGENT, text="/what is new").json()["turnId"])
    assert body["state"] == "done" and body["transcript"] == "what is new"
    assert fakes.transcribed == 0


def test_a_lost_recognition_is_an_error_not_a_server_fallback(
    env,  # noqa: F811
    fakes,  # noqa: F811
    monkeypatch,
):
    _can_recognise(monkeypatch)
    node = _phone(env)
    assert _set(env, {"mode": "device"}).status_code == 200
    media_id = _record(node)

    async def forget():
        async with get_async_session_maker()() as session:
            child = await session.get(Device, node.child_row_id)
            child.manifest_json = json.dumps({"capabilities": {"mic.record": {}}})
            await session.commit()

    env.call(forget)
    agent = _agents(env, node)["agents"][0]
    assert agent["reason"] == "speech_engine_unsupported" and not agent["available"]
    res = _start(env, node, media_id=media_id)
    assert res.json()["detail"]["code"] == "speech_engine_unsupported"
    assert fakes.transcribed == 0


def test_company_microphone_with_its_own_recognition(env, monkeypatch):  # noqa: F811
    """Refused for a device that cannot; with one that can, nothing is uploaded
    and no transcription model is asked for."""
    monkeypatch.setattr(stt, "transcription_ready", lambda: False)
    mic = dict(test_device_talk.MIC, capabilities={"mic.record": {}})
    deaf = _approved_node(env, "boss", children=[mic])
    plain = _approve_child(
        env, deaf, "boss", capabilities=["mic.record"], events=[], name="Deaf"
    )
    url = f"/admin/devices/ports/{AGENT}/hall"
    body = {
        "kind": "microphone",
        "provided_by": "company",
        "speech": {"mode": "device"},
    }
    res = env.client.put(url, headers=env.h["boss"], json={**body, "device_id": plain})
    assert res.json()["detail"]["code"] == "speech_engine_not_available"

    mic["capabilities"] = {"mic.record": {}, "mic.transcribe": {}}
    node = _approved_node(env, "boss", children=[mic])
    child = _approve_child(
        env, node, "boss", capabilities=["mic.record"], events=[], name="Hall"
    )
    res = env.client.put(url, headers=env.h["boss"], json={**body, "device_id": child})
    assert res.status_code == 200, res.text
    assert res.json()["device"]["own_engine"] is True
    assert node.session().status_code == 200
    node.handlers = {"mic.transcribe": lambda p: {"text": "good morning", "seconds": 3}}
    node.connect()
    out = env.client.post(f"{url}/test", headers=env.h["boss"]).json()
    assert out == {"ok": True, "kind": "microphone", "transcript": "good morning"}


def test_try_uses_the_form_values_and_the_saved_key(env, monkeypatch):  # noqa: F811
    async def heard(_pcm, language):
        return stt.ChunkResult(segments=[(0.0, 1.0, "good morning")], language=language)

    used = []

    def remote_engine(**kw):
        used.append(kw["api_key"])
        return stt.SttEngine("remote", "x", 30.0, heard)

    monkeypatch.setattr(stt, "remote_engine", remote_engine)
    assert _set(env, REMOTE).status_code == 200
    url = f"/admin/devices/ports/{AGENT}/speech-test"

    def attempt(speech, who="boss"):
        return env.client.post(
            url,
            headers=env.h[who],
            json={
                "kind": "microphone",
                "port": "voice",
                "speech": speech,
                "audio": base64.b64encode(_wav()).decode(),
            },
        )

    unsaved = {**REMOTE, "api_key": None}
    assert attempt(unsaved).json() == {"ok": True, "text": "good morning"}
    # Another address does not receive the saved key.
    attempt({**unsaved, "base_url": "http://127.0.0.1:2/v1"})
    assert used == ["sk-port-secret", ""]
    assert attempt({"mode": "device"}).status_code == 409
    assert attempt(unsaved, who="alice").status_code == 403


def test_each_speaker_port_uses_its_own_voice(env, voice, monkeypatch):  # noqa: F811
    """Settings say "no server voice" here: a port with a remote voice is voiced
    by it, and "the device's own" goes back to ``speaker.say``."""
    monkeypatch.setenv("AION_TTS_MODE", "device")
    node = _speaker(env)

    def choose(speech):
        assert _set(env, speech, "voice", "speaker").status_code == 200

    choose({"mode": "remote", "base_url": voice.url, "model": "other-voice"})
    res = env.client.put(
        f"/v1/me/devices/ports/{AGENT}/voice",
        headers=env.h["alice"],
        json={"device_id": node.rows["speaker"]},
    )
    assert res.status_code == 200, res.text
    assert _speak(env, "Hello.")["voice"] == "server"
    assert voice.requests[-1]["model"] == "other-voice"
    asked = len(voice.requests)
    choose({"mode": "device"})
    assert _speak(env, "Hello.")["voice"] == "device"
    assert len(voice.requests) == asked and node.said == ["Hello."]
