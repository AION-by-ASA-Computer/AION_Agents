"""Storage of received device events (``device_events``).

Events are kept so the agent tool ``device_events`` can answer "what
happened", and so the trigger engine (``src/devices/triggers/``) can decide
each one once. Rows expire after the tenant's retention period and are never
written to the audit chain.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError

from src.data.engine import get_async_session_maker
from src.data.models import Device, DeviceEvent
from src.devices.protocol import events as events_protocol
from src.devices.protocol.events import IncomingEvent


async def record(tenant: str, device_id: str, event: IncomingEvent) -> Optional[int]:
    """Store one event and return its row id; ``None`` for a retransmission."""
    async with get_async_session_maker()() as session:
        row = DeviceEvent(
            tenant_id=tenant,
            device_id=device_id,
            name=event.name,
            event_id=event.event_id,
            observed_at=event.observed_at,
            received_at=datetime.now(timezone.utc),
            cursor=event.cursor,
            data_json=json.dumps(event.data),
        )
        session.add(row)
        try:
            await session.commit()
        except IntegrityError:
            await session.rollback()
            return None
    return row.id


def _cursors(device: Device) -> Dict[str, str]:
    try:
        data = json.loads(device.cursors_json or "{}")
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


async def last_cursor(device_id: str, name: str) -> Optional[str]:
    """Where a new subscription resumes from (``None``: from now, no replay)."""
    async with get_async_session_maker()() as session:
        device = await session.get(Device, device_id)
    return _cursors(device).get(name) if device else None


async def save_cursor(device_id: str, name: str, cursor: Optional[str]) -> None:
    """Remember a stream position, also when no event came with it: otherwise
    the next subscription starts from now and buffered events are lost.
    """
    if not cursor or len(cursor) > events_protocol.MAX_CURSOR_CHARS:
        return
    async with get_async_session_maker()() as session:
        device = await session.get(Device, device_id)
        # A late heartbeat must not bring back the position of a removed grant.
        if device is None or device.approval_state != "approved":
            return
        granted = json.loads(device.granted_json or "{}")
        if name not in (granted.get("events") or []):
            return
        cursors = _cursors(device)
        if cursors.get(name) == cursor:
            return
        device.cursors_json = json.dumps({**cursors, name: cursor})
        await session.commit()


def keep_cursors(device: Device, names: Sequence[str]) -> None:
    """Forget the positions of events no longer collected (caller commits).

    Replaying from an old position would collect what happened while
    collection was not granted.
    """
    cursors = _cursors(device)
    device.cursors_json = json.dumps({n: c for n, c in cursors.items() if n in names})


async def drop_cursors(device_id: str, keep: Sequence[str]) -> None:
    async with get_async_session_maker()() as session:
        device = await session.get(Device, device_id)
        if device is not None:
            keep_cursors(device, keep)
            await session.commit()


async def list_events(
    device_ids: Sequence[str],
    *,
    since: Optional[datetime] = None,
    name: Optional[str] = None,
    limit: int = 50,
) -> List[Dict[str, Any]]:
    """Newest first. ``data`` is device-supplied and untrusted."""
    if not device_ids:
        return []
    q = select(DeviceEvent).where(DeviceEvent.device_id.in_(list(device_ids)))
    if since is not None:
        q = q.where(DeviceEvent.received_at >= since)
    if name:
        q = q.where(DeviceEvent.name == name)
    q = q.order_by(DeviceEvent.id.desc()).limit(max(1, min(limit, 200)))
    async with get_async_session_maker()() as session:
        rows = list((await session.execute(q)).scalars())
    out = []
    for row in rows:
        when = row.observed_at or row.received_at
        out.append(
            {
                "device_id": row.device_id,
                "name": row.name,
                "event_id": row.event_id,
                "at": (
                    when if when.tzinfo else when.replace(tzinfo=timezone.utc)
                ).isoformat(),
                "data": json.loads(row.data_json or "{}"),
            }
        )
    return out


async def purge(before: datetime) -> int:
    async with get_async_session_maker()() as session:
        result = await session.execute(
            delete(DeviceEvent).where(DeviceEvent.received_at < before)
        )
        await session.commit()
    return int(result.rowcount or 0)
