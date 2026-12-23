from __future__ import annotations

import asyncio
import json
import logging
import os
import time
import uuid
from typing import Any, Dict, List, Literal, Optional, Set

MessageSource = Literal["user_input", "internal_trigger", "scheduled_trigger"]

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from pydantic import AliasChoices, BaseModel, Field
from sse_starlette.sse import EventSourceResponse

from src.agent_pipeline import AgentPipeline
from src.api.contract_models import ChatStopResponse
from src.api.auth.scopes import Scope
from src.api.auth_login import ChatAuthIdentity, require_chat_scope
from src.api.v1.runtime_settings import RuntimeSettingsPayload
from src.api.v1.sse_schema import EventStreamResponse, stream_openapi_response
from src.api.ownership import (
    assert_conversation_access,
    chat_user_id_scope,
    claim_conversation_for_write,
    effective_user_id,
)
from src.access.conversations import get_conversation_access
from src.runtime.conversation_events import conversation_events
from src.api.profile_access import enforce_auth_profile_access
from src.chart_queue import chart_queue
from src.main import get_agent, set_event_loop
from src.runtime.profile_llm import resolve_reasoning_for_profile
from src.projects.workspace import project_for_turn
from src.session_workspace import normalize_session_id
from src.runtime.runtime_settings import (
    profile_step_cap,
    resolve_turn_runtime_settings,
)
from src.runtime.redis_client import redis_clear_stream_cancel, redis_set_stream_cancel
from src.api.web_search_params import normalize_web_search_restrict_hosts

logger = logging.getLogger("aion.v1.chat")

router = APIRouter()

_prepare_tasks: Dict[str, asyncio.Task] = {}
_prepare_snapshots: Dict[str, Dict[str, Any]] = {}


class BackgroundChatRun:
    def __init__(
        self,
        conversation_id: str,
        *,
        turn_id: Optional[str] = None,
        started_by_user_id: Optional[str] = None,
        started_by_display_name: Optional[str] = None,
        user_message_id: Optional[str] = None,
        assistant_message_id: Optional[str] = None,
    ):
        self.conversation_id = conversation_id
        self.task: Optional[asyncio.Task] = None
        self.queues: Set[asyncio.Queue] = set()
        self.history: List[Dict[str, Any]] = []
        # Raw pipeline chunks (without the SSE `event`/`data` wrapper) for
        # collaborative viewers joining mid-turn and the public snapshot.
        self.raw_chunks: List[Dict[str, Any]] = []
        self.is_done = False
        self.error: Optional[str] = None
        self.stopped = False
        self.turn_id = turn_id or str(uuid.uuid4())
        self.started_by_user_id = started_by_user_id
        self.started_by_display_name = started_by_display_name or started_by_user_id
        self.user_message_id = user_message_id
        self.assistant_message_id = assistant_message_id
        self.started_at = time.time()


_background_runs: Dict[str, BackgroundChatRun] = {}
# One lock per conversation closes the race between two simultaneous POSTs
# checking `_background_runs` and both starting a turn.
_run_locks: Dict[str, asyncio.Lock] = {}


def _run_lock(conversation_id: str) -> asyncio.Lock:
    lock = _run_locks.get(conversation_id)
    if lock is None:
        lock = asyncio.Lock()
        _run_locks[conversation_id] = lock
    return lock


def _runtime_dict(
    payload: Optional[RuntimeSettingsPayload],
) -> Optional[Dict[str, Any]]:
    if payload is None:
        return None
    raw = payload.model_dump() if hasattr(payload, "model_dump") else payload.dict()
    out = {k: v for k, v in raw.items() if v is not None}
    return out or None


def _thinking_from_runtime(
    body_effort: Optional[str],
    body_thinking: Optional[bool],
    runtime: Optional[Dict[str, Any]],
) -> tuple[Optional[str], Optional[bool]]:
    effort = body_effort
    thinking = body_thinking
    if runtime:
        if effort is None and runtime.get("reasoning_effort") is not None:
            effort = str(runtime.get("reasoning_effort"))
        if thinking is None and "thinking_enabled" in runtime:
            thinking = bool(runtime.get("thinking_enabled"))
    return effort, thinking


async def _clamped_runtime(
    runtime: Optional[Dict[str, Any]],
    uid: str,
    profile_name: str,
) -> Dict[str, Any]:
    from src.settings import get_settings

    return await resolve_turn_runtime_settings(
        runtime,
        uid,
        profile_max_agent_steps=profile_step_cap(profile_name),
        context_window=get_settings().context_window,
    )


async def _run_pipeline_in_background(
    conversation_id: str,
    body: ChatStreamBody,
    uid: str,
    resolved_agent_mode: str,
    att: Optional[list],
    turn_att: Optional[list] = None,
):
    run = _background_runs.get(conversation_id)
    if not run:
        return

    try:
        agent_instance, profile_name = await get_agent(
            body.profile,
            session_id=conversation_id,
            user_id=uid,
            agent_mode=resolved_agent_mode,
            message_source=body.message_source,
            llm_provider_name=body.llm_provider_name,
        )
        pipeline = AgentPipeline(
            agent=agent_instance,
            session_id=conversation_id,
            profile_name=profile_name,
            user_id=uid,
            agent_mode=resolved_agent_mode,
        )
        raw_runtime = _runtime_dict(body.runtime)
        effort_in, thinking_in = _thinking_from_runtime(
            body.reasoning_effort, body.thinking_enabled, raw_runtime
        )
        # Request > profile default ("Modelli LLM") > system default.
        resolved_effort = resolve_reasoning_for_profile(
            effort_in, thinking_in, profile_name
        )
        clamped = await _clamped_runtime(raw_runtime, uid, profile_name)

        async for chunk in pipeline.run_stream(
            body.message,
            attachments=att,
            turn_attachments=turn_att,
            reasoning_effort=resolved_effort,
            user_message_id=body.user_message_id,
            assistant_message_id=body.assistant_message_id,
            message_source=body.message_source,
            web_search_enabled=body.web_search_enabled,
            web_search_restrict_hosts=normalize_web_search_restrict_hosts(
                body.web_search_restrict_hosts
            ),
            tools_view=body.tools_view,
            compact_mode=body.compact_mode,
            metadata={
                **(body.metadata or {}),
                **(
                    {"llm_provider_name": body.llm_provider_name}
                    if body.llm_provider_name
                    else {}
                ),
                **(
                    {
                        "aion_privacy_filter_review_content": body.aion_privacy_filter_review_content
                    }
                    if body.aion_privacy_filter_review_content is not None
                    else {}
                ),
                **(
                    {"aion_pii_review_token": body.aion_pii_review_token}
                    if getattr(body, "aion_pii_review_token", None) is not None
                    else {}
                ),
                **(
                    {
                        "aion_privacy_filter_exclude_tags": body.aion_privacy_filter_exclude_tags
                    }
                    if body.aion_privacy_filter_exclude_tags is not None
                    else {}
                ),
            },
            runtime=clamped,
        ):
            # logger.info(f"[SSE CHUNK] {chunk}")
            event_data = {"event": "message", "data": json.dumps(chunk)}
            run.history.append(event_data)
            if isinstance(chunk, dict):
                run.raw_chunks.append(chunk)
            for q in list(run.queues):
                await q.put(event_data)
            # Collaborative viewers follow the same turn from the
            # conversation event stream (src/api/conversation_events.py).
            try:
                conversation_events.publish_sync(
                    conversation_id,
                    "chunk",
                    {
                        "turn_id": run.turn_id,
                        "user_message_id": run.user_message_id,
                        "assistant_message_id": run.assistant_message_id,
                        "chunk": chunk,
                    },
                    actor=uid,
                )
            except Exception as pub_exc:
                logger.debug("turn chunk publish failed: %s", pub_exc)

    except Exception as e:
        logger.error(
            "Error in background pipeline run for session %s: %s", conversation_id, e
        )
        from src.agent_profile import ProfileNotFoundError

        if isinstance(e, ProfileNotFoundError):
            payload = {
                "error": str(e),
                "code": "profile_not_found",
                "available_slugs": e.available_slugs,
            }
        else:
            payload = {"error": str(e)}
        error_event = {"event": "error", "data": json.dumps(payload)}
        run.error = str(e)
        run.history.append(error_event)
        for q in list(run.queues):
            await q.put(error_event)
        try:
            await conversation_events.publish(
                conversation_id,
                "turn_error",
                {
                    "turn_id": run.turn_id,
                    "assistant_message_id": run.assistant_message_id,
                    "user_message_id": run.user_message_id,
                },
                actor=uid,
            )
        except Exception:
            pass
    finally:
        run.is_done = True
        for q in list(run.queues):
            await q.put(None)
        _background_runs.pop(conversation_id, None)
        conversation_events.clear_active_turn(conversation_id)
        # Bump the conversation revision once per finished turn so clients
        # that lost an event detect a gap and reload the snapshot.
        try:
            from datetime import datetime, timezone
            from src.data.engine import get_async_session_maker
            from src.data.models import Conversation

            async with get_async_session_maker()() as session:
                row = await session.get(Conversation, conversation_id)
                if row is not None:
                    row.revision = int(getattr(row, "revision", 0) or 0) + 1
                    session.add(row)
                    await session.commit()
                    rev = row.revision
                else:
                    rev = None
            if not run.error:
                await conversation_events.publish(
                    conversation_id,
                    "turn_stopped" if run.stopped else "turn_finished",
                    {
                        "turn_id": run.turn_id,
                        "assistant_message_id": run.assistant_message_id,
                        "user_message_id": run.user_message_id,
                    },
                    actor=uid,
                    revision=rev,
                )
        except Exception as fin_exc:
            logger.debug("turn finalize event failed: %s", fin_exc)


async def _stop_background_run(
    conversation_id: str,
    *,
    timeout: float = 30.0,
) -> None:
    """Cancel an in-flight background pipeline and wait for teardown."""
    cid = (conversation_id or "").strip()
    if not cid:
        return
    run = _background_runs.get(cid)
    if not run or run.is_done:
        return

    await redis_set_stream_cancel(cid)
    loop = asyncio.get_running_loop()
    deadline = loop.time() + max(0.5, timeout)
    while not run.is_done and loop.time() < deadline:
        await asyncio.sleep(0.05)

    if run.is_done:
        return

    logger.warning(
        "Background chat run %s did not stop within %.1fs; cancelling task",
        cid[:8],
        timeout,
    )
    if run.task and not run.task.done():
        run.task.cancel()
        try:
            await run.task
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            logger.debug("background run task cancel: %s", exc)
    _background_runs.pop(cid, None)
    try:
        from src.runtime.redis_client import redis_clear_stream_active

        await redis_clear_stream_active(cid)
    except Exception:
        pass


def _prepare_dedupe_key(conversation_id: str, profile: str, user_id: str) -> str:
    return f"{conversation_id}\0{profile}\0{user_id}"


ReasoningEffort = Literal["min", "medium", "max"]


class AttachmentRef(BaseModel):
    relative_path: str
    original_name: Optional[str] = None
    mime: Optional[str] = None
    converted_docx_path: Optional[str] = None
    legacy_word: Optional[bool] = None
    conversion_status: Optional[str] = None


class ChatStreamBody(BaseModel):
    conversation_id: str = Field(
        validation_alias=AliasChoices("conversation_id", "session_id"),
    )
    message: str
    attachments: Optional[List[AttachmentRef]] = None
    turn_attachments: Optional[List[AttachmentRef]] = None
    profile: str = Field(
        default="aion_std",
        validation_alias=AliasChoices(
            "profile",
            "profile_slug",
            "profile_name",
            "agent",
            "agent_slug",
            "agent_name",
        ),
    )
    user_id: Optional[str] = None
    reasoning_effort: Optional[ReasoningEffort] = Field(
        default=None,
        description="Omit per default da env. min / medium / max (vedi agent-pipeline).",
    )
    thinking_enabled: Optional[bool] = None
    user_message_id: Optional[str] = None
    assistant_message_id: Optional[str] = None
    message_source: MessageSource = Field(
        default="user_input",
        description="Allineato a POST /chat legacy (trigger orchestrazione).",
    )
    web_search_enabled: Optional[bool] = None
    web_search_restrict_hosts: Optional[List[str]] = None
    agent_mode: Optional[str] = "normal"
    plan_mode: Optional[bool] = None
    deep_research_mode: Optional[bool] = None
    tools_view: Optional[str] = Field(
        default=None,
        description="Modalità di visualizzazione tool: compact, partial, full, hidden.",
    )
    compact_mode: Optional[bool] = Field(
        default=None,
        description="True se è attiva la modalità compatta.",
    )
    llm_provider_name: Optional[str] = Field(
        default=None,
        description="Slug del provider LLM da usare per questa sessione (opzionale).",
    )
    metadata: Optional[Dict[str, Any]] = None
    runtime: Optional[RuntimeSettingsPayload] = Field(
        default=None,
        description="Allowlisted turn overrides (steps, sampling, thinking).",
    )
    aion_privacy_filter_review_content: Optional[bool] = Field(
        default=None,
        description="Abilita il filtro PII strict review al gateway.",
    )
    aion_pii_review_token: Optional[str] = Field(
        default=None,
        description="Token opzionale per by-passare o confermare la review PII.",
    )
    aion_privacy_filter_exclude_tags: Optional[List[str]] = Field(
        default=None,
        description=(
            "Tag PII da NON censurare per questa richiesta (complemento dei tag "
            "selezionati in chat-ui rispetto a quelli esposti da /v1/capabilities)."
        ),
    )

    class Config:
        populate_by_name = True


class ChatSyncBody(BaseModel):
    """Request/response JSON chat for automation clients (N8N, scripts)."""

    message: str
    conversation_id: Optional[str] = Field(
        default=None,
        validation_alias=AliasChoices("conversation_id", "session_id"),
        description="Omit to auto-create a new conversation id.",
    )
    profile: str = Field(
        default="aion_std",
        validation_alias=AliasChoices(
            "profile",
            "profile_slug",
            "profile_name",
            "agent",
            "agent_slug",
            "agent_name",
        ),
    )
    user_id: Optional[str] = None
    reasoning_effort: Optional[ReasoningEffort] = None
    thinking_enabled: Optional[bool] = None
    message_source: MessageSource = Field(
        default="internal_trigger",
        description="Default internal_trigger for automation; use user_input for human turns.",
    )
    web_search_enabled: Optional[bool] = None
    web_search_restrict_hosts: Optional[List[str]] = None
    agent_mode: Optional[str] = "normal"
    plan_mode: Optional[bool] = None
    deep_research_mode: Optional[bool] = None
    tools_view: Optional[str] = None
    compact_mode: Optional[bool] = None
    llm_provider_name: Optional[str] = None
    metadata: Optional[Dict[str, Any]] = None
    runtime: Optional[RuntimeSettingsPayload] = None
    timeout_seconds: Optional[float] = Field(
        default=300.0,
        ge=1.0,
        le=3600.0,
        description="Max wall time for the agent turn (default 300s).",
    )

    class Config:
        populate_by_name = True


class ChatSyncResponse(BaseModel):
    text: str
    conversation_id: str
    session_id: str
    profile: str
    success: bool = True
    charts: List[Any] = Field(default_factory=list)
    error: Optional[str] = Field(
        default=None,
        description="Set when success=false and the pipeline emitted an error event.",
    )


class ChatPrepareBody(BaseModel):
    conversation_id: str
    profile: str = Field(
        default="aion_std",
        validation_alias=AliasChoices(
            "profile",
            "profile_slug",
            "profile_name",
            "agent",
            "agent_slug",
            "agent_name",
        ),
    )
    user_id: Optional[str] = None
    agent_mode: Optional[str] = "normal"
    llm_provider_name: Optional[str] = Field(
        default=None,
        description="Slug del provider LLM da usare per questa sessione (opzionale).",
    )

    class Config:
        populate_by_name = True


@router.post("/chat/prepare")
async def chat_prepare(
    body: ChatPrepareBody,
    auth: ChatAuthIdentity = Depends(require_chat_scope(Scope.CHAT)),
    x_aion_user_id: Optional[str] = Header(None, alias="X-AION-User-Id"),
):
    """
    Pre-avvia MCP stdio e popola la cache agente per una conversazione.
    Chiamare all'apertura della chat (prima del primo messaggio) per evitare cold-start.
    """
    uid = _resolve_chat_user_id(
        auth, body_user_id=body.user_id, x_aion_user_id=x_aion_user_id
    )
    body.profile = await enforce_auth_profile_access(auth, body.profile)
    await assert_conversation_access(body.conversation_id, uid, allow_missing=True)
    dedupe_key = _prepare_dedupe_key(body.conversation_id, body.profile, uid)

    existing = _prepare_tasks.get(dedupe_key)
    if existing is not None and not existing.done():
        snap = _prepare_snapshots.get(dedupe_key) or {}
        return {
            "ok": True,
            "status": "warming",
            "conversation_id": body.conversation_id,
            "mcp_errors": snap.get("mcp_errors") or [],
            "has_errors": bool(snap.get("mcp_errors")),
        }

    from src.runtime.agent_mode_resolve import resolve_agent_mode

    resolved_agent_mode = resolve_agent_mode(
        body.agent_mode,
        None,
        message_source="internal_trigger",
    )

    _prepare_snapshots[dedupe_key] = {
        "status": "warming",
        "conversation_id": body.conversation_id,
        "profile": body.profile,
        "mcp_errors": [],
        "has_errors": False,
    }

    async def _run_prepare() -> None:
        status = "ready"
        pii_supported = False
        pii_tags: list[str] = []
        try:
            from src.runtime.llm_probe import check_pii_capabilities
            import asyncio

            agent_task = asyncio.create_task(
                get_agent(
                    body.profile,
                    session_id=body.conversation_id,
                    user_id=uid,
                    agent_mode=resolved_agent_mode,
                    message_source="internal_trigger",
                    llm_provider_name=body.llm_provider_name,
                )
            )

            cap_task = asyncio.create_task(
                check_pii_capabilities(body.llm_provider_name)
            )

            _, pii_caps = await asyncio.gather(agent_task, cap_task)
            pii_supported = bool(pii_caps.get("support_pii"))
            pii_tags = list(pii_caps.get("pii_tags") or [])

            logger.info(
                "chat prepare ready conv=%s profile=%s user=%s pii=%s",
                body.conversation_id[:8] + "...",
                body.profile,
                uid,
                pii_supported,
            )
        except Exception as exc:
            status = "failed"
            logger.warning(
                "chat prepare failed conv=%s profile=%s: %s",
                body.conversation_id[:8] + "...",
                body.profile,
                exc,
            )
        finally:
            from src.runtime.mcp_health import (
                drop_connected_oauth_errors,
                format_session_mcp_errors,
            )

            await drop_connected_oauth_errors(
                body.conversation_id,
                uid,
                tenant_id=(os.getenv("AION_DEFAULT_TENANT_ID") or "default").strip()
                or "default",
            )
            mcp_errors = format_session_mcp_errors(body.conversation_id, body.profile)
            _prepare_snapshots[dedupe_key] = {
                "status": status,
                "conversation_id": body.conversation_id,
                "profile": body.profile,
                "mcp_errors": mcp_errors,
                "has_errors": bool(mcp_errors),
                "pii_supported": pii_supported,
                "pii_tags": pii_tags,
            }
            _prepare_tasks.pop(dedupe_key, None)

    _prepare_tasks[dedupe_key] = asyncio.create_task(
        _run_prepare(),
        name=f"chat-prepare-{body.conversation_id[:8]}",
    )
    return {
        "ok": True,
        "status": "warming",
        "conversation_id": body.conversation_id,
        "mcp_errors": [],
        "has_errors": False,
    }


@router.get("/chat/prepare/status")
async def chat_prepare_status(
    conversation_id: str = Query(...),
    profile: str = Query(...),
    user_id: Optional[str] = Query(None),
    auth: ChatAuthIdentity = Depends(require_chat_scope(Scope.CHAT)),
    x_aion_user_id: Optional[str] = Header(None, alias="X-AION-User-Id"),
):
    """Stato warm MCP/agente per polling dalla chat-ui."""
    uid = _resolve_chat_user_id(
        auth, body_user_id=user_id, x_aion_user_id=x_aion_user_id
    )
    await assert_conversation_access(conversation_id, uid, allow_missing=True)
    dedupe_key = _prepare_dedupe_key(conversation_id, profile, uid)
    task = _prepare_tasks.get(dedupe_key)
    if task is not None and not task.done():
        snap = _prepare_snapshots.get(dedupe_key) or {}
        return {
            "ok": True,
            "status": "warming",
            "conversation_id": conversation_id,
            "mcp_errors": snap.get("mcp_errors") or [],
            "has_errors": bool(snap.get("mcp_errors")),
        }
    snap = _prepare_snapshots.get(dedupe_key)
    if snap:
        return {"ok": True, **snap}
    from src.runtime.mcp_health import format_session_mcp_errors

    mcp_errors = format_session_mcp_errors(conversation_id, profile)
    return {
        "ok": True,
        "status": "idle",
        "conversation_id": conversation_id,
        "mcp_errors": mcp_errors,
        "has_errors": bool(mcp_errors),
    }


def _resolve_chat_user_id(
    auth: ChatAuthIdentity,
    *,
    body_user_id: Optional[str],
    x_aion_user_id: Optional[str],
) -> str:
    """Token identity when auth is on; header/body only in open mode or BFF."""
    return effective_user_id(
        auth, header_user_id=x_aion_user_id, body_user_id=body_user_id
    )


@router.post("/chat/stop", response_model=ChatStopResponse)
async def chat_stop(
    conversation_id: Optional[str] = Query(
        None, description="Conversation / session id"
    ),
    session_id: Optional[str] = Query(
        None, description="Legacy alias for conversation_id"
    ),
    uid: str = Depends(chat_user_id_scope(Scope.CHAT)),
):
    cid = (conversation_id or session_id or "").strip()
    if not cid:
        raise HTTPException(400, detail="conversation_id or session_id required")
    row, access = await get_conversation_access(cid, uid)
    if row is None or not access.can_read:
        raise HTTPException(status_code=404, detail="Conversation not found")
    run = _background_runs.get(cid)
    if (
        run is not None
        and not run.is_done
        and run.started_by_user_id
        and run.started_by_user_id != uid
        and not access.is_owner
    ):
        raise HTTPException(
            status_code=403, detail={"code": "turn_stop_forbidden"}
        )
    if run is not None and not run.is_done:
        run.stopped = True
        await conversation_events.publish(
            cid,
            "turn_stopped",
            {
                "turn_id": run.turn_id,
                "assistant_message_id": run.assistant_message_id,
                "user_message_id": run.user_message_id,
            },
            actor=uid,
        )
    await redis_set_stream_cancel(cid)
    await _stop_background_run(cid, timeout=15.0)
    return {"ok": True, "conversation_id": cid, "session_id": cid}


@router.post(
    "/chat/stream",
    response_class=EventStreamResponse,
    responses=stream_openapi_response(),
)
async def chat_stream(
    body: ChatStreamBody,
    auth: ChatAuthIdentity = Depends(require_chat_scope(Scope.CHAT)),
    x_aion_user_id: Optional[str] = Header(None, alias="X-AION-User-Id"),
):
    set_event_loop(asyncio.get_running_loop())
    uid = _resolve_chat_user_id(
        auth,
        body_user_id=body.user_id,
        x_aion_user_id=x_aion_user_id,
    )
    body.profile = await enforce_auth_profile_access(auth, body.profile)

    from src.runtime.agent_mode_resolve import resolve_agent_mode

    resolved_agent_mode = resolve_agent_mode(
        body.agent_mode,
        body.plan_mode,
        deep_research_mode=body.deep_research_mode,
        message_source=body.message_source,
    )

    try:
        from opentelemetry import trace

        current_span = trace.get_current_span()
        if current_span and current_span.is_recording():
            current_span.set_attribute("aion.session_id", body.conversation_id or "")
            current_span.set_attribute("aion.user_id", uid or "")
            current_span.set_attribute("aion.profile", body.profile or "")
            current_span.set_attribute("aion.tenant_id", "default")
            current_span.set_attribute("aion.user_question", body.message or "")
    except Exception as e:
        logger.warning("Failed to set trace attributes in chat_stream endpoint: %s", e)

    # Prima di creare/aggiornare la riga: la sessione puo' gia' appartenere ad
    # altri (es. file caricati da un altro utente con lo stesso id) => 404.
    await claim_conversation_for_write(body.conversation_id, uid)

    # Shared project chat: a collaborator may send turns, but cannot change
    # the chat's agent profile. The conversation profile must be allowed to
    # the sender (otherwise the turn is refused).
    existing_row, access = await get_conversation_access(body.conversation_id, uid)
    if existing_row is not None and not access.can_read:
        raise HTTPException(status_code=404, detail="Conversation not found")
    if existing_row is not None and not access.can_send_turn:
        raise HTTPException(
            status_code=403, detail={"code": "conversation_read_only"}
        )
    if existing_row is not None and not access.is_owner:
        body.profile = await enforce_auth_profile_access(auth, existing_row.profile_slug)

    conversation_owner_mismatch = False
    if os.getenv("AION_UNIFIED_DB", "1").lower() in ("1", "true", "yes"):
        try:
            from datetime import datetime, timezone
            from src.data.engine import get_async_session_maker
            from src.data.models import Conversation

            async with get_async_session_maker()() as session:
                r = await session.get(Conversation, body.conversation_id)
                if not r:
                    meta = {}
                    if body.thinking_enabled is not None:
                        meta["thinking_enabled"] = body.thinking_enabled
                    if body.reasoning_effort is not None:
                        meta["reasoning_effort"] = body.reasoning_effort
                    meta["agent_mode"] = resolved_agent_mode
                    if body.plan_mode is not None:
                        meta["plan_mode"] = body.plan_mode
                    if body.deep_research_mode is not None:
                        meta["deep_research_mode"] = body.deep_research_mode
                    if body.llm_provider_name is not None:
                        meta["llm_provider_name"] = body.llm_provider_name

                    tenant = (
                        os.getenv("AION_DEFAULT_TENANT_ID") or "default"
                    ).strip() or "default"
                    r = Conversation(
                        id=body.conversation_id,
                        tenant_id=tenant,
                        user_id=uid,
                        profile_slug=body.profile,
                        title=None,
                        message_count=0,
                        metadata_json=json.dumps(meta),
                    )
                    session.add(r)
                    await session.commit()
                elif existing_row is not None and not access.is_owner:
                    # Collaborative turn: do not touch title/profile/metadata.
                    pass
                else:
                    meta = json.loads(r.metadata_json or "{}")
                    updated = False
                    if r.profile_slug != body.profile:
                        r.profile_slug = body.profile
                        updated = True
                    if (
                        body.thinking_enabled is not None
                        and meta.get("thinking_enabled") != body.thinking_enabled
                    ):
                        meta["thinking_enabled"] = body.thinking_enabled
                        updated = True
                    if (
                        body.reasoning_effort is not None
                        and meta.get("reasoning_effort") != body.reasoning_effort
                    ):
                        meta["reasoning_effort"] = body.reasoning_effort
                        updated = True
                    if meta.get("agent_mode") != resolved_agent_mode:
                        meta["agent_mode"] = resolved_agent_mode
                        updated = True
                    if (
                        body.plan_mode is not None
                        and meta.get("plan_mode") != body.plan_mode
                    ):
                        meta["plan_mode"] = body.plan_mode
                        updated = True
                    if (
                        body.llm_provider_name is not None
                        and meta.get("llm_provider_name") != body.llm_provider_name
                    ):
                        meta["llm_provider_name"] = body.llm_provider_name
                        updated = True
                    if updated:
                        r.metadata_json = json.dumps(meta)
                        r.updated_at = datetime.now(timezone.utc)
                        r.revision = int(getattr(r, "revision", 0) or 0) + 1
                        session.add(r)
                        await session.commit()
                        await conversation_events.publish(
                            body.conversation_id,
                            "conversation_updated",
                            {
                                "title": r.title,
                                "profile_slug": r.profile_slug,
                                "metadata": meta,
                                "updated_at": r.updated_at.isoformat(),
                                "revision": r.revision,
                            },
                            actor=uid,
                            revision=r.revision,
                        )
        except Exception as e:
            logger.error(
                "Error ensuring/updating conversation metadata in v1 chat: %s", e
            )
    if conversation_owner_mismatch:
        raise HTTPException(status_code=404, detail="Conversation not found")

    # Project of the turn: only ``conversations.project_id`` counts (projects
    # phase 4). The caller
    # must still be allowed in the project on every turn; classic chats have
    # no project.
    _, _workspace_err = await project_for_turn(
        body.conversation_id, auth.user_row_id or uid
    )
    _project_access_err: str | None = _workspace_err

    att = None
    if body.attachments:
        att = [a.model_dump() for a in body.attachments]

    turn_att = None
    if body.turn_attachments:
        turn_att = [a.model_dump() for a in body.turn_attachments]

    run: Optional[BackgroundChatRun] = None
    if not _project_access_err:
        try:
            normalized_conversation_id = normalize_session_id(body.conversation_id)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e)) from e

        # One active turn per conversation. A collaborator's POST must never
        # silently cancel another participant's turn: answer 409 with who is
        # running it instead. The lock closes the race between two simultaneous
        # requests before `_background_runs` is populated.
        async with _run_lock(normalized_conversation_id):
            active_run = _background_runs.get(normalized_conversation_id)
            if (
                active_run is not None
                and not active_run.is_done
                and active_run.started_by_user_id
                and active_run.started_by_user_id != uid
            ):
                raise HTTPException(
                    status_code=409,
                    detail={
                        "code": "turn_in_progress",
                        "started_by": active_run.started_by_display_name,
                        "started_at": active_run.started_at,
                    },
                )
            if active_run is not None and not active_run.is_done:
                active_run.stopped = True
            # Stop any in-flight turn before starting a new one (same user;
            # a different participant would have answered 409 above).
            await _stop_background_run(body.conversation_id, timeout=45.0)
            # /chat/stop (or _stop_background_run) leaves a cancel flag that
            # would be consumed by the new run's cancel checker — clear.
            await redis_clear_stream_cancel(body.conversation_id)

            from src.runtime.turn_message_ids import ensure_turn_message_ids

            user_mid, assistant_mid = ensure_turn_message_ids(
                body.user_message_id, body.assistant_message_id
            )
            body.user_message_id = user_mid
            body.assistant_message_id = assistant_mid
            try:
                from src.api.conversation_events import display_name_for

                actor_name = await display_name_for(uid) or uid
            except Exception:
                actor_name = uid
            run = BackgroundChatRun(
                normalized_conversation_id,
                turn_id=str(uuid.uuid4()),
                started_by_user_id=uid,
                started_by_display_name=actor_name,
                user_message_id=user_mid,
                assistant_message_id=assistant_mid,
            )
            _background_runs[normalized_conversation_id] = run
            conversation_events.set_active_turn(
                normalized_conversation_id,
                {
                    "turn_id": run.turn_id,
                    "user_message_id": user_mid,
                    "assistant_message_id": assistant_mid,
                    "actor": uid,
                    "actor_display_name": actor_name,
                    "started_by": uid,
                    "started_at": run.started_at,
                },
                chunks=run.raw_chunks,
            )
            await conversation_events.publish(
                normalized_conversation_id,
                "turn_started",
                {
                    "turn_id": run.turn_id,
                    "user_message_id": user_mid,
                    "assistant_message_id": assistant_mid,
                    "actor_display_name": actor_name,
                    "started_at": run.started_at,
                },
                actor=uid,
            )
            run.task = asyncio.create_task(
                _run_pipeline_in_background(
                    conversation_id=normalized_conversation_id,
                    body=body,
                    uid=uid,
                    resolved_agent_mode=resolved_agent_mode,
                    att=att,
                    turn_att=turn_att,
                ),
                name=f"chat-run-{body.conversation_id[:8]}",
            )

    q = asyncio.Queue()
    if run:
        for chunk in run.history:
            q.put_nowait(chunk)
        run.queues.add(q)

    async def gen():
        yield {"comment": "aion-open"}
        if _project_access_err:
            yield {"event": "error", "data": json.dumps({"error": _project_access_err})}
            return
        try:
            while True:
                chunk = await q.get()
                if chunk is None:
                    break
                yield chunk
        except asyncio.CancelledError:
            pass
        finally:
            if run is not None:
                run.queues.discard(q)

    return EventSourceResponse(
        gen(),
        ping=15,
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.get(
    "/chat/stream/reconnect/{conversation_id}",
    response_class=EventStreamResponse,
    responses=stream_openapi_response(),
)
async def chat_stream_reconnect(
    conversation_id: str,
    auth: ChatAuthIdentity = Depends(require_chat_scope(Scope.CHAT)),
    x_aion_user_id: Optional[str] = Header(None, alias="X-AION-User-Id"),
):
    uid = _resolve_chat_user_id(auth, body_user_id=None, x_aion_user_id=x_aion_user_id)
    await assert_conversation_access(conversation_id, uid)
    # Stessa chiave usata da ``chat_stream`` per registrare il run.
    run = _background_runs.get((conversation_id or "").strip())
    if not run:

        async def empty_gen():
            yield {"comment": "aion-not-active"}

        return EventSourceResponse(empty_gen())

    q = asyncio.Queue()
    for chunk in run.history:
        q.put_nowait(chunk)

    run.queues.add(q)

    async def gen():
        yield {"comment": "aion-open"}
        try:
            while True:
                chunk = await q.get()
                if chunk is None:
                    break
                yield chunk
        except asyncio.CancelledError:
            pass
        finally:
            run.queues.discard(q)

    return EventSourceResponse(
        gen(),
        ping=15,
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/chat", response_model=ChatSyncResponse)
async def chat_sync(
    body: ChatSyncBody,
    auth: ChatAuthIdentity = Depends(require_chat_scope(Scope.CHAT)),
    x_aion_user_id: Optional[str] = Header(None, alias="X-AION-User-Id"),
):
    """
    Synchronous JSON chat for automation (N8N, scripts, webhooks).

    Prefer this over ``POST /v1/chat/stream`` when the client cannot consume SSE.
    Drains the agent pipeline until a ``final`` event (or timeout).
    """
    set_event_loop(asyncio.get_running_loop())
    uid = _resolve_chat_user_id(
        auth,
        body_user_id=body.user_id,
        x_aion_user_id=x_aion_user_id,
    )
    body.profile = await enforce_auth_profile_access(auth, body.profile)
    if (body.conversation_id or "").strip():
        try:
            conversation_id = normalize_session_id(body.conversation_id)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e)) from e
    else:
        conversation_id = str(uuid.uuid4())

    from src.runtime.agent_mode_resolve import resolve_agent_mode

    resolved_agent_mode = resolve_agent_mode(
        body.agent_mode,
        body.plan_mode,
        deep_research_mode=body.deep_research_mode,
        message_source=body.message_source,
    )

    await claim_conversation_for_write(conversation_id, uid)
    existing_row, access = await get_conversation_access(conversation_id, uid)
    if existing_row is not None and not access.can_read:
        raise HTTPException(status_code=404, detail="Conversation not found")
    if existing_row is not None and not access.can_send_turn:
        raise HTTPException(status_code=403, detail={"code": "conversation_read_only"})
    if existing_row is not None and not access.is_owner:
        body.profile = await enforce_auth_profile_access(auth, existing_row.profile_slug)
    conversation_owner_mismatch = False
    if os.getenv("AION_UNIFIED_DB", "1").lower() in ("1", "true", "yes"):
        try:
            from datetime import datetime, timezone
            from src.data.engine import get_async_session_maker
            from src.data.models import Conversation

            async with get_async_session_maker()() as session:
                r = await session.get(Conversation, conversation_id)
                if not r:
                    meta: Dict[str, Any] = {"agent_mode": resolved_agent_mode}
                    if body.thinking_enabled is not None:
                        meta["thinking_enabled"] = body.thinking_enabled
                    if body.reasoning_effort is not None:
                        meta["reasoning_effort"] = body.reasoning_effort
                    if body.llm_provider_name is not None:
                        meta["llm_provider_name"] = body.llm_provider_name
                    tenant = (
                        os.getenv("AION_DEFAULT_TENANT_ID") or "default"
                    ).strip() or "default"
                    session.add(
                        Conversation(
                            id=conversation_id,
                            tenant_id=tenant,
                            user_id=uid,
                            profile_slug=body.profile,
                            title=None,
                            message_count=0,
                            metadata_json=json.dumps(meta),
                        )
                    )
                    await session.commit()
                elif existing_row is not None and not access.is_owner:
                    pass
                else:
                    if r.profile_slug != body.profile:
                        r.profile_slug = body.profile
                        r.updated_at = datetime.now(timezone.utc)
                        session.add(r)
                        await session.commit()
        except Exception as e:
            logger.error("Error ensuring conversation for sync chat: %s", e)
    if conversation_owner_mismatch:
        raise HTTPException(status_code=404, detail="Conversation not found")

    # Project workspace chat: per-turn access check and project of the turn
    # (only ``conversations.project_id`` counts, projects phase 4).
    _, _workspace_err = await project_for_turn(conversation_id, auth.user_row_id or uid)
    if _workspace_err:
        raise HTTPException(
            status_code=403,
            detail={"code": "project_access_denied", "message": _workspace_err},
        )
    raw_runtime = _runtime_dict(body.runtime)
    effort_in, thinking_in = _thinking_from_runtime(
        body.reasoning_effort, body.thinking_enabled, raw_runtime
    )

    timeout = float(body.timeout_seconds or 300.0)
    active_run = _background_runs.get(conversation_id.strip())
    if (
        active_run is not None
        and not active_run.is_done
        and active_run.started_by_user_id
        and active_run.started_by_user_id != uid
    ):
        raise HTTPException(
            status_code=409,
            detail={
                "code": "turn_in_progress",
                "started_by": active_run.started_by_display_name,
                "started_at": active_run.started_at,
            },
        )
    # Un turno precedente scaduto (o /chat/stop) lascia il flag di cancel per
    # 120 s: azzerarlo, altrimenti questo turno si annulla da solo.
    await redis_clear_stream_cancel(conversation_id)

    try:
        agent_instance, profile_name = await get_agent(
            body.profile,
            session_id=conversation_id,
            user_id=uid,
            agent_mode=resolved_agent_mode,
            message_source=body.message_source,
            llm_provider_name=body.llm_provider_name,
        )
        pipeline = AgentPipeline(
            agent=agent_instance,
            session_id=conversation_id,
            profile_name=profile_name,
            user_id=uid,
            agent_mode=resolved_agent_mode,
        )
        # Request > profile default ("Modelli LLM") > system default; resolved
        # here because the effective profile is known only after get_agent.
        resolved_effort = resolve_reasoning_for_profile(
            effort_in, thinking_in, profile_name
        )
        clamped = await _clamped_runtime(raw_runtime, uid, profile_name)
        result = await asyncio.wait_for(
            pipeline.run(
                body.message,
                reasoning_effort=resolved_effort,
                message_source=body.message_source,
                web_search_enabled=body.web_search_enabled,
                web_search_restrict_hosts=normalize_web_search_restrict_hosts(
                    body.web_search_restrict_hosts
                ),
                metadata={
                    **(body.metadata or {}),
                    **(
                        {"llm_provider_name": body.llm_provider_name}
                        if body.llm_provider_name
                        else {}
                    ),
                    **(
                        {
                            "aion_privacy_filter_review_content": body.aion_privacy_filter_review_content
                        }
                        if getattr(body, "aion_privacy_filter_review_content", None)
                        is not None
                        else {}
                    ),
                    **(
                        {"aion_pii_review_token": body.aion_pii_review_token}
                        if getattr(body, "aion_pii_review_token", None) is not None
                        else {}
                    ),
                    **(
                        {
                            "aion_privacy_filter_exclude_tags": body.aion_privacy_filter_exclude_tags
                        }
                        if getattr(body, "aion_privacy_filter_exclude_tags", None)
                        is not None
                        else {}
                    ),
                },
                runtime=clamped,
            ),
            timeout=timeout,
        )
    except asyncio.TimeoutError:
        await redis_set_stream_cancel(conversation_id)
        raise HTTPException(
            status_code=504,
            detail=f"Agent turn timed out after {timeout:.0f}s",
        )
    except Exception as e:
        from src.agent_profile import ProfileNotFoundError

        if isinstance(e, ProfileNotFoundError):
            raise HTTPException(
                status_code=404,
                detail={
                    "error": str(e),
                    "code": "profile_not_found",
                    "available_slugs": e.available_slugs,
                },
            ) from e
        logger.exception("sync chat failed conv=%s", conversation_id[:12])
        raise HTTPException(status_code=500, detail=str(e)) from e

    # I tool grafici accodano i chart per sessione (chat-ui li legge con
    # GET /sessions/{id}/charts): qui li consumiamo e li restituiamo nel JSON.
    charts = list(result.get("charts") or []) + chart_queue.get_serialized(
        conversation_id
    )
    try:
        from src.data.engine import get_async_session_maker
        from src.data.models import Conversation

        async with get_async_session_maker()() as session:
            row = await session.get(Conversation, conversation_id)
            if row is not None:
                row.revision = int(getattr(row, "revision", 0) or 0) + 1
                session.add(row)
                await session.commit()
                await conversation_events.publish(
                    conversation_id,
                    "message_updated",
                    {"revision": row.revision},
                    actor=uid,
                    revision=row.revision,
                )
    except Exception:
        pass
    return ChatSyncResponse(
        text=result.get("text") or "",
        conversation_id=conversation_id,
        session_id=conversation_id,
        profile=profile_name,
        success=bool(result.get("success", True)),
        charts=charts,
        error=(result.get("error") or None),
    )
