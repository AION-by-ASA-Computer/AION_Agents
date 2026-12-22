"""MCP client session with one Node, over whatever sends the JSON messages.

Same surface as ``src/mcp_native_http.NativeHttpMcpSession`` (``list_tools`` /
``call_tool`` returning ``mcp.types`` results), but the transport is the
WebSocket the Node opened: the gateway owns the socket, sends what this class
produces and feeds responses back through ``handle_response``.
"""

from __future__ import annotations

import asyncio
import itertools
from typing import Any, Awaitable, Callable, Dict, Mapping, Optional

from mcp import types as mcp_types
from mcp.shared.exceptions import McpError

from src.devices.errors import DeviceError
from src.devices.protocol import events as events_protocol
from src.devices.protocol.manifest import EVENTS_EXTENSION_KEY

PROTOCOL_VERSION = "2026-07-28"
CONSENT_META = "com.aion-asa/consent"
DEFAULT_TIMEOUT_SEC = 15.0

Send = Callable[[Dict[str, Any]], Awaitable[None]]


class DeviceMcpSession:
    """Request/response correlation for one live Node connection."""

    def __init__(self, send: Send, *, client_version: str = "0") -> None:
        self._send = send
        self._client_info = {"name": "AION", "version": client_version}
        self._ids = itertools.count(1)
        self._pending: Dict[str, asyncio.Future] = {}
        self._closed = False

    def _meta(self, extra: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
        return {
            "io.modelcontextprotocol/protocolVersion": PROTOCOL_VERSION,
            "io.modelcontextprotocol/clientInfo": dict(self._client_info),
            "io.modelcontextprotocol/clientCapabilities": {
                "extensions": {EVENTS_EXTENSION_KEY: {}}
            },
            **(extra or {}),
        }

    async def request(
        self,
        method: str,
        params: Optional[Dict[str, Any]] = None,
        *,
        meta: Optional[Mapping[str, Any]] = None,
        timeout: float = DEFAULT_TIMEOUT_SEC,
    ) -> Dict[str, Any]:
        """Send one request and wait for its result.

        A timeout or cancellation tells the Node to stop with
        ``notifications/cancelled``.
        """
        if self._closed:
            raise DeviceError("offline", 409, "The device is offline")
        req_id = f"r{next(self._ids)}"
        future: asyncio.Future = asyncio.get_running_loop().create_future()
        self._pending[req_id] = future
        body = dict(params or {})
        body["_meta"] = self._meta(meta)
        try:
            await self._send(
                {"jsonrpc": "2.0", "id": req_id, "method": method, "params": body}
            )
            return await asyncio.wait_for(future, timeout)
        except asyncio.TimeoutError:
            await self._cancel(req_id)
            raise DeviceError("timeout", 504, "The device did not answer in time")
        except asyncio.CancelledError:
            # The turn was stopped: the Node stops recording and closes a prompt.
            await self._cancel(req_id)
            raise
        finally:
            self._pending.pop(req_id, None)

    async def _cancel(self, req_id: str) -> None:
        try:
            await self._send(
                {
                    "jsonrpc": "2.0",
                    "method": "notifications/cancelled",
                    "params": {"requestId": req_id, "_meta": self._meta()},
                }
            )
        except Exception:  # noqa: BLE001 - the socket may be gone already
            pass

    def handle_response(self, message: Mapping[str, Any]) -> bool:
        """Resolve the waiting request; ``False`` if the id is not ours."""
        future = self._pending.get(str(message.get("id")))
        if future is None or future.done():
            return False
        error = message.get("error")
        if error is not None:
            err = error if isinstance(error, dict) else {}
            try:
                code = int(err.get("code") or -32603)
            except (TypeError, ValueError):
                code = -32603
            future.set_exception(
                McpError(
                    mcp_types.ErrorData(
                        code=code,
                        message=str(err.get("message") or "device error")[:500],
                        data=err.get("data"),
                    )
                )
            )
        else:
            result = message.get("result")
            future.set_result(result if isinstance(result, dict) else {})
        return True

    def close(self) -> None:
        """Fail everything still waiting (socket closed or replaced)."""
        self._closed = True
        for future in self._pending.values():
            if not future.done():
                future.set_exception(
                    DeviceError("offline", 409, "The device disconnected")
                )

    # -- MCP methods ---------------------------------------------------------

    async def discover(self) -> Dict[str, Any]:
        return await self.request("server/discover")

    async def list_tools(self) -> mcp_types.ListToolsResult:
        tools: list = []
        cursor: Optional[str] = None
        for _ in range(10):  # a node never has this many pages
            result = await self.request(
                "tools/list", {"cursor": cursor} if cursor else {}
            )
            tools.extend(result.get("tools") or [])
            cursor = result.get("nextCursor")
            if not cursor:
                break
        return mcp_types.ListToolsResult.model_validate({"tools": tools[:256]})

    async def list_events(self) -> Dict[str, Any]:
        return await self.request(events_protocol.METHOD_LIST)

    async def call_tool(
        self,
        name: str,
        arguments: Dict[str, Any],
        *,
        consent: str,
        timeout: float = DEFAULT_TIMEOUT_SEC,
    ) -> mcp_types.CallToolResult:
        result = await self.request(
            "tools/call",
            {"name": name, "arguments": arguments},
            meta={CONSENT_META: consent},
            timeout=timeout,
        )
        clean = {k: v for k, v in result.items() if k != "resultType"}
        clean.setdefault("content", [])
        return mcp_types.CallToolResult.model_validate(clean)

    def new_stream_id(self) -> str:
        """Subscription id, taken first so replies can be matched at once."""
        return f"s{next(self._ids)}"

    async def open_stream(self, sub_id: str, params: Dict[str, Any]) -> None:
        """Start a long-lived ``events/stream``."""
        body = dict(params)
        body["_meta"] = self._meta()
        await self._send(
            {
                "jsonrpc": "2.0",
                "id": sub_id,
                "method": events_protocol.METHOD_STREAM,
                "params": body,
            }
        )

    async def close_stream(self, sub_id: str) -> None:
        await self._cancel(sub_id)
