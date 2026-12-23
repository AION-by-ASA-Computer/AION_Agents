"""Live Node connections.

Owns every WebSocket of ``/v1/devices/connect``: authentication by ticket,
limits, one connection per node (the newest wins), discovery of what the node
offers, event subscriptions, and the calls made by the agent tools.

State is in process memory, which is why the backend runs with one worker.
WebSocket pings (liveness) are sent by uvicorn (``--ws-ping-interval``).
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import Counter
from typing import Any, Dict, Optional, Set, Tuple

from mcp import types as mcp_types
from starlette.websockets import WebSocket, WebSocketState

from src.data.engine import get_async_session_maker
from src.data.models import Device, User
from src.devices import events_store, pairing, registry, relay
from src.devices import settings as device_settings
from src.devices.errors import DeviceError
from src.devices.protocol import events as events_protocol
from src.devices.protocol import frames
from src.devices.protocol.manifest import (
    EVENTS_EXTENSION_KEY,
    EXTENSION_KEY,
    validate_manifest,
)
from src.devices.session import DeviceMcpSession

logger = logging.getLogger("aion.devices.gateway")

DEVICE_CHANGED = "notifications/com.aion-asa/device_changed"
# How long unrequested captures are refused after a call was cancelled.
LATE_UPLOAD_SEC = 120
# Per connection, per minute. Far above normal use: a broken or hostile node.
MAX_MESSAGES_PER_MINUTE = 1200
MAX_EVENTS_PER_MINUTE = 120
# How long a call waits for a free slot before ``capability_busy``.
BUSY_WAIT_SEC = 10.0


class _Window:
    """Fixed one-minute counter."""

    def __init__(self, limit: int) -> None:
        self.limit = limit
        self.start = time.monotonic()
        self.count = 0

    def allow(self) -> bool:
        now = time.monotonic()
        if now - self.start >= 60:
            self.start, self.count = now, 0
        self.count += 1
        return self.count <= self.limit


class Connection:
    """One open socket of one node."""

    def __init__(self, ws: WebSocket, node: Device) -> None:
        self.ws = ws
        self.node_id = node.id
        self.tenant = node.tenant_id
        self.closed = False
        self.session = DeviceMcpSession(self.send, client_version=_version())
        self.tools: Set[str] = set()
        self.is_phone = node.device_class == "phone"
        # The node relaying this connection, once its proof was accepted.
        self.via_node_id: Optional[str] = None
        self.slots = asyncio.Semaphore(4)
        # subscription id -> (child row id, child key, event name)
        self.subscriptions: Dict[str, Tuple[str, str, str]] = {}
        # Extra stream arguments in force, by subscription key.
        self.arguments: Dict[Tuple[str, str, str], Any] = {}
        # Discovery and a rule change may both align the streams.
        self.subscribing = asyncio.Lock()
        self.ready = asyncio.Event()
        self._send_lock = asyncio.Lock()
        self._sync_task: Optional[asyncio.Task] = None
        self._sync_again = False
        self.messages = _Window(MAX_MESSAGES_PER_MINUTE)
        self.events = _Window(MAX_EVENTS_PER_MINUTE)

    async def send(self, message: Dict[str, Any]) -> None:
        if self.closed:
            raise DeviceError("offline", 409, "The device is offline")
        async with self._send_lock:
            await self.ws.send_json(message)

    async def close(self, code: int) -> None:
        """Stop using the socket at once, then close it."""
        if self.closed:
            return
        self.closed = True
        self.session.close()
        if self._sync_task:
            self._sync_task.cancel()
        try:
            if self.ws.application_state == WebSocketState.CONNECTED:
                await self.ws.close(code)
        except Exception as exc:  # noqa: BLE001 - already closed by the peer
            logger.debug("close of %s failed: %s", self.node_id, exc)


def _triggers():
    """The trigger engine, imported late: it depends on this module."""
    from src.devices.triggers.engine import engine

    return engine


def _version() -> str:
    from src.mcp_native_http import _aion_version

    return _aion_version()


def object_arguments(
    manifest: Dict[str, Any], labels: set, models: set
) -> Optional[Dict[str, Any]]:
    """``labels``/``model`` of an object stream, within what the child's models
    have: one unknown label would refuse the whole stream. A child that lists
    no object model takes them as a plain filter."""
    model = next(iter(models)) if len(models) == 1 else None
    detects = [d for d in manifest.get("detects") or [] if d.get("kind") == "object"]
    if detects:
        chosen = [d for d in detects if d.get("model") == model]
        if not chosen:
            chosen, model = detects, None
        offered = {label for d in chosen for label in d.get("labels") or []}
        labels = labels & offered
    if not labels:
        return None
    return {"labels": sorted(labels)[:200], **({"model": model} if model else {})}


class DeviceGateway:
    """Registry of live connections (one per node)."""

    def __init__(self) -> None:
        self._connections: Dict[str, Connection] = {}
        # (node, child) -> calls in flight, and until when uploads are refused.
        self._busy: Counter = Counter()
        # (node, child) -> [pictures uploaded, pictures asked] of a running burst
        self._bursts: Dict[Tuple[str, str], list] = {}
        self._abandoned: Dict[Tuple[str, str], float] = {}
        self.loop: Optional[asyncio.AbstractEventLoop] = None

    # -- queries --------------------------------------------------------------

    def is_online(self, node_id: str) -> bool:
        return node_id in self._connections

    def get(self, node_id: str) -> Optional[Connection]:
        return self._connections.get(node_id)

    # -- connection life cycle ------------------------------------------------

    async def serve(self, ws: WebSocket) -> None:
        """Handle one ``/v1/devices/connect`` socket until it closes."""
        self.loop = asyncio.get_running_loop()
        offered = list(ws.scope.get("subprotocols") or [])
        subprotocol = frames.SUBPROTOCOL if frames.SUBPROTOCOL in offered else None
        ticket = next(
            (
                p[len(frames.TICKET_SUBPROTOCOL_PREFIX) :]
                for p in offered
                if p.startswith(frames.TICKET_SUBPROTOCOL_PREFIX)
            ),
            "",
        )
        node, refusal = None, frames.CLOSE_BAD_TICKET
        if subprotocol:
            try:
                node = await pairing.node_for_ticket(ticket)
                await device_settings.require_enabled(node.tenant_id)
            except DeviceError as exc:
                node = None
                if exc.code == "devices_disabled":
                    refusal = frames.CLOSE_MAINTENANCE
        # Accept first so that a browser can read the close code.
        await ws.accept(subprotocol=subprotocol)
        if node is None:
            await ws.close(refusal)
            return
        if (
            node.id not in self._connections
            and len(self._connections) >= device_settings.max_connections()
        ):
            await ws.close(frames.CLOSE_RATE_LIMITED)
            return

        conn = Connection(ws, node)
        conn.via_node_id = await relay.accepted(
            ws.headers.get(relay.RELAY_HEADER, ""), node
        )
        await registry.set_via(node.id, conn.via_node_id)
        previous = self._connections.get(node.id)
        self._connections[node.id] = conn
        if previous is not None:
            await previous.close(frames.CLOSE_REPLACED)
        await registry.touch(node.id)
        self.schedule_sync(conn)
        _triggers().node_connected(node.id)
        chosen = await relay.phone_node(node.tenant_id)
        if chosen is not None and chosen.id == node.id:
            await self.move_phones(node.tenant_id)
        try:
            await self._read(conn)
        finally:
            if self._connections.get(node.id) is conn:
                del self._connections[node.id]
            conn.closed = True
            conn.session.close()
            if conn._sync_task:
                conn._sync_task.cancel()
            await registry.touch(node.id)
            _triggers().node_disconnected(node.id)

    async def _read(self, conn: Connection) -> None:
        while not conn.closed:
            try:
                frame = await conn.ws.receive()
            except RuntimeError:  # received after the disconnect message
                return
            if frame["type"] == "websocket.disconnect":
                # 4009 is what a browser sends where others send 1009.
                if frame.get("code") in (frames.CLOSE_TOO_BIG, 4009):
                    logger.warning("%s refused an oversized frame", conn.node_id)
                return
            if conn.closed:
                return
            if not conn.messages.allow():
                await conn.close(frames.CLOSE_RATE_LIMITED)
                return
            text = frame.get("text")
            if text is None:
                # Audio frames have no consumer yet: only enforce the limit.
                if len(frame.get("bytes") or b"") > frames.MAX_BINARY_BYTES:
                    await conn.close(frames.CLOSE_TOO_BIG)
                    return
                continue
            if len(text.encode("utf-8", "replace")) > frames.MAX_TEXT_BYTES:
                await conn.close(frames.CLOSE_TOO_BIG)
                return
            message = frames.parse_message(text)
            if message is None:
                continue
            try:
                await self._dispatch(conn, message)
            except Exception:  # noqa: BLE001 - one bad message, not the socket
                logger.warning("message of %s failed", conn.node_id, exc_info=True)

    async def _dispatch(self, conn: Connection, message: Dict[str, Any]) -> None:
        method = message.get("method")
        if method is None:
            if not conn.session.handle_response(message):
                # A stream is answered only when it is over: refused at once,
                # or ended by the node after ``terminated``.
                conn.subscriptions.pop(str(message.get("id")), None)
            return
        if "id" in message:
            # A node can never invoke anything on the gateway.
            await conn.send(
                {
                    "jsonrpc": "2.0",
                    "id": message["id"],
                    "error": {"code": -32601, "message": "Method not found"},
                }
            )
            return
        params = message.get("params")
        params = params if isinstance(params, dict) else {}
        if method == events_protocol.NOTIFY_EVENT:
            await self._on_event(conn, params)
        elif method in (
            events_protocol.NOTIFY_ACTIVE,
            events_protocol.NOTIFY_HEARTBEAT,
        ):
            await self._on_position(conn, params)
        elif method == events_protocol.NOTIFY_TERMINATED:
            # Forget the stream so that the next resync may open it again.
            meta = params.get("_meta")
            if isinstance(meta, dict):
                sub_id = meta.get(events_protocol.SUBSCRIPTION_META)
                conn.subscriptions.pop(str(sub_id), None)
        elif method == DEVICE_CHANGED:
            self.schedule_sync(conn)

    async def _on_event(self, conn: Connection, params: Dict[str, Any]) -> None:
        event = events_protocol.parse_event(params)
        if event is None or not conn.events.allow():
            return
        sub = conn.subscriptions.get(event.subscription_id)
        # Only what was asked for: subscribed child, name and target.
        if sub is None or event.name != sub[2] or event.data.get("target") != sub[1]:
            return
        row_id = await events_store.record(conn.tenant, sub[0], event)
        if row_id:
            _triggers().notify(row_id)
        # Also after a duplicate: the node is past this position.
        await events_store.save_cursor(sub[0], sub[2], event.cursor)

    async def _on_position(self, conn: Connection, params: Dict[str, Any]) -> None:
        """``active`` / ``heartbeat``: save where the stream stands."""
        meta = params.get("_meta")
        cursor = params.get("cursor")
        if not isinstance(meta, dict) or not isinstance(cursor, str):
            return
        sub = conn.subscriptions.get(str(meta.get(events_protocol.SUBSCRIPTION_META)))
        if sub is not None:
            await events_store.save_cursor(sub[0], sub[2], cursor)

    # -- discovery and subscriptions ------------------------------------------

    def schedule_sync(self, conn: Connection) -> None:
        """(Re)run discovery; requests arriving meanwhile are coalesced."""
        if conn._sync_task and not conn._sync_task.done():
            conn._sync_again = True
            return
        conn._sync_task = asyncio.create_task(self._sync(conn))

    async def _sync(self, conn: Connection) -> None:
        while True:
            conn._sync_again = False
            try:
                discovered = await conn.session.discover()
                extensions = (discovered.get("capabilities") or {}).get(
                    "extensions"
                ) or {}
                manifest = validate_manifest(extensions.get(EXTENSION_KEY))
                conn.is_phone = manifest["class"] == "phone"
                if conn.is_phone and not conn.via_node_id:
                    manifest = relay.phone_only(manifest)
                listed = await conn.session.list_tools()
                if EVENTS_EXTENSION_KEY in extensions:
                    await conn.session.list_events()
                conn.tools = {t.name for t in listed.tools}
                conn.slots = asyncio.Semaphore(manifest["limits"]["maxConcurrentCalls"])
                await registry.apply_manifest(
                    conn.node_id, manifest, sorted(conn.tools)
                )
                await self._subscribe(conn)
                conn.ready.set()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - keep the socket, log why
                logger.warning("discovery of %s failed: %s", conn.node_id, exc)
            if not conn._sync_again:
                return
            await asyncio.sleep(1)  # a node that keeps changing is throttled

    async def _subscribe(self, conn: Connection) -> None:
        async with conn.subscribing:
            await self._align_streams(conn)

    async def _align_streams(self, conn: Connection) -> None:
        """Align the streams with the granted events of the approved children."""
        wanted: Dict[Tuple[str, str, str], None] = {}
        children = await registry.list_children(conn.node_id)
        if not await self._may_listen(conn.node_id):
            for child in children:
                await events_store.drop_cursors(child.id, ())
        else:
            for child in children:
                if child.approval_state != registry.APPROVED:
                    continue
                declared = set(registry.manifest_of(child).get("events") or [])
                for name in registry.granted_of(child)["events"]:
                    if name in declared:
                        wanted[(child.id, child.child_key, name)] = None
        arguments = await self._stream_arguments(conn, wanted, children)
        for sub_id, key in list(conn.subscriptions.items()):
            if key not in wanted or conn.arguments.get(key) != arguments.get(key):
                del conn.subscriptions[sub_id]
                await conn.session.close_stream(sub_id)
        active = set(conn.subscriptions.values())
        for key in wanted:
            if key in active:
                continue
            cursor = await events_store.last_cursor(key[0], key[2])
            sub_id = conn.session.new_stream_id()
            conn.subscriptions[sub_id] = key
            conn.arguments[key] = arguments.get(key)
            await conn.session.open_stream(
                sub_id,
                events_protocol.stream_params(
                    key[2], key[1], cursor, arguments.get(key)
                ),
            )

    async def _stream_arguments(
        self,
        conn: Connection,
        wanted: Dict[Tuple[str, str, str], None],
        children: list,
    ) -> Dict[Tuple[str, str, str], Dict[str, Any]]:
        """Extra arguments per stream: what the trigger rules need.

        Objects are only asked for when a rule names them (the node runs its
        models for what is subscribed), so an unused object stream is dropped
        from ``wanted``. A picture is asked with an event only when a rule will
        look at one and the device allows photos without asking.
        """
        if not wanted:
            return {}
        needs = await _triggers().wanted_streams(conn.tenant)
        manifests = {c.id: registry.manifest_of(c) for c in children}
        out = {}
        for key in list(wanted):
            child_id, _, name = key
            need = needs.get(child_id)
            args: Dict[str, Any] = {}
            if name in ("vision.object_detected", "vision.object_left"):
                asked = need and object_arguments(
                    manifests.get(child_id) or {}, *need.objects()
                )
                if not asked:
                    del wanted[key]
                    continue
                args = asked
            if need and name in need.pictures:
                args["attach"] = "snapshot"
            if args:
                out[key] = args
        return out

    async def _may_listen(self, node_id: str) -> bool:
        """A personal node's events are collected only while its owner may
        use devices."""
        async with get_async_session_maker()() as session:
            node = await session.get(Device, node_id)
        if node is None or node.approval_state != registry.APPROVED:
            return False
        if not node.owner_user_id:
            return True
        from src.access.policy import FEATURE_DEVICES, can_use_feature
        from src.access.principal import load_principal

        principal = await load_principal(node.owner_user_id, node.tenant_id)
        return principal.exists and can_use_feature(principal, FEATURE_DEVICES)

    # -- actions --------------------------------------------------------------

    async def call(
        self,
        node_id: str,
        child_key: str,
        tool: str,
        arguments: Dict[str, Any],
        *,
        consent: str,
        timeout: float,
        frames: int = 0,
    ) -> mcp_types.CallToolResult:
        """``tools/call`` on one child. The caller has done every check.

        ``frames``: pictures a burst will upload, see :meth:`free_upload`.
        """
        conn = self._connections.get(node_id)
        if conn is None:
            raise DeviceError("offline", 409, "The device is offline")
        try:
            await asyncio.wait_for(conn.ready.wait(), 5)
        except asyncio.TimeoutError:
            raise DeviceError("offline", 409, "The device is still connecting")
        if tool not in conn.tools:
            raise DeviceError("unsupported", 409, f"The device has no {tool}")
        key = (node_id, child_key)
        slots = conn.slots
        try:
            await asyncio.wait_for(slots.acquire(), BUSY_WAIT_SEC)
        except asyncio.TimeoutError:
            raise DeviceError("capability_busy", 409, "The device is busy")
        self._busy[key] += 1
        if frames:
            self._bursts[key] = [0, frames]
        try:
            return await conn.session.call_tool(
                tool,
                # ``target`` last: nothing in the arguments can redirect it.
                {**arguments, "target": child_key},
                consent=consent,
                timeout=timeout,
            )
        except asyncio.CancelledError:
            self._abandon(key)
            raise
        except DeviceError as exc:
            if exc.code == "timeout":
                self._abandon(key)
            raise
        finally:
            if frames:
                self._bursts.pop(key, None)
            self._busy[key] -= 1
            if not self._busy[key]:
                del self._busy[key]
            slots.release()

    def _abandon(self, key: Tuple[str, str]) -> None:
        """A call was given up: refuse its capture if no other call wants one."""
        if self._busy.get(key) == 1:
            self._abandoned[key] = time.monotonic() + LATE_UPLOAD_SEC

    def free_upload(self, node_id: str, child_key: str) -> bool:
        """True for a picture of a running burst that is not to be rate limited.

        The first one counts, so a burst costs one upload of the Node's limit;
        only as many as were asked for are free, and only while it runs.
        """
        burst = self._bursts.get((node_id, child_key))
        if burst is None:
            return False
        burst[0] += 1
        return 1 < burst[0] <= burst[1]

    def has_cancelled_call(self, node_id: str, child_key: str) -> bool:
        """True while a late capture of a cancelled call may still arrive."""
        return self._abandoned.get((node_id, child_key), 0) > time.monotonic()

    def rejects_upload(self, node_id: str, child_key: str) -> bool:
        """True for an upload that can only belong to a cancelled call.

        While a newer call is waiting for its capture, uploads are accepted:
        an upload names no call, so the two cannot be told apart.
        """
        return (
            self.has_cancelled_call(node_id, child_key)
            and not self._busy[(node_id, child_key)]
        )

    async def disconnect(self, node_id: str, code: int) -> None:
        conn = self._connections.pop(node_id, None)
        if conn is not None:
            await conn.close(code)

    async def move_phones(self, tenant: str) -> None:
        """Close the phones that are not on the path they should use, so that
        they ask again. Called when the choice changes or the node arrives."""
        chosen = await relay.phone_node(tenant)
        target = chosen.id if chosen and self.is_online(chosen.id) else None
        for node_id, conn in list(self._connections.items()):
            if conn.is_phone and conn.tenant == tenant and conn.via_node_id != target:
                await self.disconnect(node_id, frames.CLOSE_MAINTENANCE)

    async def resubscribe(self) -> None:
        """Align the event streams of every connected node (triggers changed)."""
        for conn in list(self._connections.values()):
            if conn.ready.is_set():
                try:
                    await self._subscribe(conn)
                except Exception as exc:  # noqa: BLE001 - redone at reconnect
                    logger.warning("subscribe of %s failed: %s", conn.node_id, exc)

    async def resync(self, node_id: str) -> None:
        """After an approval or change: refresh subscriptions."""
        conn = self._connections.get(node_id)
        if conn is not None:
            self.schedule_sync(conn)

    async def close_all(self, code: int = frames.CLOSE_MAINTENANCE) -> None:
        for node_id in list(self._connections):
            await self.disconnect(node_id, code)

    async def revalidate(self) -> None:
        """Drop connections that lost their right to exist (periodic)."""
        for node_id, conn in list(self._connections.items()):
            if conn.via_node_id:
                chosen = await relay.phone_node(conn.tenant)
                if chosen is None or chosen.id != conn.via_node_id:
                    await self.disconnect(node_id, frames.CLOSE_MAINTENANCE)
                    continue
            async with get_async_session_maker()() as session:
                node = await session.get(Device, node_id)
                owner_gone = bool(
                    node
                    and node.owner_user_id
                    and await session.get(User, node.owner_user_id) is None
                )
            if node is None or node.revoked_at is not None or owner_gone:
                pairing.drop_tickets(node_id)
                await self.disconnect(node_id, frames.CLOSE_REVOKED)
            elif not await device_settings.is_enabled(conn.tenant):
                await self.disconnect(node_id, frames.CLOSE_MAINTENANCE)


gateway = DeviceGateway()
