"""Behaviour of one scheduled-job run, end to end through ``execute_job``.

Pins what a run does around the agent turn (conversation row, ownership,
run history, live run followed by chat-ui, redis flags, cleanup), with a real
isolated DB and the in-process redis fallback. Only the agent and the pipeline
are faked.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any, Dict, List

import pytest

import src.api.v1.chat as chat
import src.runtime.cron_runner as cron_runner
import src.runtime.headless_turn as headless_turn
from src import session_workspace as sw
from src.runtime import cron_db
from src.runtime.redis_client import (
    get_redis,
    redis_get_stream_active,
    redis_namespace_key,
    redis_set_stream_cancel,
)
from src.test.test_api_endpoints import _reset_unified_db


class _Agent:
    """Fake agent + pipeline: replays ``chunks``; an exception instance in the
    list is raised at that point of the stream. ``seen`` records the calls."""

    def __init__(self, monkeypatch, chunks: List[Any], during=None) -> None:
        self.seen: Dict[str, Any] = {}
        agent = self

        async def fake_get_agent(profile: str, **kw: Any):
            agent.seen["get_agent"] = (profile, kw)
            return object(), f"resolved-{profile}"

        class FakePipeline:
            def __init__(self, **kw: Any) -> None:
                kw.pop("agent")
                agent.seen["pipeline"] = kw

            async def run_stream(self, prompt: str, **kw: Any):
                agent.seen["run_stream"] = (prompt, kw)
                if during:
                    await during(agent)
                for chunk in chunks:
                    if isinstance(chunk, BaseException):
                        raise chunk
                    yield chunk

        monkeypatch.setattr(headless_turn, "get_agent", fake_get_agent)
        monkeypatch.setattr(headless_turn, "AgentPipeline", FakePipeline)


async def _cancel_flag(conversation_id: str) -> bool:
    """Whether a cancel is pending (read without consuming it)."""
    return bool(await get_redis().get(redis_namespace_key("cancel", conversation_id)))


@pytest.fixture()
async def db(monkeypatch, tmp_path):
    """Isolated unified DB and data dir."""
    await _reset_unified_db(monkeypatch, tmp_path)
    monkeypatch.setenv("AION_DATA_DIR", str(tmp_path / "data"))
    for key in ("AION_SESSION_ROOT", "AION_CHAT_SESSION_ID", "AION_PROJECT_ROOT"):
        monkeypatch.delenv(key, raising=False)
    from src.data.bootstrap import ensure_bootstrap_schema
    from src.data.engine import get_engine

    await ensure_bootstrap_schema(get_engine())
    sw.clear_session_bindings()
    yield
    sw.clear_session_bindings()


@pytest.fixture()
def anyio_backend():
    return "asyncio"


async def _job(conversation_id: str, **extra: Any) -> Dict[str, Any]:
    extra.setdefault("name", "Report")
    return await cron_db.create_job(
        user_id="u1",
        cron_expression="0 9 * * *",
        prompt="  ping  ",
        profile_slug="generic_assistant",
        session_mode="fixed",
        session_id=conversation_id,
        created_by="test",
        **extra,
    )


async def _conversation(conversation_id: str):
    from src.data.engine import get_async_session_maker
    from src.data.models import Conversation

    async with get_async_session_maker()() as session:
        return await session.get(Conversation, conversation_id)


async def _add_conversation(conversation_id: str, **fields: Any) -> None:
    from src.data.engine import get_async_session_maker
    from src.data.models import Conversation

    values = {
        "id": conversation_id,
        "tenant_id": "default",
        "user_id": "u1",
        "profile_slug": "generic_assistant",
        "message_count": 0,
        **fields,
    }
    async with get_async_session_maker()() as session:
        session.add(Conversation(**values))
        await session.commit()


async def _add_row(model_name: str, **values: Any) -> None:
    """Insert a parent row a conversation references (FKs are enforced)."""
    from src.data import models
    from src.data.engine import get_async_session_maker

    async with get_async_session_maker()() as session:
        session.add(getattr(models, model_name)(**values))
        await session.commit()


async def _assert_cleaned(conversation_id: str) -> None:
    assert conversation_id not in chat._background_runs
    assert await redis_get_stream_active(conversation_id) is None


@pytest.mark.anyio
async def test_success(db, monkeypatch) -> None:
    """A successful run: conversation created, agent called as a scheduled
    trigger, chunks fanned out to followers, final text stored, job bumped."""
    cid = "turn-success"
    followed: asyncio.Queue = asyncio.Queue()
    active: Dict[str, Any] = {}

    async def follow(_agent) -> None:
        run = chat._background_runs[cid]
        run.queues.add(followed)
        active.update(await redis_get_stream_active(cid))

    chunks = [{"type": "token", "content": "dra"}, {"type": "final", "text": " Done "}]
    agent = _Agent(monkeypatch, chunks, during=follow)
    job = await _job(cid, agent_mode="plan")

    out = await cron_runner.execute_job(job["job_id"], trigger="manual")

    runs = await cron_db.list_runs(job["job_id"])
    assert out == {
        "ok": True,
        "job_id": job["job_id"],
        "run_id": runs[0]["run_id"],
        "status": "success",
        "session_id": cid,
        "conversation_id": cid,
        "error": None,
    }
    assert runs[0]["status"] == "success" and runs[0]["assistant_preview"] == "Done"

    profile, kw = agent.seen["get_agent"]
    assert profile == "generic_assistant"
    assert kw == {
        "session_id": cid,
        "user_id": "u1",
        "tenant_id": "default",
        "agent_mode": "plan",
        "message_source": "scheduled_trigger",
    }
    assert agent.seen["pipeline"] == {
        "session_id": cid,
        "profile_name": "resolved-generic_assistant",
        "user_id": "u1",
        "agent_mode": "plan",
    }
    prompt, stream_kw = agent.seen["run_stream"]
    assert prompt == "[Manual cron trigger (manual)]\n\nping"
    assert stream_kw["message_source"] == "scheduled_trigger"
    assert stream_kw.get("turn_attachments") is None
    assert active["user_message_id"] == stream_kw["user_message_id"]
    assert active["assistant_message_id"] == stream_kw["assistant_message_id"]
    assert active["profile_name"] == "generic_assistant"

    events = [followed.get_nowait() for _ in range(followed.qsize())]
    assert events == [{"event": "message", "data": json.dumps(c)} for c in chunks] + [
        None
    ]

    conv = await _conversation(cid)
    assert conv.title == "Report" and conv.user_id == "u1"
    assert json.loads(conv.metadata_json) == {
        "source": "scheduled_job",
        "cron_job_id": job["job_id"],
        "cron_job_name": "Report",
    }
    await _assert_cleaned(cid)
    refreshed = await cron_db.get_job(job["job_id"])
    assert refreshed["next_run_at"] != job["next_run_at"] or refreshed["last_run"]


@pytest.mark.anyio
async def test_scheduler_trigger_keeps_prompt_and_disabled_job_is_not_bumped(
    db, monkeypatch
) -> None:
    """A scheduler run sends the stripped prompt as is; tokens are the preview
    when there is no final chunk; only an enabled job is rescheduled."""
    agent = _Agent(monkeypatch, [{"type": "token", "content": " tok "}])
    bumped: List[str] = []

    async def fake_bump(job_id: str) -> None:
        bumped.append(job_id)

    monkeypatch.setattr(cron_db, "bump_next_run_after_fire", fake_bump)
    job = await _job("turn-tokens")
    await cron_runner.execute_job(job["job_id"])
    assert agent.seen["run_stream"][0] == "ping"
    assert (await cron_db.list_runs(job["job_id"]))[0]["assistant_preview"] == "tok"
    assert bumped == [job["job_id"]]

    off = await _job("turn-off", enabled=False)
    await cron_runner.execute_job(off["job_id"], trigger="manual")
    assert bumped == [job["job_id"]]


@pytest.mark.anyio
async def test_empty_output(db, monkeypatch) -> None:
    """A run that yields no text is a success with a placeholder preview."""
    _Agent(monkeypatch, [])
    job = await _job("turn-empty")
    out = await cron_runner.execute_job(job["job_id"])
    assert out["ok"] is True
    preview = (await cron_db.list_runs(job["job_id"]))[0]["assistant_preview"]
    assert preview == "(no text output)"


@pytest.mark.anyio
async def test_pipeline_error_event(db, monkeypatch) -> None:
    """An ``error`` chunk ends the run as failed, keeping the text so far."""
    cid = "turn-error-event"
    _Agent(
        monkeypatch,
        [
            {"type": "token", "content": "partial"},
            {"type": "error", "content": "boom"},
            {"type": "token", "content": "never"},
        ],
    )
    job = await _job(cid)
    out = await cron_runner.execute_job(job["job_id"])
    assert (out["ok"], out["status"], out["error"]) == (False, "error", "boom")
    run = (await cron_db.list_runs(job["job_id"]))[0]
    assert (run["status"], run["error_message"]) == ("error", "boom")
    assert run["assistant_preview"] == "partial"
    await _assert_cleaned(cid)


@pytest.mark.anyio
async def test_exception(db, monkeypatch) -> None:
    """An exception is recorded on the run (no preview) and not propagated."""
    cid = "turn-exception"
    _Agent(monkeypatch, [{"type": "token", "content": "x"}, RuntimeError("kaputt")])
    job = await _job(cid)
    out = await cron_runner.execute_job(job["job_id"])
    assert (out["ok"], out["status"], out["error"]) == (False, "error", "kaputt")
    run = (await cron_db.list_runs(job["job_id"]))[0]
    assert (run["status"], run["error_message"]) == ("error", "kaputt")
    assert run["assistant_preview"] is None
    await _assert_cleaned(cid)


@pytest.mark.anyio
async def test_cancellation(db, monkeypatch) -> None:
    """Cancellation propagates, after cleanup and after closing the run."""
    cid = "turn-cancel"
    followed: asyncio.Queue = asyncio.Queue()

    async def follow(_agent) -> None:
        chat._background_runs[cid].queues.add(followed)

    _Agent(monkeypatch, [asyncio.CancelledError()], during=follow)
    job = await _job(cid)
    with pytest.raises(asyncio.CancelledError):
        await cron_runner.execute_job(job["job_id"])
    run = (await cron_db.list_runs(job["job_id"]))[0]
    assert run["status"] == "error"
    assert run["error_message"] == "Cancelled/Interrupted: CancelledError"
    assert run["assistant_preview"] is None
    assert followed.get_nowait() is None
    await _assert_cleaned(cid)


@pytest.mark.anyio
async def test_setup_failure_propagates_without_closing_the_run(
    db, monkeypatch
) -> None:
    """A failure before the turn is registered (redis down) propagates and the
    run row is left ``running``."""
    _Agent(monkeypatch, [])

    async def broken(*_a: Any, **_kw: Any) -> None:
        raise RuntimeError("redis down")

    monkeypatch.setattr(headless_turn, "redis_set_stream_active", broken)
    job = await _job("turn-setup")
    with pytest.raises(RuntimeError, match="redis down"):
        await cron_runner.execute_job(job["job_id"])
    assert (await cron_db.list_runs(job["job_id"]))[0]["status"] == "running"
    assert "turn-setup" not in chat._background_runs


@pytest.mark.anyio
async def test_foreign_conversation(db, monkeypatch) -> None:
    """A conversation of another user (row or folder marker) or of another
    tenant is refused: no run, no agent call, row untouched."""
    agent = _Agent(monkeypatch, [])
    from src.api.ownership import claim_session_owner_marker

    await _add_conversation("turn-foreign", user_id="other", title="Theirs")
    await _add_row("Tenant", id="acme", name="Acme")
    await _add_conversation("turn-tenant", tenant_id="acme")
    claim_session_owner_marker("turn-marker", "other")
    for cid in ("turn-foreign", "turn-tenant", "turn-marker"):
        job = await _job(cid)
        out = await cron_runner.execute_job(job["job_id"])
        assert out == {
            "ok": False,
            "error": "session_not_owned",
            "job_id": job["job_id"],
        }
        assert await cron_db.list_runs(job["job_id"]) == []
        await _assert_cleaned(cid)
    assert (await _conversation("turn-foreign")).title == "Theirs"
    assert agent.seen == {}


@pytest.mark.anyio
async def test_project_mismatch(db, monkeypatch) -> None:
    """A personal job cannot write into a project chat."""
    agent = _Agent(monkeypatch, [])
    await _add_row("User", id="u1", tenant_id="default", identifier="u1")
    await _add_row("Project", id=7, slug="alpha", name="Alpha", owner_user_id="u1")
    await _add_conversation("turn-project", project_id=7)
    job = await _job("turn-project")
    out = await cron_runner.execute_job(job["job_id"])
    assert out["error"] == "session_project_mismatch"
    assert await cron_db.list_runs(job["job_id"]) == []
    assert agent.seen == {}


@pytest.mark.anyio
async def test_existing_conversation_is_tagged(db, monkeypatch) -> None:
    """Reusing a conversation forces ``source``, keeps the other metadata and
    a user title; an empty or legacy ``Cron:`` title takes the job name."""
    _Agent(monkeypatch, [])
    cases = {
        "turn-keep": ("My title", "My title"),
        "turn-legacy": ("Cron: old", "Report"),
        "turn-untitled": ("", "Report"),
    }
    for cid, (title, expected) in cases.items():
        meta = {"source": "chat", "cron_job_name": "First", "other": 1}
        await _add_conversation(cid, title=title, metadata_json=json.dumps(meta))
        job = await _job(cid)
        await cron_runner.execute_job(job["job_id"])
        conv = await _conversation(cid)
        assert conv.title == expected
        assert json.loads(conv.metadata_json) == {
            "source": "scheduled_job",
            "cron_job_name": "First",
            "other": 1,
            "cron_job_id": job["job_id"],
        }


@pytest.mark.anyio
async def test_overlapping_run_of_the_same_job(db, monkeypatch) -> None:
    """A second trigger while the job runs is refused."""
    inner: Dict[str, Any] = {}

    async def again(_agent) -> None:
        inner.update(await cron_runner.execute_job(job["job_id"]))

    _Agent(monkeypatch, [], during=again)
    job = await _job("turn-overlap")
    out = await cron_runner.execute_job(job["job_id"])
    assert out["ok"] is True
    assert inner["error"] == "already_running"
    assert len(await cron_db.list_runs(job["job_id"])) == 1


@pytest.mark.anyio
async def test_previous_turn_of_the_conversation_is_stopped(db, monkeypatch) -> None:
    """A turn already streaming in the conversation is asked to stop, and its
    cancel flag does not leak into the new run."""
    cid = "turn-previous"
    previous = chat.BackgroundChatRun(cid)
    chat._background_runs[cid] = previous
    stopped: List[bool] = []

    async def old_turn() -> None:
        while not await _cancel_flag(cid):
            await asyncio.sleep(0.01)
        stopped.append(True)
        previous.is_done = True

    flags: List[bool] = []

    async def check(_agent) -> None:
        flags.append(await _cancel_flag(cid))
        assert chat._background_runs[cid] is not previous

    _Agent(monkeypatch, [], during=check)
    task = asyncio.create_task(old_turn())
    job = await _job(cid)
    out = await cron_runner.execute_job(job["job_id"])
    await task
    assert out["ok"] is True
    assert stopped == [True] and flags == [False]

    # A stale flag with no run behind it is cleared too.
    await redis_set_stream_cancel(cid)
    other = await _job(cid)
    await cron_runner.execute_job(other["job_id"])
    assert flags == [False, False]
    await _assert_cleaned(cid)


@pytest.mark.anyio
async def test_headless_turn_result_and_attachments(db, monkeypatch) -> None:
    """``run_headless_turn`` hands attachments to the pipeline unchanged and
    returns the outcome with the ids of the persisted messages."""
    agent = _Agent(monkeypatch, [{"type": "final", "text": "ok"}])
    attachments = [{"relative_path": "uploads/a.txt"}]

    result = await headless_turn.run_headless_turn(
        conversation_id="turn-direct",
        user_id="u1",
        tenant_id="default",
        profile="generic_assistant",
        prompt="hi",
        message_source="scheduled_trigger",
        turn_attachments=attachments,
    )

    stream_kw = agent.seen["run_stream"][1]
    assert stream_kw["turn_attachments"] is attachments
    assert result == headless_turn.HeadlessTurnResult(
        conversation_id="turn-direct",
        user_message_id=stream_kw["user_message_id"],
        assistant_message_id=stream_kw["assistant_message_id"],
        status="success",
        text="ok",
        error=None,
    )
    await _assert_cleaned("turn-direct")
