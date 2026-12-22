"""Connect a person's own node to an agent in one step.

The admin already said which ports are for users, so confirming is enough: a
device is proposed for each port (never the same one twice while another is
free), and only the devices actually mapped are approved with the least
capability of their kind and bound, all in one transaction. See
``docs/devices/``.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Set, Tuple

from sqlalchemy import select

from src.data.audit import record_admin_action
from src.data.engine import get_async_session_maker
from src.data.ids import new_uuid7_str
from src.data.models import Device, DeviceBinding, DevicePort
from src.devices import ports, registry, speech_engines
from src.devices import settings as device_settings
from src.devices.errors import DeviceError
from src.devices.gateway import gateway
from src.devices.protocol import vocabulary as v

# Least capability set of each kind: the first group the child declares wins.
_MINIMUM = {
    "camera": ("camera.snapshot",),
    "microphone": ("mic.record",),
    "speaker": ("speaker.say", "speaker.play"),
    "display": ("display.show",),
    "sensor": ("sensor.read", "location.get"),
}


def _manifest_order(node: Device) -> Dict[str, int]:
    entries = registry.manifest_of(node).get("children") or []
    return {e.get("id"): i for i, e in enumerate(entries)}


def _declared_minimum(child: Device) -> List[str]:
    declared = set(registry.declared_capabilities(child))
    out = [c for c in _MINIMUM[child.device_class] if c in declared]
    # A newly approved camera may also watch for a few seconds. One approved
    # before is left as it is: the person or an admin allows it there.
    if "camera.snapshot" in out and "camera.burst" in declared:
        out.append("camera.burst")
    return out


def _usable_as_is(child: Device) -> bool:
    """Approved and already granted something the kind needs (never widened)."""
    granted = set(registry.granted_of(child)["capabilities"])
    return child.approval_state == registry.APPROVED and bool(
        granted & set(_MINIMUM[child.device_class])
    )


def _usable(child: Device) -> bool:
    """Usable as it is, or approvable by this connect."""
    return _usable_as_is(child) or (
        child.approval_state != registry.APPROVED and bool(_declared_minimum(child))
    )


def _plan(
    wanted: Dict[str, Optional[str]],
    defined: Dict[str, DevicePort],
    children: List[Device],
    current: Dict[str, str],
    personal,
) -> Tuple[Dict[str, Device], Dict[str, str]]:
    """``(port -> child, port -> why not)``.

    Choices made by the person come first, then what is already connected, then
    the designer's front/back hint, then any free device of the kind. A device
    already taken is never proposed again.
    """
    by_id = {c.id: c for c in children}
    plan: Dict[str, Device] = {}
    reasons: Dict[str, str] = {}
    # Ports not being (re)connected keep their device busy.
    taken = {child for name, child in current.items() if name not in wanted}

    for name, child_id in wanted.items():
        if child_id is None:
            continue
        child = by_id.get(child_id)
        if child is None:
            raise DeviceError("device_not_found", 404)
        if child.device_class != defined[name].kind:
            raise DeviceError("port_kind_mismatch", 409)
        if _usable(child):
            plan[name] = child
            taken.add(child.id)
        else:
            reasons[name] = "not_usable"

    proposed = []
    for name, child_id in wanted.items():
        if child_id is not None:
            continue
        if defined[name].kind not in personal:
            reasons[name] = "kind_not_allowed"
        else:
            proposed.append(name)

    def candidates(name: str) -> List[Device]:
        found = [
            c
            for c in children
            if c.device_class == defined[name].kind
            and c.approval_state in (registry.APPROVED, registry.PENDING)
            and _usable(c)
        ]
        # Stable sort: approved ones first, declaration order otherwise.
        return sorted(found, key=lambda c: c.approval_state != registry.APPROVED)

    def take(name: str, accept) -> None:
        if name in plan:
            return
        for child in candidates(name):
            if child.id not in taken and accept(child):
                plan[name] = child
                taken.add(child.id)
                return

    for name in proposed:
        take(name, lambda c: c.id == current.get(name))
    for name in proposed:
        hint = defined[name].facing
        if hint:
            take(name, lambda c: registry.facing(c) == hint)
    # Ports without a hint pick before those whose camera is not there.
    for name in sorted(proposed, key=lambda n: bool(defined[n].facing)):
        take(name, lambda c: True)

    for name in proposed:
        if name in plan:
            continue
        usable = candidates(name)
        kept = next((c for c in usable if c.id == current.get(name)), None)
        if kept is not None:
            plan[name] = kept  # the same device twice, chosen before
        elif usable:
            reasons[name] = "no_free_device"
        elif any(c.device_class == defined[name].kind for c in children):
            reasons[name] = "not_usable"
        else:
            reasons[name] = "no_device"
    return plan, reasons


async def candidates(
    tenant: str, user_id: Optional[str], kinds: Set[str]
) -> List[Dict[str, Any]]:
    """Devices of the person's approved nodes that could serve ports of ``kinds``."""
    if not user_id or not kinds:
        return []
    out = []
    for node in await registry.list_nodes(tenant, owner_user_id=user_id):
        if node.approval_state != registry.APPROVED:
            continue
        order = _manifest_order(node)
        children = sorted(
            await registry.list_children(node.id),
            key=lambda c: order.get(c.child_key, len(order)),
        )
        for child in children:
            if child.device_class not in kinds or not (
                _usable_as_is(child) or _declared_minimum(child)
            ):
                continue
            out.append(
                {
                    "node_id": node.id,
                    "node_name": node.name,
                    "device_id": child.id,
                    "device_name": child.name,
                    "kind": child.device_class,
                    "facing": registry.facing(child),
                    "online": gateway.is_online(node.id) and child.state != "offline",
                    "approved": child.approval_state == registry.APPROVED,
                }
            )
    return out


async def connect(
    node: Device,
    profile_slug: str,
    *,
    chosen: Optional[Dict[str, str]],
    user_id: str,
    actor: str,
    both: Optional[List[str]] = None,
    engines: Optional[Dict[str, str]] = None,
    dry_run: bool = False,
) -> Dict[str, Any]:
    """Approve and bind what the agent's user ports need.

    ``chosen`` maps port name to child id; without it a device is proposed for
    every user port (see :func:`_plan`). ``both`` lists camera ports that may
    use both cameras (only an agent's single one); omitted, a port keeps the
    choice it had for the same camera. ``dry_run`` changes nothing and returns
    ``proposal`` instead of ``connected``. A device the person switched off is
    only used when chosen explicitly.
    """
    tenant = node.tenant_id
    personal = (await device_settings.get_settings(tenant)).personal_kinds
    if not personal:
        raise DeviceError("personal_devices_disabled", 403)
    if node.approval_state != registry.APPROVED:
        raise DeviceError("node_not_approved", 409)
    defined = {
        d.name: d
        for d in await ports.list_definitions(tenant, profile_slug=profile_slug)
    }
    if chosen is None:
        wanted = {n: None for n, d in defined.items() if d.provided_by == ports.BY_USER}
    else:
        wanted = {ports.normalize_port(n): c for n, c in chosen.items()}
    if not wanted:
        raise DeviceError("port_not_found", 404)
    for name, child_id in wanted.items():
        definition = defined.get(name)
        if definition is None:
            raise DeviceError("port_not_found", 404)
        if definition.provided_by != ports.BY_USER:
            raise DeviceError("port_not_for_users", 403)
        if child_id is not None and definition.kind not in personal:
            raise DeviceError("personal_devices_disabled", 403)

    wide = None if both is None else {ports.normalize_port(n) for n in both}
    only = ports.single_user_camera(defined.values())
    if wide and (only is None or wide != {only.name}):
        raise DeviceError("both_views_not_possible", 422)
    engines = {ports.normalize_port(n): c for n, c in (engines or {}).items()}
    if set(engines) - set(wanted):
        raise DeviceError("port_not_found", 404)

    order = _manifest_order(node)
    connected: List[str] = []
    changes: List[tuple] = []

    def approve(child: Device) -> None:
        """Approve with the least capability of its kind (never an approved one)."""
        capabilities = _declared_minimum(child)
        if child.approved_at is None:
            child.consent_policy = v.CONSENT_ASK
        child.approval_state = registry.APPROVED
        child.granted_json = json.dumps(
            {"capabilities": sorted(capabilities), "events": []}
        )
        child.approved_by = actor
        child.approved_at = datetime.now(timezone.utc)
        changes.append(
            (
                "device.child.approve",
                child.id,
                {
                    "node_id": node.id,
                    "capabilities": sorted(capabilities),
                    "events": [],
                    "consent_policy": child.consent_policy,
                },
            )
        )

    async with get_async_session_maker()() as session:
        children = sorted(
            (
                await session.execute(select(Device).where(Device.parent_id == node.id))
            ).scalars(),
            key=lambda c: (order.get(c.child_key, len(order)), c.child_key or ""),
        )
        bound = {
            b.port_name: b
            for b in (
                await session.execute(
                    select(DeviceBinding).where(
                        DeviceBinding.tenant_id == tenant,
                        DeviceBinding.profile_slug == profile_slug,
                        DeviceBinding.scope == user_id,
                    )
                )
            ).scalars()
        }
        plan, reasons = _plan(
            wanted,
            defined,
            children,
            {name: b.device_id for name, b in bound.items()},
            personal,
        )
        missing = [name for name in wanted if name not in plan]
        if dry_run:
            return {
                "proposal": {name: child.id for name, child in plan.items()},
                "missing": missing,
                "reasons": reasons,
            }
        for name, child in plan.items():
            definition = defined[name]
            binding = bound.get(name)
            if wide is not None:
                both_views = name in wide
            else:
                both_views = bool(
                    binding and binding.device_id == child.id and binding.both_views
                )
            if child.approval_state != registry.APPROVED:
                approve(child)
            if both_views and definition.kind == "camera":
                # Both cameras were asked for, so the other one is approved too.
                for other in children:
                    if (
                        other.device_class == "camera"
                        and registry.facing(other)
                        and other.approval_state == registry.PENDING
                        and other.state != "offline"
                        and _declared_minimum(other)
                    ):
                        approve(other)
            if name in engines:
                # Checked before committing, so a refused choice connects nothing.
                child.speech_engine = await speech_engines.check_choice(
                    child, engines[name]
                )
            if binding is None:
                binding = DeviceBinding(
                    id=new_uuid7_str(),
                    tenant_id=tenant,
                    profile_slug=profile_slug,
                    port_name=name,
                    scope=user_id,
                )
                session.add(binding)
            elif binding.device_id != child.id:
                binding.consent_policy = None
            binding.device_id = child.id
            binding.both_views = both_views
            binding.created_by = actor
            connected.append(name)
            changes.append(
                (
                    "device.binding.set",
                    child.id,
                    {"profile": profile_slug, "port": name},
                )
            )
        await session.commit()
    for operation, resource_id, payload in changes:
        await record_admin_action(
            tenant_id=tenant,
            actor=actor,
            operation=operation,
            resource_type="device",
            resource_id=resource_id,
            payload={"shared": False, **payload},
        )
    if changes:
        await gateway.resync(node.id)
    return {"connected": connected, "missing": missing, "reasons": reasons}
