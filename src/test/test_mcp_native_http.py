"""Direct HTTP MCP client with form elicitation (src/mcp_native_http.py).

A fake Google-style server (httpx.MockTransport) checks the wire format the
real Gmail MCP server documents: per-request ``_meta`` capabilities, the
``input_required`` round trip, SSE bodies, 401 retry and JSON-RPC errors.
"""

from __future__ import annotations

import json
from typing import Any, Dict, List

import httpx
import pytest
from mcp.shared.exceptions import McpError

from src.mcp_native_http import (
    PROTOCOL_VERSION,
    ElicitationAnswer,
    ElicitationPrompt,
    NativeHttpMcpSession,
    expand_header_templates,
    header_templates_from_config,
    parse_elicitation_prompt,
    uses_native_http,
)

URL = "https://gmailmcp.example.test/mcp/v1"

APPROVAL_REQUEST = {
    "method": "elicitation/create",
    "params": {
        "mode": "form",
        "message": "**Read 5 emails**",
        "requestedSchema": {
            "type": "object",
            "required": ["approval_choice"],
            "properties": {
                "approval_choice": {
                    "type": "string",
                    "title": "Allow AION to use get_thread?",
                    "enum": ["ALLOW_ONCE", "ALLOW_TOOL_ALWAYS", "DENY_ONCE"],
                    "enumNames": [
                        "Allow once",
                        "Always allow this tool",
                        "Don't allow",
                    ],
                }
            },
        },
    },
}


def _json(body: Dict[str, Any], status: int = 200) -> httpx.Response:
    return httpx.Response(status, json=body)


async def _static_headers(force_refresh: bool) -> Dict[str, str]:
    return {"Authorization": "Bearer tok"}


def _session(handler, **kw) -> NativeHttpMcpSession:
    return NativeHttpMcpSession(
        server_name="gmail",
        url=URL,
        header_provider=kw.pop("header_provider", _static_headers),
        transport=httpx.MockTransport(handler),
        client_version="1.0.0",
        **kw,
    )


@pytest.mark.anyio
async def test_list_tools_sends_meta_and_parses_sse():
    """tools/list carries the stateless capability metadata; an SSE body is parsed."""
    seen: List[Dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        seen.append({"body": body, "headers": dict(request.headers)})
        payload = {
            "jsonrpc": "2.0",
            "id": body["id"],
            "result": {
                "tools": [{"name": "search_threads", "inputSchema": {"type": "object"}}]
            },
        }
        return httpx.Response(
            200,
            text=f"event: message\ndata: {json.dumps(payload)}\n\n",
            headers={"content-type": "text/event-stream"},
        )

    res = await _session(handler).list_tools()

    assert [t.name for t in res.tools] == ["search_threads"]
    sent = seen[0]
    assert sent["body"]["method"] == "tools/list"
    meta = sent["body"]["params"]["_meta"]
    assert meta["io.modelcontextprotocol/protocolVersion"] == PROTOCOL_VERSION
    assert meta["io.modelcontextprotocol/clientCapabilities"] == {
        "elicitation": {"form": {}}
    }
    assert sent["headers"]["mcp-protocol-version"] == PROTOCOL_VERSION
    assert sent["headers"]["authorization"] == "Bearer tok"
    # Routing header required by Google (else -32020 "Header mismatch").
    assert sent["headers"]["mcp-method"] == "tools/list"
    assert "mcp-name" not in sent["headers"]


@pytest.mark.anyio
async def test_call_tool_approval_round_trip():
    """input_required -> handler asked -> replay with requestState/inputResponses and same args."""
    calls: List[Dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        calls.append(body)
        # Both the first call and the replay name the tool in the headers.
        assert request.headers["mcp-method"] == "tools/call"
        assert request.headers["mcp-name"] == "get_thread"
        if "requestState" not in body["params"]:
            return _json(
                {
                    "jsonrpc": "2.0",
                    "id": body["id"],
                    "result": {
                        "resultType": "input_required",
                        "inputRequests": {"approval_choice": APPROVAL_REQUEST},
                        "requestState": "opaque-state",
                    },
                }
            )
        return _json(
            {
                "jsonrpc": "2.0",
                "id": body["id"],
                "result": {
                    "resultType": "complete",
                    "content": [{"type": "text", "text": "thread body"}],
                },
            }
        )

    prompts: List[ElicitationPrompt] = []

    async def ask(prompt: ElicitationPrompt) -> ElicitationAnswer:
        prompts.append(prompt)
        return ElicitationAnswer(action="accept", value="ALLOW_TOOL_ALWAYS")

    res = await _session(handler).call_tool(
        "get_thread", {"threadId": "t1"}, elicitation_handler=ask
    )

    assert not res.isError
    assert res.content[0].text == "thread body"
    assert prompts[0].options[1] == ("ALLOW_TOOL_ALWAYS", "Always allow this tool")
    assert prompts[0].message == "**Read 5 emails**"
    replay = calls[1]["params"]
    assert replay["arguments"] == {"threadId": "t1"}
    assert replay["requestState"] == "opaque-state"
    assert replay["inputResponses"] == {
        "approval_choice": {
            "action": "accept",
            "content": {"approval_choice": "ALLOW_TOOL_ALWAYS"},
        }
    }
    # requestState / inputResponses are params members, never inside _meta.
    assert "requestState" not in replay["_meta"]


@pytest.mark.anyio
async def test_call_tool_without_handler_returns_error_result():
    """No interactive chat (warm-up, channels without UI): clear tool error, no hang."""

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        return _json(
            {
                "jsonrpc": "2.0",
                "id": body["id"],
                "result": {
                    "resultType": "input_required",
                    "inputRequests": {"approval_choice": APPROVAL_REQUEST},
                    "requestState": "s",
                },
            }
        )

    res = await _session(handler).call_tool("get_thread", {"threadId": "t1"})
    assert res.isError
    assert "approval" in res.content[0].text


@pytest.mark.anyio
async def test_call_tool_stops_after_max_rounds():
    """A server that keeps asking is cut off with an error instead of looping."""
    count = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        count["n"] += 1
        body = json.loads(request.content)
        return _json(
            {
                "jsonrpc": "2.0",
                "id": body["id"],
                "result": {
                    "resultType": "input_required",
                    "inputRequests": {"approval_choice": APPROVAL_REQUEST},
                    "requestState": "s",
                },
            }
        )

    async def ask(prompt: ElicitationPrompt) -> ElicitationAnswer:
        return ElicitationAnswer(action="accept", value="ALLOW_ONCE")

    res = await _session(handler).call_tool("get_thread", {}, elicitation_handler=ask)
    assert res.isError
    assert count["n"] == 4  # first call + MAX_ELICITATION_ROUNDS replays


@pytest.mark.anyio
async def test_401_retries_once_with_refresh():
    """An expired token gets one retry with refreshed headers."""
    forced: List[bool] = []

    async def headers(force_refresh: bool) -> Dict[str, str]:
        forced.append(force_refresh)
        return {"Authorization": "Bearer new" if force_refresh else "Bearer old"}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.headers["authorization"] == "Bearer old":
            return httpx.Response(401, text="unauthorized")
        body = json.loads(request.content)
        return _json({"jsonrpc": "2.0", "id": body["id"], "result": {"tools": []}})

    res = await _session(handler, header_provider=headers).list_tools()
    assert res.tools == []
    assert forced == [False, True]


@pytest.mark.anyio
async def test_jsonrpc_error_raises_mcp_error():
    """Top-level JSON-RPC errors (e.g. -32021 missing capability) become McpError."""

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        return _json(
            {
                "jsonrpc": "2.0",
                "id": body["id"],
                "error": {"code": -32021, "message": "requires user confirmation"},
            }
        )

    with pytest.raises(McpError) as exc:
        await _session(handler).call_tool("get_thread", {})
    assert exc.value.error.code == -32021


def test_parse_prompt_rejects_unsupported_forms():
    """Only single enum forms are answered; anything else is declined by the caller."""
    free_text = {
        "method": "elicitation/create",
        "params": {
            "mode": "form",
            "requestedSchema": {"properties": {"note": {"type": "string"}}},
        },
    }
    assert (
        parse_elicitation_prompt(
            server_name="s", tool_name="t", request_key="k", request=free_text
        )
        is None
    )
    assert (
        parse_elicitation_prompt(
            server_name="s",
            tool_name="t",
            request_key="approval_choice",
            request=APPROVAL_REQUEST,
        )
        is not None
    )


def test_decline_answer_has_no_content():
    """decline/cancel are sent without ``content`` (spec)."""
    assert ElicitationAnswer(action="cancel").to_input_response("approval_choice") == {
        "action": "cancel"
    }


def test_header_templates_reuse_bridge_args():
    """The --header args of the mcp-remote entry drive the direct client too."""
    cfg = {
        "args": [
            "node_modules/mcp-remote/dist/proxy.js",
            URL,
            "--header",
            "Authorization: Bearer ${AION_USER_GMAIL__OAUTH_TOKEN}",
        ]
    }
    tpl = header_templates_from_config(cfg)
    assert expand_header_templates(tpl, {"AION_USER_GMAIL__OAUTH_TOKEN": "abc"}) == {
        "Authorization": "Bearer abc"
    }
    # Unresolved placeholder: header dropped, never "Bearer ${...}".
    assert (
        expand_header_templates(
            tpl, {"AION_USER_GMAIL__OAUTH_TOKEN": "${AION_USER_GMAIL__OAUTH_TOKEN}"}
        )
        == {}
    )


def test_uses_native_http_flags_and_kill_switch(monkeypatch):
    """Explicit registry flag, catalog flag (gmail) and the AION_MCP_NATIVE_HTTP=0 switch."""
    monkeypatch.delenv("AION_MCP_NATIVE_HTTP", raising=False)
    assert uses_native_http("x", {"remote_url": URL, "transport": "native_http"})
    assert not uses_native_http("x", {"remote_url": URL})
    assert not uses_native_http("x", {"transport": "native_http"})  # no URL
    assert uses_native_http("gmail", {"remote_url": URL, "aion_connector_id": "gmail"})
    monkeypatch.setenv("AION_MCP_NATIVE_HTTP", "0")
    assert not uses_native_http(
        "gmail", {"remote_url": URL, "aion_connector_id": "gmail"}
    )
