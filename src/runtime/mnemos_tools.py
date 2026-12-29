"""Built-in in-process Mnemos memory tools (``memory_recall``, ``memory_note``,
``memory_forget``).

Decision D9 of ``PLAN_projects.md``: in classic chats ``memory_forget`` works
on the caller's personal notes as always; in a project chat the shared
project memory cannot be deleted by members, so the tool is exposed only to
the project owner. In both cases it acts only on notes of the current user or
of the active project.
"""

from __future__ import annotations

import asyncio
import json
import os
from typing import Any, List, Optional

from haystack.tools import Tool

from src.memory.mnemos.orchestrator import mnemos_orchestrator
from src.runtime.mnemos_context import get_mnemos_turn_context
from src.runtime.native_tool_events import (
    emit_tool_end,
    emit_tool_error,
    emit_tool_start,
)


MNEMOS_BUILTIN_TOOL_NAMES = (
    "memory_recall",
    "memory_note",
    "memory_forget",
)


def mnemos_native_tools_enabled() -> bool:
    return os.getenv("AION_MNEMOS_NATIVE_TOOLS", "1").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )


def mnemos_readonly_tools() -> bool:
    return os.getenv("AION_MNEMOS_READONLY_TOOLS", "0").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )


def profile_wants_mnemos(profile) -> bool:
    """True when the profile lists the ``mnemos`` native tool group.

    The group gates *everything* Mnemos does for a turn, not only the
    ``memory_*`` tools: wake-up injection of stored notes and post-turn
    extraction are skipped too, so a profile without ``mnemos`` neither
    reads nor writes long-term memory (see docs/memory/mnemos.md).
    """
    groups = getattr(profile, "native_tool_groups", None) or []
    return "mnemos" in groups


def profile_name_wants_mnemos(profile_name: Optional[str]) -> bool:
    """Resolve ``profile_name`` (slug or display name) and apply :func:`profile_wants_mnemos`.

    Used by the turn pipeline, which only carries the profile name. An unknown
    or empty name returns True so callers outside a profile (benchmarks,
    maintenance jobs) keep the historical always-on behaviour.
    """
    name = (profile_name or "").strip()
    if not name:
        return True
    try:
        from src.agent_profile import profile_manager

        profile = profile_manager.get_profile(name)
    except Exception:
        return True
    if profile is None:
        return True
    return profile_wants_mnemos(profile)


def _run_async(coro) -> Any:
    from src.main import _GLOBAL_LOOP

    loop = _GLOBAL_LOOP
    if not loop:
        try:
            loop = asyncio.get_event_loop()
        except RuntimeError:
            pass
    if not loop:
        raise RuntimeError("No event loop for Mnemos tools")
    fut = asyncio.run_coroutine_threadsafe(coro, loop)
    return fut.result(timeout=float(os.getenv("AION_MNEMOS_TOOL_TIMEOUT_SEC", "60")))


def _resolve_ctx(
    session_id: str,
    user_id: str,
    profile_slug: str,
) -> tuple[str, str, str, Optional[str]]:
    turn = get_mnemos_turn_context(session_id)
    if turn and turn.session_id == session_id:
        return turn.tenant_id, turn.user_id, turn.profile_slug, turn.project_slug
    tenant = (os.getenv("AION_DEFAULT_TENANT_ID") or "default").strip() or "default"
    return tenant, user_id, profile_slug, None


def build_memory_recall_tool(session_id: str, user_id: str, profile=None) -> Tool:
    _ = profile

    def memory_recall(
        query: str,
        scope: str = "auto",
        mode: str = "current",
        limit: Optional[int] = None,
    ) -> str:
        tenant, uid, _prof, project = _resolve_ctx(session_id, user_id, "")
        inp = {"query": query, "scope": scope, "mode": mode, "limit": limit}
        call_id = emit_tool_start(session_id, "memory_recall", inp)
        try:
            rows = _run_async(
                mnemos_orchestrator.recall_notes(
                    tenant_id=tenant,
                    user_id=uid,
                    query=query,
                    scope_name=scope,
                    mode=mode,
                    active_project_slug=project,
                    limit=limit,
                )
            )
            out = json.dumps({"results": rows}, ensure_ascii=False)
            emit_tool_end(session_id, "memory_recall", call_id, out[:24000])
            return out
        except Exception as exc:
            emit_tool_error(session_id, "memory_recall", call_id, str(exc))
            raise

    props: dict[str, Any] = {
        "query": {"type": "string", "description": "Free-text search query"},
        "scope": {
            "type": "string",
            "enum": ["auto", "user", "project", "global"],
            "default": "auto",
            "description": "auto = user + active project (recommended)",
        },
        "mode": {
            "type": "string",
            "enum": ["current", "historical"],
            "default": "current",
        },
    }
    if os.getenv("AION_MNEMOS_RECALL_LIMIT_EXPOSED", "1") == "1":
        props["limit"] = {
            "type": "integer",
            "minimum": 1,
            "maximum": 50,
            "description": "Max notes to return (default from AION_MNEMOS_RECALL_LIMIT)",
        }

    return Tool(
        name="memory_recall",
        description=(
            "Search long-term Mnemos memory notes by text. Default scope=auto searches "
            "user + active project. Use scope=project for benchmark trajectory memory. "
            "This searches SAVED NOTES only, NOT document contents: for questions about "
            "documents, tests, reports, project files or company knowledge, you MUST "
            "call dataset_search / dataset_grep first when datasets are available. "
            "A memory note saying data is missing does NOT prove absence. "
            "Do NOT use for raw chat history (use session_search when available)."
        ),
        function=memory_recall,
        parameters={
            "type": "object",
            "properties": props,
            "required": ["query"],
        },
    )


def build_memory_note_tool(session_id: str, user_id: str, profile=None) -> Tool:
    _ = profile

    def memory_note(
        text: str,
        scope: str = "user",
        category: str = "fact",
        importance: int = 4,
        supersede_hint: Optional[str] = None,
    ) -> str:
        tenant, uid, prof, project = _resolve_ctx(session_id, user_id, "")
        # The project assistant reads private chats: whatever it saves stays in
        # the personal memory, never in the shared project one.
        from src.projects.overview import overview_session_cached

        if overview_session_cached(session_id):
            project, scope = None, "user"
        inp = {"text": text[:200], "scope": scope, "category": category}
        if supersede_hint:
            inp["supersedes_hint"] = supersede_hint[:120]
        call_id = emit_tool_start(session_id, "memory_note", inp)
        try:
            out = _run_async(
                mnemos_orchestrator.add_note(
                    tenant_id=tenant,
                    user_id=uid,
                    text=text,
                    scope_name=scope,
                    category=category,
                    importance=importance,
                    active_project_slug=project,
                    source_session_id=session_id,
                    supersede_hint=supersede_hint,
                    # The author defaults to who is chatting (``uid``); the
                    # profile is shown next to it in the project memory.
                    source_profile=prof or None,
                )
            )
            payload = json.dumps(out, ensure_ascii=False)
            emit_tool_end(session_id, "memory_note", call_id, payload[:24000])
            return payload
        except Exception as exc:
            emit_tool_error(session_id, "memory_note", call_id, str(exc))
            raise

    return Tool(
        name="memory_note",
        description=(
            "Persist a durable memory note (facts, user preferences, decisions, lessons learned). "
            "MUST be called whenever saving or memorizing information for the active user or project. "
            "Do NOT merely output text stating you memorized it without calling this tool. "
            "Never persist a claim that documents/data are missing unless the available "
            "document datasets were searched in this turn."
        ),
        function=memory_note,
        parameters={
            "type": "object",
            "properties": {
                "text": {
                    "type": "string",
                    "description": "One-line note, max 500 chars",
                },
                "scope": {
                    "type": "string",
                    "enum": ["user", "project", "global"],
                },
                "category": {
                    "type": "string",
                    "enum": [
                        "preference",
                        "fact",
                        "event",
                        "decision",
                        "pitfall",
                        "task",
                    ],
                },
                "importance": {"type": "integer", "minimum": 1, "maximum": 5},
                "supersede_hint": {
                    "type": "string",
                    "description": (
                        "Brief description of an older fact this note replaces; "
                        "used to link supersession chains"
                    ),
                },
            },
            "required": ["text"],
        },
    )


# Who gets ``memory_forget`` (decision D9 of PLAN_projects.md): everybody in a
# classic chat (personal memory, unchanged), only the project owner in a
# project chat (members must not delete the shared project memory, not even
# through the agent). The agent factory (``src.main.get_agent``) records the
# decision per (session, user) before building the tools; the tool is not
# built at all when refused (an unexposed tool is better than a tool that
# always fails). Key = (session_id, user_id); missing key = not allowed.
_FORGET_ALLOWED: dict[tuple[str, str], bool] = {}


def set_memory_forget_allowed(session_id: str, user_id: str, allowed: bool) -> None:
    """Record whether the caller of ``session_id`` may use ``memory_forget``.

    Called by ``get_agent`` on every build (the flag is also part of the agent
    cache key, so a promotion / demotion rebuilds the tools).
    """
    _FORGET_ALLOWED[(session_id or "", user_id or "")] = bool(allowed)


def forget_session_flags(session_id: str) -> None:
    """Drop the flags of a session (``src.main.evict_session_agents``)."""
    for key in [k for k in _FORGET_ALLOWED if k[0] == session_id]:
        _FORGET_ALLOWED.pop(key, None)


def memory_forget_allowed(session_id: str, user_id: str) -> bool:
    """True if ``set_memory_forget_allowed`` granted the tool for this caller."""
    return _FORGET_ALLOWED.get((session_id or "", user_id or ""), False)


async def _forget_in_scope(
    note_id: int, *, tenant: str, user_id: str, project: Optional[str]
) -> dict:
    """Forget ``note_id`` only when it belongs to the conversation's scopes.

    Allowed: the caller's personal notes, and notes of the active project when
    the caller may edit that project's memory by hand (owner, D9). Never
    another user's notes nor the legacy ``project:default`` drawer: the LLM
    picks the id, so the id alone must not reach notes outside the chat.
    """
    from src.memory.mnemos import store
    from src.memory.mnemos.scope import usable_project_slug, project_scope, user_scope

    note = await store.get_note(note_id)
    if note is None:
        return {"ok": False, "note_id": note_id, "error": "note_not_found"}
    allowed = {user_scope(tenant, user_id).as_tuple()}
    slug = usable_project_slug(project)
    if slug:
        allowed.add(project_scope(tenant, slug).as_tuple())
    if (note.tenant_id, note.scope_type, note.scope_key) not in allowed:
        return {"ok": False, "note_id": note_id, "error": "note_out_of_scope"}
    if note.scope_type == "project":
        # Re-checked at call time: ownership may have changed since the build.
        from src.projects.service import can_edit_project_memory

        if not await can_edit_project_memory(user_id, slug, tenant):
            return {"ok": False, "note_id": note_id, "error": "project_owner_only"}
    ok = await store.forget_note(note_id, hard=False)
    return {"ok": ok, "note_id": note_id}


def build_memory_forget_tool(session_id: str, user_id: str, profile=None) -> Tool:
    """``memory_forget``, when ``get_agent`` allowed it for this caller (D9);
    raises ``ValueError`` (= tool skipped by the loaders) otherwise."""
    _ = profile
    if not memory_forget_allowed(session_id, user_id):
        raise ValueError("memory_forget not allowed for this caller in this chat")

    def memory_forget(note_id: int) -> str:
        call_id = emit_tool_start(session_id, "memory_forget", {"note_id": note_id})
        try:
            if not memory_forget_allowed(session_id, user_id):
                out = {"ok": False, "note_id": note_id, "error": "not_allowed"}
            else:
                tenant, uid, _prof, project = _resolve_ctx(session_id, user_id, "")
                out = _run_async(
                    _forget_in_scope(
                        note_id, tenant=tenant, user_id=uid, project=project
                    )
                )
            payload = json.dumps(out, ensure_ascii=False)
            emit_tool_end(session_id, "memory_forget", call_id, payload)
            return payload
        except Exception as exc:
            emit_tool_error(session_id, "memory_forget", call_id, str(exc))
            raise

    return Tool(
        name="memory_forget",
        description=(
            "Mark a memory note of the current user or of the active project as "
            "superseded when the user asks to correct or delete it."
        ),
        function=memory_forget,
        parameters={
            "type": "object",
            "properties": {
                "note_id": {"type": "integer", "description": "LTM note id to forget"},
            },
            "required": ["note_id"],
        },
    )


def load_mnemos_tools(profile, session_id: str, user_id: str) -> List[Tool]:
    if not mnemos_native_tools_enabled() or not profile_wants_mnemos(profile):
        return []
    tools: List[Tool] = [build_memory_recall_tool(session_id, user_id, profile)]
    if not mnemos_readonly_tools():
        tools.append(build_memory_note_tool(session_id, user_id, profile))
        if memory_forget_allowed(session_id, user_id):
            tools.append(build_memory_forget_tool(session_id, user_id, profile))
    return tools
