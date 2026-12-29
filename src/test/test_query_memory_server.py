"""The ``query_memory`` MCP server: save the user's SQL queries and reuse them.

The real server file is loaded and called through an MCP client, on an isolated
database with fake embeddings (helpers of ``test_sql_query_memory_mutate.py``).
"""

from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path

import pytest
from fastmcp import Client

from test_access_groups import _setup
from test_sql_query_memory_mutate import DB_A, DB_B, _fake_embedding

FOLDER = (
    Path(__file__).resolve().parents[2]
    / "config_std/plugins/sql_query_memory/servers/query_memory"
)
SQL_TOOLS = {
    "search_known_sql",
    "save_successful_sql",
    "list_saved_sql",
    "delete_sql_memory_entry",
}
PROMQL_TOOLS = {
    "search_known_query",
    "save_successful_query",
    "mark_query_as_successful",
    "delete_memory_entry",
    "update_memory_entry",
}


def _load(monkeypatch, *, prometheus: bool = False):
    """The server as its process sees it, with or without Prometheus installed."""
    monkeypatch.syspath_prepend(str(FOLDER))
    monkeypatch.delitem(sys.modules, "promql", raising=False)
    import promql

    monkeypatch.setattr(promql, "prometheus_installed", lambda root: prometheus)
    spec = importlib.util.spec_from_file_location("qm_server", FOLDER / "server.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


async def _names(server) -> set:
    async with Client(server.mcp) as client:
        return {t.name for t in await client.list_tools()}


@pytest.fixture
async def call(monkeypatch, tmp_path):
    """``call(tool, user=..., databases=..., **args)`` returns the text answer."""
    import src.memory.sql_query_memory.database_key as keys
    import src.memory.sql_query_memory.service as service

    await _setup(monkeypatch, tmp_path)
    monkeypatch.setattr(service, "get_embedding", _fake_embedding)
    monkeypatch.setenv("AION_SQL_QM_ENABLED", "1")
    server = _load(monkeypatch)

    async def _call(tool, user="anna", databases=(DB_A,), **args):
        async def _databases(slug, **kw):
            return list(databases) or None

        monkeypatch.setenv("AION_CURRENT_USER_ID", user)
        monkeypatch.setattr(keys, "profile_database_keys", _databases)
        async with Client(server.mcp) as client:
            return (await client.call_tool(tool, args)).content[0].text

    return _call


@pytest.mark.anyio
async def test_only_the_sql_tools_by_default(monkeypatch):
    """No PromQL cache, and no search in past chats (it had no user filter)."""
    assert await _names(_load(monkeypatch)) == SQL_TOOLS


@pytest.mark.anyio
async def test_promql_tools_stay_where_prometheus_is_installed(monkeypatch):
    names = await _names(_load(monkeypatch, prometheus=True))
    assert names == SQL_TOOLS | PROMQL_TOOLS


@pytest.mark.parametrize(
    "rel,text,found",
    [
        ("config/mcp_registry.yaml", "prometheus: {command: python}", True),
        ("data/mcp_registry.local.yaml", "my-prometheus: {command: x}", True),
        ("config/mcp_registry.yaml", "ocr: {command: python}", False),
        ("config/mcp_registry.yaml", "a: [", False),
    ],
)
def test_prometheus_is_looked_up_in_the_registries(
    monkeypatch, tmp_path, rel, text, found
):
    """Also a customer's own server; a broken file does not stop the server."""
    monkeypatch.syspath_prepend(str(FOLDER))
    monkeypatch.delitem(sys.modules, "promql", raising=False)
    import promql

    (tmp_path / rel).parent.mkdir()
    (tmp_path / rel).write_text(text)
    assert promql.prometheus_installed(tmp_path) is found


@pytest.mark.anyio
async def test_save_then_reuse_then_delete(call):
    """The whole cycle, with the names of this server in the hints."""
    ask = "total orders by region"
    assert "save_successful_sql" in await call("search_known_sql", request=ask)
    saved = await call(
        "save_successful_sql",
        request=ask,
        sql="SELECT region, SUM(total) FROM orders GROUP BY region",
    )
    entry = int(saved.split("id=")[1].rstrip(")."))
    found = await call("search_known_sql", request=ask)
    assert "FROM orders" in found and "verified" in found and DB_A in found
    assert "FROM orders" in await call("list_saved_sql")
    assert "deleted" in await call("delete_sql_memory_entry", id=entry)
    assert "FROM orders" not in await call("list_saved_sql")


@pytest.mark.anyio
async def test_queries_are_of_one_user_and_one_database(call):
    """Another user, or an agent on another database, does not find them."""
    args = {"request": "list customers", "sql": "SELECT name FROM customers"}
    saved = await call("save_successful_sql", **args)
    entry = int(saved.split("id=")[1].rstrip(")."))
    assert "FROM customers" not in await call("list_saved_sql", user="bruno")
    assert "FROM customers" not in await call("list_saved_sql", databases=(DB_B,))
    refused = await call("delete_sql_memory_entry", user="bruno", id=entry)
    assert "not found" in refused and "list_saved_sql" in refused


@pytest.mark.anyio
async def test_database_stays_unknown_when_there_are_more(call):
    """With two databases the server cannot tell which one ran the query."""
    args = {"request": "list customers", "sql": "SELECT name FROM customers"}
    await call("save_successful_sql", databases=(DB_A, DB_B), **args)
    assert "unknown database" in await call("list_saved_sql", databases=(DB_B,))


@pytest.mark.anyio
async def test_server_starts_as_a_process(tmp_path):
    """Started as the MCP pool does: the file next to it must be found."""
    from fastmcp.client.transports import StdioTransport

    transport = StdioTransport(
        command=sys.executable,
        args=["-u", str(FOLDER / "server.py")],
        cwd=str(FOLDER.parents[1]),
        env={
            **os.environ,
            "AION_DB_URL": f"sqlite+aiosqlite:///{tmp_path.as_posix()}/t.db",
        },
    )
    async with Client(transport) as client:
        assert SQL_TOOLS <= {t.name for t in await client.list_tools()}
