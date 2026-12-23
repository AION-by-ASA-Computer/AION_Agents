"""Writing an automation in one's own words (``/v1/me/automations``).

Covers both kinds of the Automazioni page, at a time and on an event. Nothing
is created here: the answer fills the form, and saving uses the usual APIs
(``/v1/me/device-triggers``, ``/v1/cron-jobs``). Logic in
``src/devices/triggers/assistant.py``.
"""

from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from src.api.auth_login import ChatAuthIdentity, require_chat_auth
from src.api.device_common import device_errors
from src.api.v1.me_devices import _user_id
from src.devices import settings as device_settings
from src.devices.triggers import assistant
from src.runtime.user_language import default_ui_language, normalize_ui_language

router = APIRouter(prefix="/me/automations", tags=["v1-me-automations"])


class DraftRequest(BaseModel):
    text: str = Field(..., min_length=1, max_length=assistant.MAX_TEXT)
    language: Optional[str] = Field(None, max_length=8)
    timezone: str = Field("UTC", max_length=64)
    # The draft on screen, when the person asks to change it.
    current: Optional[Dict[str, Any]] = Field(None, max_length=32)


@router.post("/draft")
@device_errors
async def draft_automation(
    body: DraftRequest, auth: ChatAuthIdentity = Depends(require_chat_auth)
) -> Dict[str, Any]:
    return await assistant.draft(
        device_settings.tenant_id(),
        _user_id(auth),
        body.text,
        language=normalize_ui_language(body.language) or default_ui_language(),
        tz=body.timezone,
        current=body.current,
    )
