"""Speech engines of microphones and speakers: the catalogue, who may choose
what, and where a recording goes. The engines are local fakes.
"""

from __future__ import annotations

import io
import json
import wave

from src.data.engine import get_async_session_maker
from src.data.models import Device
from src.test import test_device_talk
from src.test.test_device_talk import (  # noqa: F401
    _final,
    _h,
    _phone,
    _record,
    _start,
    fakes,
)
from src.test.test_devices import (  # noqa: F401
    AGENT,
    _approve_child,
    _approved_node,
    _audit,
    _define,
    env,
)
from src.test.test_device_voice import _port, _speak, _speaker
from src.test.test_speech_synthesis import voice  # noqa: F401
from src.tools import audio_transcribe as stt

ENGINE = {
    "kind": "stt",
    "name": "Meeting room",
    "base_url": "http://127.0.0.1:1/v1",
    "api_key": "sk-engine-secret",
    "model": "whisper-x",
}


def _add(env, **extra) -> str:  # noqa: F811
    res = env.client.post(
        "/admin/speech/engines", headers=env.h["boss"], json={**ENGINE, **extra}
    )
    assert res.status_code == 201, res.text
    assert "sk-" not in res.text
    return res.json()["id"]


def _choose(env, node, value, who="alice"):  # noqa: F811
    return env.client.patch(
        f"/v1/me/devices/{node.node_id}/children/{node.child_row_id}",
        headers=env.h[who],
        json={"speech_engine": value},
    )


def _mine(env, who="alice", kind="stt"):  # noqa: F811
    url = f"/v1/me/devices/speech-engines?kind={kind}"
    return env.client.get(url, headers=env.h[who]).json()


def test_catalogue_is_admin_only_and_never_returns_keys(env):  # noqa: F811
    engine = _add(env)
    listed = env.client.get("/admin/speech/engines", headers=env.h["boss"])
    assert listed.json()["items"][0]["has_key"] and "sk-" not in listed.text
    assert (
        env.client.get("/admin/speech/engines", headers=env.h["alice"]).status_code
        == 403
    )
    # Not offered to people until the admin says so; then by name only.
    assert _mine(env)["items"] == []
    res = env.client.put(
        f"/admin/speech/engines/{engine}",
        headers=env.h["boss"],
        json={**ENGINE, "api_key": None, "available_to_users": True},
    )
    assert res.status_code == 200 and res.json()["has_key"]
    assert _mine(env)["items"] == [{"id": engine, "name": "Meeting room"}]
    assert _mine(env, kind="tts")["items"] == []
    # A new address does not receive the old key.
    res = env.client.put(
        f"/admin/speech/engines/{engine}",
        headers=env.h["boss"],
        json={**ENGINE, "api_key": None, "base_url": "http://127.0.0.1:2/v1"},
    )
    assert not res.json()["has_key"]


def test_people_choose_only_what_is_offered_on_their_own_device(env, fakes):  # noqa: F811
    node = _phone(env)
    hidden = _add(env)
    spoken = _add(env, kind="tts", available_to_users=True)
    for value in (hidden, spoken, "se_unknown"):
        res = _choose(env, node, value)
        assert res.status_code == 422, value
        assert res.json()["detail"]["code"] == "speech_engine_not_available"
    # Somebody else's microphone does not exist for this person.
    assert _choose(env, node, "device", who="bob").status_code == 404
    offered = _add(env, name="Offered", available_to_users=True)
    assert _choose(env, node, offered).json()["speech_engine"] == offered
    assert _choose(env, node, None).json()["speech_engine"] is None
    assert any(op == "device.speech_engine" for op, _ in _audit(env))


def test_a_failing_engine_never_sends_the_recording_elsewhere(env, fakes, monkeypatch):  # noqa: F811
    """The chosen engine is down: the turn fails, the default is not tried."""

    async def down(_pcm, _language):
        raise RuntimeError("engine down")

    used = []

    def remote_engine(**kw):
        used.append((kw["base_url"], kw["model"], kw["api_key"]))
        return stt.SttEngine("remote", "x", 30.0, down)

    monkeypatch.setattr(stt, "remote_engine", remote_engine)
    node = _phone(env)
    engine = _add(env, available_to_users=True)
    assert _choose(env, node, engine).status_code == 200
    turn = _start(env, node).json()["turnId"]
    assert _final(env, node, turn)["error"] == {"code": "transcription_failed"}
    assert used == [("http://127.0.0.1:1/v1", "whisper-x", "sk-engine-secret")]
    assert fakes.transcribed == 0


def test_disabled_or_deleted_engine_means_the_default(env, fakes):  # noqa: F811
    node = _phone(env)
    engine = _add(env, available_to_users=True)
    assert _choose(env, node, engine).status_code == 200
    env.client.put(
        f"/admin/speech/engines/{engine}",
        headers=env.h["boss"],
        json={**ENGINE, "available_to_users": True, "enabled": False},
    )
    turn = _start(env, node).json()["turnId"]
    assert _final(env, node, turn)["state"] == "done" and fakes.transcribed == 1
    res = env.client.delete(f"/admin/speech/engines/{engine}", headers=env.h["boss"])
    assert res.json()["devices"] == 1
    mine = env.client.get(f"/v1/me/devices/{node.node_id}", headers=env.h["alice"])
    assert mine.json()["children"][0]["speech_engine"] is None


def test_own_recognition_in_talk(env, fakes):  # noqa: F811
    """Text is accepted only from a microphone set to use its own engine, and
    such a microphone's recordings are not transcribed by AION."""
    node = _phone(env)

    def say(**body):
        return env.client.post(
            "/v1/devices/talk", headers=_h(node), json={"agent": AGENT, **body}
        )

    res = say(text="hello")
    assert res.status_code == 409
    assert res.json()["detail"]["code"] == "speech_engine_changed"
    # This phone declares mic.record only, so its own engine is refused.
    assert _choose(env, node, "device").status_code == 422
    assert say(text="hello", mediaId="m").status_code == 422


def _can_recognise(monkeypatch) -> None:
    monkeypatch.setitem(
        test_device_talk.MIC,
        "capabilities",
        {"mic.record": {}, "mic.transcribe": {}},
    )


def test_phone_recognition_answers_and_can_be_forbidden(env, fakes, monkeypatch):  # noqa: F811
    _can_recognise(monkeypatch)
    node = _phone(env)
    media_id = _record(node)
    assert _choose(env, node, "device").json()["speech_engine"] == "device"
    overview = env.client.get("/v1/devices/talk", headers=_h(node)).json()
    assert overview["transcription"] == "device"

    res = _start(env, node, media_id=media_id)
    assert res.json()["detail"]["code"] == "speech_engine_changed"
    res = env.client.post(
        "/v1/devices/talk",
        headers=_h(node),
        json={"agent": AGENT, "text": "/what is new"},
    )
    body = _final(env, node, res.json()["turnId"])
    assert body["state"] == "done" and body["transcript"] == "what is new"
    assert fakes.transcribed == 0

    # The admin forbids it: back to the server, and text is refused.
    env.client.put(
        "/admin/device-settings",
        headers=env.h["boss"],
        json={"allow_device_stt": False},
    )
    assert _mine(env)["deviceAllowed"] is False
    child = env.client.get(
        f"/v1/me/devices/{node.node_id}", headers=env.h["alice"]
    ).json()["children"][0]
    # The choice is kept; the card can say what is used instead.
    assert child["speech_engine"] == "device"
    assert child["effective"] == _mine(env)["default"]
    overview = env.client.get("/v1/devices/talk", headers=_h(node)).json()
    assert overview["transcription"] == "server"
    res = env.client.post(
        "/v1/devices/talk", headers=_h(node), json={"agent": AGENT, "text": "hi"}
    )
    assert res.json()["detail"]["code"] == "speech_engine_changed"


def test_port_test_uses_the_device_recognition_without_a_recording(env, monkeypatch):  # noqa: F811
    """A company microphone with its own engine: nothing is uploaded, and no
    transcription model is asked for."""
    monkeypatch.setattr(stt, "transcription_ready", lambda: False)
    mic = dict(
        test_device_talk.MIC, capabilities={"mic.record": {}, "mic.transcribe": {}}
    )
    node = _approved_node(env, "boss", children=[mic])
    child = _approve_child(
        env, node, "boss", capabilities=["mic.record"], events=[], name="Hall"
    )
    _define(env, "hall", "company", "microphone", device_id=child)
    res = env.client.patch(
        f"/admin/devices/{node.node_id}/children/{child}",
        headers=env.h["boss"],
        json={"speech_engine": "device"},
    )
    assert res.status_code == 200, res.text
    assert node.session().status_code == 200
    node.handlers = {"mic.transcribe": lambda p: {"text": "good morning", "seconds": 3}}
    node.connect()
    out = env.client.post(
        f"/admin/devices/ports/{AGENT}/hall/test", headers=env.h["boss"]
    ).json()
    assert out == {"ok": True, "kind": "microphone", "transcript": "good morning"}


def test_admin_can_try_an_engine_without_keeping_anything(env, monkeypatch):  # noqa: F811
    """ "Try" transcribes with that engine only and returns the words."""

    async def heard(_pcm, language):
        return stt.ChunkResult(segments=[(0.0, 1.0, "good morning")], language=language)

    monkeypatch.setattr(
        stt, "remote_engine", lambda **_: stt.SttEngine("remote", "x", 30.0, heard)
    )
    engine = _add(env)
    url = f"/admin/speech/engines/{engine}/test"
    res = env.client.post(url, headers=env.h["boss"], content=_wav())
    assert res.json() == {"ok": True, "text": "good morning"}
    assert (
        env.client.post(url, headers=env.h["alice"], content=_wav()).status_code == 403
    )


def _wav() -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as sound:
        sound.setnchannels(1)
        sound.setsampwidth(2)
        sound.setframerate(16000)
        sound.writeframes(b"\x00\x10" * 16000)
    return out.getvalue()


def test_each_speaker_uses_its_own_voice_engine(env, voice, monkeypatch):  # noqa: F811
    """The default is the device's voice here: a speaker with a catalogue engine
    is voiced by that engine; "the device's own" goes back to ``speaker.say``."""
    monkeypatch.setenv("AION_TTS_MODE", "device")
    node = _speaker(env)
    _port(env, node)
    engine = _add(
        env,
        kind="tts",
        base_url=voice.url,
        model="other-voice",
        available_to_users=True,
    )
    child = node.rows["speaker"]

    def choose(value):
        return env.client.patch(
            f"/v1/me/devices/{node.node_id}/children/{child}",
            headers=env.h["alice"],
            json={"speech_engine": value},
        )

    assert choose(engine).status_code == 200
    assert _speak(env, "Hello.")["voice"] == "server"
    assert voice.requests[-1]["model"] == "other-voice"
    asked = len(voice.requests)
    assert choose("device").status_code == 200
    assert _speak(env, "Hello.")["voice"] == "device"
    assert len(voice.requests) == asked and node.said == ["Hello."]


def test_a_lost_recognition_is_an_error_not_a_server_fallback(env, fakes, monkeypatch):  # noqa: F811
    _can_recognise(monkeypatch)
    node = _phone(env)
    assert _choose(env, node, "device").status_code == 200
    media_id = _record(node)

    async def forget():
        async with get_async_session_maker()() as session:
            child = await session.get(Device, node.child_row_id)
            child.manifest_json = json.dumps({"capabilities": {"mic.record": {}}})
            await session.commit()

    env.call(forget)
    overview = env.client.get("/v1/devices/talk", headers=_h(node)).json()
    assert overview["reason"] == "speech_engine_unsupported"
    assert overview["transcription"] == "device"
    res = _start(env, node, media_id=media_id)
    assert res.json()["detail"]["code"] == "speech_engine_unsupported"
    assert fakes.transcribed == 0


def test_people_try_only_what_is_offered(env, monkeypatch):  # noqa: F811
    async def heard(_pcm, language):
        return stt.ChunkResult(segments=[(0.0, 1.0, "good morning")], language=language)

    monkeypatch.setattr(
        stt, "remote_engine", lambda **_: stt.SttEngine("remote", "x", 30.0, heard)
    )
    hidden = _add(env)
    offered = _add(env, name="Offered", available_to_users=True)

    def attempt(engine, kind="stt"):
        return env.client.post(
            f"/v1/me/devices/speech-engines/test?kind={kind}&engine={engine}",
            headers=env.h["alice"],
            content=_wav(),
        )

    assert attempt(offered).json() == {"ok": True, "text": "good morning"}
    for engine, kind in ((hidden, "stt"), (offered, "tts"), ("se_none", "stt")):
        assert attempt(engine, kind).status_code == 422, (engine, kind)
    monkeypatch.setenv("AION_TTS_MODE", "device")
    res = attempt("default", "tts")
    assert res.json()["detail"]["code"] == "speech_engine_on_device"
    assert _mine(env, kind="tts")["default"] == {"name": "", "source": "device"}
