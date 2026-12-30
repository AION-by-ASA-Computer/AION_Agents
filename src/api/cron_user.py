"""User-facing scheduled jobs API (chat JWT), mounted at ``/v1/cron-jobs``.

Every job is private to its creator. Two scopes, kept apart (projects
phase 5):

- **personal** jobs (no project): ``GET /v1/cron-jobs`` without ``project``,
  chat-ui sidebar page "Automazioni";
- **project** jobs: ``GET /v1/cron-jobs?project=<slug>`` and
  ``POST`` with ``project_slug``, from the "Automazioni" tab of the project
  panel. They need the ``schedules`` chat feature *and* access to the project
  (``src.projects.automations``), re-checked on resume, run-now and every
  run. A job never changes scope.
"""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, BackgroundTasks, Depends, Header, HTTPException, Query

from src.api.auth_login import ChatAuthIdentity, require_chat_auth
from src.api.chat_features import require_chat_feature
from src.api.cron_schemas import (
    ScheduledJobCreate,
    ScheduledJobListResponse,
    ScheduledJobOut,
    ScheduledJobUpdate,
    ScheduledRunListResponse,
    ScheduledRunOut,
)
from src.api.ownership import assert_conversation_access, effective_user_id
from src.api.profile_access import enforce_profile_access
from src.session_workspace import normalize_session_id
from src.runtime import cron_db
from src.runtime.cron_runner import execute_job
from src.runtime.cron_scheduler import register_job, reschedule_job, unregister_job
from src.runtime.cron_tools import _max_jobs_per_user, cron_tools_enabled
from src.projects.automations import (
    ProjectJobDenied,
    job_denial_reason,
    project_for_new_job,
)

router = APIRouter(prefix="/cron-jobs", tags=["cron-jobs"])


@router.get("/status")
async def cron_jobs_status() -> dict:
    """Public check for chat-ui (no auth): whether scheduled jobs are enabled on this server."""
    enabled = cron_tools_enabled()
    return {
        "cron_enabled": enabled,
        "hint": (
            None
            if enabled
            else "Imposta AION_CRON_ENABLED=1 nel .env del backend e riavvia l'API (uvicorn)."
        ),
    }


def _require_cron() -> None:
    if not cron_tools_enabled():
        raise HTTPException(
            status_code=503, detail="Cron disabled (AION_CRON_ENABLED=0)"
        )


async def _cron_user_id(
    auth: ChatAuthIdentity = Depends(require_chat_auth),
    x_aion_user_id: Optional[str] = Header(None, alias="X-AION-User-Id"),
) -> str:
    if auth.via == "anonymous":
        raise HTTPException(
            status_code=403, detail="Authentication required for scheduled jobs."
        )
    return effective_user_id(auth, header_user_id=x_aion_user_id)


async def _require_owned_session(
    session_id: Optional[str], uid: str, project_id: Optional[int] = None
) -> None:
    """Un job non puo' scrivere nella conversazione di un altro utente, ne'
    in una chat fuori dal suo ambito: una chat di progetto per un job
    personale, o una chat di un altro progetto per un job di progetto
    (``400 session_project_mismatch``; il progetto di una chat non cambia)."""
    sid = (session_id or "").strip()
    if not sid:
        return
    try:
        sid = normalize_session_id(sid)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    await assert_conversation_access(
        sid, uid, allow_missing=True, claim_if_missing=True
    )
    from src.data.engine import get_async_session_maker
    from src.data.models import Conversation

    async with get_async_session_maker()() as session:
        conv = await session.get(Conversation, sid)
    if conv is not None and conv.project_id != project_id:
        raise HTTPException(
            status_code=400, detail={"code": "session_project_mismatch"}
        )


def _denied(exc: ProjectJobDenied) -> HTTPException:
    """``project_not_found`` -> 404 (the project is not revealed), any other
    reason (``schedules_not_allowed``…) -> 403 with the code."""
    status = 404 if exc.code == "project_not_found" else 403
    return HTTPException(status_code=status, detail={"code": exc.code})


async def _require_runnable(job: dict) -> None:
    """Resume / run-now of a project job: the creator must still be allowed
    (``403 project_access_lost`` / ``schedules_not_allowed`` otherwise)."""
    reason = await job_denial_reason(job)
    if reason:
        raise HTTPException(status_code=403, detail={"code": reason})


def _out(d: dict) -> ScheduledJobOut:
    return ScheduledJobOut(**d)


async def _get_owned(job_id: str, user_id: str) -> dict:
    job = await cron_db.get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    if job.get("user_id") != user_id:
        raise HTTPException(status_code=403, detail="Not allowed for this job")
    return job


@router.get(
    "",
    response_model=ScheduledJobListResponse,
    dependencies=[Depends(require_chat_feature("schedules"))],
)
async def list_my_cron_jobs(
    enabled: bool | None = Query(None),
    limit: int = Query(100, ge=1, le=200),
    project: Optional[str] = Query(
        None,
        description="Project slug: the caller's jobs of that project. "
        "Omitted: only the caller's personal jobs.",
    ),
    uid: str = Depends(_cron_user_id),
):
    """The caller's jobs of one scope: personal (default) or one project."""
    _require_cron()
    scope: object = cron_db.PERSONAL
    if project:
        try:
            scope = (await project_for_new_job(uid, project)).id
        except ProjectJobDenied as exc:
            raise _denied(exc) from exc
    jobs = await cron_db.list_jobs(
        user_id=uid, enabled=enabled, project_id=scope, limit=limit
    )
    return ScheduledJobListResponse(jobs=[_out(j) for j in jobs], total=len(jobs))


@router.get(
    "/{job_id}",
    response_model=ScheduledJobOut,
    dependencies=[Depends(require_chat_feature("schedules"))],
)
async def get_my_cron_job(job_id: str, uid: str = Depends(_cron_user_id)):
    _require_cron()
    job = await _get_owned(job_id, uid)
    return _out(job)


@router.post(
    "",
    response_model=ScheduledJobOut,
    dependencies=[Depends(require_chat_feature("schedules"))],
)
async def create_my_cron_job(
    body: ScheduledJobCreate,
    uid: str = Depends(_cron_user_id),
    auth: ChatAuthIdentity = Depends(require_chat_auth),
):
    _require_cron()
    body.profile_slug = await enforce_profile_access(
        auth.user_row_id, body.profile_slug
    )
    # Project job: the caller must be allowed in the project (and have
    # ``schedules``, already required by the route) before anything else.
    project_id: Optional[int] = None
    if (body.project_slug or "").strip():
        try:
            project_id = (await project_for_new_job(uid, body.project_slug)).id
        except ProjectJobDenied as exc:
            raise _denied(exc) from exc
    # The limit counts personal and project jobs together (one budget per user).
    n = await cron_db.count_jobs_for_user(uid)
    if n >= _max_jobs_per_user():
        raise HTTPException(
            status_code=400,
            detail=f"Max scheduled jobs per user ({_max_jobs_per_user()}) reached.",
        )
    await _require_owned_session(body.session_id, uid, project_id)
    try:
        job = await cron_db.create_job(
            user_id=uid,
            name=body.name,
            cron_expression=body.cron_expression,
            prompt=body.prompt,
            profile_slug=body.profile_slug,
            session_mode=body.session_mode,
            session_id=body.session_id,
            project_id=project_id,
            timezone=body.timezone,
            description=body.description,
            enabled=body.enabled,
            agent_mode=body.agent_mode,
            color=body.color,
            created_by="user",
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    if job.get("enabled"):
        await register_job(job["job_id"])
    return _out(job)


@router.patch(
    "/{job_id}",
    response_model=ScheduledJobOut,
    dependencies=[Depends(require_chat_feature("schedules"))],
)
async def patch_my_cron_job(
    job_id: str,
    body: ScheduledJobUpdate,
    uid: str = Depends(_cron_user_id),
    auth: ChatAuthIdentity = Depends(require_chat_auth),
):
    _require_cron()
    job = await _get_owned(job_id, uid)
    patch = body.model_dump(exclude_unset=True)
    if patch.get("enabled") and not job.get("enabled"):
        # Resuming a project job (also one paused by the system) needs the
        # access back; personal jobs resume as before.
        await _require_runnable(job)
    if patch.get("profile_slug"):
        patch["profile_slug"] = await enforce_profile_access(
            auth.user_row_id, patch["profile_slug"]
        )
    if "session_id" in patch:
        await _require_owned_session(
            patch.get("session_id"), uid, job.get("project_id")
        )
    if not patch:
        job = await cron_db.get_job(job_id)
        return _out(job)  # type: ignore[arg-type]
    try:
        updated = await cron_db.update_job(job_id, patch=patch)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    if not updated:
        raise HTTPException(status_code=404, detail="Job not found")
    await reschedule_job(job_id)
    return _out(updated)


@router.delete("/{job_id}", dependencies=[Depends(require_chat_feature("schedules"))])
async def delete_my_cron_job(job_id: str, uid: str = Depends(_cron_user_id)):
    _require_cron()
    await _get_owned(job_id, uid)
    await unregister_job(job_id)
    ok = await cron_db.delete_job(job_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Job not found")
    return {"ok": True, "job_id": job_id}


@router.post(
    "/{job_id}/run-now", dependencies=[Depends(require_chat_feature("schedules"))]
)
async def run_my_cron_job_now(
    job_id: str,
    background_tasks: BackgroundTasks,
    uid: str = Depends(_cron_user_id),
):
    _require_cron()
    job = await _get_owned(job_id, uid)
    await _require_runnable(job)
    background_tasks.add_task(execute_job, job_id, trigger="user")
    return {"ok": True, "job_id": job_id, "status": "running"}


@router.get(
    "/{job_id}/runs",
    response_model=ScheduledRunListResponse,
    dependencies=[Depends(require_chat_feature("schedules"))],
)
async def list_my_cron_job_runs(
    job_id: str,
    limit: int = Query(50, ge=1, le=200),
    uid: str = Depends(_cron_user_id),
):
    _require_cron()
    await _get_owned(job_id, uid)
    runs = await cron_db.list_runs(job_id, limit=limit)
    return ScheduledRunListResponse(runs=[ScheduledRunOut(**r) for r in runs])
