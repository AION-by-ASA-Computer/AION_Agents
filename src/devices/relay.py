"""Phones that connect through a company node (ADL section 10).

A phone runs no recognition model: the node chosen in the Devices settings
relays its connection, adds what its models can see and proves itself with its
own ticket. This module decides whether to believe that proof, what a phone may
declare without it, and which base path a phone should use. Used by
``gateway.py``, the node API and the trigger catalogue.
"""

from __future__ import annotations

from typing import Any, Dict, Optional

from src.data.engine import get_async_session_maker
from src.data.models import Device
from src.devices import settings as device_settings
from src.devices.errors import DeviceError

# Same origin as the API: the front end sends ``/node/*`` to the node.
NODE_PATH = "/node"
RELAY_HEADER = "x-adl-relay-ticket"
# Events that only a model can produce.
MODEL_EVENTS = frozenset(
    {
        "vision.person_entered",
        "vision.person_left",
        "vision.object_detected",
        "vision.object_left",
        "vision.pose",
        "vision.gesture",
    }
)
# Between phone and relay only; never a tool of an agent.
FRAMES_CAPABILITY = "com.aion-asa/frames"


async def phone_node(tenant: str) -> Optional[Device]:
    """The node phones go through, if one is chosen and still approved."""
    chosen = (await device_settings.get_settings(tenant)).phone_node_id
    if not chosen:
        return None
    async with get_async_session_maker()() as session:
        node = await session.get(Device, chosen)
    return node if node is not None and eligible(node, tenant) else None


def eligible(node: Device, tenant: str) -> bool:
    """An approved company node can relay; a phone or a personal one cannot."""
    return (
        node.tenant_id == tenant
        and node.parent_id is None
        and node.owner_user_id is None
        and node.approval_state == "approved"
        and node.revoked_at is None
        and node.device_class != "phone"
    )


async def accepted(ticket: str, node: Device) -> Optional[str]:
    """The id of the relaying node when its proof holds, else None."""
    from src.devices import pairing

    if not ticket:
        return None
    chosen = await phone_node(node.tenant_id)
    if chosen is None:
        return None
    try:
        relay = await pairing.node_for_ticket(ticket)
    except DeviceError:
        return None
    return relay.id if relay.id == chosen.id != node.id else None


def phone_only(manifest: Dict[str, Any]) -> Dict[str, Any]:
    """What a phone with no accepted relay may declare: nothing a model makes."""
    for child in manifest.get("children") or []:
        child.pop("detects", None)
        child.pop("available", None)
        child["events"] = [
            e for e in child.get("events") or [] if e not in MODEL_EVENTS
        ]
        (child.get("capabilities") or {}).pop(FRAMES_CAPABILITY, None)
    return manifest


async def node_path(tenant: str) -> Optional[str]:
    """The base path a phone should use: the node's while it is connected,
    None for the direct one (so a node that is down never strands a phone)."""
    from src.devices.gateway import gateway

    chosen = await phone_node(tenant)
    return NODE_PATH if chosen and gateway.is_online(chosen.id) else None
