"""Backup orchestration: flock lock, status, restic backup and encrypted legacy archives."""

from __future__ import annotations

import dataclasses
import io
import json
import logging
import os
import re
import shutil
import tarfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

try:  # POSIX
    import fcntl
except ImportError:  # pragma: no cover - Windows
    fcntl = None  # type: ignore[assignment]

from . import archive_crypto, inventory, restic
from .config import (
    BackupConfig,
    backups_dir,
    data_dir,
    local_repo_path_allowed,
)

logger = logging.getLogger("aion.backup.engine")

STATUS_FILE = "status.json"
LOCK_FILE = ".lock"
HISTORY_LIMIT = 20
DEFAULT_ARCHIVE_KEEP = 5
_ARCHIVE_RE = re.compile(r"^aion_backup_\d{8}_\d{6}\.tar\.gz(?:\.enc)?$")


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


def _lock_fd(fd: int, *, blocking: bool) -> None:
    """Acquire an OS-level advisory lock on ``fd`` (flock on POSIX)."""
    if fcntl is not None:
        flags = fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB)
        fcntl.flock(fd, flags)
        return
    try:
        import msvcrt  # type: ignore[import-not-found]
    except ImportError as exc:  # pragma: no cover
        raise OSError("No file locking primitive available") from exc
    if os.fstat(fd).st_size == 0:
        os.write(fd, b" ")
    os.lseek(fd, 0, os.SEEK_SET)
    mode = msvcrt.LK_LOCK if blocking else msvcrt.LK_NBLCK
    msvcrt.locking(fd, mode, 1)  # type: ignore[attr-defined]


def _unlock_fd(fd: int) -> None:
    if fcntl is not None:
        fcntl.flock(fd, fcntl.LOCK_UN)
        return
    try:
        import msvcrt  # type: ignore[import-not-found]

        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    except Exception:  # pragma: no cover
        pass


class BackupLock:
    """Advisory OS lock under data/_backups (flock; released automatically on crash).

    Works across containers sharing the data volume and does not rely on PIDs,
    which can be reused after a container restart.
    """

    def __init__(self) -> None:
        self.path = lock_path()
        self.acquired = False
        self._fd: Optional[int] = None

    def acquire(self) -> None:
        _ensure_backup_dir()
        fd = os.open(self.path, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            try:
                os.chmod(self.path, 0o600)
            except OSError:
                pass
            _lock_fd(fd, blocking=False)
        except OSError as exc:
            os.close(fd)
            raise BackupAlreadyRunning(
                "backup lock is held by another process"
            ) from exc
        try:
            payload = json.dumps(
                {
                    "pid": os.getpid(),
                    "started_at": _utc_now(),
                    "token": os.urandom(8).hex(),
                }
            ).encode("utf-8")
            os.lseek(fd, 0, os.SEEK_SET)
            os.ftruncate(fd, 0)
            os.write(fd, payload)
        except OSError:
            pass
        self._fd = fd
        self.acquired = True

    def release(self) -> None:
        fd = self._fd
        self._fd = None
        self.acquired = False
        if fd is None:
            return
        try:
            _unlock_fd(fd)
        finally:
            try:
                os.close(fd)
            except OSError:
                pass

    def __enter__(self) -> "BackupLock":
        self.acquire()
        return self

    def __exit__(self, *exc: object) -> None:
        self.release()


def backup_running() -> bool:
    if not lock_path().exists():
        return False
    try:
        fd = os.open(lock_path(), os.O_RDWR)
    except OSError:
        return False
    try:
        try:
            _lock_fd(fd, blocking=False)
        except OSError:
            return True
        _unlock_fd(fd)
        return False
    finally:
        try:
            os.close(fd)
        except OSError:
            pass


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
    if status.get("interrupted"):
        current = status.get("current_run") or {}
        run = {
            "status": "error",
            "error": "backup_interrupted",
            "triggered_by": current.get("triggered_by"),
            "started_at": current.get("started_at"),
            "finished_at": _utc_now(),
        }
        _record_run(run, status)


def _check_plan_fatal(plan: inventory.BackupPlan) -> None:
    if "data_dir_missing" in plan.warnings:
        raise BackupError("data_dir_missing", str(plan.data_dir))
    if "primary_database_missing" in plan.warnings:
        raise BackupError(
            "primary_database_missing",
            "AION_DB_URL points to a missing SQLite database file",
        )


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
    if cfg.destination == "local" and not local_repo_path_allowed(cfg):
        raise BackupError("invalid_local_path", str(cfg.local_repo_path()))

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
        restic.unlock(cfg)
        plan = inventory.build_plan(cfg, root=root, data=data)
        _check_plan_fatal(plan)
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

        check_error: Optional[str] = None
        if restic.check_after_enabled():
            try:
                restic.check(cfg)
            except restic.ResticError as exc:
                check_error = exc.code
                logger.warning("Backup check failed: %s %s", exc.code, exc.detail)

        warnings = list(manifest.get("warnings") or [])
        if result.get("warning"):
            warnings.append("restic_partial_read")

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
            "warnings": warnings,
            "backup_exit_code": result.get("exit_code"),
            "backup_warning": result.get("warning"),
            "prune_error": prune_error,
            "prune_groups": retained,
            "check_error": check_error,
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


def _archive_keep() -> int:
    raw = os.getenv("AION_BACKUP_ARCHIVE_KEEP", str(DEFAULT_ARCHIVE_KEEP)).strip()
    try:
        return max(1, min(100, int(raw)))
    except ValueError:
        return DEFAULT_ARCHIVE_KEEP


def _prune_legacy_archives(out_dir: Path, keep: int) -> List[str]:
    candidates = (
        [p for p in out_dir.iterdir() if p.is_file() and _ARCHIVE_RE.match(p.name)]
        if out_dir.is_dir()
        else []
    )
    candidates.sort(key=lambda p: (p.stat().st_mtime, p.name), reverse=True)
    removed: List[str] = []
    for old in candidates[keep:]:
        try:
            old.unlink()
            removed.append(old.name)
        except OSError:
            continue
        m = re.match(r"^(aion_backup_\d{8}_\d{6})\.tar\.gz(?:\.enc)?$", old.name)
        if m:
            sidecar = out_dir / f"{m.group(1)}.manifest.json"
            try:
                sidecar.unlink(missing_ok=True)
            except OSError:
                pass
    return removed


def create_legacy_archive(
    output_dir: Optional[Path] = None,
    *,
    cfg: Optional[BackupConfig] = None,
    root: Optional[Path] = None,
    data: Optional[Path] = None,
    _lock_held: bool = False,
    _apply_retention: bool = True,
    _safety_mode: bool = False,
) -> Path:
    """Encrypted portable snapshot used by install/upgrade (``--output`` CLI).

    Produces ``aion_backup_<ts>.tar.gz.enc`` (AES-256-GCM, see
    ``archive_crypto``) plus a plaintext manifest sidecar, with automatic
    retention (``AION_BACKUP_ARCHIVE_KEEP``, default 5).
    """
    cfg = dataclasses.replace(cfg or BackupConfig.from_env(), include_sessions=True)
    out_dir = (output_dir or backups_dir()).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(out_dir, 0o700)
    except OSError:
        pass
    ts = time.strftime("%Y%m%d_%H%M%S")
    arc = out_dir / f"aion_backup_{ts}.tar.gz.enc"
    sidecar = out_dir / f"aion_backup_{ts}.manifest.json"
    tar_partial = out_dir / f".aion_backup_{ts}.tar.gz.partial"
    enc_partial = out_dir / f".aion_backup_{ts}.tar.gz.enc.partial"

    password = archive_crypto.resolve_archive_password(create=True)
    lock = BackupLock()
    if not _lock_held:
        lock.acquire()
    plan = inventory.build_plan(cfg, root=root, data=data)
    try:
        if not _safety_mode:
            _check_plan_fatal(plan)
        manifest = inventory.materialize_manifest(
            plan,
            cfg,
            triggered_by="restore_safety_snapshot"
            if _safety_mode
            else "legacy_archive",
            allow_raw_db_fallback=_safety_mode,
        )
        manifest["ts"] = ts
        manifest["components"] = [e["logical"] for e in manifest.get("entries", [])]
        manifest["encryption"] = "aes-256-gcm"

        db_by_logical = {db.logical: db for db in plan.databases}
        with tarfile.open(tar_partial, "w:gz") as tf:
            for entry in manifest["entries"]:
                logical = str(entry["logical"])
                arcname = logical.lstrip("/")
                kind = entry["kind"]
                if kind in ("sqlite", "sqlite_raw"):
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
            tf.addfile(info, io.BytesIO(manifest_bytes))

        archive_crypto.encrypt_file(tar_partial, enc_partial, password)
        try:
            os.chmod(enc_partial, 0o600)
        except OSError:
            pass
        os.replace(enc_partial, arc)
        sidecar.write_text(
            json.dumps(manifest, indent=2, sort_keys=True), encoding="utf-8"
        )
        try:
            os.chmod(sidecar, 0o600)
        except OSError:
            pass
        if _apply_retention:
            try:
                _prune_legacy_archives(out_dir, _archive_keep())
            except OSError:
                logger.warning(
                    "Could not apply legacy archive retention in %s", out_dir
                )
        return arc
    finally:
        for p in (tar_partial, enc_partial):
            try:
                p.unlink(missing_ok=True)
            except OSError:
                pass
        inventory.cleanup_staging(plan)
        if not _lock_held:
            lock.release()
