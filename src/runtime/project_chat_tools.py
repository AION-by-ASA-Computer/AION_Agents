"""Read-only tools of the project assistant chat: list, search and read the
chats of the project (logic and visibility rule in ``src/projects/overview.py``).

Built by ``src.main.build_all_tools`` only for overview chats. The scope is
resolved server-side from the session on every call, so a model-supplied chat
id can never reach a chat the user may not read. Event emission and the async
bridge follow ``src/runtime/dataset_tools.py``.
"""

from __future__ import annotations

import json
from typing import Any, Awaitable, Callable, Dict, List

from haystack.tools import Tool

from src.projects import overview
from src.runtime.native_tool_events import (
    emit_tool_end,
    emit_tool_error,
    emit_tool_start,
)


def _wrap(payload: Dict[str, Any]) -> str:
    """Frame chat text as untrusted data (other members wrote part of it)."""
    body = json.dumps(payload, ensure_ascii=False, default=str)
    # A message must not be able to close the wrapper and inject instructions.
    body = body.replace("</untrusted_chat_content", "&lt;/untrusted_chat_content")
    return f"<untrusted_chat_content>\n{body}\n</untrusted_chat_content>"


def _run_tool(
    session_id: str,
    name: str,
    inp: Dict[str, Any],
    call: Callable[[], Awaitable[Dict[str, Any]]],
) -> str:
    """Run one tool call with the usual start/end/error events."""
    from src.runtime.dataset_tools import _run_async

    call_id = emit_tool_start(session_id, name, inp)
    try:
        out = _wrap(_run_async(call()))
        emit_tool_end(session_id, name, call_id, out[:24000])
        return out
    except Exception as exc:  # noqa: BLE001 - reported to the model, not raised
        emit_tool_error(session_id, name, call_id, str(exc))
        return json.dumps({"error": str(exc)})


def build_project_chat_tools(session_id: str) -> List[Tool]:
    """The three tools, bound to one overview chat session."""

    def project_chats_list(offset: int = 0, limit: int = 30) -> str:
        return _run_tool(
            session_id,
            "project_chats_list",
            {"offset": offset, "limit": limit},
            lambda: overview.list_chats(session_id, offset=offset, limit=limit),
        )

    def project_chats_search(query: str, limit: int = 20) -> str:
        return _run_tool(
            session_id,
            "project_chats_search",
            {"query": (query or "")[:200], "limit": limit},
            lambda: overview.search_chats(session_id, query, limit=limit),
        )

    def project_chat_read(chat_id: str, offset: int = 0, limit: int = 30) -> str:
        return _run_tool(
            session_id,
            "project_chat_read",
            {"chat_id": chat_id, "offset": offset},
            lambda: overview.read_chat(session_id, chat_id, offset=offset, limit=limit),
        )

    paging = {
        "offset": {"type": "integer", "minimum": 0},
        "limit": {"type": "integer", "minimum": 1, "maximum": 100},
    }
    return [
        Tool(
            name="project_chats_list",
            description=(
                "List the project chats you can read (the user's own and the shared "
                "ones), most recently updated first. Use it for recaps and overviews."
            ),
            function=project_chats_list,
            parameters={"type": "object", "properties": paging},
        ),
        Tool(
            name="project_chats_search",
            description=(
                "Full-text search in the messages of the project chats you can read. "
                "Pass keywords, not a full sentence. Returns excerpts with chat title, "
                "author and link."
            ),
            function=project_chats_search,
            parameters={
                "type": "object",
                "properties": {"query": {"type": "string"}, "limit": paging["limit"]},
                "required": ["query"],
            },
        ),
        Tool(
            name="project_chat_read",
            description="Read the messages of one project chat, in order (paged).",
            function=project_chat_read,
            parameters={
                "type": "object",
                "properties": {"chat_id": {"type": "string"}, **paging},
                "required": ["chat_id"],
            },
        ),
    ]
