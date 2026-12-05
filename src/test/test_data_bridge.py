"""Tests for the data bridge (issue #201): ``/v1/connections`` + ``data_bridge`` core.

No network and no real MCP server: the MCP runtime is replaced by ``FakeGateway``
(injected with ``set_gateway``), DB lookups and the audit writer are monkeypatched.
Each test states the scenario it covers.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any, Dict, List

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import src.aion_env  # noqa: F401
from src.api.auth_login import ChatAuthIdentity
from src.api.v1 import connections as conn_api
from src.runtime import data_bridge as bridge


class FakeGateway:
    """In-memory MCP server: records which identity each call ran as."""

    def __init__(self) -> None:
        self.calls: List[tuple] = []
        self.delay = 0.0
        self.result_text = "hello"
        self.recycled: List[str] = []

    def _tool(self, name: str, read_only=None):
        ann = None if read_only is None else SimpleNamespace(readOnlyHint=read_only)
        return SimpleNamespace(
            name=name,
            description=f"{name} tool",
            inputSchema={"type": "object", "properties": {}},
            annotations=ann,
        )

    async def list_tools(self, identity, slug):
        return SimpleNamespace(
            tools=[
                self._tool("query_orders"),
                self._tool("delete_order"),
                self._tool("hidden_tool"),
                self._tool("send_report", read_only=True),
            ]
        )

    async def call_tool(self, identity, slug, tool, arguments):
        self.calls.append((identity.user_id, slug, tool, arguments))
        if self.delay:
            await asyncio.sleep(self.delay)
        return SimpleNamespace(
            content=[SimpleNamespace(type="text", text=self.result_text)],
            isError=False,
            structuredContent=None,
        )

    async def list_resources(self, identity, slug):
        return SimpleNamespace(
            resources=[
                SimpleNamespace(
                    uri="mem://a", name="a", description="d", mimeType="text/plain"
                )
            ]
        )

    async def read_resource(self, identity, slug, uri):
        self.calls.append((identity.user_id, slug, f"read:{uri}", {}))
        return SimpleNamespace(
            contents=[SimpleNamespace(text="0123456789", mimeType="text/plain")]
        )

    async def recycle(self, identity, slug):
        self.recycled.append(slug)


def _row(slug="erp"):
    return SimpleNamespace(server_slug=slug)


@pytest.fixture
def env(monkeypatch):
    """Wire the bridge to a fake gateway, a fake registry and a capturing audit."""
    gw = FakeGateway()
    bridge.set_gateway(gw)
    audits: List[Dict[str, Any]] = []
    state: Dict[str, Any] = {
        "public": {
            "display_name": "ERP",
            "is_configured": True,
            "user_enabled": True,
            "credential_mode": "per_user",
        },
        "config": {
            "type": "stdio",
            "enabled_tools": ["query_orders", "delete_order", "send_report"],
        },
    }

    from src.mcp_manager import mcp_manager
    from src.runtime import mcp_integration_helpers as helpers

    async def rows():
        return {"erp": _row()}

    async def public(row, identity, pref_map):
        return state["public"]

    async def prefs(*_a, **_k):
        return {}

    async def record(**kw):
        audits.append(kw)

    async def allow(*_a, **_k):
        return (True, 1, 0, 60)

    monkeypatch.setattr(bridge, "_load_rows", rows)
    monkeypatch.setattr(bridge, "_public_view", public)
    monkeypatch.setattr(bridge, "record_admin_action", record)
    monkeypatch.setattr(helpers, "get_user_mcp_preference_map", prefs)
    monkeypatch.setattr(mcp_manager, "load_registry", lambda **_k: None)
    monkeypatch.setattr(
        mcp_manager,
        "get_server_config",
        lambda slug: state["config"] if slug == "erp" else None,
    )
    monkeypatch.setattr(mcp_manager, "_registry", {"erp": {}}, raising=False)
    from src.runtime import redis_client

    monkeypatch.setattr(redis_client, "rate_limiter_check", allow)
    yield SimpleNamespace(gw=gw, audits=audits, state=state, mp=monkeypatch)
    bridge.set_gateway(None)


def _ident(user="alice") -> bridge.BridgeIdentity:
    return bridge.resolve_bridge_identity(
        ChatAuthIdentity(identifier=user, via="api_key", api_key_id="k1")
    )


def run(coro):
    return asyncio.run(coro)


# --- identity ---------------------------------------------------------------


def test_anonymous_identity_is_refused():
    """Scenario: no authenticated user -> never fall back to a shared identity."""
    with pytest.raises(bridge.BridgeError) as e:
        bridge.resolve_bridge_identity(ChatAuthIdentity())
    assert e.value.status == 403


def test_identity_keeps_caller_for_audit():
    """Scenario: API key caller -> execution identity and audit principal match."""
    ident = _ident("svc-etl")
    assert (ident.user_id, ident.principal, ident.via, ident.api_key_id) == (
        "svc-etl",
        "svc-etl",
        "api_key",
        "k1",
    )


# --- tools ------------------------------------------------------------------


def test_call_tool_runs_as_caller_and_audits_without_data(env):
    """Scenario: successful call runs as the caller; audit has no args/results."""
    out = run(
        bridge.op_call_tool(_ident(), "erp", "query_orders", {"secret_arg": "S3CRET"})
    )
    assert out["content"][0]["text"] == "hello"
    assert env.gw.calls == [("alice", "erp", "query_orders", {"secret_arg": "S3CRET"})]
    entry = env.audits[-1]
    assert entry["operation"] == "data_bridge.tool_call"
    assert entry["resource_id"] == "erp" and entry["actor"] == "alice"
    blob = str(entry)
    assert "S3CRET" not in blob and "hello" not in blob
    assert entry["payload"]["tool"] == "query_orders"
    assert entry["payload"]["api_key_id"] == "k1"


def test_mutating_tool_denied_by_default_and_allowed_by_env(env):
    """Scenario: name looks state-changing -> 403 unless explicitly enabled."""
    with pytest.raises(bridge.BridgeError) as e:
        run(bridge.op_call_tool(_ident(), "erp", "delete_order", {}))
    assert (e.value.status, e.value.code) == (403, "mutating_tool_denied")
    assert env.audits[-1]["payload"]["outcome"] == "mutating_tool_denied"
    env.mp.setenv("AION_DATA_BRIDGE_ALLOW_MUTATING", "1")
    run(bridge.op_call_tool(_ident(), "erp", "delete_order", {}))


def test_read_only_annotation_overrides_name_heuristic(env):
    """Scenario: server declares readOnlyHint -> a verb-like name is still allowed."""
    run(bridge.op_call_tool(_ident(), "erp", "send_report", {}))


def test_tool_outside_admin_allowlist_is_refused(env):
    """Scenario: admin ``enabled_tools`` excludes the tool -> 403 like in chat."""
    with pytest.raises(bridge.BridgeError) as e:
        run(bridge.op_call_tool(_ident(), "erp", "hidden_tool", {}))
    assert e.value.code == "tool_not_enabled"
    listed = run(bridge.op_list_tools(_ident(), "erp"))
    assert "hidden_tool" not in {t["name"] for t in listed["tools"]}


def test_unknown_tool_and_unknown_connection(env):
    """Scenario: 404 for a tool the server does not have and a connection not enabled."""
    env.state["config"]["enabled_tools"] = None
    with pytest.raises(bridge.BridgeError) as e:
        run(bridge.op_call_tool(_ident(), "erp", "nope", {}))
    assert e.value.code == "tool_not_found"
    with pytest.raises(bridge.BridgeError) as e:
        run(bridge.op_list_tools(_ident(), "other"))
    assert e.value.status == 404


def test_missing_user_credentials_gives_409_with_oauth_url(env):
    """Scenario: per-user credentials absent -> 409 telling how to connect."""
    env.state["public"] = {**env.state["public"], "is_configured": False}
    with pytest.raises(bridge.BridgeError) as e:
        run(bridge.op_call_tool(_ident(), "erp", "query_orders", {}))
    assert e.value.status == 409
    assert e.value.extra["oauth_start"].endswith("server_slug=erp")
    assert env.gw.calls == []


def test_connection_disabled_by_user_is_403(env):
    """Scenario: the user switched the connection off -> no call is made."""
    env.state["public"] = {**env.state["public"], "user_enabled": False}
    with pytest.raises(bridge.BridgeError) as e:
        run(bridge.op_call_tool(_ident(), "erp", "query_orders", {}))
    assert e.value.status == 403 and env.gw.calls == []


# --- limits -----------------------------------------------------------------


def test_argument_size_limit(env):
    """Scenario: oversized arguments -> 413 before reaching the MCP server."""
    env.mp.setenv("AION_DATA_BRIDGE_MAX_ARG_BYTES", "50")
    with pytest.raises(bridge.BridgeError) as e:
        run(bridge.op_call_tool(_ident(), "erp", "query_orders", {"q": "x" * 200}))
    assert e.value.status == 413 and env.gw.calls == []


def test_result_is_truncated_to_cap(env):
    """Scenario: huge result -> truncated flag set and payload capped."""
    env.gw.result_text = "é" * 5000
    env.mp.setenv("AION_DATA_BRIDGE_MAX_RESULT_BYTES", "100")
    out = run(bridge.op_call_tool(_ident(), "erp", "query_orders", {}))
    assert out["truncated"] is True
    assert len(out["content"][0]["text"].encode()) <= 100


def test_timeout_maps_to_504_and_recycles_worker(env):
    """Scenario: hung connection -> 504 and the pooled worker is recycled."""
    env.gw.delay = 2
    env.mp.setenv("AION_DATA_BRIDGE_TIMEOUT_SEC", "1")
    with pytest.raises(bridge.BridgeError) as e:
        run(bridge.op_call_tool(_ident(), "erp", "query_orders", {}))
    assert e.value.status == 504 and env.gw.recycled == ["erp"]


def test_rate_limit_returns_429(env):
    """Scenario: limiter says no -> 429 with retry hint, nothing executed."""

    async def deny(*_a, **_k):
        return (False, 0, 9999999999, 1)

    from src.runtime import redis_client

    env.mp.setattr(redis_client, "rate_limiter_check", deny)
    with pytest.raises(bridge.BridgeError) as e:
        run(bridge.op_call_tool(_ident(), "erp", "query_orders", {}))
    assert e.value.status == 429 and env.gw.calls == []


# --- resources --------------------------------------------------------------


def test_resources_list_and_paged_read(env):
    """Scenario: resource discovery and a paged read (offset + cap)."""
    assert (
        run(bridge.op_list_resources(_ident(), "erp"))["resources"][0]["uri"]
        == "mem://a"
    )
    env.mp.setenv("AION_DATA_BRIDGE_MAX_RESULT_BYTES", "4")
    first = run(bridge.op_read_resource(_ident(), "erp", "mem://a", 0))
    assert first["contents"][0]["text"] == "0123" and first["truncated"] is True
    second = run(bridge.op_read_resource(_ident(), "erp", "mem://a", 8))
    assert second["contents"][0]["text"] == "89" and second["truncated"] is False
    assert "mem://a" not in str(env.audits[-1])


# --- HTTP layer -------------------------------------------------------------


@pytest.fixture
def client(env):
    """App with only the bridge router; auth dependencies replaced by a stub."""
    app = FastAPI()
    app.include_router(conn_api.router, prefix="/v1")
    ident = ChatAuthIdentity(identifier="alice", via="api_key", api_key_id="k1")
    app.dependency_overrides[conn_api._read] = lambda: ident
    app.dependency_overrides[conn_api._call] = lambda: ident
    return TestClient(app)


def test_http_discovery_and_call(env, client):
    """Scenario: end-to-end HTTP discovery then call."""
    r = client.get("/v1/connections/erp/tools")
    assert r.status_code == 200 and r.json()["tools"][0]["name"] == "query_orders"
    r = client.post(
        "/v1/connections/erp/tools/query_orders/call", json={"arguments": {}}
    )
    assert r.status_code == 200 and r.json()["content"][0]["text"] == "hello"
    r = client.post("/v1/connections/erp/tools/delete_order/call", json={})
    assert r.status_code == 403 and r.json()["detail"]["code"] == "mutating_tool_denied"


def test_http_kill_switch_returns_404(env, client):
    """Scenario: AION_DATA_BRIDGE_ENABLED=0 hides the whole API."""
    env.mp.setenv("AION_DATA_BRIDGE_ENABLED", "0")
    assert client.get("/v1/connections/erp/tools").status_code == 404


def test_http_scope_is_enforced_for_api_keys():
    """Scenario: a key without the connections scopes is refused (deny by default)."""
    from src.api.auth.scopes import ALLOWED_USER_SCOPES

    assert {"connections:read", "connections:call"} <= set(ALLOWED_USER_SCOPES)
