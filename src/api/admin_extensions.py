"""Admin endpoints for the extension registry (``/admin/extensions``).

AION Agents is the control plane; extensions such as AION Apps are registered
here (name, URL, icon, visibility) and paired with a one-time code, so no secret
is copied by hand. The router is included by ``src/api/admin.py`` under the
``/admin`` router: every route inherits ``require_admin_role`` (API keys are
always refused there, so an extension can never manage its own registration).

* ``POST /admin/extensions``                      register (pending)
* ``PATCH /admin/extensions/{id}``                edit / disable / enable
* ``POST /admin/extensions/{id}/pairing-codes``   one-time code (shown once)
* ``POST /admin/extensions/{id}/rotate-key``      new key, old ones revoked
* ``POST /admin/extensions/{id}/revoke``          unpair (keys revoked)
* ``DELETE /admin/extensions/{id}``               remove registration + account

The view shows which service account the extension uses and which scopes its
key carries. Every mutation is written to ``audit_log`` without secrets.
Logic lives in ``src/data/extensions.py``; see ``docs/security/extensions.md``.
"""

from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select

from src.api.auth.api_key_view import iso, serialize_key, validated_scopes
from src.api.auth_login import ChatAuthIdentity, require_admin_role
from src.data import api_keys as api_keys_db
from src.data import extensions as ext_data
from src.data import service_accounts as svc
from src.data.audit import record_admin_action
from src.data.engine import get_async_session_maker
from src.data.models import Extension, ExtensionPairingCode, User

logger = logging.getLogger("aion.api.admin_extensions")

router = APIRouter(prefix="/extensions", tags=["admin-extensions"])


def _tenant_id() -> str:
    return (os.getenv("AION_DEFAULT_TENANT_ID") or "default").strip()


class ExtensionCreate(BaseModel):
    """Body of ``POST /admin/extensions``."""

    slug: str = Field(..., min_length=2, max_length=56)
    name: str = Field(..., min_length=1, max_length=128)
    url: str = Field(..., min_length=1, max_length=512)
    icon: Optional[str] = Field(None, max_length=64)
    visible_to: str = "admins"
    # Scopes the extension key will carry. Empty by default (identity only):
    # grant only what exists today; see docs/security/extensions.md.
    scopes: List[str] = Field(default_factory=list)


class ExtensionUpdate(BaseModel):
    """Body of ``PATCH /admin/extensions/{id}``; omitted fields are unchanged."""

    name: Optional[str] = Field(None, min_length=1, max_length=128)
    url: Optional[str] = Field(None, min_length=1, max_length=512)
    icon: Optional[str] = Field(None, max_length=64)
    visible_to: Optional[str] = None
    scopes: Optional[List[str]] = None
    disabled: Optional[bool] = None


def _raise(e: ext_data.ExtensionError) -> None:
    raise HTTPException(e.status, detail={"code": e.code, **e.extra})


async def _view(session, ext: Extension) -> Dict[str, Any]:
    """Admin view: registry fields, service account, key permissions, open code."""
    now = datetime.now(timezone.utc)
    account = None
    keys: List[Dict[str, Any]] = []
    if ext.service_account_id:
        user = await session.get(User, ext.service_account_id)
        if user is not None:
            account = {
                "id": user.id,
                "identifier": user.identifier,
                "disabled": user.disabled_at is not None,
            }
            rows = await api_keys_db.list_user_keys(session, user.id)
            keys = [serialize_key(r, now) for r in rows]
    code = (
        await session.execute(
            select(ExtensionPairingCode)
            .where(
                ExtensionPairingCode.extension_id == ext.id,
                ExtensionPairingCode.used_at.is_(None),
                ExtensionPairingCode.revoked_at.is_(None),
            )
            .order_by(ExtensionPairingCode.created_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    pending_code = None
    if code is not None and ext_data._utc(code.expires_at) > now:
        # Never the code itself (only its hash is stored): just its state.
        pending_code = {
            "expires_at": iso(code.expires_at),
            "attempts": code.attempts,
            "max_attempts": code.max_attempts,
        }
    active_keys = [k for k in keys if k["status"] == "active"]
    return {
        "id": ext.id,
        "slug": ext.slug,
        "name": ext.name,
        "url": ext.url,
        "icon": ext.icon,
        "status": ext.status,
        "visible_to": ext.visible_to,
        "scopes": ext_data.scopes_of(ext),
        "service_account": account,
        # Permissions actually held by the live keys (may lag ``scopes`` until rotation).
        "key_scopes": sorted({s for k in active_keys for s in k["scopes"]}),
        "keys": keys,
        "pending_code": pending_code,
        "created_by": ext.created_by,
        "created_at": iso(ext.created_at),
        "paired_at": iso(ext.paired_at),
    }


async def _load_or_404(session, ext_id: str) -> Extension:
    ext = await ext_data.get_extension(session, _tenant_id(), ext_id)
    if ext is None:
        raise HTTPException(404, detail={"code": "extension_not_found"})
    return ext


async def _audit(
    auth: ChatAuthIdentity, op: str, ext_id: str, payload: Dict[str, Any]
) -> None:
    await record_admin_action(
        tenant_id=_tenant_id(),
        actor=auth.identifier,
        operation=f"extension.{op}",
        resource_type="extension",
        resource_id=ext_id,
        payload=payload,
    )


@router.get("")
async def list_extensions() -> Dict[str, Any]:
    """All registered extensions with their account and key permissions."""
    async with get_async_session_maker()() as session:
        rows = await ext_data.list_extensions(session, _tenant_id())
        return {"items": [await _view(session, e) for e in rows]}


@router.post("", status_code=201)
async def create_extension(
    body: ExtensionCreate, auth: ChatAuthIdentity = Depends(require_admin_role)
) -> Dict[str, Any]:
    """Register an extension in ``pending`` state (no account or key yet)."""
    scopes = validated_scopes(body.scopes)
    try:
        async with get_async_session_maker()() as session:
            ext = await ext_data.create_extension(
                session,
                tenant_id=_tenant_id(),
                slug=body.slug,
                name=body.name,
                url=body.url,
                icon=body.icon,
                visible_to=body.visible_to,
                scopes=scopes,
                created_by=auth.identifier,
            )
            await session.commit()
            out = await _view(session, ext)
    except ext_data.ExtensionError as e:
        _raise(e)
    await _audit(
        auth,
        "create",
        out["id"],
        {"slug": out["slug"], "url": out["url"], "scopes": scopes},
    )
    return out


@router.get("/{ext_id}")
async def get_extension(ext_id: str) -> Dict[str, Any]:
    async with get_async_session_maker()() as session:
        return await _view(session, await _load_or_404(session, ext_id))


@router.patch("/{ext_id}")
async def update_extension(
    ext_id: str,
    body: ExtensionUpdate,
    auth: ChatAuthIdentity = Depends(require_admin_role),
) -> Dict[str, Any]:
    """Edit registry fields, or disable/enable the extension.

    Changing ``scopes`` affects the *next* key (pairing or rotation): live keys
    keep what they were minted with, which ``key_scopes`` shows. Disabling also
    disables the service account, so the keys are rejected at once.
    """
    changed: Dict[str, Any] = {}
    toggled: Optional[str] = None
    try:
        async with get_async_session_maker()() as session:
            ext = await _load_or_404(session, ext_id)
            if body.name is not None:
                ext.name = body.name.strip()
                changed["name"] = ext.name
            if body.url is not None:
                ext.url = ext_data.normalize_url(body.url)
                changed["url"] = ext.url
            if body.icon is not None:
                ext.icon = ext_data.clean_icon(body.icon)
                changed["icon"] = ext.icon
            if body.visible_to is not None:
                ext.visible_to = ext_data.validate_visible_to(body.visible_to)
                changed["visible_to"] = ext.visible_to
            if body.scopes is not None:
                scopes = validated_scopes(body.scopes)
                ext.scopes_json = json.dumps(scopes)
                changed["scopes"] = scopes
            if body.disabled is not None and await ext_data.set_enabled(
                session, ext, not body.disabled
            ):
                toggled = "disable" if body.disabled else "enable"
            ext.updated_at = datetime.now(timezone.utc)
            await session.commit()
            await session.refresh(ext)
            out = await _view(session, ext)
    except ext_data.ExtensionError as e:
        _raise(e)
    if changed:
        await _audit(auth, "update", ext_id, changed)
    if toggled:
        await _audit(auth, toggled, ext_id, {"slug": out["slug"]})
    return out


@router.post("/{ext_id}/pairing-codes", status_code=201)
async def create_pairing_code(
    ext_id: str, auth: ChatAuthIdentity = Depends(require_admin_role)
) -> Dict[str, Any]:
    """Issue a one-time pairing code; the code is returned only here.

    Replaces any earlier open code of the extension. The admin gives it to the
    extension (e.g. pastes it in AION Apps), which exchanges it at
    ``POST /v1/extensions/pair``.
    """
    try:
        async with get_async_session_maker()() as session:
            ext = await _load_or_404(session, ext_id)
            row, code = await ext_data.issue_code(session, ext, actor=auth.identifier)
            await session.commit()
            expires = iso(row.expires_at)
            prefix = row.prefix
    except ext_data.ExtensionError as e:
        _raise(e)
    # Prefix only (public lookup part): identifies the code without allowing its use.
    await _audit(
        auth, "pairing_code.create", ext_id, {"prefix": prefix, "expires_at": expires}
    )
    return {"code": code, "expires_at": expires, "extension_id": ext_id}


@router.post("/{ext_id}/rotate-key")
async def rotate_extension_key(
    ext_id: str, auth: ChatAuthIdentity = Depends(require_admin_role)
) -> Dict[str, Any]:
    """New key for the paired extension; the previous keys stop working now."""
    try:
        async with get_async_session_maker()() as session:
            ext = await _load_or_404(session, ext_id)
            row, full = await ext_data.rotate_key(session, ext)
            await session.commit()
            out = serialize_key(row, datetime.now(timezone.utc))
    except ext_data.ExtensionError as e:
        _raise(e)
    await _audit(
        auth,
        "key.rotate",
        ext_id,
        {"key_id": out["id"], "prefix": out["prefix"], "scopes": out["scopes"]},
    )
    return {**out, "key": full}


@router.post("/{ext_id}/revoke")
async def revoke_extension(
    ext_id: str, auth: ChatAuthIdentity = Depends(require_admin_role)
) -> Dict[str, Any]:
    """Unpair: revoke all keys, disable the account, void open codes."""
    async with get_async_session_maker()() as session:
        ext = await _load_or_404(session, ext_id)
        account_id = ext.service_account_id
        revoked = await ext_data.revoke_extension(session, ext)
        user = await session.get(User, account_id) if account_id else None
        identifier = user.identifier if user is not None else None
        await session.commit()
        out = await _view(session, ext)
    if identifier:
        svc.invalidate_ltm_cache(identifier)
    await _audit(auth, "revoke", ext_id, {"keys_revoked": revoked})
    return out


@router.delete("/{ext_id}")
async def delete_extension(
    ext_id: str, auth: ChatAuthIdentity = Depends(require_admin_role)
) -> Dict[str, Any]:
    """Remove the registration and its service account (keys included)."""
    from src.api.admin import delete_user  # lazy: admin.py includes this router

    async with get_async_session_maker()() as session:
        ext = await _load_or_404(session, ext_id)
        slug, account_id = ext.slug, ext.service_account_id
        await ext_data.revoke_extension(session, ext)
        await session.commit()
    if account_id:
        # Forward the caller so the escalation checks (not self / not super-admin) apply.
        await delete_user(account_id, auth)
    async with get_async_session_maker()() as session:
        ext = await session.get(Extension, ext_id)
        if ext is not None:
            await session.delete(ext)
            await session.commit()
    await _audit(
        auth,
        "delete",
        ext_id,
        {"slug": slug, "service_account_deleted": bool(account_id)},
    )
    return {"deleted": True}
