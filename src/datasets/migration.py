"""Automatic migration of the old agent/project documents (plan §18).

Runs in the backend at startup (never in the upgrade container, which does
not see ``aion_data``), is idempotent and resumable: progress and the mapping
of legacy rows to new documents live in ``data/datasets/migration_state.json``
(written atomically after each item). Old tables/files are left untouched for
one release so a rollback remains possible.

- each agent with documents gets a library dataset "Documenti di <agente>"
  linked to that agent;
- each project with documents gets its hidden ``kind='project'`` dataset;
- originals are copied with SHA-256 verification;
- PDF/images reuse the pages already extracted (no new OCR); other formats are
  parsed freshly by the dataset worker so real pages/citations exist;
- indexing goes through the normal queue with the Settings embedding (if the
  external endpoint is configured but down the jobs wait and the admin sees
  the error: no silent fallback to the built-in model).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import delete, select

from src.data.engine import get_async_session_maker
from src.data.models import (
    AgentDocument,
    Dataset,
    DatasetDocument,
    DatasetDocumentIndex,
    DatasetIndexGeneration,
    DatasetPage,
    Project,
    ProjectDocument,
)
from src.datasets import queue, service, storage
from src.datasets.parsers.base import extension

logger = logging.getLogger("aion.datasets.migration")

STATE_VERSION = 1
_IMAGE_EXTS = {"png", "jpg", "jpeg", "tiff", "tif", "webp", "bmp"}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _state_path() -> Path:
    return storage.datasets_root() / "migration_state.json"


def read_migration_state() -> Dict[str, Any]:
    """Current persisted migration state (empty skeleton when absent)."""
    path = _state_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    except (OSError, ValueError):
        pass
    return {
        "version": STATE_VERSION,
        "started_at": None,
        "updated_at": None,
        "finished": True,
        "documents_migrated": 0,
        "documents_failed": 0,
        "documents_missing_source": 0,
        "datasets": 0,
        "errors": [],
        "migrated": {},
    }


def _write_state(state: Dict[str, Any]) -> None:
    path = _state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    state["updated_at"] = _now_iso()
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


async def _legacy_rows(table: str) -> List[Any]:
    """Read legacy rows; empty when the old table is absent."""
    try:
        async with get_async_session_maker()() as session:
            if table == "agent":
                rows = (
                    (
                        await session.execute(
                            select(AgentDocument).order_by(AgentDocument.id)
                        )
                    )
                    .scalars()
                    .all()
                )
            else:
                rows = (
                    (
                        await session.execute(
                            select(ProjectDocument).order_by(ProjectDocument.id)
                        )
                    )
                    .scalars()
                    .all()
                )
            return list(rows)
    except Exception as exc:  # noqa: BLE001 - old table removed in a later release
        logger.debug("legacy %s documents unavailable: %s", table, exc)
        return []


def _legacy_agent_base(slug: str) -> Path:
    try:
        from src.agent_profile import profile_manager

        return profile_manager.agent_folder(slug)
    except Exception:  # noqa: BLE001
        from src.session_workspace import _REPO_ROOT

        return _REPO_ROOT / "config" / "profiles" / slug


def _legacy_project_base(slug: str) -> Path:
    from src.session_workspace import project_context_root

    return project_context_root(slug)


async def _find_existing_document(
    dataset_id: str, legacy: Any, source_key: Optional[str] = None
) -> Optional[DatasetDocument]:
    display = _safe_legacy_name(getattr(legacy, "original_name", "document"))
    async with get_async_session_maker()() as session:
        if source_key:
            row = (
                (
                    await session.execute(
                        select(DatasetDocument).where(
                            DatasetDocument.dataset_id == dataset_id,
                            DatasetDocument.external_id == source_key,
                            DatasetDocument.status != "deleting",
                        )
                    )
                )
                .scalars()
                .first()
            )
            if row is not None:
                return row
        # Legacy rows migrated before external_id existed: same content AND
        # same display name. Matching sha only would turn two identical files
        # with different names into a single migrated document.
        return (
            (
                await session.execute(
                    select(DatasetDocument).where(
                        DatasetDocument.dataset_id == dataset_id,
                        DatasetDocument.sha256 == legacy.sha256,
                        DatasetDocument.original_name == display,
                        DatasetDocument.status != "deleting",
                    )
                )
            )
            .scalars()
            .first()
        )


def _safe_legacy_name(name: str) -> str:
    return storage.display_name(name) or "document"


async def _create_document_row(
    dataset: Dataset,
    legacy: Any,
    status: str,
    *,
    external_id: Optional[str] = None,
    error_code: Optional[str] = None,
    error_message: Optional[str] = None,
    page_count: Optional[int] = None,
    parsed_at: Optional[datetime] = None,
) -> DatasetDocument:
    from src.data.ids import new_uuid7_str

    display = _safe_legacy_name(getattr(legacy, "original_name", "document"))
    # Keep names unique in the root folder of the migrated dataset.
    async with get_async_session_maker()() as session:
        taken = {
            d.original_name.lower()
            for d in (
                await session.execute(
                    select(DatasetDocument).where(
                        DatasetDocument.dataset_id == dataset.id,
                        DatasetDocument.folder_path == "",
                    )
                )
            )
            .scalars()
            .all()
        }
    if display.lower() in taken:
        from pathlib import Path as _P

        p = _P(display)
        n = 2
        while f"{p.stem} ({n}){p.suffix}".lower() in taken:
            n += 1
        display = f"{p.stem} ({n}){p.suffix}"
    stored = storage.sanitize_stored_name(display)
    doc = DatasetDocument(
        id=new_uuid7_str(),
        tenant_id=dataset.tenant_id,
        dataset_id=dataset.id,
        folder_path="",
        original_name=display,
        stored_name=stored,
        mime=getattr(legacy, "mime", None),
        size_bytes=int(getattr(legacy, "size_bytes", 0) or 0),
        sha256=getattr(legacy, "sha256", "") or "",
        version=1,
        status=status,
        external_id=external_id,
        parser="legacy_reuse"
        if status in ("indexing", "stored_only")
        else getattr(legacy, "parser", None),
        parser_version="1",
        page_count=page_count,
        pages_done=page_count,
        pages_failed=0 if status == "indexing" else None,
        error_code=error_code,
        error_message=error_message,
        source_type="migration",
        uploaded_by=getattr(legacy, "uploaded_by", None) or None,
        parsed_at=parsed_at,
    )
    async with get_async_session_maker()() as session:
        session.add(doc)
        await session.commit()
        await session.refresh(doc)
    return doc


async def _copy_verified(
    source: Path, dataset: Dataset, doc: DatasetDocument, expected_sha: str
) -> Tuple[bool, str]:
    """Copy original to files/ and verify SHA-256; returns (ok, code)."""
    if not source.is_file():
        return False, "file_missing"
    try:
        actual = await asyncio.to_thread(_sha256, source)
    except OSError:
        return False, "file_unreadable"
    if expected_sha and actual != expected_sha:
        return False, "migration_sha_mismatch"
    target = storage.original_path(dataset.id, doc.id, doc.stored_name)
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        await asyncio.to_thread(shutil.copy2, source, target)
    except OSError:
        return False, "copy_failed"
    # Verify the copy itself (disk/media errors).
    try:
        copied_sha = await asyncio.to_thread(_sha256, target)
    except OSError:
        return False, "copy_unreadable"
    if copied_sha != actual:
        storage.cleanup_quietly(target)
        return False, "migration_sha_mismatch"
    return True, ""


async def _reuse_pages(
    dataset: Dataset,
    doc: DatasetDocument,
    legacy: Any,
    source_derived: Path,
) -> int:
    """Copy legacy extracted pages to derived/<doc>/v1/pages/*.md.

    Returns the number of reused pages (0 when none were readable).
    """
    pages_src = source_derived / "pages"
    if not pages_src.is_dir():
        return 0
    files = sorted(pages_src.glob("p*.txt"))
    if not files:
        return 0
    target_dir = storage.pages_dir(dataset.id, doc.id, 1)
    target_dir.mkdir(parents=True, exist_ok=True)
    page_metas = []
    ok_count = 0
    for idx, f in enumerate(files, start=1):
        try:
            text = f.read_text(encoding="utf-8", errors="replace").replace("\x00", "")
        except OSError:
            continue
        page_no = idx
        # Use the page number encoded in the legacy filename when possible.
        try:
            num = int("".join(ch for ch in f.stem if ch.isdigit()) or idx)
            if num > 0:
                page_no = num
        except ValueError:
            page_no = idx
        status = "ok" if text.strip() else "empty"
        if status == "ok":
            (target_dir / f"p{page_no:04d}.md").write_text(text, encoding="utf-8")
            ok_count += 1
        page_metas.append(
            {
                "page_no": page_no,
                "kind": "native",
                "status": status,
                "char_count": len(text),
                "section": None,
            }
        )
    if ok_count == 0:
        return 0
    page_metas.sort(key=lambda p: p["page_no"])
    manifest = {
        "parser": "legacy_reuse",
        "parser_version": "1",
        "status": "ready",
        "error_code": None,
        "error_message": None,
        "warning": "pages_reused_from_old_documents",
        "stored_only": False,
        "normalized_pdf": False,
        "page_count": len(page_metas),
        "pages_ok": ok_count,
        "pages_failed": 0,
        "pages": page_metas,
        "attachments": [],
    }
    storage.write_derived_json(
        dataset.id, doc.id, 1, json.dumps(manifest, ensure_ascii=False, indent=2)
    )
    async with get_async_session_maker()() as session:
        await session.execute(
            delete(DatasetPage).where(
                DatasetPage.document_id == doc.id, DatasetPage.version == 1
            )
        )
        for meta in page_metas:
            session.add(
                DatasetPage(
                    document_id=doc.id,
                    version=1,
                    page_no=meta["page_no"],
                    kind=meta["kind"],
                    status=meta["status"],
                    char_count=meta["char_count"],
                    section=None,
                )
            )
        await session.commit()
    return len(page_metas)


async def _enqueue_index_for_all_generations(dataset: Dataset, doc_id: str) -> int:
    async with get_async_session_maker()() as session:
        gens = list(
            (
                await session.execute(
                    select(DatasetIndexGeneration).where(
                        DatasetIndexGeneration.dataset_id == dataset.id,
                        DatasetIndexGeneration.status.in_(("active", "building")),
                    )
                )
            )
            .scalars()
            .all()
        )
    if not gens:
        from src.datasets import indexes

        try:
            gen0 = await indexes.ensure_initial_generation(
                dataset, created_by="migration"
            )
            gens = [gen0]
        except Exception:  # noqa: BLE001
            return 0
    n = 0
    for gen in gens:
        await queue.enqueue(
            dataset_id=dataset.id,
            document_id=doc_id,
            generation=gen.generation,
            job_type="index",
            tenant_id=dataset.tenant_id,
            priority=5,
            dedupe=False,
        )
        n += 1
    return n


async def _ensure_existing_job(dataset: Dataset, doc: DatasetDocument) -> None:
    """Repair a document left in queued/parsing/indexing by a crash before enqueue."""
    if doc.status not in ("queued", "parsing", "indexing"):
        return
    from src.data.models import DatasetJob

    async with get_async_session_maker()() as session:
        active_job = (
            await session.execute(
                select(DatasetJob.id)
                .where(
                    DatasetJob.document_id == doc.id,
                    DatasetJob.type.in_(("parse", "extract_archive", "index")),
                    DatasetJob.status.in_(("queued", "running")),
                )
                .limit(1)
            )
        ).first()
    if active_job is not None:
        return
    if doc.status == "indexing":
        await _enqueue_index_for_all_generations(dataset, doc.id)
        return
    async with get_async_session_maker()() as session:
        row = await session.get(DatasetDocument, doc.id)
        if row is not None and row.status in ("queued", "parsing"):
            row.status = "queued"
            await session.commit()
    await queue.enqueue(
        dataset_id=dataset.id,
        document_id=doc.id,
        job_type="parse",
        tenant_id=dataset.tenant_id,
        priority=5,
        dedupe=False,
    )


async def _resume_existing_migration(
    dataset: Dataset,
    existing: DatasetDocument,
    legacy: Any,
    *,
    source_original: Path,
    source_derived: Path,
    ext: str,
) -> None:
    """Repair a document row left by a crash before/after copying the original."""
    target = storage.original_path(dataset.id, existing.id, existing.stored_name)
    if not target.is_file():
        if not source_original.is_file():
            return
        ok, code = await _copy_verified(
            source_original, dataset, existing, legacy.sha256
        )
        if not ok:
            async with get_async_session_maker()() as session:
                row = await session.get(DatasetDocument, existing.id)
                if row is not None:
                    row.status = "failed"
                    row.error_code = code
                    row.error_message = f"legacy original could not be migrated: {code}"
                    await session.commit()
            return
        if ext == "pdf" or ext in _IMAGE_EXTS:
            reused = 0
            if getattr(legacy, "status", None) == "ready":
                reused = await _reuse_pages(dataset, existing, legacy, source_derived)
            if reused:
                async with get_async_session_maker()() as session:
                    row = await session.get(DatasetDocument, existing.id)
                    if row is not None:
                        row.status = "indexing"
                        row.parser = "legacy_reuse"
                        row.page_count = int(reused)
                        row.pages_done = int(reused)
                        row.pages_failed = 0
                        row.error_code = None
                        row.error_message = None
                        row.parsed_at = datetime.now(timezone.utc)
                        await session.commit()
                        await session.refresh(row)
                await _enqueue_index_for_all_generations(dataset, existing.id)
                return
            code = (
                "legacy_pages_missing"
                if getattr(legacy, "status", None) == "ready"
                else str(getattr(legacy, "error", "") or "legacy_failed")[:64]
            )
            async with get_async_session_maker()() as session:
                row = await session.get(DatasetDocument, existing.id)
                if row is not None:
                    row.status = "failed"
                    row.error_code = code
                    row.error_message = (
                        "legacy extracted pages missing on disk"
                        if code == "legacy_pages_missing"
                        else code
                    )
                    await session.commit()
            return
        async with get_async_session_maker()() as session:
            row = await session.get(DatasetDocument, existing.id)
            if row is not None:
                row.status = "queued"
                row.parser = None
                row.parser_version = None
                row.error_code = None
                row.error_message = None
                await session.commit()
        await queue.enqueue(
            dataset_id=dataset.id,
            document_id=existing.id,
            job_type="parse",
            tenant_id=dataset.tenant_id,
            priority=5,
            dedupe=False,
        )
        return
    await _ensure_existing_job(dataset, existing)


async def _migrate_one(
    dataset: Dataset,
    legacy: Any,
    *,
    source_original: Path,
    source_derived: Path,
    ext: str,
    key: str,
    state: Dict[str, Any],
) -> str:
    """Migrate one legacy document; returns ``migrated``/``failed``/``missing``."""
    migrated = state.get("migrated", {})
    if key in migrated:
        # Already handled in an earlier run. If the target row was deleted by
        # the admin, do not resurrect it on restart.
        target_id = str(migrated.get(key) or "")
        if target_id:
            async with get_async_session_maker()() as session:
                row = await session.get(DatasetDocument, target_id)
            if row is not None and row.status != "deleting":
                await _ensure_existing_job(dataset, row)
        return "skipped_existing"
    existing = await _find_existing_document(dataset.id, legacy, key)
    if existing is not None:
        # Already migrated in a previous (possibly interrupted) run: repair
        # a missing original, queued/parsing/indexing row or missing enqueue.
        await _resume_existing_migration(
            dataset,
            existing,
            legacy,
            source_original=source_original,
            source_derived=source_derived,
            ext=ext,
        )
        state.get("migrated", {})[key] = existing.id
        return "skipped_existing"
    source_ok = source_original.is_file()
    # PDFs and images reuse old pages; other formats are parsed fresh.
    reuse_candidate = ext == "pdf" or ext in _IMAGE_EXTS
    if not source_ok:
        doc = await _create_document_row(
            dataset,
            legacy,
            "failed",
            external_id=key,
            error_code="file_missing",
            error_message="legacy original file not found on disk",
        )
        state.get("migrated", {})[key] = doc.id
        state["documents_missing_source"] = (
            int(state.get("documents_missing_source", 0)) + 1
        )
        state["documents_failed"] = int(state.get("documents_failed", 0)) + 1
        state.setdefault("errors", []).append({"key": key, "code": "file_missing"})
        return "missing"
    if reuse_candidate:
        # Verify/copy the original first; then reuse pages if any.
        tmp_doc = await _create_document_row(
            dataset, legacy, "parsing", external_id=key
        )
        ok, code = await _copy_verified(
            source_original, dataset, tmp_doc, legacy.sha256
        )
        if not ok:
            async with get_async_session_maker()() as session:
                row = await session.get(DatasetDocument, tmp_doc.id)
                if row is not None:
                    row.status = "failed"
                    row.error_code = code
                    row.error_message = f"legacy original could not be migrated: {code}"
                    await session.commit()
            state.get("migrated", {})[key] = tmp_doc.id
            state["documents_failed"] = int(state.get("documents_failed", 0)) + 1
            state.setdefault("errors", []).append({"key": key, "code": code})
            return "failed"
        reused = 0
        if getattr(legacy, "status", None) == "ready":
            reused = await _reuse_pages(dataset, tmp_doc, legacy, source_derived)
        if reused:
            async with get_async_session_maker()() as session:
                row = await session.get(DatasetDocument, tmp_doc.id)
                if row is not None:
                    row.status = "indexing"
                    row.parser = "legacy_reuse"
                    row.page_count = int(reused)
                    row.pages_done = int(reused)
                    row.pages_failed = 0
                    row.parsed_at = datetime.now(timezone.utc)
                    await session.commit()
                    await session.refresh(row)
            await _enqueue_index_for_all_generations(dataset, tmp_doc.id)
            state.get("migrated", {})[key] = tmp_doc.id
            return "migrated"
        # No extracted pages: never run new OCR for PDF/images (plan §18.2).
        if getattr(legacy, "status", None) == "ready":
            code, message = (
                "legacy_pages_missing",
                "legacy extracted pages missing on disk",
            )
        else:
            code = str(getattr(legacy, "error", "") or "legacy_failed")[:64]
            message = str(
                getattr(legacy, "error", "")
                or "legacy document failed before migration"
            )
        async with get_async_session_maker()() as session:
            row = await session.get(DatasetDocument, tmp_doc.id)
            if row is not None:
                row.status = "failed"
                row.error_code = code
                row.error_message = message
                row.parsed_at = datetime.now(timezone.utc)
                await session.commit()
        state.get("migrated", {})[key] = tmp_doc.id
        state["documents_failed"] = int(state.get("documents_failed", 0)) + 1
        state.setdefault("errors", []).append({"key": key, "code": code})
        return "failed"
    # Other formats: copy original and schedule a fresh parse for real pages.
    doc = await _create_document_row(dataset, legacy, "parsing", external_id=key)
    ok, code = await _copy_verified(source_original, dataset, doc, legacy.sha256)
    if not ok:
        async with get_async_session_maker()() as session:
            row = await session.get(DatasetDocument, doc.id)
            if row is not None:
                row.status = "failed"
                row.error_code = code
                row.error_message = f"legacy original could not be migrated: {code}"
                await session.commit()
        state.get("migrated", {})[key] = doc.id
        state["documents_failed"] = int(state.get("documents_failed", 0)) + 1
        state.setdefault("errors", []).append({"key": key, "code": code})
        return "failed"
    async with get_async_session_maker()() as session:
        row = await session.get(DatasetDocument, doc.id)
        if row is not None:
            row.status = "queued"
            await session.commit()
    await queue.enqueue(
        dataset_id=dataset.id,
        document_id=doc.id,
        job_type="parse",
        tenant_id=dataset.tenant_id,
        priority=5,
        dedupe=False,
    )
    state.get("migrated", {})[key] = doc.id
    return "migrated"


async def _retry_missing_sources(state: Dict[str, Any]) -> None:
    """Migrate the documents whose original file has appeared since the run.

    Called at every start and by the admin "retry" button. Only documents still
    present and failed with ``file_missing`` are touched, so anything the admin
    deleted stays deleted.
    """
    if not int(state.get("documents_missing_source", 0) or 0):
        return
    migrated = state.get("migrated", {})
    for table in ("agent", "project"):
        for legacy in await _legacy_rows(table):
            try:
                if table == "agent":
                    owner = str(legacy.profile_slug)
                    base = _legacy_agent_base(owner)
                else:
                    owner = str(int(legacy.project_id))
                    async with get_async_session_maker()() as session:
                        project = await session.get(Project, int(owner))
                    if project is None:
                        continue
                    base = _legacy_project_base(project.slug)
                key = f"{table}:{owner}:{legacy.id}"
                source = base / "docs" / legacy.stored_name
                if key not in migrated or not source.is_file():
                    continue
                async with get_async_session_maker()() as session:
                    doc = await session.get(DatasetDocument, migrated[key])
                if doc is None or (doc.status, doc.error_code) != (
                    "failed",
                    "file_missing",
                ):
                    continue
                dataset = await service.get_dataset(doc.dataset_id)
                if dataset is None:
                    continue
                await _resume_existing_migration(
                    dataset,
                    doc,
                    legacy,
                    source_original=source,
                    source_derived=base / "derived" / "docs" / legacy.derived_slug,
                    ext=extension(legacy.stored_name)
                    or extension(legacy.original_name),
                )
                async with get_async_session_maker()() as session:
                    after = await session.get(DatasetDocument, doc.id)
                if after is None or after.error_code == "file_missing":
                    continue
                # Keep the banner counters in step with what was recovered.
                state["documents_missing_source"] -= 1
                state["errors"] = [
                    e for e in state.get("errors", []) if e.get("key") != key
                ]
                if after.status == "failed":
                    state["errors"].append({"key": key, "code": after.error_code})
                else:
                    state["documents_failed"] -= 1
                    state["documents_migrated"] += 1
                _write_state(state)
            except Exception:  # noqa: BLE001 - one row must not block others
                logger.exception("retry of a missing legacy document failed")


async def migrate_existing_documents(
    *, tenant_id: Optional[str] = None
) -> Dict[str, Any]:
    """Idempotent migration task (plan §18); safe to call on every startup."""
    tenant = (
        tenant_id or os.getenv("AION_DEFAULT_TENANT_ID") or "default"
    ).strip() or "default"
    state = read_migration_state()
    # Once a migration run finished, never scan legacy rows again: objects the
    # admin deleted after migration (datasets/documents) must stay deleted on
    # every restart. An explicit retry (finished=False or absent state file)
    # still re-runs below and skips each already-migrated key.
    if state.get("finished") is True and isinstance(state.get("migrated"), dict):
        if _state_path().exists():
            # Originals that were not reachable then may be now (project files
            # moved out of the data volume, restored backup).
            await _retry_missing_sources(state)
            return state
    agent_rows = await _legacy_rows("agent")
    project_rows = await _legacy_rows("project")
    if not agent_rows and not project_rows:
        state["finished"] = True
        state.setdefault("updated_at", _now_iso())
        # Persist a finished empty state only if one already exists or tables
        # are empty: this lets the admin banner know migration has nothing to do.
        if not _state_path().exists():
            state["started_at"] = state.get("started_at") or _now_iso()
            _write_state(state)
        return state
    if not state.get("started_at"):
        state["started_at"] = _now_iso()
    state["finished"] = False
    state.setdefault("migrated", {})
    state.setdefault("dataset_keys", {})
    state.setdefault("errors", [])
    _write_state(state)
    had_fatal_error = False

    # --- agents -----------------------------------------------------------------
    by_agent: Dict[str, List[AgentDocument]] = {}
    for row in agent_rows:
        try:
            slug_value = str(row.profile_slug or "").strip()
            if not slug_value:
                raise ValueError("empty profile_slug")
        except Exception as exc:  # noqa: BLE001 - a broken row must not stop others
            had_fatal_error = True
            state.setdefault("errors", []).append(
                {
                    "key": f"agent:{getattr(row, 'id', 'unknown')}",
                    "code": type(exc).__name__,
                }
            )
            _write_state(state)
            continue
        by_agent.setdefault(slug_value, []).append(row)
    for slug, rows in by_agent.items():
        try:
            from src.datasets import access

            group_key = f"agent:{slug}"
            migrated_keys = state.get("migrated", {})
            stored_id = (
                state.get("dataset_keys", {}).get(group_key)
                if isinstance(state.get("dataset_keys"), dict)
                else None
            )
            already_created = bool(stored_id) or any(
                k.startswith(f"agent:{slug}:") for k in migrated_keys
            )
            ds = None
            if stored_id:
                ds = await service.get_dataset(str(stored_id))
            if ds is None:
                linked = await access.linked_agent_datasets(slug, tenant)
                ds = next((d for d in linked if d.name == f"Documenti di {slug}"), None)
            if ds is None:
                if already_created:
                    # The admin deleted the migrated dataset: never recreate it
                    # empty on a resumed/interrupted run.
                    continue
                ds = await service.create_dataset(
                    tenant_id=tenant,
                    name=f"Documenti di {slug}",
                    description=f"Documenti migrati dall'agente {slug}",
                    created_by="migration",
                    kind="library",
                    slug=f"documenti-{slug}"[: service.SLUG_MAX],
                )
                state["datasets"] = int(state.get("datasets", 0)) + 1
                state["dataset_keys"][group_key] = ds.id
                _write_state(state)
            else:
                state["dataset_keys"][group_key] = ds.id
            # Linking is retried independently: a link error must not prevent
            # documents from being copied/migrated, and the next run retries it.
            try:
                current_ids = [
                    d.id for d in await service.list_agent_datasets(slug, tenant)
                ]
                if ds.id not in current_ids:
                    await service.set_agent_datasets(
                        slug,
                        [*current_ids, ds.id],
                        tenant_id=tenant,
                        created_by="migration",
                    )
            except Exception as exc:  # noqa: BLE001
                had_fatal_error = True
                logger.exception("migration link of agent %s failed", slug)
                state.setdefault("errors", []).append(
                    {
                        "key": f"agent:{slug}:link",
                        "code": type(exc).__name__,
                    }
                )
                _write_state(state)
            base = _legacy_agent_base(slug)
            for row in rows:
                key = f"agent:{slug}:{getattr(row, 'id', 'unknown')}"
                try:
                    source_original = base / "docs" / row.stored_name
                    source_derived = base / "derived" / "docs" / row.derived_slug
                    outcome = await _migrate_one(
                        ds,
                        row,
                        source_original=source_original,
                        source_derived=source_derived,
                        ext=extension(row.stored_name) or extension(row.original_name),
                        key=key,
                        state=state,
                    )
                    if outcome == "migrated":
                        state["documents_migrated"] = (
                            int(state.get("documents_migrated", 0)) + 1
                        )
                except Exception as exc:  # noqa: BLE001 - one row must not block others
                    had_fatal_error = True
                    logger.exception("migration of legacy row %s failed", key)
                    state.setdefault("errors", []).append(
                        {"key": key, "code": type(exc).__name__}
                    )
                _write_state(state)
        except Exception as exc:  # noqa: BLE001 - one agent must not stop others
            had_fatal_error = True
            logger.exception("migration of agent %s failed", slug)
            state.setdefault("errors", []).append(
                {"key": f"agent:{slug}", "code": type(exc).__name__}
            )
            _write_state(state)

    # --- projects ---------------------------------------------------------------
    by_project: Dict[int, List[ProjectDocument]] = {}
    for row in project_rows:
        try:
            project_value = int(row.project_id)
            if project_value <= 0:
                raise ValueError("invalid project_id")
        except Exception as exc:  # noqa: BLE001 - a broken row must not stop others
            had_fatal_error = True
            state.setdefault("errors", []).append(
                {
                    "key": f"project:{getattr(row, 'id', 'unknown')}",
                    "code": type(exc).__name__,
                }
            )
            _write_state(state)
            continue
        by_project.setdefault(project_value, []).append(row)
    for project_id, rows in by_project.items():
        try:
            async with get_async_session_maker()() as session:
                project = await session.get(Project, project_id)
            if project is None:
                state.setdefault("errors", []).append(
                    {"key": f"project:{project_id}", "code": "project_not_found"}
                )
                continue
            existing = await service.dataset_for_project(project_id)
            group_key = f"project:{project_id}"
            migrated_keys = state.get("migrated", {})
            already_created = bool(state.get("dataset_keys", {}).get(group_key)) or any(
                k.startswith(f"project:{project_id}:") for k in migrated_keys
            )
            if existing is None:
                if already_created:
                    continue
                ds = await service.ensure_project_dataset(
                    project, created_by="migration"
                )
                state["datasets"] = int(state.get("datasets", 0)) + 1
                state["dataset_keys"][group_key] = ds.id
                _write_state(state)
            else:
                ds = existing
                state["dataset_keys"][group_key] = ds.id
            base = _legacy_project_base(project.slug)
            for row in rows:
                key = f"project:{project_id}:{getattr(row, 'id', 'unknown')}"
                try:
                    source_original = base / "docs" / row.stored_name
                    source_derived = base / "derived" / "docs" / row.derived_slug
                    outcome = await _migrate_one(
                        ds,
                        row,
                        source_original=source_original,
                        source_derived=source_derived,
                        ext=extension(row.stored_name) or extension(row.original_name),
                        key=key,
                        state=state,
                    )
                    if outcome == "migrated":
                        state["documents_migrated"] = (
                            int(state.get("documents_migrated", 0)) + 1
                        )
                except Exception as exc:  # noqa: BLE001 - one row must not block others
                    had_fatal_error = True
                    logger.exception("migration of legacy row %s failed", key)
                    state.setdefault("errors", []).append(
                        {"key": key, "code": type(exc).__name__}
                    )
                _write_state(state)
        except Exception as exc:  # noqa: BLE001
            had_fatal_error = True
            logger.exception("migration of project %s failed", project_id)
            state.setdefault("errors", []).append(
                {"key": f"project:{project_id}", "code": type(exc).__name__}
            )
            _write_state(state)

    state["finished"] = not had_fatal_error
    _write_state(state)
    logger.info(
        "Legacy documents migration finished: migrated=%s failed=%s missing=%s",
        state.get("documents_migrated"),
        state.get("documents_failed"),
        state.get("documents_missing_source"),
    )
    return state


async def migration_status() -> Dict[str, Any]:
    """Summary for the admin banner (migrated, failed, missing config/embedding)."""
    state = read_migration_state()
    embedding_missing = False
    try:
        from src.datasets.embeddings import (
            current_settings_profile,
            external_configured,
        )

        embedding_missing = external_configured() and not (
            os.getenv("AION_EMBEDDING_URL") and os.getenv("AION_EMBEDDING_MODEL")
        )
        _ = current_settings_profile()
    except Exception:  # noqa: BLE001
        pass
    return {
        "finished": bool(state.get("finished", True)),
        "started_at": state.get("started_at"),
        "updated_at": state.get("updated_at"),
        "documents_migrated": int(state.get("documents_migrated", 0) or 0),
        "documents_failed": int(state.get("documents_failed", 0) or 0),
        "documents_missing_source": int(state.get("documents_missing_source", 0) or 0),
        "datasets": int(state.get("datasets", 0) or 0),
        "errors": (state.get("errors") or [])[-20:],
        "configuration_missing": bool(embedding_missing),
    }
