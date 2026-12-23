"""Backup orchestration: lock, status, restic backup and legacy tar export."""

from __future__ import annotations

import dataclasses
import json
import logging
import os
import shutil
import tarfile
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import inventory, restic
from .config import BackupConfig, backups_dir, data_dir

logger = logging.getLogger("aion.backup.engine")

STATUS_FILE = "status.json"
LOCK_FILE = ".lock"
HISTORY_LIMIT = 20


class BackupError(RuntimeError):
    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(detail or code)
        self.code = code
        self.detail = detail


class BackupNotConfigured(BackupError):
    def __init__(self, detail: str = "") -> None:
        super().__init__("backup_not_configured", detail)


class BackupAlreadyRunning(BackupError):
    def __init__(self, detail: str = "") -> None:
        super().__init__("backup_already_running", detail)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def status_path() -> Path:
    return backups_dir() / STATUS_FILE


def lock_path() -> Path:
    return backups_dir() / LOCK_FILE


def _ensure_backup_dir() -> Path:
    d = backups_dir()
    d.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(d, 0o700)
    except OSError:
        pass
    return d


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return True
    return True


class BackupLock:
    """Portable advisory lock file under data/_backups (survives process crash detection)."""

    def __init__(self, *, stale_after_sec: int = 24 * 3600) -> None:
        self.path = lock_path()
        self.stale_after_sec = stale_after_sec
        self.acquired = False
        self._payload: Dict[str, Any] = {}

    def _is_stale(self) -> bool:
        try:
            raw = self.path.read_text(encoding="utf-8")
            payload = json.loads(raw) if raw.strip() else {}
        except (OSError, ValueError):
            payload = {}
        try:
            age = time.time() - self.path.stat().st_mtime
        except OSError:
            return True
        pid = payload.get("pid")
        if isinstance(pid, int) and pid > 0 and not _pid_alive(pid):
            return True
        return age > self.stale_after_sec

    def acquire(self) -> None:
        _ensure_backup_dir()
        payload = {
            "pid": os.getpid(),
            "started_at": _utc_now(),
            "token": os.urandom(8).hex(),
        }
        for _ in range(2):
            try:
                fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            except FileExistsError:
                if self._is_stale():
                    try:
                        self.path.unlink()
                    except OSError:
                        pass
                    continue
                raise BackupAlreadyRunning("backup lock is held by another process")
            else:
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    json.dump(payload, fh)
                self.acquired = True
                self._payload = payload
                return
        raise BackupAlreadyRunning("backup lock is held by another process")

    def release(self) -> None:
        if not self.acquired:
            return
        try:
            raw = self.path.read_text(encoding="utf-8")
            payload = json.loads(raw) if raw.strip() else {}
            if payload.get("token") == self._payload.get("token"):
                self.path.unlink(missing_ok=True)
        except (OSError, ValueError):
            pass
        self.acquired = False

    def __enter__(self) -> "BackupLock":
        self.acquire()
        return self

    def __exit__(self, *exc: object) -> None:
        self.release()


def backup_running() -> bool:
    lock = BackupLock()
    if not lock.path.exists():
        return False
    if lock._is_stale():  # noqa: SLF001 - shared stale-lock probe
        return False
    return True


def load_status() -> Dict[str, Any]:
    path = status_path()
    default: Dict[str, Any] = {
        "state": "idle",
        "running": False,
        "last_run": None,
        "history": [],
        "updated_at": None,
    }
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default
    if not isinstance(data, dict):
        return default
    merged = {**default, **data}
    if merged.get("state") == "running" and not backup_running():
        merged["running"] = False
        merged["state"] = "idle"
        merged["interrupted"] = True
    return merged


def _write_status(status: Dict[str, Any]) -> None:
    _ensure_backup_dir()
    path = status_path()
    status["updated_at"] = _utc_now()
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(status, indent=2, sort_keys=True), encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)


def _record_run(
    run: Dict[str, Any], started_status: Optional[Dict[str, Any]] = None
) -> Dict[str, Any]:
    status = started_status or load_status()
    history: List[Dict[str, Any]] = list(status.get("history") or [])
    history.insert(0, run)
    status.update(
        {
            "state": "success" if run.get("status") == "success" else "error",
            "running": False,
            "last_run": run,
            "history": history[:HISTORY_LIMIT],
        }
    )
    status.pop("current_run", None)
    status.pop("interrupted", None)
    _write_status(status)
    return status


def reset_stale_running_status() -> None:
    """Called at scheduler start: a 'running' state with no lock is a crash."""
    status = load_status()
    if status.get("interrupted") or (
        status.get("state") == "running" and not backup_running()
    ):
        current = status.get("current_run") or {}
        run = {
            "status": "error",
            "error": "backup_interrupted",
            "triggered_by": current.get("triggered_by"),
            "started_at": current.get("started_at"),
            "finished_at": _utc_now(),
        }
        _record_run(run, status)


def run_backup(
    cfg: Optional[BackupConfig] = None,
    *,
    triggered_by: str = "manual",
    root: Optional[Path] = None,
    data: Optional[Path] = None,
) -> Dict[str, Any]:
    cfg = cfg or BackupConfig.from_env()
    if not cfg.configured:
        raise BackupNotConfigured(", ".join(cfg.missing_fields))

    lock = BackupLock()
    lock.acquire()
    started = time.monotonic()
    started_at = _utc_now()
    status = load_status()
    status.update(
        {
            "state": "running",
            "running": True,
            "current_run": {
                "triggered_by": triggered_by,
                "started_at": started_at,
            },
        }
    )
    _write_status(status)

    plan: Optional[inventory.BackupPlan] = None
    try:
        restic_ok, restic_version = restic.available(cfg)
        if not restic_ok:
            raise BackupError("restic_not_installed", "restic binary not found")
        already_init = restic.repo_exists(cfg)
        restic.ensure_repo(cfg)
        plan = inventory.build_plan(cfg, root=root, data=data)
        manifest = inventory.materialize_manifest(plan, cfg, triggered_by=triggered_by)
        result = restic.backup_snapshot(
            cfg,
            plan.restic_paths(),
            excludes=plan.excludes,
            cwd=plan.root,
        )

        prune_error: Optional[str] = None
        retained = None
        try:
            forget = restic.forget_prune(cfg)
            retained = (
                len(forget.get("output") or [])
                if isinstance(forget.get("output"), list)
                else None
            )
        except restic.ResticError as exc:
            prune_error = exc.code
            logger.warning("Backup retention/prune failed: %s %s", exc.code, exc.detail)

        finished_at = _utc_now()
        run = {
            "status": "success",
            "triggered_by": triggered_by,
            "started_at": started_at,
            "finished_at": finished_at,
            "duration_sec": round(time.monotonic() - started, 3),
            "snapshot_id": result.get("snapshot_id"),
            "data_added": result.get("data_added"),
            "total_files": result.get("total_files"),
            "total_bytes": result.get("total_bytes"),
            "restic_version": restic_version,
            "repo_initialized_now": not already_init,
            "components": [e["logical"] for e in manifest.get("entries", [])],
            "warnings": manifest.get("warnings", []),
            "prune_error": prune_error,
            "prune_groups": retained,
            "destination": cfg.destination,
            "retention": {
                "daily": cfg.keep_daily,
                "weekly": cfg.keep_weekly,
                "monthly": cfg.keep_monthly,
            },
        }
        _record_run(run)
        logger.info(
            "Backup completed snapshot=%s trigger=%s duration=%.1fs",
            run.get("snapshot_id"),
            triggered_by,
            run["duration_sec"],
        )
        return run
    except BackupError as exc:
        finished_at = _utc_now()
        run = {
            "status": "error",
            "triggered_by": triggered_by,
            "started_at": started_at,
            "finished_at": finished_at,
            "duration_sec": round(time.monotonic() - started, 3),
            "error": exc.code,
            "detail": exc.detail,
        }
        _record_run(run)
        raise
    except restic.ResticError as exc:
        finished_at = _utc_now()
        run = {
            "status": "error",
            "triggered_by": triggered_by,
            "started_at": started_at,
            "finished_at": finished_at,
            "duration_sec": round(time.monotonic() - started, 3),
            "error": exc.code,
            "detail": exc.detail,
        }
        _record_run(run)
        raise BackupError(exc.code, exc.detail) from exc
    except Exception as exc:  # noqa: BLE001 - record unexpected errors, keep status useful
        finished_at = _utc_now()
        run = {
            "status": "error",
            "triggered_by": triggered_by,
            "started_at": started_at,
            "finished_at": finished_at,
            "duration_sec": round(time.monotonic() - started, 3),
            "error": "backup_failed",
            "detail": str(exc)[:500],
        }
        _record_run(run)
        raise BackupError("backup_failed", str(exc)) from exc
    finally:
        if plan is not None:
            inventory.cleanup_staging(plan)
        lock.release()


def create_legacy_archive(
    output_dir: Optional[Path] = None,
    *,
    cfg: Optional[BackupConfig] = None,
    root: Optional[Path] = None,
    data: Optional[Path] = None,
) -> Path:
    """Portable tar.gz snapshot used by install/upgrade (``--output`` CLI).

    Keeps the historical ``aion_backup_<ts>.tar.gz`` contract for install.sh and
    upgrade_core.py. Uses the same consistent SQLite snapshot inventory.
    """
    cfg = dataclasses.replace(cfg or BackupConfig.from_env(), include_sessions=True)
    out_dir = (output_dir or backups_dir()).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(out_dir, 0o700)
    except OSError:
        pass
    ts = time.strftime("%Y%m%d_%H%M%S")
    arc = out_dir / f"aion_backup_{ts}.tar.gz"
    sidecar = out_dir / f"aion_backup_{ts}.manifest.json"
    partial = out_dir / f".aion_backup_{ts}.tar.gz.partial"

    lock = BackupLock()
    lock.acquire()
    plan = inventory.build_plan(cfg, root=root, data=data)
    try:
        manifest = inventory.materialize_manifest(
            plan, cfg, triggered_by="legacy_archive"
        )
        manifest["ts"] = ts
        manifest["components"] = [e["logical"] for e in manifest.get("entries", [])]

        db_by_logical = {db.logical: db for db in plan.databases}
        with tarfile.open(partial, "w:gz") as tf:
            for entry in manifest["entries"]:
                logical = str(entry["logical"])
                arcname = logical.lstrip("/")
                kind = entry["kind"]
                if kind == "sqlite":
                    db = db_by_logical.get(logical)
                    if db is None:
                        continue
                    staged = plan.staging_dir / "dbs" / db.staged_name
                    if staged.is_file():
                        tf.add(staged, arcname=arcname, recursive=False)
                    continue
                source = plan.root / arcname if logical == arcname else Path(logical)
                if not source.exists():
                    continue
                if kind == "file":
                    tf.add(source, arcname=arcname, recursive=False)
                else:

                    def _filter(
                        info: tarfile.TarInfo, _excludes: List[str] = plan.excludes
                    ) -> Optional[tarfile.TarInfo]:
                        if info.issym() or info.islnk():
                            return None
                        parts = [p for p in info.name.split("/") if p]
                        if inventory.iter_tar_excluded(parts, _excludes):
                            return None
                        return info

                    tf.add(source, arcname=arcname, recursive=True, filter=_filter)
            manifest_bytes = json.dumps(manifest, indent=2, sort_keys=True).encode(
                "utf-8"
            )
            info = tarfile.TarInfo(name=inventory.MANIFEST_NAME)
            info.size = len(manifest_bytes)
            info.mode = 0o600
            import io

            tf.addfile(info, io.BytesIO(manifest_bytes))
        os.chmod(partial, 0o600)
        os.replace(partial, arc)
        sidecar.write_text(
            json.dumps(manifest, indent=2, sort_keys=True), encoding="utf-8"
        )
        try:
            os.chmod(sidecar, 0o600)
        except OSError:
            pass
        return arc
    finally:
        try:
            partial.unlink(missing_ok=True)
        except OSError:
            pass
        inventory.cleanup_staging(plan)
        lock.release()
