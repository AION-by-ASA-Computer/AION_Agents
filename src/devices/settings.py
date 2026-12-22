"""Configuration of the device feature.

Per-tenant settings live in the DB (``device_settings``, edited from admin-ui);
the environment only holds the emergency switch and the capacity limit:
``AION_DEVICES_FORCE_DISABLE`` and ``AION_DEVICES_MAX_CONNECTIONS``.
The feature is off until an admin enables it.
"""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass
from typing import Any, Dict, Optional, Tuple
from urllib.parse import urlsplit

from src.data.engine import get_async_session_maker
from src.data.models import DeviceSettings, Tenant
from src.devices.errors import DeviceError

_TRUE = ("1", "true", "yes", "on")
# Same list as ``ports.KINDS`` (not imported: ports depends on the DB only).
_PORT_KINDS = ("camera", "microphone", "speaker", "display", "sensor")


@dataclass(frozen=True)
class Settings:
    """Effective settings of one tenant (defaults when no row exists)."""

    enabled: bool = False
    public_api_url: Optional[str] = None
    vision_provider_slug: Optional[str] = None
    media_retention_hours: int = 24
    events_retention_days: int = 30
    max_devices_per_user: int = 5
    # Kinds users may connect with their own devices; empty forbids them.
    personal_kinds: Tuple[str, ...] = ("camera", "microphone", "speaker", "display")

    # Whether people may let their phone recognise speech by itself (the
    # browser may send the voice to its maker).
    allow_device_stt: bool = True

    def as_dict(self) -> Dict[str, Any]:
        return {**asdict(self), "personal_kinds": list(self.personal_kinds)}


def tenant_id() -> str:
    return (os.getenv("AION_DEFAULT_TENANT_ID") or "default").strip() or "default"


def force_disabled() -> bool:
    """Emergency switch: wins over the DB setting."""
    return (os.getenv("AION_DEVICES_FORCE_DISABLE") or "").strip().lower() in _TRUE


def max_connections() -> int:
    """Live node sockets accepted by this process (one worker)."""
    try:
        return max(1, int(os.getenv("AION_DEVICES_MAX_CONNECTIONS", "50")))
    except ValueError:
        return 50


async def get_settings(tenant: Optional[str] = None) -> Settings:
    async with get_async_session_maker()() as session:
        row = await session.get(DeviceSettings, tenant or tenant_id())
        if row is None:
            return Settings()
        return Settings(
            enabled=bool(row.enabled),
            public_api_url=row.public_api_url,
            vision_provider_slug=row.vision_provider_slug,
            media_retention_hours=row.media_retention_hours,
            events_retention_days=row.events_retention_days,
            max_devices_per_user=row.max_devices_per_user,
            personal_kinds=_kinds(row.personal_kinds),
            allow_device_stt=bool(row.allow_device_stt),
        )


def _kinds(raw: Optional[str]) -> Tuple[str, ...]:
    """Stored list; an unreadable value forbids personal devices (fail closed)."""
    try:
        data = json.loads(raw or "[]")
    except ValueError:
        return ()
    return tuple(k for k in data if isinstance(k, str))


async def is_enabled(tenant: Optional[str] = None) -> bool:
    return not force_disabled() and (await get_settings(tenant)).enabled


async def require_enabled(tenant: Optional[str] = None) -> Settings:
    """Settings, or ``503 devices_disabled`` when the feature is off."""
    current = await get_settings(tenant)
    if force_disabled() or not current.enabled:
        raise DeviceError("devices_disabled", 503, "Devices are not enabled")
    return current


async def save_settings(
    changes: Dict[str, Any], *, actor: Optional[str], tenant: Optional[str] = None
) -> Settings:
    """Apply a partial update (values already validated by the API model)."""
    tid = tenant or tenant_id()
    url = changes.get("public_api_url")
    if url:
        changes["public_api_url"] = _checked_api_url(url)
    async with get_async_session_maker()() as session:
        row = await session.get(DeviceSettings, tid)
        if row is None:
            if await session.get(Tenant, tid) is None:
                session.add(Tenant(id=tid, name=tid))
                await session.flush()
            row = DeviceSettings(tenant_id=tid)
            session.add(row)
        for key, value in changes.items():
            if key in ("public_api_url", "vision_provider_slug"):
                value = (value or "").strip() or None
            elif value is None:
                continue
            elif key == "personal_kinds":
                if set(value) - set(_PORT_KINDS):
                    raise DeviceError("invalid_port_kind", 422)
                value = json.dumps([k for k in _PORT_KINDS if k in value])
            setattr(row, key, value)
        row.updated_by = actor
        await session.commit()
    return await get_settings(tid)


def _is_local_host(host: str) -> bool:
    return host in ("localhost", "127.0.0.1", "::1") or host.endswith(".localhost")


def _checked_api_url(raw: str) -> str:
    """https only, except for a loopback host (development)."""
    url = raw.strip().rstrip("/")
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if (
        parts.scheme not in ("http", "https")
        or not host
        or parts.username
        or parts.password
        or parts.query
        or parts.fragment
        or (parts.scheme == "http" and not _is_local_host(host))
    ):
        raise DeviceError("invalid_public_url", 422, "Public API URL must use https")
    return url


def public_api_base(current: Settings) -> str:
    """API base Nodes are told to use and whose host they sign.

    The admin setting wins, then ``AION_PUBLIC_API_URL``, then the Docker
    ``DOMAIN``. Never derived from request headers, which a client controls.
    """
    if current.public_api_url:
        return current.public_api_url
    env = (os.getenv("AION_PUBLIC_API_URL") or "").strip().rstrip("/")
    if env.lower().startswith(("http://", "https://")):
        return env
    from src.api.public_urls import _domain_base_url

    domain = _domain_base_url()
    if domain:
        return f"{domain}/api"
    raise DeviceError(
        "public_url_not_configured",
        503,
        "Set the public API URL in the device settings",
    )


def public_chat_base(current: Settings) -> str:
    """Origin of chat-ui, used to build the pairing link."""
    env = (os.getenv("AION_PUBLIC_CHAT_URL") or "").strip().rstrip("/")
    if env.lower().startswith(("http://", "https://")) and not current.public_api_url:
        return env
    base = public_api_base(current)
    return base[: -len("/api")] if base.endswith("/api") else base


def signing_host(api_base: str) -> str:
    """Lowercase authority of ``api_base``, port only when not the default."""
    parts = urlsplit(api_base)
    host = (parts.hostname or "").lower()
    if ":" in host:  # IPv6 literal
        host = f"[{host}]"
    default = 443 if parts.scheme == "https" else 80
    if parts.port and parts.port != default:
        return f"{host}:{parts.port}"
    return host
