"""Direct HTTP client for public remote MCP servers that need user confirmation.

Why this exists
---------------
Remote MCP servers are normally reached through the ``mcp-remote`` Node bridge
(``src/mcp_remote_install.py``). Google Workspace MCP servers (Gmail, Drive,
Calendar, ...) use the *stateless* Streamable HTTP transport (protocol
``2026-07-28``) and, before returning mail contents or performing sensitive
actions, ask the end user for an explicit approval through MCP **form
elicitation**. ``mcp-remote`` does not declare that capability, so Google hides
the data (``omittedContent`` / ``DATA_PROTECTION_POLICY``) or rejects the call
(JSON-RPC ``-32021``).

This module is a *client*, not an MCP server: AION still talks to the public
server published by the vendor. It only replaces the transport for connectors
flagged ``transport: native_http`` in ``config_std/mcp_connector_catalog.yaml``:

* every ``tools/list`` / ``tools/call`` carries the capability declaration in
  ``params._meta`` (the protocol is stateless, so there is no ``initialize``);
* a ``tools/call`` answered with ``resultType: "input_required"`` is turned into
  a question for the user (via the ``ElicitationHandler`` given by the caller,
  see ``src/runtime/elicitation_wait_registry.py``), then replayed with
  ``requestState`` + ``inputResponses`` until the server returns a final result.

The session object mimics the subset of ``mcp.ClientSession`` that
``src/mcp_manager.py`` uses (``initialize``, ``list_tools``, ``call_tool``), and
returns the same ``mcp.types`` models, so the rest of AION is unchanged.

Wire format reference:
https://developers.google.com/workspace/guides/mcp-elicitation
See also ``docs/mcp/native-http-elicitation.md``.
"""

from __future__ import annotations

import itertools
import json
import logging
import os
import re
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Dict, List, Mapping, Optional, Tuple

import httpx
from mcp import types as mcp_types
from mcp.shared.exceptions import McpError

logger = logging.getLogger("aion.mcp.native_http")

# Protocol revision that introduced per-request client capabilities and the
# ``input_required`` result type (stateless Streamable HTTP).
PROTOCOL_VERSION = "2026-07-28"

# Value of ``transport`` (registry entry or catalog row) that selects this client.
NATIVE_HTTP_TRANSPORT = "native_http"

# Upper bound on confirmation rounds for one tool call. The server may chain
# several approvals (e.g. recipients, then attachments); this is a client-side
# safety net against loops, not a server rule (the Google sample uses 3).
MAX_ELICITATION_ROUNDS = 3

_ENV_REF_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


# ---------------------------------------------------------------------------
# Elicitation contract between the transport and the UI layer
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ElicitationPrompt:
    """One question the MCP server wants the user to answer.

    Built from an ``inputRequests`` entry of an ``input_required`` result.
    ``options`` are ``(value, label)`` pairs taken verbatim from the server's
    ``enum`` / ``enumNames``: Google asks clients not to hardcode them.
    """

    server_name: str
    tool_name: str
    request_key: str
    field: str
    title: str
    message: str
    options: Tuple[Tuple[str, str], ...]


@dataclass(frozen=True)
class ElicitationAnswer:
    """The user's answer. ``action`` is ``accept`` (with ``value``), ``decline`` or ``cancel``."""

    action: str
    value: Optional[str] = None

    def to_input_response(self, field: str) -> Dict[str, Any]:
        """Shape expected by the server in ``params.inputResponses[<key>]``."""
        if self.action == "accept" and self.value is not None:
            return {"action": "accept", "content": {field: self.value}}
        # decline / cancel carry no content: the server treats both as DENY_ONCE.
        return {
            "action": self.action if self.action in ("decline", "cancel") else "cancel"
        }


ElicitationHandler = Callable[[ElicitationPrompt], Awaitable[ElicitationAnswer]]
HeaderProvider = Callable[[bool], Awaitable[Dict[str, str]]]
"""Async callable returning request headers; the bool asks for a forced token refresh."""


def parse_elicitation_prompt(
    *, server_name: str, tool_name: str, request_key: str, request: Mapping[str, Any]
) -> Optional[ElicitationPrompt]:
    """Turn one ``inputRequests`` entry into an ``ElicitationPrompt``.

    Only single-choice forms are supported (one ``enum`` property), which is
    what Google Workspace servers send. Anything else returns ``None`` and the
    caller declines, so an unknown form never gets a guessed answer.
    """
    if str(request.get("method") or "") != "elicitation/create":
        return None
    params = request.get("params") or {}
    if str(params.get("mode") or "form") != "form":
        return None
    schema = params.get("requestedSchema") or {}
    props = schema.get("properties") or {}
    enum_fields = [
        (key, spec)
        for key, spec in props.items()
        if isinstance(spec, dict)
        and isinstance(spec.get("enum"), list)
        and spec["enum"]
    ]
    if len(enum_fields) != 1 or len(props) != 1:
        return None
    field, spec = enum_fields[0]
    values = [str(v) for v in spec["enum"]]
    labels = spec.get("enumNames")
    if not isinstance(labels, list) or len(labels) != len(values):
        labels = values
    return ElicitationPrompt(
        server_name=server_name,
        tool_name=tool_name,
        request_key=request_key,
        field=field,
        title=str(spec.get("title") or ""),
        message=str(params.get("message") or ""),
        options=tuple(zip(values, (str(label) for label in labels))),
    )


# ---------------------------------------------------------------------------
# Registry helpers
# ---------------------------------------------------------------------------


def uses_native_http(server_name: str, config: Optional[Mapping[str, Any]]) -> bool:
    """True when ``server_name`` must use this client instead of ``mcp-remote``.

    The flag lives on the registry entry (``transport``) or, so that existing
    installs switch without reinstalling, on the catalog row the entry was
    installed from (``aion_connector_id`` / name hints). Kill switch:
    ``AION_MCP_NATIVE_HTTP=0`` puts every server back on the Node bridge.
    """
    if not config:
        return False
    if os.getenv("AION_MCP_NATIVE_HTTP", "1").strip().lower() in (
        "0",
        "false",
        "no",
        "off",
    ):
        return False
    if not remote_url_from_config(config):
        return False
    if str(config.get("transport") or "").strip().lower() == NATIVE_HTTP_TRANSPORT:
        return True
    try:
        from src.mcp_connector_catalog import (
            load_mcp_connector_catalog,
            resolve_connector_row_for_mcp_server,
        )

        row = resolve_connector_row_for_mcp_server(
            server_name, dict(config), load_mcp_connector_catalog()
        )
    except Exception as exc:  # catalog problems must never break the bridge path
        logger.debug("native_http catalog lookup failed for %s: %s", server_name, exc)
        return False
    return (
        bool(row)
        and str(row.get("transport") or "").strip().lower() == NATIVE_HTTP_TRANSPORT
    )


def remote_url_from_config(config: Mapping[str, Any]) -> str:
    """Endpoint of the remote server: ``remote_url`` or the first http(s) bridge arg."""
    url = str(config.get("remote_url") or "").strip()
    if url:
        return url
    for arg in config.get("args") or []:
        if isinstance(arg, str) and arg.startswith(("https://", "http://")):
            return arg
    return ""


def header_templates_from_config(config: Mapping[str, Any]) -> List[Tuple[str, str]]:
    """``--header "Name: value"`` pairs of a remote-bridge entry, still with ``${VAR}``.

    The bridge entry already describes the auth header (e.g.
    ``Authorization: Bearer ${AION_USER_GMAIL__OAUTH_TOKEN}``); reusing it keeps
    install/config identical for both transports.
    """
    out: List[Tuple[str, str]] = []
    args = [str(a) for a in (config.get("args") or [])]
    for idx, arg in enumerate(args):
        if arg == "--header" and idx + 1 < len(args):
            name, sep, value = args[idx + 1].partition(":")
            if sep and name.strip():
                out.append((name.strip(), value.strip()))
    return out


def expand_header_templates(
    templates: List[Tuple[str, str]], env: Mapping[str, Any]
) -> Dict[str, str]:
    """Substitute ``${VAR}`` from ``env``; drop headers whose variables are unresolved.

    Dropping (instead of sending ``Bearer ${...}``) lets unauthenticated calls
    such as ``tools/list`` still work and makes auth failures explicit.
    """
    headers: Dict[str, str] = {}
    for name, template in templates:
        missing = False

        def _sub(match: "re.Match[str]") -> str:
            nonlocal missing
            val = env.get(match.group(1))
            text = str(val or "").strip()
            if not text or text.startswith("${"):
                missing = True
                return ""
            return text

        value = _ENV_REF_RE.sub(_sub, template).strip()
        if missing or not value or value.lower() == "bearer":
            continue
        headers[name] = value
    return headers


# ---------------------------------------------------------------------------
# Session
# ---------------------------------------------------------------------------


class NativeHttpMcpSession:
    """Stateless JSON-RPC session towards one remote MCP endpoint.

    Safe to share between concurrent calls: there is no connection state, each
    request carries its own headers and capability metadata.

    Args:
        server_name: registry name, used in prompts and logs.
        url: MCP endpoint (POST only).
        header_provider: returns auth headers for each request; called with
            ``True`` after a 401 so it can refresh the OAuth token once.
        elicitation_handler: default handler for approvals; ``call_tool`` can
            override it per call (pooled workers serve several chat sessions).
        timeout_sec: HTTP timeout of a single request (approval wait excluded).
    """

    def __init__(
        self,
        *,
        server_name: str,
        url: str,
        header_provider: HeaderProvider,
        elicitation_handler: Optional[ElicitationHandler] = None,
        timeout_sec: Optional[float] = None,
        client_name: str = "AION",
        client_version: Optional[str] = None,
        transport: Optional[httpx.AsyncBaseTransport] = None,
    ) -> None:
        self.server_name = server_name
        self.url = url
        self._header_provider = header_provider
        self._elicitation_handler = elicitation_handler
        self._timeout = float(
            timeout_sec
            if timeout_sec is not None
            else os.getenv("AION_MCP_NATIVE_HTTP_TIMEOUT_SEC", "120")
        )
        self._client_info = {
            "name": client_name,
            "version": client_version or _aion_version(),
        }
        self._ids = itertools.count(1)
        # Injected in tests (httpx.MockTransport); production uses the default.
        self._transport = transport

    # -- ClientSession-compatible API ---------------------------------------

    async def initialize(self) -> None:
        """No-op: the stateless protocol has no ``initialize`` handshake.

        Kept so callers written for ``mcp.ClientSession`` work unchanged; any
        connectivity or auth problem surfaces on the first real request.
        """
        return None

    async def list_tools(self) -> mcp_types.ListToolsResult:
        """``tools/list`` with pagination; returns one merged ``ListToolsResult``."""
        tools: List[Dict[str, Any]] = []
        cursor: Optional[str] = None
        for _ in range(50):  # hard stop on a server that never ends pagination
            params: Dict[str, Any] = {"_meta": self._meta()}
            if cursor:
                params["cursor"] = cursor
            result = await self._rpc("tools/list", params)
            tools.extend(result.get("tools") or [])
            cursor = result.get("nextCursor")
            if not cursor:
                break
        return mcp_types.ListToolsResult.model_validate({"tools": tools})

    async def call_tool(
        self,
        name: str,
        arguments: Optional[Dict[str, Any]] = None,
        *,
        elicitation_handler: Optional[ElicitationHandler] = None,
    ) -> mcp_types.CallToolResult:
        """``tools/call`` including the approval loop.

        Side effects: may block while the user answers a confirmation card
        (``elicitation_handler``). The replay must send the *same* arguments,
        because Google binds ``requestState`` to them.
        """
        args = dict(arguments or {})
        handler = elicitation_handler or self._elicitation_handler
        input_responses: Dict[str, Any] = {}
        request_state: Optional[str] = None

        for round_no in range(MAX_ELICITATION_ROUNDS + 1):
            params: Dict[str, Any] = {
                "name": name,
                "arguments": args,
                "_meta": self._meta(),
            }
            if request_state is not None:
                # Top-level members of params, never inside _meta (per spec).
                params["requestState"] = request_state
                params["inputResponses"] = input_responses
            result = await self._rpc("tools/call", params)
            if str(result.get("resultType") or "complete") != "input_required":
                return _to_call_tool_result(result)
            if round_no == MAX_ELICITATION_ROUNDS:
                break
            if handler is None:
                return _error_result(
                    f"{self.server_name}/{name} requires the user's approval, but this "
                    "conversation cannot show approval requests (no interactive chat)."
                )
            request_state = result.get("requestState")
            for key, req in (result.get("inputRequests") or {}).items():
                prompt = parse_elicitation_prompt(
                    server_name=self.server_name,
                    tool_name=name,
                    request_key=str(key),
                    request=req if isinstance(req, dict) else {},
                )
                if prompt is None:
                    logger.warning(
                        "native_http %s/%s: unsupported elicitation form %r, declining",
                        self.server_name,
                        name,
                        key,
                    )
                    input_responses[str(key)] = {"action": "decline"}
                    continue
                answer = await handler(prompt)
                # Responses accumulate across rounds until the final result.
                input_responses[str(key)] = answer.to_input_response(prompt.field)

        return _error_result(
            f"{self.server_name}/{name}: too many confirmation rounds "
            f"(>{MAX_ELICITATION_ROUNDS}); action not completed."
        )

    async def list_resources(self) -> mcp_types.ListResourcesResult:
        """``resources/list`` (data bridge); remote servers without resources return none."""
        result = await self._rpc("resources/list", {"_meta": self._meta()})
        return mcp_types.ListResourcesResult.model_validate(
            {"resources": result.get("resources") or []}
        )

    async def read_resource(self, uri: Any) -> mcp_types.ReadResourceResult:
        """``resources/read`` for one URI (data bridge)."""
        result = await self._rpc(
            "resources/read", {"uri": str(uri), "_meta": self._meta()}
        )
        return mcp_types.ReadResourceResult.model_validate(
            {"contents": result.get("contents") or []}
        )

    # -- transport ------------------------------------------------------------

    def _meta(self) -> Dict[str, Any]:
        """Per-request client metadata required by the stateless protocol."""
        return {
            "io.modelcontextprotocol/protocolVersion": PROTOCOL_VERSION,
            "io.modelcontextprotocol/clientInfo": dict(self._client_info),
            "io.modelcontextprotocol/clientCapabilities": {"elicitation": {"form": {}}},
        }

    async def _rpc(self, method: str, params: Dict[str, Any]) -> Dict[str, Any]:
        """POST one JSON-RPC request and return ``result``; raise ``McpError`` on errors.

        A 401 triggers exactly one retry with a forced token refresh (Google
        access tokens last one hour, the pooled session lives longer).
        """
        req_id = next(self._ids)
        body = {"jsonrpc": "2.0", "id": req_id, "method": method, "params": params}
        routing = _routing_headers(method, params)
        response = await self._post(body, routing, force_refresh=False)
        if response.status_code == 401:
            response = await self._post(body, routing, force_refresh=True)
        if response.status_code >= 400 and not _looks_like_jsonrpc(response):
            snippet = response.text[:300].replace("\n", " ")
            raise RuntimeError(
                f"MCP server '{self.server_name}' HTTP {response.status_code} on {method}: {snippet}"
            )
        message = _parse_jsonrpc_response(response, req_id)
        if "error" in message and message["error"] is not None:
            err = message["error"] or {}
            raise McpError(
                mcp_types.ErrorData(
                    code=int(err.get("code") or -32603),
                    message=str(err.get("message") or "MCP error"),
                    data=err.get("data"),
                )
            )
        result = message.get("result")
        return result if isinstance(result, dict) else {}

    async def _post(
        self, body: Dict[str, Any], routing: Dict[str, str], *, force_refresh: bool
    ) -> httpx.Response:
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": PROTOCOL_VERSION,
            **routing,
        }
        lang = (os.getenv("AION_MCP_ACCEPT_LANGUAGE") or "").strip()
        if lang:
            # Language of the approval text Google writes in the form message.
            headers["Accept-Language"] = lang
        headers.update(await self._header_provider(force_refresh))
        async with httpx.AsyncClient(
            timeout=self._timeout, transport=self._transport
        ) as client:
            return await client.post(self.url, json=body, headers=headers)


# ---------------------------------------------------------------------------
# Parsing helpers
# ---------------------------------------------------------------------------


def _routing_headers(method: str, params: Mapping[str, Any]) -> Dict[str, str]:
    """``Mcp-Method`` / ``Mcp-Name`` headers of the stateless transport.

    They mirror the JSON-RPC body so gateways can route without parsing it.
    Google rejects a request without them, or with values that differ from the
    body, with JSON-RPC ``-32020 Header mismatch`` (verified against
    gmailmcp.googleapis.com; not shown on Google's elicitation page).
    """
    headers = {"Mcp-Method": method}
    if method in ("tools/call", "prompts/get") and params.get("name"):
        headers["Mcp-Name"] = str(params["name"])
    elif method == "resources/read" and params.get("uri"):
        headers["Mcp-Name"] = str(params["uri"])
    return headers


def _looks_like_jsonrpc(response: httpx.Response) -> bool:
    ctype = response.headers.get("content-type", "")
    return "json" in ctype or "event-stream" in ctype


def _parse_jsonrpc_response(response: httpx.Response, req_id: int) -> Dict[str, Any]:
    """Accept both plain JSON and SSE bodies (``data: {...}`` lines), as the spec requires."""
    ctype = response.headers.get("content-type", "")
    text = response.text
    if "event-stream" not in ctype:
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise RuntimeError(f"Invalid JSON-RPC response: {text[:200]}") from exc
        if isinstance(data, list):  # batch answer: pick ours
            data = next(
                (m for m in data if isinstance(m, dict) and m.get("id") == req_id), {}
            )
        return data if isinstance(data, dict) else {}

    # SSE: one or more events; data lines of one event are joined with "\n".
    candidates: List[Dict[str, Any]] = []
    buf: List[str] = []
    for line in text.splitlines() + [""]:
        if line.startswith("data:"):
            buf.append(line[5:].lstrip())
        elif not line.strip() and buf:
            try:
                msg = json.loads("\n".join(buf))
                if isinstance(msg, dict):
                    candidates.append(msg)
            except json.JSONDecodeError:
                pass
            buf = []
    for msg in candidates:
        if msg.get("id") == req_id and ("result" in msg or "error" in msg):
            return msg
    # Fall back to the last response-looking message (servers may omit the id echo).
    for msg in reversed(candidates):
        if "result" in msg or "error" in msg:
            return msg
    raise RuntimeError("SSE response without a JSON-RPC result")


def _to_call_tool_result(result: Mapping[str, Any]) -> mcp_types.CallToolResult:
    """Drop protocol-only members and build the standard ``CallToolResult``."""
    clean = {
        k: v
        for k, v in result.items()
        if k not in ("resultType", "requestState", "inputRequests")
    }
    clean.setdefault("content", [])
    return mcp_types.CallToolResult.model_validate(clean)


def _error_result(text: str) -> mcp_types.CallToolResult:
    return mcp_types.CallToolResult(
        content=[mcp_types.TextContent(type="text", text=text)], isError=True
    )


def _aion_version() -> str:
    """AION release from ``version.json`` (sent as clientInfo.version)."""
    try:
        from pathlib import Path

        path = Path(__file__).resolve().parent.parent / "version.json"
        return str(json.loads(path.read_text(encoding="utf-8")).get("version") or "0")
    except Exception:
        return "0"
