"""The hours a trigger is active: days of the week and a window in a time zone."""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import Any, Dict, Optional
from zoneinfo import ZoneInfo

from src.devices.errors import DeviceError

_TIME = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


def clean(raw: Any) -> Optional[Dict[str, Any]]:
    """``{days: [1..7] (1 = Monday), from, to, tz}``; None means always."""
    if raw is None:
        return None
    try:
        days = sorted({int(d) for d in raw["days"]})
        start, end, tz = str(raw["from"]), str(raw["to"]), str(raw["tz"])
        ZoneInfo(tz)
        if not days or days[0] < 1 or days[-1] > 7:
            raise ValueError("days")
        if not _TIME.match(start) or not _TIME.match(end):
            raise ValueError("time")
    except Exception:  # noqa: BLE001 - any malformed member
        raise DeviceError("invalid_schedule", 422)
    return {"days": days, "from": start, "to": end, "tz": tz}


def active(schedule: Optional[Dict[str, Any]], now: datetime) -> bool:
    """``now`` is aware. A window crossing midnight belongs to the day it
    starts on; ``from == to`` is the whole day."""
    if not schedule:
        return True
    local = now.astimezone(ZoneInfo(schedule["tz"]))
    clock = local.strftime("%H:%M")
    start, end = schedule["from"], schedule["to"]
    today = local.isoweekday() in schedule["days"]
    if start == end:
        return today
    if start < end:
        return today and start <= clock < end
    if clock >= start:
        return today
    return clock < end and (local - timedelta(days=1)).isoweekday() in schedule["days"]
