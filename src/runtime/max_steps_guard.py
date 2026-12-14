"""Graceful end of a turn that runs out of agent steps (``max_agent_steps``).

Haystack's ``Agent`` stops its loop silently after ``max_agent_steps`` LLM
calls. When the last call still asks for a tool, the turn ends without any
text and the chat showed only the diagnostic "L'agente ha eseguito N chiamate
tool ma non ha scritto un riepilogo finale". This module makes the limit end
the turn with a real answer, in two layers:

1. **Last step without tools** (:func:`apply_final_step_guard`, called by the
   LLM wrapper ``LiteLLMChatGeneratorWrapper`` before every agent call): when
   the call about to run is the last one the loop allows, the request gets
   ``tool_choice="none"`` plus the ``MAX_STEPS_PROMPT`` system message, so the
   model can only write the summary of what it did. The tool list itself is
   **not** removed: ``agent.tools`` and the live run inputs stay as they are,
   so tools loaded during the turn (``tool_search``, skills, tool groups) are
   still there for the next question and nothing has to be rediscovered.
2. **Summary fallback** (:func:`build_limit_summary`, called by
   ``post_turn.finalize_turn_outcome``): if the turn still ended on a limit
   without text (a provider that ignores ``tool_choice``, or the
   ``max_tool_calls`` guard), one extra LLM call without tools turns the
   turn's tool calls and results, sent as plain text, into the answer
   "this is where I got to, but I hit the limit: ...".

Kill switch: ``AION_MAX_STEPS_GRACEFUL=0`` restores the previous behaviour.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import os
from typing import Any, Dict, List, Optional, Tuple

from haystack.dataclasses import ChatMessage

logger = logging.getLogger("aion.max_steps_guard")

#: Max characters of one tool argument / result put in the fallback transcript.
_ITEM_CHARS = 1500
#: Max characters of the whole fallback transcript (keeps the extra call cheap
#: and inside any context window).
_TRANSCRIPT_CHARS = 14000

#: Stop reasons that mean "a turn limit ended the loop" (not a cancel or a
#: guard with its own message). ``completed`` / empty is the silent end of the
#: Haystack loop, which is a limit only when the step count says so.
_TOOL_LIMIT_STOP = "tool_calls_limit"

#: System prompt of the fallback summary call.
LIMIT_SUMMARY_PROMPT = (
    "You are the assistant of this conversation. You were working on the "
    "user's request with tools, but the turn hit its limit ({limit}) before "
    "you wrote an answer. Tools are no longer available.\n\n"
    "Write the answer now, in the same language as the user's request:\n"
    "1. Start by saying that this is the point you reached and that you "
    "stopped because you hit the limit of {limit_short}.\n"
    "2. Summarise what you did and the useful results you obtained (data, "
    "files written, findings), with the concrete details from the tool "
    "results below. Never invent results that are not there.\n"
    "3. List what is still missing to complete the request, and tell the user "
    "they can reply «Continua» (or raise the limit) to go on.\n"
    "Do not mention internal tool names unless useful; be concise."
)


def graceful_enabled() -> bool:
    """True unless ``AION_MAX_STEPS_GRACEFUL`` turns the behaviour off."""
    return os.getenv("AION_MAX_STEPS_GRACEFUL", "1").strip().lower() not in (
        "0",
        "false",
        "no",
        "off",
    )


def _turn_runtime() -> Optional[Dict[str, Any]]:
    """Runtime dict of the running turn (``turn_compaction``), or None."""
    try:
        from src.runtime.turn_compaction import resolve_turn_runtime

        rt = resolve_turn_runtime()
    except Exception:
        return None
    return rt if isinstance(rt, dict) else None


def _step_cap(rt: Dict[str, Any]) -> int:
    """Effective ``max_agent_steps`` of the turn (0 = unknown / unlimited)."""
    raw = rt.get("effective_max_agent_steps")
    if raw is None:
        agent = rt.get("agent")
        raw = getattr(agent, "max_agent_steps", None) if agent is not None else None
    try:
        return max(0, int(raw or 0))
    except (TypeError, ValueError):
        return 0


def next_agent_step(tools: Any) -> Optional[int]:
    """Number the agent step about to start, or None for a side call.

    Called by the telemetry wrapper of ``src/main.py`` right before the LLM
    wrapper runs :func:`apply_final_step_guard` (which does the increment),
    hence ``+ 1``. Calls without tools are not agent steps.
    """
    if not tools:
        return None
    rt = _turn_runtime()
    if rt is None:
        return None
    return int(rt.get("agent_llm_calls") or 0) + 1


def agent_llm_calls() -> int:
    """Agent-loop LLM calls started in the running turn (see
    :func:`apply_final_step_guard`); 0 outside a turn."""
    rt = _turn_runtime()
    return int(rt.get("agent_llm_calls") or 0) if rt else 0


def apply_final_step_guard(
    messages: List[ChatMessage],
    generation_kwargs: Optional[Dict[str, Any]],
    tools: Optional[Any],
) -> Tuple[List[ChatMessage], Optional[Dict[str, Any]]]:
    """Count one agent LLM call and, on the last allowed one, forbid tools.

    Called by the LLM wrapper right before each generator call. Only calls
    that carry ``tools`` count: those are the steps of the agent loop (side
    calls of the same generator, e.g. compaction summaries, pass no tools and
    are left alone). The counter lives in the turn runtime, which is reset at
    every turn, so the limit is per question, never per chat.

    On the last step (``calls_before == max_agent_steps - 1``) it returns a
    copy of ``messages`` with ``MAX_STEPS_PROMPT`` appended (the agent state is
    not touched, so the prompt does not leak into the saved history) and a
    copy of ``generation_kwargs`` with ``tool_choice="none"``. The tools stay
    in the request: removing them would make some providers reject a history
    that contains tool calls, and keeping them leaves every loaded tool in
    place for the next question. Returns the inputs unchanged otherwise.
    """
    if not tools:
        return messages, generation_kwargs
    rt = _turn_runtime()
    if rt is None:
        return messages, generation_kwargs
    # Counted even with the kill switch off: the "step N" label of chat-ui
    # (llm_step SSE event, see src/main.py telemetry wrapper) reads it.
    calls_before = int(rt.get("agent_llm_calls") or 0)
    rt["agent_llm_calls"] = calls_before + 1
    if not graceful_enabled():
        return messages, generation_kwargs
    cap = _step_cap(rt)
    if cap <= 0 or calls_before < cap - 1:
        return messages, generation_kwargs

    from src.runtime.doom_loop import MAX_STEPS_PROMPT

    rt["max_steps_final_call"] = True
    gk = dict(generation_kwargs or {})
    # "none": the model must answer with text. Unsupported by a provider ->
    # dropped by LiteLLM (drop_params) and the summary fallback covers it.
    gk["tool_choice"] = "none"
    logger.info(
        "max_steps_guard: last agent step %d/%d, tools disabled for this call "
        "(session=%s)",
        calls_before + 1,
        cap,
        str(rt.get("session_id") or "")[:12],
    )
    return list(messages) + [ChatMessage.from_system(MAX_STEPS_PROMPT)], gk


def limit_reason(
    *, stop_reason: str, llm_steps: int, max_agent_steps: Optional[int]
) -> Optional[str]:
    """Which turn limit ended the loop: ``"steps"``, ``"tool_calls"`` or None.

    ``steps`` when the loop ended silently (``completed``) after using every
    allowed step; ``tool_calls`` when the per-turn tool-call guard stopped it.
    Cancels and every other guard return None (they have their own message).
    """
    if not graceful_enabled():
        return None
    if stop_reason == _TOOL_LIMIT_STOP:
        return "tool_calls"
    if stop_reason not in ("completed", ""):
        return None
    try:
        cap = int(max_agent_steps or 0)
    except (TypeError, ValueError):
        cap = 0
    if cap > 0 and llm_steps >= cap:
        return "steps"
    return None


def _clip(text: str, limit: int) -> str:
    text = (text or "").strip()
    return text if len(text) <= limit else text[:limit] + " …[troncato]"


def build_turn_transcript(new_messages: List[Any]) -> str:
    """Plain-text account of the turn: assistant notes, tool calls and results.

    Sent as text (not as tool messages) so the summary call needs no tool
    definitions on any provider. Each item and the whole text are clipped;
    when too long the **latest** part is kept, since the latest results are
    usually what the answer is about.
    """
    from src.haystack_chat import chat_message_text

    lines: List[str] = []
    for msg in new_messages or []:
        role = getattr(msg, "role", None)
        role_s = role.value if hasattr(role, "value") else str(role or "")
        for tc in getattr(msg, "tool_calls", None) or []:
            name = getattr(tc, "tool_name", None) or "tool"
            args = getattr(tc, "arguments", None)
            lines.append(f"[tool call] {name} {_clip(str(args or ''), _ITEM_CHARS)}")
        for res in getattr(msg, "tool_call_results", None) or []:
            origin = getattr(res, "origin", None)
            name = getattr(origin, "tool_name", None) or "tool"
            err = " (ERROR)" if getattr(res, "error", False) else ""
            lines.append(
                f"[tool result{err}] {name}: "
                f"{_clip(str(getattr(res, 'result', '') or ''), _ITEM_CHARS)}"
            )
        if role_s == "assistant":
            text = ""
            try:
                text = chat_message_text(msg) or ""
            except Exception:
                text = ""
            if text.strip():
                lines.append(f"[assistant note] {_clip(text, _ITEM_CHARS)}")
    transcript = "\n".join(lines)
    if len(transcript) > _TRANSCRIPT_CHARS:
        transcript = "…[parte iniziale omessa]\n" + transcript[-_TRANSCRIPT_CHARS:]
    return transcript


async def _run_generator(generator: Any, messages: List[ChatMessage]) -> str:
    """One non-streaming call of the agent's generator, without tools."""
    run_async = getattr(generator, "run_async", None)
    if run_async is not None and inspect.iscoroutinefunction(run_async):
        result = await run_async(messages=messages)
    else:
        result = await asyncio.to_thread(generator.run, messages=messages)
    from src.haystack_chat import chat_message_text

    replies = (result or {}).get("replies") or [] if isinstance(result, dict) else []
    for reply in reversed(replies):
        text = (chat_message_text(reply) or "").strip()
        if text:
            return text
    return ""


async def build_limit_summary(
    *,
    agent: Any,
    reason: str,
    user_request: str,
    new_messages: List[Any],
    max_agent_steps: Optional[int],
    max_tool_calls: Optional[int] = None,
    timeout_sec: float = 90.0,
) -> str:
    """Ask the model for the "I got this far, then hit the limit" answer.

    Side effect: one LLM call on ``agent.chat_generator`` (no tools). Returns
    the text, or "" when there is nothing to summarise or the call fails (the
    caller then keeps the diagnostic warning). Never raises.
    """
    generator = getattr(agent, "chat_generator", None)
    if generator is None:
        return ""
    transcript = build_turn_transcript(new_messages)
    if not transcript.strip():
        return ""
    if reason == "tool_calls":
        limit = f"max tool calls per turn = {max_tool_calls or '?'}"
        limit_short = "tool calls per question"
    else:
        limit = f"max agent steps per turn = {max_agent_steps or '?'}"
        limit_short = "steps per question"
    system = LIMIT_SUMMARY_PROMPT.format(limit=limit, limit_short=limit_short)
    user = (
        f"User's request:\n{_clip(user_request, 4000) or '(not available)'}\n\n"
        f"What you did in this turn:\n{transcript}"
    )
    try:
        text = await asyncio.wait_for(
            _run_generator(
                generator,
                [ChatMessage.from_system(system), ChatMessage.from_user(user)],
            ),
            timeout=timeout_sec,
        )
    except Exception as exc:
        logger.warning("max_steps_guard: limit summary failed: %s", exc)
        return ""
    return text.strip()
