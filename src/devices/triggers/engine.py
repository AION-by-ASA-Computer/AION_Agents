"""Decides which device events start a turn.

One queue and one worker in process (the API runs with one worker). Every
event that reaches an enabled trigger leaves a row in
``device_trigger_runs``, also when nothing runs, so "why did it not start?"
has an answer. Order: event age, parameters, hours, interval, quota, then (in
``runner``) access, picture check and turn.

A person in view or a movement lasts, so the engine remembers what is going on
at each device. An event inside the interval is looked at when the interval
ends, if it still goes on; a rule that keeps looking asks its question again
and again until the answer is yes, and runs again after every interval.
See ``docs/devices/triggers.md``.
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
TENANT_RUNS_PER_HOUR = 300
QUOTA_HOURS_TO_PAUSE = 3
QUEUE_SIZE = 500
SWEEP_SEC = 30
# A node away shorter than this did not "come back".
ONLINE_AFTER_SEC = 30
MAX_PARALLEL_TURNS = 4
# A signal nobody renewed for this long is not trusted any more.
SIGNAL_SEC = 3600
# The same when the device never says that the person left.
SIGNAL_NO_END_SEC = 30
# The picture of an event may be used for a look this long after it.
OWN_PICTURE_SEC = 5
# Seconds to the next look: soon after an unclear picture, then slower and slower.
LOOK_UNSURE_SEC = 1
LOOK_STEPS = ((60, 3), (300, 10), (float("inf"), 30))
LOOK_FAILED_SEC = 30
# Rows of these outcomes in a row become one, with a count.
_COLLAPSED = ("cooldown", "merged", "filtered")
# Outcomes that reached the agent: they start the interval and use the quota.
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
    merged: int = 0
    kind: str = ""
    # What must still go on for this to be looked at later; None = a moment.
    signal: Optional[str] = None


@dataclass
class Signal:
    """Something going on at a device: a person in view, a movement."""

    since: datetime
    renewed: float


@dataclass
class Looks:
    """The looks of one rule at one scene, all in the same row."""

    row_id: int
    since: float = field(default_factory=time.monotonic)
    count: int = 0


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
        # (trigger id, child id, kind) -> waiting ``person_stays`` / ``device_offline``.
        self._timers: Dict[Tuple[str, str, str], asyncio.Task] = {}
        # trigger id -> the next look or run already decided.
        self._pending: Dict[str, asyncio.Task] = {}
        self._looks: Dict[str, Looks] = {}
        # child id -> signal -> since when.
        self._signals: Dict[str, Dict[str, Signal]] = {}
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
        tasks = [
            t
            for t in (
                self._worker,
                *self._timers.values(),
                *self._pending.values(),
                *self._runs,
            )
            if t
        ]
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
        self._drop_pending(trigger_id)
        self._looks.pop(trigger_id, None)
        if trigger_id in self._busy:
            self._busy[trigger_id] = None

    def _cancel_timers(self, matches: Any) -> None:
        for key in [k for k in self._timers if matches(k)]:
            self._timers.pop(key).cancel()

    def _drop_pending(self, trigger_id: str) -> None:
        task = self._pending.pop(trigger_id, None)
        # A look that fires removes itself first, so it never cancels itself.
        if task:
            task.cancel()

    # -- what is going on --------------------------------------------------------

    def _note_signal(self, child_id: str, name: str, data: Dict[str, Any], at) -> None:
        change = catalogue.signal_change(name, data)
        if change is None:
            return
        signal, on = change
        held = self._signals.setdefault(child_id, {})
        if not on:
            held.pop(signal, None)
        elif signal in held:
            held[signal].renewed = time.monotonic()
        else:
            held[signal] = Signal(at, time.monotonic())

    async def _going_on(self, trigger: DeviceTrigger, child_id: str) -> Optional[str]:
        """The first thing this rule listens to that is still going on."""
        held = self._signals.get(child_id) or {}
        wanted = {catalogue.signal_of(k, p) for k, p in store.events_of(trigger)}
        for signal, state in held.items():
            if signal not in wanted:
                continue
            limit = SIGNAL_SEC
            if signal == catalogue.PERSON:
                async with get_async_session_maker()() as session:
                    child = await session.get(Device, child_id)
                events = registry.granted_of(child)["events"] if child else []
                if catalogue.PERSON_LEFT not in events:
                    limit = SIGNAL_NO_END_SEC
            if time.monotonic() - state.renewed <= limit:
                return signal
        return None

    def present_since(self, child_id: Optional[str]) -> Optional[datetime]:
        """Since when somebody has been in view without a break, if known."""
        state = (self._signals.get(child_id or "") or {}).get(catalogue.PERSON)
        return state.since if state else None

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
            events = [
                e for e in store.events_of(trigger) if not e[0].startswith("device_")
            ]
            if not events:
                continue
            need = wanted.setdefault(port.child.id, StreamNeeds())
            # A picture only when someone will look at it and no question has
            # to be asked on the device for it.
            pictures = (
                port.effective_consent()["policy"] == v.CONSENT_STATION
                and "camera.snapshot" in registry.effective_capabilities(port.child)
            )
            for kind, params in events:
                if kind == "object_detected":
                    need.labels.update(params.get("labels") or [])
                    need.models.add(params.get("model"))
                if pictures and (kind == "described" or trigger.check_text):
                    need.pictures.update(catalogue.events_of(kind, params))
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
        # Also without a rule: one made now must know that somebody is there.
        if (now - occ.at).total_seconds() <= STALE_SEC:
            self._note_signal(child.id, occ.name, data, occ.at)
        for trigger, bound in await self._rules(event.tenant_id):
            if bound != child.id:
                continue
            if _aware(trigger.created_at) > _aware(event.received_at):
                continue
            await self._offer(trigger, occ)

    async def _offer(self, trigger: DeviceTrigger, occ: Occurrence) -> None:
        """Start the rule if any of its events is this one, or say why not."""
        listening = [
            (kind, params)
            for kind, params in store.events_of(trigger)
            if not kind.startswith("device_")
            and occ.name in catalogue.events_of(kind, params)
        ]
        if not listening:
            return
        if (_now() - occ.at).total_seconds() > STALE_SEC:
            await self._note(trigger, occ, "stale", "old_event")
            return
        acted = self._acted.get((trigger.id, occ.node_id))
        # Only what it could hear of itself: a person who arrives while the
        # agent speaks is news.
        if (
            occ.name.startswith("audio.")
            and acted is not None
            and time.monotonic() - acted < OWN_ACTION_SEC
        ):
            await self._note(trigger, occ, "filtered", "own_action")
            return
        found = None
        reason: Optional[str] = "params"
        for kind, params in listening:
            if kind == "person_stays":
                reason = self._stay(trigger, params, occ)
            elif found is None and catalogue.matches(kind, params, occ.name, occ.data):
                found = replace(
                    occ, kind=kind, signal=catalogue.signal_of(kind, params)
                )
        if found:
            await self.fire(trigger, found)
            return
        change = catalogue.signal_change(occ.name, occ.data)
        if reason == "params" and change and not change[1]:
            return  # the expected end of what started the rule, not news
        await self._note(trigger, occ, "filtered", reason)

    def _stay(
        self, trigger: DeviceTrigger, params: Dict[str, Any], occ: Occurrence
    ) -> str:
        """Start or stop the wait of ``person_stays``; what to write about it."""
        key = (trigger.id, occ.child_id, "person_stays")
        if occ.name == catalogue.PERSON_LEFT:
            waiting = self._timers.pop(key, None)
            if waiting:
                waiting.cancel()
            return "person_left"
        if key in self._timers:
            return "already_waiting"
        occ = replace(occ, kind="person_stays")
        self._wait(key, params["minutes"] * 60, occ, online=True)
        return "waiting"

    # -- timers ------------------------------------------------------------

    def _wait(
        self,
        key: Tuple[str, str, str],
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

    async def _children(self, node_id: str) -> set:
        async with get_async_session_maker()() as session:
            rows = await session.execute(
                select(Device.id).where(Device.parent_id == node_id)
            )
            return set(rows.scalars())

    async def _of_node(self, node_id: str, kind: str) -> List[Tuple[Any, str]]:
        async with get_async_session_maker()() as session:
            node = await session.get(Device, node_id)
        if node is None:
            return []
        children = await self._children(node_id)
        return [
            (t, c)
            for t, c in await self._rules(node.tenant_id)
            if c in children and store.params_of(t, kind) is not None
        ]

    async def _offline(self, node_id: str) -> None:
        if gateway.is_online(node_id):
            return  # replaced by a newer connection
        self._left[node_id] = time.monotonic()
        # Nobody can tell any more whether the person is still there.
        for child in await self._children(node_id):
            self._signals.pop(child, None)
        for trigger, child in await self._of_node(node_id, "person_stays"):
            waiting = self._timers.pop((trigger.id, child, "person_stays"), None)
            if waiting:
                waiting.cancel()
        for trigger, child in await self._of_node(node_id, "device_offline"):
            self._offline_timer(trigger, child, node_id, 0)

    def _offline_timer(
        self, trigger: DeviceTrigger, child: str, node_id: str, already: float
    ) -> None:
        key = (trigger.id, child, "device_offline")
        if key in self._timers:
            return
        minutes = store.params_of(trigger, "device_offline")["minutes"]
        occ = Occurrence(
            "device.offline",
            _now(),
            child,
            node_id,
            {"minutes": minutes},
            kind="device_offline",
        )
        self._wait(key, max(0, minutes * 60 - already), occ, online=False)

    async def _online(self, node_id: str) -> None:
        left = self._left.pop(node_id, None)
        for trigger, child in await self._of_node(node_id, "device_offline"):
            waiting = self._timers.pop((trigger.id, child, "device_offline"), None)
            if waiting:
                waiting.cancel()
        # Only a node seen leaving: a restart of the server is not news.
        if left is None or time.monotonic() - left < ONLINE_AFTER_SEC:
            return
        for trigger, child in await self._of_node(node_id, "device_online"):
            await self.fire(
                trigger,
                Occurrence(
                    "device.online", _now(), child, node_id, kind="device_online"
                ),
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
        if outcome in _COLLAPSED and not occ.test:
            again = await self._collapse(trigger.id, occ, outcome, reason, now)
            if again:
                return again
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

    async def _collapse(
        self,
        trigger_id: str,
        occ: Occurrence,
        outcome: str,
        reason: Optional[str],
        now: datetime,
    ) -> Optional[DeviceTriggerRun]:
        """Count this in the newest row when it says the same thing."""
        async with get_async_session_maker()() as session:
            row = (
                await session.execute(
                    select(DeviceTriggerRun)
                    .where(DeviceTriggerRun.trigger_id == trigger_id)
                    .order_by(DeviceTriggerRun.id.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()
            if row is None or (row.outcome, row.reason) != (outcome, reason):
                return None
            row.merged_count += 1
            row.event_row_id = occ.event_row_id
            row.started_at = row.finished_at = now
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

    async def _interval_left(self, trigger: DeviceTrigger) -> float:
        """Seconds until the agent may be started again."""
        async with get_async_session_maker()() as session:
            last = await session.scalar(
                select(func.max(DeviceTriggerRun.started_at)).where(
                    DeviceTriggerRun.trigger_id == trigger.id,
                    DeviceTriggerRun.outcome.in_(_TURNS),
                    DeviceTriggerRun.is_test.is_(False),
                )
            )
        if last is None:
            return 0
        return trigger.cooldown_sec - (_now() - _aware(last)).total_seconds()

    async def fire(
        self, trigger: DeviceTrigger, occ: Occurrence, *, again: bool = False
    ) -> Optional[DeviceTriggerRun]:
        """Apply hours, interval and quota, then run or wait. Returns the row.

        ``again`` is a look or a run the engine decided itself, not an event:
        it only leaves a row when something comes of it.
        """
        async with self._lock:
            if trigger.id in self._busy:
                if occ.test:
                    raise DeviceError("trigger_busy", 409)
                waiting = self._busy[trigger.id]
                self._busy[trigger.id] = (occ, (waiting[1] if waiting else 0) + 1)
                return None if again else await self._note(trigger, occ, "merged")
            if not occ.test:
                if not schedule.active(store.schedule_of(trigger), _now()):
                    self._looks.pop(trigger.id, None)
                    if again:
                        return None
                    return await self._note(trigger, occ, "out_of_hours")
                left = await self._interval_left(trigger)
                if left > 0:
                    # Not lost when it lasts: looked at when the interval ends.
                    if occ.signal or again:
                        self._later(trigger.id, occ, left)
                    if again:
                        return None
                    return await self._note(trigger, occ, "cooldown")
            over = await self._over_quota(trigger)
            if over:
                return await self._refuse_quota(trigger, occ, over, again)
            looks = None if occ.test else self._looks.get(trigger.id)
            # A new event is looked at now, not when the next look was due.
            self._drop_pending(trigger.id)
            if looks:
                looks.count += 1
                row = None
                run_id = looks.row_id
            else:
                row = await self._note(
                    trigger, occ, "running", "test" if occ.test else None
                )
                run_id = row.id
            self._busy[trigger.id] = None
            task = asyncio.create_task(self._run(trigger.id, run_id, occ, looks))
            self._runs.add(task)
            task.add_done_callback(self._runs.discard)
            return row

    async def _refuse_quota(
        self, trigger: DeviceTrigger, occ: Occurrence, over: str, again: bool
    ) -> Optional[DeviceTriggerRun]:
        self._looks.pop(trigger.id, None)
        if again:
            # Somebody who simply stays is not a rule gone wrong: said once an
            # hour, and it does not count towards the pause.
            said = await self._count(
                DeviceTriggerRun.trigger_id == trigger.id,
                DeviceTriggerRun.outcome == "quota",
                DeviceTriggerRun.started_at >= _now() - timedelta(hours=1),
            )
            self._later(trigger.id, occ, max(trigger.cooldown_sec, LOOK_FAILED_SEC))
            if said:
                return None
            return await self._note(trigger, occ, "quota", "still_there")
        row = await self._note(trigger, occ, "quota", over)
        if over == "quota" and await self._keeps_hitting_quota(trigger.id):
            await store.pause(trigger.id, "quota", actor="system")
        return row

    # -- looking again -----------------------------------------------------------

    def _later(self, trigger_id: str, occ: Occurrence, seconds: float) -> None:
        """Consider ``occ`` again after ``seconds``, if there is still a reason."""

        async def later() -> None:
            await asyncio.sleep(max(0, seconds))
            self._pending.pop(trigger_id, None)
            async with get_async_session_maker()() as session:
                trigger = await session.get(DeviceTrigger, trigger_id)
            if trigger is None or not trigger.enabled:
                self._looks.pop(trigger_id, None)
                return
            age = (_now() - occ.at).total_seconds()
            now = occ
            if occ.signal:
                signal = await self._going_on(trigger, occ.child_id)
                if signal is None:
                    self._looks.pop(trigger_id, None)
                    return
                if age > OWN_PICTURE_SEC:
                    # What the event said and showed is old: look now.
                    now = replace(
                        occ, at=_now(), data={}, event_row_id=None, signal=signal
                    )
            elif age > FOLLOW_UP_MAX_SEC:
                await self._note(trigger, occ, "stale", "old_event")
                return
            await self.fire(trigger, now, again=True)

        self._drop_pending(trigger_id)
        task = asyncio.create_task(later())
        self._pending[trigger_id] = task

    def _next_look(self, trigger_id: str, result: runner.Result) -> float:
        """How long to wait before asking the same question again."""
        if result.outcome == "check_failed" and result.reason != "unsure":
            return LOOK_FAILED_SEC
        elapsed = time.monotonic() - self._looks[trigger_id].since
        slow = next(gap for limit, gap in LOOK_STEPS if elapsed < limit)
        if result.reason == "unsure" and elapsed < LOOK_STEPS[0][0]:
            return LOOK_UNSURE_SEC
        return slow

    async def _after(
        self,
        trigger_id: str,
        run_id: int,
        occ: Occurrence,
        result: runner.Result,
        waiting: Optional[Tuple[Occurrence, int]],
    ) -> None:
        """What follows a look or a run: another look, another run or nothing."""
        async with get_async_session_maker()() as session:
            trigger = await session.get(DeviceTrigger, trigger_id)
        looked = result.outcome in ("check_no", "check_failed")
        if not looked or trigger is None or not trigger.enabled:
            self._looks.pop(trigger_id, None)
        if trigger is None or not trigger.enabled or result.outcome == "denied":
            return
        if waiting:
            occ = replace(waiting[0], merged=waiting[1])
        elif occ.test or not (trigger.keep_looking and occ.signal):
            self._looks.pop(trigger_id, None)
            return
        if not looked:
            self._later(trigger_id, occ, await self._interval_left(trigger))
        elif trigger.keep_looking and occ.signal:
            self._looks.setdefault(trigger_id, Looks(run_id))
            self._later(trigger_id, occ, self._next_look(trigger_id, result))
        else:
            self._later(trigger_id, occ, 0)

    async def _finish(self, run_id: int, result: runner.Result, looks: int) -> None:
        async with get_async_session_maker()() as session:
            row = await session.get(DeviceTriggerRun, run_id)
            if row is None:  # the trigger was deleted meanwhile
                return
            row.outcome = result.outcome
            row.reason = result.reason or ("test" if row.is_test else None)
            row.check_answer = result.check_answer
            row.media_id = result.media_id
            row.conversation_id = result.conversation_id
            row.error = (result.error or "")[:500] or None
            row.look_count = looks
            row.finished_at = _now()
            await session.commit()

    async def _started(self, run_id: int) -> None:
        """The question got its yes: the row of the looks becomes a run."""
        async with get_async_session_maker()() as session:
            await session.execute(
                update(DeviceTriggerRun)
                .where(DeviceTriggerRun.id == run_id)
                .values(
                    outcome="running",
                    reason=None,
                    started_at=_now(),
                    finished_at=None,
                )
            )
            await session.commit()

    async def _run(
        self,
        trigger_id: str,
        run_id: int,
        occ: Occurrence,
        looks: Optional[Looks] = None,
    ) -> None:
        result = runner.Result("failed", "interrupted")
        try:
            async with self._slots:
                async with get_async_session_maker()() as session:
                    trigger = await session.get(DeviceTrigger, trigger_id)
                if trigger is None or not (trigger.enabled or occ.test):
                    result = runner.Result("filtered", "disabled")
                else:

                    async def started() -> None:
                        if looks:
                            await self._started(run_id)

                    result = await runner.execute(self, trigger, occ, started)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - the row must tell
            logger.warning("trigger %s failed", trigger_id, exc_info=True)
            result = runner.Result("failed", "internal_error", error=type(exc).__name__)
        finally:
            waiting = self._busy.pop(trigger_id, None)
            await asyncio.shield(
                self._finish(run_id, result, looks.count if looks else 0)
            )
        await self._after(trigger_id, run_id, occ, result, waiting)

    async def test(self, trigger: DeviceTrigger) -> DeviceTriggerRun:
        """Run now with a sample event; hours and cooldown do not apply."""
        if not self.running:
            raise DeviceError("triggers_not_running", 503)
        bound = dict((t.id, c) for t, c in await self._rules(trigger.tenant_id))
        async with get_async_session_maker()() as session:
            child = bound.get(trigger.id) or ""
            device = await session.get(Device, child) if child else None
        kind, params = store.events_of(trigger)[0]
        names = () if kind.startswith("device_") else catalogue.events_of(kind, params)
        occ = Occurrence(
            names[0] if names else "device." + kind.split("_")[1],
            _now(),
            device.id if device else None,
            device.parent_id if device else None,
            {"sample": True},
            test=True,
            kind=kind,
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
            if store.params_of(trigger, "person_stays"):
                await self._recover_stay(trigger, child)
            offline = store.params_of(trigger, "device_offline")
            if offline:
                async with get_async_session_maker()() as session:
                    device = await session.get(Device, child)
                    node = await session.get(Device, device.parent_id)
                seen = _aware(node.last_seen_at)
                if seen is None:
                    continue
                away = (_now() - seen).total_seconds()
                # One that was already overdue before the restart has fired.
                if away < offline["minutes"] * 60 + STALE_SEC:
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
        minutes = store.params_of(trigger, "person_stays")["minutes"]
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
            kind="person_stays",
        )
        # Overdue: leave the node the time to reconnect.
        key = (trigger.id, child, "person_stays")
        self._wait(key, max(left, SWEEP_SEC), occ, online=True)


engine = Engine()
