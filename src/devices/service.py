"""Operations shared by the user and admin APIs.

Each one pairs a registry change with its side effects, in the order that
matters: database first, then the audit event, then the live connection.
Audit payloads carry ids and capability names only, never device labels,
media or content: the audit chain cannot be erased.
"""

from __future__ import annotations

from typing import Any, Dict, Optional

from src.data.audit import record_admin_action
from src.data.models import Device
from src.devices import bindings, pairing, ports, registry, speech_engines
from src.devices.errors import DeviceError
from src.devices.gateway import gateway
from src.devices.protocol import frames


async def _audit(
    node: Device,
    actor: str,
    operation: str,
    resource_id: str,
    payload: Optional[Dict[str, Any]] = None,
) -> None:
    await record_admin_action(
        tenant_id=node.tenant_id,
        actor=actor,
        operation=operation,
        resource_type="device",
        resource_id=resource_id,
        payload={"shared": node.owner_user_id is None, **(payload or {})},
    )


async def view(node: Device, *, reveal: bool = True) -> Dict[str, Any]:
    children = await registry.list_children(node.id)
    out = registry.node_view(
        node, children, online=gateway.is_online(node.id), reveal=reveal
    )
    for row, item in zip(children, out.get("children", [])):
        item["effective"] = await speech_engines.effective(row)
    return out


async def _child(row: Device) -> Dict[str, Any]:
    """A child as the APIs return it, with the engine it uses now."""
    return {
        **registry.child_view(row),
        "effective": await speech_engines.effective(row),
    }


async def approve_node(node: Device, *, actor: str, **fields: Any) -> Dict[str, Any]:
    try:
        row = await registry.approve_node(node, approved_by=actor, **fields)
    except DeviceError as exc:
        if exc.code == "too_many_attempts":
            await revoke(node, actor=actor)
        raise
    await _audit(row, actor, "device.approve", row.id)
    return await view(row)


async def approve_child(
    node: Device, child_id: str, *, actor: str, **fields: Any
) -> Dict[str, Any]:
    child = await registry.approve_child(node, child_id, approved_by=actor, **fields)
    await _audit(
        node,
        actor,
        "device.child.approve",
        child.id,
        {
            "node_id": node.id,
            **registry.granted_of(child),
            "consent_policy": child.consent_policy,
        },
    )
    await gateway.resync(node.id)
    return await _child(child)


async def disable_child(node: Device, child_id: str, *, actor: str) -> Dict[str, Any]:
    child = await registry.disable_child(node, child_id)
    await _audit(node, actor, "device.child.disable", child.id, {"node_id": node.id})
    await gateway.resync(node.id)
    return await _child(child)


async def update(
    node: Device, child_id: Optional[str], *, actor: str, **fields: Any
) -> Dict[str, Any]:
    if "speech_engine" in fields:
        choice = fields.pop("speech_engine")
        if not child_id:
            raise DeviceError("speech_engine_not_available", 422)
        chosen = await speech_engines.set_choice(node, child_id, choice)
        # Where a recording or a text goes: worth a record.
        await _audit(
            node,
            actor,
            "device.speech_engine",
            chosen.id,
            {"speech_engine": chosen.speech_engine},
        )
    row = await registry.update_device(node, child_id, **fields)
    if fields.get("consent_policy") is not None:
        # Changes what may be captured: worth a record. Renames are not.
        await _audit(
            node,
            actor,
            "device.consent_policy",
            row.id,
            {"consent_policy": row.consent_policy},
        )
    if child_id:
        return await _child(row)
    return await view(row)


async def revoke(node: Device, *, actor: str) -> Dict[str, Any]:
    ids = await registry.revoke_node(node)
    # At once: no ticket survives and the socket closes now.
    pairing.drop_tickets(node.id)
    await gateway.disconnect(node.id, frames.CLOSE_REVOKED)
    await _audit(node, actor, "device.revoke", node.id, {"devices": len(ids)})
    return {"ok": True, "id": node.id}


async def bind(
    tenant: str,
    profile_slug: str,
    port_name: str,
    device_id: str,
    *,
    scope: str,
    consent_policy: Optional[str],
    actor: str,
    both_views: bool = False,
) -> Dict[str, Any]:
    child = await registry.get_device(device_id, tenant)
    if child is None or not child.parent_id:
        raise DeviceError("device_not_found", 404)
    node = await registry.get_device(child.parent_id, tenant)
    port = await bindings.set_binding(
        tenant,
        profile_slug,
        port_name,
        child,
        node,
        scope=scope,
        consent_policy=consent_policy,
        created_by=actor,
        both_views=both_views,
    )
    await _audit(
        node,
        actor,
        "device.binding.set",
        child.id,
        {"profile": profile_slug, "port": port.name},
    )
    return port.view()


async def unbind(
    tenant: str, profile_slug: str, port_name: str, *, scope: str, actor: str
) -> Dict[str, Any]:
    if not await bindings.delete_binding(tenant, profile_slug, port_name, scope=scope):
        raise DeviceError("port_not_found", 404)
    await record_admin_action(
        tenant_id=tenant,
        actor=actor,
        operation="device.binding.delete",
        resource_type="agent",
        resource_id=profile_slug,
        payload={"port": bindings.normalize_port(port_name), "shared": not scope},
    )
    return {"ok": True}


async def _check_company_device(tenant: str, device_id: str, kind: str) -> None:
    """Refuse an unusable device before the definition is written."""
    child = await registry.get_device(device_id, tenant)
    if child is None or not child.parent_id or child.owner_user_id:
        raise DeviceError("device_not_found", 404)
    if child.revoked_at is not None:
        raise DeviceError("device_not_found", 404)
    if child.approval_state != registry.APPROVED:
        raise DeviceError("device_not_approved", 409)
    if child.device_class != kind:
        raise DeviceError("port_kind_mismatch", 409)


async def save_port(
    tenant: str,
    profile_slug: str,
    name: str,
    *,
    actor: str,
    set_device: bool = False,
    device_id: Optional[str] = None,
    **fields: Any,
):
    """Define a port and, when ``set_device``, connect or disconnect the
    company device of it."""
    if set_device and device_id:
        if fields.get("provided_by") != ports.BY_COMPANY:
            raise DeviceError("port_not_for_company", 422)
        await _check_company_device(tenant, device_id, fields.get("kind"))
    row = await ports.save_definition(tenant, profile_slug, name, actor=actor, **fields)
    await record_admin_action(
        tenant_id=tenant,
        actor=actor,
        operation="device.port.set",
        resource_type="agent",
        resource_id=profile_slug,
        payload={"port": row.name, "kind": row.kind, "provided_by": row.provided_by},
    )
    if set_device and row.provided_by == ports.BY_COMPANY:
        if device_id:
            await bind(
                tenant,
                profile_slug,
                row.name,
                device_id,
                scope=ports.COMPANY_SCOPE,
                consent_policy=None,
                actor=actor,
            )
        elif await bindings.delete_binding(
            tenant, profile_slug, row.name, scope=ports.COMPANY_SCOPE
        ):
            await record_admin_action(
                tenant_id=tenant,
                actor=actor,
                operation="device.binding.delete",
                resource_type="agent",
                resource_id=profile_slug,
                payload={"port": row.name, "shared": True},
            )
    return row


async def delete_port(
    tenant: str, profile_slug: str, name: str, *, actor: str
) -> Dict[str, Any]:
    if not await ports.delete_definition(tenant, profile_slug, name):
        raise DeviceError("port_not_found", 404)
    await record_admin_action(
        tenant_id=tenant,
        actor=actor,
        operation="device.port.delete",
        resource_type="agent",
        resource_id=profile_slug,
        payload={"port": ports.normalize_port(name)},
    )
    return {"ok": True}
