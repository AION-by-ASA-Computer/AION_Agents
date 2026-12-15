"""Public pairing endpoint and navigation feed for AION Agents extensions.

* ``POST /v1/extensions/pair`` — **public**, rate limited per client IP. The
  extension sends the one-time code an admin generated in AION Agents and gets
  back its own service-account API key, shown once. Every code-dependent
  failure returns the same ``invalid_pairing_code`` (no oracle for guessing).
* ``GET /v1/me/extensions`` — entries for the navigation of admin-ui/chat-ui:
  active extensions only, admins see all, other users only those registered as
  visible to everyone. Never exposes accounts or keys.

Registry rules and the exchange live in ``src/data/extensions.py``; the admin
side is ``src/api/admin_extensions.py``. See ``docs/security/extensions.md``.
"""

from __future__ import annotations

import logging
import os
from typing import Any, Dict

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from src.api.auth_login import ChatAuthIdentity, require_chat_auth
from src.api.auth_password_setup import _client_ip
from src.data import extensions as ext_data
from src.data.audit import record_admin_action
from src.data.engine import get_async_session_maker
from src.runtime.redis_client import rate_limiter_check

logger = logging.getLogger("aion.api.v1.extensions")

router = APIRouter(tags=["v1-extensions"])

# Per-IP budget for the unauthenticated exchange: generous for a human pasting a
# code, hopeless for guessing 28 random symbols.
_PAIR_LIMIT_PER_IP = int(os.getenv("AION_EXTENSION_PAIR_LIMIT_PER_IP", "10"))
_PAIR_WINDOW_SEC = 600


def _tenant_id() -> str:
    return (os.getenv("AION_DEFAULT_TENANT_ID") or "default").strip()


class PairBody(BaseModel):
    code: str = Field(..., min_length=1, max_length=128)


@router.post("/extensions/pair")
async def pair_extension(body: PairBody, request: Request) -> Dict[str, Any]:
    """Exchange a one-time pairing code for the extension's API key (shown once)."""
    allowed, *_ = await rate_limiter_check(
        f"extpair:ip:{_client_ip(request)}", _PAIR_LIMIT_PER_IP, _PAIR_WINDOW_SEC
    )
    if not allowed:
        raise HTTPException(429, detail={"code": "rate_limited"})
    try:
        out = await ext_data.exchange_code(body.code)
    except ext_data.ExtensionError as e:
        ext_id = e.extra.get("extension_id")
        # Audit failures only for codes that map to a real extension, so random
        # probing cannot flood the log; the reason stays server side.
        if ext_id:
            await record_admin_action(
                tenant_id=_tenant_id(),
                actor="extension-pairing",
                operation="extension.pair.failed",
                resource_type="extension",
                resource_id=ext_id,
                payload={"reason": e.extra.get("reason")},
            )
        raise HTTPException(e.status, detail={"code": e.code})
    await record_admin_action(
        tenant_id=_tenant_id(),
        actor="extension-pairing",
        operation="extension.pair",
        resource_type="extension",
        resource_id=out["extension"]["id"],
        # Prefix only, never the key.
        payload={
            "service_account": out["service_account"]["identifier"],
            "key_prefix": out["key_prefix"],
            "scopes": out["scopes"],
        },
    )
    return out


@router.get("/me/extensions")
async def my_extensions(
    auth: ChatAuthIdentity = Depends(require_chat_auth),
) -> Dict[str, Any]:
    """Navigation entries the caller may see (active extensions only)."""
    if auth.via not in ("chat_token", "anonymous"):
        raise HTTPException(403, detail={"code": "user_token_required"})
    is_admin = "admin" in (auth.roles or []) or auth.via == "anonymous"
    async with get_async_session_maker()() as session:
        rows = await ext_data.list_extensions(session, _tenant_id())
    return {
        "items": [
            {"id": e.id, "slug": e.slug, "name": e.name, "url": e.url, "icon": e.icon}
            for e in rows
            if e.status == ext_data.STATUS_ACTIVE
            and (is_admin or e.visible_to == "all")
        ]
    }
