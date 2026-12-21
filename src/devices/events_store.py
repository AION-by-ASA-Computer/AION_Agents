"""Storage of received device events (``device_events``).

Reactions to events are not built yet: events are kept so the agent tool
``device_events`` can answer "what happened". Rows expire after the tenant's
retention period and are never written to the audit chain.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError

from src.data.engine import get_async_session_maker
from src.data.models import DeviceEvent
from src.devices.protocol.events import IncomingEvent


async def record(tenant: str, device_id: str, event: IncomingEvent) -> bool:
    """Store one event; ``False`` for a retransmission (same dedup key)."""
    async with get_async_session_maker()() as session:
        session.add(
            DeviceEvent(
                tenant_id=tenant,
                device_id=device_id,
                name=event.name,
                event_id=event.event_id,
                observed_at=event.observed_at,
                received_at=datetime.now(timezone.utc),
                cursor=event.cursor,
                data_json=json.dumps(event.data),
            )
        )
        try:
            await session.commit()
        except IntegrityError:
            await session.rollback()
            return False
    return True


async def last_cursor(device_id: str, name: str) -> Optional[str]:
    """Where a new subscription resumes from."""
    async with get_async_session_maker()() as session:
        return await session.scalar(
            select(DeviceEvent.cursor)
            .where(
                DeviceEvent.device_id == device_id,
                DeviceEvent.name == name,
                DeviceEvent.cursor.is_not(None),
            )
            .order_by(DeviceEvent.id.desc())
            .limit(1)
        )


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
