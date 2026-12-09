"""Automations inside project workspaces (``PLAN_projects_phases.md`` phase 5).

Covers ``src/projects/automations.py`` and its callers:
- creating a project job needs the ``projects`` access (member + feature)
  *and* the ``schedules`` chat feature; a project the caller cannot enter is
  answered as "not found";
- personal and project jobs are listed apart (``cron_db.PERSONAL`` vs id);
- leaving / being removed from the project pauses the user's jobs there with
  ``pause_reason = project_access_lost``; resuming is refused while the
  access is missing; deleting the project deletes its jobs;
- the runner pauses a job whose creator lost access (``skipped`` run with a
  readable message) instead of running it, and creates the run's chat inside
  the project (``conversations.project_id`` + project folder binding), while
  refusing a fixed session outside the job's scope;
- the agent tools follow the chat's scope (project chat -> project job).

Reuses the isolated-DB helpers of ``test_access_groups.py``.
"""

from __future__ import annotations

import pytest

from src import session_workspace as sw
from test_access_groups import ANNA, BRUNO, _group, _setup


@pytest.fixture()
def data_dir(monkeypatch, tmp_path):
    """Isolated ``AION_DATA_DIR`` and an empty session binding cache."""
    monkeypatch.setenv("AION_DATA_DIR", str(tmp_path / "data"))
    for key in ("AION_SESSION_ROOT", "AION_CHAT_SESSION_ID", "AION_PROJECT_ROOT"):
        monkeypatch.delenv(key, raising=False)
    sw.clear_session_bindings()
    yield tmp_path
    sw.clear_session_bindings()


async def _grant(members, *features):
    """Group allowing the given chat features to ``members``."""
    return await _group(
        f"feat-{'-'.join(features)}-{'-'.join(members)}".lower(),
        members,
        rt="chat_feature",
        allow=list(features),
    )


async def _project_with_bruno():
    """Project owned by Anna with Bruno as member."""
    from src.projects import service

    p = await service.create_project(name="Vendite", owner_user_id=ANNA)
    await service.add_member(p.id, BRUNO, added_by=ANNA)
    return p


async def _job(user: str, project_id=None, **extra):
    from src.runtime import cron_db

    return await cron_db.create_job(
        user_id=user,
        name=extra.pop("name", "Report"),
        cron_expression="0 9 * * *",
        prompt="ping",
        profile_slug="generic_assistant",
        project_id=project_id,
        created_by="user",
        **extra,
    )


@pytest.mark.anyio
async def test_project_job_needs_projects_access_and_schedules(monkeypatch, tmp_path):
    """No ``projects`` feature -> project_not_found (not revealed); member
    without ``schedules`` -> schedules_not_allowed; both -> allowed."""
    await _setup(monkeypatch, tmp_path)
    from src.projects.automations import ProjectJobDenied, project_for_new_job

    p = await _project_with_bruno()
    with pytest.raises(ProjectJobDenied) as exc:
        await project_for_new_job("bruno", p.slug)
    assert exc.value.code == "project_not_found"

    await _grant([BRUNO], "projects")
    with pytest.raises(ProjectJobDenied) as exc:
        await project_for_new_job("bruno", p.slug)
    assert exc.value.code == "schedules_not_allowed"

    await _grant([BRUNO], "schedules")
    assert (await project_for_new_job("bruno", p.slug)).id == p.id
    with pytest.raises(ProjectJobDenied) as exc:
        await project_for_new_job("bruno", "does-not-exist")
    assert exc.value.code == "project_not_found"


@pytest.mark.anyio
async def test_personal_and_project_jobs_are_listed_apart(monkeypatch, tmp_path):
    """The sidebar list (PERSONAL) never shows project jobs and vice versa;
    a project job carries its slug and name."""
    await _setup(monkeypatch, tmp_path)
    from src.runtime import cron_db

    p = await _project_with_bruno()
    personal = await _job("bruno", name="Mine")
    in_project = await _job("bruno", p.id, name="Team")
    assert in_project["project_slug"] == p.slug
    assert in_project["project_name"] == "Vendite"
    assert personal["project_id"] is None

    mine = await cron_db.list_jobs(user_id="bruno", project_id=cron_db.PERSONAL)
    team = await cron_db.list_jobs(user_id="bruno", project_id=p.id)
    every = await cron_db.list_jobs(user_id="bruno")
    assert [j["job_id"] for j in mine] == [personal["job_id"]]
    assert [j["job_id"] for j in team] == [in_project["job_id"]]
    assert len(every) == 2


@pytest.mark.anyio
async def test_removal_pauses_jobs_and_resume_needs_access(monkeypatch, tmp_path):
    """Removing a member pauses their enabled jobs of that project only;
    while the access is missing the job cannot be resumed."""
    await _setup(monkeypatch, tmp_path)
    from src.projects import service
    from src.projects.automations import job_denial_reason
    from src.runtime import cron_db

    await _grant([ANNA, BRUNO], "projects", "schedules")
    p = await _project_with_bruno()
    team = await _job("bruno", p.id)
    personal = await _job("bruno")
    anna_job = await _job("anna", p.id)
    assert await job_denial_reason(team) is None

    assert await service.remove_member(p.id, BRUNO)
    team = await cron_db.get_job(team["job_id"])
    assert team["enabled"] is False
    assert team["pause_reason"] == cron_db.PAUSE_PROJECT_ACCESS_LOST
    assert team["next_run_at"] is None
    assert (await cron_db.get_job(personal["job_id"]))["enabled"] is True
    assert (await cron_db.get_job(anna_job["job_id"]))["enabled"] is True
    assert await job_denial_reason(team) == cron_db.PAUSE_PROJECT_ACCESS_LOST

    # Back in the project: resuming clears the automatic pause reason.
    await service.add_member(p.id, BRUNO, added_by=ANNA)
    assert await job_denial_reason(team) is None
    resumed = await cron_db.update_job(team["job_id"], patch={"enabled": True})
    assert resumed["enabled"] is True and resumed["pause_reason"] is None


@pytest.mark.anyio
async def test_losing_schedules_feature_is_a_denial(monkeypatch, tmp_path):
    """A member who keeps the project but loses ``schedules`` may not run
    the project job (personal jobs are not affected by this check)."""
    await _setup(monkeypatch, tmp_path)
    from src.projects.automations import job_denial_reason

    await _grant([BRUNO], "projects")
    p = await _project_with_bruno()
    team = await _job("bruno", p.id)
    assert await job_denial_reason(team) == "schedules_not_allowed"
    assert await job_denial_reason(await _job("bruno")) is None


@pytest.mark.anyio
async def test_deleting_the_project_deletes_its_jobs(monkeypatch, tmp_path, data_dir):
    """Project deletion removes every member's job of the project (runs
    included) and leaves personal jobs alone."""
    await _setup(monkeypatch, tmp_path)
    from src.projects import service
    from src.runtime import cron_db

    p = await _project_with_bruno()
    team = await _job("bruno", p.id)
    await cron_db.record_skipped_run(team["job_id"], error_message="x")
    personal = await _job("bruno")
    assert await service.delete_project(p.id)
    assert await cron_db.get_job(team["job_id"]) is None
    assert await cron_db.list_runs(team["job_id"]) == []
    assert await cron_db.get_job(personal["job_id"]) is not None


@pytest.mark.anyio
async def test_runner_pauses_job_when_creator_lost_access(monkeypatch, tmp_path):
    """``execute_job`` of a project job whose creator has no access: no run
    starts, the job is paused and a readable ``skipped`` run is recorded."""
    await _setup(monkeypatch, tmp_path)
    from src.runtime import cron_db
    from src.runtime.cron_runner import execute_job

    p = await _project_with_bruno()  # Bruno has no "projects" feature
    team = await _job("bruno", p.id)
    result = await execute_job(team["job_id"])
    assert result == {
        "ok": False,
        "error": cron_db.PAUSE_PROJECT_ACCESS_LOST,
        "job_id": team["job_id"],
    }
    job = await cron_db.get_job(team["job_id"])
    assert job["enabled"] is False
    assert job["pause_reason"] == cron_db.PAUSE_PROJECT_ACCESS_LOST
    run = job["last_run"]
    assert run["status"] == "skipped" and "no longer has access" in run["error_message"]


@pytest.mark.anyio
async def test_run_conversation_is_created_in_the_project(
    monkeypatch, tmp_path, data_dir
):
    """The chat of a project run gets ``project_id`` and the project folder;
    a classic chat cannot be used by a project job (nor the reverse)."""
    await _setup(monkeypatch, tmp_path)
    from src.data.engine import get_async_session_maker
    from src.data.models import Conversation
    from src.runtime.cron_runner import _ensure_conversation

    p = await _project_with_bruno()
    team = await _job("bruno", p.id)
    cid = "11111111-1111-4111-8111-111111111111"
    await _ensure_conversation(
        conversation_id=cid,
        user_id="bruno",
        tenant_id="default",
        profile_slug="generic_assistant",
        job=team,
    )
    async with get_async_session_maker()() as session:
        conv = await session.get(Conversation, cid)
    assert conv.project_id == p.id and conv.user_id == "bruno"
    assert sw.session_binding(cid) == (True, p.slug)
    assert f"projects{'/'}{p.slug}" in sw.session_root(cid).as_posix()

    personal = await _job("bruno")
    with pytest.raises(PermissionError, match="session_project_mismatch"):
        await _ensure_conversation(
            conversation_id=cid,
            user_id="bruno",
            tenant_id="default",
            profile_slug="generic_assistant",
            job=personal,
        )


@pytest.mark.anyio
async def test_agent_tools_follow_the_chat_scope(monkeypatch, tmp_path, data_dir):
    """In a project chat ``create_scheduled_job`` makes a project job and
    ``list_scheduled_jobs`` lists only that project's jobs; in a classic chat
    both work on personal jobs."""
    await _setup(monkeypatch, tmp_path)
    monkeypatch.setenv("AION_CRON_ENABLED", "1")
    from src.runtime import cron_db, cron_tools

    async def _profile_ok(user_id, slug):
        return slug

    monkeypatch.setattr(cron_tools, "_allowed_profile", _profile_ok)
    await _grant([BRUNO], "projects", "schedules")
    p = await _project_with_bruno()
    project_chat = "22222222-2222-4222-8222-222222222222"
    classic_chat = "33333333-3333-4333-8333-333333333333"
    sw.bind_session_project(project_chat, p.slug)
    sw.bind_session_project(classic_chat, None)

    msg = await cron_tools._create_scheduled_job(
        "Team", "0 9 * * *", "ping", session_id=project_chat, user_id="bruno"
    )
    assert f"in project `{p.slug}`" in msg
    msg = await cron_tools._create_scheduled_job(
        "Mine", "0 9 * * *", "ping", session_id=classic_chat, user_id="bruno"
    )
    assert "(personal)" in msg

    listed = await cron_tools._list_scheduled_jobs(project_chat, "bruno")
    assert "Team" in listed and "Mine" not in listed
    listed = await cron_tools._list_scheduled_jobs(classic_chat, "bruno")
    assert "Mine" in listed and "Team" not in listed
    team = (await cron_db.list_jobs(user_id="bruno", project_id=p.id))[0]
    assert team["session_id"] == project_chat


@pytest.mark.anyio
async def test_project_chat_list_marks_automation_runs(monkeypatch, tmp_path):
    """``GET /v1/projects/{slug}/conversations`` returns ``source`` /
    ``cron_job_name``: ``scheduled_job`` for a run's chat (chat-ui shows it
    with an icon on the project page and hides it from the sidebar), null
    for an ordinary chat."""
    import httpx

    from test_projects_api import _app, _env, _headers

    await _env(monkeypatch, tmp_path)
    await _group("profile-users", [ANNA], allow=["aion_std"], rt="profile")
    from src.runtime.cron_runner import _ensure_conversation

    anna = _headers(ANNA, "anna")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=_app()), base_url="http://t"
    ) as c:
        p = (await c.post("/v1/projects", json={"name": "Alpha"}, headers=anna)).json()
        plain = (
            await c.post(
                "/v1/projects/alpha/conversations",
                json={"profile": "aion_std"},
                headers=anna,
            )
        ).json()["id"]
        job = await _job("anna", p["id"], name="Report settimanale")
        run_chat = "44444444-4444-4444-8444-444444444444"
        await _ensure_conversation(
            conversation_id=run_chat,
            user_id="anna",
            tenant_id="default",
            profile_slug="aion_std",
            job=job,
        )
        rows = (await c.get("/v1/projects/alpha/conversations", headers=anna)).json()
    by_id = {r["id"]: r for r in rows}
    assert by_id[run_chat]["source"] == "scheduled_job"
    assert by_id[run_chat]["cron_job_name"] == "Report settimanale"
    assert by_id[plain]["source"] is None and by_id[plain]["cron_job_name"] is None
