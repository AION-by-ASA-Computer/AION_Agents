"""Admin endpoints to register third-party apps (``/admin/apps``, issue #197).

Included by ``src/api/admin.py`` so every route inherits ``require_admin_role``.
An admin can register an app (its credential is returned **once**), edit what it
may do, rotate the credential, disable it (reversible) or revoke it (permanent).
Every mutation is written to ``audit_log`` without secrets.
See ``docs/security/app-identity.md``.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select

from src.api.auth_login import ChatAuthIdentity, require_admin_role
from src.auth import app_identity as ai
from src.data.audit import record_admin_action
from src.data.engine import get_async_session_maker
from src.data.ids import new_uuid7_str
from src.data.models import AppIdentityApp

router = APIRouter(prefix="/apps", tags=["admin-apps"])


def _tenant() -> str:
    return (os.getenv("AION_DEFAULT_TENANT_ID") or "default").strip() or "default"


def _iso(dt: Optional[datetime]) -> Optional[str]:
    return dt.isoformat() if dt else None


def _scopes(values: List[str]) -> List[str]:
    """Validate requested scopes against the supported set (400 otherwise)."""
    bad = [s for s in values if s not in ai.APP_SCOPES]
    if bad:
        raise HTTPException(
            400,
            detail={
                "code": "scope_invalid",
                "unknown": bad,
                "allowed": list(ai.APP_SCOPES),
            },
        )
    return sorted(set(values))


def _view(a: AppIdentityApp) -> Dict[str, Any]:
    """Admin view of an app: never includes the credential or its hash."""
    return {
        "id": a.id,
        "slug": a.slug,
        "name": a.name,
        "description": a.description,
        "token_prefix": a.token_prefix,
        "allowed_scopes": ai.json_list(a.allowed_scopes_json),
        "allowed_profiles": ai.json_list(a.allowed_profiles_json),
        "allowed_groups": ai.json_list(a.allowed_groups_json),
        "status": "revoked"
        if a.revoked_at
        else "disabled"
        if a.disabled_at
        else "active",
        "created_by": a.created_by,
        "created_at": _iso(a.created_at),
        "rotated_at": _iso(a.rotated_at),
        "last_used_at": _iso(a.last_used_at),
        "disabled_at": _iso(a.disabled_at),
        "revoked_at": _iso(a.revoked_at),
    }


class AppCreate(BaseModel):
    """Body of ``POST /admin/apps``."""

    slug: str = Field(..., min_length=1, max_length=64)
    name: str = Field(..., min_length=1, max_length=256)
    description: Optional[str] = Field(None, max_length=1000)
    allowed_scopes: List[str] = Field(default_factory=list)
    # Profile slugs the app may reach, or ["*"] for any profile of the user.
    allowed_profiles: List[str] = Field(default_factory=list)
    allowed_groups: List[str] = Field(default_factory=list)


class AppUpdate(BaseModel):
    """Body of ``PATCH /admin/apps/{id}``; omitted fields are unchanged."""

    name: Optional[str] = Field(None, min_length=1, max_length=256)
    description: Optional[str] = Field(None, max_length=1000)
    allowed_scopes: Optional[List[str]] = None
    allowed_profiles: Optional[List[str]] = None
    allowed_groups: Optional[List[str]] = None
    disabled: Optional[bool] = None


async def _load(session, app_id: str) -> AppIdentityApp:
    row = await session.get(AppIdentityApp, app_id)
    if row is None or row.tenant_id != _tenant():
        raise HTTPException(404, detail={"code": "app_not_found"})
    return row


@router.get("")
async def list_apps() -> Dict[str, Any]:
    async with get_async_session_maker()() as session:
        rows = (
            (
                await session.execute(
                    select(AppIdentityApp)
                    .where(AppIdentityApp.tenant_id == _tenant())
                    .order_by(AppIdentityApp.created_at.desc())
                )
            )
            .scalars()
            .all()
        )
    return {"apps": [_view(r) for r in rows]}


@router.post("", status_code=201)
async def create_app(
    body: AppCreate, admin: ChatAuthIdentity = Depends(require_admin_role)
) -> Dict[str, Any]:
    """Register an app; the response carries the credential, shown only once."""
    slug = body.slug.strip().lower()
    if not ai.valid_slug(slug):
        raise HTTPException(400, detail={"code": "slug_invalid"})
    scopes = _scopes(body.allowed_scopes)
    token, prefix = ai.generate_app_token()
    async with get_async_session_maker()() as session:
        exists = (
            await session.execute(
                select(AppIdentityApp.id).where(
                    AppIdentityApp.tenant_id == _tenant(), AppIdentityApp.slug == slug
                )
            )
        ).first()
        if exists:
            raise HTTPException(409, detail={"code": "app_slug_taken"})
        row = AppIdentityApp(
            id=new_uuid7_str(),
            tenant_id=_tenant(),
            slug=slug,
            name=body.name.strip(),
            description=body.description,
            token_prefix=prefix,
            token_hash=ai.hash_app_token(token),
            allowed_scopes_json=json.dumps(scopes),
            allowed_profiles_json=json.dumps(sorted(set(body.allowed_profiles))),
            allowed_groups_json=json.dumps(sorted(set(body.allowed_groups))),
            created_by=admin.identifier,
            created_at=datetime.now(timezone.utc),
        )
        session.add(row)
        await session.commit()
        view = _view(row)
    await record_admin_action(
        tenant_id=_tenant(),
        actor=admin.identifier,
        operation="app_identity.create",
        resource_type="app",
        resource_id=view["id"],
        payload={"slug": slug, "scopes": scopes},
    )
    return {**view, "token": token}


@router.get("/{app_id}")
async def get_app(app_id: str) -> Dict[str, Any]:
    async with get_async_session_maker()() as session:
        return _view(await _load(session, app_id))


@router.patch("/{app_id}")
async def update_app(
    app_id: str, body: AppUpdate, admin: ChatAuthIdentity = Depends(require_admin_role)
) -> Dict[str, Any]:
    async with get_async_session_maker()() as session:
        row = await _load(session, app_id)
        if row.revoked_at is not None:
            raise HTTPException(409, detail={"code": "app_revoked"})
        if body.name is not None:
            row.name = body.name.strip()
        if body.description is not None:
            row.description = body.description
        if body.allowed_scopes is not None:
            row.allowed_scopes_json = json.dumps(_scopes(body.allowed_scopes))
        if body.allowed_profiles is not None:
            row.allowed_profiles_json = json.dumps(sorted(set(body.allowed_profiles)))
        if body.allowed_groups is not None:
            row.allowed_groups_json = json.dumps(sorted(set(body.allowed_groups)))
        if body.disabled is not None:
            row.disabled_at = datetime.now(timezone.utc) if body.disabled else None
        await session.commit()
        view = _view(row)
    await record_admin_action(
        tenant_id=_tenant(),
        actor=admin.identifier,
        operation="app_identity.update",
        resource_type="app",
        resource_id=app_id,
        payload=body.model_dump(exclude_none=True),
    )
    return view


@router.post("/{app_id}/rotate")
async def rotate_app(
    app_id: str, admin: ChatAuthIdentity = Depends(require_admin_role)
) -> Dict[str, Any]:
    """New credential; the old one and every assertion/OBO token die at once."""
    token, prefix = ai.generate_app_token()
    async with get_async_session_maker()() as session:
        row = await _load(session, app_id)
        if row.revoked_at is not None:
            raise HTTPException(409, detail={"code": "app_revoked"})
        row.token_hash = ai.hash_app_token(token)
        row.token_prefix = prefix
        row.token_version += 1
        row.rotated_at = datetime.now(timezone.utc)
        await session.commit()
        view = _view(row)
    await record_admin_action(
        tenant_id=_tenant(),
        actor=admin.identifier,
        operation="app_identity.rotate",
        resource_type="app",
        resource_id=app_id,
    )
    return {**view, "token": token}


@router.post("/{app_id}/revoke")
async def revoke_app(
    app_id: str, admin: ChatAuthIdentity = Depends(require_admin_role)
) -> Dict[str, Any]:
    """Permanent revocation: credential and all issued tokens stop working."""
    async with get_async_session_maker()() as session:
        row = await _load(session, app_id)
        if row.revoked_at is None:
            row.revoked_at = datetime.now(timezone.utc)
            row.token_version += 1
            await session.commit()
        view = _view(row)
    await record_admin_action(
        tenant_id=_tenant(),
        actor=admin.identifier,
        operation="app_identity.revoke",
        resource_type="app",
        resource_id=app_id,
    )
    return view
