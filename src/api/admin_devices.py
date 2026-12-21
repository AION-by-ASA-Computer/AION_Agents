"""Admin API of the device gateway (admin area ``devices``).

* ``/admin/device-settings``: enable the feature, public URL, vision model,
  retention and limits.
* ``/admin/devices``: company nodes (pair, approve, approve children, revoke).
  Personal devices show only that they exist, and can be revoked: an admin
  never looks inside them.
* ``/admin/devices/ports/{agent}``: company ports of an agent.

Who may *use* a company device is set with the ``device`` rules of users and
groups (``/admin/groups*``). See ``docs/devices/``.
"""

from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from src.api.auth_login import ChatAuthIdentity, require_admin_role
from src.api.device_common import (
    ApproveChildBody,
    ApproveNodeBody,
    PortBody,
    UpdateDeviceBody,
    device_errors,
    profile_slug_or_404,
)
from src.data.audit import record_admin_action
from src.data.engine import get_async_session_maker
from src.data.models import User
from src.devices import bindings, pairing, registry, service
from src.devices import settings as device_settings
from src.devices.errors import DeviceError
from src.devices.gateway import gateway

router = APIRouter(
    prefix="/admin",
    tags=["admin-devices"],
    dependencies=[Depends(require_admin_role)],
)


def _actor(auth: ChatAuthIdentity) -> str:
    return auth.identifier or auth.user_row_id or "admin"


class SettingsBody(BaseModel):
    """Partial update; an empty string clears the URL or the vision provider."""

    enabled: Optional[bool] = None
    public_api_url: Optional[str] = Field(None, max_length=512)
    vision_provider_slug: Optional[str] = Field(None, max_length=128)
    media_retention_hours: Optional[int] = Field(None, ge=1, le=24 * 30)
    events_retention_days: Optional[int] = Field(None, ge=1, le=365)
    max_devices_per_user: Optional[int] = Field(None, ge=1, le=50)


async def _settings_view() -> Dict[str, Any]:
    current = await device_settings.get_settings()
    try:
        effective = device_settings.public_api_base(current)
    except DeviceError:
        effective = None
    return {
        **current.as_dict(),
        "effective_public_api_url": effective,
        "force_disabled": device_settings.force_disabled(),
        "max_connections": device_settings.max_connections(),
    }


@router.get("/device-settings")
async def get_device_settings() -> Dict[str, Any]:
    return await _settings_view()


@router.put("/device-settings")
@device_errors
async def put_device_settings(
    body: SettingsBody, auth: ChatAuthIdentity = Depends(require_admin_role)
) -> Dict[str, Any]:
    changes = body.model_dump(exclude_unset=True)
    slug = (changes.get("vision_provider_slug") or "").strip()
    if slug:
        from src.runtime.llm_provider_lookup import provider_slug_exists

        if not await provider_slug_exists(slug):
            raise DeviceError("unknown_llm_provider", 422)
    await device_settings.save_settings(dict(changes), actor=_actor(auth))
    await record_admin_action(
        tenant_id=device_settings.tenant_id(),
        actor=_actor(auth),
        operation="device.settings.update",
        resource_type="device_settings",
        payload={"changed": sorted(changes), "enabled": changes.get("enabled")},
    )
    if not await device_settings.is_enabled():
        await gateway.close_all()
    return await _settings_view()


@router.get("/devices")
async def list_devices() -> Dict[str, Any]:
    nodes = await registry.list_nodes(device_settings.tenant_id(), everyone=True)
    owners = {n.owner_user_id for n in nodes if n.owner_user_id}
    names: Dict[str, str] = {}
    async with get_async_session_maker()() as session:
        for owner in owners:
            user = await session.get(User, owner)
            if user is not None:
                names[owner] = user.identifier
    items = []
    for node in nodes:
        item = await service.view(node, reveal=node.owner_user_id is None)
        item["owner"] = names.get(node.owner_user_id or "")
        items.append(item)
    return {"items": items}


@router.post("/devices/pairing-codes", status_code=201)
@device_errors
async def create_company_pairing_code(
    auth: ChatAuthIdentity = Depends(require_admin_role),
) -> Dict[str, Any]:
    """Code for a company node (shown once)."""
    tenant = device_settings.tenant_id()
    code, expires = await pairing.create_code(
        created_by=auth.user_row_id or _actor(auth), owner_user_id=None, tenant=tenant
    )
    current = await device_settings.get_settings(tenant)
    await record_admin_action(
        tenant_id=tenant,
        actor=_actor(auth),
        operation="device.pairing_code.create",
        resource_type="device",
        payload={"shared": True},
    )
    return {
        "code": code,
        "pair_url": f"{device_settings.public_chat_base(current)}/devices/pair#code={code}",
        "api_base": device_settings.public_api_base(current),
        "expires_at": expires.isoformat(),
    }


@router.get("/devices/ports/{profile}")
@device_errors
async def list_agent_ports(profile: str) -> Dict[str, Any]:
    ports = await bindings.list_ports(
        device_settings.tenant_id(),
        profile_slug=profile_slug_or_404(profile),
        scopes=[bindings.COMPANY_SCOPE],
    )
    return {"items": [p.view() for p in ports]}


@router.put("/devices/ports/{profile}/{port_name}")
@device_errors
async def set_agent_port(
    profile: str,
    port_name: str,
    body: PortBody,
    auth: ChatAuthIdentity = Depends(require_admin_role),
) -> Dict[str, Any]:
    return await service.bind(
        device_settings.tenant_id(),
        profile_slug_or_404(profile),
        port_name,
        body.device_id,
        scope=bindings.COMPANY_SCOPE,
        consent_policy=body.consent_policy,
        actor=_actor(auth),
    )


@router.delete("/devices/ports/{profile}/{port_name}")
@device_errors
async def delete_agent_port(
    profile: str,
    port_name: str,
    auth: ChatAuthIdentity = Depends(require_admin_role),
) -> Dict[str, Any]:
    return await service.unbind(
        device_settings.tenant_id(),
        profile_slug_or_404(profile),
        port_name,
        scope=bindings.COMPANY_SCOPE,
        actor=_actor(auth),
    )


async def _company(node_id: str):
    return await registry.owned_node(node_id, device_settings.tenant_id(), None)


@router.get("/devices/{node_id}")
@device_errors
async def get_device(node_id: str) -> Dict[str, Any]:
    return await service.view(await _company(node_id))


@router.patch("/devices/{node_id}")
@device_errors
async def update_company_device(
    node_id: str,
    body: UpdateDeviceBody,
    auth: ChatAuthIdentity = Depends(require_admin_role),
) -> Dict[str, Any]:
    node = await _company(node_id)
    return await service.update(node, None, actor=_actor(auth), **body.model_dump())


@router.post("/devices/{node_id}/approve")
@device_errors
async def approve_company_device(
    node_id: str,
    body: ApproveNodeBody,
    auth: ChatAuthIdentity = Depends(require_admin_role),
) -> Dict[str, Any]:
    await device_settings.require_enabled()
    node = await _company(node_id)
    return await service.approve_node(node, actor=_actor(auth), **body.model_dump())


@router.post("/devices/{node_id}/children/{child_id}/approve")
@device_errors
async def approve_company_child(
    node_id: str,
    child_id: str,
    body: ApproveChildBody,
    auth: ChatAuthIdentity = Depends(require_admin_role),
) -> Dict[str, Any]:
    await device_settings.require_enabled()
    node = await _company(node_id)
    return await service.approve_child(
        node, child_id, actor=_actor(auth), **body.model_dump()
    )


@router.post("/devices/{node_id}/children/{child_id}/disable")
@device_errors
async def disable_company_child(
    node_id: str,
    child_id: str,
    auth: ChatAuthIdentity = Depends(require_admin_role),
) -> Dict[str, Any]:
    node = await _company(node_id)
    return await service.disable_child(node, child_id, actor=_actor(auth))


@router.patch("/devices/{node_id}/children/{child_id}")
@device_errors
async def update_company_child(
    node_id: str,
    child_id: str,
    body: UpdateDeviceBody,
    auth: ChatAuthIdentity = Depends(require_admin_role),
) -> Dict[str, Any]:
    node = await _company(node_id)
    return await service.update(node, child_id, actor=_actor(auth), **body.model_dump())


@router.post("/devices/{node_id}/revoke")
@device_errors
async def revoke_device(
    node_id: str, auth: ChatAuthIdentity = Depends(require_admin_role)
) -> Dict[str, Any]:
    """Company or personal: an admin can always cut a device off."""
    node = await registry.get_device(node_id, device_settings.tenant_id())
    if node is None or node.parent_id or node.revoked_at is not None:
        raise DeviceError("device_not_found", 404)
    return await service.revoke(node, actor=_actor(auth))
