"""One agent turn with no client attached (no SSE).

Holds the parts of a headless turn that do not depend on what triggered it:
preparing the conversation (with its ownership and project checks) and running
the turn so that chat-ui can follow it live. Used by the scheduled-job runner
(``src/runtime/cron_runner.py``), which keeps its own job lookup, locks, access
checks, run history and rescheduling.

``src.channels.session_turn.background_run`` does a similar registration for
the messaging channels but is deliberately not used here, because its behaviour
differs: it does not stop a previous turn or clear the cancel flag, it
serialises chunks with ``default=str`` (here an unserialisable chunk fails the
turn) and on exit it only unregisters its own run (here the conversation's run
is always dropped).
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Dict, List, Optional

from src.agent_pipeline import AgentPipeline
from src.identity import sanitize_user_id
from src.main import get_agent, set_event_loop
from src.runtime.redis_client import (
    redis_clear_stream_active,
    redis_clear_stream_cancel,
    redis_set_stream_active,
)


logger = logging.getLogger("aion.headless_turn")

# ``text`` of a successful turn that produced no answer.
NO_TEXT_OUTPUT = "(no text output)"


@dataclass
class HeadlessTurnResult:
    """Outcome of a headless turn.

    ``status`` is ``"success"`` or ``"error"``; ``error`` is set only for the
    latter. ``text`` is the stripped final answer (the streamed tokens when the
    pipeline sent no final chunk, a placeholder when a successful turn produced
    nothing, empty when the turn raised or was cancelled). ``no_answer`` is the
    diagnostic code of a turn whose final text is only the pipeline's own notice
    that the model wrote nothing (it does not reach the model, say).
    """

    conversation_id: str
    user_message_id: str
    assistant_message_id: str
    status: str = "success"
    text: str = ""
    error: Optional[str] = None
    no_answer: Optional[str] = None


async def ensure_conversation(
    *,
    conversation_id: str,
    user_id: str,
    tenant_id: str,
    profile_slug: str,
    title: str,
    metadata: Dict[str, Any],
    project_id: Optional[int] = None,
    project_slug: Optional[str] = None,
    replaceable_title_prefix: Optional[str] = None,
) -> None:
    """Create (or tag) the conversation of a headless turn, refusing foreign ones.

    Call it before :func:`run_headless_turn`. Writes the conversation row and,
    for a new one, the session owner marker on disk.

    ``metadata`` is stored on a new conversation. On an existing one its
    ``source`` key overwrites the stored value and the other keys are only
    added when missing. ``title`` is used for a new conversation and replaces
    an existing title only if that is empty or starts with
    ``replaceable_title_prefix``.

    Raises ``PermissionError``: ``session_not_owned`` when the conversation
    (row or folder marker) belongs to another user, ``session_project_mismatch``
    when it is not in the requested scope (a project chat for a personal turn, a
    classic chat or another project's chat for a project turn): the project of
    a chat never changes (``PLAN_projects.md`` §5.5).
    """
    from src.data.engine import get_async_session_maker
    from src.data.models import Conversation

    async with get_async_session_maker()() as session:
        existing = await session.get(Conversation, conversation_id)
        if existing and (
            sanitize_user_id(existing.user_id) != sanitize_user_id(user_id)
            or (existing.tenant_id or "default") != tenant_id
        ):
            # Never write into another user's conversation.
            raise PermissionError("session_not_owned")
        if existing is not None and existing.project_id != project_id:
            raise PermissionError("session_project_mismatch")
        if project_id is not None and project_slug:
            # Bind the session to the project folder before anything touches
            # the disk (owner marker below, agent workspace later).
            from src.session_workspace import bind_session_project, ensure_project_dirs

            ensure_project_dirs(project_slug)
            bind_session_project(conversation_id, project_slug)
        from src.api.ownership import (
            claim_session_owner_marker,
            read_session_owner_marker,
        )

        marker = read_session_owner_marker(conversation_id)
        if marker is not None and sanitize_user_id(marker) != sanitize_user_id(user_id):
            # Session files of another user, even without a DB row.
            raise PermissionError("session_not_owned")
        if existing is None:
            claim_session_owner_marker(conversation_id, sanitize_user_id(user_id))
        if existing:
            try:
                current = json.loads(existing.metadata_json or "{}")
                for key, value in metadata.items():
                    if key == "source":
                        current[key] = value
                    else:
                        current.setdefault(key, value)
                existing.metadata_json = json.dumps(current)
            except Exception:
                # Unreadable metadata is left as is; it must not block the turn.
                pass
            current_title = existing.title or ""
            if not current_title.strip() or (
                replaceable_title_prefix
                and current_title.startswith(replaceable_title_prefix)
            ):
                existing.title = title
            existing.updated_at = datetime.now(timezone.utc)
            session.add(existing)
            await session.commit()
            return
        session.add(
            Conversation(
                id=conversation_id,
                tenant_id=tenant_id,
                user_id=user_id,
                profile_slug=profile_slug,
                title=title,
                message_count=0,
                project_id=project_id,
                metadata_json=json.dumps(metadata),
                updated_at=datetime.now(timezone.utc),
            )
        )
        await session.commit()


async def run_headless_turn(
    *,
    conversation_id: str,
    user_id: str,
    tenant_id: str,
    profile: str,
    prompt: str,
    message_source: str,
    agent_mode: str = "normal",
    turn_attachments: Optional[List[Dict[str, Any]]] = None,
    on_finish: Optional[Callable[[HeadlessTurnResult], Awaitable[None]]] = None,
    log_label: str = "headless turn",
    reasoning_effort: Optional[str] = None,
) -> HeadlessTurnResult:
    """Run one agent turn in an existing conversation and return its outcome.

    ``user_id`` must already be sanitised and the conversation checked with
    :func:`ensure_conversation`. A turn already running in the conversation is
    stopped first. While this one runs it is registered as the conversation's
    background run (redis ``stream_active`` + chunk fan-out), so chat-ui can
    follow it. The pipeline persists the prompt and the answer.
    ``reasoning_effort`` None leaves the agent's own level.

    Errors of the agent or the pipeline are returned in the result, not raised.
    Cancellation is re-raised. ``on_finish`` receives the result after cleanup
    in all three cases (also when cancelled, where there is no return value to
    read), so the caller can record the outcome; shield its writes. It is not
    called if the turn fails before being registered (stopping the previous
    run or redis), which raises.
    """
    from src.api.v1.chat import (
        BackgroundChatRun,
        _background_runs,
        _stop_background_run,
    )

    result = HeadlessTurnResult(
        conversation_id=conversation_id,
        user_message_id=str(uuid.uuid4()),
        assistant_message_id=str(uuid.uuid4()),
    )

    # One turn at a time per conversation: stop the running one and drop the
    # cancel flag, which would otherwise stop the new turn too.
    await _stop_background_run(conversation_id, timeout=45.0)
    await redis_clear_stream_cancel(conversation_id)

    # Active stream: chat-ui follows the turn via stream-status / reconnect.
    await redis_set_stream_active(
        conversation_id,
        assistant_message_id=result.assistant_message_id,
        user_message_id=result.user_message_id,
        profile_name=profile,
    )
    run = BackgroundChatRun(conversation_id)
    _background_runs[conversation_id] = run

    try:
        set_event_loop(asyncio.get_running_loop())
        agent_instance, profile_name = await get_agent(
            profile,
            session_id=conversation_id,
            user_id=user_id,
            tenant_id=tenant_id,
            agent_mode=agent_mode,
            message_source=message_source,
        )
        pipeline = AgentPipeline(
            agent=agent_instance,
            session_id=conversation_id,
            profile_name=profile_name,
            user_id=user_id,
            agent_mode=agent_mode,
        )
        parts: list[str] = []
        final_text: Optional[str] = None
        # Last diagnostic notice of the pipeline: (code, message).
        notice = ("", "")
        async for chunk in pipeline.run_stream(
            prompt,
            turn_attachments=turn_attachments,
            user_message_id=result.user_message_id,
            assistant_message_id=result.assistant_message_id,
            message_source=message_source,
            reasoning_effort=reasoning_effort,
        ):
            event_data = {"event": "message", "data": json.dumps(chunk)}
            run.history.append(event_data)
            for q in list(run.queues):
                await q.put(event_data)
            ctype = str(chunk.get("type") or "")
            # After an error the outcome is settled, but the stream is still
            # read to the end: the pipeline saves the partial answer there, and
            # its generator cannot be closed half way (it yields while cleaning
            # up, "async generator ignored GeneratorExit").
            if result.error:
                continue
            if ctype == "token":
                parts.append(str(chunk.get("content") or ""))
            elif ctype == "final":
                final_text = str(chunk.get("text") or "")
            elif ctype == "turn_outcome":
                notice = (
                    str(chunk.get("code") or ""),
                    str(chunk.get("message") or "").strip(),
                )
            elif ctype == "error":
                result.error = str(chunk.get("content") or "error")
                result.status = "error"

        # Prefer the saved final text; streamed tokens are only a fallback.
        result.text = (final_text if final_text is not None else "".join(parts)).strip()
        # With no answer the pipeline repeats its notice as the final text.
        if notice[0] and result.text in ("", notice[1]):
            result.no_answer = notice[0]
        if not result.text and not result.error:
            result.text = NO_TEXT_OUTPUT
    except Exception as e:
        logger.exception("%s: turn failed", log_label)
        result.error = str(e)
        result.status = "error"

    except BaseException as e:
        logger.warning("%s: turn interrupted/cancelled: %s", log_label, e)
        result.error = f"Cancelled/Interrupted: {type(e).__name__}"
        result.status = "error"
        raise
    finally:
        # Close the live run first so followers and the next turn are unblocked
        # even if recording the outcome fails.
        run.is_done = True
        for q in list(run.queues):
            await q.put(None)
        _background_runs.pop(conversation_id, None)
        await redis_clear_stream_active(conversation_id)

        if on_finish is not None:
            await on_finish(result)

    return result
