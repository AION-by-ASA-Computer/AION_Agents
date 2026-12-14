"""Pending MCP approval requests (form elicitation) waiting for the chat user.

Flow (see ``docs/mcp/native-http-elicitation.md``):

1. ``src/mcp_native_http.py`` gets ``resultType: input_required`` from a remote
   MCP server (e.g. Google Gmail) and calls the handler built by
   ``make_chat_elicitation_handler``.
2. ``request_user_choice`` stores the pending question (Redis, or the in-process
   LocalFallback in dev), emits the ``mcp_elicitation`` tool event on the live
   chat stream (chat-ui shows an approval card), then polls until answered.
3. chat-ui posts the choice to ``POST /v1/conversations/{id}/elicitations/{eid}``
   (``src/api/v1/elicitation.py``) which calls ``resolve_elicitation``.
4. The handler returns the answer; the transport replays the tool call.

If nobody answers within ``AION_MCP_ELICITATION_TIMEOUT_SEC`` (default 300 s)
the request is cancelled: the server then treats it as "Don't allow" and the
agent receives a tool error instead of hanging the turn.

Modelled on ``src/runtime/plan_wait_registry.py`` (same storage and polling),
so it behaves the same with or without a real Redis.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import threading
import time
import uuid
from typing import Any, Dict, Optional, Tuple

from src.mcp_native_http import ElicitationAnswer, ElicitationHandler, ElicitationPrompt
from src.runtime.redis_client import get_redis, redis_namespace_key

logger = logging.getLogger("aion.mcp.elicitation")

# Tool-event types on the chat stream (also declared in src/api/v1/sse_schema.py
# and handled in chat-ui lib/sse/reducer.ts).
EVENT_PENDING = "mcp_elicitation"
EVENT_RESOLVED = "mcp_elicitation_resolved"

# How often the waiting tool call checks for the user's answer.
_POLL_SEC = 0.5


def elicitation_timeout_sec() -> float:
    """Seconds a pending approval waits before being cancelled."""
    try:
        return max(10.0, float(os.getenv("AION_MCP_ELICITATION_TIMEOUT_SEC", "300")))
    except ValueError:
        return 300.0


def _key(elicitation_id: str) -> str:
    return redis_namespace_key("mcp", "elicitation", elicitation_id)


def _emit(session_id: str, event: Dict[str, Any]) -> None:
    """Push an event on the live chat stream of ``session_id`` (best effort)."""
    try:
        from src.runtime.tool_events import tool_event_bus

        tool_event_bus.put_event(session_id, event)
    except Exception as exc:
        logger.warning(
            "elicitation event not delivered session=%s: %s", session_id[:12], exc
        )


# ---------------------------------------------------------------------------
# One question per batch: coalescing and short-term reuse of answers
# ---------------------------------------------------------------------------
# The agent runs up to 4 tool calls in parallel (Haystack ToolInvoker), and
# Google asks one approval per call: "summarise my last 5 emails" would show 5
# cards for get_thread. Product rule: the user answers once per tool and turn.
#   * concurrent requests for the same conversation + server + tool share the
#     first card (followers wait for its answer, no extra card);
#   * an answer is reused for that tool for AION_MCP_ELICITATION_REUSE_SEC
#     (default 120 s, roughly one turn), so the calls of the next batch are not
#     asked again; 0 disables the reuse;
#   * an "always" choice (value containing ALWAYS) is reused for the whole
#     conversation (bounded by _ALWAYS_TTL_SEC), matching what the user chose.
# In-process state: valid because the backend runs with one worker (see
# CLAUDE.md, "--workers 1 is mandatory").

_AnswerKey = Tuple[str, str, str, str, str]  # session, user, server, tool, field

_lock = threading.Lock()
_inflight: Dict[_AnswerKey, str] = {}  # key -> elicitation id of the shown card
_recent: Dict[
    _AnswerKey, Tuple[ElicitationAnswer, float]
] = {}  # key -> (answer, expiry)
_ALWAYS_TTL_SEC = 12 * 3600.0
_MAX_RECENT = 2000


def elicitation_reuse_sec() -> float:
    """Seconds an answer is reused for further calls of the same tool (0 = never)."""
    try:
        return max(0.0, float(os.getenv("AION_MCP_ELICITATION_REUSE_SEC", "120")))
    except ValueError:
        return 120.0


def _answer_key(prompt: ElicitationPrompt, session_id: str, user_id: str) -> _AnswerKey:
    return (session_id, user_id, prompt.server_name, prompt.tool_name, prompt.field)


def _fits(prompt: ElicitationPrompt, answer: ElicitationAnswer) -> bool:
    """An accept can only be reused when its value is one of this prompt's choices."""
    if answer.action != "accept":
        return True
    return any(value == answer.value for value, _label in prompt.options)


def _reusable_answer(
    key: _AnswerKey, prompt: ElicitationPrompt
) -> Optional[ElicitationAnswer]:
    now = time.monotonic()
    with _lock:
        hit = _recent.get(key)
        if hit and hit[1] < now:
            _recent.pop(key, None)
            hit = None
    if hit and _fits(prompt, hit[0]):
        return hit[0]
    return None


def _remember(key: _AnswerKey, answer: ElicitationAnswer) -> None:
    """Store an explicit answer (a timeout/cancel is never reused)."""
    if answer.action == "cancel":
        return
    always = answer.action == "accept" and "ALWAYS" in str(answer.value or "").upper()
    ttl = _ALWAYS_TTL_SEC if always else elicitation_reuse_sec()
    if ttl <= 0:
        return
    now = time.monotonic()
    with _lock:
        if len(_recent) >= _MAX_RECENT:
            for k in [k for k, (_a, exp) in _recent.items() if exp < now]:
                _recent.pop(k, None)
            if len(_recent) >= _MAX_RECENT:  # still full: drop the oldest entry
                _recent.pop(next(iter(_recent)), None)
        _recent[key] = (answer, now + ttl)


async def request_user_choice(
    prompt: ElicitationPrompt,
    *,
    session_id: str,
    user_id: str,
    timeout_sec: Optional[float] = None,
) -> ElicitationAnswer:
    """Answer ``prompt`` for the chat user, asking at most once per tool and batch.

    Reuses a recent answer, joins a card already shown for the same tool, or
    shows a new card (``_ask_user``). See the block comment above for the rules.
    """
    key = _answer_key(prompt, session_id, user_id)
    reused = _reusable_answer(key, prompt)
    if reused is not None:
        logger.info(
            "MCP approval reused session=%s server=%s tool=%s action=%s",
            session_id[:12],
            prompt.server_name,
            prompt.tool_name,
            reused.action,
        )
        return reused

    timeout = float(
        timeout_sec if timeout_sec is not None else elicitation_timeout_sec()
    )
    eid = uuid.uuid4().hex
    with _lock:
        leader = _inflight.get(key)
        if leader is None:
            _inflight[key] = eid
    if leader is not None:
        # Same question already on screen: wait for that card's answer.
        answer = await _wait(leader, timeout, mark_expired=False)
        if _fits(prompt, answer):
            return answer
        return await _ask_user(
            prompt, eid, session_id=session_id, user_id=user_id, timeout=timeout
        )
    try:
        answer = await _ask_user(
            prompt, eid, session_id=session_id, user_id=user_id, timeout=timeout
        )
        _remember(key, answer)
        return answer
    finally:
        with _lock:
            if _inflight.get(key) == eid:
                _inflight.pop(key, None)


async def _ask_user(
    prompt: ElicitationPrompt,
    eid: str,
    *,
    session_id: str,
    user_id: str,
    timeout: float,
) -> ElicitationAnswer:
    """Show the approval card ``eid`` to the chat user and wait for the answer.

    Side effects: writes the pending state (TTL), emits ``mcp_elicitation`` and,
    at the end, ``mcp_elicitation_resolved`` on the chat stream.
    Returns ``cancel`` on timeout or storage failure (never raises), so the MCP
    server always gets an answer and the turn continues.
    """
    expires_at = time.time() + timeout
    allowed = [value for value, _label in prompt.options]
    state = {
        "state": "pending",
        "session_id": session_id,
        "user_id": user_id,
        "allowed": allowed,
        "created_at": time.time(),
    }
    r = get_redis()
    try:
        await r.set(_key(eid), json.dumps(state), ex=int(timeout) + 120)
    except Exception as exc:
        logger.error("elicitation set_pending failed eid=%s: %s", eid, exc)
        return ElicitationAnswer(action="cancel")

    # The card shows the server's own markdown message and its exact choices.
    _emit(
        session_id,
        {
            "type": EVENT_PENDING,
            "id": eid,
            "server": prompt.server_name,
            "tool_name": prompt.tool_name,
            "title": prompt.title,
            "message": prompt.message,
            "field": prompt.field,
            "options": [{"value": v, "label": label} for v, label in prompt.options],
            "expires_at": expires_at,
        },
    )
    logger.info(
        "MCP approval requested eid=%s session=%s server=%s tool=%s",
        eid,
        session_id[:12],
        prompt.server_name,
        prompt.tool_name,
    )

    answer = await _wait(eid, timeout)
    _emit(
        session_id,
        {
            "type": EVENT_RESOLVED,
            "id": eid,
            "status": "answered"
            if answer.action == "accept"
            else ("expired" if answer.action == "cancel" else "declined"),
            "choice": answer.value,
            # Label of the chosen option, so the persisted notice can show it
            # after a reload (the options themselves are not stored).
            "choice_label": next(
                (label for value, label in prompt.options if value == answer.value),
                None,
            ),
        },
    )
    return answer


async def _wait(
    eid: str, timeout: float, *, mark_expired: bool = True
) -> ElicitationAnswer:
    """Poll the stored state until it is resolved, expired or ``timeout`` elapses.

    ``mark_expired=False`` is used by callers sharing another call's card: only
    the card's owner marks it expired.
    """
    r = get_redis()
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            raw = await r.get(_key(eid))
        except Exception as exc:
            logger.warning("elicitation poll eid=%s: %s", eid, exc)
            raw = None
        if raw:
            try:
                data = json.loads(raw)
            except json.JSONDecodeError:
                data = {}
            if data.get("state") == "resolved":
                action = str(data.get("action") or "cancel")
                return ElicitationAnswer(action=action, value=data.get("value"))
            if data.get("state") == "expired":
                return ElicitationAnswer(action="cancel")
        await asyncio.sleep(_POLL_SEC)
    if not mark_expired:
        return ElicitationAnswer(action="cancel")
    # Timed out: mark it so a late click gets a clear "expired" answer.
    try:
        await r.set(_key(eid), json.dumps({"state": "expired"}), ex=600)
    except Exception:
        pass
    logger.info("MCP approval expired eid=%s", eid)
    return ElicitationAnswer(action="cancel")


async def resolve_elicitation(
    elicitation_id: str,
    *,
    session_id: str,
    user_id: str,
    action: str,
    value: Optional[str] = None,
) -> Dict[str, Any]:
    """Record the user's answer (called by the API endpoint).

    Security: the pending request must belong to the same conversation and
    user, and an ``accept`` value must be one of the choices the server offered
    (a client cannot invent e.g. ``ALLOW_TOOL_ALWAYS`` when it was not offered).
    Returns ``{"ok": True}`` or ``{"ok": False, "error": <code>}``.
    """
    if action not in ("accept", "decline", "cancel"):
        return {"ok": False, "error": "invalid_action"}
    r = get_redis()
    try:
        raw = await r.get(_key(elicitation_id))
    except Exception as exc:
        logger.error("elicitation resolve read failed eid=%s: %s", elicitation_id, exc)
        return {"ok": False, "error": "storage_unavailable"}
    if not raw:
        return {"ok": False, "error": "not_found"}
    try:
        cur = json.loads(raw)
    except json.JSONDecodeError:
        return {"ok": False, "error": "not_found"}
    if cur.get("state") == "expired":
        return {"ok": False, "error": "expired"}
    if cur.get("state") != "pending":
        return {"ok": False, "error": "already_answered"}
    if cur.get("session_id") != session_id or cur.get("user_id") != user_id:
        # Same answer as "missing": do not reveal other users' requests.
        return {"ok": False, "error": "not_found"}
    if action == "accept" and value not in (cur.get("allowed") or []):
        return {"ok": False, "error": "invalid_choice"}
    cur.update(
        {
            "state": "resolved",
            "action": action,
            "value": value if action == "accept" else None,
            "resolved_at": time.time(),
        }
    )
    try:
        await r.set(_key(elicitation_id), json.dumps(cur), ex=600)
    except Exception as exc:
        logger.error("elicitation resolve write failed eid=%s: %s", elicitation_id, exc)
        return {"ok": False, "error": "storage_unavailable"}
    return {"ok": True}


def make_chat_elicitation_handler(
    *, session_id: str, user_id: str
) -> Optional[ElicitationHandler]:
    """Handler that asks the user of ``session_id`` through the chat UI.

    Returns ``None`` when there is no chat session to ask (warm-up, admin
    probes): the transport then returns a clear "approval required" tool error.
    """
    from src.identity import sanitize_user_id

    sid = (session_id or "").strip()
    if not sid or sid.startswith("__"):
        return None
    # Same normalisation as the API side (chat_user_id_scope), so the owner
    # check in resolve_elicitation compares like with like.
    uid = sanitize_user_id(user_id or "")

    async def _handler(prompt: ElicitationPrompt) -> ElicitationAnswer:
        return await request_user_choice(prompt, session_id=sid, user_id=uid)

    return _handler
