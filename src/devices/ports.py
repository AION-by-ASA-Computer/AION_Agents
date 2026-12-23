"""Port definitions: what an agent needs, and who connects it.

The admin (or the owner of a private agent) declares each port of an agent:
its kind, whether the company or each user connects a device to it, and the
loosest consent it accepts. ``src/devices/bindings.py`` says *which* device is
connected and only ever honours a binding that still fits its definition.
See ``docs/devices/``.
"""

from __future__ import annotations

import copy
import hashlib
from typing import Any, Iterable, List, Optional

from sqlalchemy import delete, select

from src.data.engine import get_async_session_maker
from src.data.ids import new_uuid7_str
from src.data.models import (
    Device,
    DeviceBinding,
    DevicePort,
    DeviceTrigger,
    DeviceTriggerRun,
)
from src.devices.errors import DeviceError
from src.devices.protocol import vocabulary as v
from src.devices.protocol.manifest import FACINGS, clean_text

# A port kind is the class of the child device that may be connected to it.
KINDS = ("camera", "microphone", "speaker", "display", "sensor")
BY_COMPANY = "company"
BY_USER = "user"
PROVIDERS = (BY_COMPANY, BY_USER)
# ``DeviceBinding.scope`` of a company binding (a user's is their ``users.id``).
COMPANY_SCOPE = ""
PORT_MAX = 64
DESCRIPTION_MAX = 200
# Native tool group an agent gets as soon as it has a port.
TOOL_GROUP = "devices"


def normalize_port(raw: str) -> str:
    """Case-insensitive, single-spaced port name (``invalid_port_name``)."""
    name = " ".join(str(raw or "").split()).casefold()
    if not name or len(name) > PORT_MAX or "/" in name or not name.isprintable():
        raise DeviceError("invalid_port_name", 422)
    return name


async def list_definitions(
    tenant: str, *, profile_slug: Optional[str] = None
) -> List[DevicePort]:
    """Definitions of one agent, or of every agent of the tenant."""
    q = (
        select(DevicePort)
        .where(DevicePort.tenant_id == tenant)
        .order_by(DevicePort.profile_slug, DevicePort.name)
    )
    if profile_slug is not None:
        q = q.where(DevicePort.profile_slug == profile_slug)
    async with get_async_session_maker()() as session:
        return list((await session.execute(q)).scalars())


async def get_definition(
    tenant: str, profile_slug: str, name: str
) -> Optional[DevicePort]:
    async with get_async_session_maker()() as session:
        return (
            await session.execute(
                select(DevicePort).where(
                    DevicePort.tenant_id == tenant,
                    DevicePort.profile_slug == profile_slug,
                    DevicePort.name == normalize_port(name),
                )
            )
        ).scalar_one_or_none()


def fits(definition: DevicePort, child: Device, scope: str) -> bool:
    """True if a binding of ``scope`` to ``child`` satisfies the definition.

    The side (company / personal) is decided by the device's owner as well as
    by the binding's scope, so a stale or forged row never crosses sides.
    """
    company = definition.provided_by == BY_COMPANY
    owner = child.owner_user_id or COMPANY_SCOPE
    return (
        child.device_class == definition.kind
        and owner == scope
        and (scope == COMPANY_SCOPE) == company
    )


async def save_definition(
    tenant: str,
    profile_slug: str,
    name: str,
    *,
    kind: str,
    provided_by: str,
    required: bool = False,
    consent_min: Optional[str] = None,
    description: Optional[str] = None,
    facing: Optional[str] = None,
    speech: Optional[str] = None,
    actor: Optional[str] = None,
) -> DevicePort:
    """Create or replace a definition.

    Bindings that no longer fit (other kind or side) are removed in the same
    transaction, so a changed port never keeps serving the old device.
    """
    name = normalize_port(name)
    if kind not in KINDS:
        raise DeviceError("invalid_port_kind", 422)
    if provided_by not in PROVIDERS:
        raise DeviceError("invalid_provided_by", 422)
    if consent_min is not None and consent_min not in v.CONSENT_POLICIES:
        raise DeviceError("invalid_consent_policy", 422)
    if facing is not None and (kind != "camera" or facing not in FACINGS):
        raise DeviceError("invalid_facing", 422)
    text = clean_text(description) or ""
    if len(text) > DESCRIPTION_MAX:
        raise DeviceError("description_too_long", 422)
    async with get_async_session_maker()() as session:
        row = (
            await session.execute(
                select(DevicePort).where(
                    DevicePort.tenant_id == tenant,
                    DevicePort.profile_slug == profile_slug,
                    DevicePort.name == name,
                )
            )
        ).scalar_one_or_none()
        if row is None:
            row = DevicePort(
                id=new_uuid7_str(),
                tenant_id=tenant,
                profile_slug=profile_slug,
                name=name,
                created_by=actor,
            )
            session.add(row)
        # A port that changed kind does not keep the other kind's engine;
        # ``speech`` None keeps what was chosen.
        if speech is not None or row.kind != kind:
            row.speech = speech
        row.kind = kind
        row.provided_by = provided_by
        row.required = bool(required)
        row.consent_min = consent_min
        row.description = text
        row.facing = facing
        bound = (
            await session.execute(
                select(DeviceBinding, Device)
                .join(Device, Device.id == DeviceBinding.device_id)
                .where(
                    DeviceBinding.tenant_id == tenant,
                    DeviceBinding.profile_slug == profile_slug,
                    DeviceBinding.port_name == name,
                )
            )
        ).all()
        for binding, child in bound:
            if not fits(row, child, binding.scope):
                await session.delete(binding)
        await session.commit()
        return row


async def delete_definition(tenant: str, profile_slug: str, name: str) -> bool:
    """Remove a port and every binding of it; False when there was none."""
    name = normalize_port(name)
    async with get_async_session_maker()() as session:
        removed = await session.execute(
            delete(DevicePort).where(
                DevicePort.tenant_id == tenant,
                DevicePort.profile_slug == profile_slug,
                DevicePort.name == name,
            )
        )
        await session.execute(
            delete(DeviceBinding).where(
                DeviceBinding.tenant_id == tenant,
                DeviceBinding.profile_slug == profile_slug,
                DeviceBinding.port_name == name,
            )
        )
        await session.commit()
    return bool(removed.rowcount)


async def delete_agent(tenant: str, profile_slug: str) -> None:
    """Forget a deleted agent's ports: a new agent reusing the slug starts clean."""
    async with get_async_session_maker()() as session:
        for model in (DevicePort, DeviceBinding):
            await session.execute(
                delete(model).where(
                    model.tenant_id == tenant, model.profile_slug == profile_slug
                )
            )
        # Their runs go with them: a reused slug must not inherit triggers.
        ids = select(DeviceTrigger.id).where(
            DeviceTrigger.tenant_id == tenant,
            DeviceTrigger.agent_slug == profile_slug,
        )
        await session.execute(
            delete(DeviceTriggerRun).where(DeviceTriggerRun.trigger_id.in_(ids))
        )
        await session.execute(
            delete(DeviceTrigger).where(
                DeviceTrigger.tenant_id == tenant,
                DeviceTrigger.agent_slug == profile_slug,
            )
        )
        await session.commit()


def single_user_camera(definitions: Iterable[DevicePort]) -> Optional[DevicePort]:
    """The only user camera port of an agent, else None.

    Only such a port may use both cameras of a phone: with two of them each
    reaches its own device.
    """
    found = [d for d in definitions if d.kind == "camera" and d.provided_by == BY_USER]
    return found[0] if len(found) == 1 else None


def with_device_tools(
    profile: Any, definitions: List[DevicePort], *, both_views: bool = False
) -> Any:
    """``profile`` with the device tool group exactly when it has ports.

    Returns a copy when something changes: the object shared by
    ``profile_manager`` is never mutated.
    """
    groups = list(getattr(profile, "native_tool_groups", None) or [])
    wanted = [g for g in groups if g != TOOL_GROUP]
    if definitions:
        wanted.append(TOOL_GROUP)
    if wanted == groups and not definitions:
        return profile
    out = copy.copy(profile)
    out.native_tool_groups = wanted
    # The tool schemas name these ports (native_tools/device_tools.py).
    out.device_ports = list(definitions)
    # The person chose both cameras, so the tools take ``view``.
    out.device_views = both_views
    return out


def signature(definitions: Iterable[DevicePort]) -> str:
    """Part of the agent cache key: changes whenever the definitions do."""
    lines = sorted(
        f"{d.name}|{d.kind}|{d.provided_by}|{int(d.required)}|{d.consent_min or ''}"
        # Part of the tool schemas, so a new text must rebuild the agent.
        f"|{d.description or ''}"
        for d in definitions
    )
    if not lines:
        return ""
    return hashlib.sha256("\n".join(lines).encode()).hexdigest()[:16]
