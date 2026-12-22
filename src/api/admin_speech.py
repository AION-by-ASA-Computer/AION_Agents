"""Admin API of the speech engine catalogue (Settings → Audio, "Other engines",
and the device dialogs).

Included in the ``/admin`` router: reading needs the area ``settings`` or
``devices``, writing ``settings``. Keys are write-only.
"""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, Field

from src.api.auth_login import ChatAuthIdentity, require_admin_role
from src.api.device_common import device_errors
from src.data.audit import record_admin_action
from src.data.models import SpeechEngine
from src.devices import settings as device_settings
from src.devices import speech_engines as engines
from src.devices.errors import DeviceError
from src.tools import speech_synthesis as tts

router = APIRouter(prefix="/speech/engines", tags=["admin_speech"])

_MAX_SAMPLE_BYTES = 5 * 1024 * 1024
_SAMPLE_SENTENCE = "This is how AION will sound. Questa è la voce di AION."
_ONE_LINE = r"^[^\r\n]*$"


class EngineBody(BaseModel):
    """``api_key``: omitted keeps the saved key, "" removes it."""

    kind: str = Field(..., pattern="^(stt|tts)$")
    name: str = Field(..., min_length=1, max_length=120, pattern=_ONE_LINE)
    base_url: str = Field(..., max_length=500, pattern=r"^https?://\S+$")
    api_key: Optional[str] = Field(None, max_length=2000, pattern=_ONE_LINE)
    model: str = Field("", max_length=200, pattern=_ONE_LINE)
    voice: str = Field("", max_length=200, pattern=_ONE_LINE)
    speed: Optional[float] = Field(None, ge=0.25, le=4)
    language: str = Field("", max_length=16, pattern=r"^[A-Za-z-]*$")
    timeout: int = Field(30, ge=1, le=120)
    available_to_users: bool = False
    enabled: bool = True


class SampleBody(BaseModel):
    text: str = Field("", max_length=300)


def _view(row: SpeechEngine, devices: int = 0) -> Dict[str, Any]:
    return {
        "id": row.id,
        "kind": row.kind,
        "name": row.name,
        "base_url": row.base_url,
        "has_key": bool(row.api_key_encrypted),
        "model": row.model or "",
        "voice": row.voice or "",
        "speed": row.speed,
        "language": row.language or "",
        "timeout": row.timeout,
        "available_to_users": row.available_to_users,
        "enabled": row.enabled,
        # How many devices chose it: shown before deleting.
        "devices": devices,
    }


async def _audit(auth: ChatAuthIdentity, operation: str, engine_id: str) -> None:
    await record_admin_action(
        tenant_id=device_settings.tenant_id(),
        actor=auth.identifier or "admin",
        operation=operation,
        resource_type="speech_engine",
        resource_id=engine_id,
    )


async def _save(body: EngineBody, engine_id: Optional[str]) -> SpeechEngine:
    values = body.model_dump(exclude={"api_key"})
    base = values["base_url"].strip().rstrip("/")
    values["base_url"] = tts.normalize_base_url(base)
    key = None if body.api_key is None else body.api_key.strip()
    return await engines.save_engine(
        device_settings.tenant_id(), engine_id, values, key
    )


@router.get("")
async def list_speech_engines(kind: Optional[str] = None) -> Dict[str, Any]:
    tenant = device_settings.tenant_id()
    used = await engines.usage(tenant)
    return {
        "items": [
            _view(row, used.get(row.id, 0))
            for row in await engines.list_engines(tenant, kind)
        ],
        "defaults": {k: {"name": engines.default_name(k)} for k in engines.KINDS},
    }


@router.post("", status_code=201)
@device_errors
async def add_speech_engine(
    body: EngineBody, auth: ChatAuthIdentity = Depends(require_admin_role)
) -> Dict[str, Any]:
    row = await _save(body, None)
    await _audit(auth, "speech_engine.create", row.id)
    return _view(row)


@router.put("/{engine_id}")
@device_errors
async def change_speech_engine(
    engine_id: str,
    body: EngineBody,
    auth: ChatAuthIdentity = Depends(require_admin_role),
) -> Dict[str, Any]:
    row = await _save(body, engine_id)
    await _audit(auth, "speech_engine.update", row.id)
    tts.reset_state()
    used = await engines.usage(row.tenant_id)
    return _view(row, used.get(row.id, 0))


@router.delete("/{engine_id}")
@device_errors
async def delete_speech_engine(
    engine_id: str, auth: ChatAuthIdentity = Depends(require_admin_role)
) -> Dict[str, Any]:
    devices = await engines.delete_engine(device_settings.tenant_id(), engine_id)
    await _audit(auth, "speech_engine.delete", engine_id)
    return {"ok": True, "devices": devices}


@router.post("/{engine_id}/test")
@device_errors
async def test_speech_engine(engine_id: str, request: Request) -> Response:
    """Voice: ``{text?}`` in, the sound out. Transcription: a recording in (the
    raw body), ``{ok, text | message}`` out."""
    row = await engines.get_engine(engine_id, device_settings.tenant_id())
    if row is None:
        raise DeviceError("speech_engine_not_found", 404)
    data = bytearray()
    async for chunk in request.stream():
        data.extend(chunk)
        if len(data) > _MAX_SAMPLE_BYTES:
            raise DeviceError("media_too_large", 413, "Recording too large")
    if row.kind == engines.TTS:
        text = SampleBody.model_validate_json(bytes(data) or b"{}").text
        try:
            sound = await tts.OpenAiSpeechEngine(engines.tts_settings(row)).synthesize(
                text.strip() or _SAMPLE_SENTENCE, (tts.WAV, tts.MP3)
            )
        except tts.SpeechError as exc:
            raise DeviceError(exc.code, 502, exc.detail or exc.code)
        return Response(
            sound.data, media_type=sound.mime, headers={"Cache-Control": "no-store"}
        )
    return await _transcribe_sample(row, bytes(data))


async def _transcribe_sample(row: SpeechEngine, data: bytes) -> Response:
    """Transcribe what the administrator just said; nothing is kept."""
    from fastapi.responses import JSONResponse

    from src.tools.audio_transcribe import transcribe_audio_to_text

    choice = engines.Choice(engines.CATALOGUE, row)
    engines.require_ready(choice)
    engine, language = engines.transcriber(choice)
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "sample"
        path.write_bytes(data)
        result = await transcribe_audio_to_text(
            path, engine=engine, language=language, max_duration_sec=30
        )
    if result.get("ok") or result.get("error") == "empty":
        return JSONResponse({"ok": True, "text": result.get("text", "")})
    return JSONResponse(
        {"ok": False, "message": str(result.get("message") or "")[:300]}
    )
