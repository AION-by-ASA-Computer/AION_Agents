"""Admin API for the voice that reads answers aloud (Settings → Audio).

Included in the ``/admin`` router (area ``settings``). The values are the
``AION_TTS_*`` variables, stored like the transcription ones; the key is
write-only here. Saving applies at once, without a restart. ``/test`` returns
the sound itself so the administrator hears it in the browser.

The integrated voice (``mode: "local"``) needs its model files: ``/local-models``
lists them with size and licence, and downloads one when the administrator asks,
the same way ``/admin/stt/local-models`` does for transcription.
"""

from __future__ import annotations

import asyncio
import logging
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
from src.tools import local_tts
from src.tools import speech_synthesis as tts

logger = logging.getLogger("aion.admin_tts")

router = APIRouter(prefix="/tts", tags=["admin_tts"])

_TEST_SENTENCE = "This is how AION will sound. Questa è la voce di AION."


class TtsValues(BaseModel):
    """The form. ``api_key``: omitted or null keeps the saved key, "" removes it."""

    # "device" is the former name of "off".
    mode: str = Field(default=tts.MODE_OFF, pattern="^(off|device|local|remote)$")
    local_model: str = Field(default=local_tts.DEFAULT_MODEL, max_length=40)
    local_voice: str = Field(default="", max_length=40)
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
        "local_model": s.local_model,
        "local_voice": s.local_voice,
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


async def _fetch_voice(body: TtsValues) -> None:
    """Trying or saving a voice is what downloads its file."""
    if body.local_voice and body.local_voice not in local_tts.VOICES:
        raise HTTPException(422, {"code": "unknown_voice"})
    if body.mode != tts.MODE_LOCAL:
        return
    voice = body.local_voice or local_tts.MODELS[body.local_model].voice
    try:
        await local_tts.ensure_voice(body.local_model, voice)
    except local_tts.LocalTtsError as exc:
        status = 422 if exc.code == "voice_missing" else 502
        raise HTTPException(status, {"code": exc.code, "message": exc.detail})


@router.get("/settings")
async def get_tts_settings() -> Dict[str, Any]:
    return _view()


@router.put("/settings")
async def put_tts_settings(body: TtsValues) -> Dict[str, Any]:
    if body.mode == tts.MODE_REMOTE and not body.base_url.strip():
        raise HTTPException(422, {"code": "address_required"})
    if body.local_model not in local_tts.MODELS:
        raise HTTPException(422, {"code": "unknown_model"})
    await _fetch_voice(body)
    values = {
        "AION_TTS_MODE": tts.MODE_OFF if body.mode == "device" else body.mode,
        "AION_TTS_LOCAL_MODEL": body.local_model,
        "AION_TTS_LOCAL_VOICE": body.local_voice,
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
    local = body.mode == tts.MODE_LOCAL
    if local and body.local_model not in local_tts.MODELS:
        raise HTTPException(422, {"code": "unknown_model"})
    if not local and not body.base_url.strip():
        raise HTTPException(422, {"code": "address_required"})
    # A missing model is reported by the synthesis; nothing is fetched for it.
    if local and local_tts.installed(body.local_model):
        await _fetch_voice(body)
    settings = replace(
        tts.Settings(),
        mode=tts.MODE_LOCAL if local else tts.MODE_REMOTE,
        local_model=body.local_model,
        local_voice=body.local_voice,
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
        sound = await tts.engine_for(settings).synthesize(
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


# -- integrated voice: model files -------------------------------------------

# State of the single background download. In-process is enough: the backend
# runs with --workers 1 (see CLAUDE.md), and a restart simply forgets it while
# the files already fetched stay on disk for the next attempt.
_download: Dict[str, Any] = {"model": None, "state": "idle", "error": None}
_download_task: Optional[asyncio.Task] = None


def _progress() -> Optional[float]:
    """Share of the running download already on disk (0..1), by size."""
    model = local_tts.MODELS.get(_download["model"] or "")
    if _download["state"] != "running" or model is None:
        return None
    try:
        # Partial files live in a cache folder under the target.
        root = local_tts.models_dir() / model.name
        done = sum(f.stat().st_size for f in root.rglob("*") if f.is_file())
    except OSError:
        return None
    # Never claims 100%: the download task says when it is done.
    return round(min(done / model.size_bytes, 0.99), 3)


def _voice_size(voice: str, tier: str) -> Optional[int]:
    """Size of ``voice`` for a model of ``tier``, from any model that has it."""
    for m in local_tts.MODELS.values():
        size = local_tts.voice_size(m.name, voice) if m.tier == tier else None
        if size:
            return size
    return None


def _models_status() -> Dict[str, Any]:
    """What can be downloaded, under which licence, and what is on disk."""
    return {
        "library_available": local_tts.library_available(),
        "engine": local_tts.ENGINE_NAME,
        "license": local_tts.LICENSE,
        "attribution": local_tts.ATTRIBUTION,
        "source_url": f"https://huggingface.co/{local_tts.REPO}",
        "current": tts.load_settings().local_model,
        "models": [
            {
                "name": m.name,
                "language": m.code,
                "tier": m.tier,
                "voice": m.voice,
                "installed": local_tts.installed(m.name),
                "size_bytes": m.size_bytes,
                "voices_installed": [
                    v for v in local_tts.VOICES if local_tts.voice_installed(m.name, v)
                ],
                "voices_offered": [
                    v for v in local_tts.VOICES if local_tts.voice_offered(m.name, v)
                ],
                # Seconds of sound per second of work, once it has spoken.
                "speed": local_tts.last_speed(m.name),
            }
            for m in local_tts.MODELS.values()
        ],
        "voices": [
            {
                "name": v.name,
                "language": v.code,
                "license": v.license,
                "source": v.source,
                "gender": v.gender,
                "synthetic": v.synthetic,
                "size_fast": _voice_size(v.name, local_tts.FAST),
                "size_quality": _voice_size(v.name, local_tts.QUALITY),
            }
            for v in local_tts.VOICES.values()
            # A voice no model can offer is not listed at all.
            if any(local_tts.voice_offered(m, v.name) for m in local_tts.MODELS)
        ],
        "download": {**_download, "progress": _progress()},
    }


async def _run_download(name: str) -> None:
    """Background task: fetch the model files and record the outcome."""
    try:
        await asyncio.to_thread(local_tts.download, name)
        _download.update(state="done", error=None)
        tts.reset_state()
        logger.info("TTS model %s downloaded", name)
    except Exception as exc:  # network, disk full, Hugging Face errors
        logger.exception("TTS model %s download failed", name)
        _download.update(state="error", error=str(exc)[:500])


@router.get("/local-models")
async def get_local_models() -> Dict[str, Any]:
    return _models_status()


@router.post("/local-models/{name}/download")
async def download_model(name: str) -> Dict[str, Any]:
    """Start downloading one language; poll ``GET /local-models``. Only the
    listed names are accepted, so no other repository or path can be reached."""
    global _download_task
    if name not in local_tts.MODELS:
        raise HTTPException(400, {"code": "unknown_model"})
    if _download["state"] == "running":
        raise HTTPException(409, {"code": "download_in_progress"})
    if not local_tts.installed(name):
        _download.update(model=name, state="running", error=None)
        _download_task = asyncio.create_task(_run_download(name))
    return _models_status()
