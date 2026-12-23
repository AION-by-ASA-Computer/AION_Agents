"""Decides which device events start a turn.

One queue and one worker in process (the API runs with one worker). Every
event that reaches an enabled trigger leaves a row in
``device_trigger_runs``, also when nothing runs, so "why did it not start?"
has an answer. Order: event age, parameters, hours, cooldown, quota, then (in
``runner``) access, picture check and turn. See ``docs/devices/triggers.md``.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import func, select, update

from src.data.engine import get_async_session_maker
from src.data.models import (
    Device,
    DeviceEvent,
    DeviceTrigger,
    DeviceTriggerRun,
)
from src.devices import bindings, ports, registry
from src.devices import settings as device_settings
from src.devices.errors import DeviceError
from src.devices.gateway import gateway
from src.devices.protocol import vocabulary as v
from src.devices.triggers import catalogue, runner, schedule, store

logger = logging.getLogger("aion.devices.triggers")

# Older events are history, not news.
STALE_SEC = 120
CLOCK_SKEW_SEC = 30
# The one run that follows events seen during a run may start later than that.
FOLLOW_UP_MAX_SEC = 600
# What the turn does to a device must not start the same trigger again.
OWN_ACTION_SEC = 10
TENANT_RUNS_PER_HOUR = 60
QUOTA_HOURS_TO_PAUSE = 3
QUEUE_SIZE = 500
SWEEP_SEC = 30
# A node away shorter than this did not "come back".
ONLINE_AFTER_SEC = 30
MAX_PARALLEL_TURNS = 4
# Outcomes that used the trigger: they start the cooldown.
_STARTED = ("running", "ran", "failed", "check_no", "check_failed", "denied")
# Outcomes that reached the model: they count towards the quota.
_TURNS = ("running", "ran", "failed")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(value: Optional[datetime]) -> Optional[datetime]:
    if value is None or value.tzinfo:
        return value
    return value.replace(tzinfo=timezone.utc)


def event_time(observed: Optional[datetime], received: datetime) -> datetime:
    """When it happened. A device clock ahead or slightly off is not trusted;
    an event much older than its arrival is a replay and stays old."""
    received = _aware(received)
    observed = _aware(observed)
    if observed is None:
        return received
    behind = (received - observed).total_seconds()
    if behind > STALE_SEC:
        return observed
    return received if abs(behind) > CLOCK_SKEW_SEC else observed


@dataclass(frozen=True)
class Occurrence:
    """What a run is about. ``data`` is device-supplied and untrusted."""

    name: str
    at: datetime
    child_id: Optional[str]
    node_id: Optional[str]
    data: Dict[str, Any] = field(default_factory=dict)
    event_row_id: Optional[int] = None
    test: bool = False
    follow_up: bool = False
    merged: int = 0


@dataclass
class StreamNeeds:
    """What the rules on one child want its event streams to carry."""

    labels: set = field(default_factory=set)
    models: set = field(default_factory=set)
    # Events a rule will want a picture of.
    pictures: set = field(default_factory=set)

    def objects(self) -> Tuple[set, set]:
        return self.labels, self.models


class Engine:
    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        """Forget everything held in memory (start, and between tests)."""
        self._queue: Optional[asyncio.Queue] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._worker: Optional[asyncio.Task] = None
        self._lock: Optional[asyncio.Lock] = None
        self._slots: Optional[asyncio.Semaphore] = None
        self._runs: set = set()
        # trigger id -> what arrived while it was running (the latest, count).
        self._busy: Dict[str, Optional[Tuple[Occurrence, int]]] = {}
        # (trigger id, child id) -> waiting ``person_stays`` / ``device_offline``.
        self._timers: Dict[Tuple[str, str], asyncio.Task] = {}
        self._left: Dict[str, float] = {}
        # conversation id -> trigger id, and when that trigger touched a node.
        self._sessions: Dict[str, str] = {}
        self._acted: Dict[Tuple[str, str], float] = {}

    # -- lifecycle -------------------------------------------------------------

    async def start(self) -> None:
        self.reset()
        self._loop = asyncio.get_running_loop()
        self._queue = asyncio.Queue(QUEUE_SIZE)
        self._lock = asyncio.Lock()
        self._slots = asyncio.Semaphore(MAX_PARALLEL_TURNS)
        await self._recover()
        self._worker = asyncio.create_task(self._work(), name="device-triggers")

    async def stop(self) -> None:
        tasks = [t for t in (self._worker, *self._timers.values(), *self._runs) if t]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self.reset()

    @property
    def running(self) -> bool:
        return self._worker is not None

    # -- input, never blocking the gateway socket ------------------------------

    def notify(self, event_row_id: int) -> None:
        """A stored event. A full queue leaves it for the next sweep."""
        if self._queue is not None and not self._queue.full():
            self._queue.put_nowait(("event", event_row_id))

    def node_connected(self, node_id: str) -> None:
        if self._queue is not None and not self._queue.full():
            self._queue.put_nowait(("online", node_id))

    def node_disconnected(self, node_id: str) -> None:
        if self._queue is not None and not self._queue.full():
            self._queue.put_nowait(("offline", node_id))

    def note_action(self, session_id: str, node_id: str) -> None:
        """An action of a turn on a node (called from the tool threads)."""
        trigger_id = self._sessions.get(session_id)
        if trigger_id:
            self._acted[(trigger_id, node_id)] = time.monotonic()

    def watch_session(self, session_id: str, trigger_id: str) -> None:
        self._sessions[session_id] = trigger_id

    def forget(self, trigger_id: str) -> None:
        """The rule changed: nothing held for the old one may still fire."""
        self._cancel_timers(lambda key: key[0] == trigger_id)
        if trigger_id in self._busy:
            self._busy[trigger_id] = None

    def _cancel_timers(self, matches: Any) -> None:
        for key in [k for k in self._timers if matches(k)]:
            self._timers.pop(key).cancel()

    async def _work(self) -> None:
        while True:
            try:
                kind, value = await asyncio.wait_for(self._queue.get(), SWEEP_SEC)
            except asyncio.TimeoutError:
                kind, value = "sweep", None
            try:
                if kind == "event":
                    await self._event(value)
                elif kind == "online":
                    await self._online(value)
                elif kind == "offline":
                    await self._offline(value)
                else:
                    await self._sweep()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - one bad event must not stop the rest
                logger.warning("trigger engine: %s failed", kind, exc_info=True)

    async def _sweep(self) -> None:
        """Events stored and not yet decided (a full queue, a restart)."""
        async with get_async_session_maker()() as session:
            ids = list(
                (
                    await session.execute(
                        select(DeviceEvent.id)
                        .where(
                            DeviceEvent.evaluated_at.is_(None),
                            DeviceEvent.received_at >= _now() - timedelta(hours=1),
                        )
                        .order_by(DeviceEvent.id)
                        .limit(QUEUE_SIZE)
                    )
                ).scalars()
            )
        for row_id in ids:
            await self._event(row_id)

    # -- rules -------------------------------------------------------------

    async def _bound(self, tenant: str) -> List[Tuple[DeviceTrigger, bindings.Port]]:
        """Enabled triggers with what their port reaches for their owner.
        Access is checked later, so that a refusal leaves a row."""
        async with get_async_session_maker()() as session:
            triggers = list(
                (
                    await session.execute(
                        select(DeviceTrigger).where(
                            DeviceTrigger.tenant_id == tenant,
                            DeviceTrigger.enabled.is_(True),
                        )
                    )
                ).scalars()
            )
        if not triggers:
            return []
        bound = await bindings.list_ports(
            tenant,
            profile_slug=None,
            scopes=[ports.COMPANY_SCOPE, *{t.user_id for t in triggers}],
        )
        by_key = {(p.binding.profile_slug, p.name, p.binding.scope): p for p in bound}
        out = []
        for trigger in triggers:
            key = (trigger.agent_slug, trigger.port)
            port = by_key.get((*key, trigger.user_id)) or by_key.get(
                (*key, ports.COMPANY_SCOPE)
            )
            if port:
                out.append((trigger, port))
        return out

    async def _rules(self, tenant: str) -> List[Tuple[DeviceTrigger, str]]:
        return [(t, port.child.id) for t, port in await self._bound(tenant)]

    async def wanted_streams(self, tenant: str) -> Dict[str, StreamNeeds]:
        """Per child, the objects and pictures the rules on it ask for."""
        wanted: Dict[str, StreamNeeds] = {}
        for trigger, port in await self._bound(tenant):
            if trigger.kind.startswith("device_"):
                continue
            params = store.params_of(trigger)
            need = wanted.setdefault(port.child.id, StreamNeeds())
            if trigger.kind == "object_detected":
                need.labels.update(params.get("labels") or [])
                need.models.add(params.get("model"))
            # A picture only when someone will look at it and no question has
            # to be asked on the device for it.
            if (
                (trigger.kind == "described" or trigger.check_text)
                and port.effective_consent()["policy"] == v.CONSENT_STATION
                and "camera.snapshot" in registry.effective_capabilities(port.child)
            ):
                need.pictures.update(catalogue.events_of(trigger.kind, params))
        return wanted

    # -- events ----------------------------------------------------------------

    async def _event(self, row_id: int) -> None:
        now = _now()
        async with get_async_session_maker()() as session:
            # Taken before deciding: never twice, whatever happens next.
            taken = await session.execute(
                update(DeviceEvent)
                .where(DeviceEvent.id == row_id, DeviceEvent.evaluated_at.is_(None))
                .values(evaluated_at=now)
            )
            await session.commit()
            if not taken.rowcount:
                return
            event = await session.get(DeviceEvent, row_id)
            child = await session.get(Device, event.device_id)
        if child is None:
            return
        try:
            data = json.loads(event.data_json or "{}")
        except ValueError:
            data = {}
        occ = Occurrence(
            event.name,
            event_time(event.observed_at, event.received_at),
            child.id,
            child.parent_id,
            data,
            event.id,
        )
        for trigger, bound in await self._rules(event.tenant_id):
            if bound != child.id or trigger.kind.startswith("device_"):
                continue
            if _aware(trigger.created_at) > _aware(event.received_at):
                continue
            params = store.params_of(trigger)
            if occ.name not in catalogue.events_of(trigger.kind, params):
                continue
            await self._offer(trigger, params, occ)

    async def _offer(
        self, trigger: DeviceTrigger, params: Dict[str, Any], occ: Occurrence
    ) -> None:
        if (_now() - occ.at).total_seconds() > STALE_SEC:
            await self._note(trigger, occ, "stale", "old_event")
            return
        acted = self._acted.get((trigger.id, occ.node_id))
        if acted is not None and time.monotonic() - acted < OWN_ACTION_SEC:
            await self._note(trigger, occ, "filtered", "own_action")
            return
        stays = trigger.kind == "person_stays"
        key = (trigger.id, occ.child_id)
        if stays and occ.name == catalogue.PERSON_LEFT:
            waiting = self._timers.pop(key, None)
            if waiting:
                waiting.cancel()
            await self._note(trigger, occ, "filtered", "person_left")
            return
        if not catalogue.matches(trigger.kind, params, occ.name, occ.data):
            await self._note(trigger, occ, "filtered", "params")
            return
        if stays:
            if key in self._timers:
                await self._note(trigger, occ, "filtered", "already_waiting")
                return
            await self._note(trigger, occ, "filtered", "waiting")
            self._wait(key, params["minutes"] * 60, occ, online=True)
            return
        await self.fire(trigger, occ)

    # -- timers ------------------------------------------------------------

    def _wait(
        self,
        key: Tuple[str, str],
        seconds: float,
        occ: Occurrence,
        *,
        online: bool,
    ) -> None:
        """Fire ``occ`` later, if the node is then still ``online`` (or not)."""

        async def later() -> None:
            await asyncio.sleep(seconds)
            self._timers.pop(key, None)
            async with get_async_session_maker()() as session:
                trigger = await session.get(DeviceTrigger, key[0])
            if trigger is None or not trigger.enabled:
                return
            now = replace(occ, at=_now())
            if gateway.is_online(occ.node_id) is not online:
                await self._note(trigger, now, "stale", "node_changed")
                return
            await self.fire(trigger, now)

        self._timers[key] = asyncio.create_task(later())

    async def _of_node(self, node_id: str, kind: str) -> List[Tuple[Any, str]]:
        async with get_async_session_maker()() as session:
            node = await session.get(Device, node_id)
            if node is None:
                return []
            children = {
                c
                for c in (
                    await session.execute(
                        select(Device.id).where(Device.parent_id == node_id)
                    )
                ).scalars()
            }
        return [
            (t, c)
            for t, c in await self._rules(node.tenant_id)
            if c in children and t.kind == kind
        ]

    async def _offline(self, node_id: str) -> None:
        if gateway.is_online(node_id):
            return  # replaced by a newer connection
        self._left[node_id] = time.monotonic()
        # Nobody can tell any more whether the person is still there.
        for trigger, child in await self._of_node(node_id, "person_stays"):
            waiting = self._timers.pop((trigger.id, child), None)
            if waiting:
                waiting.cancel()
        for trigger, child in await self._of_node(node_id, "device_offline"):
            self._offline_timer(trigger, child, node_id, 0)

    def _offline_timer(
        self, trigger: DeviceTrigger, child: str, node_id: str, already: float
    ) -> None:
        key = (trigger.id, child)
        if key in self._timers:
            return
        minutes = store.params_of(trigger)["minutes"]
        occ = Occurrence("device.offline", _now(), child, node_id, {"minutes": minutes})
        self._wait(key, max(0, minutes * 60 - already), occ, online=False)

    async def _online(self, node_id: str) -> None:
        left = self._left.pop(node_id, None)
        for trigger, child in await self._of_node(node_id, "device_offline"):
            waiting = self._timers.pop((trigger.id, child), None)
            if waiting:
                waiting.cancel()
        # Only a node seen leaving: a restart of the server is not news.
        if left is None or time.monotonic() - left < ONLINE_AFTER_SEC:
            return
        for trigger, child in await self._of_node(node_id, "device_online"):
            await self.fire(
                trigger, Occurrence("device.online", _now(), child, node_id)
            )

    # -- running ---------------------------------------------------------------

    async def _note(
        self,
        trigger: DeviceTrigger,
        occ: Occurrence,
        outcome: str,
        reason: Optional[str] = None,
    ) -> DeviceTriggerRun:
        now = _now()
        row = DeviceTriggerRun(
            trigger_id=trigger.id,
            event_row_id=occ.event_row_id,
            outcome=outcome,
            reason=reason,
            is_test=occ.test,
            merged_count=occ.merged,
            started_at=now,
            finished_at=None if outcome == "running" else now,
        )
        async with get_async_session_maker()() as session:
            session.add(row)
            await session.commit()
        return row

    async def _count(self, *where: Any) -> int:
        async with get_async_session_maker()() as session:
            return await session.scalar(
                select(func.count()).select_from(DeviceTriggerRun).where(*where)
            )

    async def _over_quota(self, trigger: DeviceTrigger) -> Optional[str]:
        hour = _now() - timedelta(hours=1)
        recent = (
            DeviceTriggerRun.started_at >= hour,
            DeviceTriggerRun.outcome.in_(_TURNS),
        )
        if (
            await self._count(DeviceTriggerRun.trigger_id == trigger.id, *recent)
            >= trigger.max_runs_per_hour
        ):
            return "quota"
        async with get_async_session_maker()() as session:
            total = await session.scalar(
                select(func.count())
                .select_from(DeviceTriggerRun)
                .join(DeviceTrigger, DeviceTrigger.id == DeviceTriggerRun.trigger_id)
                .where(DeviceTrigger.tenant_id == trigger.tenant_id, *recent)
            )
        return "tenant_quota" if total >= TENANT_RUNS_PER_HOUR else None

    async def _keeps_hitting_quota(self, trigger_id: str) -> bool:
        now = _now()
        for hours in range(QUOTA_HOURS_TO_PAUSE):
            if (
                not await self._count(
                    DeviceTriggerRun.trigger_id == trigger_id,
                    DeviceTriggerRun.outcome == "quota",
                    DeviceTriggerRun.reason == "quota",
                    DeviceTriggerRun.started_at >= now - timedelta(hours=hours + 1),
                    DeviceTriggerRun.started_at < now - timedelta(hours=hours),
                )
                and hours
            ):
                return False
        return True

    async def fire(
        self, trigger: DeviceTrigger, occ: Occurrence
    ) -> Optional[DeviceTriggerRun]:
        """Apply hours, cooldown and quota, then run or queue. Returns the row."""
        async with self._lock:
            if not occ.test:
                if not schedule.active(store.schedule_of(trigger), _now()):
                    return await self._note(trigger, occ, "out_of_hours")
                since = _now() - timedelta(seconds=trigger.cooldown_sec)
                if not occ.follow_up and await self._count(
                    DeviceTriggerRun.trigger_id == trigger.id,
                    DeviceTriggerRun.outcome.in_(_STARTED),
                    DeviceTriggerRun.is_test.is_(False),
                    DeviceTriggerRun.started_at > since,
                ):
                    return await self._note(trigger, occ, "cooldown")
            over = await self._over_quota(trigger)
            if over:
                row = await self._note(trigger, occ, "quota", over)
                if over == "quota" and await self._keeps_hitting_quota(trigger.id):
                    await store.pause(trigger.id, "quota", actor="system")
                return row
            if trigger.id in self._busy:
                if occ.test:
                    raise DeviceError("trigger_busy", 409)
                waiting = self._busy[trigger.id]
                self._busy[trigger.id] = (occ, (waiting[1] if waiting else 0) + 1)
                return await self._note(trigger, occ, "merged")
            row = await self._note(
                trigger, occ, "running", "test" if occ.test else None
            )
            self._busy[trigger.id] = None
            task = asyncio.create_task(self._run(trigger.id, row.id, occ))
            self._runs.add(task)
            task.add_done_callback(self._runs.discard)
            return row

    async def _finish(self, run_id: int, result: runner.Result) -> None:
        async with get_async_session_maker()() as session:
            row = await session.get(DeviceTriggerRun, run_id)
            if row is None:  # the trigger was deleted meanwhile
                return
            row.outcome = result.outcome
            row.reason = result.reason or row.reason
            row.check_answer = result.check_answer
            row.media_id = result.media_id
            row.conversation_id = result.conversation_id
            row.error = (result.error or "")[:500] or None
            row.finished_at = _now()
            await session.commit()

    async def _run(self, trigger_id: str, run_id: int, occ: Occurrence) -> None:
        result = runner.Result("failed", "interrupted")
        try:
            async with self._slots:
                async with get_async_session_maker()() as session:
                    trigger = await session.get(DeviceTrigger, trigger_id)
                if trigger is None or not (trigger.enabled or occ.test):
                    result = runner.Result("filtered", "disabled")
                else:
                    result = await runner.execute(self, trigger, occ)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - the row must tell
            logger.warning("trigger %s failed", trigger_id, exc_info=True)
            result = runner.Result("failed", "internal_error", error=type(exc).__name__)
        finally:
            waiting = self._busy.pop(trigger_id, None)
            await asyncio.shield(self._finish(run_id, result))
        if waiting:
            await self._follow_up(trigger_id, *waiting)

    async def _follow_up(self, trigger_id: str, occ: Occurrence, merged: int) -> None:
        """The one run for everything that arrived during the previous one."""
        async with get_async_session_maker()() as session:
            trigger = await session.get(DeviceTrigger, trigger_id)
        if trigger is None or not trigger.enabled:
            return
        occ = replace(occ, follow_up=True, merged=merged)
        if (_now() - occ.at).total_seconds() > FOLLOW_UP_MAX_SEC:
            await self._note(trigger, occ, "stale", "old_event")
            return
        await self.fire(trigger, occ)

    async def test(self, trigger: DeviceTrigger) -> DeviceTriggerRun:
        """Run now with a sample event; hours and cooldown do not apply."""
        if not self.running:
            raise DeviceError("triggers_not_running", 503)
        bound = dict((t.id, c) for t, c in await self._rules(trigger.tenant_id))
        async with get_async_session_maker()() as session:
            child = bound.get(trigger.id) or ""
            device = await session.get(Device, child) if child else None
        params = store.params_of(trigger)
        names = (
            ()
            if trigger.kind.startswith("device_")
            else catalogue.events_of(trigger.kind, params)
        )
        occ = Occurrence(
            names[0] if names else "device." + trigger.kind.split("_")[1],
            _now(),
            device.id if device else None,
            device.parent_id if device else None,
            {"sample": True},
            test=True,
        )
        return await self.fire(trigger, occ)

    # -- restart ---------------------------------------------------------------

    async def _recover(self) -> None:
        """After a restart: close cut runs, decide recent events, set timers."""
        async with get_async_session_maker()() as session:
            await session.execute(
                update(DeviceTriggerRun)
                .where(DeviceTriggerRun.outcome == "running")
                .values(outcome="failed", reason="interrupted", finished_at=_now())
            )
            await session.commit()
        tenant = device_settings.tenant_id()
        for trigger, child in await self._rules(tenant):
            if trigger.kind == "person_stays":
                await self._recover_stay(trigger, child)
            elif trigger.kind == "device_offline":
                async with get_async_session_maker()() as session:
                    device = await session.get(Device, child)
                    node = await session.get(Device, device.parent_id)
                seen = _aware(node.last_seen_at)
                if seen is None:
                    continue
                away = (_now() - seen).total_seconds()
                # One that was already overdue before the restart has fired.
                if away < store.params_of(trigger)["minutes"] * 60 + STALE_SEC:
                    self._offline_timer(trigger, child, node.id, away)
        await self._sweep()

    async def _recover_stay(self, trigger: DeviceTrigger, child: str) -> None:
        async with get_async_session_maker()() as session:
            event = (
                await session.execute(
                    select(DeviceEvent)
                    .where(
                        DeviceEvent.device_id == child,
                        DeviceEvent.name.in_(
                            [catalogue.PERSON_ENTERED, catalogue.PERSON_LEFT]
                        ),
                        DeviceEvent.evaluated_at.is_not(None),
                    )
                    .order_by(DeviceEvent.id.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()
            device = await session.get(Device, child)
        if event is None or event.name != catalogue.PERSON_ENTERED:
            return
        if await self._count(
            DeviceTriggerRun.trigger_id == trigger.id,
            DeviceTriggerRun.event_row_id == event.id,
            DeviceTriggerRun.outcome != "filtered",
        ):
            return
        at = event_time(event.observed_at, event.received_at)
        minutes = store.params_of(trigger)["minutes"]
        left = minutes * 60 - (_now() - at).total_seconds()
        if left < -STALE_SEC:
            return
        occ = Occurrence(
            event.name,
            at,
            child,
            device.parent_id,
            json.loads(event.data_json or "{}"),
            event.id,
        )
        # Overdue: leave the node the time to reconnect.
        self._wait((trigger.id, child), max(left, SWEEP_SEC), occ, online=True)


engine = Engine()
