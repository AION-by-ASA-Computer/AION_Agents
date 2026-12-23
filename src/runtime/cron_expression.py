"""Validate cron expressions and compute next run (croniter + timezone)."""

from __future__ import annotations

import os
from datetime import datetime, timezone
from typing import Optional
from zoneinfo import ZoneInfo

from croniter import croniter


def default_timezone() -> str:
    return (os.environ.get("AION_CRON_DEFAULT_TIMEZONE") or "UTC").strip() or "UTC"


def parse_cron_fields(expr: str) -> dict[str, str]:
    parts = (expr or "").strip().split()
    if len(parts) != 5:
        raise ValueError(f"Expected 5-field cron, got {len(parts)} fields")
    return {
        "minute": parts[0],
        "hour": parts[1],
        "day": parts[2],
        "month": parts[3],
        "day_of_week": parts[4],
    }


_DOW_VALUE = {
    "sun": 0,
    "mon": 1,
    "tue": 2,
    "wed": 3,
    "thu": 4,
    "fri": 5,
    "sat": 6,
}
_APS_DOW = ("sun", "mon", "tue", "wed", "thu", "fri", "sat")


def _dow_number(token: str) -> int:
    text = (token or "").strip().lower()
    if text in _DOW_VALUE:
        return _DOW_VALUE[text]
    if text.isdigit() and 0 <= int(text) <= 7:
        return int(text)
    raise ValueError(f"Invalid day-of-week value: {token!r}")


def expand_cron_dow(field: str) -> str:
    """Convert a standard 5-field cron day-of-week field to APScheduler names.

    Standard cron counts Sunday as 0 (or 7) and Monday as 1, while APScheduler's
    numeric day_of_week starts from Monday (0). Expanding to explicit names
    (``sun``, ``mon``, …) removes the ambiguity and accepts 7 as Sunday.
    """
    text = (field or "").strip()
    if not text:
        raise ValueError("day_of_week is required")
    if text in ("*", "?"):
        return "*"
    days: set[int] = set()
    for raw in text.split(","):
        part = raw.strip()
        if not part:
            raise ValueError(f"Invalid day-of-week field: {field!r}")
        base, slash, step_text = part.partition("/")
        if slash:
            try:
                step = int(step_text)
            except ValueError as exc:
                raise ValueError(f"Invalid day-of-week step: {part!r}") from exc
            if step <= 0:
                raise ValueError(f"Invalid day-of-week step: {part!r}")
        else:
            step = 1
        if base in ("*", "?"):
            start, end = 0, 6
        elif "-" in base:
            first, second = base.split("-", 1)
            start = _dow_number(first)
            end = _dow_number(second)
            if end < start and end == 0:
                end = 7
        else:
            start = _dow_number(base)
            end = (6 if start <= 6 else 7) if slash else start
        if end < start:
            raise ValueError(f"Invalid day-of-week range: {part!r}")
        for value in range(start, end + 1, step):
            days.add(value % 7)
    if not days:
        raise ValueError(f"Invalid day-of-week field: {field!r}")
    return ",".join(_APS_DOW[d] for d in sorted(days))


def validate_cron_expression(expr: str, tz_name: Optional[str] = None) -> str:
    """Return normalized cron expression or raise ValueError."""
    s = (expr or "").strip()
    if not s:
        raise ValueError("cron_expression is required")
    parse_cron_fields(s)
    tz = (tz_name or default_timezone()).strip() or "UTC"
    try:
        ZoneInfo(tz)
    except Exception as e:
        raise ValueError(f"Invalid timezone: {tz}") from e
    try:
        base = datetime.now(ZoneInfo(tz))
        it = croniter(s, base)
        _ = it.get_next(datetime)
    except Exception as e:
        raise ValueError(f"Invalid cron expression: {s!r}") from e
    return s


def compute_next_run_at(
    expr: str,
    tz_name: Optional[str] = None,
    *,
    after: Optional[datetime] = None,
) -> datetime:
    """Next fire time as UTC-aware datetime."""
    s = validate_cron_expression(expr, tz_name)
    tz = (tz_name or default_timezone()).strip() or "UTC"
    zi = ZoneInfo(tz)
    base = after or datetime.now(zi)
    if base.tzinfo is None:
        base = base.replace(tzinfo=zi)
    else:
        base = base.astimezone(zi)
    nxt = croniter(s, base).get_next(datetime)
    if nxt.tzinfo is None:
        nxt = nxt.replace(tzinfo=zi)
    return nxt.astimezone(timezone.utc)


def validate_session_mode(mode: str) -> str:
    m = (mode or "fixed").strip().lower()
    if m not in ("fixed", "new"):
        raise ValueError("session_mode must be 'fixed' or 'new'")
    return m
