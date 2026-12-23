"""Periodic housekeeping: expired media and events, abandoned pairings, and
connections that must no longer exist. Started by the API lifespan.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, select

from src.data.engine import get_async_session_maker
from src.data.models import Device
from src.devices import events_store, media
from src.devices import settings as device_settings
from src.devices.gateway import gateway
from src.devices.triggers import store as trigger_store

logger = logging.getLogger("aion.devices.maintenance")

INTERVAL_SEC = 60
# A paired node nobody approves is dropped after this long.
PENDING_NODE_TTL_HOURS = 24


async def run_once() -> None:
    now = datetime.now(timezone.utc)
    await media.delete_expired(now)
    current = await device_settings.get_settings()
    retained = now - timedelta(days=current.events_retention_days)
    await events_store.purge(retained)
    await trigger_store.purge_runs(retained)
    async with get_async_session_maker()() as session:
        stale = list(
            (
                await session.execute(
                    select(Device.id).where(
                        Device.parent_id.is_(None),
                        Device.approval_state == "pending",
                        Device.created_at
                        < now - timedelta(hours=PENDING_NODE_TTL_HOURS),
                    )
                )
            ).scalars()
        )
        if stale:
            await session.execute(delete(Device).where(Device.parent_id.in_(stale)))
            await session.execute(delete(Device).where(Device.id.in_(stale)))
            await session.commit()
    await gateway.revalidate()


async def maintenance_loop() -> None:
    while True:
        try:
            await run_once()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - try again at the next tick
            logger.warning("device maintenance failed", exc_info=True)
        await asyncio.sleep(INTERVAL_SEC)
