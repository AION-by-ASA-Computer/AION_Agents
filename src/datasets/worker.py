"""In-process dataset worker: persistent jobs, parse child processes, indexing.

Started/stopped from the FastAPI lifespan (``src/api/main.py``). One worker
lives in the backend process (``--workers 1``): the queue stays in the DB, so
a future external worker could take over without changing the model (D8).

Responsibilities:
- claim jobs round-robin across datasets (uploads before reindexing);
- run parsing and ZIP extraction in child processes with a timeout and
  cancellation (document deleted/shutdown), parsing concurrency from
  ``dataset_settings.parse_concurrency``;
- index documents into Qdrant (dense + BM25, deterministic point ids) and drive
  blue/green generation swaps;
- delete documents/datasets; startup reconciliation; retry classification.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from sqlalchemy import delete, select

from src.data.engine import get_async_session_maker
from src.data.models import (
    AgentDataset,
    Dataset,
    DatasetDocument,
    DatasetDocumentIndex,
    DatasetIndexGeneration,
    DatasetJob,
    DatasetPage,
)
from src.datasets import chunking, queue, storage, vector_store
from src.datasets import errors as E
from src.datasets.embeddings import (
    EmbeddingError,
    EmbeddingProfile,
    embed_texts,
    same_model,
)
from src.datasets.indexes import (
    ensure_generation_ready,
    ensure_initial_generation,
    finalize_generation_if_complete,
    generation_profile,
    reconcile_state,
    start_reindex,
)
from src.datasets.settings import get_settings, max_input_tokens
from src.datasets.sparse import sparse_embed

logger = logging.getLogger("aion.datasets.worker")

_REPO_ROOT = Path(__file__).resolve().parents[2]
_POLL_SEC = 0.2


class JobError(RuntimeError):
    """A job failure with a stable code and retryability flag."""

    def __init__(
        self, code: str, message: Optional[str] = None, *, retryable: bool = False
    ):
        super().__init__(message or code)
        self.code = code
        self.message = (message or code)[:2000]
        self.retryable = retryable


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _parse_timeout() -> float:
    try:
        return max(10.0, float(os.getenv("AION_DATASET_PARSE_TIMEOUT_SEC", "3600")))
    except ValueError:
        return 3600.0


def _archive_timeout() -> float:
    try:
        return max(10.0, float(os.getenv("AION_DATASET_ARCHIVE_TIMEOUT_SEC", "1800")))
    except ValueError:
        return 1800.0


# --- child process runner -------------------------------------------------------------

_PROCS: Dict[Any, "subprocess.Popen[str]"] = {}
_CANCELLED: Set[Any] = set()


def _kill(proc: "subprocess.Popen[str]") -> None:
    try:
        proc.kill()
        proc.wait(timeout=10)
    except Exception:  # noqa: BLE001
        pass


async def run_parse_child(
    argv: List[str],
    *,
    key: Any,
    timeout: float,
    on_progress=None,
    env_extra: Optional[Dict[str, str]] = None,
) -> Optional[Dict[str, Any]]:
    """Run ``parse_child`` and return its ``result`` message.

    ``on_progress(done, total)`` is awaited when the child reports progress.
    Returns ``None`` when the run was cancelled (document deleted/cancelled);
    raises ``JobError`` on timeout/crash. The child's stdout JSON protocol is
    read on a thread; stderr tail is kept only for crash diagnostics.
    """
    proc = subprocess.Popen(
        argv,
        cwd=str(_REPO_ROOT),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        env={**os.environ, **(env_extra or {})} if env_extra else None,
    )
    _PROCS[key] = proc
    state: Dict[str, Any] = {"done": None, "total": None, "result": None}
    stderr_tail: List[str] = []

    def _read_stdout() -> None:
        for line in proc.stdout:  # type: ignore[union-attr]
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if not isinstance(msg, dict):
                continue
            if msg.get("event") == "progress":
                state["total"] = int(msg.get("total") or 0) or None
                state["done"] = int(msg.get("done") or 0)
            elif msg.get("event") == "result":
                state["result"] = msg

    def _read_stderr() -> None:
        for line in proc.stderr:  # type: ignore[union-attr]
            stderr_tail.append(line.rstrip())
            del stderr_tail[:-20]

    readers = [
        threading.Thread(target=_read_stdout, daemon=True),
        threading.Thread(target=_read_stderr, daemon=True),
    ]
    for t in readers:
        t.start()
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    saved_done: Optional[int] = None
    timed_out = False
    try:
        while proc.poll() is None:
            if key in _CANCELLED:
                await asyncio.to_thread(_kill, proc)
                break
            if loop.time() > deadline:
                timed_out = True
                await asyncio.to_thread(_kill, proc)
                break
            if state["done"] is not None and state["done"] != saved_done:
                saved_done = state["done"]
                if on_progress is not None:
                    await on_progress(state["done"], state["total"])
            await asyncio.sleep(_POLL_SEC)
        await asyncio.to_thread(lambda: [t.join(timeout=5) for t in readers])
    finally:
        _PROCS.pop(key, None)
    if key in _CANCELLED:
        _CANCELLED.discard(key)
        return None
    if timed_out:
        raise JobError("parse_timeout", f"stopped after {timeout:.0f}s", retryable=True)
    msg = state["result"]
    if msg is not None:
        return msg
    detail = stderr_tail[-1] if stderr_tail else ""
    raise JobError(
        "parse_failed",
        f"worker_crashed: exit {proc.returncode} {detail}".strip(),
        retryable=True,
    )


def cancel_children_for_document(document_id: str) -> None:
    """Kill a running parse child of a document (document deleted)."""
    for key, proc in list(_PROCS.items()):
        if (
            isinstance(key, tuple)
            and len(key) == 2
            and key[0] == "doc"
            and key[1] == document_id
        ):
            _CANCELLED.add(key)
            _kill(proc)


def shutdown_children() -> None:
    """Kill every running child (API shutdown; jobs requeued at next start)."""
    for key, proc in list(_PROCS.items()):
        _CANCELLED.add(key)
        _kill(proc)


async def cancel_document(document_id: str) -> None:
    """Cancel queued jobs and running child of a document (service helper)."""
    await queue.cancel_for_document(document_id)
    cancel_children_for_document(document_id)


# --- DB helpers -----------------------------------------------------------------------


async def _finalize_dataset_generations(dataset_id: str) -> None:
    """Refresh/activate active+building generations after a non-indexing outcome
    (parse failure, stored_only) so a dataset is not stuck in ``building``."""
    async with get_async_session_maker()() as session:
        gens = (
            (
                await session.execute(
                    select(DatasetIndexGeneration.generation).where(
                        DatasetIndexGeneration.dataset_id == dataset_id,
                        DatasetIndexGeneration.status.in_(("active", "building")),
                    )
                )
            )
            .scalars()
            .all()
        )
    for gen_num in gens:
        try:
            await finalize_generation_if_complete(dataset_id, int(gen_num))
        except Exception as exc:  # noqa: BLE001 - best effort
            logger.debug("finalize generation %s failed: %s", gen_num, exc)


async def _get_doc(doc_id: Optional[str]) -> Optional[DatasetDocument]:
    if not doc_id:
        return None
    async with get_async_session_maker()() as session:
        return await session.get(DatasetDocument, doc_id)


async def _get_dataset(
    ds_id: Optional[str], include_deleted: bool = False
) -> Optional[Dataset]:
    if not ds_id:
        return None
    async with get_async_session_maker()() as session:
        ds = await session.get(Dataset, ds_id)
    if ds is None:
        return None
    if ds.deleted_at is not None and not include_deleted:
        return None
    return ds


async def _set_doc(doc_id: str, **fields: Any) -> None:
    async with get_async_session_maker()() as session:
        row = await session.get(DatasetDocument, doc_id)
        if row is None:
            return
        for key, value in fields.items():
            setattr(row, key, value)
        await session.commit()


async def _touch_doc_progress(doc_id: str, done: int, total: Optional[int]) -> None:
    async with get_async_session_maker()() as session:
        row = await session.get(DatasetDocument, doc_id)
        if row is not None and row.status == "parsing":
            row.pages_done = int(done)
            await session.commit()


async def _sync_pages(doc: DatasetDocument, manifest: Dict[str, Any]) -> None:
    """Replace ``dataset_pages`` rows of the document's current version."""
    async with get_async_session_maker()() as session:
        await session.execute(
            delete(DatasetPage).where(
                DatasetPage.document_id == doc.id,
                DatasetPage.version == int(doc.version or 1),
            )
        )
        for item in manifest.get("pages") or []:
            session.add(
                DatasetPage(
                    document_id=doc.id,
                    version=int(doc.version or 1),
                    page_no=int(item.get("page_no") or 0),
                    kind=str(item.get("kind") or "text")[:16],
                    status=str(item.get("status") or "empty")[:16],
                    char_count=int(item.get("char_count") or 0),
                    section=(
                        str(item.get("section"))[:512] if item.get("section") else None
                    ),
                )
            )
        await session.commit()


def _retryable_parse_code(code: Optional[str]) -> bool:
    return code in (
        "parse_timeout",
        "office_timeout",
        "ocr_failed",
        "office_unavailable",
        "parse_failed_retryable",
    )


def _msg_retryable(exc: EmbeddingError) -> bool:
    return bool(exc.retryable)


# --- job handlers ---------------------------------------------------------------------


async def handle_parse(job: Dict[str, Any]) -> None:
    """Parse one document in the child process, sync pages, enqueue indexing."""
    from src.datasets import service
    from src.datasets.parsers.base import detect_kind, extension
    from src.datasets.parsers import office as _office  # noqa: F401

    doc_id = job.get("document_id")
    doc = await _get_doc(doc_id)
    dataset = await _get_dataset(job.get("dataset_id"))
    if doc is None or dataset is None or doc.status == "deleting":
        return
    version = int(doc.version or 1)
    original = storage.original_path(dataset.id, doc.id, doc.stored_name)
    if not original.is_file():
        await _set_doc(
            doc.id,
            status="failed",
            error_code="file_missing",
            error_message="original file is missing on disk",
            parsed_at=_now(),
        )
        raise JobError(
            "file_missing", "original file is missing on disk", retryable=False
        )
    resume = bool((job.get("payload") or {}).get("resume"))
    doc_fields = {
        "status": "parsing",
        "error_code": None,
        "error_message": None,
        "warning": None,
    }
    if not resume:
        # Fresh parse / explicit retry: discard any previous pages. On a
        # startup resume (plan §8.2.6) the pages already written stay on disk
        # and the child parser skips those page numbers.
        doc_fields.update({"pages_done": 0, "pages_failed": None})
    await _set_doc(doc.id, **doc_fields)
    if not resume:
        storage.delete_document_version_derived(dataset.id, doc.id, version)
    derived = storage.derived_dir(dataset.id, doc.id, version)
    derived.mkdir(parents=True, exist_ok=True)
    limits = await get_settings(dataset.tenant_id)
    argv = [
        sys.executable,
        "-u",
        "-m",
        "src.datasets.parse_child",
        "--mode",
        "parse",
        "--src",
        str(original),
        "--out",
        str(derived),
        "--filename",
        doc.original_name,
        "--language",
        dataset.language or "it",
        "--max-pages",
        str(limits.max_pages_per_document),
    ]
    if resume:
        argv.append("--resume")
    key = ("doc", doc.id)

    async def _progress(done: int, total: Optional[int]) -> None:
        await queue.heartbeat(
            job["id"], progress_done=done, progress_total=total or 0, stage="parsing"
        )
        await _touch_doc_progress(doc.id, done, total)

    # Custom OCR endpoint of this dataset (if set) is passed to the child via
    # an environment variable, never on the argv (keeps the API key out of ps).
    from src.datasets import model_settings as _model_settings

    child_env = await _model_settings.parse_child_env(dataset.id)
    result = await run_parse_child(
        argv,
        key=key,
        timeout=_parse_timeout(),
        on_progress=_progress,
        env_extra=child_env,
    )
    # Re-check: document may have been deleted/cancelled/replaced meanwhile.
    doc = await _get_doc(doc.id)
    if doc is None or doc.status == "deleting":
        return
    if int(doc.version or 1) != version:
        # Stale parse of an older version: the new version has its own job.
        return
    if result is None:
        return
    status = result.get("status") or "failed"
    if status == "failed":
        code = str(result.get("error_code") or "parse_failed")
        message = str(result.get("error_message") or code)[:2000]
        await _set_doc(
            doc.id,
            status="failed",
            error_code=code[:64],
            error_message=message,
            parsed_at=_now(),
            pages_done=0,
        )
        raise JobError(code, message, retryable=_retryable_parse_code(code))
    manifest = await service.read_manifest(dataset.id, doc.id, version) or {}
    manifest["status"] = manifest.get("status") or status
    await _sync_pages(doc, manifest)
    parser = str(result.get("parser") or manifest.get("parser") or "text")[:64]
    page_count = int(manifest.get("page_count") or len(manifest.get("pages") or []))
    pages_failed = int(manifest.get("pages_failed") or 0)
    warning = result.get("warning") or manifest.get("warning")
    await _set_doc(
        doc.id,
        parser=parser,
        parser_version=str(manifest.get("parser_version") or "1")[:32],
        page_count=page_count,
        pages_done=page_count,
        pages_failed=pages_failed,
        warning=(str(warning)[:2000] if warning else None),
        parsed_at=_now(),
    )
    # Email/MSG attachments become child documents in a subfolder.
    attachments = manifest.get("attachments") or []
    if attachments:
        child_folder = service.storage.join_folder(
            doc.folder_path, Path(doc.original_name).stem or "allegati"
        )
        for att in attachments[:200]:
            rel = str(att.get("path") or "")
            src = derived / rel
            if not rel or not src.is_file():
                continue
            try:
                await service.create_staged_document(
                    dataset,
                    src_path=src,
                    filename=str(att.get("name") or src.name),
                    folder_path=child_folder,
                    mime=att.get("mime"),
                    uploaded_by=doc.uploaded_by,
                    on_conflict="rename",
                    priority=10,
                    enqueue_job=True,
                )
            except Exception as exc:  # noqa: BLE001 - one bad attachment must not lose the mail
                logger.warning("attachment of %s skipped: %s", doc.id, exc)
    if status == "stored_only":
        await _set_doc(
            doc.id,
            status="stored_only",
            pages_done=0,
            error_code=None,
            error_message=None,
        )
        await _finalize_dataset_generations(dataset.id)
        return
    # Parsed text: index into the active generation and any building ones
    # (uploads during a reindex are indexed in both, plan §11.3.3).
    await _set_doc(doc.id, status="indexing", error_code=None, error_message=None)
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
        try:
            gen0 = await ensure_initial_generation(
                dataset, created_by=job.get("tenant_id")
            )
            gens = [gen0]
        except Exception as exc:  # noqa: BLE001
            logger.warning("no generation for dataset %s: %s", dataset.id, exc)
    for gen in gens:
        await queue.enqueue(
            dataset_id=dataset.id,
            document_id=doc.id,
            generation=gen.generation,
            job_type="index",
            tenant_id=dataset.tenant_id,
            priority=8,
            dedupe=False,
        )


async def handle_extract_archive(job: Dict[str, Any]) -> None:
    """Extract a ZIP in the child, create child documents, delete archive row."""
    from src.datasets import service
    from src.datasets.parsers.base import extension

    doc = await _get_doc(job.get("document_id"))
    dataset = await _get_dataset(job.get("dataset_id"))
    if doc is None or dataset is None or doc.status == "deleting":
        return
    version = int(doc.version or 1)
    original = storage.original_path(dataset.id, doc.id, doc.stored_name)
    if not original.is_file():
        await _set_doc(
            doc.id,
            status="failed",
            error_code="file_missing",
            error_message="missing file",
        )
        raise JobError("file_missing", "original file is missing", retryable=False)
    await _set_doc(
        doc.id,
        status="parsing",
        error_code=None,
        error_message=None,
        warning=None,
        pages_done=0,
    )
    storage.delete_document_version_derived(dataset.id, doc.id, version)
    derived = storage.derived_dir(dataset.id, doc.id, version)
    derived.mkdir(parents=True, exist_ok=True)
    limits = await get_settings(dataset.tenant_id)
    count, used = await service.usage(dataset.id)
    # The archive document itself disappears after success: don't count it.
    effective_count = max(0, count - 1)
    effective_used = max(0, used - int(doc.size_bytes or 0))
    max_files = min(
        limits.max_archive_files,
        max(0, limits.max_documents_per_dataset - effective_count),
    )
    remaining_bytes = max(0, limits.max_dataset_mb * service.MB - effective_used)
    max_unpacked_mb = min(
        limits.max_archive_unpacked_mb,
        max(0, remaining_bytes // service.MB) or 0,
    )
    if max_files <= 0 or remaining_bytes <= 0:
        await _set_doc(
            doc.id,
            status="failed",
            error_code=E.ERR_ARCHIVE_LIMIT,
            error_message="dataset document/space limit reached",
            parsed_at=_now(),
        )
        raise JobError(E.ERR_ARCHIVE_LIMIT, "dataset limits reached", retryable=False)
    if max_unpacked_mb <= 0:
        max_unpacked_mb = 1
    payload = job.get("payload")
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except ValueError:
            payload = {}
    if not isinstance(payload, dict):
        payload = {}
    on_conflict = payload.get("on_conflict", "rename")
    argv = [
        sys.executable,
        "-u",
        "-m",
        "src.datasets.parse_child",
        "--mode",
        "extract_archive",
        "--src",
        str(original),
        "--out",
        str(derived),
        "--filename",
        doc.original_name,
        "--archive-max-files",
        str(max_files),
        "--archive-max-unpacked-mb",
        str(max_unpacked_mb),
        "--archive-max-file-mb",
        str(limits.max_file_mb),
    ]

    async def _progress(done: int, total: Optional[int]) -> None:
        await queue.heartbeat(
            job["id"], progress_done=done, progress_total=total or 0, stage="extracting"
        )

    result = await run_parse_child(
        argv, key=("doc", doc.id), timeout=_archive_timeout(), on_progress=_progress
    )
    doc = await _get_doc(doc.id)
    if doc is None or doc.status == "deleting":
        return
    if result is None:
        return
    if result.get("status") == "failed":
        code = str(result.get("error_code") or "archive_corrupt")
        message = str(result.get("error_message") or code)[:2000]
        await _set_doc(
            doc.id,
            status="failed",
            error_code=code[:64],
            error_message=message,
            parsed_at=_now(),
        )
        raise JobError(code, message, retryable=False)
    manifest = await service.read_manifest(dataset.id, doc.id, version) or {}
    entries = list(manifest.get("entries") or [])
    # All-or-nothing pre-validation of the document/space limits.
    total_new_bytes = sum(int(e.get("size") or 0) for e in entries)
    if effective_count + len(entries) > limits.max_documents_per_dataset:
        code = E.ERR_ARCHIVE_LIMIT
        await _set_doc(
            doc.id, status="failed", error_code=code, error_message="too many documents"
        )
        raise JobError(code, "archive exceeds document limit", retryable=False)
    if effective_used + total_new_bytes > limits.max_dataset_mb * service.MB:
        code = E.ERR_ARCHIVE_LIMIT
        await _set_doc(
            doc.id,
            status="failed",
            error_code=code,
            error_message="dataset storage limit",
        )
        raise JobError(code, "archive exceeds dataset storage", retryable=False)
    created_new: List[str] = []
    snapshots: Dict[str, Tuple[Dict[str, Any], Optional[Path]]] = {}
    final_docs: Dict[str, Tuple[DatasetDocument, Dict[str, Any], bool]] = {}
    rollback_tmp = tempfile.TemporaryDirectory(prefix="aion-zip-rollback-")
    rollback_dir = Path(rollback_tmp.name)
    try:
        try:
            for entry in entries:
                src = derived / str(entry.get("path") or "")
                if not src.is_file():
                    continue
                folder = service.archive_child_folder(
                    doc.folder_path,
                    doc.original_name,
                    str(entry.get("folder") or ""),
                )
                filename = str(entry.get("name") or src.name)
                existing = None
                if on_conflict == "replace":
                    existing = await service.archive_existing_document(
                        dataset.id, folder, filename
                    )
                    if (
                        existing is not None
                        and existing.id not in created_new
                        and existing.id not in snapshots
                    ):
                        snap = await service.snapshot_document_fields(existing.id)
                        if snap is not None:
                            orig = storage.original_path(
                                dataset.id, existing.id, existing.stored_name
                            )
                            backup: Optional[Path] = None
                            if orig.is_file():
                                backup = rollback_dir / f"{existing.id}.orig"
                                shutil.copy2(orig, backup)
                            snapshots[existing.id] = (snap, backup)
                # Do not enqueue parse jobs until every entry has been staged:
                # a failure on a later entry must be able to roll back earlier
                # replaces without ever waking the parse worker.
                child = await service.create_staged_document(
                    dataset,
                    src_path=src,
                    filename=filename,
                    folder_path=folder,
                    mime=None,
                    uploaded_by=doc.uploaded_by,
                    on_conflict=on_conflict,
                    priority=10,
                    enqueue_job=False,
                    stored_only=bool(entry.get("stored_only")),
                )
                if child.id not in snapshots and child.id not in created_new:
                    created_new.append(child.id)
                replaced = child.id in snapshots
                final_docs[child.id] = (child, entry, replaced)
            # All entries staged successfully: now enqueue parse jobs (a single
            # job for the final version of each document).
            for child, entry, replaced in final_docs.values():
                if bool(entry.get("stored_only")):
                    continue
                if replaced:
                    try:
                        cancel_children_for_document(child.id)
                    except Exception:  # noqa: BLE001
                        pass
                await queue.enqueue(
                    dataset_id=dataset.id,
                    document_id=child.id,
                    job_type="parse",
                    tenant_id=dataset.tenant_id,
                    priority=10,
                    dedupe=not replaced,
                )
        except Exception as exc:  # noqa: BLE001
            logger.exception("archive %s extraction commit failed", doc.id)
            # Restore pre-existing documents replaced by earlier entries and
            # remove only documents created by this archive.
            for doc_id, (snap, backup) in snapshots.items():
                try:
                    await service.restore_document_fields(snap)
                    target = storage.original_path(
                        dataset.id, doc_id, str(snap.get("stored_name") or "")
                    )
                    if backup is not None and backup.is_file():
                        target.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(backup, target)
                    elif target.is_file():
                        target.unlink(missing_ok=True)
                except Exception:  # noqa: BLE001
                    logger.exception("rollback of replaced document %s failed", doc_id)
            for doc_id in created_new:
                try:
                    child = await service.get_document(
                        dataset.id, doc_id, include_deleting=True
                    )
                    if child is not None:
                        await service.delete_document(dataset, child)
                except Exception:  # noqa: BLE001
                    pass
            await _set_doc(
                doc.id,
                status="failed",
                error_code="archive_commit_failed",
                error_message=str(exc)[:500],
                parsed_at=_now(),
            )
            raise JobError("archive_commit_failed", str(exc), retryable=False) from exc
    finally:
        rollback_tmp.cleanup()
    # Success: the archive itself is not kept (plan §8.3).
    storage.delete_document_files(dataset.id, doc.id)
    async with get_async_session_maker()() as session:
        await session.execute(
            delete(DatasetPage).where(DatasetPage.document_id == doc.id)
        )
        await session.execute(
            delete(DatasetDocumentIndex).where(
                DatasetDocumentIndex.document_id == doc.id
            )
        )
        await session.execute(
            delete(DatasetDocument).where(DatasetDocument.id == doc.id)
        )
        await session.commit()


async def handle_index(job: Dict[str, Any]) -> None:
    """Chunk + embed + upsert one document into a generation and finalize."""
    from src.datasets import service

    doc = await _get_doc(job.get("document_id"))
    dataset = await _get_dataset(job.get("dataset_id"))
    if doc is None or dataset is None or doc.status in ("deleting", "stored_only"):
        return
    async with get_async_session_maker()() as session:
        if job.get("generation") is None:
            if dataset.active_generation is not None:
                gen = (
                    (
                        await session.execute(
                            select(DatasetIndexGeneration).where(
                                DatasetIndexGeneration.dataset_id == dataset.id,
                                DatasetIndexGeneration.generation
                                == dataset.active_generation,
                            )
                        )
                    )
                    .scalars()
                    .first()
                )
            else:
                gen = None
        else:
            gen = (
                (
                    await session.execute(
                        select(DatasetIndexGeneration).where(
                            DatasetIndexGeneration.dataset_id == dataset.id,
                            DatasetIndexGeneration.generation == int(job["generation"]),
                        )
                    )
                )
                .scalars()
                .first()
            )
    if gen is None:
        if job.get("generation") is not None:
            return  # cancelled generation
        gen = await ensure_initial_generation(
            dataset, created_by=job.get("tenant_id"), raise_on_error=True
        )
        dataset = await _get_dataset(dataset.id) or dataset
    if gen.status in ("retired", "failed"):
        return
    try:
        gen = await ensure_generation_ready(gen.id, raise_on_error=True)
    except EmbeddingError as exc:
        raise JobError(exc.code, str(exc), retryable=_msg_retryable(exc)) from exc
    except vector_store.VectorStoreUnavailable as exc:
        raise JobError("qdrant_unavailable", str(exc), retryable=True) from exc
    version = int(doc.version or 1)
    page_rows = await service.document_pages(doc.id, version=version)
    page_inputs: List[chunking.PageInput] = []
    for page in page_rows:
        if page.status != "ok":
            continue
        path = storage.page_path(dataset.id, doc.id, page.page_no, version)
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            continue
        if text.strip():
            page_inputs.append(
                chunking.PageInput(
                    page_no=page.page_no,
                    text=text,
                    kind=page.kind,
                    section=page.section,
                )
            )
    if not page_inputs:
        await _record_index_failure(
            job,
            doc,
            gen,
            "pages_missing",
            "no extracted pages to index",
            retryable=False,
        )
        return
    path_label = "/".join(p for p in (doc.folder_path, doc.original_name) if p)
    chunks = chunking.chunk_pages(
        page_inputs,
        chunk_size=gen.chunk_size,
        chunk_overlap=gen.chunk_overlap,
        max_input_tokens=max_input_tokens(gen.provider),
        path_label=path_label,
    )
    if not chunks:
        await _record_index_failure(
            job,
            doc,
            gen,
            "empty_chunks",
            "chunking produced no chunks",
            retryable=False,
        )
        return
    profile = generation_profile(gen)
    # If Settings/custom endpoint still configure the same model, use the
    # current URL/key (a moved endpoint keeps working); otherwise keep the
    # generation's snapshot until an explicit reindex.
    try:
        from src.datasets import model_settings

        current = await model_settings.embedding_profile_for_dataset(dataset)
        if same_model(current, profile):
            profile = EmbeddingProfile(
                provider=current.provider,
                base_url=current.base_url,
                model=profile.model,
                api_key=current.api_key,
                dimension=profile.dimension or current.dimension,
                allow_private=current.allow_private,
            )
    except Exception:  # noqa: BLE001 - fall back to generation snapshot
        pass
    try:
        dense_vectors = await embed_texts([c.embed_text for c in chunks], profile)
    except EmbeddingError as exc:
        await _record_index_failure(
            job, doc, gen, exc.code, str(exc), retryable=_msg_retryable(exc)
        )
        raise JobError(exc.code, str(exc), retryable=_msg_retryable(exc)) from exc
    try:
        sparse_vectors = await sparse_embed(
            [c.embed_text for c in chunks], gen.language or "it"
        )
    except Exception as exc:  # noqa: BLE001
        await _record_index_failure(
            job, doc, gen, "sparse_failed", str(exc), retryable=True
        )
        raise JobError("sparse_failed", str(exc), retryable=True) from exc
    try:
        await vector_store.ensure_collection(gen.collection, gen.dimension)
        points: List[Dict[str, Any]] = []
        for idx, (chunk, dense, sparse) in enumerate(
            zip(chunks, dense_vectors, sparse_vectors)
        ):
            points.append(
                {
                    "id": vector_store.point_id(doc.id, gen.generation, idx),
                    "dense": dense,
                    "sparse": sparse,
                    "payload": {
                        "tenant_id": dataset.tenant_id,
                        "dataset_id": dataset.id,
                        "generation": int(gen.generation),
                        "document_id": doc.id,
                        "version": version,
                        "chunk_index": idx,
                        "page_start": chunk.page_start,
                        "page_end": chunk.page_end,
                        "file_name": doc.original_name,
                        "folder_path": doc.folder_path or "",
                        "section": chunk.section or "",
                        "text": chunk.text,
                    },
                }
            )
        batch = 128
        for i in range(0, len(points), batch):
            await vector_store.upsert_points(
                gen.collection, points[i : i + batch], wait=True
            )
            await queue.heartbeat(
                job["id"],
                progress_done=min(len(points), i + batch),
                progress_total=len(points),
                stage="indexing",
            )
        await vector_store.delete_document_old_versions(
            gen.collection,
            dataset_id=dataset.id,
            generation=gen.generation,
            document_id=doc.id,
            keep_version=version,
        )
    except vector_store.VectorStoreUnavailable as exc:
        await _record_index_failure(
            job, doc, gen, "qdrant_unavailable", str(exc), retryable=True
        )
        raise JobError("qdrant_unavailable", str(exc), retryable=True) from exc
    async with get_async_session_maker()() as session:
        row = (
            (
                await session.execute(
                    select(DatasetDocumentIndex).where(
                        DatasetDocumentIndex.document_id == doc.id,
                        DatasetDocumentIndex.generation == int(gen.generation),
                    )
                )
            )
            .scalars()
            .first()
        )
        if row is None:
            row = DatasetDocumentIndex(
                document_id=doc.id, generation=int(gen.generation)
            )
            session.add(row)
        row.status = "indexed"
        row.chunk_count = len(points)
        row.indexed_version = version
        row.indexed_at = _now()
        row.error = None
        await session.commit()
    # Update document status when this generation is (or is about to become)
    # the active one; a building generation during reindex leaves it untouched.
    async with get_async_session_maker()() as session:
        fresh_ds = await session.get(Dataset, dataset.id)
        fresh_doc = await session.get(DatasetDocument, doc.id)
    is_active = fresh_ds is not None and (
        fresh_ds.active_generation in (None, int(gen.generation))
    )
    if fresh_doc is not None and is_active and fresh_doc.version == version:
        failed_pages = int(fresh_doc.pages_failed or 0)
        if failed_pages > 0:
            await _set_doc(
                doc.id,
                status="partial",
                error_code="partial_pages",
                error_message=f"{failed_pages} page(s) failed",
            )
        else:
            await _set_doc(doc.id, status="ready", error_code=None, error_message=None)
    if fresh_ds is not None:
        await finalize_generation_if_complete(fresh_ds.id, int(gen.generation))


async def _record_index_failure(
    job: Dict[str, Any],
    doc: DatasetDocument,
    gen: DatasetIndexGeneration,
    code: str,
    message: str,
    *,
    retryable: bool,
) -> None:
    """Persist failure state of a document index row (retryable or final)."""
    async with get_async_session_maker()() as session:
        row = (
            (
                await session.execute(
                    select(DatasetDocumentIndex).where(
                        DatasetDocumentIndex.document_id == doc.id,
                        DatasetDocumentIndex.generation == int(gen.generation),
                    )
                )
            )
            .scalars()
            .first()
        )
        if row is None:
            row = DatasetDocumentIndex(
                document_id=doc.id, generation=int(gen.generation)
            )
            session.add(row)
        # Keep status pending while the queue will retry; failed only on the
        # final attempt (the worker calls this again when exhausting attempts).
        row.status = "pending" if retryable else "failed"
        row.indexed_version = int(doc.version or 1)
        row.error = f"{code}: {message}"[:2000]
        await session.commit()
    if not retryable:
        async with get_async_session_maker()() as session:
            ds = await session.get(Dataset, gen.dataset_id)
            doc_row = await session.get(DatasetDocument, doc.id)
            if (
                doc_row is not None
                and int(doc_row.version or 1) == int(doc.version or 1)
                and ds is not None
                and ds.active_generation in (None, int(gen.generation))
            ):
                doc_row.status = "failed"
                doc_row.error_code = code[:64]
                doc_row.error_message = message[:2000]
                await session.commit()
        await finalize_generation_if_complete(gen.dataset_id, int(gen.generation))


async def handle_delete_document(job: Dict[str, Any]) -> None:
    doc_id = job.get("document_id")
    ds_id = job.get("dataset_id")
    dataset = await _get_dataset(ds_id, include_deleted=True)
    if dataset is not None:
        async with get_async_session_maker()() as session:
            gens = list(
                (
                    await session.execute(
                        select(DatasetIndexGeneration).where(
                            DatasetIndexGeneration.dataset_id == dataset.id
                        )
                    )
                )
                .scalars()
                .all()
            )
        try:
            for gen in gens:
                if gen.dimension > 0:
                    await vector_store.delete_document(
                        gen.collection,
                        dataset_id=dataset.id,
                        generation=gen.generation,
                        document_id=doc_id,
                    )
        except vector_store.VectorStoreUnavailable as exc:
            raise JobError("qdrant_unavailable", str(exc), retryable=True) from exc
        storage.delete_document_files(dataset.id, doc_id)
    async with get_async_session_maker()() as session:
        await session.execute(
            delete(DatasetPage).where(DatasetPage.document_id == doc_id)
        )
        await session.execute(
            delete(DatasetDocumentIndex).where(
                DatasetDocumentIndex.document_id == doc_id
            )
        )
        await session.execute(
            delete(DatasetDocument).where(DatasetDocument.id == doc_id)
        )
        await session.commit()
    await queue.cancel_for_document(doc_id, exclude_job_id=job["id"])
    if dataset is not None:
        for gen in gens:
            await finalize_generation_if_complete(dataset.id, gen.generation)


async def handle_delete_dataset(job: Dict[str, Any]) -> None:
    ds_id = job.get("dataset_id")
    dataset = await _get_dataset(ds_id, include_deleted=True)
    if dataset is None:
        return
    async with get_async_session_maker()() as session:
        gens = list(
            (
                await session.execute(
                    select(DatasetIndexGeneration).where(
                        DatasetIndexGeneration.dataset_id == dataset.id
                    )
                )
            )
            .scalars()
            .all()
        )
        doc_ids = list(
            (
                await session.execute(
                    select(DatasetDocument.id).where(
                        DatasetDocument.dataset_id == dataset.id
                    )
                )
            )
            .scalars()
            .all()
        )
    try:
        for collection in {g.collection for g in gens if g.dimension > 0}:
            await vector_store.delete_dataset(collection, dataset_id=dataset.id)
    except vector_store.VectorStoreUnavailable as exc:
        raise JobError("qdrant_unavailable", str(exc), retryable=True) from exc
    storage.delete_dataset_dir(dataset.id)
    async with get_async_session_maker()() as session:
        if doc_ids:
            await session.execute(
                delete(DatasetPage).where(DatasetPage.document_id.in_(doc_ids))
            )
            await session.execute(
                delete(DatasetDocumentIndex).where(
                    DatasetDocumentIndex.document_id.in_(doc_ids)
                )
            )
        await session.execute(
            delete(DatasetDocument).where(DatasetDocument.dataset_id == dataset.id)
        )
        await session.execute(
            delete(DatasetIndexGeneration).where(
                DatasetIndexGeneration.dataset_id == dataset.id
            )
        )
        await session.execute(
            delete(AgentDataset).where(AgentDataset.dataset_id == dataset.id)
        )
        from src.data.models import DatasetModelSettings

        await session.execute(
            delete(DatasetModelSettings).where(
                DatasetModelSettings.dataset_id == dataset.id
            )
        )
        await session.execute(
            delete(DatasetJob).where(DatasetJob.dataset_id == dataset.id)
        )
        await session.execute(delete(Dataset).where(Dataset.id == dataset.id))
        await session.commit()


async def handle_reindex(job: Dict[str, Any]) -> None:
    dataset = await _get_dataset(job.get("dataset_id"))
    if dataset is None:
        return
    gen_num = job.get("generation")
    if gen_num is None:
        return
    async with get_async_session_maker()() as session:
        gen = (
            (
                await session.execute(
                    select(DatasetIndexGeneration).where(
                        DatasetIndexGeneration.dataset_id == dataset.id,
                        DatasetIndexGeneration.generation == int(gen_num),
                    )
                )
            )
            .scalars()
            .first()
        )
    if gen is None or gen.status != "building":
        return
    try:
        gen = await ensure_generation_ready(gen.id, raise_on_error=True)
    except EmbeddingError as exc:
        raise JobError(exc.code, str(exc), retryable=_msg_retryable(exc)) from exc
    except vector_store.VectorStoreUnavailable as exc:
        raise JobError("qdrant_unavailable", str(exc), retryable=True) from exc
    async with get_async_session_maker()() as session:
        docs = list(
            (
                await session.execute(
                    select(DatasetDocument).where(
                        DatasetDocument.dataset_id == dataset.id,
                        DatasetDocument.status.in_(
                            (
                                "ready",
                                "partial",
                                "failed",
                                "indexing",
                                "queued",
                                "parsing",
                            )
                        ),
                    )
                )
            )
            .scalars()
            .all()
        )
        # Only documents with pages already extracted are indexed by the
        # reindex job; queued/parsing uploads are indexed by their parse job
        # into active + building generations (plan §11.3.3).
        indexed_ids = {
            int(r[0])
            for r in (
                await session.execute(
                    select(DatasetDocumentIndex.generation).where(
                        DatasetDocumentIndex.generation == int(gen_num)
                    )
                )
            ).all()
        }
    count = 0
    for doc in docs:
        if doc.status in ("queued", "parsing"):
            continue
        pages = await service_document_page_count(doc.id, doc.version)
        if pages <= 0:
            continue
        await queue.enqueue(
            dataset_id=dataset.id,
            document_id=doc.id,
            generation=int(gen_num),
            job_type="index",
            tenant_id=dataset.tenant_id,
            priority=-1,
            dedupe=False,
        )
        count += 1
    await queue.heartbeat(
        job["id"], progress_done=count, progress_total=count, stage="reindex_queued"
    )
    await finalize_generation_if_complete(dataset.id, int(gen_num))


async def service_document_page_count(doc_id: str, version: int) -> int:
    async with get_async_session_maker()() as session:
        n = (
            await session.execute(
                select(DatasetPage.id).where(
                    DatasetPage.document_id == doc_id,
                    DatasetPage.version == int(version),
                    DatasetPage.status == "ok",
                )
            )
        ).first()
    return 1 if n is not None else 0


async def handle_reconcile(job: Dict[str, Any]) -> None:
    try:
        res = await reconcile_state()
        logger.info("dataset reconciliation completed: %s", res)
    except RuntimeError as exc:
        if "qdrant_unavailable" in str(exc):
            raise JobError(
                "qdrant_unavailable", "Qdrant unreachable", retryable=True
            ) from exc
        raise


_HANDLERS = {
    "parse": handle_parse,
    "extract_archive": handle_extract_archive,
    "index": handle_index,
    "delete_document": handle_delete_document,
    "delete_dataset": handle_delete_dataset,
    "reindex": handle_reindex,
    "reconcile": handle_reconcile,
}
_PARSE_TYPES = ("parse", "extract_archive")


class DatasetWorker:
    """Async polling worker of the dataset job queue."""

    def __init__(self) -> None:
        self._task: Optional[asyncio.Task] = None
        self._wake: Optional[asyncio.Event] = None
        self._stop = False
        self._tasks: Dict[str, asyncio.Task] = {}
        self._running_meta: Dict[str, Dict[str, Any]] = {}
        self._last_dataset: Optional[str] = None

    def wake(self) -> None:
        if self._wake is not None:
            self._wake.set()

    async def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        self._stop = False
        self._wake = asyncio.Event()
        try:
            n = await queue.requeue_running_at_startup()
            if n:
                logger.info("dataset jobs requeued after restart: %d", n)
        except Exception as exc:  # noqa: BLE001 - table may not exist yet in tests
            logger.warning("dataset queue requeue at startup skipped: %s", exc)
        self._task = asyncio.get_running_loop().create_task(self._run_loop())
        self.wake()

    async def stop(self) -> None:
        self._stop = True
        self.wake()
        shutdown_children()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
            self._task = None
        tasks = list(self._tasks.values())
        for t in tasks:
            t.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._tasks.clear()
        self._running_meta.clear()
        shutdown_children()

    def is_started(self) -> bool:
        return self._task is not None and not self._task.done()

    def active_count(self) -> int:
        return len(self._tasks)

    async def wait_idle(self, timeout: float = 30.0) -> None:
        """Wait until no job is running and no due queued job remains (tests)."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while loop.time() < deadline:
            if self._tasks:
                await asyncio.sleep(0.05)
                continue
            # Check whether a claimable OR currently running job exists; leave
            # future retry_backoff jobs alone. Looking at running jobs avoids a
            # race with the worker claiming a job between the two checks.
            async with get_async_session_maker()() as session:
                now = _now()
                due = (
                    await session.execute(
                        select(DatasetJob.id).where(
                            (DatasetJob.status == "running")
                            | (
                                (DatasetJob.status == "queued")
                                & (
                                    (DatasetJob.next_run_at.is_(None))
                                    | (DatasetJob.next_run_at <= now)
                                )
                            )
                        )
                    )
                ).first()
            if due is None and not self._tasks:
                return
            await asyncio.sleep(0.05)

    async def _run_loop(self) -> None:
        while not self._stop:
            try:
                spawned = await self._spawn_available()
                if spawned:
                    continue
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - loop must never die
                logger.exception("dataset worker loop error")
            if self._wake is not None:
                self._wake.clear()
            try:
                await asyncio.wait_for(
                    self._wake.wait(), timeout=0.5
                ) if self._wake else await asyncio.sleep(0.5)
            except asyncio.TimeoutError:
                pass

    async def _spawn_available(self) -> int:
        spawned = 0
        try:
            settings = await get_settings()
            parse_limit = max(1, int(settings.parse_concurrency))
        except Exception:  # noqa: BLE001
            parse_limit = 2
        skipped_jobs: Set[str] = set()
        while len(self._tasks) < 8:
            parse_active = sum(
                1
                for jid in self._tasks
                if self._running_meta.get(jid, {}).get("type") in _PARSE_TYPES
            )
            skip_types: List[str] = []
            if parse_active >= parse_limit:
                skip_types.extend(_PARSE_TYPES)
            busy_docs = {
                meta.get("document_id")
                for meta in self._running_meta.values()
                if meta.get("document_id")
            }
            busy_delete_ds = {
                meta.get("dataset_id")
                for meta in self._running_meta.values()
                if meta.get("type") == "delete_dataset" and meta.get("dataset_id")
            }
            job = await queue.claim_next(
                skip_types=skip_types,
                busy_documents=busy_docs,
                skip_job_ids=skipped_jobs,
                prefer_not_dataset=self._last_dataset,
            )
            if job is None:
                break
            if (
                job["type"] == "delete_dataset"
                and job.get("dataset_id")
                in {
                    m.get("dataset_id")
                    for m in self._running_meta.values()
                    if m.get("dataset_id")
                }
            ) or (
                job.get("dataset_id")
                and job["type"] != "delete_dataset"
                and job.get("dataset_id") in busy_delete_ds
            ):
                # Put it back and skip it for this scheduling pass: a busy
                # dataset must not block jobs of the other datasets.
                async with get_async_session_maker()() as session:
                    row = await session.get(DatasetJob, job["id"])
                    if row is not None:
                        row.status = "queued"
                        row.attempts = max(0, int(row.attempts or 1) - 1)
                        row.lease_until = None
                        await session.commit()
                skipped_jobs.add(str(job["id"]))
                continue
            if job.get("dataset_id"):
                self._last_dataset = job["dataset_id"]
            task = asyncio.get_running_loop().create_task(self._run_job(job))
            self._tasks[job["id"]] = task
            self._running_meta[job["id"]] = job
            spawned += 1
        return spawned

    async def _run_job(self, job: Dict[str, Any]) -> None:
        import time as _time

        job_id = job["id"]
        handler = _HANDLERS.get(job["type"])
        hb_task: Optional[asyncio.Task] = None
        started = _time.monotonic()

        async def _hb() -> None:
            while True:
                await asyncio.sleep(20)
                try:
                    await queue.heartbeat(job_id)
                except Exception:  # noqa: BLE001
                    pass

        try:
            if handler is None:
                raise JobError(
                    "unknown_job", f"unknown job type {job['type']}", retryable=False
                )
            hb_task = asyncio.get_running_loop().create_task(_hb())
            await handler(job)
            await queue.complete(job_id)
            logger.info(
                "dataset job %s type=%s dataset=%s document=%s status=succeeded duration_ms=%d",
                job_id,
                job["type"],
                job.get("dataset_id"),
                job.get("document_id"),
                int((_time.monotonic() - started) * 1000),
            )
        except asyncio.CancelledError:
            # Worker shutting down: leave the job running in DB so the next
            # startup requeues it (plan §8.2.6).
            raise
        except JobError as exc:
            final_status = await queue.fail(
                job_id, exc.code, exc.message, retryable=exc.retryable
            )
            if exc.retryable and final_status == "queued":
                # Record the error on the document while the queue waits.
                await self._record_retry_error(job, exc.code, exc.message)
            else:
                await self._on_final_failure(job, exc.code, exc.message)
            logger.warning(
                "dataset job %s type=%s dataset=%s document=%s status=%s code=%s duration_ms=%d",
                job_id,
                job["type"],
                job.get("dataset_id"),
                job.get("document_id"),
                final_status,
                exc.code,
                int((_time.monotonic() - started) * 1000),
            )
        except Exception as exc:  # noqa: BLE001 - unexpected bug: retry then fail
            logger.exception("dataset job %s (%s) crashed", job_id, job["type"])
            code = "internal_error"
            message = f"{type(exc).__name__}: {exc}"[:2000]
            final_status = await queue.fail(job_id, code, message, retryable=True)
            if final_status == "failed":
                await self._on_final_failure(job, code, message)
            else:
                await self._record_retry_error(job, code, message)
        finally:
            if hb_task is not None:
                hb_task.cancel()
            self._tasks.pop(job_id, None)
            self._running_meta.pop(job_id, None)
            self.wake()

    async def _record_retry_error(
        self, job: Dict[str, Any], code: str, message: str
    ) -> None:
        doc_id = job.get("document_id")
        if not doc_id or job["type"] not in ("parse", "extract_archive", "index"):
            return
        doc = await _get_doc(doc_id)
        if doc is None or doc.status in ("deleting", "failed", "stored_only"):
            return
        await _set_doc(doc_id, error_code=code[:64], error_message=message[:2000])

    async def _on_final_failure(
        self, job: Dict[str, Any], code: str, message: str
    ) -> None:
        doc_id = job.get("document_id")
        if not doc_id:
            return
        doc = await _get_doc(doc_id)
        if doc is None or doc.status in ("deleting", "stored_only"):
            return
        job_type = job["type"]
        if job_type in ("parse", "extract_archive"):
            await _set_doc(
                doc_id,
                status="failed",
                error_code=code[:64],
                error_message=message[:2000],
                parsed_at=_now(),
            )
            if job.get("dataset_id"):
                await _finalize_dataset_generations(str(job["dataset_id"]))
        elif job_type == "index":
            # Mark the document failed only if the failed generation is the
            # active one; a failed building generation is confirmed by admin.
            ds = await _get_dataset(job.get("dataset_id"))
            gen_num = job.get("generation")
            is_active = ds is not None and (
                ds.active_generation is None
                or gen_num is None
                or int(gen_num) == int(ds.active_generation)
            )
            if is_active:
                await _set_doc(
                    doc_id,
                    status="failed",
                    error_code=code[:64],
                    error_message=message[:2000],
                )
            if gen_num is not None:
                async with get_async_session_maker()() as session:
                    row = (
                        (
                            await session.execute(
                                select(DatasetDocumentIndex).where(
                                    DatasetDocumentIndex.document_id == doc_id,
                                    DatasetDocumentIndex.generation == int(gen_num),
                                )
                            )
                        )
                        .scalars()
                        .first()
                    )
                    if row is None:
                        row = DatasetDocumentIndex(
                            document_id=doc_id, generation=int(gen_num)
                        )
                        session.add(row)
                    row.status = "failed"
                    row.error = f"{code}: {message}"[:2000]
                    row.indexed_version = int(doc.version or 1)
                    await session.commit()
                if ds is not None:
                    await finalize_generation_if_complete(ds.id, int(gen_num))


# --- module-level singleton API -------------------------------------------------------

_worker: Optional[DatasetWorker] = None


def get_worker() -> DatasetWorker:
    global _worker
    if _worker is None:
        _worker = DatasetWorker()
    return _worker


async def start_worker() -> None:
    from src.datasets.service import datasets_enabled

    if not datasets_enabled():
        logger.info("Datasets disabled (AION_DATASETS_ENABLED=0): worker not started")
        return
    worker = get_worker()
    await worker.start()
    # Startup reconciliation is a persistent job (retried if Qdrant is down).
    try:
        await queue.enqueue(
            dataset_id=None,
            job_type="reconcile",
            priority=-10,
            max_attempts=10,
            dedupe=False,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("could not enqueue startup reconcile: %s", exc)


async def stop_worker() -> None:
    global _worker
    if _worker is not None:
        await _worker.stop()


def wake_worker() -> None:
    global _worker
    if _worker is not None:
        _worker.wake()


async def wait_idle(timeout: float = 30.0) -> None:
    global _worker
    if _worker is not None:
        await _worker.wait_idle(timeout)
