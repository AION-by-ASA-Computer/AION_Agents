"""Ports of agents and requirement checks (admin area ``devices``).

* ``/admin/devices/ports/{agent}``: define what an agent needs and connect
  company devices; ``.../test`` uses the connected device once.
* ``/admin/devices/readiness``: what is missing before ports can work.

Private agents (``usr_*``) are never managed here: their owner does, from the
user API. Included before ``admin_devices`` so these paths are not read as
node ids. See ``docs/devices/``.
"""

from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Response
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field

from src.access import manage
from src.access.admin_areas import AREAS
from src.access.policy import admin_areas
from src.access.private_profiles import is_private_slug
from src.access.principal import load_principal
from src.api.auth_login import (
    ChatAuthIdentity,
    admin_password_auth_enabled,
    require_admin_role,
)
from src.api.device_common import SpeechBody, device_errors, profile_slug_or_404
from src.devices import (
    media,
    port_speech,
    port_test,
    port_views,
    ports,
    readiness,
    service,
    speech_try,
)
from src.devices import settings as device_settings
from src.devices.errors import DeviceError

router = APIRouter(
    prefix="/admin/devices",
    tags=["admin-devices"],
    dependencies=[Depends(require_admin_role)],
)


class PortDefinitionBody(BaseModel):
    """Full definition; ``device_id`` (company ports) is left as is when
    omitted and disconnects when null."""

    kind: str = Field(..., max_length=16)
    provided_by: str = Field(..., max_length=8)
    required: bool = False
    consent_min: Optional[str] = Field(None, max_length=16)
    description: Optional[str] = Field(None, max_length=ports.DESCRIPTION_MAX)
    facing: Optional[str] = Field(None, max_length=8)
    device_id: Optional[str] = Field(None, max_length=64)
    # Microphones and speakers: the speech engine; omitted keeps it. Only
    # admins of the agents (area ``profiles``) may change it.
    speech: Optional[SpeechBody] = None


class SpeechTestBody(BaseModel):
    """ "Try" of the values in the form, saved or not. ``port`` lends its saved
    key when the address is unchanged. Speaker: ``text`` to say. Microphone:
    ``audio``, a base64 recording of at most 15 seconds."""

    kind: str = Field(..., max_length=16)
    port: Optional[str] = Field(None, max_length=ports.PORT_MAX)
    speech: SpeechBody
    text: str = Field("", max_length=300)
    audio: str = Field("", max_length=4_200_000)


def _profile(agent: str):
    """The global agent ``agent`` (``404 agent_not_found``)."""
    from src.agent_profile import profile_manager

    slug = profile_slug_or_404(agent)
    if is_private_slug(slug):
        raise HTTPException(404, detail={"code": "agent_not_found"})
    return profile_manager.resolve_profile(agent)


def _actor(auth: ChatAuthIdentity) -> str:
    return auth.identifier or auth.user_row_id or "admin"


async def _areas(auth: ChatAuthIdentity):
    """Admin areas of the caller (all of them when admin auth is off)."""
    if not admin_password_auth_enabled() or not auth.user_row_id:
        return AREAS
    principal = await load_principal(auth.user_row_id, device_settings.tenant_id())
    return tuple(admin_areas(principal))


async def _readiness(agent: Optional[str], auth: ChatAuthIdentity) -> Dict[str, Any]:
    tenant = device_settings.tenant_id()
    profile, kinds = None, None
    if agent:
        profile = _profile(agent)
        defined = await ports.list_definitions(tenant, profile_slug=profile.slug)
        kinds = {d.kind for d in defined}
    items = await readiness.checks(
        tenant, kinds=kinds, profile=profile, areas=await _areas(auth)
    )
    return {"ready": not readiness.missing_kinds(items), "items": items}


async def _require_agent_admin(auth: ChatAuthIdentity, slug: str) -> None:
    """Where recordings and texts go is decided by whoever administers the
    agent, not only its devices (``403``)."""
    if "profiles" not in await _areas(auth):
        raise HTTPException(403, detail={"code": "speech_needs_agent_admin"})
    await manage.ensure_can_manage(auth, manage.RT_PROFILE, slug)


@router.get("/readiness")
@device_errors
async def get_readiness(
    agent: Optional[str] = None,
    auth: ChatAuthIdentity = Depends(require_admin_role),
) -> Dict[str, Any]:
    return await _readiness(agent, auth)


@router.post("/readiness/vision-test")
@device_errors
async def run_vision_test(
    agent: Optional[str] = None,
    auth: ChatAuthIdentity = Depends(require_admin_role),
) -> Dict[str, Any]:
    ok = await readiness.test_vision(
        device_settings.tenant_id(), _profile(agent) if agent else None
    )
    return {"ok": ok, **await _readiness(agent, auth)}


@router.get("/test-media/{media_id}")
async def get_test_media(media_id: str) -> FileResponse:
    """A capture taken with the "Test" button, and nothing else."""
    tenant = device_settings.tenant_id()
    missing = HTTPException(404, detail={"code": "media_not_found"})
    if not port_test.is_test_media(media_id, tenant):
        raise missing
    row = await media.get_media(media_id, tenant)
    if row is None or not media.file_of(row).is_file():
        raise missing
    return FileResponse(
        media.file_of(row),
        media_type=row.mime,
        headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"},
    )


@router.get("/ports/{agent}")
@device_errors
async def list_agent_ports(agent: str) -> Dict[str, Any]:
    profile = _profile(agent)
    return {
        "items": await port_views.admin_ports(device_settings.tenant_id(), profile),
        # The "integrated" option of the form: its real name, and whether
        # Settings → Audio has it configured.
        "speech_defaults": {
            kind: port_speech.integrated_info(kind) for kind in port_speech.DEFAULT_MODE
        },
    }


@router.put("/ports/{agent}/{name}")
@device_errors
async def put_agent_port(
    agent: str,
    name: str,
    body: PortDefinitionBody,
    auth: ChatAuthIdentity = Depends(require_admin_role),
) -> Dict[str, Any]:
    tenant = device_settings.tenant_id()
    profile = _profile(agent)
    fields = body.model_dump(exclude={"device_id", "speech"})
    speech = body.speech.model_dump() if body.speech else None
    if speech:
        previous = await ports.get_definition(tenant, profile.slug, name)
        same_kind = previous is not None and previous.kind == body.kind
        current = previous.speech if same_kind else None
        chosen = port_speech.draft(body.kind, current, speech)
        # A form sends the whole port back: only a change needs the right.
        before = port_speech.of(previous) if same_kind else None
        if before is None or port_speech.dump(chosen) != port_speech.dump(before):
            if before is not None or chosen.mode != port_speech.DEFAULT_MODE.get(
                body.kind
            ):
                await _require_agent_admin(auth, profile.slug)
                await port_speech.fetch_voice(chosen)
    await service.save_port(
        tenant,
        profile.slug,
        name,
        actor=_actor(auth),
        set_device="device_id" in body.model_fields_set,
        device_id=body.device_id,
        speech=speech,
        **fields,
    )
    wanted = ports.normalize_port(name)
    for item in await port_views.admin_ports(tenant, profile):
        if item["name"] == wanted:
            return item
    raise DeviceError("port_not_found", 404)


@router.delete("/ports/{agent}/{name}")
@device_errors
async def delete_agent_port(
    agent: str,
    name: str,
    auth: ChatAuthIdentity = Depends(require_admin_role),
) -> Dict[str, Any]:
    return await service.delete_port(
        device_settings.tenant_id(),
        _profile(agent).slug,
        name,
        actor=_actor(auth),
    )


@router.post("/ports/{agent}/speech-test")
@device_errors
async def test_port_speech(
    agent: str,
    body: SpeechTestBody,
    auth: ChatAuthIdentity = Depends(require_admin_role),
) -> Response:
    """Voice: the sound comes back. Transcription: ``{ok, text | message}``.
    Nothing is saved or kept."""
    tenant = device_settings.tenant_id()
    profile = _profile(agent)
    await _require_agent_admin(auth, profile.slug)
    stored = None
    if body.port:
        saved = await ports.get_definition(tenant, profile.slug, body.port)
        if saved is not None and saved.kind == body.kind:
            stored = saved.speech
    chosen = port_speech.draft(body.kind, stored, body.speech.model_dump())
    if chosen.mode == port_speech.DEVICE:
        raise DeviceError("speech_engine_on_device", 409, "Try it on the device")
    if body.kind == "speaker":
        sound = await speech_try.voice(
            auth.user_row_id or _actor(auth), chosen, body.text
        )
        return Response(
            sound.data, media_type=sound.mime, headers={"Cache-Control": "no-store"}
        )
    return JSONResponse(
        await speech_try.transcribe(chosen, speech_try.decode(body.audio))
    )


@router.post("/ports/{agent}/{name}/test")
@device_errors
async def test_agent_port(
    agent: str,
    name: str,
    auth: ChatAuthIdentity = Depends(require_admin_role),
) -> Dict[str, Any]:
    return await port_test.test_port(
        device_settings.tenant_id(),
        _profile(agent).slug,
        name,
        user_id=auth.user_row_id or _actor(auth),
    )
