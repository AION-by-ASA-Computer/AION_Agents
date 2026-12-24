"""Thin wrapper around the ``restic`` CLI (repository snapshots, retention)."""

from __future__ import annotations

import json
import logging
import os
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from .config import BackupConfig

logger = logging.getLogger("aion.backup.restic")

SNAPSHOT_TAG = "aion-backup"
DEFAULT_OPERATION_TIMEOUT_SEC = 6 * 3600


def operation_timeout() -> float:
    raw = (os.getenv("AION_BACKUP_TIMEOUT_SEC") or "").strip()
    if raw:
        try:
            value = float(raw)
            if value > 0:
                return value
        except ValueError:
            pass
    return float(DEFAULT_OPERATION_TIMEOUT_SEC)


def check_after_enabled() -> bool:
    return (os.getenv("AION_BACKUP_CHECK_AFTER") or "1").strip().lower() not in (
        "0",
        "false",
        "no",
        "off",
    )


class ResticError(RuntimeError):
    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(detail or code)
        self.code = code
        self.detail = detail


def _run(
    cfg: BackupConfig,
    args: Sequence[str],
    *,
    cwd: Optional[Path] = None,
    timeout: Optional[float] = None,
) -> subprocess.CompletedProcess:
    cmd = [cfg.restic_bin, *args]
    try:
        return subprocess.run(
            cmd,
            cwd=str(cwd) if cwd else None,
            env=cfg.restic_env(),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except FileNotFoundError as exc:
        raise ResticError("restic_not_installed", str(cfg.restic_bin)) from exc
    except subprocess.TimeoutExpired as exc:
        raise ResticError("restic_timeout", str(exc)) from exc
    except OSError as exc:
        raise ResticError("restic_exec_failed", str(exc)) from exc


def _tail(text: str, limit: int = 600) -> str:
    text = (text or "").strip()
    return text[-limit:] if len(text) > limit else text


def available(cfg: Optional[BackupConfig] = None) -> tuple[bool, Optional[str]]:
    cfg = cfg or BackupConfig.from_env()
    try:
        cp = subprocess.run(
            [cfg.restic_bin, "version"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (FileNotFoundError, OSError, subprocess.TimeoutExpired):
        return False, None
    if cp.returncode != 0:
        return False, None
    first = (cp.stdout or "").splitlines()[0].strip() if cp.stdout else ""
    return True, first or None


def repo_exists(cfg: BackupConfig) -> bool:
    cp = _run(cfg, ["cat", "config"], timeout=30)
    if cp.returncode == 0:
        return True
    err = (cp.stderr or "").lower()
    if cp.returncode == 10 or "does not exist" in err or "not found" in err:
        return False
    # Wrong password / permissions / network errors should surface to the caller.
    raise ResticError("restic_repo_error", _tail(cp.stderr or cp.stdout))


def ensure_repo(cfg: BackupConfig) -> None:
    if repo_exists(cfg):
        return
    if cfg.destination == "local":
        cfg.local_repo_path().mkdir(parents=True, exist_ok=True)
    cp = _run(cfg, ["init"], timeout=120)
    if cp.returncode != 0:
        err = (cp.stderr or cp.stdout or "").lower()
        if "already" in err or "exists" in err:
            return
        raise ResticError("restic_init_failed", _tail(cp.stderr or cp.stdout))


def unlock(cfg: BackupConfig) -> None:
    """Remove stale restic repository locks left by interrupted runs."""
    cp = _run(cfg, ["unlock"], timeout=60)
    if cp.returncode != 0:
        raise ResticError("restic_unlock_failed", _tail(cp.stderr or cp.stdout))


def check(
    cfg: BackupConfig, *, read_data_subset: Optional[str] = None
) -> Dict[str, Any]:
    args = ["check"]
    if read_data_subset:
        args.extend(["--read-data-subset", read_data_subset])
    cp = _run(cfg, args, timeout=operation_timeout())
    if cp.returncode != 0:
        raise ResticError("restic_check_failed", _tail(cp.stderr or cp.stdout))
    return {"ok": True, "output": _tail(cp.stdout, 2000)}


def change_password(cfg: BackupConfig, new_password: str) -> bool:
    """Rotate the repository key without recreating the repository.

    Returns False when the repository does not exist yet (nothing to rotate).
    """
    if not new_password:
        raise ResticError("weak_password", "empty password")
    if not repo_exists(cfg):
        return False
    fd, path_text = tempfile.mkstemp(prefix="aion-restic-pass-", suffix=".txt")
    path = Path(path_text)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(new_password + "\n")
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
        cp = _run(
            cfg,
            ["key", "passwd", "--new-password-file", str(path), "--quiet"],
            timeout=60,
        )
        if cp.returncode == 0:
            return True
        err = (cp.stderr or cp.stdout or "").lower()
        if "unknown flag" in err or "flag provided but not defined" in err:
            # Older restic without --new-password-file reads the new password
            # twice from stdin.
            try:
                cp2 = subprocess.run(
                    [cfg.restic_bin, "key", "passwd", "--quiet"],
                    env=cfg.restic_env(),
                    input=new_password + "\n" + new_password + "\n",
                    capture_output=True,
                    text=True,
                    timeout=60,
                    check=False,
                )
            except (OSError, subprocess.TimeoutExpired) as exc:
                raise ResticError("restic_password_change_failed", str(exc)) from exc
            if cp2.returncode == 0:
                return True
            raise ResticError(
                "restic_password_change_failed", _tail(cp2.stderr or cp2.stdout)
            )
        raise ResticError(
            "restic_password_change_failed", _tail(cp.stderr or cp.stdout)
        )
    finally:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass


def backup_snapshot(
    cfg: BackupConfig,
    paths: Sequence[str],
    *,
    excludes: Sequence[str] = (),
    cwd: Optional[Path] = None,
) -> Dict[str, Any]:
    args: List[str] = ["backup", "--json", "--tag", SNAPSHOT_TAG, "--host", "aion"]
    for pattern in excludes:
        args.extend(["--exclude", pattern])
    args.extend(paths)
    cp = _run(cfg, args, cwd=cwd, timeout=operation_timeout())
    # restic exit code 3: snapshot was created, but some source files could
    # not be read. Report it as a successful snapshot with a warning.
    if cp.returncode not in (0, 3):
        raise ResticError("restic_backup_failed", _tail(cp.stderr or cp.stdout))

    summary: Dict[str, Any] = {}
    for line in (cp.stdout or "").splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if event.get("message_type") == "summary":
            summary = event
    snapshot_id = summary.get("snapshot_id")
    if not snapshot_id:
        raise ResticError("restic_backup_no_snapshot", _tail(cp.stderr or cp.stdout))
    warning = None
    if cp.returncode == 3:
        warning = _tail(cp.stderr or cp.stdout) or "some files could not be read"
        logger.warning("restic backup partial warning: %s", warning)
    return {
        "snapshot_id": snapshot_id,
        "data_added": summary.get("data_added"),
        "total_files": summary.get("total_files_processed"),
        "total_bytes": summary.get("total_bytes_processed"),
        "exit_code": cp.returncode,
        "warning": warning,
    }


def list_snapshots(
    cfg: BackupConfig, *, allow_missing: bool = True
) -> List[Dict[str, Any]]:
    try:
        if allow_missing and not repo_exists(cfg):
            return []
    except ResticError:
        if allow_missing:
            return []
        raise
    cp = _run(cfg, ["snapshots", "--json", "--tag", SNAPSHOT_TAG], timeout=120)
    if cp.returncode != 0:
        if allow_missing:
            return []
        raise ResticError("restic_snapshots_failed", _tail(cp.stderr or cp.stdout))
    try:
        rows = json.loads(cp.stdout or "[]")
    except ValueError:
        return []
    if not isinstance(rows, list):
        return []
    out: List[Dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        out.append(
            {
                "id": row.get("id"),
                "short_id": row.get("short_id") or (row.get("id") or "")[:8],
                "time": row.get("time"),
                "hostname": row.get("hostname"),
                "username": row.get("username"),
                "tags": row.get("tags") or [],
                "paths": row.get("paths") or [],
            }
        )
    out.sort(key=lambda r: r.get("time") or "", reverse=True)
    return out


def forget_prune(cfg: BackupConfig) -> Dict[str, Any]:
    args = [
        "forget",
        "--json",
        "--prune",
        "--tag",
        SNAPSHOT_TAG,
        # Snapshots are grouped by host and tag, not by paths: changing which
        # directories are included must not leave old snapshots unpruned.
        "--group-by",
        "host,tags",
        "--keep-daily",
        str(cfg.keep_daily),
        "--keep-weekly",
        str(cfg.keep_weekly),
        "--keep-monthly",
        str(cfg.keep_monthly),
    ]
    cp = _run(cfg, args, timeout=operation_timeout())
    if cp.returncode != 0:
        raise ResticError("restic_forget_failed", _tail(cp.stderr or cp.stdout))
    try:
        return {"output": json.loads(cp.stdout or "[]")}
    except ValueError:
        return {"output": []}


def restore_snapshot(
    cfg: BackupConfig, snapshot: str, target: Path, *, timeout: Optional[float] = None
) -> None:
    target.mkdir(parents=True, exist_ok=True)
    cp = _run(
        cfg,
        ["restore", snapshot, "--target", str(target)],
        timeout=timeout or operation_timeout(),
    )
    if cp.returncode != 0:
        raise ResticError("restic_restore_failed", _tail(cp.stderr or cp.stdout))


def dump_file(cfg: BackupConfig, snapshot: str, snapshot_path: str) -> bytes:
    cp = subprocess.run(
        [cfg.restic_bin, "dump", snapshot, snapshot_path.lstrip("/")],
        env=cfg.restic_env(),
        capture_output=True,
        timeout=120,
        check=False,
    )
    if cp.returncode != 0:
        err = (cp.stderr or b"").decode("utf-8", "replace")
        raise ResticError("restic_dump_failed", _tail(err))
    return cp.stdout


def find_manifest_path(cfg: BackupConfig, snapshot: str) -> Optional[str]:
    cp = _run(cfg, ["ls", "--json", snapshot], timeout=120)
    if cp.returncode != 0:
        raise ResticError("restic_ls_failed", _tail(cp.stderr or cp.stdout))
    for line in (cp.stdout or "").splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            node = json.loads(line)
        except ValueError:
            continue
        path = str(node.get("path") or "")
        if node.get("type") == "file" and path.endswith("/aion-backup-manifest.json"):
            return path.lstrip("/")
    return None


def parse_snapshot_time(value: str) -> Optional[datetime]:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(
            timezone.utc
        )
    except ValueError:
        return None


def restic_available_hint(cfg: Optional[BackupConfig] = None) -> str:
    cfg = cfg or BackupConfig.from_env()
    return f"restic binary: {cfg.restic_bin} (installed: {os.path.basename(cfg.restic_bin)})"
