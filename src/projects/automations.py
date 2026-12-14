"""Automations (scheduled jobs) inside project workspaces (projects phase 5).

A scheduled job is personal (``scheduled_jobs.project_id`` NULL) or belongs to
one project. Personal jobs are managed from the chat-ui sidebar page
"Automazioni"; project jobs from the "Automazioni" tab of the project side
panel, or by the agent in a project chat. In both cases the job is private to
its creator and runs as the creator (profile, credentials, personal SQL
queries); a project job also gets the project context (its chats live in
``data/projects/<slug>/sessions/``, with ``SOUL.md``, documents and the project
memory), because its conversations are created with ``project_id`` set.

Rule for a project job, checked at creation, on resume and before every run::

    chat feature "schedules"  AND  access to the project
    (super-admin, or chat feature "projects" AND member / owner)

When the rule stops holding (the creator left or was removed from the
project, lost a permission, the project was archived) the job is paused by
the system with a ``pause_reason`` the UI explains; it is not deleted, so it
can be resumed if the access comes back. Deleting the project deletes its
jobs. This module is the single place for those rules: the cron API, the
agent tools, the runner and ``src.projects.service`` call it.
"""

from __future__ import annotations

import logging
import os
from typing import List, Optional

from src.data.models import Project
from src.runtime import cron_db

logger = logging.getLogger("aion.projects.automations")

# Readable messages stored on the ``skipped`` run when the runner pauses a job
# (the run history is the place where the user looks for "why did it stop").
_PAUSE_MESSAGES = {
    cron_db.PAUSE_PROJECT_ACCESS_LOST: (
        "Paused: the creator no longer has access to the project of this job "
        "(left the project, was removed, or lost the 'Progetti' permission)."
    ),
    cron_db.PAUSE_SCHEDULES_NOT_ALLOWED: (
        "Paused: the creator no longer has the 'Job pianificati' chat permission."
    ),
}


class ProjectJobDenied(PermissionError):
    """Creating / resuming a project job is not allowed; ``code`` is the
    stable reason (``project_not_found`` or a ``cron_db.PAUSE_*`` code)."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def _tenant(tenant_id: Optional[str] = None) -> str:
    t = (tenant_id or os.getenv("AION_DEFAULT_TENANT_ID") or "default").strip()
    return t or "default"


async def denial_reason(
    user_key: Optional[str], project: Optional[Project]
) -> Optional[str]:
    """Why ``user_key`` (chat identifier or ``users.id``) may not run a job of
    ``project`` (``None`` = allowed).

    Order matters only for the message: the project access first (it covers
    leaving / removal / the ``projects`` permission), then ``schedules``.
    """
    from src.access.policy import FEATURE_SCHEDULES, can_use_feature
    from src.access.principal import load_principal_for
    from src.projects import service

    if project is None or project.archived_at is not None:
        return cron_db.PAUSE_PROJECT_ACCESS_LOST
    principal = await load_principal_for(user_key, project.tenant_id or _tenant())
    if not await service.can_access(principal, project):
        return cron_db.PAUSE_PROJECT_ACCESS_LOST
    if not can_use_feature(principal, FEATURE_SCHEDULES):
        return cron_db.PAUSE_SCHEDULES_NOT_ALLOWED
    return None


async def project_for_new_job(
    user_key: str, slug: str, tenant_id: Optional[str] = None
) -> Project:
    """The project a new job of ``user_key`` goes into, after the access rule.

    Raises :class:`ProjectJobDenied`: ``project_not_found`` when the project
    does not exist or the caller cannot enter it (its existence is not
    revealed), ``schedules_not_allowed`` without the ``schedules`` feature.
    """
    from src.projects import service

    project = await service.get_project(slug=slug, tenant_id=_tenant(tenant_id))
    reason = await denial_reason(user_key, project)
    if reason == cron_db.PAUSE_PROJECT_ACCESS_LOST or project is None:
        raise ProjectJobDenied("project_not_found")
    if reason:
        raise ProjectJobDenied(reason)
    return project


async def job_denial_reason(job: dict) -> Optional[str]:
    """``denial_reason`` for an existing job dict (``None`` for personal jobs:
    they keep their pre-phase-5 behaviour)."""
    pid = job.get("project_id")
    if pid is None:
        return None
    from src.projects import service

    project = await service.get_project(int(pid))
    return await denial_reason(job.get("user_id"), project)


async def pause_for(job_id: str, reason: str, *, record_run: bool) -> None:
    """Pause a job because of ``reason`` and take it off the scheduler.
    ``record_run`` adds a ``skipped`` run with the readable message (runner)."""
    from src.runtime.cron_scheduler import unregister_job

    await cron_db.pause_job(job_id, reason=reason)
    await unregister_job(job_id)
    if record_run:
        await cron_db.record_skipped_run(
            job_id, error_message=_PAUSE_MESSAGES.get(reason, f"Paused: {reason}")
        )
    logger.info("scheduled job %s paused: %s", job_id[:8], reason)


async def _job_user_keys(user_row_id: str) -> List[str]:
    """Values ``scheduled_jobs.user_id`` may hold for a ``users.id``: the
    jobs store the sanitized chat identifier (``effective_user_id``); the raw
    identifier and the row id are included for older / API-key rows."""
    from src.data.engine import get_async_session_maker
    from src.data.models import User
    from src.identity import sanitize_user_id

    keys = {user_row_id}
    async with get_async_session_maker()() as session:
        user = await session.get(User, user_row_id)
    if user is not None and user.identifier:
        keys.add(user.identifier)
        keys.add(sanitize_user_id(user.identifier))
    return sorted(k for k in keys if k)


async def pause_member_jobs(project_id: int, user_row_id: str) -> List[str]:
    """Pause the enabled jobs a user has in a project (called when they leave
    or are removed). Disabled jobs are left as they are. Never raises: the
    membership change already happened, and the runner re-checks anyway."""
    paused: List[str] = []
    try:
        ids = await cron_db.project_job_ids(
            project_id, user_ids=await _job_user_keys(user_row_id)
        )
        for job_id in ids:
            job = await cron_db.get_job(job_id)
            if job and job.get("enabled"):
                await pause_for(
                    job_id, cron_db.PAUSE_PROJECT_ACCESS_LOST, record_run=False
                )
                paused.append(job_id)
    except Exception as exc:  # pragma: no cover - defensive
        logger.warning("pausing jobs of project %s failed: %s", project_id, exc)
    return paused


async def delete_project_jobs(project_id: int) -> List[str]:
    """Delete every job of a project (project deletion) and unregister them."""
    from src.runtime.cron_scheduler import unregister_job

    ids = await cron_db.delete_project_jobs(project_id)
    for job_id in ids:
        try:
            await unregister_job(job_id)
        except Exception as exc:  # pragma: no cover - defensive
            logger.debug("unregister %s failed: %s", job_id[:8], exc)
    return ids
