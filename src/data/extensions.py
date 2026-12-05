"""Extension registry and one-time pairing for AION Agents extensions.

An *extension* (first user: AION Apps) is a separate product registered in
AION Agents, the control plane. This module holds the data rules shared by the
admin API (``src/api/admin_extensions.py``) and the public pairing endpoint
(``src/api/v1/extensions.py``):

* **Registry**: name, URL, icon, status, visibility and the service account the
  extension uses (``extensions`` table, migration ``i7n8o9p037``).
* **Pairing (proposal, not yet confirmed by the product owner)**: an admin
  issues a short-lived, single-use code; the extension exchanges it for its own
  API key, so nobody copies secrets by hand. Only the SHA-256 of the code
  secret is stored, wrong guesses are counted per code and burn it, and the
  claim of the code is an atomic ``UPDATE ... WHERE used_at IS NULL``.
* **Key lifecycle**: the key belongs to a dedicated service account
  (``svc-ext-<slug>``) and carries only the scopes the admin chose (none by
  default). Rotation and revocation act on that account's keys.

No secret is ever written to ``audit_log`` or returned except the API key at
pairing/rotation time. See ``docs/security/extensions.md``.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import string
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional
from urllib.parse import urlsplit

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from src.data import api_keys as api_keys_db
from src.data import service_accounts as svc
from src.data.engine import get_async_session_maker
from src.data.ids import new_uuid7_str
from src.data.models import ApiKey, Extension, ExtensionPairingCode, User

# Slug is the machine name and the suffix of the service account identifier.
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,55}$")
STATUS_PENDING = "pending"
STATUS_ACTIVE = "active"
STATUS_DISABLED = "disabled"
VISIBLE_TO = ("admins", "all")
ICON_MAX = 64

# Code format: ``aionpair_<prefix>_<secret>``. The prefix is the public lookup
# key (so attempts can be counted per code); the secret carries the entropy
# (~143 bits from a 31-symbol alphabet) and is never stored.
_CODE_ALPHABET = string.ascii_lowercase + string.digits
_CODE_PREFIX_LEN = 8
_CODE_SECRET_LEN = 28
_CODE_RE = re.compile(r"^aionpair_([a-z0-9]{8})_([a-z0-9]{28})$")


class ExtensionError(Exception):
    """Domain error carrying a stable ``code`` and an HTTP status for the API."""

    def __init__(self, code: str, status: int = 400, **extra: Any) -> None:
        super().__init__(code)
        self.code = code
        self.status = status
        self.extra = extra


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _utc(dt: Optional[datetime]) -> Optional[datetime]:
    """SQLite returns naive datetimes: treat them as UTC."""
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def pairing_ttl_minutes() -> int:
    """Lifetime of a pairing code (``AION_EXTENSION_PAIRING_TTL_MINUTES``, 1..60, default 15)."""
    try:
        v = int(os.getenv("AION_EXTENSION_PAIRING_TTL_MINUTES", "15"))
    except ValueError:
        v = 15
    return max(1, min(v, 60))


def key_ttl_days() -> int:
    """Lifetime of the extension key (``AION_EXTENSION_KEY_TTL_DAYS``, default 90)."""
    try:
        v = int(os.getenv("AION_EXTENSION_KEY_TTL_DAYS", "90"))
    except ValueError:
        v = 90
    return max(1, min(v, svc.MAX_KEY_TTL_DAYS))


def pairing_max_attempts() -> int:
    """Wrong guesses allowed per code before it is burned (default 5)."""
    try:
        v = int(os.getenv("AION_EXTENSION_PAIRING_MAX_ATTEMPTS", "5"))
    except ValueError:
        v = 5
    return max(1, min(v, 20))


def normalize_url(raw: str) -> str:
    """Validate an extension URL: http(s), host present, no credentials/fragment.

    The URL is shown as a navigation link, so ``javascript:`` and friends must
    never get through; embedded credentials would leak into the UI.
    """
    url = (raw or "").strip()
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ExtensionError("invalid_url", 422)
    if parts.username or parts.password or parts.fragment:
        raise ExtensionError("invalid_url", 422)
    return url.rstrip("/") if not parts.query else url


def validate_slug(raw: str) -> str:
    slug = (raw or "").strip().lower()
    if not SLUG_RE.match(slug):
        raise ExtensionError("invalid_slug", 422)
    return slug


def validate_visible_to(raw: str) -> str:
    if raw not in VISIBLE_TO:
        raise ExtensionError("invalid_visible_to", 422)
    return raw


def clean_icon(raw: Optional[str]) -> Optional[str]:
    """Icon is a lucide name or short emoji; control chars and long text are refused."""
    icon = (raw or "").strip()
    if not icon:
        return None
    if len(icon) > ICON_MAX or any(ord(c) < 32 for c in icon):
        raise ExtensionError("invalid_icon", 422)
    return icon


def scopes_of(ext: Extension) -> List[str]:
    try:
        v = json.loads(ext.scopes_json or "[]")
    except (json.JSONDecodeError, TypeError):
        return []
    return [s for s in v if isinstance(s, str)] if isinstance(v, list) else []


def _hash_secret(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


def generate_code() -> tuple[str, str, str]:
    """Return ``(full_code, prefix, secret)``; the full code is shown once."""
    prefix = "".join(secrets.choice(_CODE_ALPHABET) for _ in range(_CODE_PREFIX_LEN))
    secret = "".join(secrets.choice(_CODE_ALPHABET) for _ in range(_CODE_SECRET_LEN))
    return f"aionpair_{prefix}_{secret}", prefix, secret


# --------------------------------------------------------------------- registry


async def get_extension(
    session: AsyncSession, tenant_id: str, ext_id: str
) -> Optional[Extension]:
    ext = await session.get(Extension, ext_id)
    return ext if ext is not None and ext.tenant_id == tenant_id else None


async def list_extensions(session: AsyncSession, tenant_id: str) -> List[Extension]:
    q = (
        select(Extension)
        .where(Extension.tenant_id == tenant_id)
        .order_by(Extension.created_at.asc(), Extension.name.asc())
    )
    return list((await session.execute(q)).scalars().all())


async def create_extension(
    session: AsyncSession,
    *,
    tenant_id: str,
    slug: str,
    name: str,
    url: str,
    icon: Optional[str],
    visible_to: str,
    scopes: List[str],
    created_by: Optional[str],
) -> Extension:
    """Insert a *pending* extension (caller commits). Slug is unique per tenant."""
    slug = validate_slug(slug)
    clash = (
        await session.execute(
            select(Extension.id).where(
                Extension.tenant_id == tenant_id, Extension.slug == slug
            )
        )
    ).first()
    if clash:
        raise ExtensionError("extension_exists", 409)
    ext = Extension(
        id=new_uuid7_str(),
        tenant_id=tenant_id,
        slug=slug,
        name=name.strip(),
        url=normalize_url(url),
        icon=clean_icon(icon),
        status=STATUS_PENDING,
        visible_to=validate_visible_to(visible_to),
        scopes_json=json.dumps(sorted(set(scopes))),
        created_by=created_by,
    )
    session.add(ext)
    await session.flush()
    return ext


# ---------------------------------------------------------------------- pairing


async def issue_code(
    session: AsyncSession, ext: Extension, *, actor: Optional[str]
) -> tuple[ExtensionPairingCode, str]:
    """Create a pairing code for ``ext`` (caller commits); returns ``(row, full_code)``.

    Any still-open code of the same extension is revoked first, so at most one
    code is valid at a time. Refused for disabled extensions.
    """
    if ext.status == STATUS_DISABLED:
        raise ExtensionError("extension_disabled", 409)
    now = _now()
    await session.execute(
        update(ExtensionPairingCode)
        .where(
            ExtensionPairingCode.extension_id == ext.id,
            ExtensionPairingCode.used_at.is_(None),
            ExtensionPairingCode.revoked_at.is_(None),
        )
        .values(revoked_at=now)
    )
    full, prefix, secret = generate_code()
    row = ExtensionPairingCode(
        id=new_uuid7_str(),
        tenant_id=ext.tenant_id,
        extension_id=ext.id,
        prefix=prefix,
        code_hash=_hash_secret(secret),
        created_by=actor,
        expires_at=now + timedelta(minutes=pairing_ttl_minutes()),
        max_attempts=pairing_max_attempts(),
    )
    session.add(row)
    await session.flush()
    return row, full


async def revoke_open_codes(session: AsyncSession, ext_id: str) -> int:
    """Invalidate the unused codes of an extension (caller commits)."""
    res = await session.execute(
        update(ExtensionPairingCode)
        .where(
            ExtensionPairingCode.extension_id == ext_id,
            ExtensionPairingCode.used_at.is_(None),
            ExtensionPairingCode.revoked_at.is_(None),
        )
        .values(revoked_at=_now())
    )
    return int(res.rowcount or 0)


async def _record_failed_attempt(code_id: str, max_attempts: int) -> None:
    """Count a wrong guess in its own transaction; burn the code at the limit."""
    async with get_async_session_maker()() as session:
        row = await session.get(ExtensionPairingCode, code_id)
        if row is None or row.used_at is not None or row.revoked_at is not None:
            return
        row.attempts = (row.attempts or 0) + 1
        if row.attempts >= max_attempts:
            row.revoked_at = _now()
        await session.commit()


async def _ensure_service_account(ext: Extension, tenant_id: str) -> str:
    """Return the extension's service account id, creating it on first pairing.

    Never adopts a pre-existing account that the extension does not already
    point to: an admin-made ``svc-ext-<slug>`` could carry broader access.
    """
    if ext.service_account_id:
        return ext.service_account_id
    try:
        return await svc.create_service_account(
            tenant_id=tenant_id,
            slug=f"ext-{ext.slug}",
            display_name=ext.name,
            description=f"AION extension '{ext.name}' (managed by Extensions)",
            ltm_enabled=False,
            max_api_keys=3,
            api_key_max_ttl_days=key_ttl_days(),
            created_by="extension-pairing",
        )
    except svc.UserAlreadyExistsError:
        raise ExtensionError("service_account_exists", 409)


async def exchange_code(code: str) -> Dict[str, Any]:
    """Exchange a pairing code for the extension's API key (public endpoint logic).

    All failures that depend on the code (unknown, wrong, expired, used,
    revoked, extension disabled) raise the same ``invalid_pairing_code`` so a
    caller cannot tell them apart. ``ExtensionError.extra["reason"]`` holds the
    real cause for the audit log only. Returns the extension, the account and
    the one-time ``key``.
    """
    m = _CODE_RE.match((code or "").strip())
    if not m:
        raise ExtensionError("invalid_pairing_code", 400, reason="malformed")
    prefix, secret = m.group(1), m.group(2)

    async with get_async_session_maker()() as session:
        row = (
            await session.execute(
                select(ExtensionPairingCode).where(
                    ExtensionPairingCode.prefix == prefix
                )
            )
        ).scalar_one_or_none()
        if row is None:
            raise ExtensionError("invalid_pairing_code", 400, reason="unknown")
        code_id, ext_id = row.id, row.extension_id
        max_attempts = row.max_attempts
        fail = lambda reason: ExtensionError(  # noqa: E731
            "invalid_pairing_code", 400, reason=reason, extension_id=ext_id
        )
        if row.used_at is not None:
            raise fail("used")
        if row.revoked_at is not None or (row.attempts or 0) >= max_attempts:
            raise fail("revoked")
        if _utc(row.expires_at) <= _now():
            raise fail("expired")
        if not hmac.compare_digest(row.code_hash, _hash_secret(secret)):
            wrong = True
        else:
            wrong = False
        ext = await session.get(Extension, ext_id)
        tenant_id = row.tenant_id
    if wrong:
        await _record_failed_attempt(code_id, max_attempts)
        raise fail("wrong_secret")
    if ext is None or ext.status == STATUS_DISABLED:
        raise fail("extension_disabled")

    account_id = await _ensure_service_account(ext, tenant_id)

    async with get_async_session_maker()() as session:
        # Atomic claim: only one concurrent exchange can flip used_at.
        res = await session.execute(
            update(ExtensionPairingCode)
            .where(
                ExtensionPairingCode.id == code_id,
                ExtensionPairingCode.used_at.is_(None),
                ExtensionPairingCode.revoked_at.is_(None),
            )
            .values(used_at=_now())
        )
        if not res.rowcount:
            await session.rollback()
            raise fail("used")
        ext = await session.get(Extension, ext_id)
        user = await session.get(User, account_id)
        if ext is None or user is None:
            await session.rollback()
            raise fail("extension_missing")
        # Re-pairing after a revoke: drop leftovers, re-enable the account.
        await api_keys_db.revoke_all_for_user(session, user.id)
        user.disabled_at = None
        key_row, full_key = await api_keys_db.create_user_key(
            session,
            user,
            name=f"{ext.slug} (pairing)",
            scopes=scopes_of(ext),
            ttl_days=min(key_ttl_days(), int(user.api_key_max_ttl_days)),
        )
        ext.service_account_id = user.id
        ext.status = STATUS_ACTIVE
        ext.paired_at = _now()
        ext.updated_at = _now()
        await session.commit()
        out = {
            "extension": {"id": ext.id, "slug": ext.slug, "name": ext.name},
            "service_account": {"id": user.id, "identifier": user.identifier},
            "key": full_key,
            "key_prefix": key_row.prefix,
            "scopes": scopes_of(ext),
            "expires_at": _utc(key_row.expires_at).isoformat(),
        }
    svc.invalidate_ltm_cache(out["service_account"]["identifier"])
    return out


# ------------------------------------------------------------- key life cycle


async def rotate_key(session: AsyncSession, ext: Extension) -> tuple[ApiKey, str]:
    """Issue a new key and revoke the previous ones at once (caller commits).

    The old key stops working immediately; the new one is returned once. Only
    possible for a paired, enabled extension.
    """
    if ext.status == STATUS_DISABLED:
        raise ExtensionError("extension_disabled", 409)
    user = (
        await session.get(User, ext.service_account_id)
        if ext.service_account_id
        else None
    )
    if user is None or ext.status != STATUS_ACTIVE:
        raise ExtensionError("extension_not_paired", 409)
    await api_keys_db.revoke_all_for_user(session, user.id)
    row, full = await api_keys_db.create_user_key(
        session,
        user,
        name=f"{ext.slug} (rotated)",
        scopes=scopes_of(ext),
        ttl_days=min(key_ttl_days(), int(user.api_key_max_ttl_days)),
    )
    ext.updated_at = _now()
    return row, full


async def revoke_extension(session: AsyncSession, ext: Extension) -> int:
    """Unpair: revoke every key, disable the account, void open codes (caller commits).

    The extension returns to ``pending`` and can be paired again with a new
    code. Returns the number of keys revoked.
    """
    revoked = 0
    if ext.service_account_id:
        revoked = await api_keys_db.revoke_all_for_user(session, ext.service_account_id)
        user = await session.get(User, ext.service_account_id)
        if user is not None:
            svc.set_disabled(user, True)
    await revoke_open_codes(session, ext.id)
    if ext.status != STATUS_DISABLED:
        ext.status = STATUS_PENDING
    ext.paired_at = None
    ext.updated_at = _now()
    return revoked


async def set_enabled(session: AsyncSession, ext: Extension, enabled: bool) -> bool:
    """Enable/disable (caller commits); returns True when the state changed.

    Disabling also disables the service account, so its keys are rejected at
    once and the entry disappears from the navigation; keys are kept.
    """
    user = (
        await session.get(User, ext.service_account_id)
        if ext.service_account_id
        else None
    )
    if not enabled:
        if ext.status == STATUS_DISABLED:
            return False
        ext.status = STATUS_DISABLED
        if user is not None:
            svc.set_disabled(user, True)
        await revoke_open_codes(session, ext.id)
    else:
        if ext.status != STATUS_DISABLED:
            return False
        paired = ext.paired_at is not None and user is not None
        ext.status = STATUS_ACTIVE if paired else STATUS_PENDING
        if paired and user is not None:
            svc.set_disabled(user, False)
    ext.updated_at = _now()
    return True
