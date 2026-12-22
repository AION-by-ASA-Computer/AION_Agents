"""Connect a person's own node to an agent in one step.

The admin already said which ports are for users, so confirming is enough: the
needed children are approved with the least capability of their kind and bound,
all in one transaction. See ``docs/devices/``.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from sqlalchemy import select

from src.data.audit import record_admin_action
from src.data.engine import get_async_session_maker
from src.data.ids import new_uuid7_str
from src.data.models import Device, DeviceBinding
from src.devices import ports, registry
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


async def connect(
    node: Device,
    profile_slug: str,
    *,
    chosen: Optional[Dict[str, str]],
    user_id: str,
    actor: str,
) -> Dict[str, Any]:
    """Approve and bind what the agent's user ports need.

    ``chosen`` maps port name to child id; without it children are matched by
    kind, an already approved one first, then declaration order. A child the
    person switched off is only used when chosen explicitly.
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

    order = _manifest_order(node)
    connected: List[str] = []
    missing: List[str] = []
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
        by_id = {c.id: c for c in children}
        for name, child_id in wanted.items():
            definition = defined[name]
            if child_id is not None:
                child = by_id.get(child_id)
                if child is None:
                    raise DeviceError("device_not_found", 404)
                if child.device_class != definition.kind:
                    raise DeviceError("port_kind_mismatch", 409)
                candidates = [child]
            else:
                candidates = [
                    c
                    for c in children
                    if c.device_class == definition.kind
                    and definition.kind in personal
                    and c.approval_state in (registry.APPROVED, registry.PENDING)
                ]
                # Stable sort: approved ones first, declaration order otherwise.
                candidates.sort(key=lambda c: c.approval_state != registry.APPROVED)
            child = next(
                (
                    c
                    for c in candidates
                    if _usable_as_is(c)
                    or (c.approval_state != registry.APPROVED and _declared_minimum(c))
                ),
                None,
            )
            if child is None:
                missing.append(name)
                continue
            if child.approval_state != registry.APPROVED:
                approve(child)
            if definition.kind == "camera":
                # A camera port covers both views of a phone, so connecting
                # it approves the other camera the person left enabled.
                for other in children:
                    if (
                        other.device_class == "camera"
                        and registry.facing(other)
                        and other.approval_state == registry.PENDING
                        and other.state != "offline"
                        and _declared_minimum(other)
                    ):
                        approve(other)
            binding = (
                await session.execute(
                    select(DeviceBinding).where(
                        DeviceBinding.tenant_id == tenant,
                        DeviceBinding.profile_slug == profile_slug,
                        DeviceBinding.port_name == name,
                        DeviceBinding.scope == user_id,
                    )
                )
            ).scalar_one_or_none()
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
    return {"connected": connected, "missing": missing}
