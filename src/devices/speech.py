"""The server voice on devices: sound a node fetches, and speaking on a port.

With a voice server configured (``src/tools/speech_synthesis.py``), a speaker
that can play sound gets it sentence by sentence through ``speaker.play``; the
next sentence is made while the current one plays. If anything about the sound
fails, the rest is said with the device's own voice (``speaker.say``), never
repeating what was already heard.

The sounds live in memory only, for a few minutes, readable by the one node they
were made for (``GET /v1/devices/media/{id}``); they are never stored or listed.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
import time
from typing import Any, Dict, Optional, Sequence, Tuple

from src.devices import actions, bindings, port_speech, registry
from src.devices.errors import DeviceError
from src.devices.protocol import vocabulary as v
from src.tools import speech_synthesis as tts

logger = logging.getLogger("aion.devices.speech")

PATH_PREFIX = "/v1/devices/media/"
KEEP_SECONDS = 300
# All sounds waiting to be fetched; the oldest go first beyond this.
_MAX_BYTES = 64 * 1024 * 1024
# Failures of ``speaker.play`` that the device's own voice can make up for.
# Anything else (privacy pause, permission, busy) must not be talked around.
_FALLBACK_CODES = {
    "device_error",
    "media_upload_failed",
    "media_type_not_allowed",
    "unsupported",
}

# media id -> (node id, expires, sound)
_sounds: Dict[str, Tuple[str, float, tts.Sound]] = {}


def put(node_id: str, sound: tts.Sound, extra_seconds: float = 0) -> str:
    """Keep ``sound`` for ``node_id``; returns its ``mediaPath``.

    ``extra_seconds``: time the node spends on what comes before this sound.
    """
    now = time.monotonic()
    for key in [k for k, item in _sounds.items() if item[1] <= now]:
        del _sounds[key]
    total = sum(len(item[2].data) for item in _sounds.values()) + len(sound.data)
    while _sounds and total > _MAX_BYTES:
        total -= len(_sounds.pop(next(iter(_sounds)))[2].data)
    media_id = f"snd_{secrets.token_urlsafe(18)}"
    _sounds[media_id] = (node_id, now + KEEP_SECONDS + extra_seconds, sound)
    return PATH_PREFIX + media_id


def get(node_id: str, media_id: str) -> Optional[tts.Sound]:
    """The sound, only for the node it was made for and while it lasts."""
    item = _sounds.get(media_id)
    if item is None or item[0] != node_id or item[1] <= time.monotonic():
        return None
    return item[2]


def drop(path: str) -> None:
    _sounds.pop(path.removeprefix(PATH_PREFIX), None)


def reset_state() -> None:
    _sounds.clear()
    tts.reset_state()


def formats_of(child: Any) -> Sequence[str]:
    """What a speaker plays, preferred first. WAV is mandatory in ADL, so it is
    assumed when nothing is declared; MP3 is smaller when the device takes it."""
    declared = (registry.manifest_of(child).get("capabilities") or {}).get(
        "speaker.play"
    )
    found = declared.get("formats") if isinstance(declared, dict) else None
    if isinstance(found, list) and tts.MP3 in found:
        return (tts.MP3, tts.WAV)
    return (tts.WAV,)


async def _say(
    turn: actions.Turn, port: bindings.Port, text: str, language: Optional[str]
) -> None:
    args: Dict[str, Any] = {"text": text[: v.SAY_MAX_CHARS]}
    if language:
        args["language"] = language[:16]
    await actions.invoke(turn, port, "speaker.say", args, timeout=60)


async def speak(
    turn: actions.Turn,
    port: bindings.Port,
    text: str,
    language: Optional[str] = None,
) -> Dict[str, Any]:
    """Say ``text`` on a speaker port.

    Returns ``{delivered, voice}`` (``server`` or ``device``), plus ``warning``
    with the reason when the server voice was wanted and could not be used.
    Cancelling stops the synthesis and the sound.
    """
    spoken = tts.limit_text(tts.clean_for_speech(text), v.SAY_MAX_CHARS)
    out: Dict[str, Any] = {"delivered": "spoken", "voice": "device"}
    if not spoken:
        return out
    granted = registry.effective_capabilities(port.child)
    settings, is_default = port_speech.voice(port.definition, port.child)
    if not (settings.remote and "speaker.play" in granted):
        await _say(turn, port, spoken, language)
        return out

    pieces = tts.split_sentences(spoken)
    formats = formats_of(port.child)

    def make(index: int) -> Optional[asyncio.Task]:
        if index >= len(pieces):
            return None
        return asyncio.create_task(
            tts.synthesize(
                turn.user_id,
                pieces[index],
                formats,
                language or "",
                None if is_default else settings,
            )
        )

    ahead = make(0)
    done = 0
    try:
        while done < len(pieces):
            sound = await ahead
            ahead = make(done + 1)
            path = put(port.node.id, sound)
            try:
                await actions.invoke(
                    turn,
                    port,
                    "speaker.play",
                    {"mediaPath": path},
                    timeout=sound.seconds + 20,
                )
            finally:
                drop(path)
            done += 1
        out["voice"] = "server"
    except (tts.SpeechError, DeviceError) as exc:
        if isinstance(exc, DeviceError) and exc.code not in _FALLBACK_CODES:
            raise
        if "speaker.say" not in granted:
            raise DeviceError(
                "voice_unavailable", 503, "The voice could not be produced"
            )
        logger.warning("server voice not used: %s", exc.code)
        out["warning"] = exc.code
        await _say(turn, port, " ".join(pieces[done:]), language)
    finally:
        if ahead is not None and not ahead.done():
            ahead.cancel()
        elif ahead is not None and not ahead.cancelled():
            ahead.exception()  # retrieved: a failure was already reported
    return out
