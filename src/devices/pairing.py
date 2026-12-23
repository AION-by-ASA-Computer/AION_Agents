"""Node identity: pairing codes, public keys, challenges and tickets.

Flow (ADL section 2): a person creates a one-time code; the Node exchanges it
for a node id while sending its P-256 public key and stays ``pending`` until the
confirmation number is approved; afterwards each session starts with a signed
challenge that yields a short-lived ticket, valid only on the Node endpoints.

Codes follow the approach of ``src/data/extensions.py`` (hash only, TTL,
attempt limit, atomic claim). Nonces and tickets live in process memory: the
backend runs with one worker and a restart simply makes Nodes sign again.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import secrets
import string
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional, Tuple

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
from sqlalchemy import func, select, update

from src.data.engine import get_async_session_maker
from src.data.ids import new_uuid7_str
from src.data.models import Device, DevicePairingCode, User
from src.devices import settings as device_settings
from src.devices.errors import DeviceError
from src.devices.protocol.frames import signing_input
from src.devices.protocol.manifest import clean_text, validate_manifest

CODE_TTL_MINUTES = 10
CODE_MAX_ATTEMPTS = 5
NONCE_TTL_SEC = 60
TICKET_TTL_SEC = 600
TICKET_PREFIX = "adlt_"
# Bound of the in-memory stores, far above what 50 nodes need.
_MAX_ENTRIES = 2000

_ALPHABET = string.ascii_lowercase + string.digits
_CODE_RE = re.compile(r"^aiondev_([a-z0-9]{8})_([a-z0-9]{28})$")

# nonce -> (node_id, expires monotonic)
_nonces: Dict[str, Tuple[str, float]] = {}
# sha256(ticket) -> (node_id, expires monotonic)
_tickets: Dict[str, Tuple[str, float]] = {}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _utc(dt: datetime) -> datetime:
    """SQLite returns naive datetimes: they are UTC."""
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _b64url_decode(text: str) -> bytes:
    if not re.fullmatch(r"[A-Za-z0-9_-]*", text or ""):
        raise ValueError("not base64url")
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _remember(store: Dict[str, Tuple[str, float]], key: str, node: str, ttl: int):
    """Insert with expiry, dropping stale (then oldest) entries when full."""
    now = time.monotonic()
    if len(store) >= _MAX_ENTRIES:
        for k in [k for k, (_n, exp) in store.items() if exp <= now]:
            store.pop(k, None)
        while len(store) >= _MAX_ENTRIES:
            store.pop(next(iter(store)))
    store[key] = (node, now + ttl)


def load_public_key(jwk: Any) -> Tuple[ec.EllipticCurvePublicKey, str]:
    """Parse a P-256 public JWK; returns the key and its canonical JSON.

    A JWK carrying the private member ``d`` is refused: a private key must
    never leave the Node.
    """
    bad = DeviceError("invalid_public_key", 422, "publicKey must be a P-256 JWK")
    if not isinstance(jwk, dict) or "d" in jwk:
        raise bad
    if jwk.get("kty") != "EC" or jwk.get("crv") != "P-256":
        raise bad
    try:
        x, y = _b64url_decode(jwk["x"]), _b64url_decode(jwk["y"])
        if len(x) != 32 or len(y) != 32:
            raise bad
        key = ec.EllipticCurvePublicNumbers(
            int.from_bytes(x, "big"), int.from_bytes(y, "big"), ec.SECP256R1()
        ).public_key()  # raises when the point is not on the curve
    except (KeyError, TypeError, ValueError):
        raise bad
    canonical = {"kty": "EC", "crv": "P-256", "x": jwk["x"], "y": jwk["y"]}
    return key, json.dumps(canonical, sort_keys=True)


def verify_signature(public_key_json: str, data: bytes, signature_b64url: str) -> bool:
    """ECDSA P-256 / SHA-256 with a raw 64-byte ``r||s`` signature."""
    try:
        raw = _b64url_decode(signature_b64url)
        if len(raw) != 64:
            return False
        key, _ = load_public_key(json.loads(public_key_json))
        der = encode_dss_signature(
            int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big")
        )
        key.verify(der, data, ec.ECDSA(hashes.SHA256()))
        return True
    except (InvalidSignature, ValueError, DeviceError):
        return False


# ------------------------------------------------------------------ pairing codes


async def create_code(
    *, created_by: str, owner_user_id: Optional[str], tenant: Optional[str] = None
) -> Tuple[str, datetime]:
    """New one-time code (returned once). ``owner_user_id`` None = company device."""
    tid = tenant or device_settings.tenant_id()
    current = await device_settings.require_enabled(tid)
    async with get_async_session_maker()() as session:
        if owner_user_id is not None:
            if not current.personal_kinds:
                raise DeviceError("personal_devices_disabled", 403)
            owned = await session.scalar(
                select(func.count(Device.id)).where(
                    Device.tenant_id == tid,
                    Device.owner_user_id == owner_user_id,
                    Device.parent_id.is_(None),
                    Device.revoked_at.is_(None),
                )
            )
            if (owned or 0) >= current.max_devices_per_user:
                raise DeviceError("device_limit_reached", 409)
        now = _now()
        # One open code per creator: a new QR replaces the previous one.
        await session.execute(
            update(DevicePairingCode)
            .where(
                DevicePairingCode.tenant_id == tid,
                DevicePairingCode.created_by == created_by,
                DevicePairingCode.used_at.is_(None),
                DevicePairingCode.revoked_at.is_(None),
            )
            .values(revoked_at=now)
        )
        prefix = "".join(secrets.choice(_ALPHABET) for _ in range(8))
        secret = "".join(secrets.choice(_ALPHABET) for _ in range(28))
        expires = now + timedelta(minutes=CODE_TTL_MINUTES)
        session.add(
            DevicePairingCode(
                id=new_uuid7_str(),
                tenant_id=tid,
                prefix=prefix,
                code_hash=_sha256(secret),
                created_by=created_by,
                owner_user_id=owner_user_id,
                expires_at=expires,
                max_attempts=CODE_MAX_ATTEMPTS,
            )
        )
        await session.commit()
    return f"aiondev_{prefix}_{secret}", expires


async def pair(
    *, code: str, public_key: Any, node_name: Any, manifest: Any
) -> Dict[str, Any]:
    """Claim a code and create the pending node with its pending children.

    Every code-dependent failure answers ``invalid_pairing_code`` so a caller
    learns nothing by guessing. The key and manifest are validated first so a
    bad request does not burn a good code.
    """
    from src.devices import registry

    _, key_json = load_public_key(public_key)
    checked = validate_manifest(manifest)
    bad = DeviceError("invalid_pairing_code", 400)
    m = _CODE_RE.match(str(code or "").strip())
    if not m:
        raise bad
    prefix, secret = m.group(1), m.group(2)

    async with get_async_session_maker()() as session:
        row = (
            await session.execute(
                select(DevicePairingCode).where(DevicePairingCode.prefix == prefix)
            )
        ).scalar_one_or_none()
        if (
            row is None
            or row.used_at is not None
            or row.revoked_at is not None
            or row.attempts >= row.max_attempts
            or _utc(row.expires_at) <= _now()
        ):
            raise bad
        if not hmac.compare_digest(row.code_hash, _sha256(secret)):
            row.attempts += 1
            if row.attempts >= row.max_attempts:
                row.revoked_at = _now()
            await session.commit()
            raise bad
        # A code created by a user who has since been removed is dead.
        if row.owner_user_id and await session.get(User, row.owner_user_id) is None:
            raise bad
        current = await device_settings.require_enabled(row.tenant_id)
        if row.owner_user_id and not current.personal_kinds:
            raise DeviceError("personal_devices_disabled", 403)
        api_base = device_settings.public_api_base(current)

        node_id = f"node_{new_uuid7_str()}"
        claimed = await session.execute(
            update(DevicePairingCode)
            .where(
                DevicePairingCode.id == row.id,
                DevicePairingCode.used_at.is_(None),
                DevicePairingCode.revoked_at.is_(None),
            )
            .values(used_at=_now(), node_id=node_id)
        )
        if not claimed.rowcount:  # lost the race to another request
            await session.rollback()
            raise bad
        # Drawn after the key arrived and independent of it and of the code, so
        # it cannot be predicted or ground by whoever photographed the QR.
        confirmation = f"{secrets.randbelow(1_000_000):06d}"
        node = Device(
            id=node_id,
            tenant_id=row.tenant_id,
            owner_user_id=row.owner_user_id,
            name=clean_text(node_name) or "Device",
            device_class=checked["class"],
            platform=checked["platform"],
            public_key=key_json,
            manifest_json=json.dumps(checked),
            approval_state="pending",
            confirmation_code=confirmation,
        )
        session.add(node)
        await session.flush()
        await registry.sync_children(session, node, checked)
        tenant, owner, created_by = row.tenant_id, row.owner_user_id, row.created_by
        await session.commit()
    return {
        "nodeId": node_id,
        "status": "pending",
        "confirmationCode": confirmation,
        "apiBase": api_base,
        # Not part of the wire response: used by the caller for the audit event.
        "_audit": {"tenant": tenant, "owner": owner, "created_by": created_by},
    }


# ------------------------------------------------------------ challenge / ticket


async def _usable_node(node_id: str) -> Device:
    """The node, or the protocol error for its state."""
    async with get_async_session_maker()() as session:
        node = await session.get(Device, str(node_id or ""))
    if node is None or node.parent_id is not None:
        raise DeviceError("unknown_node", 404)
    if node.revoked_at is not None:
        raise DeviceError("revoked", 410)
    if node.approval_state != "approved":
        raise DeviceError("pending_approval", 409)
    await device_settings.require_enabled(node.tenant_id)
    return node


async def challenge(node_id: str) -> str:
    """Single-use nonce for an approved node."""
    node = await _usable_node(node_id)
    nonce = secrets.token_urlsafe(32)
    _remember(_nonces, nonce, node.id, NONCE_TTL_SEC)
    return nonce


async def open_session(node_id: str, nonce: str, signature: str) -> str:
    """Verify the signed challenge and issue a ticket."""
    node = await _usable_node(node_id)
    # Popped before verifying: a nonce is good for one attempt only.
    entry = _nonces.pop(str(nonce or ""), None)
    if entry is None or entry[0] != node.id or entry[1] <= time.monotonic():
        raise DeviceError("invalid_nonce", 401)
    current = await device_settings.get_settings(node.tenant_id)
    host = device_settings.signing_host(device_settings.public_api_base(current))
    if not verify_signature(
        node.public_key, signing_input(node.id, host, nonce), signature
    ):
        raise DeviceError("invalid_signature", 401)
    ticket = TICKET_PREFIX + secrets.token_urlsafe(32)
    _remember(_tickets, _sha256(ticket), node.id, TICKET_TTL_SEC)
    return ticket


async def paired_node(node_id: str) -> Optional[Device]:
    """The row of a node whose signature was just verified."""
    async with get_async_session_maker()() as session:
        return await session.get(Device, node_id)


async def node_for_ticket(ticket: str) -> Device:
    """Node owning a live ticket; ``invalid_ticket`` otherwise."""
    bad = DeviceError("invalid_ticket", 401)
    if not str(ticket or "").startswith(TICKET_PREFIX):
        raise bad
    entry = _tickets.get(_sha256(ticket))
    if entry is None or entry[1] <= time.monotonic():
        raise bad
    async with get_async_session_maker()() as session:
        node = await session.get(Device, entry[0])
    if node is None or node.revoked_at is not None or node.approval_state != "approved":
        raise bad
    return node


def drop_tickets(node_id: str) -> None:
    """Forget every ticket and nonce of a node (revocation)."""
    for store in (_tickets, _nonces):
        for key in [k for k, (n, _e) in store.items() if n == node_id]:
            store.pop(key, None)


def reset_state() -> None:
    """Empty the in-memory stores (tests)."""
    _tickets.clear()
    _nonces.clear()
