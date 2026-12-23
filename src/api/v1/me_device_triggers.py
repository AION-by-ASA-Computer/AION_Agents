"""A person's device triggers (``/v1/me/device-triggers*``).

"When a device notices something, this agent does this." Chat token only, as
for the devices. Creating, changing and enabling need the chat features
``devices`` and ``schedules``; reading, disabling and deleting do not, so a
rule can always be stopped. Logic in ``src/devices/triggers/``.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field

from src.api.auth_login import ChatAuthIdentity, require_chat_auth
from src.api.device_common import device_errors
from src.api.v1.me_devices import _actor, _user_id
from src.devices import settings as device_settings
from src.devices.triggers import store
from src.devices.triggers.engine import engine

router = APIRouter(prefix="/me/device-triggers", tags=["v1-me-device-triggers"])


class Deliver(BaseModel):
    chat: bool = True
    telegram: bool = False
    email: bool = False


class TriggerEvent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: str = Field(..., max_length=32)
    params: Dict[str, Any] = Field(default_factory=dict, max_length=8)


class TriggerPatch(BaseModel):
    """Every member optional; ``events`` and ``schedule`` replace the old ones."""

    model_config = ConfigDict(extra="forbid")

    name: Optional[str] = Field(None, max_length=120)
    agent_slug: Optional[str] = Field(None, max_length=128)
    port: Optional[str] = Field(None, max_length=64)
    events: Optional[List[TriggerEvent]] = Field(None, max_length=store.MAX_EVENTS)
    keep_looking: Optional[bool] = None
    reasoning: Optional[str] = Field(None, max_length=16)
    schedule: Optional[Dict[str, Any]] = Field(None, max_length=8)
    check_text: Optional[str] = Field(None, max_length=store.MAX_CHECK)
    instructions: Optional[str] = Field(None, max_length=store.MAX_INSTRUCTIONS)
    deliver: Optional[Deliver] = None
    may_speak: Optional[bool] = None
    session_mode: Optional[str] = Field(None, max_length=8)
    cooldown_sec: Optional[int] = None
    max_runs_per_hour: Optional[int] = None
    # "Allow my own device to report this": asked when it was not granted yet.
    grant_events: bool = False


class TriggerCreate(TriggerPatch):
    name: str = Field(..., min_length=1, max_length=120)
    agent_slug: str = Field(..., min_length=1, max_length=128)
    port: str = Field(..., min_length=1, max_length=64)
    events: List[TriggerEvent] = Field(..., max_length=store.MAX_EVENTS)
    instructions: str = Field(..., min_length=1, max_length=store.MAX_INSTRUCTIONS)
    enabled: bool = True


def _data(body: TriggerPatch) -> Dict[str, Any]:
    data = body.model_dump(exclude_unset=True, exclude={"grant_events"})
    # These may be set back to "none"; a null elsewhere means "unchanged".
    return {
        k: v
        for k, v in data.items()
        if v is not None or k in ("schedule", "check_text", "reasoning")
    }


@router.get("/catalogue")
@device_errors
async def get_catalogue(
    agent: Optional[str] = None,
    port: Optional[str] = None,
    auth: ChatAuthIdentity = Depends(require_chat_auth),
) -> Dict[str, Any]:
    tenant = device_settings.tenant_id()
    await device_settings.require_enabled(tenant)
    return await store.catalogue_view(tenant, _user_id(auth), agent, port)


@router.get("/ports")
@device_errors
async def list_ports(
    auth: ChatAuthIdentity = Depends(require_chat_auth),
) -> Dict[str, Any]:
    """Where a trigger can look: own and company ports of the usable agents."""
    tenant = device_settings.tenant_id()
    await device_settings.require_enabled(tenant)
    return {"items": await store.agent_ports(tenant, _user_id(auth))}


@router.get("")
async def list_triggers(
    auth: ChatAuthIdentity = Depends(require_chat_auth),
) -> Dict[str, List[Dict[str, Any]]]:
    return {"items": await store.list_own(device_settings.tenant_id(), _user_id(auth))}


@router.post("", status_code=201)
@device_errors
async def create_trigger(
    body: TriggerCreate, auth: ChatAuthIdentity = Depends(require_chat_auth)
) -> Dict[str, Any]:
    tenant = device_settings.tenant_id()
    await device_settings.require_enabled(tenant)
    row = await store.create(
        tenant,
        _user_id(auth),
        _data(body),
        grant_events=body.grant_events,
        actor=_actor(auth),
    )
    return await store.view(row)


@router.get("/{trigger_id}")
@device_errors
async def get_trigger(
    trigger_id: str, auth: ChatAuthIdentity = Depends(require_chat_auth)
) -> Dict[str, Any]:
    tenant = device_settings.tenant_id()
    return await store.view(await store.get_own(tenant, _user_id(auth), trigger_id))


@router.patch("/{trigger_id}")
@device_errors
async def update_trigger(
    trigger_id: str,
    body: TriggerPatch,
    auth: ChatAuthIdentity = Depends(require_chat_auth),
) -> Dict[str, Any]:
    tenant = device_settings.tenant_id()
    await device_settings.require_enabled(tenant)
    row = await store.update(
        tenant,
        _user_id(auth),
        trigger_id,
        _data(body),
        grant_events=body.grant_events,
        actor=_actor(auth),
    )
    return await store.view(row)


@router.delete("/{trigger_id}")
@device_errors
async def delete_trigger(
    trigger_id: str, auth: ChatAuthIdentity = Depends(require_chat_auth)
) -> Dict[str, Any]:
    tenant = device_settings.tenant_id()
    await store.remove(tenant, _user_id(auth), trigger_id, actor=_actor(auth))
    return {"ok": True, "id": trigger_id}


@router.post("/{trigger_id}/enable")
@device_errors
async def enable_trigger(
    trigger_id: str, auth: ChatAuthIdentity = Depends(require_chat_auth)
) -> Dict[str, Any]:
    tenant = device_settings.tenant_id()
    await device_settings.require_enabled(tenant)
    row = await store.set_enabled(
        tenant, _user_id(auth), trigger_id, True, actor=_actor(auth)
    )
    return await store.view(row)


@router.post("/{trigger_id}/disable")
@device_errors
async def disable_trigger(
    trigger_id: str, auth: ChatAuthIdentity = Depends(require_chat_auth)
) -> Dict[str, Any]:
    tenant = device_settings.tenant_id()
    row = await store.set_enabled(
        tenant, _user_id(auth), trigger_id, False, actor=_actor(auth)
    )
    return await store.view(row)


@router.post("/{trigger_id}/test", status_code=202)
@device_errors
async def test_trigger(
    trigger_id: str, auth: ChatAuthIdentity = Depends(require_chat_auth)
) -> Dict[str, Any]:
    """Run it now with a sample event. The run finishes in the background."""
    tenant = device_settings.tenant_id()
    await device_settings.require_enabled(tenant)
    user_id = _user_id(auth)
    await store.principal_of(user_id, tenant)
    row = await store.get_own(tenant, user_id, trigger_id)
    return {"run": store.run_view(await engine.test(row))}


@router.get("/{trigger_id}/runs")
@device_errors
async def list_runs(
    trigger_id: str,
    limit: int = 50,
    auth: ChatAuthIdentity = Depends(require_chat_auth),
) -> Dict[str, Any]:
    tenant = device_settings.tenant_id()
    row = await store.get_own(tenant, _user_id(auth), trigger_id)
    return {"items": await store.runs(row.id, limit)}
