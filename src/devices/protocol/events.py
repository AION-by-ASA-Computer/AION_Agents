"""Client side of the MCP Events extension (SEP-3415), push mode only.

The only module that knows the event wire shapes, so a change of the draft
extension stays local. ``gateway.py`` sends ``events/stream`` requests built
here (long-lived: no response until the stream ends) and feeds the matching
notifications back through ``parse_event``.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, Mapping, Optional

METHOD_LIST = "events/list"
METHOD_STREAM = "events/stream"
NOTIFY_ACTIVE = "notifications/events/active"
NOTIFY_EVENT = "notifications/events/event"
NOTIFY_HEARTBEAT = "notifications/events/heartbeat"
NOTIFY_TERMINATED = "notifications/events/terminated"
SUBSCRIPTION_META = "io.modelcontextprotocol/subscriptionId"

# How old a buffered event may be when a Node replays it after a reconnect.
MAX_AGE_MS = 24 * 3600 * 1000
# Payload stored per event; events are small facts, media travel separately.
MAX_DATA_BYTES = 8 * 1024
MAX_CURSOR_CHARS = 256


@dataclass(frozen=True)
class IncomingEvent:
    """A validated ``notifications/events/event`` (payload still untrusted)."""

    subscription_id: str
    event_id: str
    name: str
    observed_at: Optional[datetime]
    cursor: Optional[str]
    data: Dict[str, Any]


def stream_params(
    name: str,
    target: str,
    cursor: Optional[str],
    arguments: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """``params`` of one subscription (``_meta`` is added by the session)."""
    return {
        "name": name,
        # ``attach`` only comes from a trigger rule and a device that allows it.
        "arguments": {**(arguments or {}), "target": target},
        "cursor": cursor,
        "maxAgeMs": MAX_AGE_MS,
    }


def _timestamp(value: Any) -> Optional[datetime]:
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def parse_event(params: Mapping[str, Any]) -> Optional[IncomingEvent]:
    """Validate an event notification; ``None`` when it must be ignored."""
    meta = params.get("_meta")
    data = params.get("data")
    if not isinstance(meta, dict) or not isinstance(data, dict):
        return None
    sub = meta.get(SUBSCRIPTION_META)
    event_id = params.get("eventId")
    name = params.get("name")
    if sub is None or not isinstance(event_id, str) or not isinstance(name, str):
        return None
    if not event_id or len(event_id) > 128 or not name or len(name) > 128:
        return None
    if len(json.dumps(data)) > MAX_DATA_BYTES:
        return None
    cursor = params.get("cursor")
    if not isinstance(cursor, str) or len(cursor) > MAX_CURSOR_CHARS:
        cursor = None
    return IncomingEvent(
        subscription_id=str(sub),
        event_id=event_id,
        name=name,
        observed_at=_timestamp(params.get("timestamp")),
        cursor=cursor,
        data=data,
    )
