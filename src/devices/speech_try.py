""" "Try" of a port's speech engine, for the administrator: a fixed sentence
voiced, or one recording transcribed, with the values in the form. Nothing is
kept, and only the engine being tried is called.
"""

from __future__ import annotations

import base64
import binascii
import tempfile
from pathlib import Path
from typing import Any, Dict

from src.devices import port_speech
from src.devices.errors import DeviceError
from src.tools import speech_synthesis as tts

# A short sentence: 15 seconds, with room for the container's rounding, and the
# size of that much uncompressed audio.
_MAX_SAMPLE_SECONDS = 16
_MAX_SAMPLE_BYTES = 3 * 1024 * 1024
SAMPLE_SENTENCE = "This is how AION will sound. Questa è la voce di AION."


def decode(audio: str) -> bytes:
    """The recording of a test request, refused past the size limit."""
    try:
        data = base64.b64decode(audio, validate=True)
    except (binascii.Error, ValueError):
        raise DeviceError("invalid_recording", 422, "Not a recording")
    if not data:
        raise DeviceError("invalid_recording", 422, "Not a recording")
    if len(data) > _MAX_SAMPLE_BYTES:
        raise DeviceError("media_too_large", 413, "Recording too large")
    return data


async def voice(user_id: str, speech: port_speech.Speech, text: str = "") -> tts.Sound:
    """``speech`` is ``integrated`` or ``remote``. ``502`` with the engine's
    reason when it fails (administrators only)."""
    said = text.strip() or SAMPLE_SENTENCE
    formats = (tts.WAV, tts.MP3)
    try:
        if speech.mode == port_speech.REMOTE:
            engine = tts.OpenAiSpeechEngine(port_speech.tts_settings(speech))
            return await engine.synthesize(said, formats)
        if not port_speech.integrated_info("speaker")["available"]:
            raise DeviceError(port_speech.UNAVAILABLE, 409, "No integrated voice")
        await port_speech.fetch_voice(speech)
        settings, is_default = port_speech.integrated_settings(speech)
        return await tts.synthesize(
            user_id, said, formats, settings=None if is_default else settings
        )
    except tts.SpeechError as exc:
        raise DeviceError(exc.code, 502, exc.detail or exc.code)


async def transcribe(speech: port_speech.Speech, data: bytes) -> Dict[str, Any]:
    """``{ok, text}`` or ``{ok: False, message}`` (the message may quote the
    engine: administrators only)."""
    from src.tools.audio_transcribe import STT_JOB_LOCK, transcribe_audio_to_text

    choice = port_speech.Choice(speech.mode, speech)
    port_speech.require_ready(choice)
    engine, language = port_speech.transcriber(choice)
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "sample"
        path.write_bytes(data)

        def run():
            return transcribe_audio_to_text(
                path,
                engine=engine,
                language=language,
                max_duration_sec=_MAX_SAMPLE_SECONDS,
                quiet=True,
            )

        # One local model for the whole process.
        if engine.name == "local":
            async with STT_JOB_LOCK:
                result = await run()
        else:
            result = await run()
    if result.get("ok") or result.get("error") == "empty":
        return {"ok": True, "text": result.get("text", "")}
    return {"ok": False, "message": str(result.get("message") or "")[:300]}
