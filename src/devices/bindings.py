"""Ports: named connections between an agent and a child device.

An agent only ever sees devices bound to one of its ports, even when the user
has access to more. Company ports (``scope=""``) are wired by admins; a person
wires their own devices with ``scope=users.id``, which only they can see, and
their port wins over a company port of the same name.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, List, Optional

from sqlalchemy import delete, select
from sqlalchemy.orm import aliased

from src.access.principal import Principal
from src.data.engine import get_async_session_maker
from src.data.ids import new_uuid7_str
from src.data.models import Device, DeviceBinding
from src.devices.access import can_use_device
from src.devices.errors import DeviceError
from src.devices.protocol import vocabulary as v
from src.devices.registry import APPROVED

COMPANY_SCOPE = ""
PORT_MAX = 64


@dataclass(frozen=True)
class Port:
    """One binding with the device it points to."""

    name: str
    binding: DeviceBinding
    child: Device
    node: Device

    def view(self) -> dict:
        return {
            "port": self.name,
            "profile_slug": self.binding.profile_slug,
            "device_id": self.child.id,
            "node_id": self.node.id,
            "device_name": self.child.name,
            "node_name": self.node.name,
            "class": self.child.device_class,
            "location": self.child.location,
            "consent_policy": self.binding.consent_policy,
            "personal": self.binding.scope != COMPANY_SCOPE,
        }


def normalize_port(raw: str) -> str:
    """Case-insensitive, single-spaced port name (``invalid_port_name``)."""
    name = " ".join(str(raw or "").split()).casefold()
    if not name or len(name) > PORT_MAX or "/" in name or not name.isprintable():
        raise DeviceError("invalid_port_name", 422)
    return name


async def list_ports(
    tenant: str, *, profile_slug: Optional[str], scopes: Iterable[str]
) -> List[Port]:
    """Bindings of the given scopes (optionally of one agent)."""
    node = aliased(Device)
    q = (
        select(DeviceBinding, Device, node)
        .join(Device, Device.id == DeviceBinding.device_id)
        .join(node, node.id == Device.parent_id)
        .where(
            DeviceBinding.tenant_id == tenant,
            DeviceBinding.scope.in_(list(scopes)),
        )
        .order_by(DeviceBinding.profile_slug, DeviceBinding.port_name)
    )
    if profile_slug is not None:
        q = q.where(DeviceBinding.profile_slug == profile_slug)
    async with get_async_session_maker()() as session:
        rows = (await session.execute(q)).all()
    return [Port(b.port_name, b, child, n) for b, child, n in rows]


async def usable_ports(
    tenant: str, profile_slug: str, principal: Principal
) -> List[Port]:
    """Ports of an agent the principal may use right now.

    Checks on every call: binding, node and child approval, and access.
    """
    scopes = [COMPANY_SCOPE]
    if principal.user_row_id:
        scopes.append(principal.user_row_id)
    by_name: dict = {}
    for port in await list_ports(tenant, profile_slug=profile_slug, scopes=scopes):
        current = by_name.get(port.name)
        if current is None or port.binding.scope != COMPANY_SCOPE:
            by_name[port.name] = port
    return [
        p
        for p in by_name.values()
        if p.child.approval_state == APPROVED
        and p.node.approval_state == APPROVED
        and p.node.revoked_at is None
        and can_use_device(principal, p.child)
    ]


async def set_binding(
    tenant: str,
    profile_slug: str,
    port_name: str,
    child: Device,
    node: Device,
    *,
    scope: str,
    consent_policy: Optional[str],
    created_by: str,
) -> Port:
    """Wire (or rewire) a port. The device must belong to the scope's side."""
    name = normalize_port(port_name)
    if (node.owner_user_id or COMPANY_SCOPE) != scope or node.revoked_at is not None:
        raise DeviceError("device_not_found", 404)
    if child.approval_state != APPROVED:
        raise DeviceError("device_not_approved", 409)
    if consent_policy is not None and consent_policy not in v.CONSENT_POLICIES:
        raise DeviceError("invalid_consent_policy", 422)
    async with get_async_session_maker()() as session:
        row = (
            await session.execute(
                select(DeviceBinding).where(
                    DeviceBinding.tenant_id == tenant,
                    DeviceBinding.profile_slug == profile_slug,
                    DeviceBinding.port_name == name,
                    DeviceBinding.scope == scope,
                )
            )
        ).scalar_one_or_none()
        if row is None:
            row = DeviceBinding(
                id=new_uuid7_str(),
                tenant_id=tenant,
                profile_slug=profile_slug,
                port_name=name,
                scope=scope,
            )
            session.add(row)
        row.device_id = child.id
        row.consent_policy = consent_policy
        row.created_by = created_by
        await session.commit()
    return Port(name, row, child, node)


async def delete_binding(
    tenant: str, profile_slug: str, port_name: str, *, scope: str
) -> bool:
    async with get_async_session_maker()() as session:
        result = await session.execute(
            delete(DeviceBinding).where(
                DeviceBinding.tenant_id == tenant,
                DeviceBinding.profile_slug == profile_slug,
                DeviceBinding.port_name == normalize_port(port_name),
                DeviceBinding.scope == scope,
            )
        )
        await session.commit()
    return bool(result.rowcount)
