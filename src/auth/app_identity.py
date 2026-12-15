"""Identity for third-party applications (issue #197).

Lets an application that is *not* chat-ui rely on AION for authentication and
then act on behalf of the signed-in user, without ever holding a credential that
can impersonate arbitrary users or open chat/admin on its own.

Three building blocks live here (HTTP layers are in ``src/api/auth_app_identity.py``
and ``src/api/admin_apps.py``):

1. **App credential** ``aionapp_<prefix>_<secret>``: one per registered app, only
   its SHA-256 is stored (``AppIdentityApp.token_hash``).
2. **User assertion** ``aionasr.<payload>.<sig>``: a ~60 s proof that user U is
   signed in, minted by the forward-auth endpoint for one app (``aud``). It is
   useless to anyone but that app and cannot be used as a chat token.
3. **On-behalf-of (OBO) token** ``aionobo.<payload>.<sig>``: what the app gets by
   presenting *its credential + the assertion*. Short-lived, scope-limited and
   re-validated against the DB on every use (user still exists/active, app not
   revoked, token version unchanged).

Both signed formats are HMAC-SHA256 with a key derived (domain-separated) from
``AION_CHAT_AUTH_SECRET``; they are distinct from chat tokens (base64 colon format)
and API keys (``aion_`` prefix), so none of them can be replayed as another.
Disabled by default behind ``AION_APP_IDENTITY_ENABLED=1``.
See ``docs/security/app-identity.md`` for the threat model and claims layout.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import string
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from sqlalchemy import select

from src.api.auth.scopes import ALLOWED_USER_SCOPES
from src.chat_auth import chat_auth_secret
from src.data.engine import get_async_session_maker
from src.data.models import AppIdentityApp, User

logger = logging.getLogger("aion.auth.app_identity")

APP_TOKEN_PREFIX = "aionapp_"
OBO_PREFIX = "aionobo."
ASSERTION_PREFIX = "aionasr."

# Scope reserved for the data bridge (issue #201): carried in the OBO token so
# the bridge can authorise per-user data access, accepted by no endpoint here.
SCOPE_DATA_BRIDGE = "data:bridge"

# Scopes an app can be granted: the existing per-user API scopes (so OBO tokens
# are accepted by the same ``require_chat_scope`` endpoints) + the bridge scope.
APP_SCOPES: tuple[str, ...] = (*ALLOWED_USER_SCOPES, SCOPE_DATA_BRIDGE)

# "Any profile the user may already use" (never more than the user's own access).
ANY_PROFILE = "*"

_SLUG_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?$")


def feature_enabled() -> bool:
    """Feature flag: app identity endpoints and OBO acceptance are opt-in."""
    return os.getenv("AION_APP_IDENTITY_ENABLED", "0").lower() in ("1", "true", "yes")


def assertion_ttl_sec() -> int:
    """Lifetime of a user assertion (short: it is only a hand-off proof)."""
    return max(10, min(300, int(os.getenv("AION_APP_ASSERTION_TTL_SEC", "60"))))


def obo_max_ttl_sec() -> int:
    """Upper bound (and default) of an OBO token lifetime."""
    return max(60, min(3600, int(os.getenv("AION_APP_OBO_TTL_SEC", "600"))))


def valid_slug(slug: str) -> bool:
    return bool(_SLUG_RE.match(slug or ""))


# --- App credential --------------------------------------------------------


def generate_app_token() -> tuple[str, str]:
    """Return ``(full_token, prefix8)`` for a new app credential."""
    alphabet = string.ascii_lowercase + string.digits
    prefix = "".join(secrets.choice(alphabet) for _ in range(8))
    secret = "".join(secrets.choice(alphabet) for _ in range(32))
    return f"{APP_TOKEN_PREFIX}{prefix}_{secret}", prefix


def hash_app_token(token: str) -> str:
    """SHA-256 of the credential (random ~165 bit secret: a slow hash adds nothing)."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def json_list(raw: Optional[str]) -> List[str]:
    """Decode a JSON string list column, tolerating legacy/invalid values."""
    try:
        v = json.loads(raw or "[]")
    except (TypeError, ValueError):
        return []
    return [str(x) for x in v] if isinstance(v, list) else []


def _utc(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


class AppAuthError(Exception):
    """Authentication/authorization failure with a stable machine code."""

    def __init__(self, status: int, code: str, message: str = "") -> None:
        super().__init__(code)
        self.status = status
        self.code = code
        self.message = message or code


async def authenticate_app(token: str) -> AppIdentityApp:
    """Resolve and validate an app credential (401 on any failure).

    Side effect: refreshes ``last_used_at`` (best effort, once per minute).
    """
    if not token or not token.startswith(APP_TOKEN_PREFIX):
        raise AppAuthError(401, "app_token_invalid", "Invalid app credential")
    async with get_async_session_maker()() as session:
        row = (
            await session.execute(
                select(AppIdentityApp).where(
                    AppIdentityApp.token_hash == hash_app_token(token)
                )
            )
        ).scalar_one_or_none()
        if row is None:
            raise AppAuthError(401, "app_token_invalid", "Invalid app credential")
        if row.revoked_at is not None:
            raise AppAuthError(401, "app_revoked", "App credential revoked")
        if row.disabled_at is not None:
            raise AppAuthError(401, "app_disabled", "App is disabled")
        now = datetime.now(timezone.utc)
        if (
            row.last_used_at is None
            or (now - _utc(row.last_used_at)).total_seconds() > 60
        ):
            row.last_used_at = now
            try:
                await session.commit()
            except Exception as exc:  # pragma: no cover - best effort
                logger.warning("app last_used_at update failed: %s", exc)
                await session.rollback()
        session.expunge(row)
        return row


async def get_active_app_by_slug(tenant_id: str, slug: str) -> AppIdentityApp:
    """Active (not revoked/disabled) app by slug; ``AppAuthError`` otherwise."""
    async with get_async_session_maker()() as session:
        row = (
            await session.execute(
                select(AppIdentityApp).where(
                    AppIdentityApp.tenant_id == tenant_id,
                    AppIdentityApp.slug == (slug or "").strip().lower(),
                )
            )
        ).scalar_one_or_none()
    if row is None:
        raise AppAuthError(403, "app_unknown", "Unknown application")
    if row.revoked_at is not None or row.disabled_at is not None:
        raise AppAuthError(403, "app_disabled", "Application is not active")
    return row


# --- Signed tokens (assertion / OBO) ---------------------------------------


def _signing_key() -> bytes:
    secret = chat_auth_secret()
    if not secret:
        raise AppAuthError(
            503,
            "app_identity_secret_missing",
            "AION_CHAT_AUTH_SECRET must be set to use app identity",
        )
    # Domain separation: a token signed here can never validate as a chat token
    # and vice versa, even though both derive from the same configured secret.
    return hmac.new(
        secret.encode("utf-8"), b"aion-app-identity-v1", hashlib.sha256
    ).digest()


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def _sign(prefix: str, claims: Dict[str, Any]) -> str:
    body = _b64(json.dumps(claims, separators=(",", ":"), sort_keys=True).encode())
    sig = hmac.new(_signing_key(), f"{prefix}{body}".encode(), hashlib.sha256).digest()
    return f"{prefix}{body}.{_b64(sig)}"


def _verify(prefix: str, token: str, typ: str) -> Dict[str, Any]:
    """Check signature, type and expiry; return claims or raise 401."""
    bad = AppAuthError(401, "token_invalid", "Invalid or expired token")
    if not token.startswith(prefix):
        raise bad
    try:
        body, sig = token[len(prefix) :].rsplit(".", 1)
        expect = hmac.new(
            _signing_key(), f"{prefix}{body}".encode(), hashlib.sha256
        ).digest()
        if not hmac.compare_digest(expect, _unb64(sig)):
            raise bad
        claims = json.loads(_unb64(body))
    except AppAuthError:
        raise
    except Exception:
        raise bad
    if not isinstance(claims, dict) or claims.get("typ") != typ:
        raise bad
    if int(claims.get("exp", 0)) <= int(time.time()):
        raise AppAuthError(401, "token_expired", "Token expired")
    return claims


def issue_assertion(*, user_row_id: str, app: AppIdentityApp) -> str:
    """Short-lived proof "user U is signed in", bound to one app (``aud``)."""
    now = int(time.time())
    return _sign(
        ASSERTION_PREFIX,
        {
            "typ": "asr",
            "sub": user_row_id,
            "app": app.id,
            "aud": app.slug,
            "ver": app.token_version,
            "iat": now,
            "exp": now + assertion_ttl_sec(),
            # Unique id so the exchange can refuse a replayed assertion.
            "jti": secrets.token_hex(12),
        },
    )


# jti -> expiry (epoch). Makes assertions single-use. In-process on purpose: the
# backend runs with a single worker (see CLAUDE.md), and the check-and-set below
# is atomic there, unlike a get-then-set against Redis.
_USED_ASSERTIONS: Dict[str, int] = {}


def consume_assertion(claims: Dict[str, Any]) -> bool:
    """Mark an assertion as used; ``False`` if it was already exchanged."""
    now = int(time.time())
    # Drop expired entries so the cache stays bounded by the assertion TTL.
    for jti in [j for j, exp in _USED_ASSERTIONS.items() if exp <= now]:
        _USED_ASSERTIONS.pop(jti, None)
    jti = str(claims.get("jti") or "")
    if not jti or jti in _USED_ASSERTIONS:
        return False
    _USED_ASSERTIONS[jti] = int(claims.get("exp", now)) + 1
    return True


def verify_assertion(token: str) -> Dict[str, Any]:
    return _verify(ASSERTION_PREFIX, token, "asr")


def verify_obo_signature(token: str) -> Dict[str, Any]:
    return _verify(OBO_PREFIX, token, "obo")


def looks_like_obo(token: str) -> bool:
    return (token or "").startswith(OBO_PREFIX)


# --- User gates & effective permissions ------------------------------------


async def user_gate_error(tenant_id: str, user_row_id: str) -> Optional[AppAuthError]:
    """Why this user must NOT get app access, or ``None`` if allowed.

    Mirrors the gates of the chat auth (disabled, service account, temp
    password, SSO link, 2FA enrolment) and additionally refuses non-human
    accounts: service accounts authenticate with API keys only.
    """
    async with get_async_session_maker()() as session:
        u = await session.get(User, user_row_id)
    if u is None or u.tenant_id != tenant_id:
        return AppAuthError(403, "user_not_found", "User not found")
    if u.disabled_at is not None:
        return AppAuthError(403, "user_disabled", "User is disabled")
    if (u.account_type or "human") != "human":
        return AppAuthError(403, "account_type_not_allowed", "Account type not allowed")
    if u.temp_password_expires_at is not None:
        return AppAuthError(403, "password_change_required")
    try:
        from src.auth.sso.login_mode import user_needs_link

        if await user_needs_link(tenant_id, user_row_id):
            return AppAuthError(403, "sso_link_required")
        from src.auth.mfa.totp import user_requires_enrollment

        if await user_requires_enrollment(tenant_id, user_row_id):
            return AppAuthError(403, "mfa_enrollment_required")
    except Exception as exc:  # fail closed: never grant on a failed gate check
        logger.warning("app identity gate check failed: %s", exc)
        return AppAuthError(503, "gate_check_failed")
    return None


def user_in_app_groups(app: AppIdentityApp, user: User) -> bool:
    """Group gate of an app: empty allow-list = any authenticated user."""
    from src.data.user_password import get_roles

    allowed = set(json_list(app.allowed_groups_json))
    return not allowed or bool(allowed & set(get_roles(user)))


async def load_user(user_row_id: str) -> Optional[User]:
    async with get_async_session_maker()() as session:
        return await session.get(User, user_row_id)


async def effective_profiles(app: AppIdentityApp, user_row_id: str) -> List[str]:
    """Profiles reachable through the app: app allowlist ∩ user's own access.

    ``["*"]`` means the app imposes no limit, so only the user's restriction
    applies (an unrestricted user then also gets ``["*"]``). Never wider than
    what the real user could use directly.
    """
    from src.access.principal import load_principal

    app_profiles = json_list(app.allowed_profiles_json)
    # ``None`` = the user has no profile restriction; a list (possibly empty)
    # is the exact set of profiles the user may use (direct grants and groups).
    principal = await load_principal(user_row_id)
    user_profiles = principal.allowed_ids("profile")
    if user_profiles is None:
        return list(app_profiles) if app_profiles else []
    user_profiles = list(user_profiles)
    if ANY_PROFILE in app_profiles:
        return user_profiles
    return [p for p in app_profiles if p in user_profiles]


# --- OBO exchange and verification -----------------------------------------


async def exchange_assertion(
    app: AppIdentityApp,
    assertion: str,
    *,
    scopes: Optional[List[str]] = None,
    ttl_sec: Optional[int] = None,
) -> Dict[str, Any]:
    """Turn (authenticated app + user assertion) into an OBO token.

    Raises ``AppAuthError`` for: bad/expired/foreign assertion, rotated app
    credential, inactive user, scopes beyond the app's grant, or no reachable
    profile for agent scopes. Returns the response body for the app.
    """
    claims = verify_assertion(assertion)
    if claims.get("app") != app.id or claims.get("aud") != app.slug:
        raise AppAuthError(403, "assertion_audience_mismatch")
    if int(claims.get("ver", 0)) != app.token_version:
        raise AppAuthError(
            401, "token_invalid", "Assertion predates credential rotation"
        )

    # Single use: a captured assertion cannot be exchanged twice.
    if not consume_assertion(claims):
        raise AppAuthError(401, "assertion_replayed", "Assertion already used")

    user_row_id = str(claims["sub"])
    gate = await user_gate_error(app.tenant_id, user_row_id)
    if gate:
        raise gate
    user = await load_user(user_row_id)
    if user is None:
        raise AppAuthError(403, "user_unknown", "User not available")
    if not user_in_app_groups(app, user):
        raise AppAuthError(403, "app_access_denied", "Not allowed for app")

    granted = set(json_list(app.allowed_scopes_json))
    requested = list(dict.fromkeys(scopes)) if scopes else sorted(granted)
    unknown = [s for s in requested if s not in APP_SCOPES]
    if unknown or not requested:
        raise AppAuthError(400, "scope_invalid", "Unknown or empty scope request")
    denied = [s for s in requested if s not in granted]
    if denied:
        raise AppAuthError(403, "scope_not_allowed", f"Scope not granted: {denied}")

    profiles = await effective_profiles(app, user_row_id)
    if not profiles and any(s != SCOPE_DATA_BRIDGE for s in requested):
        raise AppAuthError(403, "no_profiles_available", "No profile reachable")

    ttl = min(int(ttl_sec or obo_max_ttl_sec()), obo_max_ttl_sec())
    now = int(time.time())
    token = _sign(
        OBO_PREFIX,
        {
            "typ": "obo",
            "iss": "aion",
            "sub": user.id,
            "uid": user.identifier,
            "app": app.id,
            "aud": app.slug,
            "ver": app.token_version,
            "scp": sorted(requested),
            "prf": profiles,
            "iat": now,
            "exp": now + max(30, ttl),
            "jti": secrets.token_hex(8),
        },
    )
    return {
        "access_token": token,
        "token_type": "Bearer",
        "expires_in": max(30, ttl),
        "scope": " ".join(sorted(requested)),
        "profiles": profiles,
        "user": {"id": user.id, "identifier": user.identifier},
    }


@dataclass
class OboPrincipal:
    """A validated OBO token: who (user), via which app, with what limits."""

    user_row_id: str
    identifier: str
    app_id: str
    app_slug: str
    scopes: List[str] = field(default_factory=list)
    profiles: List[str] = field(default_factory=list)


async def authenticate_obo(token: str) -> OboPrincipal:
    """Full per-request validation of an OBO token.

    Beyond signature/expiry it re-checks live state, so revocations take effect
    on the very next call: app active and same ``token_version``, user still
    existing/active, and profiles recomputed against the user's *current* access
    (the token can only narrow them, never widen).
    """
    if not feature_enabled():
        raise AppAuthError(401, "app_identity_disabled")
    claims = verify_obo_signature(token)
    async with get_async_session_maker()() as session:
        app = await session.get(AppIdentityApp, str(claims.get("app")))
    if (
        app is None
        or app.revoked_at is not None
        or app.disabled_at is not None
        or app.token_version != int(claims.get("ver", 0))
    ):
        raise AppAuthError(401, "app_revoked", "App access revoked")
    user_row_id = str(claims["sub"])
    gate = await user_gate_error(app.tenant_id, user_row_id)
    if gate:
        raise gate
    user = await load_user(user_row_id)
    if user is None:
        raise AppAuthError(403, "user_unknown", "User not available")
    # Narrowing the app (groups, scopes) takes effect on already issued tokens.
    if not user_in_app_groups(app, user):
        raise AppAuthError(403, "app_access_denied", "Not allowed for app")
    live = await effective_profiles(app, user_row_id)
    token_prf = [str(p) for p in claims.get("prf", [])]
    if ANY_PROFILE in live:
        profiles = token_prf
    elif ANY_PROFILE in token_prf:
        profiles = live
    else:
        profiles = [p for p in token_prf if p in live]
    return OboPrincipal(
        user_row_id=user_row_id,
        identifier=user.identifier,
        app_id=app.id,
        app_slug=app.slug,
        # Token scopes ∩ the app's *current* grant: removing a scope from the
        # app disables it on live tokens immediately.
        scopes=[
            s
            for s in claims.get("scp", [])
            if s in APP_SCOPES and s in set(json_list(app.allowed_scopes_json))
        ],
        profiles=profiles,
    )
