"""Company devices offered to the access-rule editor.

``src/access/catalog.resource_catalog`` is synchronous (its other sources are
in memory), so the devices are read in a worker thread with a throwaway engine:
the shared async pool belongs to the API event loop.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
from typing import Dict, List

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool
from sqlalchemy.orm import aliased

from src.data.engine import get_engine
from src.data.models import Device
from src.devices.settings import tenant_id


async def _load() -> List[Dict[str, str]]:
    node = aliased(Device)
    engine = create_async_engine(get_engine().url, poolclass=NullPool)
    try:
        async with AsyncSession(engine) as session:
            rows = (
                await session.execute(
                    select(Device, node)
                    .join(node, node.id == Device.parent_id)
                    .where(
                        Device.tenant_id == tenant_id(),
                        Device.owner_user_id.is_(None),
                        Device.approval_state == "approved",
                    )
                )
            ).all()
    finally:
        await engine.dispose()
    return [
        {
            "id": child.id,
            "name": f"{parent.name} / {child.name}",
            "description": child.location or "",
        }
        for child, parent in rows
    ]


def company_devices() -> List[Dict[str, str]]:
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, _load()).result(timeout=10)
