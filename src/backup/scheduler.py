"""In-process scheduler for automated backups (APScheduler, single worker)."""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Dict, Optional

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.combining import OrTrigger
from apscheduler.triggers.cron import CronTrigger

from src.runtime.cron_expression import (
    expand_cron_dow,
    parse_cron_fields,
    validate_cron_expression,
)

from . import engine
from .config import BackupConfig

logger = logging.getLogger("aion.backup.scheduler")

_JOB_ID = "aion_backup_schedule"
_scheduler: Optional[AsyncIOScheduler] = None


def _day_restricted(value: str) -> bool:
    return (value or "").strip() not in ("*", "?")


def build_backup_trigger(fields: Dict[str, str], timezone: str) -> Any:
    """CronTrigger with standard cron semantics for day-of-month/day-of-week.

    Standard 5-field cron combines a restricted day-of-month and a restricted
    day-of-week with OR; APScheduler's CronTrigger combines them with AND. In
    that case we compose the two triggers with OrTrigger. Day-of-week is
    expanded to names so Sunday is 0 or 7 and Monday is 1.
    """
    minute = fields["minute"]
    hour = fields["hour"]
    day = fields["day"]
    month = fields["month"]
    day_of_week = expand_cron_dow(fields["day_of_week"])
    common = {"timezone": timezone, "minute": minute, "hour": hour, "month": month}
    if _day_restricted(day) and _day_restricted(fields["day_of_week"]):
        return OrTrigger(
            [
                CronTrigger(**common, day=day, day_of_week="*"),
                CronTrigger(**common, day="*", day_of_week=day_of_week),
            ]
        )
    return CronTrigger(**common, day=day, day_of_week=day_of_week)


async def _scheduled_run() -> None:
    try:
        await asyncio.to_thread(engine.run_backup, None, triggered_by="schedule")
    except engine.BackupAlreadyRunning:
        logger.info("Scheduled backup skipped: another backup is running")
    except Exception as exc:  # noqa: BLE001 - status file already records the failure
        logger.warning("Scheduled backup failed: %s", exc)


async def run_backup_async(triggered_by: str = "manual") -> Dict[str, Any]:
    return await asyncio.to_thread(engine.run_backup, None, triggered_by=triggered_by)


def _remove_job() -> None:
    if _scheduler is None:
        return
    try:
        if _scheduler.get_job(_JOB_ID):
            _scheduler.remove_job(_JOB_ID)
    except Exception:  # noqa: BLE001
        logger.debug("Could not remove backup job", exc_info=True)


def reload_backup_schedule() -> Optional[str]:
    """Apply current config to the scheduler. Returns next run ISO or None."""
    global _scheduler
    cfg = BackupConfig.from_env()
    if not cfg.enabled or not cfg.configured:
        _remove_job()
        if cfg.enabled and not cfg.configured:
            logger.warning(
                "Backup enabled but incomplete config: %s",
                ", ".join(cfg.missing_fields),
            )
        return None

    try:
        validate_cron_expression(cfg.schedule_cron, cfg.timezone)
        fields = parse_cron_fields(cfg.schedule_cron)
        trigger = build_backup_trigger(fields, cfg.timezone)
    except ValueError as exc:
        logger.warning("Invalid backup schedule: %s", exc)
        _remove_job()
        return None

    try:
        if _scheduler is None:
            _scheduler = AsyncIOScheduler()
            _scheduler.start()
            logger.info("Backup AsyncIOScheduler started")
        _scheduler.add_job(
            _scheduled_run,
            trigger=trigger,
            id=_JOB_ID,
            replace_existing=True,
            max_instances=1,
            coalesce=True,
            misfire_grace_time=3600,
        )
        job = _scheduler.get_job(_JOB_ID)
        nxt = job.next_run_time.isoformat() if job and job.next_run_time else None
        logger.info(
            "Backup scheduled cron=%r tz=%s next=%s",
            cfg.schedule_cron,
            cfg.timezone,
            nxt,
        )
        return nxt
    except Exception as exc:  # noqa: BLE001
        logger.warning("Could not schedule backup: %s", exc)
        _remove_job()
        return None


def get_next_run_iso() -> Optional[str]:
    if _scheduler is None:
        return None
    try:
        job = _scheduler.get_job(_JOB_ID)
        if job and job.next_run_time:
            return job.next_run_time.isoformat()
    except Exception:  # noqa: BLE001
        return None
    return None


def start_backup_scheduler() -> Optional[str]:
    engine.reset_stale_running_status()
    return reload_backup_schedule()


def stop_backup_scheduler() -> None:
    global _scheduler
    if _scheduler is not None:
        try:
            _scheduler.shutdown(wait=False)
        except Exception:  # noqa: BLE001
            logger.debug("Backup scheduler shutdown error", exc_info=True)
        _scheduler = None
        logger.info("Backup scheduler stopped")
