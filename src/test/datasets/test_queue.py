"""Dataset job queue: dedupe, lease, heartbeat, backoff, restart, round-robin."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from src.test.datasets.helpers import dataset_env


@pytest.mark.anyio
async def test_enqueue_dedupe_and_claim_lease(monkeypatch, tmp_path):
    """Queued jobs are deduplicated per document/type/generation; claiming
    leases one job atomically and increments attempts."""
    from src.datasets import queue, service
    from src.data.engine import get_async_session_maker
    from src.data.models import DatasetJob

    async with dataset_env(monkeypatch, tmp_path) as env:
        ds = await service.create_dataset(name="Queue")
        j1 = await queue.enqueue(dataset_id=ds.id, document_id="d1", job_type="parse")
        j2 = await queue.enqueue(dataset_id=ds.id, document_id="d1", job_type="parse")
        assert j1 == j2
        j3 = await queue.enqueue(dataset_id=ds.id, document_id="d2", job_type="parse")
        assert j3 != j1
        claimed = await queue.claim_next()
        assert claimed is not None and claimed["status"] == "running"
        assert claimed["attempts"] == 1 and claimed["lease_until"] is not None
        # Only one job is due/running at a time (second stays queued for claim).
        claimed2 = await queue.claim_next()
        assert claimed2 is not None and claimed2["id"] != claimed["id"]
        assert await queue.claim_next() is None
        async with get_async_session_maker()() as session:
            assert await session.get(DatasetJob, claimed["id"]) is not None


@pytest.mark.anyio
async def test_heartbeat_progress_and_retry_backoff(monkeypatch, tmp_path):
    """Retryable failures go back to queued with 2^attempts minutes backoff;
    permanent errors or exhausted attempts fail the job."""
    from src.datasets import queue, service
    from src.data.engine import get_async_session_maker
    from src.data.models import DatasetJob

    async with dataset_env(monkeypatch, tmp_path) as env:
        ds = await service.create_dataset(name="Retry")
        jid = await queue.enqueue(
            dataset_id=ds.id, document_id="d1", job_type="parse", max_attempts=2
        )
        job = await queue.claim_next()
        assert job is not None
        await queue.heartbeat(jid, progress_done=1, progress_total=5, stage="parsing")
        async with get_async_session_maker()() as session:
            row = await session.get(DatasetJob, jid)
            assert row.progress_done == 1 and row.progress_total == 5
            assert row.stage == "parsing"
        status = await queue.fail(jid, "embedding_unavailable", "down", retryable=True)
        assert status == "queued"
        async with get_async_session_maker()() as session:
            row = await session.get(DatasetJob, jid)
            assert row.status == "queued" and row.error_code == "embedding_unavailable"
            assert '"resume": true' in (row.payload_json or "")
            now = datetime.now(timezone.utc)
            # 2^1 minutes = 120 s (SQLite returns naive datetimes).
            nxt = row.next_run_at
            delay = (
                nxt - (now.replace(tzinfo=None) if nxt.tzinfo is None else now)
            ).total_seconds()
            assert 60 <= delay <= 180
            row.next_run_at = now
            await session.commit()
        job = await queue.claim_next()
        assert job is not None and job["attempts"] == 2
        # Second retryable failure reaches max_attempts -> failed.
        status = await queue.fail(
            jid, "embedding_unavailable", "still down", retryable=True
        )
        assert status == "failed"
        # Permanent failure fails immediately.
        jid2 = await queue.enqueue(dataset_id=ds.id, document_id="d2", job_type="parse")
        await queue.claim_next()
        assert (
            await queue.fail(jid2, "parse_failed", "corrupt", retryable=False)
            == "failed"
        )


@pytest.mark.anyio
async def test_restart_requeues_running_and_round_robin(monkeypatch, tmp_path):
    """Startup returns running jobs to queued; claims prefer another dataset."""
    from src.datasets import queue, service

    async with dataset_env(monkeypatch, tmp_path) as env:
        ds1 = await service.create_dataset(name="One")
        ds2 = await service.create_dataset(name="Two")
        await queue.enqueue(dataset_id=ds1.id, document_id="a", job_type="parse")
        await queue.enqueue(dataset_id=ds1.id, document_id="b", job_type="parse")
        await queue.enqueue(dataset_id=ds2.id, document_id="c", job_type="parse")
        first = await queue.claim_next()
        assert first["dataset_id"] == ds1.id
        assert await queue.requeue_running_at_startup() == 1
        # Prefer not the previously served dataset -> ds2 wins round-robin.
        second = await queue.claim_next(prefer_not_dataset=ds1.id)
        assert second["dataset_id"] == ds2.id
        # Cancelling queued jobs of a document marks them cancelled.
        jid = await queue.enqueue(dataset_id=ds1.id, document_id="a", job_type="parse")
        assert await queue.cancel_for_document("a") >= 1
        async with __import__(
            "src.data.engine", fromlist=["get_async_session_maker"]
        ).get_async_session_maker()() as session:
            from src.data.models import DatasetJob

            assert (await session.get(DatasetJob, jid)).status == "cancelled"
