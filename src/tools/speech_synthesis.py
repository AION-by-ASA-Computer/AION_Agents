"""Text to speech: integrated on this server, or on a server the company chooses.

One engine interface with two implementations: Pocket TTS on the CPU
(``src/tools/local_tts.py``) and an OpenAI-compatible
``POST {base}/audio/speech``. Used by the device voice (``src/devices/speech.py``),
the "Listen" button of chat messages (``src/speech_messages.py``) and the "Try
the voice" button (``src/api/admin_tts.py``). It is off by default: devices then
use their own voice. The text is never logged, and the key never leaves this
process.

Settings are the ``AION_TTS_*`` variables, saved by admin-ui like the
transcription ones (``AION_STT_*``). See ``docs/configuration/text-to-speech.md``.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import struct
import time
import unicodedata
from collections import OrderedDict
from dataclasses import dataclass, replace
from typing import Any, Dict, List, Optional, Protocol, Sequence, Tuple

import httpx

from src.tools import local_tts

logger = logging.getLogger("aion.speech")

MODE_OFF = "off"
# Former name of "off": saved values and older callers still use it.
MODE_DEVICE = MODE_OFF
MODE_LOCAL = "local"
MODE_REMOTE = "remote"
WAV = "audio/wav"
MP3 = "audio/mpeg"
# ``response_format`` asked to the server for each media type.
_FORMAT_NAMES = {WAV: "wav", MP3: "mp3"}

# Limits of ``GET /v1/devices/media/{id}`` and of one spoken message.
MAX_SOUND_BYTES = 10 * 1024 * 1024
MAX_SOUND_SECONDS = 180.0
DEFAULT_TIMEOUT_SEC = 30.0
# Identical sentences ("Done.", a port test) are not synthesised twice.
_CACHE_SECONDS = 600
_CACHE_BYTES = 16 * 1024 * 1024
_MAX_ERROR_CHARS = 300
# Pieces shorter than this join the next one, to spare requests.
_MIN_PIECE = 40
_MAX_PIECE = 300


class SpeechError(Exception):
    """A synthesis that did not produce usable sound.

    ``code`` is stable; ``detail`` is the server's own words, for the admin only
    (it may repeat what was sent, so it is never logged).
    """

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class Settings:
    """What the administrator chose; ``speed``/``language``/``instructions``
    are sent only when set, because many servers accept only some parameters."""

    mode: str = MODE_OFF
    local_model: str = local_tts.DEFAULT_MODEL
    # Integrated voice; "" is the model's default. ``voice`` is the remote one.
    local_voice: str = ""
    base_url: str = ""
    api_key: str = ""
    model: str = ""
    voice: str = ""
    speed: Optional[float] = None
    language: str = ""
    instructions: str = ""
    timeout: float = DEFAULT_TIMEOUT_SEC

    @property
    def ready(self) -> bool:
        """True when these settings can produce sound right now."""
        if self.mode == MODE_LOCAL:
            return local_tts.library_available() and local_tts.installed(
                self.local_model
            )
        return self.mode == MODE_REMOTE and bool(self.base_url)

    @property
    def remote(self) -> bool:
        """True when AION makes the sound (integrated or voice server), not the
        device. The name predates the integrated voice."""
        return self.ready


@dataclass(frozen=True)
class Sound:
    data: bytes
    mime: str
    seconds: float


def _number(raw: str) -> Optional[float]:
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    return value if value > 0 else None


def load_settings() -> Settings:
    """Read on every call, so a save in admin-ui applies without a restart."""

    def env(name: str) -> str:
        return os.environ.get(f"AION_TTS_{name}", "").strip()

    mode = env("MODE")
    model = env("LOCAL_MODEL")
    voice = env("LOCAL_VOICE")
    return Settings(
        mode=mode if mode in (MODE_LOCAL, MODE_REMOTE) else MODE_OFF,
        local_model=model if model in local_tts.MODELS else local_tts.DEFAULT_MODEL,
        local_voice=voice if voice in local_tts.VOICES else "",
        base_url=normalize_base_url(env("BASE_URL")),
        api_key=env("API_KEY"),
        model=env("MODEL"),
        voice=env("VOICE"),
        speed=_number(env("SPEED")),
        language=env("LANGUAGE"),
        instructions=env("INSTRUCTIONS"),
        timeout=_number(env("TIMEOUT")) or DEFAULT_TIMEOUT_SEC,
    )


def normalize_base_url(url: str) -> str:
    """Base of the service: a pasted full endpoint is accepted too."""
    base = (url or "").strip().rstrip("/")
    return re.sub(r"/audio/(speech|transcriptions|voices)$", "", base)


# -- checking what came back -------------------------------------------------


def _wav(data: bytes) -> Sound:
    """A 16-bit PCM WAV with a clean header.

    Streaming servers write placeholder sizes in the header, which players
    reject, so the file is rebuilt from its format and samples.
    """
    fmt = samples = None
    offset = 12
    while offset + 8 <= len(data):
        name = data[offset : offset + 4]
        size = struct.unpack_from("<I", data, offset + 4)[0]
        body = offset + 8
        if name == b"fmt " and size >= 16 and body + 16 <= len(data):
            fmt = data[body : body + min(size, len(data) - body)]
        elif name == b"data":
            # A size of 0 or beyond the end means "until the end".
            end = body + size if 0 < size <= len(data) - body else len(data)
            samples = data[body:end]
            break
        offset = body + size + (size & 1)
    if fmt is None or not samples:
        raise SpeechError("bad_audio", "The WAV file has no sound")
    kind, channels, rate, _, _, bits = struct.unpack_from("<HHIIHH", fmt)
    if kind == 0xFFFE and len(fmt) >= 26:  # extensible: the real type is inside
        kind = struct.unpack_from("<H", fmt, 24)[0]
    if kind != 1 or bits != 16 or channels not in (1, 2) or not 8000 <= rate <= 48000:
        raise SpeechError("bad_audio", "The WAV file is not 16-bit PCM")
    block = channels * 2
    samples = samples[: len(samples) - len(samples) % block]
    header = struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF",
        36 + len(samples),
        b"WAVE",
        b"fmt ",
        16,
        1,
        channels,
        rate,
        rate * block,
        block,
        16,
        b"data",
        len(samples),
    )
    return Sound(header + samples, WAV, len(samples) / (rate * block))


# MPEG audio layer III tables, by version (3 = MPEG1, 2 = MPEG2, 0 = MPEG2.5).
_MP3_RATES = {3: (44100, 48000, 32000), 2: (22050, 24000, 16000)}
_MP3_RATES[0] = (11025, 12000, 8000)
_MP3_KBPS_1 = (0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320)
_MP3_KBPS_2 = (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160)


def _mp3(data: bytes) -> Sound:
    """An MP3, with its length counted frame by frame (no decoder needed)."""
    offset = 0
    if data[:3] == b"ID3" and len(data) > 10:
        size = 0
        for byte in data[6:10]:
            size = (size << 7) | (byte & 0x7F)
        offset = 10 + size
    seconds = 0.0
    frames = 0
    while offset + 4 <= len(data):
        head = struct.unpack_from(">I", data, offset)[0]
        version, layer = (head >> 19) & 3, (head >> 17) & 3
        bitrate, rate = (head >> 12) & 15, (head >> 10) & 3
        if (head >> 21) != 0x7FF or version == 1 or layer != 1:
            break
        if bitrate in (0, 15) or rate == 3:
            break
        kbps = (_MP3_KBPS_1 if version == 3 else _MP3_KBPS_2)[bitrate]
        hertz = _MP3_RATES[version][rate]
        per_frame = 1152 if version == 3 else 576
        offset += per_frame // 8 * kbps * 1000 // hertz + ((head >> 9) & 1)
        seconds += per_frame / hertz
        frames += 1
    if not frames:
        raise SpeechError("bad_audio", "The answer is not an MP3 file")
    return Sound(data, MP3, seconds)


def check_sound(data: bytes, formats: Sequence[str]) -> Sound:
    """The server's bytes as playable sound of an accepted type."""
    if len(data) > MAX_SOUND_BYTES:
        raise SpeechError("too_large", "The sound is larger than 10 MB")
    if data[:4] == b"RIFF" and data[8:12] == b"WAVE":
        sound = _wav(data)
    elif data[:3] == b"ID3" or (len(data) > 1 and data[0] == 0xFF and data[1] >= 0xE0):
        sound = _mp3(data)
    else:
        raise SpeechError("bad_audio", "The answer is not a WAV or MP3 file")
    if sound.mime not in formats:
        raise SpeechError("bad_audio", f"The server sent {sound.mime}")
    if sound.seconds > MAX_SOUND_SECONDS:
        raise SpeechError("too_long", "The sound is longer than 3 minutes")
    return sound


# -- engines -----------------------------------------------------------------


class SpeechEngine(Protocol):
    async def synthesize(self, text: str, formats: Sequence[str]) -> Sound:
        """``text`` as sound of one of ``formats``, preferred first."""


def _server_message(body: bytes) -> str:
    """The error text of an OpenAI-style (or plain) error answer."""
    text = body.decode("utf-8", "replace")
    try:
        data: Any = json.loads(text)
    except ValueError:
        return " ".join(text.split())[:_MAX_ERROR_CHARS]
    if isinstance(data, dict):
        data = data.get("error") or data.get("detail") or data.get("message") or data
    if isinstance(data, dict):
        data = data.get("message") or data
    return " ".join(str(data).split())[:_MAX_ERROR_CHARS]


def _error_of(status: int, body: bytes) -> SpeechError:
    message = _server_message(body)
    if status in (401, 403):
        return SpeechError("unauthorized", message)
    # A gateway with transcription only has no such route. A server that has it
    # but not the chosen model says so.
    if status in (404, 405) and "model" not in message.lower():
        return SpeechError("no_voice_engine", message)
    return SpeechError("rejected", message or f"HTTP {status}")


class OpenAiSpeechEngine:
    """``POST {base}/audio/speech`` (OpenAI, vLLM-omni, speaches, LiteLLM...)."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def _body(self, text: str, fmt: str, language: str) -> Dict[str, Any]:
        s = self.settings
        body: Dict[str, Any] = {"input": text, "response_format": fmt}
        optional = {
            "model": s.model,
            "voice": s.voice,
            "speed": s.speed,
            "language": language or s.language,
            "instructions": s.instructions,
        }
        body.update({k: v for k, v in optional.items() if v not in (None, "")})
        return body

    async def synthesize(
        self, text: str, formats: Sequence[str], language: str = ""
    ) -> Sound:
        s = self.settings
        headers = {"Authorization": f"Bearer {s.api_key}"} if s.api_key else {}
        fmt = _FORMAT_NAMES.get(formats[0], "wav")
        data = bytearray()
        try:
            # One deadline for the whole answer, not for each read.
            async with asyncio.timeout(s.timeout):
                async with httpx.AsyncClient(timeout=s.timeout) as client:
                    async with client.stream(
                        "POST",
                        f"{s.base_url}/audio/speech",
                        headers=headers,
                        json=self._body(text, fmt, language),
                    ) as response:
                        async for chunk in response.aiter_bytes():
                            data.extend(chunk)
                            if len(data) > MAX_SOUND_BYTES:
                                raise SpeechError(
                                    "too_large", "The sound is larger than 10 MB"
                                )
                        if response.status_code >= 300:
                            raise _error_of(response.status_code, bytes(data[:4096]))
        except (TimeoutError, httpx.TimeoutException):
            raise SpeechError("timeout", f"No answer within {s.timeout:.0f} s")
        except (httpx.HTTPError, httpx.InvalidURL, ValueError) as exc:
            raise SpeechError("unreachable", type(exc).__name__)
        return check_sound(bytes(data), formats)


class LocalSpeechEngine:
    """The integrated voice. It produces WAV only; ``speed``, ``voice`` and
    ``instructions`` belong to remote servers and are ignored."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    async def synthesize(
        self, text: str, formats: Sequence[str], language: str = ""
    ) -> Sound:
        if WAV not in formats:
            raise SpeechError("bad_audio", "The integrated voice produces WAV only")
        configured = self.settings.local_model
        name = local_tts.model_for(language, configured)
        voice = local_tts.voice_for(name, configured, self.settings.local_voice)
        try:
            data = await local_tts.speak(name, voice, text, MAX_SOUND_SECONDS)
        except local_tts.LocalTtsError as exc:
            raise SpeechError(exc.code, exc.detail)
        return check_sound(data, formats)


def engine_for(settings: Settings) -> SpeechEngine:
    """The engine of ``settings``, without the cache (used by the "Try" buttons)."""
    if settings.mode == MODE_LOCAL:
        return LocalSpeechEngine(settings)
    return OpenAiSpeechEngine(settings)


@dataclass(frozen=True)
class IntegratedTts:
    """What Settings -> Audio offers as "Integrated TTS"."""

    ready: bool
    name: str
    # "" | "off" | "library_missing" | "model_missing" | "address_missing"
    reason: str


def integrated_status() -> IntegratedTts:
    """Cheap and synchronous: whether the integrated voice can be used, and its
    display name. Used by the device settings and by chat."""
    s = load_settings()
    if s.mode == MODE_LOCAL:
        chosen = ", ".join(p for p in (s.local_model, s.local_voice) if p)
        name = f"{local_tts.ENGINE_NAME} ({chosen})"
        if not local_tts.library_available():
            return IntegratedTts(False, name, "library_missing")
        if not local_tts.installed(s.local_model):
            return IntegratedTts(False, name, "model_missing")
        return IntegratedTts(True, name, "")
    if s.mode == MODE_REMOTE:
        name = " / ".join(part for part in (s.model, s.voice) if part) or "TTS"
        if not s.base_url:
            return IntegratedTts(False, name, "address_missing")
        return IntegratedTts(True, name, "")
    return IntegratedTts(False, "", "off")


def integrated_info() -> Dict[str, Any]:
    """``integrated_status`` as the device settings show it. ``source``: "server"
    for the local model, "service" for a voice server."""
    mode = load_settings().mode
    status = integrated_status()
    return {
        "available": status.ready,
        "name": status.name if status.ready else "",
        "source": "service" if mode == MODE_REMOTE else "server",
    }


# -- synthesis with cache, one at a time per user ----------------------------

_cache: "OrderedDict[str, Tuple[float, Sound]]" = OrderedDict()
_locks: Dict[str, asyncio.Lock] = {}
# Code of the last failed synthesis (empty after a success), for readiness.
_last_error: str = ""


def last_error() -> str:
    return _last_error


def reset_state() -> None:
    """Forget cached sounds and the last outcome (settings changed, tests)."""
    global _last_error
    _cache.clear()
    _locks.clear()
    _last_error = ""


def _cache_key(settings: Settings, text: str, formats, language: str) -> str:
    parts = repr((replace(settings, api_key=""), tuple(formats), language, text))
    return hashlib.sha256(parts.encode()).hexdigest()


def _remember(key: str, sound: Sound) -> None:
    _cache[key] = (time.monotonic() + _CACHE_SECONDS, sound)
    while sum(len(s.data) for _, s in _cache.values()) > _CACHE_BYTES:
        _cache.popitem(last=False)


async def synthesize(
    user: str,
    text: str,
    formats: Sequence[str] = (WAV,),
    language: str = "",
    settings: Optional[Settings] = None,
) -> Sound:
    """``text`` for ``user`` with the voice of Settings -> Audio, or the one in
    ``settings`` (the engine a speaker chose).

    Raises ``SpeechError``. Cancelling the caller drops the request.
    """
    global _last_error
    # Readiness reports the health of the default only.
    default = settings is None
    settings = settings or load_settings()
    if settings.mode == MODE_LOCAL:
        # The language picks the model, so it must be part of the cache key.
        language = language or settings.language
    elif not settings.remote:
        raise SpeechError("not_configured")
    key = _cache_key(settings, text, formats, language)
    async with _locks.setdefault(user, asyncio.Lock()):
        found = _cache.get(key)
        if found and found[0] > time.monotonic():
            _cache.move_to_end(key)
            return found[1]
        try:
            sound = await engine_for(settings).synthesize(text, formats, language)
        except SpeechError as exc:
            if default:
                _last_error = exc.code
            logger.warning("speech synthesis failed: %s", exc.code)
            raise
        if default:
            _last_error = ""
        _remember(key, sound)
        return sound


# -- text ----------------------------------------------------------------------

_CODE_BLOCK = re.compile(r"```.*?(```|\Z)", re.DOTALL)
_IMAGE_OR_LINK = re.compile(r"!?\[([^\]]*)\]\([^)]*\)")
_URL = re.compile(r"\b(?:https?://|www\.)\S+")
_LINE_MARK = re.compile(r"^\s*(?:#{1,6}\s+|>\s*|[-*+•]\s+)")
_EMPHASIS = re.compile(r"(\*\*|__|~~|`|(?<!\w)[*_]|[*_](?!\w))")


def _is_emoji(char: str) -> bool:
    code = ord(char)
    if code in (0x200D, 0xFE0F, 0x20E3) or 0x1F3FB <= code <= 0x1F3FF:
        return True
    # Symbols from the arrows up; "°" and currency signs stay.
    return code >= 0x2190 and unicodedata.category(char) == "So"


def clean_for_speech(text: str) -> str:
    """``text`` as it should be said: no markdown, links, code or emoji."""
    text = _CODE_BLOCK.sub("\n", str(text or ""))
    text = _URL.sub("", _IMAGE_OR_LINK.sub(r"\1", text))
    lines = []
    for line in text.splitlines():
        # Table borders and rules carry no words.
        if re.fullmatch(r"[\s|:\-=*_]*", line):
            continue
        line = _EMPHASIS.sub("", _LINE_MARK.sub("", line))
        if "|" in line:
            line = ", ".join(c.strip() for c in line.split("|") if c.strip())
        line = "".join(c for c in line if not _is_emoji(c))
        line = " ".join(line.split())
        if line:
            lines.append(line)
    return "\n".join(lines)


def split_sentences(text: str) -> List[str]:
    """Pieces to synthesise one by one; the first stays short so it starts soon."""
    parts: List[str] = []
    for part in re.split(r"(?<=[.!?…;:。！？])\s+|\n+", text):
        part = part.strip()
        while len(part) > _MAX_PIECE:
            cut = part.rfind(", ", 0, _MAX_PIECE) + 1
            if cut <= 0:
                cut = part.rfind(" ", 0, _MAX_PIECE)
            if cut <= 0:
                cut = _MAX_PIECE
            parts.append(part[:cut].strip())
            part = part[cut:].strip()
        if part:
            parts.append(part)
    pieces: List[str] = []
    for part in parts:
        if (
            len(pieces) > 1
            and len(pieces[-1]) < _MIN_PIECE
            and len(pieces[-1]) + len(part) < _MAX_PIECE
        ):
            pieces[-1] = f"{pieces[-1]} {part}"
        else:
            pieces.append(part)
    return pieces


def limit_text(text: str, maximum: int) -> str:
    """At most ``maximum`` characters, cut at the end of a sentence if possible."""
    if len(text) <= maximum:
        return text
    head = text[:maximum]
    end = max(head.rfind(mark) for mark in (". ", "! ", "? ", ".\n", "\n"))
    return head[: end + 1].rstrip() if end > maximum // 3 else head.rstrip()
