"""What to back up, and how to take consistent SQLite snapshots of it."""

from __future__ import annotations

import hashlib
import fnmatch
import json
import logging
import os
import shutil
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence

from .config import BackupConfig, backups_dir, data_dir, repo_root

logger = logging.getLogger("aion.backup.inventory")

MANIFEST_NAME = "aion-backup-manifest.json"
STAGING_DIR_NAME = ".staging"
FORMAT_VERSION = 1

# Top-level entries under data/ that are regenerable caches/logs, or handled
# separately (SQLite snapshots / legacy vector stores).
EXCLUDED_DATA_DIRS = {
    "_backups",
    "cache",
    "chroma_embedding_cache",
    "db_test",
    "diagnostics",
    "eval_runs",
    "logs",
    "mem0",
    "mempalace",
    "models",
    "profiling",
    "updater",
    "agent_dbs",
}
EXCLUDED_DATA_FILES = {
    ".DS_Store",
    ".lock",
    "optuna.db",
    "test.db",
}


@dataclass(frozen=True)
class Component:
    logical: str
    source: Path
    kind: str  # "dir" | "file"


@dataclass(frozen=True)
class SqliteDb:
    logical: str
    source: Path
    staged_name: str


@dataclass
class BackupPlan:
    root: Path
    data_dir: Path
    staging_dir: Path
    components: List[Component]
    databases: List[SqliteDb]
    excludes: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)

    def restic_paths(self) -> List[str]:
        paths: List[str] = []
        for comp in self.components:
            paths.append(_arg_for_path(comp.source, self.root))
        paths.append(_arg_for_path(self.staging_dir, self.root))
        return paths

    def manifest_snapshot_path(self) -> str:
        rel = _snapshot_path_for_source(self.staging_dir, self.root)
        return f"{rel.rstrip('/')}/{MANIFEST_NAME}"

    def staged_snapshot_path(self, db: SqliteDb) -> str:
        rel = _snapshot_path_for_source(self.staging_dir, self.root)
        return f"{rel.rstrip('/')}/dbs/{db.staged_name}"


def _is_inside(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


def _logical_for_source(path: Path, root: Path) -> str:
    if _is_inside(path, root):
        return path.resolve().relative_to(root.resolve()).as_posix()
    return str(path.resolve())


def _arg_for_path(path: Path, root: Path) -> str:
    if _is_inside(path, root):
        return path.resolve().relative_to(root.resolve()).as_posix()
    return str(path.resolve())


def _snapshot_path_for_source(path: Path, root: Path) -> str:
    """Path as stored inside a restic snapshot (no leading slash, for join)."""
    if _is_inside(path, root):
        return path.resolve().relative_to(root.resolve()).as_posix()
    return str(path.resolve()).lstrip("/")


def _staged_name(logical: str) -> str:
    return logical.strip("/").replace(":", "_")


def resolve_sqlite_db_url(
    env: Optional[Dict[str, str]] = None,
) -> tuple[str, Optional[Path]]:
    """Resolve AION_DB_URL. Returns (kind, path) where kind is sqlite|external."""
    source = env if env is not None else os.environ
    url = (source.get("AION_DB_URL") or "sqlite+aiosqlite:///data/aion.db").strip()
    raw = url.split("?", 1)[0]
    scheme, _, rest = raw.partition(":")
    if not scheme.lower().startswith("sqlite"):
        return "external", None
    rest = rest.strip()
    if rest in ("", "///", "////"):
        return "sqlite", None
    if ":memory:" in rest:
        return "sqlite", None
    if rest.startswith("////"):
        path_str = "/" + rest[4:]
    elif rest.startswith("///"):
        path_str = rest[3:]
    else:
        path_str = rest.lstrip("/")
    if not path_str:
        return "sqlite", None
    p = Path(path_str)
    if not p.is_absolute():
        p = repo_root() / p
    return "sqlite", p


def _discover_databases(root: Path, data: Path) -> tuple[List[SqliteDb], List[str]]:
    warnings: List[str] = []
    kind, primary = resolve_sqlite_db_url()
    seen: set[Path] = set()
    dbs: List[SqliteDb] = []

    def add(path: Path) -> None:
        try:
            resolved = path.resolve()
        except OSError:
            return
        if resolved in seen or not resolved.is_file():
            return
        seen.add(resolved)
        logical = _logical_for_source(resolved, root)
        dbs.append(
            SqliteDb(
                logical=logical,
                source=resolved,
                staged_name=_staged_name(logical),
            )
        )

    if kind == "external":
        warnings.append("database_not_sqlite")
    elif primary is not None:
        if primary.is_file():
            add(primary)
        else:
            warnings.append("primary_database_missing")

    for rel in (
        "chat_memory.db",
        "mem0/history.db",
        "mem0/chroma.sqlite3",
        "mempalace/chroma.sqlite3",
    ):
        add(data / rel)
    for pattern in ("agent_dbs/**/*.db", "mempalace/**/chroma.sqlite3"):
        for path in sorted(data.glob(pattern)):
            add(path)
    return dbs, warnings


def _own_server_code(root: Path) -> tuple[List[Component], List[str]]:
    """What the image cannot give back of ``mcp_servers/``, and warnings.

    Servers run from there. AION's own are copied again at every start; the others
    are the customer's (also those with a copy in ``config/plugins``: the one here
    may have been edited since the last start), the uploads in ``custom`` and
    servers AION no longer ships but this installation still uses. The hidden file
    with the state of the copies (``scripts/sync_mcp_servers.py``) goes with them:
    without it an edit made here would lose against the older copy of the plugin.
    """
    folder = root / "mcp_servers"
    shipped = {p.name for p in (root / "config_std/plugins").glob("*/servers/*")}
    skip = shipped | {"__init__.py", "__pycache__", ".DS_Store"}
    out: List[Component] = []
    warnings: List[str] = []
    for entry in sorted(folder.iterdir()) if folder.is_dir() else ():
        if entry.name in skip or entry.name.endswith((".tmp", ".aion-tmp")):
            continue
        if entry.is_symlink():  # it points outside: not ours to copy
            warnings.append(f"mcp_server_link_skipped:{entry.name}")
            continue
        kind = "dir" if entry.is_dir() else "file"
        out.append(Component(_logical_for_source(entry, root), entry, kind))
    return out, warnings


def build_plan(
    cfg: Optional[BackupConfig] = None,
    *,
    root: Optional[Path] = None,
    data: Optional[Path] = None,
    staging_dir: Optional[Path] = None,
) -> BackupPlan:
    cfg = cfg or BackupConfig.from_env()
    root = (root or repo_root()).resolve()
    data = (data or data_dir()).resolve()
    staging = (staging_dir or (backups_dir() / STAGING_DIR_NAME)).resolve()

    components: List[Component] = []
    if data.is_dir():
        databases, warnings = _discover_databases(root, data)
        db_paths = {db.source for db in databases}
        for entry in sorted(data.iterdir(), key=lambda p: p.name):
            name = entry.name
            if name in EXCLUDED_DATA_DIRS or name in EXCLUDED_DATA_FILES:
                continue
            if name.endswith(".log") or name.endswith("-wal") or name.endswith("-shm"):
                continue
            if name == "sessions" and not cfg.include_sessions:
                continue
            if entry.is_file() and entry.resolve() in db_paths:
                continue
            if entry.is_dir():
                components.append(
                    Component(
                        logical=_logical_for_source(entry, root),
                        source=entry,
                        kind="dir",
                    )
                )
            elif entry.is_file():
                components.append(
                    Component(
                        logical=_logical_for_source(entry, root),
                        source=entry,
                        kind="file",
                    )
                )
    else:
        databases, warnings = [], ["data_dir_missing"]

    for name in ("config", "config_proprietary"):
        p = root / name
        if p.is_dir():
            components.append(
                Component(logical=_logical_for_source(p, root), source=p, kind="dir")
            )

    servers, server_warnings = _own_server_code(root)
    warnings = [*warnings, *server_warnings]
    components.extend(servers)

    for name in (".env", ".env.local"):
        p = root / name
        if p.is_file():
            components.append(
                Component(logical=_logical_for_source(p, root), source=p, kind="file")
            )

    excludes = ["mcp_home", ".DS_Store", "__pycache__", "*.pyc"]
    # Downloads waiting for a confirmation: dropped at the next start anyway.
    excludes.append(f"{data.name}/agent_plugins/staging")
    # Libraries installed next to a server: big, and tied to this machine.
    excludes += [f"mcp_servers/*/{d}" for d in ("node_modules", ".venv", "venv")]
    if not cfg.include_sessions:
        # With its place: a plugin or a skill may be called "sessions" too.
        excludes.append(f"{data.name}/projects/*/sessions")

    return BackupPlan(
        root=root,
        data_dir=data,
        staging_dir=staging,
        components=components,
        databases=databases,
        excludes=excludes,
        warnings=warnings,
    )


def prepare_staging(plan: BackupPlan) -> Path:
    if plan.staging_dir.exists():
        shutil.rmtree(plan.staging_dir, ignore_errors=True)
    plan.staging_dir.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(plan.staging_dir, 0o700)
    except OSError:
        pass
    return plan.staging_dir


def cleanup_staging(plan: BackupPlan) -> None:
    try:
        if plan.staging_dir.exists():
            shutil.rmtree(plan.staging_dir, ignore_errors=True)
    except OSError:
        logger.warning("Failed to clean backup staging dir %s", plan.staging_dir)


def snapshot_sqlite(source: Path, dest: Path) -> None:
    """Consistent online backup of a live SQLite database (WAL-safe)."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(dest.parent, 0o700)
    except OSError:
        pass
    src_con = sqlite3.connect(str(source), timeout=30.0)
    dst_con = sqlite3.connect(str(dest))
    try:
        src_con.backup(dst_con)
        dst_con.commit()
    finally:
        dst_con.close()
        src_con.close()
    try:
        os.chmod(dest, 0o600)
    except OSError:
        pass


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def app_version() -> str:
    try:
        raw = (repo_root() / "version.json").read_text(encoding="utf-8")
        data = json.loads(raw)
        if isinstance(data, dict):
            return str(data.get("version") or data.get("tag") or "unknown")
    except (OSError, ValueError):
        pass
    return "unknown"


def _sqlite_alembic_revision(db_path: Path) -> Optional[str]:
    try:
        con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5)
        try:
            row = con.execute(
                "SELECT version_num FROM alembic_version LIMIT 1"
            ).fetchone()
            return str(row[0]) if row and row[0] else None
        finally:
            con.close()
    except sqlite3.Error:
        return None


def materialize_manifest(
    plan: BackupPlan,
    cfg: BackupConfig,
    *,
    triggered_by: str = "manual",
    allow_raw_db_fallback: bool = False,
) -> Dict[str, Any]:
    """Create SQLite snapshots in staging and write the manifest file."""
    prepare_staging(plan)
    db_entries: List[Dict[str, Any]] = []
    warnings = list(plan.warnings)
    revision: Optional[str] = None
    for db in plan.databases:
        dest = plan.staging_dir / "dbs" / db.staged_name
        kind = "sqlite"
        try:
            snapshot_sqlite(db.source, dest)
        except (sqlite3.Error, OSError) as exc:
            if not allow_raw_db_fallback:
                raise
            try:
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(db.source, dest)
                kind = "sqlite_raw"
                warnings.append(f"sqlite_raw_copy:{db.logical}")
            except OSError:
                warnings.append(f"sqlite_unreadable:{db.logical}")
                continue
            logger.warning(
                "Safety snapshot: %s could not be snapshotted (%s); raw copy used",
                db.logical,
                exc,
            )
        db_entries.append(
            {
                "logical": db.logical,
                "snapshot": plan.staged_snapshot_path(db),
                "kind": kind,
                "size_bytes": dest.stat().st_size,
                "sha256": _sha256_file(dest),
            }
        )
        if revision is None and db.logical.endswith("aion.db"):
            revision = _sqlite_alembic_revision(dest)

    entries: List[Dict[str, Any]] = []
    for comp in plan.components:
        entries.append(
            {
                "logical": comp.logical,
                "snapshot": _snapshot_path_for_source(comp.source, plan.root),
                "kind": comp.kind,
            }
        )
    entries.extend(db_entries)

    manifest: Dict[str, Any] = {
        "format_version": FORMAT_VERSION,
        "engine": "restic",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "hostname": os.uname().nodename if hasattr(os, "uname") else "",
        "app_version": app_version(),
        "alembic_revision": revision,
        "triggered_by": triggered_by,
        "include_sessions": cfg.include_sessions,
        "db_kind": "sqlite" if plan.databases else "external_or_missing",
        "warnings": warnings,
        "excludes": list(plan.excludes),
        "entries": entries,
    }
    manifest_path = plan.staging_dir / MANIFEST_NAME
    manifest_path.write_text(
        json.dumps(manifest, indent=2, sort_keys=True), encoding="utf-8"
    )
    try:
        os.chmod(manifest_path, 0o600)
    except OSError:
        pass
    return manifest


def iter_tar_excluded(rel_parts: Iterable[str], excludes: Sequence[str]) -> bool:
    """Whether a path (split in components) must be skipped in the legacy tar."""
    base_excludes = {"mcp_home", ".DS_Store", "__pycache__"}
    parts = list(rel_parts)
    for part in parts:
        if part in base_excludes:
            return True
        if part.endswith(".pyc"):
            return True
    # Patterns with a place ("data/projects/*/sessions") match anywhere in the path,
    # as in restic.
    for pattern in (e.split("/") for e in excludes if "/" in e):
        for start in range(len(parts) - len(pattern) + 1):
            window = parts[start : start + len(pattern)]
            if all(fnmatch.fnmatchcase(p, w) for p, w in zip(window, pattern)):
                return True
    return False
