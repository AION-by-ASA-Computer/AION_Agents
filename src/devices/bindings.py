"""Bindings: which device is connected to each port of an agent.

A port is first *defined* (``src/devices/ports.py``); a binding then says which
child device serves it. Company ports are wired by admins (``scope=""``); user
ports by each person for themselves (``scope=users.id``), visible to them only.
A binding is honoured only while it still fits its definition, and every call
checks that again.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, List, Optional

from sqlalchemy import delete, select
from sqlalchemy.orm import aliased

from src.access.principal import Principal, load_principal_for
from src.data.engine import get_async_session_maker
from src.data.ids import new_uuid7_str
from src.data.models import Device, DeviceBinding, DevicePort
from src.devices import consent
from src.devices import ports as definitions
from src.devices.access import can_use_device
from src.devices.errors import DeviceError
from src.devices.ports import COMPANY_SCOPE, normalize_port
from src.devices.protocol import vocabulary as v
from src.devices.registry import APPROVED, unattended
from src.devices.settings import get_settings


@dataclass(frozen=True)
class Port:
    """One binding with the device it points to."""

    name: str
    binding: DeviceBinding
    child: Device
    node: Device
    # The port's definition; None only for rows listed without one.
    definition: Optional[DevicePort] = None

    @property
    def consent_min(self) -> Optional[str]:
        return self.definition.consent_min if self.definition else None

    def effective_consent(self) -> dict:
        """``{policy, source}`` in force for calls through this port."""
        policy, source = consent.resolve(
            self.child.consent_policy,
            phone_unattended=unattended(self.child),
            binding_policy=self.binding.consent_policy,
            port_min=self.consent_min,
        )
        return {"policy": policy, "source": source}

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
            "effective_consent": self.effective_consent(),
            "both_views": bool(self.binding.both_views),
            "personal": self.binding.scope != COMPANY_SCOPE,
        }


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
    defined = {
        (d.profile_slug, d.name): d
        for d in await definitions.list_definitions(tenant, profile_slug=profile_slug)
    }
    return [
        Port(
            b.port_name,
            b,
            child,
            n,
            defined.get((b.profile_slug, b.port_name)),
        )
        for b, child, n in rows
    ]


async def usable_ports(
    tenant: str, profile_slug: str, principal: Principal
) -> List[Port]:
    """Ports of an agent the principal may use right now.

    Checks on every call: definition (kind and side), the tenant's personal
    device setting, binding, node and child approval, and access.
    """
    defined = {
        d.name: d
        for d in await definitions.list_definitions(tenant, profile_slug=profile_slug)
    }
    if not defined:
        return []
    personal = (await get_settings(tenant)).personal_kinds
    scopes = [COMPANY_SCOPE]
    if principal.user_row_id:
        scopes.append(principal.user_row_id)
    out = []
    for port in await list_ports(tenant, profile_slug=profile_slug, scopes=scopes):
        definition = defined.get(port.name)
        if definition is None or not definitions.fits(
            definition, port.child, port.binding.scope
        ):
            continue
        if port.binding.scope != COMPANY_SCOPE and definition.kind not in personal:
            continue
        if (
            port.child.approval_state == APPROVED
            and port.node.approval_state == APPROVED
            and port.node.revoked_at is None
            and can_use_device(principal, port.child)
        ):
            out.append(Port(port.name, port.binding, port.child, port.node, definition))
    return out


async def offers_views(
    tenant: str, profile_slug: str, defined: List[DevicePort], user_id: str
) -> bool:
    """Whether this person chose "both cameras" for the agent's one camera port."""
    definition = definitions.single_user_camera(defined)
    if definition is None:
        return False
    principal = await load_principal_for(user_id, tenant)
    if not principal.user_row_id:
        return False
    return any(
        p.name == definition.name and p.binding.both_views
        for p in await list_ports(
            tenant, profile_slug=profile_slug, scopes=[principal.user_row_id]
        )
    )


async def check_side(tenant: str, definition: DevicePort, scope: str) -> None:
    """Refuse a binding from the wrong side of a port."""
    if scope == COMPANY_SCOPE:
        if definition.provided_by != definitions.BY_COMPANY:
            raise DeviceError(
                "port_not_for_company", 422, "Each user connects this port"
            )
        return
    personal = (await get_settings(tenant)).personal_kinds
    if not personal:
        raise DeviceError("personal_devices_disabled", 403)
    if definition.provided_by != definitions.BY_USER:
        raise DeviceError("port_not_for_users", 403)
    if definition.kind not in personal:
        raise DeviceError("personal_devices_disabled", 403)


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
    both_views: bool = False,
) -> Port:
    """Wire (or rewire) a port. The device must belong to the scope's side."""
    name = normalize_port(port_name)
    if (node.owner_user_id or COMPANY_SCOPE) != scope or node.revoked_at is not None:
        raise DeviceError("device_not_found", 404)
    definition = await definitions.get_definition(tenant, profile_slug, name)
    if definition is None:
        raise DeviceError("port_not_found", 404)
    await check_side(tenant, definition, scope)
    if child.device_class != definition.kind:
        raise DeviceError("port_kind_mismatch", 409)
    if child.approval_state != APPROVED:
        raise DeviceError("device_not_approved", 409)
    if consent_policy is not None and consent_policy not in v.CONSENT_POLICIES:
        raise DeviceError("invalid_consent_policy", 422)
    if both_views:
        only = definitions.single_user_camera(
            await definitions.list_definitions(tenant, profile_slug=profile_slug)
        )
        if scope == COMPANY_SCOPE or only is None or only.name != name:
            raise DeviceError("both_views_not_possible", 422)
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
        row.both_views = both_views
        row.created_by = created_by
        await session.commit()
    return Port(name, row, child, node, definition)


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
