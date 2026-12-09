"""Public endpoints of the third-party app identity feature (issue #197).

- ``GET /auth/verify``: forward-auth for reverse proxies (Caddy ``forward_auth``,
  nginx ``auth_request``). 200 + identity headers when the AION session of the
  user is valid, 401 when there is no valid session, 403 when the user is known
  but not allowed (disabled, gates, app group restriction).
- ``POST /v1/apps/token``: on-behalf-of exchange. The app presents its own
  credential plus the user assertion obtained through forward-auth and receives
  a short-lived, scope-limited token for that user.

Everything answers 404 unless ``AION_APP_IDENTITY_ENABLED=1``. Logic and token
formats: ``src/auth/app_identity.py``; design: ``docs/security/app-identity.md``.
"""

from __future__ import annotations

import logging
import os
import re
from typing import Dict, List, Optional
from urllib.parse import quote

from fastapi import APIRouter, Header, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field

from src.api.auth_login import verify_chat_token
from src.auth import app_identity as ai
from src.data.audit import record_admin_action
from src.data.user_password import get_roles
from src.runtime.redis_client import rate_limiter_check

logger = logging.getLogger("aion.api.auth_app_identity")

verify_router = APIRouter(prefix="/auth", tags=["auth-app-identity"])
token_router = APIRouter(prefix="/apps", tags=["v1-apps"])

# Header names returned by forward-auth (the proxy copies them to the app).
H_USER_ID = "X-AION-User-Id"
H_USER_IDENTIFIER = "X-AION-User-Identifier"
H_USER_EMAIL = "X-AION-User-Email"
H_USER_NAME = "X-AION-User-Name"
H_USER_GROUPS = "X-AION-User-Groups"
H_APP = "X-AION-App"
H_ASSERTION = "X-AION-App-Assertion"

_CTRL = re.compile(r"[\x00-\x1f\x7f]")


def _tenant() -> str:
    return (os.getenv("AION_DEFAULT_TENANT_ID") or "default").strip() or "default"


def _hval(value: Optional[str]) -> str:
    """Make a value safe for an HTTP header (no CR/LF injection, ASCII only)."""
    return quote(_CTRL.sub("", value or ""), safe=" @._-+,:/")


def _require_enabled() -> None:
    if not ai.feature_enabled():
        # Look absent rather than "disabled" so the feature is not probeable.
        raise HTTPException(404, detail="Not found")


def _error(exc: ai.AppAuthError) -> HTTPException:
    return HTTPException(exc.status, detail={"code": exc.code, "message": exc.message})


@verify_router.get("/verify")
async def verify(
    response: Response,
    authorization: Optional[str] = Header(None),
    x_aion_app: Optional[str] = Header(None, alias="X-AION-App"),
    app: Optional[str] = Query(None, description="Application slug (or X-AION-App)."),
) -> Dict[str, object]:
    """Forward-auth: is this request from a signed-in AION user, and who?

    Only a real chat session token is accepted: API keys, service accounts, OBO
    tokens and the internal secret are never valid here. When an app slug is
    given (header or query) the app must be active and, if it restricts groups,
    the user must hold one of them; the response then also carries a short-lived
    user assertion for that app (``X-AION-App-Assertion``).
    """
    _require_enabled()
    token = ""
    if authorization and authorization.lower().startswith("bearer "):
        token = authorization.split(" ", 1)[1].strip()
    # Only a chat session token qualifies (not API keys / OBO / assertions).
    parsed = verify_chat_token(token) if token else None
    if not parsed or not parsed.get("user_row_id"):
        raise HTTPException(401, detail={"code": "session_required"})

    user_row_id = str(parsed["user_row_id"])
    try:
        gate = await ai.user_gate_error(_tenant(), user_row_id)
        if gate:
            raise gate
        user = await ai.load_user(user_row_id)
        if user is None:
            raise ai.AppAuthError(403, "user_unknown", "User not available")
        groups: List[str] = get_roles(user)

        app_row = None
        slug = (x_aion_app or app or "").strip().lower()
        if slug:
            app_row = await ai.get_active_app_by_slug(_tenant(), slug)
            allowed_groups = ai.json_list(app_row.allowed_groups_json)
            if allowed_groups and not set(allowed_groups) & set(groups):
                raise ai.AppAuthError(403, "app_access_denied", "Not allowed for app")
        assertion = (
            ai.issue_assertion(user_row_id=user.id, app=app_row) if app_row else None
        )
    except ai.AppAuthError as exc:
        logger.info("verify denied: %s", exc.code)
        raise _error(exc)

    response.headers[H_USER_ID] = _hval(user.id)
    response.headers[H_USER_IDENTIFIER] = _hval(user.identifier)
    response.headers[H_USER_EMAIL] = _hval(user.email)
    response.headers[H_USER_NAME] = _hval(user.display_name or user.identifier)
    response.headers[H_USER_GROUPS] = _hval(",".join(groups))
    if app_row is not None and assertion:
        response.headers[H_APP] = _hval(app_row.slug)
        response.headers[H_ASSERTION] = assertion
    # Never let a proxy/browser cache an identity decision.
    response.headers["Cache-Control"] = "no-store"
    return {"ok": True, "user_id": user.id, "identifier": user.identifier}


class AppTokenRequest(BaseModel):
    """Body of ``POST /v1/apps/token``."""

    assertion: str = Field(..., min_length=10, max_length=4096)
    # Subset of the scopes granted to the app; omitted = all granted scopes.
    scopes: Optional[List[str]] = None
    ttl_sec: Optional[int] = Field(None, ge=30, le=3600)


def _client_ip(request: Request) -> str:
    fwd = request.headers.get("x-forwarded-for", "").split(",")[0].strip()
    if fwd:
        return fwd
    return request.client.host if request.client else "unknown"


async def _rate_limit(bucket: str) -> None:
    """Fixed-window limit (``AION_APP_TOKEN_RATE_LIMIT_PER_MIN``, default 60)."""
    limit = max(1, int(os.getenv("AION_APP_TOKEN_RATE_LIMIT_PER_MIN", "60")))
    allowed, *_ = await rate_limiter_check(bucket, limit, 60)
    if not allowed:
        raise HTTPException(429, detail={"code": "rate_limited"})


@token_router.post("/token")
async def exchange_token(
    body: AppTokenRequest,
    request: Request,
    authorization: Optional[str] = Header(None),
) -> Dict[str, object]:
    """On-behalf-of exchange: app credential + user assertion -> OBO token."""
    _require_enabled()
    # Throttle per client first (credential guessing), then per app below.
    await _rate_limit(f"appobo:ip:{_client_ip(request)}")
    cred = ""
    if authorization and authorization.lower().startswith("bearer "):
        cred = authorization.split(" ", 1)[1].strip()
    app_row = None
    try:
        app_row = await ai.authenticate_app(cred)
        await _rate_limit(f"appobo:app:{app_row.id}")
        result = await ai.exchange_assertion(
            app_row, body.assertion, scopes=body.scopes, ttl_sec=body.ttl_sec
        )
    except ai.AppAuthError as exc:
        await record_admin_action(
            tenant_id=_tenant(),
            actor=f"app:{app_row.slug}" if app_row else "app:unknown",
            operation="app_identity.exchange_denied",
            resource_type="app",
            resource_id=app_row.id if app_row else None,
            payload={"code": exc.code},
        )
        raise _error(exc)
    await record_admin_action(
        tenant_id=app_row.tenant_id,
        actor=f"app:{app_row.slug}",
        operation="app_identity.exchange",
        resource_type="app",
        resource_id=app_row.id,
        payload={"user": result["user"]["id"], "scope": result["scope"]},
    )
    return result
