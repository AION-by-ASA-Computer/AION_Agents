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
    for name in [m.folder for m in local_tts.MODELS.values()]:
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
    monkeypatch.setattr(local_tts, "_states", type(local_tts._states)())
    monkeypatch.setattr(local_tts, "_speeds", {})
    # Downloads become empty files where the real ones would be.
    state.fetched = []

    def fetch(name, path, revision, repo=local_tts.REPO):
        state.fetched.append((name, path, revision))
        file = local_tts.models_dir() / name / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(b"")

    state.fetch = local_tts._fetch
    monkeypatch.setattr(local_tts, "_fetch", fetch)
    monkeypatch.setenv("AION_DATA_DIR", str(tmp_path / "data"))
    for key in (
        "MODE",
        "LOCAL_MODEL",
        "LOCAL_VOICE",
        "BASE_URL",
        "LANGUAGE",
        "MODEL",
        "VOICE",
    ):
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
    assert not set(local_tts.VOICES) & {"cosette", "jean", "rafael", "daan"}
    published = [v for v in local_tts.VOICES.values() if not v.synthetic]
    assert {v.license for v in published} == {"CC BY 4.0", "CC0"}
    assert all(m.voice in local_tts.VOICES for m in local_tts.MODELS.values())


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
    monkeypatch.setattr(local_tts, "_fetch", fake.fetch)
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


# -- choosing the model and the voice -----------------------------------------


def test_changing_voice_never_reloads_the_model(fake, monkeypatch):
    local(monkeypatch)
    install("italian")
    asyncio.run(local_tts.ensure_voice("italian", "anna"))
    say("Uno.")
    monkeypatch.setenv("AION_TTS_LOCAL_VOICE", "anna")
    say("Due.")
    assert [voice for voice, _ in fake.said] == ["giovanni", "anna"]
    assert len(fake.loads) == 1
    assert local_tts.last_speed("italian") > 0
    assert tts.integrated_status().name == "Pocket TTS (italian, anna)"


def test_only_a_few_voices_are_kept_in_memory(fake, monkeypatch):
    local(monkeypatch)
    install("italian")
    for index, voice in enumerate(["anna", "eve", "jane", "mary", "paul"]):
        asyncio.run(local_tts.ensure_voice("italian", voice))
        monkeypatch.setenv("AION_TTS_LOCAL_VOICE", voice)
        say(f"Frase {index}.")
    assert list(local_tts._states) == ["eve", "jane", "mary", "paul"]


def test_another_language_keeps_its_own_voice(fake, monkeypatch):
    """The chosen voice belongs to the configured language."""
    local(monkeypatch)
    install("italian")
    install("german")
    asyncio.run(local_tts.ensure_voice("italian", "anna"))
    asyncio.run(local_tts.ensure_voice("german", "anna"))
    monkeypatch.setenv("AION_TTS_LOCAL_VOICE", "anna")
    say("Hallo.", language="de")
    say("Ciao.", language="it")
    assert [voice for voice, _ in fake.said] == ["juergen", "anna"]


def test_the_configured_size_is_preferred_for_a_language(fake, monkeypatch):
    for name in ("italian", "italian_24l", "german", "german_24l"):
        install(name)
    assert local_tts.model_for("it", "italian_24l") == "italian_24l"
    assert local_tts.model_for("de", "italian_24l") == "german_24l"
    assert local_tts.model_for("de", "italian") == "german"
    assert local_tts.model_for("", "italian_24l") == "italian_24l"


def test_saving_and_trying_fetch_the_voice_and_nothing_else(fake, monkeypatch):
    app = FastAPI()
    app.include_router(admin_tts.router)
    monkeypatch.setattr(admin_tts, "write_admin_overrides", lambda _values: None)
    monkeypatch.setattr(admin_tts, "reload_env_into_process", lambda: None)
    body = {"mode": "local", "local_model": "italian", "local_voice": "anna"}
    with TestClient(app) as client:
        # Trying without the model fetches nothing.
        assert client.post("/tts/test", json=body).status_code == 502
        assert not fake.fetched
        assert client.put("/tts/settings", json=body).status_code == 200
        assert [path for _, path, _ in fake.fetched] == [
            "languages/italian/embeddings/anna.safetensors"
        ]
        install("italian")
        assert client.post("/tts/test", json=body).status_code == 200
        assert fake.said[-1][0] == "anna" and len(fake.fetched) == 1
        status = client.get("/tts/local-models").json()
        italian = next(m for m in status["models"] if m["name"] == "italian")
        assert "anna" in italian["voices_installed"] and italian["speed"] > 0
        assert len(status["voices"]) == 23
        refused = client.put("/tts/settings", json={**body, "local_voice": "cosette"})
        assert refused.json()["detail"]["code"] == "unknown_voice"


def test_a_speaker_port_may_have_its_own_voice(fake, monkeypatch):
    """Two agents can sound different; people pick only installed voices."""
    from src.devices import port_speech
    from src.devices.errors import DeviceError

    local(monkeypatch)
    install("italian")
    speech = port_speech.draft("speaker", None, {"mode": "integrated", "voice": "eve"})
    assert port_speech.dump(speech) == '{"mode": "integrated", "voice": "eve"}'
    with pytest.raises(DeviceError) as missing:
        port_speech.require_voice_installed(speech)
    assert missing.value.code == "speech_voice_not_installed"
    asyncio.run(port_speech.fetch_voice(speech))
    port_speech.require_voice_installed(speech)
    settings, is_default = port_speech.integrated_settings(speech)
    assert not is_default
    say("Ciao.", settings=settings)
    assert fake.said[-1][0] == "eve"
    with pytest.raises(DeviceError):
        port_speech.draft("speaker", None, {"mode": "integrated", "voice": "jean"})
    # A microphone has no voice, and old port rows keep their shape.
    plain = port_speech.draft(
        "microphone", None, {"mode": "integrated", "voice": "eve"}
    )
    assert port_speech.dump(plain) == '{"mode": "integrated"}'


# -- AION's own voices --------------------------------------------------------


def put_voice(model: str, voice: str, size: int = 7) -> None:
    """A voice file copied by hand into the models folder."""
    file = local_tts.voice_path(model, voice)
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_bytes(b"x" * size)


def test_an_own_voice_is_never_downloaded_and_hidden_without_its_file(
    fake, monkeypatch
):
    local(monkeypatch)
    install("italian")
    app = FastAPI()
    app.include_router(admin_tts.router)
    monkeypatch.setattr(admin_tts, "write_admin_overrides", lambda _values: None)
    monkeypatch.setattr(admin_tts, "reload_env_into_process", lambda: None)
    body = {"mode": "local", "local_model": "italian", "local_voice": "aion_marco"}
    with TestClient(app) as client:
        assert len(client.get("/tts/local-models").json()["voices"]) == 23
        for call, path in ((client.post, "/tts/test"), (client.put, "/tts/settings")):
            answer = call(path, json=body)
            assert answer.status_code == 422
            assert answer.json()["detail"]["code"] == "voice_missing"
        assert not fake.fetched
        put_voice("italian", "aion_marco", size=11)
        assert client.put("/tts/settings", json=body).status_code == 200
        status = client.get("/tts/local-models").json()
    marco = next(v for v in status["voices"] if v["name"] == "aion_marco")
    assert (marco["size_fast"], marco["size_quality"], marco["gender"]) == (
        11,
        None,
        "m",
    )
    offered = {m["name"]: m["voices_offered"] for m in status["models"]}
    assert "aion_marco" in offered["italian"]
    assert "aion_marco" not in offered["italian_24l"] + offered["english"]
    assert not fake.fetched


def test_an_own_voice_speaks_italian_only_and_falls_back_when_gone(fake, monkeypatch):
    local(monkeypatch)
    install("italian")
    put_voice("italian", "aion_giulia")
    assert local_tts.voice_path("english", "aion_giulia") is None
    monkeypatch.setenv("AION_TTS_LOCAL_VOICE", "aion_giulia")
    say("Uno.")
    local_tts.voice_path("italian", "aion_giulia").unlink()
    say("Due.")
    assert [voice for voice, _ in fake.said] == ["aion_giulia", "giovanni"]


def test_a_port_with_a_missing_own_voice_says_so(fake, monkeypatch):
    from src.devices import port_speech
    from src.devices.errors import DeviceError

    local(monkeypatch)
    install("italian")
    speech = port_speech.draft(
        "speaker", None, {"mode": "integrated", "voice": "aion_elena"}
    )
    with pytest.raises(DeviceError) as missing:
        asyncio.run(port_speech.fetch_voice(speech))
    assert missing.value.code == "speech_voice_not_installed"
    names = [v["name"] for v in port_speech.integrated_info("speaker")["voices"]]
    assert "aion_elena" not in names and not fake.fetched
    put_voice("italian", "aion_elena")
    asyncio.run(port_speech.fetch_voice(speech))
    names = [v["name"] for v in port_speech.integrated_info("speaker")["voices"]]
    assert "aion_elena" in names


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
