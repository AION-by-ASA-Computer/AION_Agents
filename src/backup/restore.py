"""Restore from restic snapshots or legacy ``aion_backup_*.tar.gz[.enc]`` archives."""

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

from . import archive_crypto, inventory, restic
from .config import BackupConfig, backups_dir, data_dir, repo_root
from .plugin_parts import set_aside_moved_parts
from .engine import (
    BackupAlreadyRunning,
    BackupLock,
    create_legacy_archive,
)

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


def _safe_destination(root: Path, logical: str, *, prepare: bool = False) -> Path:
    """Lexically map a restore path under root without resolving disk symlinks.

    Symlinks found on the destination path are never followed: during a real
    restore (``prepare=True``) link components encountered in parent folders
    are removed so the file is written inside root. The final component is
    handled by the installers (which replace symlinks instead of writing
    through them).
    """
    p = Path(logical)
    if p.is_absolute():
        return p
    rel = _safe_rel_path(logical)
    base = root.resolve()
    cur = base
    for part in rel.parts[:-1]:
        nxt = cur / part
        if prepare:
            if nxt.is_symlink():
                try:
                    nxt.unlink()
                except OSError as exc:
                    raise RestoreError("unsafe_path", logical) from exc
            elif nxt.exists() and not nxt.is_dir():
                _remove_path(nxt)
            if not nxt.exists():
                nxt.mkdir()
            elif not nxt.is_dir():
                raise RestoreError("unsafe_path", logical)
        cur = nxt
    return cur / rel.parts[-1]


def _remove_path(path: Path) -> None:
    if path.is_symlink() or path.is_file():
        try:
            path.unlink()
        except OSError:
            pass
        return
    if path.is_dir():
        shutil.rmtree(path, ignore_errors=True)


def _remove_wal_sidecars(db_dest: Path) -> None:
    for suffix in ("-wal", "-shm", "-journal"):
        try:
            Path(str(db_dest) + suffix).unlink(missing_ok=True)
        except OSError:
            pass


def _sibling_temp(dest: Path, tag: str) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    return dest.parent / f".{dest.name}.restore-{tag}"


def _copy_file_safe(
    src: Path, dest: Path, tag: str, mode: Optional[int] = None
) -> None:
    """Copy a single file over ``dest`` without following symlinks at ``dest``."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.is_dir() and not dest.is_symlink():
        shutil.rmtree(dest, ignore_errors=True)
    tmp = _sibling_temp(dest, tag)
    if tmp.is_symlink() or tmp.is_file():
        tmp.unlink(missing_ok=True)
    elif tmp.exists():
        shutil.rmtree(tmp, ignore_errors=True)
    shutil.copy2(src, tmp)
    if mode is not None:
        try:
            os.chmod(tmp, mode & 0o777)
        except OSError:
            pass
    try:
        os.replace(tmp, dest)
    except OSError:
        # Bind-mounted files (e.g. .env inside a container) cannot be renamed
        # over. Never follow a destination symlink in the fallback.
        if dest.is_symlink():
            dest.unlink(missing_ok=True)
        shutil.copy2(src, dest)
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass


def _merge_tree(src: Path, dest: Path, tag: str) -> None:
    """Merge ``src`` into ``dest`` preserving symlinks (including broken ones).

    Existing files not present in the snapshot are kept, so restoring a
    partial backup (for example with sessions excluded) never deletes live
    session files. Symlinks in the source are recreated as symlinks, never
    dereferenced into copies of their targets.
    """
    if dest.is_symlink() or (dest.exists() and not dest.is_dir()):
        _remove_path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    for entry in src.iterdir():
        target = dest / entry.name
        if entry.is_symlink():
            if target.is_symlink() or target.exists():
                _remove_path(target)
            os.symlink(os.readlink(entry), target)
        elif entry.is_dir():
            if target.is_symlink() or (target.exists() and not target.is_dir()):
                _remove_path(target)
            _merge_tree(entry, target, tag)
        elif entry.is_file():
            _copy_file_safe(entry, target, tag)
        else:
            logger.warning("Skipping unsupported special file in restore: %s", entry)


def _install_file(src: Path, dest: Path, tag: str, mode: Optional[int] = None) -> None:
    _copy_file_safe(src, dest, tag, mode)


def _install_dir(src: Path, dest: Path, tag: str) -> None:
    _merge_tree(src, dest, tag)


def _decrypt_archive_to_temp(archive: Path) -> tuple[Path, bool]:
    """Return (tar_path, is_temp) decrypting .enc archives as needed."""
    try:
        if archive_crypto.is_encrypted_file(archive):
            password = archive_crypto.resolve_archive_password(create=False)
            backups_dir().mkdir(parents=True, exist_ok=True)
            fd, temp_name = tempfile.mkstemp(
                prefix=".restore-decrypted-", suffix=".tar.gz", dir=str(backups_dir())
            )
            os.close(fd)
            temp_path = Path(temp_name)
            try:
                archive_crypto.decrypt_file(archive, temp_path, password)
            except Exception:
                temp_path.unlink(missing_ok=True)
                raise
            return temp_path, True
    except archive_crypto.ArchiveCryptoError as exc:
        raise RestoreError(exc.code, exc.detail) from exc
    return archive, False


def _pre_restore_snapshot(
    root: Path, *, enabled: bool, lock_held: bool = False
) -> Optional[str]:
    if not enabled:
        return None
    cfg = BackupConfig.from_env()
    try:
        arc = create_legacy_archive(
            backups_dir(),
            cfg=cfg,
            root=root,
            data=data_dir(),
            _lock_held=lock_held,
            _apply_retention=False,
            _safety_mode=True,
        )
        return str(arc)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Pre-restore safety snapshot failed: %s", exc)
        raise RestoreError("safety_snapshot_failed", str(exc)) from exc


def _acquire_restore_lock() -> BackupLock:
    lock = BackupLock()
    try:
        lock.acquire()
    except BackupAlreadyRunning as exc:
        raise RestoreError("backup_running", "a backup is currently running") from exc
    return lock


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

    if not dry_run:
        lock = _acquire_restore_lock()
    else:
        lock = None

    decrypted_path: Optional[Path] = None
    try:
        try:
            tar_path, is_temp = _decrypt_archive_to_temp(archive)
        except RestoreError:
            raise
        if is_temp:
            decrypted_path = tar_path

        with tarfile.open(tar_path, "r:gz") as tf:
            members = tf.getmembers()
            for m in members:
                if not (m.isfile() or m.isdir()):
                    raise RestoreError(
                        "unsupported_member", f"{m.name} (type {m.type})"
                    )
                if m.name.startswith("/") or m.name.startswith("\\"):
                    raise RestoreError("unsafe_path", m.name)
                _safe_rel_path(m.name)

            if dry_run:
                return {
                    "archive": str(archive),
                    "dry_run": True,
                    "members": [m.name for m in members],
                }

            safety = _pre_restore_snapshot(
                root, enabled=safety_snapshot, lock_held=True
            )
            tmp_root = Path(
                tempfile.mkdtemp(prefix=".restore-", dir=str(backups_dir()))
            )
            try:
                tf.extractall(tmp_root, members=members, filter="data")
                summary: Dict[str, Any] = {
                    "archive": str(archive),
                    "safety_snapshot": safety,
                }
                summary["set_aside"] = set_aside_moved_parts(tmp_root / "config", root)
                files = dirs = sqlite_n = 0
                tag = time.strftime("%Y%m%d_%H%M%S")
                for m in sorted(members, key=lambda x: (not x.isdir(), x.name)):
                    rel = _safe_rel_path(m.name)
                    if rel.as_posix() == inventory.MANIFEST_NAME:
                        continue
                    src = tmp_root / rel
                    if not src.exists() and not src.is_symlink():
                        continue
                    dest = _safe_destination(root, rel.as_posix(), prepare=True)
                    if m.isdir():
                        if dest.is_symlink() or (dest.exists() and not dest.is_dir()):
                            _remove_path(dest)
                        dest.mkdir(parents=True, exist_ok=True)
                        dirs += 1
                        continue
                    is_sqlite = rel.suffix.lower() in (".db", ".sqlite", ".sqlite3")
                    if is_sqlite:
                        _verify_sqlite_file(src)
                        _install_file(src, dest, tag, m.mode)
                        _remove_wal_sidecars(dest)
                        sqlite_n += 1
                    else:
                        _install_file(src, dest, tag, m.mode)
                        files += 1
                summary.update({"files": files, "dirs": dirs, "sqlite": sqlite_n})
                return summary
            finally:
                shutil.rmtree(tmp_root, ignore_errors=True)
    finally:
        if decrypted_path is not None:
            try:
                decrypted_path.unlink(missing_ok=True)
            except OSError:
                pass
        if lock is not None:
            lock.release()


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

    lock = _acquire_restore_lock()
    tmp_restore: Optional[Path] = None
    try:
        safety = _pre_restore_snapshot(root, enabled=safety_snapshot, lock_held=True)
        restic.unlock(cfg)
        tmp_restore = Path(
            tempfile.mkdtemp(prefix=".restic-restore-", dir=str(backups_dir()))
        )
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
        if tmp_restore is not None:
            shutil.rmtree(tmp_restore, ignore_errors=True)
        lock.release()


def _apply_entries(
    entries: List[Dict[str, Any]],
    source_root: Path,
    root: Path,
    *,
    dry_run: bool,
) -> Dict[str, Any]:
    tag = time.strftime("%Y%m%d_%H%M%S")
    summary: Dict[str, Any] = {"files": 0, "dirs": 0, "sqlite": 0, "entries": []}
    if not dry_run:
        summary["set_aside"] = [
            moved
            for e in entries
            if e.get("logical") == "config" and e.get("snapshot")
            for moved in set_aside_moved_parts(
                source_root / _safe_rel_path(str(e["snapshot"])), root
            )
        ]
    for entry in entries:
        kind = str(entry.get("kind") or "file")
        logical = str(entry.get("logical") or "")
        snapshot_path = str(entry.get("snapshot") or "")
        if not logical or not snapshot_path:
            raise RestoreError("invalid_manifest_entry", json.dumps(entry))
        src = source_root / _safe_rel_path(snapshot_path)
        dest = _safe_destination(root, logical, prepare=not dry_run)
        summary["entries"].append(
            {"logical": logical, "kind": kind, "source": snapshot_path}
        )
        if dry_run:
            continue
        if not src.exists() and not src.is_symlink():
            raise RestoreError("missing_component", snapshot_path)
        if kind in ("sqlite", "sqlite_raw"):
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
        if src.is_symlink():
            if dest.is_symlink() or dest.exists():
                _remove_path(dest)
            dest.parent.mkdir(parents=True, exist_ok=True)
            os.symlink(os.readlink(src), dest)
            summary["files"] += 1
            continue
        if not src.is_file():
            raise RestoreError("missing_component", snapshot_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        _install_file(src, dest, tag)
        summary["files"] += 1
    return summary
