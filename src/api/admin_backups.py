"""Admin API: automated backups (``/admin/backups``).

Backups are disabled by default: a super-admin enables them here. The
repository is a restic repository (local directory under ``data/_backups`` or
an S3-compatible bucket), encrypted with ``AION_BACKUP_REPO_PASSWORD``.
Docs: ``docs/deployment/backup.md``.
"""

from __future__ import annotations

import asyncio
import logging
import os
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from src.api.auth_login import ChatAuthIdentity, require_admin_role
from src.backup import engine, restic, scheduler
from src.backup.config import (
    BackupConfig,
    data_dir,
    env_updates_from_payload,
    repo_root,
    validate_config,
)
from src.data.audit import record_admin_action
from src.runtime.env_sync import (
    load_base_env,
    load_merged_env,
    reload_env_into_process,
    write_admin_overrides,
)

logger = logging.getLogger("aion.api.admin_backups")
router = APIRouter(prefix="/admin/backups", tags=["admin_backups"])


def _tenant_id() -> str:
    return (os.getenv("AION_DEFAULT_TENANT_ID") or "default").strip()


class BackupConfigBody(BaseModel):
    enabled: Optional[bool] = None
    schedule_cron: Optional[str] = Field(None, max_length=128)
    timezone: Optional[str] = Field(None, max_length=64)
    keep_daily: Optional[int] = None
    keep_weekly: Optional[int] = None
    keep_monthly: Optional[int] = None
    include_sessions: Optional[bool] = None
    destination: Optional[str] = Field(None, max_length=16)
    local_path: Optional[str] = Field(None, max_length=1024)
    s3_endpoint_url: Optional[str] = Field(None, max_length=1024)
    s3_bucket: Optional[str] = Field(None, max_length=256)
    s3_prefix: Optional[str] = Field(None, max_length=512)
    s3_region: Optional[str] = Field(None, max_length=64)
    s3_access_key_id: Optional[str] = Field(None, max_length=512)
    s3_secret_access_key: Optional[str] = Field(None, max_length=1024)
    clear_s3_secret_access_key: bool = False
    repo_password: Optional[str] = Field(None, max_length=1024)
    clear_repo_password: bool = False


def _current_env() -> Dict[str, str]:
    return load_merged_env(repo_root=repo_root(), data_dir=data_dir())


def _active_config() -> BackupConfig:
    return BackupConfig.from_mapping(_current_env())


async def _status_payload(cfg: Optional[BackupConfig] = None) -> Dict[str, Any]:
    cfg = cfg or _active_config()
    ok, version = await asyncio.to_thread(restic.available, cfg)
    return {
        "config": cfg.public_dict(),
        "restic": {"available": ok, "version": version},
        "status": engine.load_status(),
        "next_run": scheduler.get_next_run_iso() if cfg.enabled else None,
    }


def _destination_audit_fields(cfg: BackupConfig) -> Dict[str, Any]:
    return {
        "destination": cfg.destination,
        "repository": cfg.restic_repository(),
        "local_path": cfg.local_path,
        "s3_endpoint_url": cfg.s3_endpoint_url,
        "s3_bucket": cfg.s3_bucket,
        "s3_prefix": cfg.s3_prefix,
        "s3_region": cfg.s3_region,
        "schedule_cron": cfg.schedule_cron,
        "timezone": cfg.timezone,
        "include_sessions": cfg.include_sessions,
        "retention": {
            "daily": cfg.keep_daily,
            "weekly": cfg.keep_weekly,
            "monthly": cfg.keep_monthly,
        },
    }


@router.get("")
async def get_backups(
    auth: ChatAuthIdentity = Depends(require_admin_role),
) -> Dict[str, Any]:
    return await _status_payload()


@router.put("/config")
async def put_backup_config(
    body: BackupConfigBody,
    auth: ChatAuthIdentity = Depends(require_admin_role),
) -> Dict[str, Any]:
    existing = _current_env()
    current = BackupConfig.from_mapping(existing)
    payload = body.model_dump(exclude_unset=True)
    updates = env_updates_from_payload(payload, current)
    candidate = BackupConfig.from_mapping({**existing, **updates})
    error = validate_config(candidate)
    if error:
        raise HTTPException(400, detail={"code": error})

    # Rotate the restic repository key when the password changes on an
    # existing repository; otherwise the old snapshots become unreadable.
    if (
        candidate.repo_password
        and current.configured
        and current.repo_password
        and candidate.repo_password != current.repo_password
        and candidate.restic_repository() == current.restic_repository()
    ):
        try:
            exists = await asyncio.to_thread(restic.repo_exists, current)
        except restic.ResticError as exc:
            raise HTTPException(
                409, detail={"code": exc.code, "message": exc.detail}
            ) from exc
        if exists:
            try:
                await asyncio.to_thread(
                    restic.change_password, current, candidate.repo_password
                )
            except restic.ResticError as exc:
                raise HTTPException(
                    409, detail={"code": exc.code, "message": exc.detail}
                ) from exc

    merged = {**existing, **updates}
    base = load_base_env(repo_root=repo_root())
    for key, value in base.items():
        if key not in merged:
            merged[key] = value
    write_admin_overrides(merged, data_dir=data_dir(), repo_root=repo_root())
    reload_env_into_process()
    scheduler.reload_backup_schedule()

    changed_keys = {
        k: v for k, v in updates.items() if (existing.get(k) or "") != (v or "")
    }
    audit = _destination_audit_fields(candidate)
    audit["enabled"] = candidate.enabled
    audit["secret_fields_changed"] = sorted(
        k
        for k in changed_keys
        if k in ("AION_BACKUP_REPO_PASSWORD", "AION_BACKUP_S3_SECRET_ACCESS_KEY")
    )
    await record_admin_action(
        tenant_id=_tenant_id(),
        actor=auth.identifier,
        operation="backup.settings.update",
        resource_type="backup_config",
        resource_id=_tenant_id(),
        payload=audit,
    )
    logger.info("Backup configuration updated by %s", auth.identifier)
    return await _status_payload(candidate)


@router.post("/run", status_code=202)
async def run_backup_now(
    auth: ChatAuthIdentity = Depends(require_admin_role),
) -> Dict[str, Any]:
    cfg = _active_config()
    if not cfg.configured:
        raise HTTPException(
            409, detail={"code": "backup_not_configured", "missing": cfg.missing_fields}
        )
    if engine.backup_running():
        raise HTTPException(409, detail={"code": "backup_already_running"})

    async def _runner() -> None:
        try:
            await scheduler.run_backup_async(triggered_by=auth.identifier or "admin")
        except engine.BackupAlreadyRunning:
            logger.info("Manual backup skipped: another backup is running")
        except engine.BackupError as exc:
            logger.warning("Manual backup failed: %s %s", exc.code, exc.detail)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Manual backup failed unexpectedly: %s", exc)

    asyncio.create_task(_runner(), name="aion-backup-manual")
    audit = _destination_audit_fields(cfg)
    audit["triggered_by"] = auth.identifier
    await record_admin_action(
        tenant_id=_tenant_id(),
        actor=auth.identifier,
        operation="backup.run",
        resource_type="backup",
        resource_id=_tenant_id(),
        payload=audit,
    )
    logger.info("Manual backup requested by %s", auth.identifier)
    return {"accepted": True, "status": engine.load_status()}


@router.get("/snapshots")
async def list_backup_snapshots(
    auth: ChatAuthIdentity = Depends(require_admin_role),
) -> Dict[str, Any]:
    cfg = _active_config()
    if not cfg.configured:
        return {"snapshots": [], "configured": False, "next_run": None}
    try:
        rows = await asyncio.to_thread(restic.list_snapshots, cfg, allow_missing=True)
    except restic.ResticError as exc:
        raise HTTPException(
            502, detail={"code": exc.code, "message": exc.detail}
        ) from exc
    return {
        "snapshots": rows,
        "configured": True,
        "next_run": scheduler.get_next_run_iso() if cfg.enabled else None,
    }
