"""A person's side of agent ports (``/v1/me/devices/{agents,ports}``, connect).

Which agents can use their own device, connecting it, and the port definitions
of their private agents. Included before ``me_devices`` so ``/agents`` is not
read as a node id. See ``docs/devices/``.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from src.access import private_profiles
from src.access.policy import can_use_profile
from src.access.principal import load_principal
from src.api.auth_login import ChatAuthIdentity, require_chat_auth
from src.api.device_common import (
    PortBody,
    SpeechBody,
    device_errors,
    profile_slug_or_404,
)
from src.api.v1.me_devices import _actor, _feature, _own, _user_id
from src.devices import bindings, connect, port_views, ports, service
from src.devices import settings as device_settings

router = APIRouter(prefix="/me/devices", tags=["v1-me-devices"])


class ConnectBody(BaseModel):
    agent: str = Field(..., min_length=1, max_length=128)
    ports: Optional[Dict[str, str]] = Field(None, max_length=32)
    # Camera ports that may use both cameras; omitted keeps what was chosen.
    both: Optional[List[str]] = Field(None, max_length=8)
    # Only say what would be connected, to show it before the person confirms.
    dry_run: bool = False


class OwnPortBody(BaseModel):
    kind: str = Field(..., max_length=16)
    provided_by: str = Field(ports.BY_USER, max_length=8)
    required: bool = False
    consent_min: Optional[str] = Field(None, max_length=16)
    description: Optional[str] = Field(None, max_length=ports.DESCRIPTION_MAX)
    facing: Optional[str] = Field(None, max_length=8)
    # Microphone or speaker: "integrated" or "device" only; omitted keeps it.
    speech: Optional[SpeechBody] = None


async def _usable_agent(agent: str, user_id: str, tenant: str) -> str:
    """Slug of an agent the caller may use (``404 agent_not_found``)."""
    slug = profile_slug_or_404(agent)
    if not can_use_profile(await load_principal(user_id, tenant), slug):
        raise HTTPException(404, detail={"code": "agent_not_found"})
    return slug


async def _own_private_agent(agent: str, user_id: str, tenant: str) -> str:
    slug = await _usable_agent(agent, user_id, tenant)
    if not private_profiles.is_private_slug(slug):
        raise HTTPException(404, detail={"code": "agent_not_found"})
    return slug


@router.get("/agents")
async def my_agents(auth: ChatAuthIdentity = Depends(_feature)) -> Dict[str, Any]:
    tenant = device_settings.tenant_id()
    principal = await load_principal(_user_id(auth), tenant)
    return await port_views.user_agents(tenant, principal)


@router.post("/{node_id}/connect")
@device_errors
async def connect_my_device(
    node_id: str, body: ConnectBody, auth: ChatAuthIdentity = Depends(_feature)
) -> Dict[str, Any]:
    await device_settings.require_enabled()
    user_id = _user_id(auth)
    node = await _own(node_id, auth)
    slug = await _usable_agent(body.agent, user_id, node.tenant_id)
    return await connect.connect(
        node,
        slug,
        chosen=body.ports,
        both=body.both,
        dry_run=body.dry_run,
        user_id=user_id,
        actor=_actor(auth),
    )


@router.put("/agents/{agent}/ports/{name}")
@device_errors
async def put_own_agent_port(
    agent: str,
    name: str,
    body: OwnPortBody,
    auth: ChatAuthIdentity = Depends(_feature),
) -> Dict[str, Any]:
    """Define a port of my private agent (always connected by users)."""
    tenant = device_settings.tenant_id()
    slug = await _own_private_agent(agent, _user_id(auth), tenant)
    if body.provided_by != ports.BY_USER:
        raise HTTPException(422, detail={"code": "invalid_provided_by"})
    row = await service.save_port(
        tenant,
        slug,
        name,
        actor=_actor(auth),
        # People never enter an address or a key.
        remote_speech=False,
        **body.model_dump(),
    )
    return port_views.definition_view(row)


@router.delete("/agents/{agent}/ports/{name}")
@device_errors
async def delete_own_agent_port(
    agent: str, name: str, auth: ChatAuthIdentity = Depends(require_chat_auth)
) -> Dict[str, Any]:
    tenant = device_settings.tenant_id()
    slug = await _own_private_agent(agent, _user_id(auth), tenant)
    return await service.delete_port(tenant, slug, name, actor=_actor(auth))


@router.get("/ports")
@device_errors
async def list_my_ports(
    profile: Optional[str] = None, auth: ChatAuthIdentity = Depends(_feature)
) -> Dict[str, Any]:
    found = await bindings.list_ports(
        device_settings.tenant_id(),
        profile_slug=profile_slug_or_404(profile) if profile else None,
        scopes=[_user_id(auth)],
    )
    return {"items": [p.view() for p in found]}


@router.put("/ports/{profile}/{port_name}")
@device_errors
async def set_my_port(
    profile: str,
    port_name: str,
    body: PortBody,
    auth: ChatAuthIdentity = Depends(_feature),
) -> Dict[str, Any]:
    """Connect one of my devices to a user port of an agent I may use."""
    user_id = _user_id(auth)
    tenant = device_settings.tenant_id()
    slug = await _usable_agent(profile, user_id, tenant)
    return await service.bind(
        tenant,
        slug,
        port_name,
        body.device_id,
        scope=user_id,
        consent_policy=body.consent_policy,
        actor=_actor(auth),
        both_views=body.both_views,
    )


@router.delete("/ports/{profile}/{port_name}")
@device_errors
async def delete_my_port(
    profile: str,
    port_name: str,
    auth: ChatAuthIdentity = Depends(require_chat_auth),
) -> Dict[str, Any]:
    return await service.unbind(
        device_settings.tenant_id(),
        profile_slug_or_404(profile),
        port_name,
        scope=_user_id(auth),
        actor=_actor(auth),
    )
