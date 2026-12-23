"""Speech engine of an agent's microphone and speaker ports.

The one place that answers it, for ``device_listen``, talk, the port tests and
readiness. Administrators set it on the port (``device_ports.speech``); two
agents may use the same phone with different engines.

* ``integrated``: what Settings → Audio says; a speaker port may name its own
  voice of the integrated text to speech;
* ``device``: the device's own recognition / voice;
* ``remote``: a speech service whose address and key are stored on the port
  (global agents only: people never enter an address or a key).

A transcription that fails is an error: the recording goes only where the port
says. See ``docs/devices/speech-engines.md``.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, replace
from typing import Any, Dict, Mapping, Optional, Tuple

from src.data.models import Device, DevicePort
from src.devices import registry
from src.devices.errors import DeviceError
from src.runtime.credential_store import decrypt_value, encrypt_value
from src.tools import local_tts
from src.tools import speech_synthesis as tts

INTEGRATED = "integrated"
DEVICE = "device"
REMOTE = "remote"
MODES = (INTEGRATED, DEVICE, REMOTE)
MICROPHONE = "microphone"
SPEAKER = "speaker"
# The port kinds that have a speech engine, with their default: recordings have
# always been transcribed by the server, speakers have always spoken by
# themselves.
DEFAULT_MODE = {MICROPHONE: INTEGRATED, SPEAKER: DEVICE}
# What a device must declare to use its own engine.
OWN_CAPABILITY = {MICROPHONE: "mic.transcribe", SPEAKER: "speaker.say"}

# The device's own recognition is chosen but it has none: an error, never a
# recording sent to the server instead.
UNSUPPORTED = "unsupported"
UNSUPPORTED_CODE = "speech_engine_unsupported"
UNAVAILABLE = "speech_engine_not_available"

_TIMEOUT_SEC = 30
# What a ``remote`` engine stores besides its key.
_REMOTE_FIELDS = ("base_url", "model", "voice", "speed", "language", "timeout")


@dataclass(frozen=True)
class Speech:
    """The stored choice of one port. The key stays encrypted until used."""

    mode: str
    base_url: str = ""
    api_key_encrypted: str = ""
    model: str = ""
    voice: str = ""
    speed: Optional[float] = None
    language: str = ""
    timeout: int = _TIMEOUT_SEC

    @property
    def api_key(self) -> str:
        return decrypt_value(self.api_key_encrypted) if self.api_key_encrypted else ""


def _load(kind: str, stored: Optional[str]) -> Speech:
    if not stored:
        return Speech(DEFAULT_MODE[kind])
    return Speech(**json.loads(stored))


def of(definition: DevicePort) -> Optional[Speech]:
    """The port's choice, or its kind's default. None for other kinds."""
    if definition.kind not in DEFAULT_MODE:
        return None
    return _load(definition.kind, definition.speech)


def view(definition: DevicePort) -> Optional[Dict[str, Any]]:
    """``speech`` of a port as administrators read it: never the key."""
    speech = of(definition)
    if speech is None:
        return None
    return {
        "mode": speech.mode,
        **{name: getattr(speech, name) for name in _REMOTE_FIELDS},
        "has_key": bool(speech.api_key_encrypted),
    }


def draft(kind: str, stored: Optional[str], values: Mapping[str, Any]) -> Speech:
    """``values`` (the write shape) on top of the saved choice ``stored``.

    ``api_key``: absent or None keeps the saved key, "" removes it. A new
    address never receives the old key.
    """
    mode = values.get("mode")
    if kind not in DEFAULT_MODE or mode not in MODES:
        raise DeviceError(UNAVAILABLE, 422, "This engine is not available here")
    if mode != REMOTE:
        voice = str(values.get("voice") or "").strip()
        if mode != INTEGRATED or kind != SPEAKER or not voice:
            return Speech(mode)
        if voice not in local_tts.VOICES:
            raise DeviceError("speech_voice_unknown", 422, "Unknown voice")
        return Speech(mode, voice=voice)
    previous = _load(kind, stored)
    address = tts.normalize_base_url(
        str(values.get("base_url") or "").strip().rstrip("/")
    )
    if not address:
        raise DeviceError("speech_address_required", 422, "The address is required")
    key = values.get("api_key")
    if key is None:
        encrypted = previous.api_key_encrypted if address == previous.base_url else ""
    else:
        encrypted = encrypt_value(key.strip()) if key.strip() else ""
    voiced = kind == SPEAKER
    return Speech(
        mode=REMOTE,
        base_url=address,
        api_key_encrypted=encrypted,
        model=str(values.get("model") or "").strip(),
        voice=str(values.get("voice") or "").strip() if voiced else "",
        speed=values.get("speed") if voiced else None,
        language=str(values.get("language") or "").strip(),
        timeout=int(values.get("timeout") or _TIMEOUT_SEC),
    )


def dump(speech: Speech) -> str:
    """The column value of ``speech``."""
    data: Dict[str, Any] = {"mode": speech.mode}
    if speech.mode == REMOTE:
        for name in (*_REMOTE_FIELDS, "api_key_encrypted"):
            data[name] = getattr(speech, name)
    elif speech.voice:
        data["voice"] = speech.voice
    return json.dumps(data, sort_keys=True)


# -- what a connected device uses --------------------------------------------


@dataclass(frozen=True)
class Choice:
    """What happens now on one port and device. ``source``: integrated, device,
    remote or unsupported."""

    source: str
    speech: Optional[Speech] = None


INTEGRATED_CHOICE = Choice(INTEGRATED)


def can_use_own(kind: str, child: Device) -> bool:
    return OWN_CAPABILITY[kind] in registry.declared_capabilities(child)


def choice_for(definition: Optional[DevicePort], child: Device) -> Choice:
    """The engine of ``child`` on this port."""
    kind = child.device_class
    speech = (of(definition) if definition is not None else None) or Speech(
        DEFAULT_MODE[kind]
    )
    if speech.mode == REMOTE:
        return Choice(REMOTE, speech)
    if speech.mode == INTEGRATED:
        return Choice(INTEGRATED, speech) if speech.voice else INTEGRATED_CHOICE
    if OWN_CAPABILITY[kind] in registry.effective_capabilities(child):
        return Choice(DEVICE)
    # A speaker that only plays sounds cannot speak by itself: it gets the
    # company's voice. A microphone that cannot recognise speech gets nothing.
    return INTEGRATED_CHOICE if kind == SPEAKER else Choice(UNSUPPORTED)


# -- transcription -----------------------------------------------------------


def require_ready(choice: Choice) -> None:
    """Refuse to record when the recording could not be transcribed."""
    from src.devices import actions
    from src.tools.audio_transcribe import can_decode

    if choice.source == UNSUPPORTED:
        raise DeviceError(
            UNSUPPORTED_CODE, 409, "This device cannot recognise speech by itself"
        )
    if choice.source == INTEGRATED:
        actions.require_transcription()
    elif choice.source == REMOTE and not can_decode():
        raise DeviceError(
            "transcription_unavailable", 503, "Transcription is not ready"
        )


def ready(choice: Choice) -> bool:
    try:
        require_ready(choice)
    except DeviceError:
        return False
    return True


def transcriber(choice: Choice) -> Tuple[Any, Optional[str]]:
    """``(engine, language)`` to transcribe a recording AION received."""
    from src.tools import audio_transcribe as stt

    if choice.source == REMOTE:
        speech = choice.speech
        engine = stt.remote_engine(
            base_url=speech.base_url,
            model=speech.model,
            api_key=speech.api_key,
            timeout=float(speech.timeout),
        )
        return engine, stt.resolve_language(speech.language)
    return stt.build_engine_from_env(), stt.resolve_language("")


# -- voice -------------------------------------------------------------------


def tts_settings(speech: Speech) -> tts.Settings:
    """A port's remote voice as the synthesis module takes it."""
    return tts.Settings(
        mode=tts.MODE_REMOTE,
        base_url=speech.base_url,
        api_key=speech.api_key,
        model=speech.model,
        voice=speech.voice,
        speed=speech.speed,
        language=speech.language,
        timeout=float(speech.timeout),
    )


def voice(definition: Optional[DevicePort], child: Device):
    """``(settings, is_default)`` of the voice a speaker port uses. Settings
    that are not remote mean the device's own voice."""
    choice = choice_for(definition, child)
    if choice.source == REMOTE:
        return tts_settings(choice.speech), False
    if choice.source == DEVICE:
        return tts.Settings(), False
    return integrated_settings(choice.speech)


def integrated_settings(speech: Optional[Speech]) -> Tuple[tts.Settings, bool]:
    """``(settings, is_default)``: Settings → Audio, with the port's own voice
    when it names one and the integrated text to speech is in use."""
    settings = tts.load_settings()
    if speech and speech.voice and settings.mode == tts.MODE_LOCAL:
        return replace(settings, local_voice=speech.voice), False
    return settings, True


async def fetch_voice(speech: Speech) -> None:
    """Get the file of the port's voice (administrators: on save and on Try)."""
    settings, is_default = integrated_settings(speech)
    if speech.mode != INTEGRATED or is_default:
        return
    try:
        await local_tts.ensure_voice(settings.local_model, settings.local_voice)
    except local_tts.LocalTtsError as exc:
        if exc.code == "voice_missing":
            raise DeviceError("speech_voice_not_installed", 422, exc.detail)
        raise DeviceError("speech_voice_download_failed", 502, exc.detail)


def require_voice_installed(speech: Speech) -> None:
    """People pick only among voices already on the server: they download nothing."""
    settings, is_default = integrated_settings(speech)
    if speech.mode == INTEGRATED and not is_default:
        if not local_tts.voice_installed(settings.local_model, speech.voice):
            raise DeviceError(
                "speech_voice_not_installed", 422, "This voice is not on the server"
            )


# -- the integrated engines, as the forms name them --------------------------


def _voices() -> Dict[str, Any]:
    """The voices a speaker port can name, when the integrated text to speech
    speaks. ``installed``: already on the server for the configured model."""
    settings = tts.load_settings()
    if settings.mode != tts.MODE_LOCAL:
        return {}
    model = settings.local_model
    return {
        "default_voice": settings.local_voice or local_tts.MODELS[model].voice,
        "language": local_tts.MODELS[model].code,
        "voices": [
            {
                "name": v.name,
                "language": v.code,
                "installed": local_tts.voice_installed(model, v.name),
            }
            for v in local_tts.VOICES.values()
            if local_tts.voice_offered(model, v.name)
        ],
    }


def integrated_info(kind: str) -> Dict[str, Any]:
    """``{name, source, available}`` of what Settings → Audio configures.
    ``source`` says where the voice or text goes: the AION ``server`` or a
    ``service`` chosen by the company. No address."""
    from src.tools import audio_transcribe as stt

    if kind == MICROPHONE:
        available = stt.transcription_ready()
        if stt.is_remote_stt_enabled():
            model = os.environ.get("AION_STT_MODEL", "").strip()
            return {
                "name": model or "remote service",
                "source": "service",
                "available": available,
            }
        return {
            "name": f"whisper {stt.local_model_name()}",
            "source": "server",
            "available": available,
        }
    provided = getattr(tts, "integrated_info", None)
    if provided is not None:
        return {**provided(), **_voices()}
    settings = tts.load_settings()
    name = " ".join(p for p in (settings.model, settings.voice) if p)
    return {
        "name": (name or "server") if settings.remote else "",
        "source": "service",
        "available": settings.remote,
    }
