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
from src.devices import bindings, pairing, port_speech, ports, registry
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
    return registry.node_view(
        node, children, online=gateway.is_online(node.id), reveal=reveal
    )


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
    return registry.child_view(child)


async def disable_child(node: Device, child_id: str, *, actor: str) -> Dict[str, Any]:
    child = await registry.disable_child(node, child_id)
    await _audit(node, actor, "device.child.disable", child.id, {"node_id": node.id})
    await gateway.resync(node.id)
    return registry.child_view(child)


async def update(
    node: Device, child_id: Optional[str], *, actor: str, **fields: Any
) -> Dict[str, Any]:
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
        return registry.child_view(row)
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


async def _check_own_engine(
    tenant: str, profile_slug: str, name: str, kind: str, device_id: Any
) -> None:
    """``422`` when the company device that will serve the port cannot use its
    own engine. ``device_id`` ``...`` means "the one connected now"."""
    if device_id is ...:
        found = await bindings.list_ports(
            tenant, profile_slug=profile_slug, scopes=[ports.COMPANY_SCOPE]
        )
        wanted = ports.normalize_port(name)
        child = next((p.child for p in found if p.name == wanted), None)
    else:
        child = await registry.get_device(device_id, tenant) if device_id else None
    if child is not None and child.device_class == kind:
        if not port_speech.can_use_own(kind, child):
            raise DeviceError(
                port_speech.UNAVAILABLE, 422, "This device cannot do it by itself"
            )


async def save_port(
    tenant: str,
    profile_slug: str,
    name: str,
    *,
    actor: str,
    set_device: bool = False,
    device_id: Optional[str] = None,
    speech: Optional[Dict[str, Any]] = None,
    remote_speech: bool = True,
    **fields: Any,
):
    """Define a port and, when ``set_device``, connect or disconnect the
    company device of it.

    ``speech`` (the write shape) sets the engine of a microphone or speaker;
    None keeps it. ``remote_speech`` is False where the caller is not an
    administrator. Everything is checked before anything is written."""
    if set_device and device_id:
        if fields.get("provided_by") != ports.BY_COMPANY:
            raise DeviceError("port_not_for_company", 422)
        await _check_company_device(tenant, device_id, fields.get("kind"))
    stored = None
    if speech is not None:
        kind = str(fields.get("kind"))
        if speech.get("mode") == port_speech.REMOTE and not remote_speech:
            raise DeviceError("speech_remote_not_allowed", 422)
        previous = await ports.get_definition(tenant, profile_slug, name)
        chosen = port_speech.draft(
            kind,
            previous.speech if previous and previous.kind == kind else None,
            speech,
        )
        if (
            chosen.mode == port_speech.DEVICE
            and fields.get("provided_by") == ports.BY_COMPANY
        ):
            await _check_own_engine(
                tenant, profile_slug, name, kind, device_id if set_device else ...
            )
        if not remote_speech:
            port_speech.require_voice_installed(chosen)
        stored = port_speech.dump(chosen)
    row = await ports.save_definition(
        tenant, profile_slug, name, actor=actor, speech=stored, **fields
    )
    await record_admin_action(
        tenant_id=tenant,
        actor=actor,
        operation="device.port.set",
        resource_type="agent",
        resource_id=profile_slug,
        payload={
            "port": row.name,
            "kind": row.kind,
            "provided_by": row.provided_by,
            # Where recordings or texts go; no address or key.
            **({"speech": port_speech.of(row).mode} if port_speech.of(row) else {}),
        },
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
