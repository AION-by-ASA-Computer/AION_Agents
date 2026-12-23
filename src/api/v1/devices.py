"""Node endpoints of the AION Device Link (ADL section 2).

* ``POST /v1/devices/pair``               public, rate limited
* ``POST /v1/devices/session/challenge``  public, rate limited
* ``POST /v1/devices/session``            signed challenge -> ticket
* ``WS   /v1/devices/connect``            ticket in the subprotocol
* ``POST /v1/devices/media``              ``Authorization: Bearer adlt_...``

Only node tickets authenticate here; user tokens and API keys do not. Bodies
are camelCase because the contract is. See ``docs/devices/protocol.md``.
"""

from __future__ import annotations

import time
from datetime import timezone
from typing import Any, Dict, Optional

from fastapi import (
    APIRouter,
    Depends,
    Header,
    HTTPException,
    Request,
    Response,
    WebSocket,
)
from pydantic import BaseModel, Field

from src.api.auth_password_setup import _client_ip
from src.api.device_common import device_errors, http_error
from src.data.audit import record_admin_action
from src.data.models import Device
from src.devices import media, pairing, relay, speech
from src.devices import settings as device_settings
from src.devices.errors import DeviceError
from src.devices.gateway import gateway
from src.devices.protocol import vocabulary as v
from src.runtime.redis_client import rate_limiter_check

router = APIRouter(prefix="/devices", tags=["v1-devices"])

# Per client IP. Pairing is a human action; sessions renew every ten minutes,
# but many nodes of one site may share an address.
PAIR_LIMIT = (10, 600)
SESSION_LIMIT = (120, 60)
# Per node.
MEDIA_LIMIT = (60, 60)
# Downloads of sounds: one per spoken sentence.
SOUND_LIMIT = (240, 60)


async def _limit(bucket: str, limit: tuple) -> None:
    allowed, _, reset, _ = await rate_limiter_check(bucket, limit[0], limit[1])
    if not allowed:
        wait = max(1, int(reset - time.time()))
        raise http_error(
            DeviceError("rate_limited", 429, "Too many requests", retry_after=wait)
        )


class PairBody(BaseModel):
    code: str = Field(..., max_length=128)
    publicKey: Dict[str, Any]
    nodeName: str = Field("", max_length=200)
    manifest: Dict[str, Any]


class ChallengeBody(BaseModel):
    nodeId: str = Field(..., max_length=64)


class SessionBody(BaseModel):
    nodeId: str = Field(..., max_length=64)
    nonce: str = Field(..., max_length=128)
    signature: str = Field(..., max_length=128)


@router.post("/pair")
@device_errors
async def pair_node(body: PairBody, request: Request) -> Dict[str, Any]:
    """Exchange a one-time code for a pending node."""
    await _limit(f"devpair:ip:{_client_ip(request)}", PAIR_LIMIT)
    out = await pairing.pair(
        code=body.code,
        public_key=body.publicKey,
        node_name=body.nodeName,
        manifest=body.manifest,
    )
    info = out.pop("_audit")
    await record_admin_action(
        tenant_id=info["tenant"],
        actor="device-pairing",
        operation="device.pair",
        resource_type="device",
        resource_id=out["nodeId"],
        payload={"shared": info["owner"] is None, "code_by": info["created_by"]},
    )
    return out


@router.post("/session/challenge")
@device_errors
async def session_challenge(body: ChallengeBody, request: Request) -> Dict[str, Any]:
    await _limit(f"devsess:ip:{_client_ip(request)}", SESSION_LIMIT)
    nonce = await pairing.challenge(body.nodeId)
    return {"nonce": nonce, "expiresInSec": pairing.NONCE_TTL_SEC}


@router.post("/session")
@device_errors
async def open_session(body: SessionBody, request: Request) -> Dict[str, Any]:
    await _limit(f"devsess:ip:{_client_ip(request)}", SESSION_LIMIT)
    ticket = await pairing.open_session(body.nodeId, body.nonce, body.signature)
    out: Dict[str, Any] = {"ticket": ticket, "expiresInSec": pairing.TICKET_TTL_SEC}
    # A phone replaces the path of its API base with this one, or goes back to
    # the direct one on null; it keeps its pairing either way.
    node = await pairing.paired_node(body.nodeId)
    if node is not None and node.device_class == "phone":
        out["nodePath"] = await relay.node_path(node.tenant_id)
    return out


async def require_node(authorization: Optional[str] = Header(None)) -> Device:
    """The node owning the bearer ticket."""
    scheme, _, token = (authorization or "").partition(" ")
    try:
        node = await pairing.node_for_ticket(
            token.strip() if scheme.lower() == "bearer" else ""
        )
        await device_settings.require_enabled(node.tenant_id)
    except DeviceError as exc:
        raise http_error(exc)
    return node


@router.post("/media")
@device_errors
async def upload_media(
    request: Request,
    node: Device = Depends(require_node),
    content_type: str = Header("", alias="Content-Type"),
    x_adl_sha256: str = Header("", alias="X-ADL-SHA256"),
    x_adl_target: str = Header("", alias="X-ADL-Target"),
    x_adl_purpose: str = Header("", alias="X-ADL-Purpose"),
) -> Dict[str, Any]:
    """Raw body upload, read with a hard cap so a node cannot exhaust memory."""
    mime = content_type.split(";")[0].strip().lower()
    if not (mime.startswith("image/") and gateway.free_upload(node.id, x_adl_target)):
        await _limit(f"devmedia:{node.id}", MEDIA_LIMIT)
    if mime not in v.MEDIA_TYPES:
        raise DeviceError("media_type_not_allowed", 415)
    limit = media.size_limit(mime)
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > limit:
        raise DeviceError("media_too_large", 413)
    child = await media.child_of_node(node, x_adl_target)
    chunks = bytearray()
    async for chunk in request.stream():
        chunks.extend(chunk)
        if len(chunks) > limit:
            raise DeviceError("media_too_large", 413)
    # A person's spoken request is not the answer to a tool call, so a cancelled
    # call does not refuse it. Only from a personal microphone; the recording is
    # then usable by ``/devices/talk`` alone. Any other value is ignored.
    talk = (
        x_adl_purpose == "talk"
        and bool(node.owner_user_id)
        and mime.startswith("audio/")
        and child.device_class == "microphone"
    )
    if not talk and gateway.rejects_upload(node.id, child.child_key):
        raise DeviceError("request_cancelled", 409)
    row = await media.store_upload(
        node, child, mime, x_adl_sha256, bytes(chunks), talk=talk
    )
    expires = row.expires_at
    if not expires.tzinfo:
        expires = expires.replace(tzinfo=timezone.utc)
    return {"mediaId": row.id, "expiresAt": expires.isoformat()}


@router.get("/media/{media_id}")
@device_errors
async def download_sound(
    media_id: str, node: Device = Depends(require_node)
) -> Response:
    """A sound made for this node to play; anyone else gets ``404``."""
    await _limit(f"devsound:{node.id}", SOUND_LIMIT)
    sound = speech.get(node.id, media_id)
    if sound is None:
        raise DeviceError("media_not_found", 404)
    return Response(
        sound.data,
        media_type=sound.mime,
        headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"},
    )


@router.websocket("/connect")
async def connect(ws: WebSocket) -> None:
    await gateway.serve(ws)
