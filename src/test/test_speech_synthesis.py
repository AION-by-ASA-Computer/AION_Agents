"""The voice server engine, against a local fake ``/audio/speech`` server.

Also provides that fake server (``voice``) to the device voice tests.
"""

from __future__ import annotations

import asyncio
import io
import json
import struct
import threading
import time
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest

from src.tools import speech_synthesis as tts

TTS_KEYS = (
    "MODE LOCAL_MODEL BASE_URL API_KEY MODEL VOICE SPEED LANGUAGE INSTRUCTIONS TIMEOUT"
).split()


def wav(seconds: float = 0.2) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as clip:
        clip.setnchannels(1)
        clip.setsampwidth(2)
        clip.setframerate(16000)
        clip.writeframes(b"\x00\x01" * int(16000 * seconds))
    return out.getvalue()


def mp3(frames: int = 10) -> bytes:
    """MPEG1 layer III, 128 kbit/s, 44.1 kHz: 417 bytes per frame."""
    return (b"\xff\xfb\x90\x00" + b"\x00" * 413) * frames


@pytest.fixture()
def voice(monkeypatch):
    """A fake voice server. Change ``status``/``body``/``delay``/``fail_on``;
    ``requests`` holds what it received."""
    state = SimpleNamespace(
        status=200,
        body=wav(),
        delay=0.0,
        fail_on="",
        requests=[],
        voices={"voices": ["anna", {"id": "marco"}]},
    )

    class Handler(BaseHTTPRequestHandler):
        def _reply(self, status: int, body: bytes) -> None:
            try:
                self.send_response(status)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except OSError:  # the client gave up
                pass

        def do_GET(self) -> None:
            self._reply(200, json.dumps(state.voices).encode())

        def do_POST(self) -> None:
            raw = self.rfile.read(int(self.headers["Content-Length"]))
            sent = json.loads(raw)
            state.requests.append(
                {"path": self.path, "auth": self.headers["Authorization"], **sent}
            )
            time.sleep(state.delay)
            if state.fail_on and state.fail_on in sent["input"]:
                self._reply(500, b'{"error": {"message": "engine crashed"}}')
            else:
                self._reply(state.status, state.body)

        def log_message(self, *args) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    state.url = f"http://127.0.0.1:{server.server_address[1]}/v1"
    # monkeypatch restores whatever a test or a settings save changes.
    for key in TTS_KEYS:
        monkeypatch.setenv(f"AION_TTS_{key}", "")
    monkeypatch.setenv("AION_TTS_MODE", "remote")
    monkeypatch.setenv("AION_TTS_BASE_URL", state.url)
    monkeypatch.setenv("AION_TTS_API_KEY", "sk-voice-secret")
    monkeypatch.setenv("AION_TTS_MODEL", "tts-model")
    monkeypatch.setenv("AION_TTS_VOICE", "anna")
    tts.reset_state()
    yield state
    server.shutdown()
    server.server_close()
    tts.reset_state()


def _say(text="Hello there.", user="alice", formats=(tts.WAV,), **kw):
    return asyncio.run(tts.synthesize(user, text, formats, **kw))


def _code(**kw) -> str:
    with pytest.raises(tts.SpeechError) as caught:
        _say(**kw)
    return caught.value.code


def test_model_voice_and_key_are_sent_and_unset_options_are_not(voice):
    """Only what the administrator filled in reaches the server."""
    sound = _say()
    assert sound.mime == tts.WAV and 0.1 < sound.seconds < 0.3
    assert voice.requests == [
        {
            "path": "/v1/audio/speech",
            "auth": "Bearer sk-voice-secret",
            "input": "Hello there.",
            "model": "tts-model",
            "voice": "anna",
            "response_format": "wav",
        }
    ]


def test_optional_parameters_are_sent_when_set(voice, monkeypatch):
    """Speed, language and instructions, and a pasted endpoint address."""
    monkeypatch.setenv("AION_TTS_SPEED", "1.2")
    monkeypatch.setenv("AION_TTS_LANGUAGE", "it")
    monkeypatch.setenv("AION_TTS_INSTRUCTIONS", "calm")
    monkeypatch.setenv("AION_TTS_BASE_URL", voice.url + "/audio/speech")
    voice.body = mp3()
    sound = _say(formats=(tts.MP3, tts.WAV))
    assert sound.mime == tts.MP3 and 0.2 < sound.seconds < 0.3
    sent = voice.requests[0]
    assert (sent["speed"], sent["language"], sent["instructions"]) == (
        1.2,
        "it",
        "calm",
    )
    assert sent["response_format"] == "mp3" and sent["path"] == "/v1/audio/speech"


@pytest.mark.parametrize(
    "status, body, code",
    [
        (404, b'{"detail": "Not Found"}', "no_voice_engine"),
        (404, b'{"error": {"message": "model x not found"}}', "rejected"),
        (401, b"bad key", "unauthorized"),
        (400, b'{"error": {"message": "unknown voice"}}', "rejected"),
        (200, b"<html>sorry</html>", "bad_audio"),
        (200, b"RIFF\x00\x00\x00\x00WAVE", "bad_audio"),
        (200, b"x" * (tts.MAX_SOUND_BYTES + 1), "too_large"),
    ],
)
def test_failures_have_a_code(voice, status, body, code):
    """A gateway without the route is told apart from a refused request."""
    voice.status, voice.body = status, body
    assert _code() == code
    assert tts.last_error() == code


def test_sound_in_an_unwanted_format_is_refused(voice):
    """A speaker that only plays WAV never gets an MP3."""
    voice.body = mp3()
    assert _code() == "bad_audio"


def test_slow_server_times_out_and_unreachable_is_reported(voice, monkeypatch):
    voice.delay = 1.0
    monkeypatch.setenv("AION_TTS_TIMEOUT", "0.2")
    assert _code() == "timeout"
    monkeypatch.setenv("AION_TTS_BASE_URL", "http://127.0.0.1:1/v1")
    assert _code(text="Other.") == "unreachable"


def test_cancel_in_the_middle_and_the_next_one_still_works(voice):
    """Cancellation reaches the request and releases the per-user lock."""
    voice.delay = 0.5

    async def run():
        task = asyncio.create_task(tts.synthesize("alice", "Long one."))
        await asyncio.sleep(0.1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        voice.delay = 0.0
        return await asyncio.wait_for(tts.synthesize("alice", "Next."), 2)

    assert asyncio.run(run()).mime == tts.WAV


def test_identical_sentences_are_cached_until_settings_change(voice, monkeypatch):
    async def run():
        await tts.synthesize("alice", "Done.")
        await tts.synthesize("bob", "Done.")
        monkeypatch.setenv("AION_TTS_VOICE", "marco")
        await tts.synthesize("alice", "Done.")

    asyncio.run(run())
    assert [r["voice"] for r in voice.requests] == ["anna", "marco"]


def test_text_is_not_logged(voice, caplog):
    voice.status, voice.body = 500, b'{"error": "bad input: secret words"}'
    with caplog.at_level("DEBUG", logger="aion.speech"):
        assert _code(text="secret words") == "rejected"
    assert "secret words" not in caplog.text


def test_streamed_wav_header_is_repaired():
    """Placeholder sizes written by streaming servers become real ones."""
    data = bytearray(wav())
    data[4:8] = data[40:44] = b"\xff\xff\xff\xff"
    sound = tts.check_sound(bytes(data), (tts.WAV,))
    assert struct.unpack_from("<I", sound.data, 40)[0] == len(sound.data) - 44


def test_text_is_cleaned_and_split():
    """No markdown, links, code or emoji; "°" and lists stay readable."""
    text = (
        "## Today 🎉\n\n- **Meet** [Anna](https://x.test/a) at 9.\n"
        "```py\nprint(1)\n```\nSee https://x.test/b\n| a | b |\n|---|---|\n"
        "It is 20 °C."
    )
    assert tts.clean_for_speech(text) == (
        "Today\nMeet Anna at 9.\nSee\na, b\nIt is 20 °C."
    )
    pieces = tts.split_sentences("One. " + "word " * 100 + "end. Two.")
    assert pieces[0] == "One." and all(len(p) <= 300 for p in pieces)
    assert " ".join(pieces).split() == ("One. " + "word " * 100 + "end. Two.").split()
    assert tts.limit_text("First one. Second one is long.", 20) == "First one."
