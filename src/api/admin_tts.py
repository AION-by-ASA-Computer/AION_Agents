"""Admin API for the voice that reads answers aloud (Settings → Audio).

Included in the ``/admin`` router (area ``settings``). The values are the
``AION_TTS_*`` variables, stored like the transcription ones; the key is
write-only here. Saving applies at once, without a restart. ``/test`` returns
the sound itself so the administrator hears it in the browser.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any, Dict, List, Optional

import httpx
from fastapi import APIRouter, HTTPException, Response
from pydantic import BaseModel, Field

from src.runtime.env_sync import (
    load_base_env,
    load_merged_env,
    reload_env_into_process,
    write_admin_overrides,
)
from src.tools import speech_synthesis as tts

router = APIRouter(prefix="/tts", tags=["admin_tts"])

_TEST_SENTENCE = "This is how AION will sound. Questa è la voce di AION."


class TtsValues(BaseModel):
    """The form. ``api_key``: omitted or null keeps the saved key, "" removes it."""

    mode: str = Field(default=tts.MODE_DEVICE, pattern="^(device|remote)$")
    base_url: str = Field(default="", max_length=500, pattern=r"^(https?://\S+)?$")
    api_key: Optional[str] = Field(default=None, max_length=2000, pattern=r"^[^\r\n]*$")
    model: str = Field(default="", max_length=200, pattern=r"^[^\r\n]*$")
    voice: str = Field(default="", max_length=200, pattern=r"^[^\r\n]*$")
    speed: Optional[float] = Field(default=None, ge=0.25, le=4)
    language: str = Field(default="", max_length=16, pattern=r"^[A-Za-z-]*$")
    instructions: str = Field(default="", max_length=500, pattern=r"^[^\r\n]*$")
    timeout: int = Field(default=30, ge=1, le=120)


class TtsTest(TtsValues):
    text: str = Field(default="", max_length=300)


def _view() -> Dict[str, Any]:
    """Saved values, without the key."""
    s = tts.load_settings()
    return {
        "mode": s.mode,
        "base_url": s.base_url,
        "has_key": bool(s.api_key),
        "model": s.model,
        "voice": s.voice,
        "speed": s.speed,
        "language": s.language,
        "instructions": s.instructions,
        "timeout": int(s.timeout),
    }


def _key_for(body: TtsValues) -> str:
    """The typed key, else the saved one, but only towards the saved address:
    a changed address never receives the old key."""
    if body.api_key is not None:
        return body.api_key.strip()
    saved = tts.load_settings()
    same = tts.normalize_base_url(body.base_url) == saved.base_url
    return saved.api_key if same else ""


@router.get("/settings")
async def get_tts_settings() -> Dict[str, Any]:
    return _view()


@router.put("/settings")
async def put_tts_settings(body: TtsValues) -> Dict[str, Any]:
    if body.mode == tts.MODE_REMOTE and not body.base_url.strip():
        raise HTTPException(422, {"code": "address_required"})
    values = {
        "AION_TTS_MODE": body.mode,
        "AION_TTS_BASE_URL": tts.normalize_base_url(body.base_url),
        "AION_TTS_API_KEY": _key_for(body),
        "AION_TTS_MODEL": body.model.strip(),
        "AION_TTS_VOICE": body.voice.strip(),
        "AION_TTS_SPEED": "" if body.speed is None else str(body.speed),
        "AION_TTS_LANGUAGE": body.language,
        "AION_TTS_INSTRUCTIONS": body.instructions.strip(),
        "AION_TTS_TIMEOUT": str(body.timeout),
    }
    # The override file keeps only what is passed in: send the whole environment
    # with these keys changed, as ``POST /admin/settings`` does.
    merged = {**load_base_env(), **load_merged_env(), **values}
    write_admin_overrides(merged)
    reload_env_into_process()
    tts.reset_state()
    return _view()


@router.post("/test")
async def test_voice(body: TtsTest) -> Response:
    """Synthesise one sentence with the values in the form, saved or not."""
    if not body.base_url.strip():
        raise HTTPException(422, {"code": "address_required"})
    settings = replace(
        tts.Settings(),
        mode=tts.MODE_REMOTE,
        base_url=tts.normalize_base_url(body.base_url),
        api_key=_key_for(body),
        model=body.model.strip(),
        voice=body.voice.strip(),
        speed=body.speed,
        language=body.language,
        instructions=body.instructions.strip(),
        timeout=float(body.timeout),
    )
    try:
        sound = await tts.OpenAiSpeechEngine(settings).synthesize(
            body.text.strip() or _TEST_SENTENCE, (tts.WAV, tts.MP3)
        )
    except tts.SpeechError as exc:
        raise HTTPException(502, {"code": exc.code, "message": exc.detail})
    return Response(
        sound.data, media_type=sound.mime, headers={"Cache-Control": "no-store"}
    )


def _voice_names(data: Any) -> List[str]:
    """Names from the shapes servers use: a list, or ``{voices|data: [...]}``,
    of strings or ``{id|voice_id|name}``."""
    if isinstance(data, dict):
        data = data.get("voices") or data.get("data") or []
    names = []
    for item in data if isinstance(data, list) else []:
        if isinstance(item, dict):
            item = item.get("id") or item.get("voice_id") or item.get("name")
        if isinstance(item, str) and item:
            names.append(item[:200])
    return names[:500]


@router.post("/voices")
async def list_voices(body: TtsValues) -> Dict[str, List[str]]:
    """Suggestions only: many servers have no voice list, so none is not an error."""
    base = tts.normalize_base_url(body.base_url)
    if not base:
        return {"voices": []}
    key = _key_for(body)
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            response = await client.get(f"{base}/audio/voices", headers=headers)
        if response.status_code != 200:
            return {"voices": []}
        return {"voices": _voice_names(response.json())}
    except (httpx.HTTPError, httpx.InvalidURL, ValueError):
        return {"voices": []}
