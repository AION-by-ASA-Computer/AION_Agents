"""Integrated text to speech: Kyutai Pocket TTS running on the CPU of this server.

Model files and the engine behind ``AION_TTS_MODE=local``. Used only by
``src/tools/speech_synthesis.py`` (synthesis) and ``src/api/admin_tts.py``
(listing and downloading models).

Licences: the ``pocket-tts`` library is MIT, the weights are CC BY 4.0
(attribution in ``ATTRIBUTION``), each voice has the licence of its recording
(``VOICES``). The files come from the repository *without voice cloning*, which
needs no account or token, and only the voices listed here are ever fetched:
some others published there are non-commercial. AION's own synthetic voices
(``aion_*``) are not in that repository (``AION_VOICES_SOURCE``).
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
import time
import wave
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

logger = logging.getLogger("aion.local_tts")

ENGINE_NAME = "Pocket TTS"
REPO = "kyutai/pocket-tts-without-voice-cloning"
LICENSE = "CC BY 4.0"
ATTRIBUTION = "Pocket TTS by Kyutai, licensed under CC BY 4.0"
# Pinned revisions of the files, matching the version in requirements-tts.txt
# (the library itself pins this one for its voice states).
_VOICES_REVISION = "a7056f505a4a8ca72d8b5fb1440071d6f1a35739"
FAST = "fast"
QUALITY = "quality"


@dataclass(frozen=True)
class Voice:
    """One speaker. Only voices whose source recording has a documented licence
    that allows commercial use are listed (see the docs for each origin)."""

    name: str
    # Native language: in another language the voice may have an accent.
    code: str
    license: str
    source: str
    # Size of the voice state for the fast and the high quality models; 0 for
    # AION's own voices, whose size is read from the file.
    size_fast: int = 0
    size_quality: int = 0
    gender: str = ""
    # AION's own synthetic voice: not in Kyutai's repository, and only usable
    # with the models of its language.
    synthetic: bool = False

    def size(self, tier: str) -> int:
        return self.size_quality if tier == QUALITY else self.size_fast


_VCTK = ("en", "CC BY 4.0", "VCTK, University of Edinburgh")
_DONATED = ("en", "CC0", "Kyutai voice donations")
_ZERO = ("en", "CC0", "Voice-Zero (LibriVox)")
_COMMON = ("CC0", "Mozilla Common Voice")
# (repository, revision) AION's own voices are published at. Empty while no
# place is decided: such a voice then exists only if its file was put on the
# server, and nothing is ever requested for it.
AION_VOICES_SOURCE: Optional[Tuple[str, str]] = None


def _synthetic(name: str, gender: str) -> Voice:
    """A voice designed from a written description; it imitates no real person."""
    return Voice(
        name,
        "it",
        "Apache 2.0 / CC BY 4.0",
        "AION, synthetic",
        gender=gender,
        synthetic=True,
    )


VOICES: Dict[str, Voice] = {
    v.name: v
    for v in (
        Voice("alba", "en", "CC BY 4.0", "Alba MacKenna", 6_244_152, 24_976_728),
        Voice("anna", *_VCTK, 7_620_408, 30_481_760),
        Voice("azelma", *_VCTK, 7_178_040, 28_712_288),
        Voice("charles", *_VCTK, 6_195_000, 24_780_120),
        Voice("eponine", *_VCTK, 6_932_280, 27_729_248),
        Voice("eve", *_VCTK, 6_145_848, 24_583_512),
        Voice("fantine", *_VCTK, 6_440_760, 25_763_160),
        Voice("george", *_VCTK, 5_900_088, 23_600_472),
        Voice("jane", *_VCTK, 7_325_496, 29_302_112),
        Voice("mary", *_VCTK, 5_949_240, 23_797_080),
        Voice("michael", *_VCTK, 7_128_888, 28_515_680),
        Voice("paul", *_VCTK, 6_833_976, 27_336_032),
        Voice("vera", *_VCTK, 6_686_520, 26_746_208),
        Voice("javert", *_DONATED, 6_145_848, 24_583_512),
        Voice("marius", *_DONATED, 6_244_152, 24_976_728),
        Voice("bill_boerst", *_ZERO, 6_539_064, 26_156_376),
        Voice("caro_davy", *_ZERO, 5_064_504, 20_258_136),
        Voice("peter_yearsley", *_ZERO, 3_639_088, 14_556_464),
        Voice("stuart_bell", *_ZERO, 5_064_504, 20_258_136),
        Voice("estelle", "fr", "CC0", "Kyutai recording", 7_571_256, 30_285_152),
        Voice("giovanni", "it", *_COMMON, 4_130_608, 16_522_552),
        Voice("lola", "es", *_COMMON, 5_457_720, 21_831_000),
        Voice("juergen", "de", "CC BY 4.0", "Kyutai", 6_096_696, 24_386_904),
        _synthetic("aion_giulia", "f"),
        _synthetic("aion_elena", "f"),
        _synthetic("aion_sofia", "f"),
        _synthetic("aion_marco", "m"),
        _synthetic("aion_lorenzo", "m"),
    )
}


@dataclass(frozen=True)
class Model:
    """One language in one size: weights, tokenizer and its default voice."""

    name: str
    code: str
    tier: str
    voice: str
    # Folder in the repository, and the library's configuration of the same name.
    folder: str
    weights_revision: str
    tokenizer_revision: str
    # Weights, tokenizer and default voice.
    size_bytes: int


_REV_1E = "1e08e6a23401048648a9fdcfde2f89348215c2a7"
_REV_4E = "4e1e0a3e611c51c0b4ed8174fc10f32a54644303"
_REV_EN_TOKENIZER = "00eac05ed3d16bdc3f6b5d598874019c34a89214"
_REV_FR_TOKENIZER = "8843db76457a91db32077edf8dfcd1c0e3e755fd"


def _model(name, code, voice, folder, weights, tokenizer, weights_bytes) -> Model:
    tier = QUALITY if name.endswith("_24l") else FAST
    size = weights_bytes + 250_000 + VOICES[voice].size(tier)
    return Model(name, code, tier, voice, folder, weights, tokenizer, size)


_FAST_BYTES = 219_029_196
_QUALITY_BYTES = 672_178_676

MODELS: Dict[str, Model] = {
    m.name: m
    for m in (
        _model(n, c, v, f or n, w, t, b)
        for n, c, v, f, w, t, b in (
            ("italian", "it", "giovanni", "", _REV_1E, _REV_4E, _FAST_BYTES),
            ("italian_24l", "it", "giovanni", "", _REV_1E, _REV_4E, _QUALITY_BYTES),
            (
                "english",
                "en",
                "alba",
                "",
                _VOICES_REVISION,
                _REV_EN_TOKENIZER,
                _FAST_BYTES,
            ),
            (
                "english_24l",
                "en",
                "alba",
                "english_2026-09_24l",
                "e7205b6ee50e654a5ea19f0e9df2b0813b05e921",
                _REV_EN_TOKENIZER,
                1_304_206_614,
            ),
            ("french", "fr", "estelle", "", _REV_1E, _REV_FR_TOKENIZER, _FAST_BYTES),
            (
                "french_24l",
                "fr",
                "estelle",
                "",
                _REV_1E,
                _REV_FR_TOKENIZER,
                _QUALITY_BYTES,
            ),
            ("german", "de", "juergen", "", _REV_1E, _REV_4E, _FAST_BYTES),
            ("german_24l", "de", "juergen", "", _REV_4E, _REV_4E, _QUALITY_BYTES),
            ("spanish", "es", "lola", "", _REV_1E, _REV_4E, _FAST_BYTES),
            ("spanish_24l", "es", "lola", "", _REV_4E, _REV_4E, _QUALITY_BYTES),
        )
    )
}
DEFAULT_MODEL = "english"
# Jobs waiting for the single synthesis thread before new ones are refused.
MAX_PENDING = 8
# Voice states of the loaded model kept in memory (15-30 MB each at most).
MAX_STATES = 4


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


def _voice_file(model: Model, voice: str) -> str:
    return f"languages/{model.folder}/embeddings/{voice}.safetensors"


def _files(model: Model) -> Tuple[Tuple[str, str], ...]:
    """(path in the repository, revision) of everything one model needs."""
    base = f"languages/{model.folder}"
    return (
        (f"{base}/model.safetensors", model.weights_revision),
        (f"{base}/tokenizer.json", model.tokenizer_revision),
        (_voice_file(model, model.voice), _VOICES_REVISION),
    )


def installed(name: str) -> bool:
    model = MODELS.get(name)
    if model is None:
        return False
    root = models_dir() / model.name
    return all((root / path).is_file() for path, _ in _files(model))


def _usable(model: Model, voice: str) -> bool:
    """AION's voices were made for one language; the others speak any."""
    found = VOICES.get(voice)
    return found is not None and (not found.synthetic or found.code == model.code)


def voice_path(name: str, voice: str) -> Optional[Path]:
    """Where the state of ``voice`` for model ``name`` lives; None for a pair
    that does not exist. The path is built from the catalogue's own names, never
    from the text received, so a request cannot reach another file."""
    model = MODELS.get(name)
    if model is None or not _usable(model, voice):
        return None
    return models_dir() / model.name / _voice_file(model, VOICES[voice].name)


def voice_installed(name: str, voice: str) -> bool:
    path = voice_path(name, voice)
    return path is not None and path.is_file()


def _source(voice: str) -> Optional[Tuple[str, str]]:
    """(repository, revision) ``voice`` is downloaded from, if anywhere."""
    if VOICES[voice].synthetic:
        return AION_VOICES_SOURCE
    return REPO, _VOICES_REVISION


def voice_offered(name: str, voice: str) -> bool:
    """Whether a menu may list it: on the server, or something can fetch it."""
    if voice_path(name, voice) is None:
        return False
    return voice_installed(name, voice) or _source(voice) is not None


def voice_size(name: str, voice: str) -> Optional[int]:
    """Bytes of the voice file: the published size, else that of the file."""
    path = voice_path(name, voice)
    if path is None:
        return None
    known = VOICES[voice].size(MODELS[name].tier)
    if known:
        return known
    return path.stat().st_size if path.is_file() else None


def _fetch(name: str, path: str, revision: str, repo: str = REPO) -> None:
    from huggingface_hub import hf_hub_download

    hf_hub_download(
        repo_id=repo,
        filename=path,
        revision=revision,
        local_dir=models_dir() / name,
    )


def download(name: str) -> None:
    """Fetch one model (blocking; run it in a thread). Admin action only."""
    for path, revision in _files(MODELS[name]):
        _fetch(name, path, revision)


async def ensure_voice(name: str, voice: str) -> None:
    """Fetch the state of ``voice`` for model ``name`` if it is missing.

    Admin actions only (Try or save). Names come from the catalogue, so no
    other repository or path can be reached."""
    model = MODELS[name]
    if voice not in VOICES or voice_installed(name, voice):
        return
    source = _source(voice) if _usable(model, voice) else None
    if source is None:
        raise LocalTtsError("voice_missing", "The voice file is not on this server")
    repo, revision = source
    try:
        await asyncio.to_thread(_fetch, name, _voice_file(model, voice), revision, repo)
    except Exception as exc:  # network, disk full, Hugging Face errors
        logger.warning("voice %s download failed: %s", voice, type(exc).__name__)
        raise LocalTtsError("voice_download_failed", type(exc).__name__)


def model_for(language: str, configured: str) -> str:
    """The model that speaks ``language`` ("it", "it-IT"): the configured one if
    it is of that language, else an installed one, of the same size if possible."""
    code = (language or "").split("-")[0].lower()
    chosen = MODELS[configured]
    if chosen.code == code and installed(configured):
        return configured
    found = [m for m in MODELS.values() if m.code == code and installed(m.name)]
    found.sort(key=lambda m: m.tier != chosen.tier)
    return found[0].name if found else configured


def voice_for(name: str, configured: str, voice: str) -> str:
    """The voice model ``name`` speaks with. The chosen one belongs to the
    configured language: another language keeps its own voice."""
    same = MODELS[name].code == MODELS[configured].code
    if voice and same and voice_installed(name, voice):
        return voice
    return MODELS[name].voice


# -- synthesis -----------------------------------------------------------------

# One thread: the library is not thread safe, and one sentence at a time keeps
# the CPU available for the rest of the server.
_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="local-tts")
_pending = 0
# The one loaded model, ``(name, model)``, and its recently used voice states;
# touched only by the thread.
_loaded: Optional[Tuple[str, Any]] = None
_states: "OrderedDict[str, Any]" = OrderedDict()
# Seconds of sound made per second of work, last measured for each model.
_speeds: Dict[str, float] = {}


def last_speed(name: str) -> Optional[float]:
    return _speeds.get(name)


def _load(name: str) -> Any:
    """Load ``name`` from local files, replacing the previously loaded model."""
    global _loaded
    if _loaded and _loaded[0] == name:
        return _loaded[1]
    import pocket_tts
    import yaml

    model = MODELS[name]
    root = models_dir() / name
    weights, tokenizer = (root / path for path, _ in _files(model)[:2])
    # The library's own configuration for the model, with every ``hf://``
    # address replaced by a local file, so that loading never downloads.
    shipped = Path(pocket_tts.__file__).parent / "config" / f"{model.folder}.yaml"
    config = yaml.safe_load(shipped.read_text(encoding="utf-8"))
    config["weights_path"] = str(weights)
    config.pop("weights_path_without_voice_cloning", None)
    config["flow_lm"]["lookup_table"]["tokenizer_path"] = str(tokenizer)
    local = root / "config.yaml"
    local.write_text(yaml.safe_dump(config, allow_unicode=True), encoding="utf-8")
    _loaded = None  # free the old weights before loading the new ones
    _states.clear()
    engine = pocket_tts.TTSModel.load_model(config=local)
    _loaded = (name, engine)
    return engine


def _state(engine: Any, name: str, voice: str) -> Any:
    """The voice state, read once: changing voice never reloads the weights."""
    if voice in _states:
        _states.move_to_end(voice)
        return _states[voice]
    path = models_dir() / name / _voice_file(MODELS[name], voice)
    state = engine.get_state_for_audio_prompt(path)
    _states[voice] = state
    while len(_states) > MAX_STATES:
        _states.popitem(last=False)
    return state


def _wav(samples: bytes, rate: int) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as file:
        file.setnchannels(1)
        file.setsampwidth(2)
        file.setframerate(rate)
        file.writeframes(samples)
    return out.getvalue()


def _speak(
    name: str, voice: str, text: str, max_seconds: float, stop: threading.Event
) -> bytes:
    """Runs on the synthesis thread; ``stop`` ends it between two chunks."""
    if stop.is_set():
        return b""
    engine = _load(name)
    state = _state(engine, name, voice)
    rate = int(engine.sample_rate)
    samples = bytearray()
    started = time.monotonic()  # loading is not part of the speed
    for chunk in engine.generate_audio_stream(state, text, stop=stop):
        pcm = (chunk.clamp(-1, 1) * 32767).short()
        samples.extend(pcm.numpy().tobytes())
        if len(samples) > max_seconds * rate * 2:
            stop.set()
            raise LocalTtsError("failed", "The sound is too long")
    elapsed = time.monotonic() - started
    if samples and elapsed > 0 and not stop.is_set():
        _speeds[name] = round(len(samples) / (rate * 2) / elapsed, 2)
    return _wav(bytes(samples), rate) if samples else b""


async def speak(name: str, voice: str, text: str, max_seconds: float) -> bytes:
    """``text`` as a 16-bit mono WAV. Cancelling the caller stops the synthesis."""
    global _pending
    if not library_available():
        raise LocalTtsError("library_missing")
    if not installed(name) or not voice_installed(name, voice):
        raise LocalTtsError("model_missing")
    if _pending >= MAX_PENDING:
        raise LocalTtsError("busy", "Too many sentences are waiting")
    stop = threading.Event()
    _pending += 1
    job = _executor.submit(_speak, name, voice, text, max_seconds, stop)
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
