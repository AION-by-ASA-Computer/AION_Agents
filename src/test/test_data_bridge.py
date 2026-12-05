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
        self.structured = None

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
                self._tool("query_orders", read_only=True),
                self._tool("delete_order"),  # unannotated
                self._tool("hidden_tool", read_only=True),
                self._tool("fetch_orders"),  # harmless name, but unannotated
                self._tool("export_orders", read_only=False),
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
            structuredContent=self.structured,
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
            "enabled_tools": [
                "query_orders",
                "delete_order",
                "send_report",
                "fetch_orders",
                "export_orders",
            ],
            # The fake server's resources use the mem:// scheme.
            "bridge_resource_schemes": ["mem"],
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

    async def scope(user_id, tenant, requested):
        # Default: the caller's profile exposes the erp connection.
        return ("aion_std", frozenset(state["profile_servers"]))

    state["profile_servers"] = {"erp"}
    monkeypatch.setattr(bridge, "_resolve_profile_scope", scope)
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
    return run(
        bridge.resolve_bridge_identity(
            ChatAuthIdentity(identifier=user, via="api_key", api_key_id="k1")
        )
    )


def run(coro):
    return asyncio.run(coro)


# --- identity ---------------------------------------------------------------


def test_anonymous_identity_is_refused():
    """Scenario: no authenticated user -> never fall back to a shared identity."""
    with pytest.raises(bridge.BridgeError) as e:
        run(bridge.resolve_bridge_identity(ChatAuthIdentity()))
    assert e.value.status == 403


def test_internal_bff_identity_is_refused():
    """Scenario: BFF shared-secret identity (no user) -> refused, even with an id."""
    for ident in (
        ChatAuthIdentity(via="internal"),
        ChatAuthIdentity(via="internal", identifier="alice"),
    ):
        with pytest.raises(bridge.BridgeError) as e:
            run(bridge.resolve_bridge_identity(ident))
        assert (e.value.status, e.value.code) == (403, "authentication_required")


def test_identity_keeps_caller_for_audit(env):
    """Scenario: API key caller -> execution identity and audit principal match."""
    ident = _ident("svc-etl")
    assert (ident.user_id, ident.principal, ident.via, ident.api_key_id) == (
        "svc-etl",
        "svc-etl",
        "api_key",
        "k1",
    )
    assert ident.profile == "aion_std" and ident.allowed_servers == {"erp"}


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


def test_tools_are_default_deny_unless_read_only_or_allowlisted(env):
    """Scenario: unannotated / non-read-only tools are refused whatever their name;
    a read-only annotation or an explicit admin bridge allow-list lets them through."""
    for name in ("delete_order", "fetch_orders", "export_orders"):
        with pytest.raises(bridge.BridgeError) as e:
            run(bridge.op_call_tool(_ident(), "erp", name, {}))
        assert (e.value.status, e.value.code) == (403, "tool_not_allowed")
    assert env.audits[-1]["payload"]["outcome"] == "tool_not_allowed"
    assert env.gw.calls == []
    # readOnlyHint=true is enough even with a verb-like name.
    run(bridge.op_call_tool(_ident(), "erp", "send_report", {}))
    # The admin can allow-list an unannotated tool for the bridge explicitly.
    env.state["config"]["bridge_allowed_tools"] = ["fetch_orders"]
    run(bridge.op_call_tool(_ident(), "erp", "fetch_orders", {}))
    listed = {t["name"]: t for t in run(bridge.op_list_tools(_ident(), "erp"))["tools"]}
    assert (
        listed["fetch_orders"]["callable"] and not listed["fetch_orders"]["read_only"]
    )
    assert not listed["delete_order"]["callable"]


def test_connection_outside_caller_profile_is_denied(env):
    """Scenario: the caller's profile does not expose the connection -> 404 on every
    operation and absent from the listing, although the admin enabled it for users."""
    env.state["profile_servers"] = set()
    ident = _ident()
    for op in (
        lambda: bridge.op_list_tools(ident, "erp"),
        lambda: bridge.op_list_resources(ident, "erp"),
        lambda: bridge.op_call_tool(ident, "erp", "query_orders", {}),
        lambda: bridge.op_read_resource(ident, "erp", "mem://a"),
    ):
        with pytest.raises(bridge.BridgeError) as e:
            run(op())
        assert (e.value.status, e.value.code) == (404, "connection_not_found")
    assert run(bridge.op_list_connections(ident))["connections"] == []
    assert env.gw.calls == []


def test_profile_not_allowed_is_refused(env):
    """Scenario: the requested profile is not one the user may use -> 403, and the
    execution profile is the one resolved for the user (not a hard-coded one)."""

    async def deny(user_id, tenant, requested):
        raise bridge.BridgeError(403, "profile_not_allowed", "no")

    env.mp.setattr(bridge, "_resolve_profile_scope", deny)
    with pytest.raises(bridge.BridgeError) as e:
        run(
            bridge.resolve_bridge_identity(
                ChatAuthIdentity(identifier="alice", via="api_key"), "secret_profile"
            )
        )
    assert e.value.code == "profile_not_allowed"


def test_gateway_session_uses_resolved_profile():
    """Scenario: the MCP session context carries the caller's profile, never a fixed one."""
    ident = bridge.BridgeIdentity(
        user_id="alice",
        tenant_id="default",
        principal="alice",
        via="api_key",
        profile="hr_assistant",
    )
    from src.mcp_manager import mcp_manager

    _mgr, sid = bridge.ManagerGateway._session(ident)
    assert mcp_manager._session_ctx[sid][0] == "hr_assistant"
    assert "hr_assistant" in sid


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


@pytest.mark.parametrize(
    "uri",
    [
        "file:///etc/passwd",  # file:// needs the admin opt-in
        "gopher://x/y",  # scheme not allow-listed
        "mem://a/../secret",  # traversal
        "mem://a/%2e%2e/secret",  # encoded traversal
        "mem://a/%252e%252e/secret",  # double-encoded traversal
        "mem://a\nx",  # control character
        "no-scheme",  # no scheme
        "mem://" + "a" * 3000,  # too long
    ],
)
def test_resource_uri_is_validated(env, uri):
    """Scenario: hostile / disallowed URIs are refused before any MCP call."""
    with pytest.raises(bridge.BridgeError) as e:
        run(bridge.op_read_resource(_ident(), "erp", uri))
    assert (e.value.status, e.value.code) == (403, "resource_denied")
    assert env.gw.calls == []
    assert uri not in str(env.audits[-1])


def test_resource_must_be_advertised_and_match_prefixes(env):
    """Scenario: a well-formed URI the server does not list, or outside the admin
    prefixes, is refused; prefixes also filter the listing."""
    with pytest.raises(bridge.BridgeError) as e:
        run(bridge.op_read_resource(_ident(), "erp", "mem://not-listed"))
    assert e.value.code == "resource_denied" and env.gw.calls == []
    env.state["config"]["bridge_resource_prefixes"] = ["mem://other/"]
    with pytest.raises(bridge.BridgeError):
        run(bridge.op_read_resource(_ident(), "erp", "mem://a"))
    assert run(bridge.op_list_resources(_ident(), "erp"))["resources"] == []


def test_file_resources_need_admin_opt_in(env):
    """Scenario: file:// is readable only with the explicit env opt-in."""
    conn = SimpleNamespace(config={})
    with pytest.raises(bridge.BridgeError):
        bridge.check_resource_uri(conn, "file:///srv/data/report.txt")
    env.mp.setenv("AION_DATA_BRIDGE_ALLOW_FILE_RESOURCES", "1")
    bridge.check_resource_uri(conn, "file:///srv/data/report.txt")
    with pytest.raises(bridge.BridgeError):
        bridge.check_resource_uri(conn, "file:///srv/../etc/passwd")


# --- result caps, limits, audit, caches ------------------------------------


def test_structured_content_is_capped(env):
    """Scenario: huge structuredContent is not returned unbounded."""
    env.gw.structured = {"rows": ["x" * 100] * 50}
    env.mp.setenv("AION_DATA_BRIDGE_MAX_RESULT_BYTES", "200")
    out = run(bridge.op_call_tool(_ident(), "erp", "query_orders", {}))
    assert "structured_content" not in out
    assert out["structured_content_omitted"] and out["truncated"]
    env.mp.setenv("AION_DATA_BRIDGE_MAX_RESULT_BYTES", "10000")
    env.gw.structured = {"rows": [1, 2]}
    out = run(bridge.op_call_tool(_ident(), "erp", "query_orders", {}))
    assert out["structured_content"] == {"rows": [1, 2]}


def test_local_rate_limit_holds_when_redis_fails_open(env):
    """Scenario: the shared limiter always allows (Redis down -> fail open); the
    in-process limiter still stops the caller."""
    env.mp.setenv("AION_DATA_BRIDGE_RATE_LIMIT", "2")
    for _ in range(2):
        run(bridge.op_call_tool(_ident(), "erp", "query_orders", {}))
    with pytest.raises(bridge.BridgeError) as e:
        run(bridge.op_call_tool(_ident(), "erp", "query_orders", {}))
    assert e.value.status == 429 and len(env.gw.calls) == 2
    # Another caller has its own quota.
    run(bridge.op_call_tool(_ident("bob"), "erp", "query_orders", {}))


def test_rate_limiter_exception_does_not_open_the_gate(env):
    """Scenario: the shared limiter raises -> the call is still counted locally."""

    async def boom(*_a, **_k):
        raise RuntimeError("redis down")

    from src.runtime import redis_client

    env.mp.setattr(redis_client, "rate_limiter_check", boom)
    env.mp.setenv("AION_DATA_BRIDGE_RATE_LIMIT", "1")
    run(bridge.op_call_tool(_ident(), "erp", "query_orders", {}))
    with pytest.raises(bridge.BridgeError) as e:
        run(bridge.op_call_tool(_ident(), "erp", "query_orders", {}))
    assert e.value.status == 429


def test_concurrency_cap_per_caller(env):
    """Scenario: more in-flight calls than the cap -> the excess gets 429."""
    env.gw.delay = 0.2
    env.mp.setenv("AION_DATA_BRIDGE_MAX_CONCURRENT", "2")
    ident = _ident()

    async def go():
        return await asyncio.gather(
            *[bridge.op_call_tool(ident, "erp", "query_orders", {}) for _ in range(4)],
            return_exceptions=True,
        )

    res = run(go())
    codes = [r.code for r in res if isinstance(r, bridge.BridgeError)]
    assert codes.count("too_many_concurrent_calls") == 2
    assert bridge._inflight == {}


def test_discovery_denials_are_audited(env):
    """Scenario: denied/unknown discovery requests leave an audit row (no data)."""
    with pytest.raises(bridge.BridgeError):
        run(bridge.op_list_tools(_ident(), "other"))
    entry = env.audits[-1]
    assert entry["operation"] == "data_bridge.list_tools"
    assert entry["payload"]["outcome"] == "connection_not_found"
    with pytest.raises(bridge.BridgeError):
        run(bridge.op_list_resources(_ident(), "other"))
    assert env.audits[-1]["operation"] == "data_bridge.list_resources"
    run(bridge.op_list_connections(_ident()))
    assert env.audits[-1]["operation"] == "data_bridge.list_connections"
    assert env.audits[-1]["payload"]["outcome"] == "ok"


def test_ttl_cache_is_bounded():
    """Scenario: many callers/connections cannot grow the discovery cache forever."""
    cache = bridge._TtlCache(ttl=60, max_entries=3)
    for i in range(10):
        cache.put(i, i)
    assert len(cache._data) == 3 and cache.get(9) == 9 and cache.get(0) is None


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
    assert r.status_code == 403 and r.json()["detail"]["code"] == "tool_not_allowed"


def test_http_kill_switch_returns_404(env, client):
    """Scenario: AION_DATA_BRIDGE_ENABLED=0 hides the whole API."""
    env.mp.setenv("AION_DATA_BRIDGE_ENABLED", "0")
    assert client.get("/v1/connections/erp/tools").status_code == 404


def test_http_oversized_body_is_refused_before_parsing(env, client):
    """Scenario: a body over the argument cap is refused (413) without running anything."""
    env.mp.setenv("AION_DATA_BRIDGE_MAX_ARG_BYTES", "100")
    big = {"arguments": {"q": "x" * 50_000}}
    r = client.post("/v1/connections/erp/tools/query_orders/call", json=big)
    assert r.status_code == 413 and r.json()["detail"]["code"] == "arguments_too_large"
    # Chunked upload without Content-Length is capped too.
    r = client.post(
        "/v1/connections/erp/tools/query_orders/call",
        content=iter([b'{"arguments": {"q": "', b"x" * 50_000, b'"}}']),
        headers={"content-type": "application/json"},
    )
    assert r.status_code == 413
    r = client.post("/v1/connections/erp/tools/query_orders/call", content=b"{not json")
    assert r.status_code == 422
    assert env.gw.calls == []


def test_http_profile_denied_is_403(env, client):
    """Scenario: ?profile= names a profile the caller may not use -> 403."""

    async def deny(user_id, tenant, requested):
        raise bridge.BridgeError(403, "profile_not_allowed", "no")

    env.mp.setattr(bridge, "_resolve_profile_scope", deny)
    r = client.get("/v1/connections/erp/tools?profile=other")
    assert r.status_code == 403 and r.json()["detail"]["code"] == "profile_not_allowed"


@pytest.fixture
def real_auth_client(env):
    """App with the bridge router and NO dependency overrides: API-key auth is real,
    only the key lookup is stubbed so no database is needed."""
    from src.api.auth import api_key as api_key_mod

    keys: Dict[str, List[str]] = {}

    async def authenticate(token: str):
        return SimpleNamespace(
            api_key_id="k1",
            user_row_id="u-1",
            identifier="alice",
            tenant_id="default",
            scopes=keys[token],
        )

    env.mp.setattr(api_key_mod, "authenticate_api_key", authenticate)
    app = FastAPI()
    app.include_router(conn_api.router, prefix="/v1")
    return TestClient(app), keys


def test_http_api_key_without_scope_is_refused(env, real_auth_client):
    """Scenario: real HTTP auth -> a key lacking the connections scopes gets 403
    ``missing_scope``, a key with only ``connections:read`` cannot call tools, and
    a key with the right scope succeeds. No bridge code runs for the refused ones."""
    client, keys = real_auth_client
    keys["aion_chatonly"] = ["chat"]
    keys["aion_readonly"] = ["connections:read"]
    keys["aion_caller"] = ["connections:read", "connections:call"]
    call = "/v1/connections/erp/tools/query_orders/call"

    r = client.get("/v1/connections", headers={"X-Api-Key": "aion_chatonly"})
    assert r.status_code == 403 and r.json()["detail"]["code"] == "missing_scope"
    r = client.post(call, json={}, headers={"X-Api-Key": "aion_chatonly"})
    assert r.status_code == 403 and r.json()["detail"]["code"] == "missing_scope"
    r = client.post(call, json={}, headers={"X-Api-Key": "aion_readonly"})
    assert r.status_code == 403 and r.json()["detail"]["scope"] == "connections:call"
    assert env.gw.calls == [] and env.audits == []

    r = client.get("/v1/connections", headers={"X-Api-Key": "aion_readonly"})
    assert r.status_code == 200
    r = client.post(call, json={}, headers={"X-Api-Key": "aion_caller"})
    assert r.status_code == 200 and env.gw.calls[0][0] == "alice"


def test_scopes_are_assignable_to_user_keys():
    """Scenario: the two bridge scopes exist in the assignable scope list."""
    from src.api.auth.scopes import ALLOWED_USER_SCOPES

    assert {"connections:read", "connections:call"} <= set(ALLOWED_USER_SCOPES)
