"""In-process realtime event hub for collaborative conversations.

The backend runs with ``--workers 1`` (see CLAUDE.md): the active turn
registry (``src.api.v1.chat._background_runs``) and this hub hold all live
state. The module is intentionally small and transport-agnostic:

- ``publish`` assigns a monotonic sequence per conversation, appends the
  event to a bounded ring buffer (for short reconnects) and pushes it to every
  SSE subscriber;
- subscribers pass the last sequence they saw (``after``); if the gap is too
  old the caller gets a ``resync`` notification and refetches the snapshot
  (messages + conversation). This avoids persisting every token in SQLite and
  survives reloads/restarts without stale clients;
- active turns expose their metadata and accumulated chunks so a viewer that
  joins mid-turn receives a snapshot before the live tail;
- presence entries are ephemeral and removed when the SSE connection closes.

Durable state changes carry the conversation ``revision`` (bumped in SQLite
by the API handler before publishing) so clients can detect missed mutations.
No token or credential ever flows through here; events are serialized by the
SSE endpoints only to authorized callers (or to the filtered public endpoint).
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from typing import Any, Deque, Dict, List, Optional, Set, Tuple

logger = logging.getLogger("aion.conversation_events")

RING_SIZE = 1000


class _Subscriber:
    __slots__ = ("queue", "conversation_id", "connection_id", "rooms")

    def __init__(self, conversation_id: str, connection_id: str) -> None:
        self.conversation_id = conversation_id
        self.connection_id = connection_id
        self.rooms: Set[str] = {conversation_id}
        self.queue: asyncio.Queue = asyncio.Queue()


class ConversationEventHub:
    """Per-conversation pub/sub with bounded replay and presence."""

    def __init__(self) -> None:
        self._subs: Dict[str, Set[_Subscriber]] = {}
        self._ring: Dict[str, Deque[Dict[str, Any]]] = {}
        self._seq: Dict[str, int] = {}
        self._presence: Dict[str, Dict[str, Dict[str, Any]]] = {}
        # conversation_id -> {"meta": {...}, "chunks": list, "started_at": ...}
        self._active_turns: Dict[str, Dict[str, Any]] = {}
        self._conn_seq = 0

    # -- sequence / ring ---------------------------------------------------------

    def current_seq(self, conversation_id: str) -> int:
        """Last event sequence published for ``conversation_id`` (0 if none)."""
        return int(self._seq.get(conversation_id, 0))

    def _next_seq(self, conversation_id: str) -> int:
        seq = int(self._seq.get(conversation_id, 0)) + 1
        self._seq[conversation_id] = seq
        return seq

    def _make_event(
        self,
        conversation_id: str,
        event_type: str,
        payload: Optional[Dict[str, Any]] = None,
        *,
        actor: Optional[str] = None,
        revision: Optional[int] = None,
    ) -> Dict[str, Any]:
        seq = self._next_seq(conversation_id)
        event: Dict[str, Any] = {
            "type": event_type,
            "event_id": seq,
            "conversation_id": conversation_id,
            "timestamp": time.time(),
        }
        if actor:
            event["actor"] = actor
        if revision is not None:
            event["revision"] = int(revision)
        if payload:
            event.update(payload)
        return event

    def _push(self, conversation_id: str, event: Dict[str, Any]) -> None:
        ring = self._ring.get(conversation_id)
        if ring is None:
            ring = deque(maxlen=RING_SIZE)
            self._ring[conversation_id] = ring
        ring.append(event)
        for sub in list(self._subs.get(conversation_id, ())):
            try:
                sub.queue.put_nowait(event)
            except Exception as exc:  # pragma: no cover - defensive
                logger.debug("conversation event push failed: %s", exc)

    def publish_sync(
        self,
        conversation_id: str,
        event_type: str,
        payload: Optional[Dict[str, Any]] = None,
        *,
        actor: Optional[str] = None,
        revision: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Publish an event from the event loop or a sync callback in it.

        Safe to call with no subscribers: the event still enters the ring so a
        client that connects a moment later can replay from ``after``.
        """
        event = self._make_event(
            conversation_id,
            event_type,
            payload,
            actor=actor,
            revision=revision,
        )
        self._push(conversation_id, event)
        return event

    async def publish(
        self,
        conversation_id: str,
        event_type: str,
        payload: Optional[Dict[str, Any]] = None,
        *,
        actor: Optional[str] = None,
        revision: Optional[int] = None,
    ) -> Dict[str, Any]:
        return self.publish_sync(
            conversation_id,
            event_type,
            payload,
            actor=actor,
            revision=revision,
        )

    # -- subscribe ---------------------------------------------------------------

    def subscribe(
        self, conversation_id: str, *, after: Optional[int] = None
    ) -> Tuple[_Subscriber, List[Dict[str, Any]], bool]:
        """Register a subscriber and return ``(sub, replay, needs_resync)``.

        ``after`` is the last event_id the client saw. If it is older than the
        ring buffer (or in the future after a restart), ``needs_resync`` is
        True and the endpoint should send a ``resync`` event so the client
        reloads the snapshot via REST.
        """
        self._conn_seq += 1
        sub = _Subscriber(conversation_id, f"sse-{self._conn_seq}")
        self._subs.setdefault(conversation_id, set()).add(sub)
        replay: List[Dict[str, Any]] = []
        resync = False
        if after is not None:
            current = self.current_seq(conversation_id)
            ring = self._ring.get(conversation_id)
            if after < 0 or after > current:
                resync = True
            elif ring:
                oldest = int(ring[0].get("event_id") or 0)
                if after < oldest - 1:
                    resync = True
                else:
                    replay = [e for e in ring if int(e.get("event_id") or 0) > after]
            elif after != current:
                resync = True
        return sub, replay, resync

    def listen_room(self, sub: _Subscriber, room: str) -> None:
        """Attach an existing subscription queue to another broadcast room
        (e.g. ``project:<id>`` presence) without opening a second SSE stream."""
        if room in sub.rooms:
            return
        sub.rooms.add(room)
        self._subs.setdefault(room, set()).add(sub)

    def unlisten_room(self, sub: _Subscriber, room: str) -> None:
        sub.rooms.discard(room)
        subs = self._subs.get(room)
        if subs is not None:
            subs.discard(sub)
            if not subs:
                self._subs.pop(room, None)

    def publish_room_event(
        self, room: str, event_type: str, payload: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        """Ephemeral broadcast to a room (no ring/sequence; presence only)."""
        event: Dict[str, Any] = {
            "type": event_type,
            "room": room,
            "timestamp": time.time(),
            **(payload or {}),
        }
        for sub in list(self._subs.get(room, ())):
            try:
                sub.queue.put_nowait(event)
            except Exception:
                pass
        return event

    def unsubscribe(self, sub: _Subscriber) -> None:
        for room in list(sub.rooms):
            self.unlisten_room(sub, room)
        sub.rooms.clear()

    # -- active turn snapshot ----------------------------------------------------

    def set_active_turn(
        self,
        conversation_id: str,
        meta: Dict[str, Any],
        *,
        chunks: Optional[List[Dict[str, Any]]] = None,
    ) -> None:
        self._active_turns[conversation_id] = {
            "meta": dict(meta),
            "chunks": chunks if chunks is not None else [],
            "started_at": time.time(),
        }

    def update_active_turn_meta(self, conversation_id: str, **fields: Any) -> None:
        active = self._active_turns.get(conversation_id)
        if active is not None:
            active["meta"].update(fields)

    def clear_active_turn(self, conversation_id: str) -> None:
        self._active_turns.pop(conversation_id, None)

    def get_active_turn(self, conversation_id: str) -> Optional[Dict[str, Any]]:
        active = self._active_turns.get(conversation_id)
        if active is None:
            return None
        return {
            **active["meta"],
            "started_at": active.get("started_at"),
            "chunks": list(active.get("chunks") or []),
        }

    # -- presence ----------------------------------------------------------------

    def join_presence(
        self,
        conversation_id: str,
        connection_id: str,
        *,
        user_id: Optional[str] = None,
        display_name: Optional[str] = None,
        anonymous: bool = False,
    ) -> List[Dict[str, Any]]:
        room = self._presence.setdefault(conversation_id, {})
        room[connection_id] = {
            "connection_id": connection_id,
            "user_id": user_id,
            "display_name": display_name or user_id or "",
            "anonymous": bool(anonymous),
            "joined_at": time.time(),
        }
        return self.presence_list(conversation_id)

    def leave_presence(
        self, conversation_id: str, connection_id: str
    ) -> List[Dict[str, Any]]:
        room = self._presence.get(conversation_id)
        if room is not None:
            room.pop(connection_id, None)
            if not room:
                self._presence.pop(conversation_id, None)
        return self.presence_list(conversation_id)

    def presence_list(self, conversation_id: str) -> List[Dict[str, Any]]:
        """Named participants (one entry per connection, public anonymous counted)."""
        room = self._presence.get(conversation_id) or {}
        return [dict(v) for v in room.values()]

    def public_presence(self, conversation_id: str) -> Dict[str, int]:
        room = self._presence.get(conversation_id) or {}
        return {
            "anonymous_viewers": sum(1 for v in room.values() if v.get("anonymous"))
        }

    def drop_presence(self, conversation_id: str) -> None:
        self._presence.pop(conversation_id, None)

    # -- cleanup -----------------------------------------------------------------

    def clear_conversation(self, conversation_id: str) -> None:
        """Forget in-memory state of a deleted conversation."""
        self._ring.pop(conversation_id, None)
        self._seq.pop(conversation_id, None)
        self._active_turns.pop(conversation_id, None)
        self._presence.pop(conversation_id, None)
        for sub in list(self._subs.pop(conversation_id, ())):
            try:
                sub.queue.put_nowait(None)
            except Exception:
                pass


# Singleton shared by the pipeline, API endpoints and SSE routes.
conversation_events = ConversationEventHub()


def sync_presence_event(
    conversation_id: str, participants: List[Dict[str, Any]]
) -> None:
    """Publish a presence snapshot (authenticated viewers only, no emails)."""
    public = [
        {
            "user_id": p.get("user_id"),
            "display_name": p.get("display_name"),
            "anonymous": bool(p.get("anonymous")),
        }
        for p in participants
        if not p.get("anonymous")
    ]
    anonymous = sum(1 for p in participants if p.get("anonymous"))
    conversation_events.publish_sync(
        conversation_id,
        "presence",
        {"participants": public, "anonymous_viewers": anonymous},
    )
