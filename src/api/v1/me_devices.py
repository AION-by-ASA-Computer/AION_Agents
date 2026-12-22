"""A person's own devices (``/v1/me/devices*``).

Pairing codes, approval with the confirmation number, names, children,
revocation and media download (ports are in ``me_device_ports.py``). Needs a real user account and, except for
listing and revoking (always possible, so a lost phone can be removed), the
chat feature ``devices``. API keys are refused.
"""

from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse

from src.access.policy import FEATURE_DEVICES, can_use_feature
from src.access.principal import load_principal
from src.api.auth_login import ChatAuthIdentity, require_chat_auth
from src.api.chat_features import require_chat_feature
from src.api.device_common import (
    ApproveChildBody,
    ApproveNodeBody,
    UpdateDeviceBody,
    device_errors,
)
from src.data.audit import record_admin_action
from src.devices import (
    events_store,
    media,
    pairing,
    registry,
    service,
    speech_engines,
    speech_try,
)
from src.api.v1.devices import _limit
from src.tools import speech_synthesis as tts
from src.devices import settings as device_settings
from src.devices.access import can_use_device
from src.devices.errors import DeviceError

# "Try" calls a speech service: a few per minute per person.
TRY_LIMIT = (10, 60)

router = APIRouter(prefix="/me/devices", tags=["v1-me-devices"])

_feature = require_chat_feature(FEATURE_DEVICES)


def _user_id(auth: ChatAuthIdentity) -> str:
    if not auth.user_row_id:
        raise HTTPException(403, detail={"code": "user_account_required"})
    return auth.user_row_id


def _actor(auth: ChatAuthIdentity) -> str:
    return auth.identifier or _user_id(auth)


async def _require_personal() -> None:
    """``403`` when the tenant forbids personal devices."""
    if not (await device_settings.get_settings()).personal_kinds:
        raise DeviceError("personal_devices_disabled", 403)


async def _own(node_id: str, auth: ChatAuthIdentity):
    return await registry.owned_node(
        node_id, device_settings.tenant_id(), _user_id(auth)
    )


@router.get("")
async def list_my_devices(
    auth: ChatAuthIdentity = Depends(require_chat_auth),
) -> Dict[str, Any]:
    user_id = _user_id(auth)
    tenant = device_settings.tenant_id()
    principal = await load_principal(user_id, tenant)
    nodes = await registry.list_nodes(tenant, owner_user_id=user_id)
    return {
        "enabled": await device_settings.is_enabled(tenant),
        "allowed": can_use_feature(principal, FEATURE_DEVICES),
        "items": [await service.view(n) for n in nodes],
    }


@router.post("/pairing-codes", status_code=201)
@device_errors
async def create_pairing_code(
    auth: ChatAuthIdentity = Depends(_feature),
) -> Dict[str, Any]:
    """One-time code (shown once) and the link to put in the QR."""
    user_id = _user_id(auth)
    tenant = device_settings.tenant_id()
    code, expires = await pairing.create_code(
        created_by=user_id, owner_user_id=user_id, tenant=tenant
    )
    current = await device_settings.get_settings(tenant)
    await record_admin_action(
        tenant_id=tenant,
        actor=_actor(auth),
        operation="device.pairing_code.create",
        resource_type="device",
        payload={"shared": False},
    )
    # The code sits in the URL fragment, which never reaches a server log.
    return {
        "code": code,
        "pair_url": f"{device_settings.public_chat_base(current)}/devices/pair#code={code}",
        "api_base": device_settings.public_api_base(current),
        "expires_at": expires.isoformat(),
    }


@router.get("/media/{media_id}")
async def download_media(
    media_id: str, auth: ChatAuthIdentity = Depends(require_chat_auth)
) -> FileResponse:
    """A capture, for whoever may use the device that took it."""
    tenant = device_settings.tenant_id()
    missing = HTTPException(404, detail={"code": "media_not_found"})
    principal = await load_principal(_user_id(auth), tenant)
    row = await media.get_media(media_id, tenant)
    child = await registry.get_device(row.device_id, tenant) if row else None
    if (
        row is None
        or child is None
        or child.revoked_at is not None
        or not can_use_device(principal, child)
    ):
        raise missing
    path = media.file_of(row)
    if not path.is_file():
        raise missing
    return FileResponse(
        path,
        media_type=row.mime,
        headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"},
    )


@router.get("/speech-engines")
@device_errors
async def my_speech_engines(
    kind: str, auth: ChatAuthIdentity = Depends(_feature)
) -> Dict[str, Any]:
    """What a person may choose for their microphones and speakers: names only."""
    if kind not in speech_engines.KINDS:
        raise DeviceError("invalid_kind", 422)
    tenant = device_settings.tenant_id()
    current = await device_settings.get_settings(tenant)
    return {
        "items": [
            {"id": row.id, "name": row.name}
            for row in await speech_engines.list_engines(tenant, kind)
            if row.enabled and row.available_to_users
        ],
        "default": speech_engines.default_info(kind),
        # Whether "the device's own" may be offered (a speaker's always may).
        "deviceAllowed": kind == speech_engines.TTS or current.allow_device_stt,
    }


@router.post("/speech-engines/test")
@device_errors
async def try_speech_engine(
    kind: str,
    request: Request,
    engine: str = "default",
    auth: ChatAuthIdentity = Depends(_feature),
) -> Response:
    """ "Try" before choosing. Voice: empty body, a fixed sentence comes back.
    Transcription: a recording as the raw body, ``{ok, text}`` comes back.
    The device's own engine is tried by the page itself."""
    await device_settings.require_enabled()
    await _require_personal()
    await _limit(f"devtry:{_user_id(auth)}", TRY_LIMIT)
    if kind not in speech_engines.KINDS:
        raise DeviceError("invalid_kind", 422)
    choice = speech_engines.Choice(speech_engines.DEFAULT)
    if engine != "default":
        row = await speech_engines.get_engine(engine, device_settings.tenant_id())
        if not (row and row.kind == kind and row.enabled and row.available_to_users):
            raise DeviceError(speech_engines.UNAVAILABLE, 422)
        choice = speech_engines.Choice(speech_engines.CATALOGUE, row)
    data = await speech_try.read_sample(request)
    if kind == speech_engines.STT:
        result = await speech_try.transcribe(choice, data)
        # People never see what an engine answered.
        result.pop("message", None)
        return JSONResponse(result)
    settings = (
        speech_engines.tts_settings(choice.engine)
        if choice.engine
        else tts.load_settings()
    )
    if not settings.remote:
        raise DeviceError("speech_engine_on_device", 409, "Try it on the device")
    try:
        sound = await speech_try.voice(settings)
    except tts.SpeechError as exc:
        raise DeviceError(exc.code, 502)
    return Response(
        sound.data, media_type=sound.mime, headers={"Cache-Control": "no-store"}
    )


@router.get("/events")
async def my_events(
    limit: int = 50,
    name: Optional[str] = None,
    auth: ChatAuthIdentity = Depends(_feature),
) -> Dict[str, Any]:
    """Recent events of one's own devices, newest first."""
    ids = []
    for node in await registry.list_nodes(
        device_settings.tenant_id(), owner_user_id=_user_id(auth)
    ):
        ids.extend(c.id for c in await registry.list_children(node.id))
    return {"items": await events_store.list_events(ids, name=name, limit=limit)}


@router.get("/{node_id}")
@device_errors
async def get_my_device(
    node_id: str, auth: ChatAuthIdentity = Depends(require_chat_auth)
) -> Dict[str, Any]:
    return await service.view(await _own(node_id, auth))


@router.patch("/{node_id}")
@device_errors
async def update_my_device(
    node_id: str,
    body: UpdateDeviceBody,
    auth: ChatAuthIdentity = Depends(_feature),
) -> Dict[str, Any]:
    node = await _own(node_id, auth)
    return await service.update(node, None, actor=_actor(auth), **body.changes())


@router.post("/{node_id}/approve")
@device_errors
async def approve_my_device(
    node_id: str,
    body: ApproveNodeBody,
    auth: ChatAuthIdentity = Depends(_feature),
) -> Dict[str, Any]:
    await device_settings.require_enabled()
    await _require_personal()
    node = await _own(node_id, auth)
    return await service.approve_node(node, actor=_actor(auth), **body.model_dump())


@router.post("/{node_id}/children/{child_id}/approve")
@device_errors
async def approve_my_child(
    node_id: str,
    child_id: str,
    body: ApproveChildBody,
    auth: ChatAuthIdentity = Depends(_feature),
) -> Dict[str, Any]:
    await device_settings.require_enabled()
    await _require_personal()
    node = await _own(node_id, auth)
    return await service.approve_child(
        node, child_id, actor=_actor(auth), **body.model_dump()
    )


@router.post("/{node_id}/children/{child_id}/disable")
@device_errors
async def disable_my_child(
    node_id: str, child_id: str, auth: ChatAuthIdentity = Depends(require_chat_auth)
) -> Dict[str, Any]:
    node = await _own(node_id, auth)
    return await service.disable_child(node, child_id, actor=_actor(auth))


@router.patch("/{node_id}/children/{child_id}")
@device_errors
async def update_my_child(
    node_id: str,
    child_id: str,
    body: UpdateDeviceBody,
    auth: ChatAuthIdentity = Depends(_feature),
) -> Dict[str, Any]:
    node = await _own(node_id, auth)
    return await service.update(node, child_id, actor=_actor(auth), **body.changes())


@router.post("/{node_id}/revoke")
@device_errors
async def revoke_my_device(
    node_id: str, auth: ChatAuthIdentity = Depends(require_chat_auth)
) -> Dict[str, Any]:
    node = await _own(node_id, auth)
    return await service.revoke(node, actor=_actor(auth))
