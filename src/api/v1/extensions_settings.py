"""Read-only, secret-free shared settings for AION extensions (e.g. AION Apps).

Role: extensions must *follow* the settings an administrator configured once
in AION Agents (web search providers, LLM providers, branding, language)
instead of duplicating them. This router exposes a versioned snapshot of
those settings at ``GET /v1/extensions/settings``.

Security model:
  * Authentication is an API key carrying the dedicated ``extensions:read``
    scope (deny-by-default via ``require_chat_scope``). Chat tokens, the BFF
    secret and anonymous callers are refused: this is a machine contract.
  * The payload is built from an explicit allowlist of fields. It never
    contains API keys, provider base URLs (they may embed credentials or
    point at internal hosts) or any environment value; extensions reach LLMs
    through AION Agents' own OpenAI-compatible surface (``/v1``).
  * Only *enabled* providers are listed; a disabled one is simply absent.

Contract: ``docs/api-and-runtime/extensions-settings.md``. Bump
``SETTINGS_VERSION`` only for breaking changes; additions are compatible.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
from typing import Any, Dict, List

from fastapi import APIRouter, Depends, Header, HTTPException, Response
from sqlalchemy import select

from src.api.auth.scopes import Scope
from src.api.auth_login import ChatAuthIdentity, require_chat_scope
from src.data.audit import record_admin_action
from src.data.engine import get_async_session_maker
from src.data.models import LlmProvider
from src.runtime.user_language import SUPPORTED_UI_LANGUAGES, default_ui_language

logger = logging.getLogger("aion.v1.extensions_settings")

router = APIRouter(prefix="/extensions", tags=["v1-extensions"])

# Contract version of the response body (integer, not semver: additive
# changes keep the number, breaking changes bump it).
SETTINGS_VERSION = 1

# Base path of AION Agents' OpenAI-compatible API; the extension prepends
# the public API URL it already knows. LLM calls always go through it so the
# provider credentials never leave AION Agents.
OPENAI_BASE_PATH = "/v1"


def _web_search_section() -> Dict[str, Any]:
    """Enabled web search providers (names only), reusing ``AION_WEB_SEARCH_*``."""
    # Imported lazily: the module pulls optional HTTP/extraction helpers.
    from src.runtime.native_tools.web_providers import web_search_availability

    avail = web_search_availability()
    enabled: List[str] = list(avail.get("enabled") or [])
    default = avail.get("default_provider")
    return {
        "enabled": bool(enabled),
        # Disabled providers are intentionally not listed at all.
        "providers": [{"name": name, "default": name == default} for name in enabled],
    }


async def _llm_section(tenant_id: str) -> Dict[str, Any]:
    """Enabled LLM providers an extension may use, without credentials/URLs."""
    async with get_async_session_maker()() as session:
        rows = (
            (
                await session.execute(
                    select(LlmProvider)
                    .where(
                        LlmProvider.tenant_id == tenant_id,
                        LlmProvider.enabled.is_(True),
                    )
                    .order_by(LlmProvider.is_default.desc(), LlmProvider.slug)
                )
            )
            .scalars()
            .all()
        )
    return {
        "openai_compatible": {
            "base_path": OPENAI_BASE_PATH,
            # ``<profile>@<provider slug>`` selects a provider on /v1 calls.
            "model_selector": "<profile>@<provider>",
        },
        "providers": [
            {
                "name": r.slug,
                "display_name": r.display_name,
                "model": r.model_name,
                "role": "default" if r.is_default else "alternative",
            }
            for r in rows
        ],
    }


def _branding_section() -> Dict[str, str]:
    """Product name shown to users (same value used in outgoing emails)."""
    name = (os.getenv("AION_EMAIL_PLATFORM_NAME") or "AION").strip() or "AION"
    return {"platform_name": name}


async def build_settings() -> Dict[str, Any]:
    """Assemble the versioned, secret-free settings document."""
    tenant = (os.getenv("AION_DEFAULT_TENANT_ID") or "default").strip()
    return {
        "version": SETTINGS_VERSION,
        "web_search": _web_search_section(),
        "llm": await _llm_section(tenant),
        "branding": _branding_section(),
        "locale": {
            "default_language": default_ui_language(),
            "supported_languages": sorted(SUPPORTED_UI_LANGUAGES),
        },
    }


def _etag(body: Dict[str, Any]) -> str:
    """Strong validator derived from the canonical JSON of the body."""
    raw = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return '"' + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32] + '"'


@router.get("/settings")
async def get_extension_settings(
    response: Response,
    auth: ChatAuthIdentity = Depends(require_chat_scope(Scope.EXTENSIONS_READ)),
    if_none_match: str | None = Header(None, alias="If-None-Match"),
):
    """Return the shared settings; ``304`` when the caller's ETag is current.

    Side effect: one minimal ``audit_log`` row per served (200) read, with the
    key id only (no payload content, no secrets).
    """
    # Machine contract: only API keys (carrying the scope) may read it.
    if auth.via != "api_key":
        raise HTTPException(
            403,
            detail={
                "code": "api_key_required",
                "message": "This endpoint requires an API key with scope extensions:read",
            },
        )
    body = await build_settings()
    etag = _etag(body)
    headers = {"ETag": etag, "Cache-Control": "private, max-age=0, must-revalidate"}
    if if_none_match and etag in [t.strip() for t in if_none_match.split(",")]:
        return Response(status_code=304, headers=headers)
    response.headers.update(headers)
    await record_admin_action(
        tenant_id=(os.getenv("AION_DEFAULT_TENANT_ID") or "default").strip(),
        actor=auth.identifier,
        operation="extensions.settings.read",
        resource_type="api_key",
        resource_id=str(auth.api_key_id) if auth.api_key_id is not None else None,
        payload={"version": SETTINGS_VERSION},
    )
    return body
