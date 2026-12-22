""" "Try" of a speech engine, for the administrator and for people choosing one:
a fixed sentence voiced, or one recording transcribed. Nothing is kept, and only
the engine being tried is called.
"""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Any, Dict

from fastapi import Request

from src.devices import speech_engines
from src.devices.errors import DeviceError
from src.tools import speech_synthesis as tts

# A short sentence: 15 seconds, with room for the container's rounding, and the
# size of that much uncompressed audio.
_MAX_SAMPLE_SECONDS = 16
_MAX_SAMPLE_BYTES = 3 * 1024 * 1024
SAMPLE_SENTENCE = "This is how AION will sound. Questa è la voce di AION."


async def read_sample(request: Request) -> bytes:
    """The raw request body, refused past the size limit while it arrives."""
    data = bytearray()
    async for chunk in request.stream():
        data.extend(chunk)
        if len(data) > _MAX_SAMPLE_BYTES:
            raise DeviceError("media_too_large", 413, "Recording too large")
    return bytes(data)


async def voice(settings: tts.Settings, text: str = "") -> tts.Sound:
    """Raises ``tts.SpeechError``."""
    return await tts.OpenAiSpeechEngine(settings).synthesize(
        text.strip() or SAMPLE_SENTENCE, (tts.WAV, tts.MP3)
    )


async def transcribe(choice: speech_engines.Choice, data: bytes) -> Dict[str, Any]:
    """``{ok, text}`` or ``{ok: False, message}`` (the message is for
    administrators only: it may quote the engine)."""
    from src.tools.audio_transcribe import STT_JOB_LOCK, transcribe_audio_to_text

    speech_engines.require_ready(choice)
    engine, language = speech_engines.transcriber(choice)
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
