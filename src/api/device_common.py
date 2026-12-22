"""Shared pieces of the three device routers (node, user, admin).

``DeviceError`` becomes the usual ``{"detail": {"code", "message"}}`` body.
The request models are used by ``v1/me_devices.py`` and ``admin_devices.py``.
"""

from __future__ import annotations

from functools import wraps
from typing import Any, Awaitable, Callable, Dict, List, Optional

from fastapi import HTTPException
from pydantic import BaseModel, Field

from src.devices.errors import DeviceError


# Suggested wait when an error carries none (feature off, missing setting).
DEFAULT_RETRY_AFTER_SEC = 60


def http_error(exc: DeviceError) -> HTTPException:
    headers = None
    if exc.status in (429, 503):
        headers = {"Retry-After": str(exc.retry_after or DEFAULT_RETRY_AFTER_SEC)}
    return HTTPException(
        exc.status,
        detail={"code": exc.code, "message": exc.message, **exc.detail},
        headers=headers,
    )


def device_errors(endpoint: Callable[..., Awaitable[Any]]):
    """Decorator of an endpoint: translate domain errors to HTTP."""

    @wraps(endpoint)
    async def _wrapped(*args: Any, **kwargs: Any) -> Any:
        try:
            return await endpoint(*args, **kwargs)
        except DeviceError as exc:
            raise http_error(exc)

    return _wrapped


class ApproveNodeBody(BaseModel):
    # The number the person reads on the device.
    confirmation_code: str = Field(..., min_length=6, max_length=6)
    name: Optional[str] = Field(None, max_length=120)
    location: Optional[str] = Field(None, max_length=120)


class ApproveChildBody(BaseModel):
    capabilities: List[str] = Field(default_factory=list, max_length=64)
    events: List[str] = Field(default_factory=list, max_length=64)
    name: Optional[str] = Field(None, max_length=120)
    location: Optional[str] = Field(None, max_length=120)
    consent_policy: Optional[str] = None


class UpdateDeviceBody(BaseModel):
    name: Optional[str] = Field(None, max_length=120)
    location: Optional[str] = Field(None, max_length=120)
    consent_policy: Optional[str] = None
    # Microphone or speaker: "default" (or null), "device", or an engine id.
    speech_engine: Optional[str] = Field(None, max_length=64)

    def changes(self) -> Dict[str, Any]:
        """The fields to apply: ``speech_engine`` only when sent, since null
        means "back to the default"."""
        out = self.model_dump()
        if "speech_engine" not in self.model_fields_set:
            del out["speech_engine"]
        return out


class PortBody(BaseModel):
    device_id: str = Field(..., min_length=1, max_length=64)
    consent_policy: Optional[str] = None
    # A person's single camera port only: let it use both cameras of the phone.
    both_views: bool = False


def profile_slug_or_404(name: str) -> str:
    """Canonical slug of an agent (``404 agent_not_found``)."""
    from src.agent_profile import ProfileNotFoundError, profile_manager

    try:
        return profile_manager.resolve_profile(name).slug
    except ProfileNotFoundError:
        raise HTTPException(404, detail={"code": "agent_not_found"})
