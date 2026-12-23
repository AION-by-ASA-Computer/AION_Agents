"""The trigger rules: what a person may create, change and read.

Every write goes through here, for the API of the owner
(``src/api/v1/me_device_triggers.py``) and of admins. Rights are those of the
owner: the features ``devices`` and ``schedules``, the agent and a port they
may use. The engine checks them again on every run.
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import delete, func, select

from src.access.policy import (
    FEATURE_DEVICES,
    FEATURE_SCHEDULES,
    can_use_feature,
    can_use_profile,
)
from src.access.principal import Principal, load_principal
from src.data.audit import record_admin_action
from src.data.engine import get_async_session_maker
from src.data.models import (
    DeviceTrigger,
    DeviceTriggerRun,
    User,
)
from src.devices import bindings, ports, readiness, registry, relay, service
from src.devices.errors import DeviceError
from src.devices.gateway import gateway
from src.devices.protocol import vocabulary as v
from src.devices.protocol.manifest import clean_text
from src.devices.triggers import catalogue, schedule
from src.devices.triggers.catalogue import Availability

MAX_PER_USER = 50
MAX_INSTRUCTIONS = 4000
MAX_CHECK = 300
SESSION_MODES = ("daily", "new", "fixed")
# Changing one of these means checking the port again.
_TARGET = ("agent_slug", "port", "events", "check_text", "keep_looking")
MAX_EVENTS = 6
REASONING = ("off", "low", "medium", "high")
# Rows that say why nothing happened; the card shows the last real one.
PASSIVE = ("filtered", "out_of_hours", "cooldown", "quota", "merged", "stale")


def _json(raw: Optional[str]) -> Any:
    try:
        return json.loads(raw) if raw else None
    except ValueError:
        return None


def iso(value: Optional[datetime]) -> Optional[str]:
    if value is None:
        return None
    return (value if value.tzinfo else value.replace(tzinfo=timezone.utc)).isoformat()


def events_of(row: DeviceTrigger) -> List[Tuple[str, Dict[str, Any]]]:
    """``(kind, params)`` of every event that starts the rule."""
    return [(e["kind"], e.get("params") or {}) for e in _json(row.events_json) or []]


def kinds_of(row: DeviceTrigger) -> List[str]:
    return [kind for kind, _ in events_of(row)]


def params_of(row: DeviceTrigger, kind: str) -> Optional[Dict[str, Any]]:
    """Parameters of one kind of the rule, None when it does not have it."""
    return next((p for k, p in events_of(row) if k == kind), None)


def schedule_of(row: DeviceTrigger) -> Optional[Dict[str, Any]]:
    return _json(row.schedule_json)


def deliver_of(row: DeviceTrigger) -> Dict[str, bool]:
    data = _json(row.deliver_json) or {}
    # The chat always receives the run.
    return {
        "chat": True,
        "telegram": bool(data.get("telegram")),
        "email": bool(data.get("email")),
    }


# -- rights ------------------------------------------------------------------


async def principal_of(user_id: str, tenant: str) -> Principal:
    """The owner as of now; ``DeviceError`` when they may not run triggers."""
    principal = await load_principal(user_id, tenant)
    async with get_async_session_maker()() as session:
        user = await session.get(User, user_id)
    if user is None or not principal.exists or user.disabled_at is not None:
        raise DeviceError("user_not_active", 403)
    for feature in (FEATURE_DEVICES, FEATURE_SCHEDULES):
        if not can_use_feature(principal, feature):
            raise DeviceError("feature_not_allowed", 403)
    return principal


def agent_profile_of(principal: Principal, slug: str) -> Any:
    """The agent, if it exists and the person may use it."""
    from src.agent_profile import ProfileNotFoundError, profile_manager

    try:
        profile = profile_manager.resolve_profile(slug)
    except ProfileNotFoundError:
        raise DeviceError("agent_not_allowed", 404)
    if not can_use_profile(principal, profile.slug):
        raise DeviceError("agent_not_allowed", 404)
    return profile


# -- what a port can do ------------------------------------------------------


async def _check_state(tenant: str, profile: Any, port: bindings.Port) -> Availability:
    """Whether a picture can be taken from ``port`` with nobody there, and read."""
    declared = registry.declared_capabilities(port.child)
    if "camera.snapshot" not in declared:
        return Availability(catalogue.NOT_SUPPORTED, "no_snapshot")
    if "camera.snapshot" not in registry.effective_capabilities(port.child):
        return Availability(
            catalogue.NEEDS_APPROVAL, "snapshot_not_granted", "approve_capability"
        )
    if port.effective_consent()["policy"] != v.CONSENT_STATION:
        return Availability(
            catalogue.NEEDS_STATION, "device_asks_before_photos", "allow_station"
        )
    # A model that was never tested is not refused: the run reports a failure.
    model = await readiness._vision_check(tenant, profile)
    if model["status"] == readiness.MISSING:
        return Availability(
            catalogue.NEEDS_VISION_MODEL, "no_vision_model", "choose_vision_model"
        )
    return Availability()


async def port_state(
    tenant: str, principal: Principal, profile: Any, name: str
) -> tuple[Any, Optional[bindings.Port], Availability]:
    """``(definition, connected port or None, state of the picture check)``."""
    definition = await ports.get_definition(tenant, profile.slug, name)
    if definition is None:
        raise DeviceError("port_not_found", 404)
    usable = await bindings.usable_ports(tenant, profile.slug, principal)
    port = next((p for p in usable if p.name == definition.name), None)
    if definition.kind != "camera":
        check = Availability(catalogue.NOT_SUPPORTED, "not_a_camera")
    elif port is None:
        check = Availability(
            catalogue.NOT_SUPPORTED, "device_not_connected", "connect_device"
        )
    else:
        check = await _check_state(tenant, profile, port)
    return definition, port, check


async def _node_gap(
    tenant: str, port: Optional[bindings.Port]
) -> Optional[Availability]:
    """What stands between a phone and the models of a node, None when nothing."""
    if port is None or port.node.device_class != "phone":
        return None
    if port.node.via_node_id:
        # Until it was once in station mode nobody knows what the node sees there.
        seen = relay.MODEL_EVENTS.intersection(
            registry.known_events(registry.manifest_of(port.child))
        )
        return (
            None
            if seen
            else Availability(
                catalogue.NEEDS_STATION, "phone_not_in_station", "open_station"
            )
        )
    if await relay.phone_node(tenant) is None:
        return Availability(
            catalogue.NEEDS_NODE, "no_node_configured", "set_phone_node"
        )
    return Availability(
        catalogue.NEEDS_NODE, "phone_not_through_node", "reopen_phone_page"
    )


def _availability(
    kind: str,
    params: Dict[str, Any],
    port: Optional[bindings.Port],
    check: Availability,
    no_node: Optional[Availability] = None,
    keep_looking: bool = False,
) -> Availability:
    return catalogue.availability(
        kind,
        params,
        manifest=registry.manifest_of(port.child) if port else None,
        granted=registry.granted_of(port.child)["events"] if port else [],
        personal=bool(port) and port.binding.scope != ports.COMPANY_SCOPE,
        check=check,
        no_node=no_node,
        keep_looking=keep_looking,
    )


async def agent_ports(tenant: str, user_id: str) -> List[Dict[str, Any]]:
    """Agents the person may use, with the ports an event can come from.

    Own ports are listed even with nothing connected (the person can fix that);
    company ports only once they reach a device this person may use. The list of
    ``/v1/me/devices/agents`` has own ports only, so it would hide IP cameras.
    """
    from src.agent_profile import profile_manager

    principal = await principal_of(user_id, tenant)
    watchable = {k for kind in catalogue.KINDS.values() for k in kind.port_kinds}
    # Speakers and displays report nothing but going offline.
    watchable -= {"speaker", "display"}
    by_agent: Dict[str, List[Any]] = {}
    for definition in await ports.list_definitions(tenant):
        if definition.kind in watchable:
            by_agent.setdefault(definition.profile_slug, []).append(definition)
    items = []
    for slug, defined in sorted(by_agent.items()):
        profile = profile_manager.get_profile(slug)
        if profile is None or not can_use_profile(principal, slug):
            continue
        usable = {
            p.name: p for p in await bindings.usable_ports(tenant, slug, principal)
        }
        views = [
            {
                "name": d.name,
                "kind": d.kind,
                "provided_by": d.provided_by,
                "connected": {
                    "device_name": usable[d.name].child.name,
                    "online": gateway.is_online(usable[d.name].node.id),
                }
                if d.name in usable
                else None,
            }
            for d in defined
            if d.name in usable or d.provided_by == ports.BY_USER
        ]
        if views:
            items.append({"slug": slug, "name": profile.name, "ports": views})
    return items


async def catalogue_view(
    tenant: str, user_id: str, agent: Optional[str], port_name: Optional[str]
) -> Dict[str, Any]:
    """Every kind; with an agent and a port, what that port can do now."""
    principal = await principal_of(user_id, tenant)
    definition = port = None
    check = None
    if agent and port_name:
        profile = agent_profile_of(principal, agent)
        definition, port, check = await port_state(
            tenant, principal, profile, port_name
        )
    no_node = await _node_gap(tenant, port)
    items = []
    for kind in catalogue.KINDS.values():
        if definition is not None and definition.kind not in kind.port_kinds:
            continue
        item: Dict[str, Any] = {
            "id": kind.id,
            "port_kinds": list(kind.port_kinds),
            "params_schema": kind.schema(),
            "needs_picture": kind.id == "described",
            "availability": None,
            "reason": None,
            "action": None,
            "events_to_grant": [],
        }
        if definition is not None:
            item.update(_availability(kind.id, {}, port, check, no_node).view())
            item["resting"] = catalogue.is_resting(
                kind.id, registry.manifest_of(port.child) if port else None
            )
            if kind.detects:
                item["labels"] = catalogue.labels_offered(
                    kind.id, registry.manifest_of(port.child) if port else None
                )
        items.append(item)
    out: Dict[str, Any] = {"items": items}
    if definition is not None:
        out.update(
            agent=agent,
            port=definition.name,
            port_kind=definition.kind,
            device=_device_view(port),
            check=check.view(),
        )
    return out


def _device_view(port: Optional[bindings.Port]) -> Optional[Dict[str, Any]]:
    if port is None:
        return None
    return {
        "name": port.child.name,
        "online": gateway.is_online(port.node.id) and port.child.state != "offline",
    }


def _known_labels(
    kind: str, params: Dict[str, Any], port: Optional[bindings.Port]
) -> None:
    """Refuse objects or postures the connected device's models do not have."""
    if port is None or not catalogue.get(kind).detects:
        return
    offered = catalogue.labels_offered(kind, registry.manifest_of(port.child))
    wanted = params.get("labels") or params.get("states") or []
    unknown = [x for x in wanted if offered and x not in offered]
    if unknown:
        raise DeviceError(
            "label_not_available",
            409,
            "The device cannot recognise that",
            detail={"labels": unknown},
        )


def _unavailable(state: Availability, kind: Optional[str]) -> DeviceError:
    return DeviceError(
        "trigger_unavailable",
        409,
        "This port cannot do that now",
        detail={**state.view(), "kind": kind},
    )


async def _require_usable(
    tenant: str,
    principal: Principal,
    row: DeviceTrigger,
    *,
    grant_events: bool,
    actor: str,
) -> None:
    """The port can do what ``row`` asks; grants the events on an own device
    when the person said so."""
    profile = agent_profile_of(principal, row.agent_slug)
    definition, port, check = await port_state(tenant, principal, profile, row.port)
    row.agent_slug, row.port = profile.slug, definition.name
    no_node = await _node_gap(tenant, port)
    to_grant: Dict[str, None] = {}
    for kind, params in events_of(row):
        if definition.kind not in catalogue.get(kind).port_kinds:
            raise DeviceError("wrong_port_kind", 422, detail={"kind": kind})
        state = _availability(kind, params, port, check, no_node, row.keep_looking)
        _known_labels(kind, params, port)
        if state.action == "grant_on_create":
            to_grant.update(dict.fromkeys(state.events_to_grant))
        elif state.availability != catalogue.READY:
            raise _unavailable(state, kind)
    # A picture check must work too, whatever the kinds; checked before any grant.
    needs_picture = "described" in kinds_of(row) or bool(row.check_text)
    if needs_picture and check.availability != catalogue.READY:
        raise _unavailable(check, None)
    if not to_grant:
        return
    if not grant_events:
        raise DeviceError(
            "event_grant_required",
            409,
            "The device must be allowed to report this",
            detail={"events": list(to_grant)},
        )
    granted = registry.granted_of(port.child)
    await service.approve_child(
        port.node,
        port.child.id,
        actor=actor,
        capabilities=granted["capabilities"],
        events=sorted(set(granted["events"]) | set(to_grant)),
    )


# -- writing -----------------------------------------------------------------


def _clean_events(raw: Any) -> List[Dict[str, Any]]:
    """The events of a rule: valid, each kind once, ``described`` alone."""
    if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_EVENTS:
        raise DeviceError("invalid_events", 422, f"1 to {MAX_EVENTS} events")
    out = []
    for item in raw:
        if not isinstance(item, dict) or set(item) - {"kind", "params"}:
            raise DeviceError("invalid_events", 422)
        kind = catalogue.get(item.get("kind")).id
        out.append(
            {"kind": kind, "params": catalogue.clean_params(kind, item.get("params"))}
        )
    kinds = [e["kind"] for e in out]
    if len(set(kinds)) != len(kinds) or ("described" in kinds and len(kinds) > 1):
        raise DeviceError("invalid_events", 422, "Each kind once, described alone")
    return out


def _takes_check(kind: str) -> bool:
    """Whether a question about the picture makes sense for this event."""
    return (
        kind != "described"
        and "camera" in catalogue.get(kind).port_kinds
        and not kind.startswith("device_")
    )


def new_values() -> Dict[str, Any]:
    """Columns of a rule nobody has filled in yet."""
    now = datetime.now(timezone.utc)
    return {
        "enabled": True,
        "name": "",
        "agent_slug": "",
        "port": "",
        "events_json": "[]",
        "deliver_json": "{}",
        "instructions": "",
        "may_speak": False,
        "keep_looking": False,
        "session_mode": "daily",
        "cooldown_sec": 60,
        "max_runs_per_hour": 30,
        "created_at": now,
        "updated_at": now,
    }


# What a person fills in, as the API takes and returns it.
DRAFT_FIELDS = (
    "name",
    "agent_slug",
    "port",
    "events",
    "check_text",
    "keep_looking",
    "instructions",
    "may_speak",
    "reasoning",
    "schedule",
    "deliver",
    "session_mode",
    "cooldown_sec",
    "max_runs_per_hour",
)


def input_view(row: DeviceTrigger) -> Dict[str, Any]:
    """``DRAFT_FIELDS`` of a rule, saved or not."""
    return {
        "name": row.name,
        "agent_slug": row.agent_slug,
        "port": row.port,
        "events": [{"kind": k, "params": p} for k, p in events_of(row)],
        "check_text": row.check_text,
        "keep_looking": row.keep_looking,
        "instructions": row.instructions,
        "may_speak": row.may_speak,
        "reasoning": row.reasoning,
        "schedule": schedule_of(row),
        "deliver": deliver_of(row),
        "session_mode": row.session_mode,
        "cooldown_sec": row.cooldown_sec,
        "max_runs_per_hour": row.max_runs_per_hour,
    }


def apply(row: DeviceTrigger, data: Dict[str, Any]) -> None:
    """Validate ``data`` (only the members present) onto ``row``."""
    if "name" in data:
        row.name = clean_text(data["name"])[:120]
    for key in ("agent_slug", "port"):
        if key in data:
            setattr(row, key, str(data[key] or ""))
    if "events" in data:
        row.events_json = json.dumps(_clean_events(data["events"]))
    if "keep_looking" in data:
        row.keep_looking = bool(data["keep_looking"])
    if "reasoning" in data:
        level = str(data["reasoning"] or "").strip() or None
        if level and level not in REASONING:
            raise DeviceError("invalid_reasoning", 422)
        row.reasoning = level
    if "schedule" in data:
        cleaned = schedule.clean(data["schedule"])
        row.schedule_json = json.dumps(cleaned) if cleaned else None
    if "check_text" in data:
        row.check_text = clean_text(data["check_text"], MAX_CHECK + 1) or None
    if "instructions" in data:
        row.instructions = str(data["instructions"] or "").strip()
    if "deliver" in data:
        row.deliver_json = json.dumps(data["deliver"] or {})
    if "may_speak" in data:
        row.may_speak = bool(data["may_speak"])
    if "session_mode" in data:
        if data["session_mode"] not in SESSION_MODES:
            raise DeviceError("invalid_session_mode", 422)
        if data["session_mode"] != row.session_mode:
            row.session_id = row.session_day = None
        row.session_mode = data["session_mode"]
    for key, low, high in (
        ("cooldown_sec", 5, 86400),
        ("max_runs_per_hour", 1, 120),
    ):
        if key in data:
            value = data[key]
            if not isinstance(value, int) or not low <= value <= high:
                raise DeviceError(f"invalid_{key}", 422)
            setattr(row, key, value)
    if not row.name:
        raise DeviceError("invalid_name", 422)
    if not events_of(row):
        raise DeviceError("invalid_events", 422, f"1 to {MAX_EVENTS} events")
    if not row.instructions or len(row.instructions) > MAX_INSTRUCTIONS:
        raise DeviceError("invalid_instructions", 422)
    if row.check_text and (
        len(row.check_text) > MAX_CHECK
        or not all(_takes_check(kind) for kind in kinds_of(row))
    ):
        raise DeviceError("invalid_check_text", 422)


async def _audit(row: DeviceTrigger, actor: str, operation: str, **extra: Any) -> None:
    """Which rule exists, never what it says, sees or answers."""
    await record_admin_action(
        tenant_id=row.tenant_id,
        actor=actor,
        operation=operation,
        resource_type="device_trigger",
        resource_id=row.id,
        payload={
            "agent": row.agent_slug,
            "port": row.port,
            "kinds": kinds_of(row),
            **extra,
        },
    )


async def _changed(trigger_id: str) -> None:
    """Forget what the engine held for it and align the node subscriptions."""
    from src.devices.triggers.engine import engine

    engine.forget(trigger_id)
    await gateway.resubscribe()


async def get_own(tenant: str, user_id: str, trigger_id: str) -> DeviceTrigger:
    async with get_async_session_maker()() as session:
        row = await session.get(DeviceTrigger, trigger_id)
    if row is None or row.tenant_id != tenant or row.user_id != user_id:
        raise DeviceError("trigger_not_found", 404)
    return row


async def create(
    tenant: str,
    user_id: str,
    data: Dict[str, Any],
    *,
    grant_events: bool,
    actor: str,
) -> DeviceTrigger:
    principal = await principal_of(user_id, tenant)
    async with get_async_session_maker()() as session:
        count = await session.scalar(
            select(func.count())
            .select_from(DeviceTrigger)
            .where(DeviceTrigger.user_id == user_id)
        )
    if count >= MAX_PER_USER:
        raise DeviceError("too_many_triggers", 409)
    row = DeviceTrigger(**new_values())
    row.id = f"trg_{uuid.uuid4().hex}"
    row.tenant_id, row.user_id = tenant, user_id
    row.enabled = bool(data.get("enabled", True))
    apply(row, {k: value for k, value in data.items() if k != "enabled"})
    await _require_usable(
        tenant, principal, row, grant_events=grant_events, actor=actor
    )
    async with get_async_session_maker()() as session:
        session.add(row)
        await session.commit()
    await _audit(row, actor, "device.trigger.create")
    await _changed(row.id)
    return row


async def update(
    tenant: str,
    user_id: str,
    trigger_id: str,
    data: Dict[str, Any],
    *,
    grant_events: bool,
    actor: str,
) -> DeviceTrigger:
    principal = await principal_of(user_id, tenant)
    row = await get_own(tenant, user_id, trigger_id)
    apply(row, data)
    if any(key in data for key in _TARGET):
        await _require_usable(
            tenant, principal, row, grant_events=grant_events, actor=actor
        )
    row.updated_at = datetime.now(timezone.utc)
    async with get_async_session_maker()() as session:
        await session.merge(row)
        await session.commit()
    await _audit(row, actor, "device.trigger.update", changed=sorted(data))
    await _changed(row.id)
    return row


async def set_enabled(
    tenant: str, user_id: str, trigger_id: str, enabled: bool, *, actor: str
) -> DeviceTrigger:
    if enabled:
        await principal_of(user_id, tenant)
    row = await get_own(tenant, user_id, trigger_id)
    if enabled and row.pause_reason == "admin":
        raise DeviceError("paused_by_admin", 409)
    async with get_async_session_maker()() as session:
        current = await session.get(DeviceTrigger, row.id)
        current.enabled = enabled
        if enabled:
            current.pause_reason = None
        current.updated_at = datetime.now(timezone.utc)
        await session.commit()
    await _audit(current, actor, "device.trigger.update", enabled=enabled)
    await _changed(row.id)
    return current


async def pause(
    trigger_id: str, reason: str, *, actor: str, tenant: Optional[str] = None
) -> DeviceTrigger:
    """Stop a trigger and say why (``quota`` by the engine, ``admin``)."""
    async with get_async_session_maker()() as session:
        row = await session.get(DeviceTrigger, trigger_id)
        if row is None or (tenant and row.tenant_id != tenant):
            raise DeviceError("trigger_not_found", 404)
        row.enabled = False
        row.pause_reason = reason
        row.updated_at = datetime.now(timezone.utc)
        await session.commit()
    await _audit(row, actor, "device.trigger.pause", reason=reason)
    await _changed(row.id)
    return row


async def resume_admin(tenant: str, trigger_id: str, *, actor: str) -> DeviceTrigger:
    """Lift an admin pause; the trigger works again."""
    async with get_async_session_maker()() as session:
        row = await session.get(DeviceTrigger, trigger_id)
        if row is None or row.tenant_id != tenant:
            raise DeviceError("trigger_not_found", 404)
        if row.pause_reason == "admin":
            row.enabled, row.pause_reason = True, None
            await session.commit()
    await _audit(row, actor, "device.trigger.update", enabled=row.enabled)
    await _changed(row.id)
    return row


async def remove(tenant: str, user_id: str, trigger_id: str, *, actor: str) -> None:
    row = await get_own(tenant, user_id, trigger_id)
    async with get_async_session_maker()() as session:
        await session.execute(
            delete(DeviceTriggerRun).where(DeviceTriggerRun.trigger_id == row.id)
        )
        await session.execute(delete(DeviceTrigger).where(DeviceTrigger.id == row.id))
        await session.commit()
    await _audit(row, actor, "device.trigger.delete")
    await _changed(row.id)


# -- reading -----------------------------------------------------------------


def run_view(row: DeviceTriggerRun) -> Dict[str, Any]:
    return {
        "id": row.id,
        "trigger_id": row.trigger_id,
        "outcome": row.outcome,
        "reason": row.reason,
        "test": row.is_test,
        "merged_count": row.merged_count,
        "look_count": row.look_count,
        "check_answer": _json(row.check_answer),
        "media_id": row.media_id,
        "conversation_id": row.conversation_id,
        "error": row.error,
        "started_at": iso(row.started_at),
        "finished_at": iso(row.finished_at),
    }


async def runs(
    trigger_id: str, limit: int = 50, *, real: bool = False
) -> List[Dict[str, Any]]:
    """Newest first; ``real`` leaves out the rows where nothing was done."""
    async with get_async_session_maker()() as session:
        rows = (
            await session.execute(
                select(DeviceTriggerRun)
                .where(
                    DeviceTriggerRun.trigger_id == trigger_id,
                    *([DeviceTriggerRun.outcome.not_in(PASSIVE)] if real else []),
                )
                .order_by(DeviceTriggerRun.id.desc())
                .limit(max(1, min(limit, 200)))
            )
        ).scalars()
        return [run_view(r) for r in rows]


async def _bound_device(row: DeviceTrigger) -> Optional[Dict[str, Any]]:
    bound = await bindings.list_ports(
        row.tenant_id,
        profile_slug=row.agent_slug,
        scopes=[ports.COMPANY_SCOPE, row.user_id],
    )
    return _device_view(next((p for p in bound if p.name == row.port), None))


async def view(row: DeviceTrigger) -> Dict[str, Any]:
    last = await runs(row.id, 1, real=True)
    return {
        "id": row.id,
        **input_view(row),
        "enabled": row.enabled,
        "pause_reason": row.pause_reason,
        "created_at": iso(row.created_at),
        "updated_at": iso(row.updated_at),
        "last_run": last[0] if last else None,
        "device": await _bound_device(row),
    }


async def list_own(tenant: str, user_id: str) -> List[Dict[str, Any]]:
    async with get_async_session_maker()() as session:
        rows = list(
            (
                await session.execute(
                    select(DeviceTrigger)
                    .where(
                        DeviceTrigger.tenant_id == tenant,
                        DeviceTrigger.user_id == user_id,
                    )
                    .order_by(DeviceTrigger.created_at.desc())
                )
            ).scalars()
        )
    return [await view(r) for r in rows]


async def admin_list(tenant: str) -> List[Dict[str, Any]]:
    """Who has which rule and how often it ran in 24 hours; no instructions,
    names, parameters or answers."""
    since = datetime.now(timezone.utc).timestamp() - 86400
    async with get_async_session_maker()() as session:
        rows = (
            await session.execute(
                select(DeviceTrigger, User.identifier)
                .join(User, User.id == DeviceTrigger.user_id)
                .where(DeviceTrigger.tenant_id == tenant)
                .order_by(User.identifier, DeviceTrigger.created_at)
            )
        ).all()
        counts: Dict[str, Dict[str, int]] = {}
        for trigger_id, outcome, total in (
            await session.execute(
                select(
                    DeviceTriggerRun.trigger_id,
                    DeviceTriggerRun.outcome,
                    func.count(),
                )
                .where(
                    DeviceTriggerRun.started_at
                    >= datetime.fromtimestamp(since, timezone.utc)
                )
                .group_by(DeviceTriggerRun.trigger_id, DeviceTriggerRun.outcome)
            )
        ).all():
            counts.setdefault(trigger_id, {})[outcome] = total
    return [
        {
            "id": row.id,
            "owner": identifier,
            "agent_slug": row.agent_slug,
            "port": row.port,
            "kinds": kinds_of(row),
            "enabled": row.enabled,
            "pause_reason": row.pause_reason,
            "counts_24h": counts.get(row.id, {}),
        }
        for row, identifier in rows
    ]


async def purge_runs(before: datetime) -> None:
    """With the event retention."""
    async with get_async_session_maker()() as session:
        await session.execute(
            delete(DeviceTriggerRun).where(DeviceTriggerRun.started_at < before)
        )
        await session.commit()
