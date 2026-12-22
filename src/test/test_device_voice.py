"""The server voice on devices: playing on speakers, the media download, the
talk poll, and the admin settings. The voice server is a local fake.
"""

from __future__ import annotations

from src.devices import speech, talk
from src.test.device_fake_node import FakeNode
from src.test.test_device_talk import (  # noqa: F401
    MIC,
    _final,
    _h,
    _read,
    _start,
    _until,
    fakes,
)
from src.test.test_devices import (  # noqa: F401
    AGENT,
    _approved_node,
    _define,
    _turn,
    env,
)
from src.test.test_speech_synthesis import mp3, voice  # noqa: F401
from src.tools import speech_synthesis as tts

SPEAKER = {
    "id": "spk-1",
    "class": "speaker",
    "label": "Speaker",
    "bus": "usb",
    "stableId": "serial",
    "state": "online",
    "capabilities": {"speaker.say": {}, "speaker.play": {}},
    "events": [],
    "indicator": "screen",
}
LONG = (
    "The first sentence is long enough to travel alone. "
    "The second sentence is also long enough to travel alone."
)


def _speaker(env, who="alice", children=None, granted=("speaker.say",)) -> FakeNode:  # noqa: F811
    """A connected node with an approved speaker; it downloads what it plays."""
    children = children or [dict(SPEAKER)]
    node = _approved_node(env, who, children=children)
    base = "/admin/devices" if who == "boss" else "/v1/me/devices"
    rows = env.client.get(f"{base}/{node.node_id}", headers=env.h[who]).json()
    for row in rows["children"]:
        is_speaker = row["class"] == "speaker"
        res = env.client.post(
            f"{base}/{node.node_id}/children/{row['id']}/approve",
            headers=env.h[who],
            json={
                "capabilities": list(granted) if is_speaker else ["mic.record"],
                "events": [],
                "name": row["class"],
            },
        )
        assert res.status_code == 200, res.text
        node.rows = {**getattr(node, "rows", {}), row["class"]: row["id"]}
    assert node.session().status_code == 200
    node.downloads = []
    node.said = []

    def play(params):
        path = params["arguments"]["mediaPath"]
        res = env.client.get(path, headers=_h(node))
        node.downloads.append((path, res.status_code, res.headers, res.content))
        return {"played": True}

    def say(params):
        node.said.append(params["arguments"]["text"])
        return {"spoken": True}

    node.handlers = {"speaker.play": play, "speaker.say": say}
    node.connect()
    return node


def _port(env, node) -> None:  # noqa: F811
    # A speaker speaks by itself unless the port asks for the company's voice.
    _define(env, "voice", "user", "speaker", speech={"mode": "integrated"})
    res = env.client.put(
        f"/v1/me/devices/ports/{AGENT}/voice",
        headers=env.h["alice"],
        json={"device_id": node.rows["speaker"]},
    )
    assert res.status_code == 200, res.text


def _speak(env, text):  # noqa: F811
    from src.devices import actions

    async def run():
        turn = _turn(env)
        port = await actions.resolve(turn, "voice", ("speaker.say", "speaker.play"))
        return await speech.speak(turn, port, text)

    return env.call(run)


def test_speaker_granted_only_say_plays_the_server_voice(env, voice):  # noqa: F811
    """No new approval is needed; the node fetches each sentence in order."""
    node = _speaker(env)
    _port(env, node)
    assert _speak(env, f"**{LONG}** 🎉") == {"delivered": "spoken", "voice": "server"}
    assert [r["input"] for r in voice.requests] == tts.split_sentences(LONG)
    assert [d[1] for d in node.downloads] == [200, 200] and not node.said
    path, _, headers, body = node.downloads[0]
    assert path.startswith("/v1/devices/media/") and body[:4] == b"RIFF"
    assert headers["content-type"] == "audio/wav"
    # Gone once played.
    assert env.client.get(path, headers=_h(node)).status_code == 404


def test_mp3_is_asked_when_the_speaker_declares_it(env, voice):  # noqa: F811
    child = dict(SPEAKER)
    child["capabilities"] = {
        "speaker.say": {},
        "speaker.play": {"formats": ["audio/wav", "audio/mpeg"]},
    }
    voice.body = mp3()
    node = _speaker(env, children=[child])
    _port(env, node)
    assert _speak(env, "Hello.")["voice"] == "server"
    assert voice.requests[0]["response_format"] == "mp3"
    assert node.downloads[0][2]["content-type"] == "audio/mpeg"


def test_failure_half_way_says_only_the_rest(env, voice):  # noqa: F811
    """What was heard is not repeated by the device's own voice."""
    node = _speaker(env)
    _port(env, node)
    voice.fail_on = "second sentence"
    out = _speak(env, LONG)
    assert out["voice"] == "device" and out["warning"] == "rejected"
    assert len(node.downloads) == 1
    assert node.said == [tts.split_sentences(LONG)[1]]


def test_without_a_voice_server_the_device_speaks(env, voice, monkeypatch):  # noqa: F811
    monkeypatch.setenv("AION_TTS_MODE", "device")
    node = _speaker(env)
    _port(env, node)
    assert _speak(env, "Hello.") == {"delivered": "spoken", "voice": "device"}
    assert node.said == ["Hello."] and not voice.requests


def test_a_sound_is_only_for_its_node_and_expires(env, voice, monkeypatch):  # noqa: F811
    node, other = _speaker(env), _speaker(env, "bob")
    sound = tts.Sound(b"RIFF....", tts.WAV, 1.0)
    path = speech.put(node.node_id, sound)
    assert env.client.get(path, headers=_h(node)).content == sound.data
    res = env.client.get(path, headers=_h(other))
    assert res.status_code == 404
    assert res.json()["detail"]["code"] == "media_not_found"
    assert env.client.get(path).status_code == 401
    monkeypatch.setattr(speech, "KEEP_SECONDS", -1)
    expired = speech.put(node.node_id, sound)
    assert env.client.get(expired, headers=_h(node)).status_code == 404


def test_company_port_test_reports_the_voice(env, voice):  # noqa: F811
    node = _speaker(env, "boss")
    _define(env, "hall", "company", "speaker", speech={"mode": "integrated"})
    res = env.client.put(
        f"/admin/devices/ports/{AGENT}/hall",
        headers=env.h["boss"],
        json={
            "kind": "speaker",
            "provided_by": "company",
            "device_id": node.rows["speaker"],
        },
    )
    assert res.status_code == 200, res.text
    url = f"/admin/devices/ports/{AGENT}/hall/test"
    out = env.client.post(url, headers=env.h["boss"]).json()
    assert out["ok"] and out["voice"] == "server"
    voice.status, voice.body = 404, b"Not Found"
    speech.reset_state()
    out = env.client.post(url, headers=env.h["boss"]).json()
    assert out["ok"] and out["warning"] == "no_voice_engine"
    assert len(node.said) == 1
    checks = env.client.get("/admin/devices/readiness", headers=env.h["boss"]).json()
    check = next(c for c in checks["items"] if c["id"] == "speech")
    assert check["status"] == "warning" and check["detail"] == "server_voice_failed"


# -- talk --------------------------------------------------------------------


def _talking_phone(env) -> FakeNode:  # noqa: F811
    node = _speaker(env, children=[dict(MIC), dict(SPEAKER)])
    _define(env, "voice", "user", "microphone")
    res = env.client.put(
        f"/v1/me/devices/ports/{AGENT}/voice",
        headers=env.h["alice"],
        json={"device_id": node.rows["microphone"]},
    )
    assert res.status_code == 200, res.text
    _define(env, "answer", "user", "speaker", speech={"mode": "integrated"})
    res = env.client.put(
        f"/v1/me/devices/ports/{AGENT}/answer",
        headers=env.h["alice"],
        json={"device_id": node.rows["speaker"]},
    )
    assert res.status_code == 200, res.text
    return node


def _spoken(env, node, turn_id):  # noqa: F811
    """The poll once no more sounds are coming."""
    return _until(
        lambda: (
            (body := _read(env, node, turn_id).json()).get("speechState")
            in ("done", "failed")
            and body
        )
    )


def test_talk_returns_the_answer_as_sounds(env, fakes, voice):  # noqa: F811
    fakes.chunks = [{"type": "final", "text": LONG}]
    node = _talking_phone(env)
    turn_id = _start(env, node).json()["turnId"]
    assert _final(env, node, turn_id)["text"] == LONG
    body = _spoken(env, node, turn_id)
    assert body["speechState"] == "done" and "speechRest" not in body
    assert [s["seq"] for s in body["speech"]] == [0, 1]
    assert [s["text"] for s in body["speech"]] == tts.split_sentences(LONG)
    for item in body["speech"]:
        assert env.client.get(item["mediaPath"], headers=_h(node)).status_code == 200


def test_talk_hands_the_rest_to_the_phone_on_failure(env, fakes, voice):  # noqa: F811
    fakes.chunks = [{"type": "final", "text": LONG}]
    voice.fail_on = "second sentence"
    node = _talking_phone(env)
    turn_id = _start(env, node).json()["turnId"]
    _final(env, node, turn_id)
    body = _spoken(env, node, turn_id)
    assert body["speechState"] == "failed" and len(body["speech"]) == 1
    assert body["speechRest"] == tts.split_sentences(LONG)[1]


def test_talk_voice_has_an_overall_time_limit(env, fakes, voice, monkeypatch):  # noqa: F811
    """A slow server cannot keep the phone polling; stop then drops the rest."""
    fakes.chunks = [{"type": "final", "text": LONG}]
    voice.delay = 0.5
    monkeypatch.setattr(talk, "SPEECH_TIMEOUT_SEC", 0.2)
    node = _talking_phone(env)
    turn_id = _start(env, node).json()["turnId"]
    _final(env, node, turn_id)
    body = _spoken(env, node, turn_id)
    assert body["speechState"] == "failed" and body["speech"] == []
    assert body["speechRest"] == " ".join(tts.split_sentences(LONG))
    body = env.client.post(f"/v1/devices/talk/{turn_id}/stop", headers=_h(node)).json()
    assert body["speechState"] == "done" and "speechRest" not in body


def test_talk_stop_and_new_question_end_the_sounds(env, fakes, voice):  # noqa: F811
    fakes.chunks = [{"type": "final", "text": LONG}]
    voice.delay = 0.6
    node = _talking_phone(env)
    first = _start(env, node).json()["turnId"]
    _final(env, node, first)
    body = env.client.post(f"/v1/devices/talk/{first}/stop", headers=_h(node)).json()
    assert body["speechState"] == "done" and body["speech"] == []
    second = _start(env, node).json()["turnId"]
    assert _final(env, node, second)["speechState"] == "pending"
    third = _start(env, node).json()["turnId"]
    body = _read(env, node, second).json()
    assert body["speechState"] == "done" and "speechRest" not in body
    _final(env, node, third)


def test_talk_without_server_voice_is_unchanged(env, fakes, voice, monkeypatch):  # noqa: F811
    monkeypatch.setenv("AION_TTS_MODE", "device")
    node = _talking_phone(env)
    turn_id = _start(env, node).json()["turnId"]
    body = _final(env, node, turn_id)
    assert "speech" not in body and "speechState" not in body


# -- admin -------------------------------------------------------------------


def _form(voice, **extra):  # noqa: F811
    return {"mode": "remote", "base_url": voice.url, "voice": "anna", **extra}


def test_admin_saves_the_voice_and_never_gets_the_key(env, voice):  # noqa: F811
    def put(**body):
        res = env.client.put(
            "/admin/tts/settings", headers=env.h["boss"], json=_form(voice, **body)
        )
        assert res.status_code == 200, res.text
        assert "sk-" not in res.text
        return res.json()

    assert put(api_key="sk-new", model="m2", speed=1.5)["has_key"] is True
    assert tts.load_settings().api_key == "sk-new"
    assert tts.load_settings().speed == 1.5
    # Omitted key is kept; a blanked speed is no longer sent.
    assert put(model="m3")["speed"] is None
    assert tts.load_settings().api_key == "sk-new"
    res = env.client.get("/admin/tts/settings", headers=env.h["boss"])
    assert res.json()["model"] == "m3" and "sk-" not in res.text
    assert "sk-new" not in env.client.get("/admin/settings", headers=env.h["boss"]).text
    # A new address does not receive the old key.
    assert put(base_url="http://127.0.0.1:1/v1")["has_key"] is False
    url = "/admin/tts/settings"
    assert env.client.get(url, headers=env.h["alice"]).status_code == 403


def test_admin_tries_the_voice_and_reads_the_error(env, voice):  # noqa: F811
    def test(**body):
        return env.client.post(
            "/admin/tts/test", headers=env.h["boss"], json=_form(voice, **body)
        )

    res = test(text="Ciao.")
    assert res.status_code == 200 and res.content[:4] == b"RIFF"
    assert res.headers["content-type"] == "audio/wav"
    assert voice.requests[-1]["auth"] == "Bearer sk-voice-secret"
    voice.status, voice.body = 404, b'{"detail": "Not Found"}'
    res = test()
    assert res.status_code == 502
    assert res.json()["detail"]["code"] == "no_voice_engine"
    voices = env.client.post(
        "/admin/tts/voices", headers=env.h["boss"], json=_form(voice)
    ).json()
    assert voices == {"voices": ["anna", "marco"]}
