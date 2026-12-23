"""Device registry: nodes, their children, approval, revocation.

The single writer of the ``devices`` table. Ownership checks are the caller's
job through ``owned_by`` (users) or the admin area ``devices``; use decisions
are in ``src/devices/access.py``. Live connections are told about changes by
the API layer (``gateway.resync`` / ``gateway.disconnect``).
"""

from __future__ import annotations

import hmac
import json
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from src.data.engine import get_async_session_maker
from src.data.models import Device, DeviceBinding
from src.devices import consent, events_store
from src.devices.errors import DeviceError
from src.devices.protocol import vocabulary as v
from src.devices.protocol.manifest import clean_text

PENDING = "pending"
APPROVED = "approved"
DISABLED = "disabled"
REVOKED = "revoked"
# Wrong numbers accepted before a pending node is revoked (ADL 2.1).
MAX_APPROVAL_ATTEMPTS = 5


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: Optional[datetime]) -> Optional[str]:
    if dt is None:
        return None
    return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).isoformat()


def manifest_of(device: Device) -> Dict[str, Any]:
    try:
        data = json.loads(device.manifest_json or "{}")
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def granted_of(device: Device) -> Dict[str, List[str]]:
    """Capabilities and events the approver granted to a child."""
    try:
        data = json.loads(device.granted_json or "{}")
    except ValueError:
        data = {}
    return {
        "capabilities": list(data.get("capabilities") or []),
        "events": list(data.get("events") or []),
    }


def declared_capabilities(device: Device) -> List[str]:
    names = (manifest_of(device).get("capabilities") or {}).keys()
    # Vendor extensions ("com.example/name") are not tools: nothing to approve.
    return sorted(n for n in names if "/" not in n)


def facing(child: Device) -> Optional[str]:
    """``front`` / ``back`` of a phone camera, else None.

    Phones paired before the manifest had ``facing`` are recognised by the
    child ids their page has always used.
    """
    if child.device_class != "camera":
        return None
    declared = manifest_of(child).get("facing")
    if declared:
        return str(declared)
    return {"camera-front": "front", "camera-back": "back"}.get(child.child_key or "")


def unattended(child: Device) -> bool:
    """The person holding this personal device allows captures without asking.

    Company nodes cannot say so: their policy is the administrator's. It grants
    no capability and needs no approval, it only changes the question.
    """
    return bool(child.owner_user_id) and manifest_of(child).get("unattended") is True


def child_consent(child: Device) -> Dict[str, str]:
    """``effective_consent`` of a child, before any port is considered."""
    policy, source = consent.resolve(
        child.consent_policy, phone_unattended=unattended(child)
    )
    return {"policy": policy, "source": source}


def effective_capabilities(child: Device) -> List[str]:
    """Granted *and* still declared by the node, plus ``device.status``."""
    declared = set(declared_capabilities(child))
    granted = set(granted_of(child)["capabilities"])
    # Playing a sound has the same consequence for the people around as saying
    # a text, so speakers approved for ``speaker.say`` need no new approval.
    if "speaker.say" in granted:
        granted.add("speaker.play")
    # Likewise a microphone approved to record may answer with text instead.
    if "mic.record" in granted:
        granted.add("mic.transcribe")
    return sorted(
        (declared & granted) - v.RESERVED_TOOLS | (declared & v.ALWAYS_GRANTED)
    )


def _resting(node: Device, before: Dict[str, Any], now: Dict[str, Any]) -> Dict:
    """What AION Node recognised on this camera last time, when it cannot now.

    A phone offers its pictures to the node only while it is in station mode, so
    the events made by the node's models come and go with the page. Remembered as
    ``resting``, they can be chosen and allowed at any time; they are never taken
    for something the camera reports right now.
    """
    from src.devices.relay import MODEL_EVENTS

    if now["class"] != "camera" or not node.via_node_id:
        return {}
    if MODEL_EVENTS.intersection(now.get("events") or []):
        return {}
    events = [e for e in before.get("events") or [] if e in MODEL_EVENTS]
    if events:
        return {"resting": {"events": events, "detects": before.get("detects") or []}}
    return {"resting": before["resting"]} if before.get("resting") else {}


def known_events(manifest: Dict[str, Any]) -> List[str]:
    """Events a child reports now or did when its models could last see."""
    resting = manifest.get("resting") or {}
    return [*(manifest.get("events") or []), *(resting.get("events") or [])]


async def sync_children(
    session: AsyncSession, node: Device, manifest: Dict[str, Any]
) -> None:
    """Mirror the manifest's children into rows (caller commits).

    New children arrive ``pending``. A child that disappears is kept but marked
    offline. A child that changes class is a different device under the same id,
    so its approval and grants are reset.
    """
    rows = {
        d.child_key: d
        for d in (
            await session.execute(select(Device).where(Device.parent_id == node.id))
        ).scalars()
    }
    seen = set()
    for entry in manifest.get("children") or []:
        seen.add(entry["id"])
        row = rows.get(entry["id"])
        if row is None:
            row = Device(
                id=f"dev_{_new_id()}",
                tenant_id=node.tenant_id,
                owner_user_id=node.owner_user_id,
                parent_id=node.id,
                child_key=entry["id"],
                name=entry["label"],
                device_class=entry["class"],
                approval_state=PENDING,
                consent_policy=default_consent(node),
            )
            session.add(row)
        elif row.device_class != entry["class"]:
            row.device_class = entry["class"]
            row.approval_state = PENDING
            row.granted_json = "{}"
        row.bus = entry["bus"]
        row.stable_id = entry["stableId"]
        row.state = entry["state"]
        resting = _resting(node, manifest_of(row), entry)
        row.manifest_json = json.dumps({**entry, **resting})
    for key, row in rows.items():
        if key not in seen:
            row.state = "offline"


def _new_id() -> str:
    from src.data.ids import new_uuid7_str

    return new_uuid7_str()


def default_consent(node: Device) -> str:
    """Personal devices ask every time; company stations are announced posts."""
    return v.CONSENT_ASK if node.owner_user_id else v.CONSENT_STATION


async def apply_manifest(
    node_id: str, manifest: Dict[str, Any], tools: List[str]
) -> None:
    """Store what a connected node declared (after discover + lists)."""
    async with get_async_session_maker()() as session:
        node = await session.get(Device, node_id)
        if node is None or node.revoked_at is not None:
            return
        node.manifest_json = json.dumps(manifest)
        node.tools_json = json.dumps(sorted(tools))
        node.device_class = manifest["class"]
        node.platform = manifest["platform"]
        node.last_seen_at = _now()
        await sync_children(session, node, manifest)
        await session.commit()


async def touch(node_id: str) -> None:
    async with get_async_session_maker()() as session:
        node = await session.get(Device, node_id)
        if node is not None:
            node.last_seen_at = _now()
            await session.commit()


async def set_via(node_id: str, via_node_id: Optional[str]) -> None:
    """Record which node relays this one (NULL: it connects directly)."""
    async with get_async_session_maker()() as session:
        node = await session.get(Device, node_id)
        if node is not None and node.via_node_id != via_node_id:
            node.via_node_id = via_node_id
            await session.commit()


async def get_device(device_id: str, tenant: str) -> Optional[Device]:
    async with get_async_session_maker()() as session:
        row = await session.get(Device, str(device_id or ""))
    return row if row is not None and row.tenant_id == tenant else None


async def list_children(node_id: str) -> List[Device]:
    async with get_async_session_maker()() as session:
        q = (
            select(Device)
            .where(Device.parent_id == node_id)
            .order_by(Device.created_at, Device.child_key)
        )
        return list((await session.execute(q)).scalars())


async def list_nodes(
    tenant: str, *, owner_user_id: Optional[str] = None, everyone: bool = False
) -> List[Device]:
    """Non-revoked nodes of one owner (``None`` = company), or all of them."""
    q = select(Device).where(
        Device.tenant_id == tenant,
        Device.parent_id.is_(None),
        Device.revoked_at.is_(None),
    )
    if not everyone:
        q = q.where(
            Device.owner_user_id == owner_user_id
            if owner_user_id
            else Device.owner_user_id.is_(None)
        )
    async with get_async_session_maker()() as session:
        return list((await session.execute(q.order_by(Device.created_at))).scalars())


async def owned_node(node_id: str, tenant: str, owner_user_id: Optional[str]) -> Device:
    """Node of exactly this owner; ``device_not_found`` for anything else.

    Another user's or tenant's device looks the same as a missing one.
    """
    node = await get_device(node_id, tenant)
    if (
        node is None
        or node.parent_id is not None
        or node.revoked_at is not None
        or node.owner_user_id != owner_user_id
    ):
        raise DeviceError("device_not_found", 404)
    return node


async def _child_of(session: AsyncSession, node: Device, child_id: str) -> Device:
    child = await session.get(Device, child_id)
    if child is None or child.parent_id != node.id:
        raise DeviceError("device_not_found", 404)
    return child


async def _claim_attempt(node_id: str) -> Optional[str]:
    """Use one approval attempt; the stored code, or ``None`` if none is left.

    A single conditional UPDATE, committed before comparing, so parallel
    requests can never try more than ``MAX_APPROVAL_ATTEMPTS`` numbers.
    """
    async with get_async_session_maker()() as session:
        claimed = await session.execute(
            update(Device)
            .where(
                Device.id == node_id,
                Device.approval_state == PENDING,
                Device.confirmation_attempts < MAX_APPROVAL_ATTEMPTS,
            )
            .values(confirmation_attempts=Device.confirmation_attempts + 1)
        )
        if not claimed.rowcount:
            return None
        row = await session.get(Device, node_id)
        code = row.confirmation_code or ""
        await session.commit()
    return code


async def approve_node(
    node: Device,
    *,
    confirmation_code: str,
    approved_by: str,
    name: Optional[str] = None,
    location: Optional[str] = None,
) -> Device:
    """Activate a pending node once the approver typed the number it shows.

    ``too_many_attempts`` tells the caller to revoke the node.
    """
    spent = DeviceError("too_many_attempts", 410, "Pair the device again")
    stored = await _claim_attempt(node.id)
    async with get_async_session_maker()() as session:
        row = await session.get(Device, node.id)
        if row.approval_state != PENDING:
            raise DeviceError("not_pending", 409)
        if stored is None:
            raise spent
        typed = str(confirmation_code or "").strip()
        if not stored or not hmac.compare_digest(stored.encode(), typed.encode()):
            if row.confirmation_attempts >= MAX_APPROVAL_ATTEMPTS:
                raise spent
            raise DeviceError("wrong_confirmation_code", 400)
        values: Dict[str, Any] = {
            "approval_state": APPROVED,
            "confirmation_code": None,
            "approved_by": approved_by,
            "approved_at": _now(),
            "location": clean_text(location) or row.location,
        }
        if clean_text(name):
            values["name"] = clean_text(name)
        # Conditional: a revocation racing with this approval must win.
        done = await session.execute(
            update(Device)
            .where(Device.id == node.id, Device.approval_state == PENDING)
            .values(**values)
        )
        if not done.rowcount:
            raise DeviceError("not_pending", 409)
        await session.commit()
        await session.refresh(row)
        return row


async def approve_child(
    node: Device,
    child_id: str,
    *,
    approved_by: str,
    capabilities: List[str],
    events: List[str],
    name: Optional[str] = None,
    location: Optional[str] = None,
    consent_policy: Optional[str] = None,
) -> Device:
    """Enable a child with an explicit subset of what it declares."""
    if node.approval_state != APPROVED:
        raise DeviceError("node_not_approved", 409)
    async with get_async_session_maker()() as session:
        child = await _child_of(session, node, child_id)
        declared = set((manifest_of(child).get("capabilities") or {}).keys())
        declared_events = set(known_events(manifest_of(child)))
        if set(capabilities) - (declared - v.RESERVED_TOOLS):
            raise DeviceError("unknown_capability", 422)
        if set(events) - declared_events:
            raise DeviceError("unknown_event", 422)
        if consent_policy is not None and consent_policy not in v.CONSENT_POLICIES:
            raise DeviceError("invalid_consent_policy", 422)
        child.granted_json = json.dumps(
            {"capabilities": sorted(set(capabilities)), "events": sorted(set(events))}
        )
        child.approval_state = APPROVED
        events_store.keep_cursors(child, events)
        child.approved_by = approved_by
        child.approved_at = _now()
        child.consent_policy = consent_policy or child.consent_policy
        child.name = clean_text(name) or child.name
        child.location = clean_text(location) or child.location
        await session.commit()
        return child


async def disable_child(node: Device, child_id: str) -> Device:
    async with get_async_session_maker()() as session:
        child = await _child_of(session, node, child_id)
        child.approval_state = DISABLED
        child.granted_json = "{}"
        events_store.keep_cursors(child, ())
        await session.commit()
        return child


async def update_device(
    node: Device,
    child_id: Optional[str],
    *,
    name: Optional[str] = None,
    location: Optional[str] = None,
    consent_policy: Optional[str] = None,
) -> Device:
    """Rename / move a node or child, or change a child's consent policy."""
    if consent_policy is not None and consent_policy not in v.CONSENT_POLICIES:
        raise DeviceError("invalid_consent_policy", 422)
    async with get_async_session_maker()() as session:
        row = (
            await _child_of(session, node, child_id)
            if child_id
            else await session.get(Device, node.id)
        )
        if name is not None:
            row.name = clean_text(name) or row.name
        if location is not None:
            row.location = clean_text(location) or None
        if consent_policy is not None and row.parent_id:
            row.consent_policy = consent_policy
        await session.commit()
        return row


async def revoke_node(node: Device) -> List[str]:
    """Revoke a node and its children; returns the affected device ids.

    Rows stay (the node gets ``410 revoked``); ports are removed. The caller
    must drop tickets and close the live socket at once.
    """
    async with get_async_session_maker()() as session:
        rows = list(
            (
                await session.execute(
                    select(Device).where(
                        (Device.id == node.id) | (Device.parent_id == node.id)
                    )
                )
            ).scalars()
        )
        now = _now()
        for row in rows:
            row.approval_state = REVOKED
            row.revoked_at = now
            row.confirmation_code = None
        ids = [r.id for r in rows]
        await session.execute(
            delete(DeviceBinding).where(DeviceBinding.device_id.in_(ids))
        )
        await session.commit()
    return ids


def child_view(child: Device) -> Dict[str, Any]:
    """API shape of a child (owner / admin of company devices)."""
    manifest = manifest_of(child)
    return {
        "id": child.id,
        "key": child.child_key,
        "name": child.name,
        "label": manifest.get("label"),
        "location": child.location,
        "class": child.device_class,
        "bus": child.bus,
        "stable_id": child.stable_id,
        "state": child.state,
        "indicator": manifest.get("indicator"),
        "approval_state": child.approval_state,
        "consent_policy": child.consent_policy,
        "effective_consent": child_consent(child),
        "facing": facing(child),
        "declared_capabilities": declared_capabilities(child),
        "declared_events": list(manifest.get("events") or []),
        "granted_capabilities": granted_of(child)["capabilities"],
        "granted_events": granted_of(child)["events"],
    }


def node_view(
    node: Device, children: List[Device], *, online: bool, reveal: bool = True
) -> Dict[str, Any]:
    """API shape of a node.

    ``reveal=False`` is what an admin sees of a personal device: that it exists
    and can be revoked, nothing about what is inside.
    """
    view: Dict[str, Any] = {
        "id": node.id,
        "owner_user_id": node.owner_user_id,
        "class": node.device_class,
        # The node a phone goes through; null when it connects directly.
        "via_node_id": node.via_node_id,
        "platform": node.platform,
        "approval_state": node.approval_state,
        "online": online,
        "created_at": _iso(node.created_at),
        "last_seen_at": _iso(node.last_seen_at),
        "private": not reveal,
        "children_count": len(children),
        "pending_children": sum(1 for c in children if c.approval_state == PENDING),
    }
    if reveal:
        software = manifest_of(node).get("software") or {}
        view.update(
            {
                "name": node.name,
                "location": node.location,
                "software": software,
                "children": [child_view(c) for c in children],
            }
        )
    return view
