"""Restore from restic snapshots or legacy ``aion_backup_*.tar.gz`` archives."""

from __future__ import annotations

import json
import logging
import os
import shutil
import socket
import sqlite3
import tarfile
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import inventory, restic
from .config import BackupConfig, backups_dir, data_dir, repo_root
from .engine import create_legacy_archive

logger = logging.getLogger("aion.backup.restore")


class RestoreError(RuntimeError):
    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(detail or code)
        self.code = code
        self.detail = detail


def backend_listening(port: Optional[int] = None) -> bool:
    p = port or int(os.getenv("AION_API_PORT", "8001") or "8001")
    try:
        with socket.create_connection(("127.0.0.1", p), timeout=0.3):
            return True
    except OSError:
        return False


def _verify_sqlite_file(path: Path) -> None:
    try:
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=10)
        try:
            row = con.execute("PRAGMA quick_check").fetchone()
        finally:
            con.close()
    except sqlite3.Error as exc:
        raise RestoreError("sqlite_invalid", f"{path.name}: {exc}") from exc
    if not row or str(row[0]).lower() != "ok":
        raise RestoreError(
            "sqlite_invalid", f"{path.name}: {row[0] if row else 'unknown'}"
        )


def _safe_rel_path(name: str) -> Path:
    raw = name.replace("\\", "/").lstrip("/")
    parts = [p for p in raw.split("/") if p not in ("", ".")]
    if not parts or any(p == ".." for p in parts):
        raise RestoreError("unsafe_path", name)
    return Path(*parts)


def _safe_destination(root: Path, logical: str) -> Path:
    p = Path(logical)
    if p.is_absolute():
        return p
    dest = (root / p).resolve()
    root_resolved = root.resolve()
    try:
        dest.relative_to(root_resolved)
    except ValueError as exc:
        raise RestoreError("unsafe_path", logical) from exc
    return dest


def _remove_wal_sidecars(db_dest: Path) -> None:
    for suffix in ("-wal", "-shm", "-journal"):
        try:
            Path(str(db_dest) + suffix).unlink(missing_ok=True)
        except OSError:
            pass


def _sibling_temp(dest: Path, tag: str) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    return dest.parent / f".{dest.name}.restore-{tag}"


def _is_mountpoint(path: Path) -> bool:
    try:
        return os.path.ismount(path)
    except OSError:
        return False


def _sync_dir(src: Path, dest: Path) -> None:
    """Mirror ``src`` into an existing directory (bind mount: cannot be renamed)."""
    dest.mkdir(parents=True, exist_ok=True)
    for child in list(dest.iterdir()):
        if child.is_dir() and not child.is_symlink():
            shutil.rmtree(child, ignore_errors=True)
        else:
            try:
                child.unlink()
            except OSError:
                pass
    shutil.copytree(src, dest, symlinks=False, dirs_exist_ok=True)


def _install_file(src: Path, dest: Path, tag: str, mode: Optional[int] = None) -> None:
    tmp = _sibling_temp(dest, tag)
    if tmp.exists():
        if tmp.is_dir():
            shutil.rmtree(tmp, ignore_errors=True)
        else:
            tmp.unlink(missing_ok=True)
    shutil.copy2(src, tmp)
    if mode is not None:
        try:
            os.chmod(tmp, mode & 0o777)
        except OSError:
            pass
    try:
        os.replace(tmp, dest)
    except OSError:
        # Bind-mounted files (e.g. .env mounted into a container) cannot be
        # replaced atomically: write in place as a fallback.
        if _is_mountpoint(dest) or dest.exists():
            shutil.copy2(src, dest)
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
        else:
            raise


def _install_dir(src: Path, dest: Path, tag: str) -> None:
    if dest.exists() and _is_mountpoint(dest):
        _sync_dir(src, dest)
        return
    tmp = _sibling_temp(dest, tag + "-new")
    old = _sibling_temp(dest, tag + "-old")
    if tmp.exists():
        shutil.rmtree(tmp, ignore_errors=True)
    if old.exists():
        shutil.rmtree(old, ignore_errors=True)
    shutil.copytree(src, tmp, symlinks=False)
    try:
        if dest.exists():
            os.replace(dest, old)
        try:
            os.replace(tmp, dest)
        except OSError:
            if old.exists() and not dest.exists():
                os.replace(old, dest)
            raise
    except OSError:
        # Cross-device or bind-mounted destination: sync in place instead.
        shutil.rmtree(tmp, ignore_errors=True)
        if old.exists() and not dest.exists():
            os.replace(old, dest)
        _sync_dir(src, dest)
        return
    finally:
        if old.exists():
            shutil.rmtree(old, ignore_errors=True)


def _apply_entries(
    entries: List[Dict[str, Any]],
    source_root: Path,
    root: Path,
    *,
    dry_run: bool,
) -> Dict[str, Any]:
    tag = time.strftime("%Y%m%d_%H%M%S")
    summary: Dict[str, Any] = {"files": 0, "dirs": 0, "sqlite": 0, "entries": []}
    for entry in entries:
        kind = str(entry.get("kind") or "file")
        logical = str(entry.get("logical") or "")
        snapshot_path = str(entry.get("snapshot") or "")
        if not logical or not snapshot_path:
            raise RestoreError("invalid_manifest_entry", json.dumps(entry))
        src = source_root / _safe_rel_path(snapshot_path)
        dest = _safe_destination(root, logical)
        summary["entries"].append(
            {"logical": logical, "kind": kind, "source": snapshot_path}
        )
        if dry_run:
            continue
        if not src.exists():
            raise RestoreError("missing_component", snapshot_path)
        if kind == "sqlite":
            if not src.is_file():
                raise RestoreError("missing_component", snapshot_path)
            _verify_sqlite_file(src)
            dest.parent.mkdir(parents=True, exist_ok=True)
            _install_file(src, dest, tag)
            _remove_wal_sidecars(dest)
            summary["sqlite"] += 1
            continue
        if kind == "dir":
            if not src.is_dir():
                raise RestoreError("missing_component", snapshot_path)
            dest.parent.mkdir(parents=True, exist_ok=True)
            _install_dir(src, dest, tag)
            summary["dirs"] += 1
            continue
        if not src.is_file():
            raise RestoreError("missing_component", snapshot_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        _install_file(src, dest, tag)
        summary["files"] += 1
    return summary


def _pre_restore_snapshot(root: Path, *, enabled: bool) -> Optional[str]:
    if not enabled:
        return None
    cfg = BackupConfig.from_env()
    try:
        arc = create_legacy_archive(backups_dir(), cfg=cfg, root=root, data=data_dir())
        return str(arc)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Pre-restore safety snapshot failed: %s", exc)
        return None


def restore_legacy_archive(
    archive: Path,
    *,
    dry_run: bool = False,
    force: bool = False,
    root: Optional[Path] = None,
    safety_snapshot: bool = True,
) -> Dict[str, Any]:
    archive = Path(archive).expanduser().resolve()
    if not archive.is_file():
        raise RestoreError("archive_not_found", str(archive))
    if not dry_run and not force and backend_listening():
        raise RestoreError("backend_running", "stop AION or pass --force")
    root = (root or repo_root()).resolve()

    with tarfile.open(archive, "r:gz") as tf:
        members = tf.getmembers()
        for m in members:
            if not (m.isfile() or m.isdir()):
                raise RestoreError("unsupported_member", f"{m.name} (type {m.type})")
            if m.name.startswith("/") or m.name.startswith("\\"):
                raise RestoreError("unsafe_path", m.name)
            _safe_rel_path(m.name)

        if dry_run:
            return {
                "archive": str(archive),
                "dry_run": True,
                "members": [m.name for m in members],
            }

        safety = _pre_restore_snapshot(root, enabled=safety_snapshot)
        tmp_root = Path(tempfile.mkdtemp(prefix=".restore-", dir=str(backups_dir())))
        try:
            tf.extractall(tmp_root, members=members, filter="data")
            summary: Dict[str, Any] = {
                "archive": str(archive),
                "safety_snapshot": safety,
            }
            files = dirs = sqlite_n = 0
            tag = time.strftime("%Y%m%d_%H%M%S")
            for m in sorted(members, key=lambda x: (not x.isdir(), x.name)):
                rel = _safe_rel_path(m.name)
                if rel.as_posix() == inventory.MANIFEST_NAME:
                    continue
                src = tmp_root / rel
                if not src.exists():
                    continue
                dest = _safe_destination(root, rel.as_posix())
                if m.isdir():
                    dest.mkdir(parents=True, exist_ok=True)
                    dirs += 1
                    continue
                is_sqlite = rel.suffix.lower() in (".db", ".sqlite", ".sqlite3")
                if is_sqlite:
                    _verify_sqlite_file(src)
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    _install_file(src, dest, tag, m.mode)
                    _remove_wal_sidecars(dest)
                    sqlite_n += 1
                else:
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    _install_file(src, dest, tag, m.mode)
                    files += 1
            summary.update({"files": files, "dirs": dirs, "sqlite": sqlite_n})
            return summary
        finally:
            shutil.rmtree(tmp_root, ignore_errors=True)


def restore_restic_snapshot(
    snapshot: str = "latest",
    *,
    dry_run: bool = False,
    force: bool = False,
    root: Optional[Path] = None,
    cfg: Optional[BackupConfig] = None,
    safety_snapshot: bool = True,
) -> Dict[str, Any]:
    cfg = cfg or BackupConfig.from_env()
    if not cfg.configured:
        raise RestoreError("backup_not_configured", ", ".join(cfg.missing_fields))
    if not dry_run and not force and backend_listening():
        raise RestoreError("backend_running", "stop AION or pass --force")
    root = (root or repo_root()).resolve()
    restic.ensure_repo(cfg)

    manifest_path = restic.find_manifest_path(cfg, snapshot)
    if not manifest_path:
        raise RestoreError("manifest_not_found", snapshot)
    raw = restic.dump_file(cfg, snapshot, manifest_path)
    try:
        manifest = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise RestoreError("invalid_manifest", str(exc)) from exc
    entries = manifest.get("entries") or []
    if not isinstance(entries, list) or not entries:
        raise RestoreError("invalid_manifest", "no entries")

    if dry_run:
        return {
            "snapshot": snapshot,
            "dry_run": True,
            "created_at": manifest.get("created_at"),
            "entries": [
                {"logical": e.get("logical"), "kind": e.get("kind")} for e in entries
            ],
        }

    safety = _pre_restore_snapshot(root, enabled=safety_snapshot)
    tmp_restore = Path(
        tempfile.mkdtemp(prefix=".restic-restore-", dir=str(backups_dir()))
    )
    try:
        restic.restore_snapshot(cfg, snapshot, tmp_restore)
        summary = _apply_entries(entries, tmp_restore, root, dry_run=False)
        summary.update(
            {
                "snapshot": snapshot,
                "created_at": manifest.get("created_at"),
                "safety_snapshot": safety,
            }
        )
        return summary
    finally:
        shutil.rmtree(tmp_restore, ignore_errors=True)
