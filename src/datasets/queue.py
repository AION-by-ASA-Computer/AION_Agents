"""Persistent dataset job queue (plan §6.8 / §8.2).

Jobs live in ``dataset_jobs`` and survive restarts. ``claim_next`` takes one
job with a short transaction (``UPDATE ... WHERE status='queued'``), leases it
for a few minutes and increments ``attempts``; the worker heartbeats the lease
while the job runs. Retryable failures are requeued with exponential backoff
``2^attempts`` minutes; permanent ones fail immediately. The worker also picks
jobs round-robin across datasets so a bulk upload cannot starve others.
"""

from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set

from sqlalchemy import and_, delete, or_, select, update

from src.data.engine import get_async_session_maker
from src.data.ids import new_uuid7_str
from src.data.models import DatasetJob

logger = logging.getLogger("aion.datasets.queue")

JOB_TYPES = (
    "extract_archive",
    "parse",
    "index",
    "delete_document",
    "delete_dataset",
    "reindex",
    "reconcile",
)
STATUS_QUEUED = "queued"
STATUS_RUNNING = "running"
STATUS_SUCCEEDED = "succeeded"
STATUS_FAILED = "failed"
STATUS_CANCELLED = "cancelled"
DEFAULT_MAX_ATTEMPTS = 5


def _now() -> datetime:
    return datetime.now(timezone.utc)


def lease_seconds() -> int:
    try:
        return max(30, int(os.getenv("AION_DATASET_JOB_LEASE_SEC", "180")))
    except ValueError:
        return 180


def _tenant(tenant_id: Optional[str] = None) -> str:
    return (
        tenant_id or os.getenv("AION_DEFAULT_TENANT_ID") or "default"
    ).strip() or "default"


async def enqueue(
    *,
    dataset_id: Optional[str],
    job_type: str,
    tenant_id: Optional[str] = None,
    document_id: Optional[str] = None,
    generation: Optional[int] = None,
    priority: int = 0,
    max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    delay_seconds: float = 0,
    dedupe: bool = True,
    payload: Optional[Dict[str, Any]] = None,
) -> Optional[str]:
    """Create a queued job (deduplicated by type/document/generation).

    Upload/parse/index jobs use a positive priority (interactive uploads go
    before reindexing, which uses -1). Returns the job id, or the existing
    queued job id when deduplicated.
    """
    if job_type not in JOB_TYPES:
        raise ValueError(f"unknown job type: {job_type}")
    now = _now()
    async with get_async_session_maker()() as session:
        if dedupe:
            q = select(DatasetJob).where(
                DatasetJob.type == job_type,
                DatasetJob.status.in_((STATUS_QUEUED, STATUS_RUNNING)),
            )
            if dataset_id is None:
                q = q.where(DatasetJob.dataset_id.is_(None))
            else:
                q = q.where(DatasetJob.dataset_id == dataset_id)
            if document_id is None:
                q = q.where(DatasetJob.document_id.is_(None))
            else:
                q = q.where(DatasetJob.document_id == document_id)
            if generation is None:
                q = q.where(DatasetJob.generation.is_(None))
            else:
                q = q.where(DatasetJob.generation == generation)
            existing = (await session.execute(q.limit(1))).scalars().first()
            if existing is not None and existing.type != "reconcile":
                return existing.id
        job = DatasetJob(
            id=new_uuid7_str(),
            tenant_id=_tenant(tenant_id),
            dataset_id=dataset_id,
            document_id=document_id,
            generation=generation,
            type=job_type,
            status=STATUS_QUEUED,
            priority=int(priority),
            attempts=0,
            max_attempts=max(1, int(max_attempts)),
            next_run_at=now + timedelta(seconds=float(delay_seconds)),
            payload_json=json.dumps(payload) if payload else None,
        )
        session.add(job)
        await session.commit()
        job_id = job.id
    _wake_worker()
    return job_id


def _wake_worker() -> None:
    try:
        from src.datasets import worker as worker_mod

        worker_mod.wake_worker()
    except Exception:  # noqa: BLE001 - worker may not be started (tests/CLI)
        pass


async def claim_next(
    *,
    skip_types: Sequence[str] = (),
    busy_documents: Optional[Set[str]] = None,
    skip_job_ids: Optional[Set[str]] = None,
    prefer_not_dataset: Optional[str] = None,
    lease_sec: Optional[int] = None,
) -> Optional[Dict[str, Any]]:
    """Atomically claim the next due job; ``None`` when none is available.

    Round-robin: among due jobs the first one of a dataset other than the
    previously served one wins, so many files of one dataset do not starve
    another dataset's uploads. Jobs of a busy document (another job running on
    the same document) are skipped to avoid parse/delete races.
    """
    now = _now()
    lease = int(lease_sec or lease_seconds())
    busy = busy_documents or set()
    skip_ids = skip_job_ids or set()
    for _ in range(5):
        async with get_async_session_maker()() as session:
            q = (
                select(DatasetJob)
                .where(
                    DatasetJob.status == STATUS_QUEUED,
                    or_(
                        DatasetJob.next_run_at.is_(None), DatasetJob.next_run_at <= now
                    ),
                )
                .order_by(
                    DatasetJob.priority.desc(),
                    DatasetJob.next_run_at.asc(),
                    DatasetJob.created_at.asc(),
                    DatasetJob.id.asc(),
                )
                .limit(200)
            )
            if skip_types:
                q = q.where(DatasetJob.type.not_in(tuple(skip_types)))
            candidates = list((await session.execute(q)).scalars().all())
            if not candidates:
                return None
            filtered = [
                j
                for j in candidates
                if not (j.document_id and j.document_id in busy)
                and j.id not in skip_ids
            ]
            if not filtered:
                return None
            chosen = next(
                (
                    j
                    for j in filtered
                    if j.dataset_id and j.dataset_id != prefer_not_dataset
                ),
                filtered[0],
            )
            res = await session.execute(
                update(DatasetJob)
                .where(DatasetJob.id == chosen.id, DatasetJob.status == STATUS_QUEUED)
                .values(
                    status=STATUS_RUNNING,
                    attempts=DatasetJob.attempts + 1,
                    lease_until=now + timedelta(seconds=lease),
                    heartbeat_at=now,
                    stage="starting",
                )
            )
            await session.commit()
            if (res.rowcount or 0) == 0:
                continue
            row = await session.get(DatasetJob, chosen.id)
            if row is None:
                continue
            return job_out(row)
    return None


async def heartbeat(
    job_id: str,
    *,
    progress_done: Optional[int] = None,
    progress_total: Optional[int] = None,
    stage: Optional[str] = None,
) -> bool:
    """Extend the lease of a running job (also records progress)."""
    now = _now()
    values: Dict[str, Any] = {
        "heartbeat_at": now,
        "lease_until": now + timedelta(seconds=lease_seconds()),
    }
    if progress_done is not None:
        values["progress_done"] = int(progress_done)
    if progress_total is not None:
        values["progress_total"] = int(progress_total)
    if stage is not None:
        values["stage"] = stage
    async with get_async_session_maker()() as session:
        res = await session.execute(
            update(DatasetJob)
            .where(DatasetJob.id == job_id, DatasetJob.status == STATUS_RUNNING)
            .values(**values)
        )
        await session.commit()
        return bool(res.rowcount)


async def complete(job_id: str, *, stage: Optional[str] = None) -> None:
    """Mark a job succeeded."""
    now = _now()
    async with get_async_session_maker()() as session:
        await session.execute(
            update(DatasetJob)
            .where(DatasetJob.id == job_id, DatasetJob.status == STATUS_RUNNING)
            .values(
                status=STATUS_SUCCEEDED,
                finished_at=now,
                lease_until=None,
                heartbeat_at=now,
                stage=stage or "done",
                error_code=None,
                error_message=None,
            )
        )
        await session.commit()


def _mark_resume_payload(raw: Optional[str]) -> str:
    """Merge ``{"resume": true}`` into a job payload (parse resume after restart)."""
    try:
        data = json.loads(raw) if raw else {}
        if not isinstance(data, dict):
            data = {}
    except ValueError:
        data = {}
    data["resume"] = True
    return json.dumps(data, ensure_ascii=False)


async def fail(
    job_id: str,
    error_code: str,
    error_message: Optional[str] = None,
    *,
    retryable: bool = False,
    backoff_minutes: Optional[int] = None,
) -> str:
    """Record a failure. Returns the new status (``queued`` or ``failed``).

    Retryable failures are requeued with ``2^attempts`` minutes of delay
    until ``max_attempts`` is reached (plan §8.2.5).
    """
    now = _now()
    async with get_async_session_maker()() as session:
        job = await session.get(DatasetJob, job_id)
        if job is None:
            return STATUS_CANCELLED
        if job.status != STATUS_RUNNING:
            return job.status
        job.error_code = (error_code or "job_failed")[:64]
        job.error_message = (error_message or "")[:2000] or None
        if retryable and job.attempts < job.max_attempts:
            delay = (
                int(backoff_minutes)
                if backoff_minutes is not None
                else int(2 ** max(1, job.attempts))
            )
            job.status = STATUS_QUEUED
            job.next_run_at = now + timedelta(minutes=delay)
            job.lease_until = None
            job.heartbeat_at = now
            job.stage = "retry_wait"
            if job.type == "parse":
                # A retryable parse failure (timeout / transient OCR) resumes
                # from the pages already written instead of re-OCRing them.
                job.payload_json = _mark_resume_payload(job.payload_json)
            await session.commit()
            _wake_worker()
            return STATUS_QUEUED
        job.status = STATUS_FAILED
        job.finished_at = now
        job.lease_until = None
        job.heartbeat_at = now
        job.stage = "failed"
        await session.commit()
        return STATUS_FAILED


async def cancel(job_id: str) -> bool:
    """Cancel a queued job (or mark a running one cancelled)."""
    async with get_async_session_maker()() as session:
        job = await session.get(DatasetJob, job_id)
        if job is None or job.status in (
            STATUS_SUCCEEDED,
            STATUS_FAILED,
            STATUS_CANCELLED,
        ):
            return False
        job.status = STATUS_CANCELLED
        job.finished_at = _now()
        job.lease_until = None
        job.stage = "cancelled"
        await session.commit()
    return True


async def cancel_for_document(
    document_id: str,
    *,
    types: Optional[Iterable[str]] = None,
    exclude_job_id: Optional[str] = None,
) -> int:
    """Cancel queued jobs of a document (e.g. document deleted while queued)."""
    async with get_async_session_maker()() as session:
        q = select(DatasetJob).where(
            DatasetJob.document_id == document_id,
            DatasetJob.status == STATUS_QUEUED,
        )
        if types:
            q = q.where(DatasetJob.type.in_(tuple(types)))
        if exclude_job_id:
            q = q.where(DatasetJob.id != exclude_job_id)
        rows = list((await session.execute(q)).scalars().all())
        now = _now()
        for row in rows:
            row.status = STATUS_CANCELLED
            row.finished_at = now
            row.stage = "cancelled"
        await session.commit()
        return len(rows)


async def cancel_for_dataset(
    dataset_id: str, *, exclude_job_id: Optional[str] = None
) -> int:
    """Cancel queued jobs of a dataset (dataset deleted / generation cancelled)."""
    async with get_async_session_maker()() as session:
        q = select(DatasetJob).where(
            DatasetJob.dataset_id == dataset_id,
            DatasetJob.status == STATUS_QUEUED,
        )
        if exclude_job_id:
            q = q.where(DatasetJob.id != exclude_job_id)
        rows = list((await session.execute(q)).scalars().all())
        now = _now()
        for row in rows:
            row.status = STATUS_CANCELLED
            row.finished_at = now
            row.stage = "cancelled"
        await session.commit()
        return len(rows)


async def requeue_running_at_startup() -> int:
    """Return every ``running`` job to ``queued`` after a restart (plan §8.2.6).

    Parse jobs are marked with ``resume: true`` in their payload so the worker
    keeps the pages already extracted and the child parser skips them instead
    of restarting from page 1 (no repeated OCR on a long PDF).
    """
    now = _now()
    async with get_async_session_maker()() as session:
        rows = list(
            (
                await session.execute(
                    select(DatasetJob).where(DatasetJob.status == STATUS_RUNNING)
                )
            )
            .scalars()
            .all()
        )
        for row in rows:
            row.status = STATUS_QUEUED
            row.lease_until = None
            row.heartbeat_at = None
            row.next_run_at = now
            row.stage = "requeued"
            if row.type == "parse":
                row.payload_json = _mark_resume_payload(row.payload_json)
        await session.commit()
        return len(rows)


async def list_jobs(
    dataset_id: Optional[str] = None,
    *,
    status: Optional[str] = None,
    limit: int = 100,
) -> List[Dict[str, Any]]:
    """Recent jobs (newest first) for the admin queue panel."""
    async with get_async_session_maker()() as session:
        q = select(DatasetJob).order_by(
            DatasetJob.created_at.desc(), DatasetJob.id.desc()
        )
        if dataset_id is not None:
            q = q.where(DatasetJob.dataset_id == dataset_id)
        if status:
            q = q.where(DatasetJob.status == status)
        rows = list((await session.execute(q.limit(limit))).scalars().all())
    return [job_out(j) for j in rows]


async def cancel_orphan_jobs() -> int:
    """Cancel jobs whose document/dataset no longer exists (storage reconcile)."""
    from src.data.models import Dataset, DatasetDocument

    async with get_async_session_maker()() as session:
        dataset_ids = set((await session.execute(select(Dataset.id))).scalars().all())
        doc_ids = set(
            (await session.execute(select(DatasetDocument.id))).scalars().all()
        )
        rows = list(
            (
                await session.execute(
                    select(DatasetJob).where(DatasetJob.status == STATUS_QUEUED)
                )
            )
            .scalars()
            .all()
        )
        now = _now()
        n = 0
        for job in rows:
            if job.dataset_id and job.dataset_id not in dataset_ids:
                job.status = STATUS_CANCELLED
                job.finished_at = now
                n += 1
            elif job.document_id and job.document_id not in doc_ids:
                job.status = STATUS_CANCELLED
                job.finished_at = now
                n += 1
        if n:
            await session.commit()
        return n


def job_out(job: DatasetJob) -> Dict[str, Any]:
    """API/tool shape of a job row."""
    try:
        payload = json.loads(job.payload_json) if job.payload_json else None
    except ValueError:
        payload = None
    return {
        "id": job.id,
        "dataset_id": job.dataset_id,
        "document_id": job.document_id,
        "generation": job.generation,
        "type": job.type,
        "status": job.status,
        "priority": job.priority,
        "attempts": job.attempts,
        "max_attempts": job.max_attempts,
        "next_run_at": job.next_run_at,
        "lease_until": job.lease_until,
        "heartbeat_at": job.heartbeat_at,
        "progress_done": job.progress_done,
        "progress_total": job.progress_total,
        "stage": job.stage,
        "error_code": job.error_code,
        "error_message": job.error_message,
        "payload": payload,
        "created_at": job.created_at,
        "finished_at": job.finished_at,
    }
