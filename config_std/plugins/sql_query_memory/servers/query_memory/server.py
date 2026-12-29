"""MCP server ``query_memory``: the user's own SQL queries, saved and reused.

Four tools and nothing to configure: search before writing a query, save the one
that worked, list, delete. Used by the agents that have the AION plugin; editing
and marking as verified are in the chat-ui panel. Agents with the native group
``sql_query_memory`` get the ``sql_memory_*`` tools instead (``src/main.py`` drops
the duplicates).

Queries are personal: the owner is the chat user this process was started for
(``AION_CURRENT_USER_ID``) and results are limited to the databases the active
agent reaches.
"""

import os
import sys
from pathlib import Path
from typing import List, Optional

from fastmcp import FastMCP

# The application, whether this runs from ``mcp_servers/`` or from its plugin.
# First in the path: another package called ``src`` may be installed.
ROOT = next(
    p for p in Path(__file__).resolve().parents if (p / "src/mcp_manager.py").is_file()
)
sys.path.insert(0, str(ROOT))

import promql  # noqa: E402  (same folder)

from src.memory.sql_query_memory import (  # noqa: E402
    sql_query_memory,
    sql_query_memory_enabled,
)

mcp = FastMCP("AION Query Memory")

_DISABLED = "SQL QueryMemory disabled (AION_SQL_QM_ENABLED=0)."


def _context() -> tuple[str, str, Optional[str]]:
    """``(tenant, user, agent slug)`` this process was started for."""
    tenant = (os.getenv("AION_CURRENT_TENANT_ID") or "default").strip() or "default"
    user = (os.getenv("AION_CURRENT_USER_ID") or "default").strip() or "default"
    return tenant, user, (os.getenv("AION_CURRENT_PROFILE_SLUG") or "").strip() or None


async def _databases() -> Optional[List[str]]:
    """Databases the active agent reaches (``None`` = unknown, do not filter)."""
    from src.memory.sql_query_memory.database_key import profile_database_keys

    tenant, user, profile = _context()
    return await profile_database_keys(profile, user_id=user, tenant_id=tenant)


def _own_names(text: str) -> str:
    """The shared messages name the native tools: use the names of this server."""
    return text.replace("sql_memory_list_saved", "list_saved_sql").replace(
        "sql_memory_save", "save_successful_sql"
    )


@mcp.tool()
async def search_known_sql(request: str, verified_only: bool = False) -> str:
    """
    Search the SQL queries this user already saved. Call it BEFORE writing a new
    query or exploring the schema: if one fits, reuse it and change only the values.
    `request` is the question in plain words.
    """
    if not sql_query_memory_enabled():
        return _DISABLED
    tenant, user, _ = _context()
    hits = await sql_query_memory.search(
        request_text=request,
        tenant_id=tenant,
        user_id=user,
        database_keys=await _databases(),
        limit=5,
        verified_only=verified_only,
    )
    return _own_names(sql_query_memory.format_search_results_markdown(hits))


@mcp.tool()
async def save_successful_sql(request: str, sql: str, is_verified: bool = True) -> str:
    """
    Save a SELECT that ran and gave the right answer, to reuse it later.
    `request` is the question it answers, in plain words. Saving a very similar
    query updates the existing one. Do not save failed or exploratory queries.
    """
    if not sql_query_memory_enabled():
        return _DISABLED
    tenant, user, _ = _context()
    # This process does not see which server ran the query. With a single database
    # there is no doubt; otherwise it stays unknown and is found on all of them.
    databases = await _databases() or []
    entry_id = await sql_query_memory.save(
        request_text=request,
        sql_text=sql,
        tenant_id=tenant,
        user_id=user,
        database_key=databases[0] if len(databases) == 1 else None,
        is_verified=is_verified,
    )
    return f"SQL query saved (id={entry_id})." if entry_id >= 0 else "Save failed."


@mcp.tool()
async def list_saved_sql(limit: int = 50, verified_only: bool = False) -> str:
    """List all the SQL queries this user saved. To find one, use search_known_sql."""
    if not sql_query_memory_enabled():
        return _DISABLED
    tenant, user, _ = _context()
    rows = await sql_query_memory.list_queries(
        tenant_id=tenant,
        user_id=user,
        verified_only=verified_only,
        database_keys=await _databases(),
        limit=min(max(limit, 1), 200),
    )
    return _own_names(sql_query_memory.format_list_results_markdown(rows))


@mcp.tool()
async def delete_sql_memory_entry(id: int) -> str:
    """Delete one of the SQL queries this user saved, by id."""
    tenant, user, _ = _context()
    ok, err = await sql_query_memory.delete_entry(id, user_id=user, tenant_id=tenant)
    if ok:
        return f"SQL query {id} deleted."
    return _own_names(sql_query_memory.format_mutation_error(err, entry_id=id))


if promql.prometheus_installed(ROOT):
    for _tool in promql.TOOLS:
        mcp.tool()(_tool)


if __name__ == "__main__":
    import asyncio
    import traceback
    from mcp.server.stdio import stdio_server

    async def main():
        try:
            async with stdio_server() as (read_stream, write_stream):
                await mcp._mcp_server.run(
                    read_stream,
                    write_stream,
                    mcp._mcp_server.create_initialization_options(),
                )
        except Exception as e:
            with open("data/mcp_debug.log", "a") as f:
                f.write(f"\n--- MEMORY CRASH ---\n{traceback.format_exc()}\n")
            raise e

    asyncio.run(main())
