"""Port shapes of the admin and user APIs.

The admin sees each definition with the company device connected to it and how
many people connected their own, never who. A user sees the ``user`` ports of
the agents they may use, with their own device only.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from sqlalchemy import func, select

from src.access.policy import can_use_profile
from src.access.principal import Principal
from src.data.engine import get_async_session_maker
from src.data.models import DeviceBinding, DevicePort
from src.devices import bindings, connect, port_speech, ports, readiness, registry
from src.devices import settings as device_settings
from src.devices.gateway import gateway
from src.devices.registry import APPROVED


def definition_view(definition: DevicePort) -> Dict[str, Any]:
    return {
        "name": definition.name,
        "kind": definition.kind,
        "provided_by": definition.provided_by,
        "required": bool(definition.required),
        "consent_min": definition.consent_min,
        "description": definition.description,
        "facing": definition.facing,
        # People learn only which kind of engine is used, never where it is.
        "speech": {"mode": port_speech.of(definition).mode}
        if port_speech.of(definition)
        else None,
    }


async def _agent_checks(tenant: str, profile: Any, defined) -> set:
    items = await readiness.checks(
        tenant, kinds={d.kind for d in defined}, profile=profile
    )
    return readiness.missing_kinds(items)


def _online(port: bindings.Port) -> bool:
    return gateway.is_online(port.node.id) and port.child.state != "offline"


async def admin_ports(tenant: str, profile: Any) -> List[Dict[str, Any]]:
    """``Port`` items of one agent, with status."""
    defined = await ports.list_definitions(tenant, profile_slug=profile.slug)
    if not defined:
        return []
    missing = await _agent_checks(tenant, profile, defined)
    company = {
        p.name: p
        for p in await bindings.list_ports(
            tenant, profile_slug=profile.slug, scopes=[ports.COMPANY_SCOPE]
        )
    }
    async with get_async_session_maker()() as session:
        counts = dict(
            (
                await session.execute(
                    select(DeviceBinding.port_name, func.count())
                    .where(
                        DeviceBinding.tenant_id == tenant,
                        DeviceBinding.profile_slug == profile.slug,
                        DeviceBinding.scope != ports.COMPANY_SCOPE,
                    )
                    .group_by(DeviceBinding.port_name)
                )
            ).all()
        )
    out = []
    for definition in defined:
        port = company.get(definition.name)
        if definition.provided_by != ports.BY_COMPANY or (
            port and not ports.fits(definition, port.child, port.binding.scope)
        ):
            port = None
        device = None
        if port:
            device = {
                "id": port.child.id,
                "name": port.child.name,
                "node_id": port.node.id,
                "node_name": port.node.name,
                "location": port.child.location,
                "online": _online(port),
                # Whether the device can recognise speech / speak by itself.
                "own_engine": definition.kind in port_speech.OWN_CAPABILITY
                and port_speech.can_use_own(definition.kind, port.child),
            }
        if definition.kind in missing:
            status = "requirements_missing"
        elif definition.provided_by == ports.BY_USER:
            status = "ready"
        elif port is None or port.child.approval_state != APPROVED:
            status = "not_connected"
        else:
            status = "ready" if _online(port) else "offline"
        out.append(
            {
                **definition_view(definition),
                "effective_consent": port.effective_consent() if port else None,
                # Administrators see the whole engine, never the key.
                "speech": port_speech.view(definition),
                "device": device,
                "users_connected": int(counts.get(definition.name, 0)),
                "status": status,
            }
        )
    return out


async def user_agents(tenant: str, principal: Principal) -> Dict[str, Any]:
    """Agents the caller may use that have ports for their own devices."""
    from src.agent_profile import profile_manager

    personal = (await device_settings.get_settings(tenant)).personal_kinds
    by_agent: Dict[str, List[DevicePort]] = {}
    for definition in await ports.list_definitions(tenant):
        if definition.provided_by == ports.BY_USER:
            by_agent.setdefault(definition.profile_slug, []).append(definition)
    items = []
    for slug, defined in sorted(by_agent.items()):
        profile = profile_manager.get_profile(slug)
        if profile is None or not can_use_profile(principal, slug):
            continue
        items.append(await _user_agent(tenant, profile, defined, principal, personal))
    return {"personal_kinds": list(personal), "items": items}


async def _user_agent(
    tenant: str,
    profile: Any,
    defined: List[DevicePort],
    principal: Principal,
    personal,
) -> Dict[str, Any]:
    missing = await _agent_checks(tenant, profile, defined)
    mine = {
        p.name: p
        for p in await bindings.usable_ports(tenant, profile.slug, principal)
        if p.binding.scope == principal.user_row_id
    }
    views = []
    ready = True
    unavailable = set()
    for definition in defined:
        port = mine.get(definition.name)
        connected: Optional[Dict[str, Any]] = None
        if port:
            connected = {
                "device_id": port.child.id,
                "device_name": port.child.name,
                "node_id": port.node.id,
                "online": _online(port),
                "facing": registry.facing(port.child),
                "both": bool(port.binding.both_views),
            }
        # A kind users may not connect is as unavailable as a missing model.
        if definition.kind in missing or definition.kind not in personal:
            unavailable.add(definition.kind)
        if definition.required and (
            connected is None or definition.kind in unavailable
        ):
            ready = False
        view = definition_view(definition)
        view.pop("provided_by")
        views.append(
            {
                **view,
                "connected": connected,
                # What happens on a capture and why; null with nothing connected.
                "effective_consent": port.effective_consent() if port else None,
            }
        )
    return {
        "slug": profile.slug,
        "name": profile.name,
        "ready": ready,
        "unavailable": sorted(unavailable),
        "ports": views,
        "candidates": await connect.candidates(
            tenant,
            principal.user_row_id,
            {d.kind for d in defined} & set(personal),
        ),
    }
