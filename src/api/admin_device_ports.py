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

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from src.access.admin_areas import AREAS
from src.access.policy import admin_areas
from src.access.private_profiles import is_private_slug
from src.access.principal import load_principal
from src.api.auth_login import (
    ChatAuthIdentity,
    admin_password_auth_enabled,
    require_admin_role,
)
from src.api.device_common import device_errors, profile_slug_or_404
from src.devices import media, port_test, port_views, ports, readiness, service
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
    return {"items": await port_views.admin_ports(device_settings.tenant_id(), profile)}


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
    fields = body.model_dump(exclude={"device_id"})
    await service.save_port(
        tenant,
        profile.slug,
        name,
        actor=_actor(auth),
        set_device="device_id" in body.model_fields_set,
        device_id=body.device_id,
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
