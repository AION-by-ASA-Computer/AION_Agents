"""Execute scheduled jobs headless (no SSE).

Each run is a regular chat turn of the job's creator, in the job's own
conversation (``session_mode`` fixed) or a new one per run. A project job
(``project_id``, projects phase 5) first re-checks that its creator may still
run it (``src.projects.automations``): if not, the job is paused with a
readable ``skipped`` run instead of running. Its conversations are created
with ``project_id`` set, so they live in ``data/projects/<slug>/sessions/``,
get the project context and appear among the creator's chats of the project.

This module owns what is specific to jobs (lookup, locks, project access, run
history, rescheduling); the turn itself is run by
``src/runtime/headless_turn.py``.
"""

from __future__ import annotations

import asyncio
import logging
import os
import uuid
from typing import Any, Dict, Optional

from src.identity import sanitize_user_id
from src.runtime import cron_db
from src.runtime.headless_turn import (
    HeadlessTurnResult,
    ensure_conversation,
    run_headless_turn,
)


logger = logging.getLogger("aion.cron_runner")

_JOB_LOCKS: Dict[str, asyncio.Lock] = {}
_PREVIEW_MAX = 4000


def _preview_max() -> int:
    try:
        return max(
            500, int(os.getenv("AION_CRON_PREVIEW_MAX_CHARS", str(_PREVIEW_MAX)))
        )
    except ValueError:
        return _PREVIEW_MAX


def _job_lock(job_id: str) -> asyncio.Lock:
    if job_id not in _JOB_LOCKS:
        _JOB_LOCKS[job_id] = asyncio.Lock()
    return _JOB_LOCKS[job_id]


async def _ensure_conversation(
    *,
    conversation_id: str,
    user_id: str,
    tenant_id: str,
    profile_slug: str,
    job: Dict[str, Any],
) -> None:
    """Prepare the conversation of a run of ``job``: its title, metadata and
    project scope (see ``headless_turn.ensure_conversation``, which raises
    ``PermissionError`` for a foreign or out-of-scope conversation)."""
    job_name = (job.get("name") or "").strip() or f"Cron {conversation_id[:8]}"
    await ensure_conversation(
        conversation_id=conversation_id,
        user_id=user_id,
        tenant_id=tenant_id,
        profile_slug=profile_slug,
        title=job_name,
        metadata={
            "source": "scheduled_job",
            "cron_job_id": job.get("job_id"),
            "cron_job_name": job_name,
        },
        # ``scheduled_jobs.sql_query_project`` is ignored since projects phase 4;
        # the project of a run comes only from ``scheduled_jobs.project_id``.
        project_id=job.get("project_id"),
        project_slug=(job.get("project_slug") or "").strip() or None,
        # Titles of older runs ("Cron: ...") follow the job name.
        replaceable_title_prefix="Cron:",
    )


async def resolve_session_for_run(job: Dict[str, Any]) -> str:
    mode = (job.get("session_mode") or "fixed").strip().lower()
    if mode == "new":
        return str(uuid.uuid4())
    sid = (job.get("session_id") or "").strip()
    if sid:
        return sid
    sid = str(uuid.uuid4())
    await cron_db.set_job_session_id(job["job_id"], sid)
    return sid


async def execute_job(job_id: str, *, trigger: str = "scheduler") -> Dict[str, Any]:
    """Run one scheduled job; returns run summary dict."""
    job = await cron_db.get_job(job_id)
    if not job:
        return {"ok": False, "error": "job_not_found", "job_id": job_id}
    if not job.get("enabled") and trigger == "scheduler":
        return {"ok": False, "error": "job_disabled", "job_id": job_id}

    # Project job: the creator must still have the project and the
    # ``schedules`` permission (also for manual triggers), else pause it.
    if job.get("project_id") is not None:
        from src.projects.automations import job_denial_reason, pause_for

        reason = await job_denial_reason(job)
        if reason:
            await pause_for(job_id, reason, record_run=True)
            return {"ok": False, "error": reason, "job_id": job_id}

    lock = _job_lock(job_id)
    if lock.locked():
        logger.info("cron skip overlap job_id=%s", job_id[:8])
        return {"ok": False, "error": "already_running", "job_id": job_id}

    async with lock:
        if await cron_db.has_running_run(job_id):
            return {"ok": False, "error": "already_running", "job_id": job_id}

        user_id = sanitize_user_id(job.get("user_id"))
        tenant_id = (job.get("tenant_id") or "default").strip() or "default"
        profile = (job.get("profile_slug") or "generic_assistant").strip()
        conversation_id = await resolve_session_for_run(job)

        try:
            await _ensure_conversation(
                conversation_id=conversation_id,
                user_id=user_id,
                tenant_id=tenant_id,
                profile_slug=profile,
                job=job,
            )
        except PermissionError as exc:
            code = str(exc) or "session_not_owned"
            logger.warning("cron job_id=%s refused: %s", job_id[:8], code)
            return {"ok": False, "error": code, "job_id": job_id}

        run_id = await cron_db.insert_run_start(
            job_id,
            session_id=conversation_id,
            conversation_id=conversation_id,
        )

        prompt = (job.get("prompt") or "").strip()
        if trigger != "scheduler":
            prompt = f"[Manual cron trigger ({trigger})]\n\n{prompt}"

        async def record_outcome(result: HeadlessTurnResult) -> None:
            # Shielded: the run row and the next fire time must be written even
            # when the turn is being cancelled.
            preview = result.text[: _preview_max()] if result.text else None
            await asyncio.shield(
                cron_db.finish_run(
                    run_id,
                    status=result.status,
                    error_message=result.error,
                    assistant_preview=preview,
                )
            )
            if job.get("enabled"):
                await asyncio.shield(cron_db.bump_next_run_after_fire(job_id))

        result = await run_headless_turn(
            conversation_id=conversation_id,
            user_id=user_id,
            tenant_id=tenant_id,
            profile=profile,
            prompt=prompt,
            message_source="scheduled_trigger",
            agent_mode=job.get("agent_mode") or "normal",
            on_finish=record_outcome,
            log_label=f"cron job_id={job_id}",
        )

        return {
            "ok": result.status == "success",
            "job_id": job_id,
            "run_id": run_id,
            "status": result.status,
            "session_id": conversation_id,
            "conversation_id": conversation_id,
            "error": result.error,
        }
