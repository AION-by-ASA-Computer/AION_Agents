"""Built-in in-process SQL QueryMemory tools (merge into agent tool list).

Since phase 4 of ``PLAN_projects_phases.md`` the queries are personal: every
tool works on the queries of the user who is chatting, limited to the
databases reachable from the active profile (``database_key.py``), in
classic and project chats alike. There is no project argument any more.
"""

from __future__ import annotations

import asyncio
import json
import os
from typing import Any, List, Optional

from haystack.tools import Tool

from src.memory.sql_query_memory import sql_query_memory, sql_query_memory_enabled
from src.runtime.sql_query_memory_context import get_sql_qm_turn_context

SQL_QM_BUILTIN_TOOL_NAMES = (
    "sql_memory_search",
    "sql_memory_save",
    "sql_memory_update",
    "sql_memory_delete",
    "sql_memory_list_saved",
)


def sql_native_tools_enabled() -> bool:
    if not sql_query_memory_enabled():
        return False
    return os.getenv("AION_SQL_QM_NATIVE_TOOLS", "1").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )


def profile_wants_sql_query_memory(profile) -> bool:
    groups = getattr(profile, "native_tool_groups", None) or []
    if "sql_query_memory" in groups:
        return True
    servers = getattr(profile, "mcp_servers", None) or []
    return any(s in servers for s in ("toolbox-postgres", "toolbox-mysql"))


def _run_async(coro) -> Any:
    from src.main import _GLOBAL_LOOP

    loop = _GLOBAL_LOOP
    if not loop:
        try:
            loop = asyncio.get_event_loop()
        except RuntimeError:
            pass
    if not loop:
        raise RuntimeError("No event loop for SQL QueryMemory tools")
    fut = asyncio.run_coroutine_threadsafe(coro, loop)
    return fut.result(timeout=float(os.getenv("AION_SQL_QM_TOOL_TIMEOUT_SEC", "60")))


def _resolve_ctx(
    session_id: str, user_id: str, profile_slug: str
) -> tuple[str, str, str]:
    """``(tenant, user, profile)`` of the turn (fallback: build-time values).

    The user is always who is chatting: saved queries are personal, also in
    project chats (phase 4 of ``PLAN_projects_phases.md``).
    """
    turn = get_sql_qm_turn_context(session_id)
    if turn and turn.session_id == session_id:
        return turn.tenant_id, turn.user_id, turn.profile_slug
    tenant = (os.getenv("AION_DEFAULT_TENANT_ID") or "default").strip() or "default"
    return tenant, user_id, profile_slug


async def _profile_db_keys(tenant: str, uid: str, prof: str) -> Optional[List[str]]:
    """Databases reachable from the active profile (``None`` = no filter)."""
    from src.memory.sql_query_memory.database_key import profile_database_keys

    return await profile_database_keys(prof, user_id=uid, tenant_id=tenant)


async def _last_run_database_key(
    session_id: str, tenant: str, uid: str
) -> Optional[str]:
    """Database of the last successful SQL execution of the turn (or ``None``)."""
    from src.memory.sql_query_memory.database_key import database_key_for_server

    turn = get_sql_qm_turn_context(session_id)
    server = ((turn.last_success or {}).get("server") if turn else None) or ""
    if not server:
        return None
    return await database_key_for_server(server, user_id=uid, tenant_id=tenant)


def _mutation_result(ok: bool, err: str, entry_id: int) -> str:
    """JSON tool output of an update / delete."""
    if ok:
        return json.dumps({"ok": True, "id": entry_id}, ensure_ascii=False)
    return json.dumps(
        {
            "ok": False,
            "id": entry_id,
            "error": err,
            "message": sql_query_memory.format_mutation_error(err, entry_id=entry_id),
        },
        ensure_ascii=False,
    )


def build_sql_query_memory_haystack_tools(
    session_id: str, user_id: str, profile_slug: str
) -> List[Tool]:
    """The ``sql_memory_*`` tools bound to one chat session."""

    def sql_memory_search_fn(
        request: str,
        verified_only: bool = False,
        sql_draft: str = "",
    ) -> str:
        from src.runtime.sql_query_memory_gate import (
            block_exploration_tool_if_sql_cache,
        )

        blocked = block_exploration_tool_if_sql_cache(
            "sql_query_memory", "sql_memory_search", session_id, {}
        )
        if blocked:
            return blocked
        tenant, uid, prof = _resolve_ctx(session_id, user_id, profile_slug)

        async def _run() -> str:
            hits = await sql_query_memory.search(
                request_text=request,
                tenant_id=tenant,
                user_id=uid,
                database_keys=await _profile_db_keys(tenant, uid, prof),
                sql_draft=sql_draft or None,
                limit=5,
                verified_only=verified_only,
            )
            return sql_query_memory.format_search_results_markdown(hits)

        return _run_async(_run())

    def sql_memory_save_fn(
        request: str,
        sql: str,
        is_verified: bool = False,
        tables_used: Optional[List[str]] = None,
    ) -> str:
        tenant, uid, _prof = _resolve_ctx(session_id, user_id, profile_slug)

        async def _run() -> str:
            db_key = await _last_run_database_key(session_id, tenant, uid)
            eid = await sql_query_memory.save(
                request_text=request,
                sql_text=sql,
                tenant_id=tenant,
                user_id=uid,
                database_key=db_key,
                is_verified=is_verified,
                tables_used=tables_used,
            )
            if eid < 0:
                return json.dumps(
                    {"ok": False, "error": "save_failed_or_disabled"},
                    ensure_ascii=False,
                )
            return json.dumps(
                {"ok": True, "id": eid, "database": db_key or "unknown"},
                ensure_ascii=False,
            )

        return _run_async(_run())

    def sql_memory_update_fn(
        id: int,
        request: str = "",
        sql: str = "",
        is_verified: Optional[bool] = None,
    ) -> str:
        tenant, uid, _prof = _resolve_ctx(session_id, user_id, profile_slug)

        async def _run() -> str:
            ok, err = await sql_query_memory.update_entry(
                id,
                user_request=request or None,
                sql_text=sql or None,
                is_verified=is_verified,
                user_id=uid,
                tenant_id=tenant,
            )
            return _mutation_result(ok, err, id)

        return _run_async(_run())

    def sql_memory_delete_fn(id: int) -> str:
        tenant, uid, _prof = _resolve_ctx(session_id, user_id, profile_slug)

        async def _run() -> str:
            ok, err = await sql_query_memory.delete_entry(
                id, user_id=uid, tenant_id=tenant
            )
            return _mutation_result(ok, err, id)

        return _run_async(_run())

    def sql_memory_list_saved_fn(limit: int = 50, verified_only: bool = False) -> str:
        tenant, uid, prof = _resolve_ctx(session_id, user_id, profile_slug)

        async def _run() -> str:
            rows = await sql_query_memory.list_queries(
                tenant_id=tenant,
                user_id=uid,
                verified_only=verified_only,
                database_keys=await _profile_db_keys(tenant, uid, prof),
                limit=min(max(int(limit), 1), 200),
            )
            return sql_query_memory.format_list_results_markdown(rows)

        return _run_async(_run())

    return [
        Tool(
            name="sql_memory_search",
            description=(
                "[SQL QueryMemory] Semantic search among **your** validated SELECT queries "
                "on the databases of this profile. Call BEFORE generating new SQL. NOT for PromQL."
            ),
            function=sql_memory_search_fn,
            parameters={
                "type": "object",
                "properties": {
                    "request": {"type": "string"},
                    "verified_only": {"type": "boolean"},
                    "sql_draft": {"type": "string"},
                },
                "required": ["request"],
            },
        ),
        Tool(
            name="sql_memory_save",
            description=(
                "[SQL QueryMemory] Save a SELECT that just ran successfully to **your** "
                "query memory; it is tied to the database of the last successful execution "
                "in this turn. NOT for PromQL."
            ),
            function=sql_memory_save_fn,
            parameters={
                "type": "object",
                "properties": {
                    "request": {"type": "string"},
                    "sql": {"type": "string"},
                    "is_verified": {"type": "boolean"},
                    "tables_used": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["request", "sql"],
            },
        ),
        Tool(
            name="sql_memory_update",
            description=(
                "[SQL QueryMemory] Update one of your saved queries by id. "
                "Provide at least one of `request`, `sql`, or `is_verified`. "
                "Use sql_memory_list_saved to find valid ids. NOT for PromQL."
            ),
            function=sql_memory_update_fn,
            parameters={
                "type": "object",
                "properties": {
                    "id": {"type": "integer"},
                    "request": {"type": "string"},
                    "sql": {"type": "string"},
                    "is_verified": {"type": "boolean"},
                },
                "required": ["id"],
            },
        ),
        Tool(
            name="sql_memory_delete",
            description=(
                "[SQL QueryMemory] Delete one of your saved queries by id. "
                "Use sql_memory_list_saved to find valid ids. NOT for PromQL."
            ),
            function=sql_memory_delete_fn,
            parameters={
                "type": "object",
                "properties": {"id": {"type": "integer"}},
                "required": ["id"],
            },
        ),
        Tool(
            name="sql_memory_list_saved",
            description=(
                "[SQL QueryMemory] List your saved SQL queries for the databases of this "
                "profile. NOT semantic search."
            ),
            function=sql_memory_list_saved_fn,
            parameters={
                "type": "object",
                "properties": {
                    "limit": {"type": "integer"},
                    "verified_only": {"type": "boolean"},
                },
            },
        ),
    ]


def merge_builtin_sql_query_memory_tools(
    tools: List[Any], session_id: str, user_id: str, profile
) -> List[Any]:
    if not sql_native_tools_enabled() or not profile_wants_sql_query_memory(profile):
        return tools
    existing = {getattr(t, "name", None) for t in tools}
    profile_slug = getattr(profile, "slug", None) or getattr(profile, "name", "default")
    for haystack_tool in build_sql_query_memory_haystack_tools(
        session_id, user_id, str(profile_slug)
    ):
        name = getattr(haystack_tool, "name", None)
        if name and name not in existing:
            tools.append(haystack_tool)
            existing.add(name)
    return tools
