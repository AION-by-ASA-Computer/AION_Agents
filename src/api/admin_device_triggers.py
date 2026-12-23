"""Admin view of device triggers (``/admin/device-triggers``, area ``devices``).

Which rules exist and how often they ran, never what they say or answer. An
admin can pause one, which only an admin lifts.
"""

from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, Depends

from src.api.auth_login import ChatAuthIdentity, require_admin_role
from src.api.device_common import device_errors
from src.devices import settings as device_settings
from src.devices.triggers import store

router = APIRouter(prefix="/admin/device-triggers", tags=["admin-device-triggers"])


def _actor(auth: ChatAuthIdentity) -> str:
    return auth.identifier or auth.user_row_id or "admin"


@router.get("")
async def list_triggers(
    _: ChatAuthIdentity = Depends(require_admin_role),
) -> Dict[str, Any]:
    return {"items": await store.admin_list(device_settings.tenant_id())}


@router.post("/{trigger_id}/pause")
@device_errors
async def pause_trigger(
    trigger_id: str, auth: ChatAuthIdentity = Depends(require_admin_role)
) -> Dict[str, Any]:
    await store.pause(
        trigger_id, "admin", actor=_actor(auth), tenant=device_settings.tenant_id()
    )
    return {"ok": True, "id": trigger_id}


@router.post("/{trigger_id}/resume")
@device_errors
async def resume_trigger(
    trigger_id: str, auth: ChatAuthIdentity = Depends(require_admin_role)
) -> Dict[str, Any]:
    row = await store.resume_admin(
        device_settings.tenant_id(), trigger_id, actor=_actor(auth)
    )
    return {"ok": True, "id": row.id, "enabled": row.enabled}
