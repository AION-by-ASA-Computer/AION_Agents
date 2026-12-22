"""Integrated text to speech: Kyutai Pocket TTS running on the CPU of this server.

Model files and the engine behind ``AION_TTS_MODE=local``. Used only by
``src/tools/speech_synthesis.py`` (synthesis) and ``src/api/admin_tts.py``
(listing and downloading models).

Licences: the ``pocket-tts`` library is MIT, the weights and voice states are
CC BY 4.0 (attribution in ``ATTRIBUTION``). The files come from the repository
*without voice cloning*, which needs no account or token, and only the voices
listed here are ever fetched: some others in the catalogue are non-commercial.
See ``docs/configuration/text-to-speech.md``.

The library is optional (``requirements-tts.txt``) and is imported only when a
model is loaded. Nothing is downloaded unless an administrator asks for it, and
loading a model reads local files only.
"""

from __future__ import annotations

import asyncio
import importlib.util
import io
import logging
import threading
import wave
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

logger = logging.getLogger("aion.local_tts")

ENGINE_NAME = "Pocket TTS"
REPO = "kyutai/pocket-tts-without-voice-cloning"
LICENSE = "CC BY 4.0"
ATTRIBUTION = "Pocket TTS by Kyutai, licensed under CC BY 4.0"
# Pinned revisions of the files, matching the version in requirements-tts.txt.
_VOICES_REVISION = "a7056f505a4a8ca72d8b5fb1440071d6f1a35739"


@dataclass(frozen=True)
class Model:
    """One language: its weights, tokenizer and the voice that speaks it."""

    name: str
    code: str
    voice: str
    weights_revision: str
    tokenizer_revision: str
    size_bytes: int


_REV_1E = "1e08e6a23401048648a9fdcfde2f89348215c2a7"
_REV_4E = "4e1e0a3e611c51c0b4ed8174fc10f32a54644303"

MODELS: Dict[str, Model] = {
    m.name: m
    for m in (
        Model("italian", "it", "giovanni", _REV_1E, _REV_4E, 223_406_000),
        Model(
            "english",
            "en",
            "alba",
            _VOICES_REVISION,
            "00eac05ed3d16bdc3f6b5d598874019c34a89214",
            225_519_000,
        ),
        Model(
            "french",
            "fr",
            "estelle",
            _REV_1E,
            "8843db76457a91db32077edf8dfcd1c0e3e755fd",
            226_847_000,
        ),
        Model("german", "de", "juergen", _REV_1E, _REV_4E, 225_372_000),
        Model("spanish", "es", "lola", _REV_1E, _REV_4E, 224_734_000),
    )
}
DEFAULT_MODEL = "english"
# Jobs waiting for the single synthesis thread before new ones are refused.
MAX_PENDING = 8


class LocalTtsError(Exception):
    """``code`` is stable: library_missing, model_missing, busy, failed."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


def library_available() -> bool:
    """True when the optional ``pocket-tts`` package is installed (not imported)."""
    return importlib.util.find_spec("pocket_tts") is not None


def models_dir() -> Path:
    """On the persistent data volume, so a downloaded model survives updates."""
    from src.session_workspace import data_root

    return data_root() / "models" / "pocket-tts"


def _files(model: Model) -> Tuple[Tuple[str, str], ...]:
    """(path in the repository, revision) of everything one language needs."""
    base = f"languages/{model.name}"
    return (
        (f"{base}/model.safetensors", model.weights_revision),
        (f"{base}/tokenizer.json", model.tokenizer_revision),
        (f"{base}/embeddings/{model.voice}.safetensors", _VOICES_REVISION),
    )


def installed(name: str) -> bool:
    model = MODELS.get(name)
    if model is None:
        return False
    root = models_dir() / name
    return all((root / path).is_file() for path, _ in _files(model))


def download(name: str) -> None:
    """Fetch one language (blocking; run it in a thread). Admin action only."""
    from huggingface_hub import hf_hub_download

    model = MODELS[name]
    for path, revision in _files(model):
        hf_hub_download(
            repo_id=REPO,
            filename=path,
            revision=revision,
            local_dir=models_dir() / name,
        )


def model_for(language: str, configured: str) -> str:
    """The installed model of ``language`` ("it", "it-IT"), else the configured one."""
    code = (language or "").split("-")[0].lower()
    for model in MODELS.values():
        if model.code == code and installed(model.name):
            return model.name
    return configured


# -- synthesis -----------------------------------------------------------------

# One thread: the library is not thread safe, and one sentence at a time keeps
# the CPU available for the rest of the server.
_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="local-tts")
_pending = 0
# The one loaded model, ``(name, model, voice state)``; touched only by the thread.
_loaded: Optional[Tuple[str, Any, Any]] = None


def _load(name: str) -> Tuple[Any, Any]:
    """Load ``name`` from local files, replacing the previously loaded language."""
    global _loaded
    if _loaded and _loaded[0] == name:
        return _loaded[1], _loaded[2]
    import pocket_tts
    import yaml

    model = MODELS[name]
    root = models_dir() / name
    weights, tokenizer, voice = (root / path for path, _ in _files(model))
    # The library's own configuration for the language, with every ``hf://``
    # address replaced by a local file, so that loading never downloads.
    shipped = Path(pocket_tts.__file__).parent / "config" / f"{name}.yaml"
    config = yaml.safe_load(shipped.read_text(encoding="utf-8"))
    config["weights_path"] = str(weights)
    config.pop("weights_path_without_voice_cloning", None)
    config["flow_lm"]["lookup_table"]["tokenizer_path"] = str(tokenizer)
    local = root / "config.yaml"
    local.write_text(yaml.safe_dump(config, allow_unicode=True), encoding="utf-8")
    _loaded = None  # free the old weights before loading the new ones
    engine = pocket_tts.TTSModel.load_model(config=local)
    state = engine.get_state_for_audio_prompt(voice)
    _loaded = (name, engine, state)
    return engine, state


def _wav(samples: bytes, rate: int) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as file:
        file.setnchannels(1)
        file.setsampwidth(2)
        file.setframerate(rate)
        file.writeframes(samples)
    return out.getvalue()


def _speak(name: str, text: str, max_seconds: float, stop: threading.Event) -> bytes:
    """Runs on the synthesis thread; ``stop`` ends it between two chunks."""
    if stop.is_set():
        return b""
    engine, state = _load(name)
    rate = int(engine.sample_rate)
    samples = bytearray()
    for chunk in engine.generate_audio_stream(state, text, stop=stop):
        pcm = (chunk.clamp(-1, 1) * 32767).short()
        samples.extend(pcm.numpy().tobytes())
        if len(samples) > max_seconds * rate * 2:
            stop.set()
            raise LocalTtsError("failed", "The sound is too long")
    return _wav(bytes(samples), rate) if samples else b""


async def speak(name: str, text: str, max_seconds: float) -> bytes:
    """``text`` as a 16-bit mono WAV. Cancelling the caller stops the synthesis."""
    global _pending
    if not library_available():
        raise LocalTtsError("library_missing")
    if not installed(name):
        raise LocalTtsError("model_missing")
    if _pending >= MAX_PENDING:
        raise LocalTtsError("busy", "Too many sentences are waiting")
    stop = threading.Event()
    _pending += 1
    job = _executor.submit(_speak, name, text, max_seconds, stop)
    job.add_done_callback(_finished)
    try:
        return await asyncio.wrap_future(job)
    except LocalTtsError:
        raise
    except asyncio.CancelledError:
        stop.set()
        job.cancel()
        raise
    except Exception as exc:  # torch, broken or incompatible files
        # The exception may quote the text: only its type is logged.
        logger.error("local speech synthesis failed: %s", type(exc).__name__)
        raise LocalTtsError("failed", type(exc).__name__)


def _finished(_job: Any) -> None:
    global _pending
    _pending -= 1
