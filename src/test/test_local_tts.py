"""The integrated voice and the "Listen" button, with a fake ``pocket_tts``.

Nothing is downloaded: the library is replaced by a stub module and the model
files by empty ones. Covers model listing and download, loading from local files
only, the queue and cancellation, the settings endpoints and ``/v1/speech``.
"""

from __future__ import annotations

import asyncio
import io
import sys
import threading
import time
import wave
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest
import yaml
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from src.api import admin_tts
from src.api.auth_login import ChatAuthIdentity, require_chat_auth
from src.api.v1 import speech
from src.tools import local_tts
from src.tools import speech_synthesis as tts


@pytest.fixture()
def fake(monkeypatch, tmp_path):
    """A stub ``pocket_tts``; ``loads`` and ``said`` record what it was asked."""
    import torch

    state = SimpleNamespace(loads=[], said=[], delay=0.0, chunks=3, gate=None)

    class Model:
        sample_rate = 24000

        @classmethod
        def load_model(cls, config):
            state.loads.append(yaml.safe_load(Path(config).read_text()))
            return cls()

        def get_state_for_audio_prompt(self, path):
            assert Path(path).is_file()
            return {"voice": Path(path).stem}

        def generate_audio_stream(self, voice, text, stop=None):
            for _ in range(state.chunks):
                if state.gate:
                    state.gate.wait(2)
                if stop.is_set():
                    return
                time.sleep(state.delay)
                yield torch.zeros(2400)
            state.said.append((voice["voice"], text))

    package = tmp_path / "package"
    (package / "config").mkdir(parents=True)
    for name in local_tts.MODELS:
        (package / "config" / f"{name}.yaml").write_text(
            "weights_path: hf://x/y\nweights_path_without_voice_cloning: hf://x/z\n"
            "flow_lm:\n  lookup_table:\n    tokenizer_path: hf://x/t\n"
        )
    module = ModuleType("pocket_tts")
    module.TTSModel = Model
    module.__file__ = str(package / "__init__.py")
    monkeypatch.setitem(sys.modules, "pocket_tts", module)
    monkeypatch.setattr(local_tts, "library_available", lambda: True)
    monkeypatch.setattr(local_tts, "_loaded", None)
    monkeypatch.setenv("AION_DATA_DIR", str(tmp_path / "data"))
    for key in ("MODE", "LOCAL_MODEL", "BASE_URL", "LANGUAGE", "MODEL", "VOICE"):
        monkeypatch.setenv(f"AION_TTS_{key}", "")
    tts.reset_state()
    yield state
    tts.reset_state()


def install(name: str) -> None:
    """Empty files where the downloaded ones would be."""
    for path, _ in local_tts._files(local_tts.MODELS[name]):
        file = local_tts.models_dir() / name / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(b"")


def local(monkeypatch, model: str = "italian") -> None:
    monkeypatch.setenv("AION_TTS_MODE", "local")
    monkeypatch.setenv("AION_TTS_LOCAL_MODEL", model)


def say(text="Ciao.", **kw):
    return asyncio.run(tts.synthesize("alice", text, **kw))


def test_no_voice_is_non_commercial():
    """Some catalogue voices forbid commercial use: they must never be listed."""
    voices = {m.voice for m in local_tts.MODELS.values()}
    assert not voices & {"cosette", "jean"}


def test_off_is_the_default_and_the_old_name_still_means_off(fake, monkeypatch):
    assert tts.load_settings().mode == "off"
    monkeypatch.setenv("AION_TTS_MODE", "device")
    assert tts.load_settings().mode == "off"
    assert tts.integrated_status() == tts.IntegratedTts(False, "", "off")


def test_status_says_what_is_missing(fake, monkeypatch):
    local(monkeypatch)
    assert tts.integrated_status().reason == "model_missing"
    install("italian")
    assert tts.integrated_status() == tts.IntegratedTts(
        True, "Pocket TTS (italian)", ""
    )
    monkeypatch.setattr(local_tts, "library_available", lambda: False)
    assert tts.integrated_status().reason == "library_missing"
    with pytest.raises(tts.SpeechError) as caught:
        say()
    assert caught.value.code == "library_missing"


def test_a_ready_local_model_counts_as_a_server_voice(fake, monkeypatch):
    """Devices decide "AION makes the sound" from ``Settings.remote``."""
    local(monkeypatch)
    assert not tts.load_settings().remote
    assert tts.integrated_info() == {"available": False, "name": "", "source": "server"}
    install("italian")
    assert tts.load_settings().remote
    assert tts.integrated_info()["name"] == "Pocket TTS (italian)"


def test_speaks_from_local_files_only(fake, monkeypatch):
    local(monkeypatch)
    install("italian")
    sound = say("Ciao a tutti.")
    with wave.open(io.BytesIO(sound.data)) as clip:
        assert clip.getframerate() == 24000 and clip.getnframes() == 7200
    assert fake.said == [("giovanni", "Ciao a tutti.")]
    config = fake.loads[0]
    assert "hf://" not in str(config)
    assert "weights_path_without_voice_cloning" not in config


def test_language_picks_an_installed_model(fake, monkeypatch):
    local(monkeypatch)
    install("italian")
    say("One.", language="de-DE")  # German is not installed: the configured one
    install("german")
    say("Two.", language="de-DE")
    assert [voice for voice, _ in fake.said] == ["giovanni", "juergen"]


def test_cancelling_stops_the_synthesis(fake, monkeypatch):
    local(monkeypatch)
    install("italian")
    fake.gate = threading.Event()

    async def run():
        task = asyncio.create_task(tts.synthesize("alice", "Long."))
        await asyncio.sleep(0.1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        fake.gate.set()
        fake.gate = None
        await tts.synthesize("alice", "Next.")

    asyncio.run(run())
    assert [text for _, text in fake.said] == ["Next."]
    assert local_tts._pending == 0


def test_the_queue_is_bounded(fake, monkeypatch):
    local(monkeypatch)
    install("italian")
    monkeypatch.setattr(local_tts, "_pending", local_tts.MAX_PENDING)
    with pytest.raises(tts.SpeechError) as caught:
        say()
    assert caught.value.code == "busy"


def test_download_fetches_only_the_pinned_files(fake, monkeypatch):
    asked = []
    monkeypatch.setattr(
        "huggingface_hub.hf_hub_download", lambda **kw: asked.append(kw)
    )
    local_tts.download("italian")
    assert {a["repo_id"] for a in asked} == {local_tts.REPO}
    assert all(a["revision"] for a in asked)
    assert [a["filename"].rsplit("/", 1)[1] for a in asked] == [
        "model.safetensors",
        "tokenizer.json",
        "giovanni.safetensors",
    ]


def test_admin_lists_models_and_refuses_unknown_names(fake, monkeypatch):
    app = FastAPI()
    app.include_router(admin_tts.router)
    admin_tts._download.update(model=None, state="idle", error=None)
    fetched = []
    monkeypatch.setattr(local_tts, "download", fetched.append)
    with TestClient(app) as client:
        status = client.get("/tts/local-models").json()
        assert status["license"] == "CC BY 4.0" and status["attribution"]
        assert all(m["size_bytes"] > 0 for m in status["models"])
        assert client.post("/tts/local-models/nope/download").status_code == 400
        assert client.post("/tts/local-models/italian/download").status_code == 200
        for _ in range(50):
            if client.get("/tts/local-models").json()["download"]["state"] == "done":
                break
            time.sleep(0.02)
    assert fetched == ["italian"]


def test_admin_tries_the_integrated_voice(fake):
    app = FastAPI()
    app.include_router(admin_tts.router)
    body = {"mode": "local", "local_model": "italian"}
    with TestClient(app) as client:
        missing = client.post("/tts/test", json=body)
        assert missing.json()["detail"]["code"] == "model_missing"
        install("italian")
        assert client.post("/tts/test", json=body).headers["content-type"] == (
            "audio/wav"
        )


# -- the "Listen" button ------------------------------------------------------


@pytest.fixture()
def chat(fake, monkeypatch, tmp_path):
    """Bob's chat with one question (``q1``) and one answer (``a1``)."""
    import src.data.engine as engine
    from src.data.history_bridge import UnifiedHistoryBridge
    from src.settings import get_settings

    engine._engine = engine._session_factory = None
    monkeypatch.setenv("AION_UNIFIED_DB", "1")
    monkeypatch.setenv("AION_DEFAULT_TENANT_ID", "default")
    monkeypatch.setenv("AION_DB_URL", f"sqlite+aiosqlite:///{tmp_path / 'aion.db'}")
    monkeypatch.setenv("AION_CHAT_PASSWORD_AUTH", "1")
    monkeypatch.setenv("AION_CHAT_AUTH_SECRET", "x" * 40)
    get_settings.cache_clear()
    local(monkeypatch)
    install("italian")
    answer = (
        "<think>secret reasoning</think>Ecco il **risultato**.\n\n"
        "```python\nprint('code')\n```\n| a | b |\n|---|---|\n| 1 | 2 |\n"
    )

    async def seed():
        bridge = UnifiedHistoryBridge()
        for message_id, role, text in (
            ("q1", "user", "Domanda?"),
            ("a1", "assistant", answer),
        ):
            await bridge.add_message(
                "conv", role, text, user_id="bob", message_id=message_id
            )
        await engine._engine.dispose()
        engine._engine = engine._session_factory = None

    asyncio.run(seed())
    app = FastAPI()
    app.include_router(speech.router)
    who = {"user": "bob"}
    app.dependency_overrides[require_chat_auth] = lambda: ChatAuthIdentity(
        via="chat_token", identifier=who["user"]
    )
    with TestClient(app) as client:
        yield SimpleNamespace(client=client, who=who, fake=fake)
    engine._engine = engine._session_factory = None


def test_an_answer_is_read_without_reasoning_code_or_tables(chat):
    assert chat.client.get("/speech").json() == {"available": True}
    assert chat.client.post("/speech/messages/a1").json() == {"pieces": 1}
    response = chat.client.get("/speech/messages/a1/0")
    assert response.headers["cache-control"] == "private, no-store"
    assert response.headers["content-type"] == "audio/wav"
    assert chat.fake.said == [("giovanni", "Ecco il risultato.")]
    assert chat.client.get("/speech/messages/a1/1").status_code == 404


def test_only_own_assistant_messages(chat):
    assert chat.client.post("/speech/messages/q1").status_code == 404
    assert chat.client.post("/speech/messages/none").status_code == 404
    chat.who["user"] = "alice"
    assert chat.client.post("/speech/messages/a1").status_code == 404
    assert chat.client.get("/speech/messages/a1/0").status_code == 404
    assert not chat.fake.said


def test_hidden_when_off_and_rate_limited(chat, monkeypatch):
    async def refuse(*_a):
        return False, 0, 0, 0

    monkeypatch.setattr(speech, "rate_limiter_check", refuse)
    assert chat.client.post("/speech/messages/a1").status_code == 429
    monkeypatch.setenv("AION_TTS_MODE", "off")
    assert chat.client.get("/speech").json() == {"available": False}
    assert chat.client.post("/speech/messages/a1").status_code == 503
