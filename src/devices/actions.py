"""What an agent turn may do with devices.

Every operation re-checks, at the moment of the call: feature enabled, port
bound to this agent, approval, user access, granted capability and consent.
Used by the native tools in ``src/runtime/native_tools/device_tools.py``.
"""

from __future__ import annotations

import asyncio
import logging
import shutil
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Dict, List, Optional

from mcp.shared.exceptions import McpError

from src.access.principal import Principal, load_principal_for
from src.data.audit import record_admin_action
from src.devices import bindings, consent, events_store, media, registry
from src.devices.access import can_use_device
from src.devices import ports as definitions
from src.devices import settings as device_settings
from src.devices.errors import DeviceError
from src.devices.gateway import gateway
from src.devices.protocol import vocabulary as v
from src.session_workspace import session_fs

logger = logging.getLogger("aion.devices.actions")


@dataclass(frozen=True)
class Turn:
    """Who is asking, from where."""

    session_id: str
    user_id: str
    profile_slug: str
    attended: bool
    # Set for a turn spoken into a node: attended for its devices only.
    attended_node: Optional[str] = None

    def attended_for(self, node_id: str) -> bool:
        return self.attended or (
            self.attended_node is not None and self.attended_node == node_id
        )


async def _ports(turn: Turn) -> tuple[List[bindings.Port], Principal]:
    tenant = device_settings.tenant_id()
    await device_settings.require_enabled(tenant)
    principal = await load_principal_for(turn.user_id, tenant)
    ports = await bindings.usable_ports(tenant, turn.profile_slug, principal)
    return ports, principal


def _describe(port: bindings.Port) -> Dict[str, Any]:
    """What the agent may know about a port. No manufacturer labels."""
    online = gateway.is_online(port.node.id) and port.child.state != "offline"
    return {
        "device": port.name,
        "connected": True,
        "name": port.child.name,
        "class": port.child.device_class,
        "location": port.child.location,
        "online": online,
        "capabilities": registry.effective_capabilities(port.child),
    }


OTHER_VIEW = {
    "front": "The front camera is not connected: the person can turn it on in "
    "the phone page and connect it",
    "back": "The back camera is not connected: the person can turn it on in "
    "the phone page and connect it",
}


async def _views(port: bindings.Port, principal: Principal) -> Dict[str, bindings.Port]:
    """``front`` / ``back`` cameras a user camera port may use.

    Empty unless this is the agent's only user camera port and the person chose
    both. The binding then covers every camera of the bound child's Node that
    would be accepted on its own: same Node and owner, approved, accessible. Grants and
    consent stay those of the camera actually used.
    """
    definition = port.definition
    if not (definition and port.binding.both_views):
        return {}
    only = definitions.single_user_camera(
        await definitions.list_definitions(
            port.child.tenant_id, profile_slug=port.binding.profile_slug
        )
    )
    if only is None or only.name != port.name:
        return {}
    out: Dict[str, bindings.Port] = {}
    # The bound camera first: it wins when two cameras face the same way.
    for child in [port.child, *await registry.list_children(port.node.id)]:
        view = registry.facing(child)
        if (
            view
            and view not in out
            and child.parent_id == port.node.id
            and child.tenant_id == port.child.tenant_id
            and child.approval_state == registry.APPROVED
            and definitions.fits(definition, child, port.binding.scope)
            and can_use_device(principal, child)
            and (child.id == port.child.id or child.state != "offline")
        ):
            out[view] = bindings.Port(
                port.name, port.binding, child, port.node, definition
            )
    return out


async def list_devices(
    turn: Turn, location: Optional[str] = None, capability: Optional[str] = None
) -> List[Dict[str, Any]]:
    """Every port of the agent; those with nothing connected say who can."""
    usable, principal = await _ports(turn)
    out = []
    for port in usable:
        entry = _describe(port)
        views = await _views(port, principal)
        if views:
            entry["views"] = sorted(views)
        out.append(entry)
    if location:
        wanted = location.casefold()
        out = [d for d in out if wanted in (d["location"] or "").casefold()]
    if capability:
        out = [d for d in out if capability in d["capabilities"]]
    if location or capability:
        # A filter asks about real devices; an empty port matches neither.
        return out
    connected = {p.name for p in usable}
    for definition in await definitions.list_definitions(
        device_settings.tenant_id(), profile_slug=turn.profile_slug
    ):
        if definition.name not in connected:
            out.append(
                {
                    "device": definition.name,
                    "class": definition.kind,
                    "connected": False,
                    "provided_by": definition.provided_by,
                }
            )
    return out


async def resolve(
    turn: Turn, device: str, capabilities: tuple, view: Optional[str] = None
) -> bindings.Port:
    """The port ``device`` names (port name, else device name).

    Never guesses between several devices: the candidates are returned in the
    error so the agent can ask which one. ``view`` picks the front or back
    camera of a user camera port and is never silently replaced.
    """
    ports, principal = await _ports(turn)
    wanted = " ".join(str(device or "").split()).casefold()
    matches = [p for p in ports if p.name == wanted] or [
        p for p in ports if p.child.name.casefold() == wanted
    ]
    if not matches:
        names = ", ".join(p.name for p in ports) or "none"
        defined = (
            await definitions.get_definition(
                device_settings.tenant_id(), turn.profile_slug, wanted or "-"
            )
            if wanted and "/" not in wanted and len(wanted) <= 64
            else None
        )
        if defined is not None and defined.provided_by == definitions.BY_USER:
            raise DeviceError(
                "device_not_connected",
                404,
                f"Nothing is connected to '{defined.name}': the person can connect "
                "their own device (for example a phone) to this agent",
            )
        raise DeviceError(
            "device_not_connected",
            404,
            f"No device '{device}' is connected to this agent (available: {names})",
        )
    if len(matches) > 1:
        names = ", ".join(p.name for p in matches)
        raise DeviceError(
            "ambiguous_device", 409, f"Several devices match, pick one of: {names}"
        )
    port = matches[0]
    if view:
        if view not in OTHER_VIEW:
            raise DeviceError("unsupported", 409, "view is 'front' or 'back'")
        views = await _views(port, principal)
        if views:
            if view not in views:
                raise DeviceError("view_not_connected", 404, OTHER_VIEW[view])
            port = views[view]
        elif registry.facing(port.child) != view:
            # A port reaches its own device; never another one in its place.
            raise DeviceError(
                "unsupported",
                409,
                f"'{port.name}' reaches only its own camera. Use the port of the "
                f"{view} camera, or the person can connect it on the Agents side",
            )
    wanted_caps = set(capabilities)
    if wanted_caps and not wanted_caps & set(
        registry.effective_capabilities(port.child)
    ):
        able = [
            p.name
            for p in ports
            if wanted_caps & set(registry.effective_capabilities(p.child))
        ]
        hint = (
            f"These can: {', '.join(able)}" if able else "No connected device can do it"
        )
        raise DeviceError(
            "unsupported",
            409,
            f"'{port.name}' cannot do that ({' or '.join(capabilities)} not granted). "
            f"{hint}",
        )
    return port


async def invoke(
    turn: Turn,
    port: bindings.Port,
    tool: str,
    arguments: Dict[str, Any],
    *,
    timeout: float = 15.0,
    frames: int = 0,
) -> Dict[str, Any]:
    """Run one tool on the device and return its ``structuredContent``."""
    if tool not in registry.effective_capabilities(port.child):
        raise DeviceError("unsupported", 409, f"'{port.name}' was not granted {tool}")
    rule = port.effective_consent()
    policy = rule["policy"]
    attended = turn.attended_for(port.node.id)
    answer = consent.decide(
        tool,
        policy,
        attended=attended,
        session_id=turn.session_id,
        device_id=port.child.id,
    )
    if consent.needs_consent(tool):
        # Metadata only, written before capturing: no record, no capture.
        await record_admin_action(
            tenant_id=port.child.tenant_id,
            actor=turn.user_id,
            operation="device.capture",
            resource_type="device",
            resource_id=port.child.id,
            payload={
                "capability": tool,
                "profile": turn.profile_slug,
                "session_id": turn.session_id,
                "attended": attended,
                "consent": answer,
                "consent_source": rule["source"],
            },
            critical=True,
        )
    # A trigger's own turn must not be started again by what it does.
    from src.devices.triggers.engine import engine

    engine.note_action(turn.session_id, port.node.id)
    try:
        result = await gateway.call(
            port.node.id,
            port.child.child_key,
            tool,
            arguments,
            consent=answer,
            # A question on the device needs time for a person to read it.
            timeout=timeout + (45 if answer == consent.ASK else 0),
            frames=frames,
        )
    except McpError as exc:
        data = exc.error.data if isinstance(exc.error.data, dict) else {}
        code = str(data.get("adlCode") or "device_error")[:64]
        raise _refusal(code, answer, f"The device refused: {code}")
    except DeviceError as exc:
        if exc.code == "timeout":
            raise _refusal(exc.code, answer, exc.message)
        raise
    except Exception as exc:  # noqa: BLE001 - malformed answer from the node
        logger.warning("call %s on %s failed: %s", tool, port.child.id, exc)
        raise DeviceError("device_error", 502, "The device sent an invalid answer")
    structured = result.structuredContent or {}
    if result.isError:
        code = str(structured.get("adlCode") or "device_error")[:64]
        raise _refusal(code, answer, f"The device reported an error: {code}")
    engine.note_action(turn.session_id, port.node.id)
    consent.confirmed(tool, policy, turn.session_id, port.child.id)
    if not structured:
        text = "\n".join(
            c.text for c in result.content if getattr(c, "type", "") == "text"
        )
        return {"text": text[:4000]}
    return structured


def _refusal(code: str, answer: str, otherwise: str) -> DeviceError:
    """A Node's refusal, in words the agent can act on."""
    if code == "unknown_target":
        message = (
            "That device is switched off on its side (for a phone: a camera or "
            "microphone turned off in the phone page). The person can turn it on"
        )
    elif code == "timeout" and answer == consent.ASK:
        message = (
            "The device did not answer in time. A request may still be waiting "
            "on its screen: ask the person to look at it, then try again"
        )
    else:
        message = otherwise
    return DeviceError(code, 409, message)


async def fetch_media(
    turn: Turn,
    port: bindings.Port,
    media_id: Any,
    kind: str,
    stem: Optional[str] = None,
) -> tuple[str, str, bytes]:
    """Copy an upload of *this* device into the session workspace.

    Returns ``(relative path, mime, bytes)``. A media id of another device is
    treated as missing: a node cannot hand over someone else's picture.
    """
    row = await media.get_media(str(media_id or ""), port.child.tenant_id)
    if row is None or row.device_id != port.child.id:
        raise DeviceError("media_upload_failed", 502, "The capture did not arrive")
    if not row.mime.startswith(f"{kind}/"):
        raise DeviceError("media_upload_failed", 502, "Unexpected media type")
    source = media.file_of(row)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    # ``stem`` groups related captures (the pictures of one watch) in one folder.
    name = stem or f"{port.child.child_key}-{stamp}-{row.id[-6:]}"
    name += source.suffix
    relative = f"derived/devices/{name}"
    target = session_fs(turn.session_id, relative)

    def _copy() -> bytes:
        from pathlib import Path

        Path(target).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
        return source.read_bytes()

    return relative, row.mime, await asyncio.to_thread(_copy)


async def history(
    turn: Turn,
    device: Optional[str] = None,
    since: Optional[datetime] = None,
    name: Optional[str] = None,
    limit: int = 30,
) -> List[Dict[str, Any]]:
    """Events of the devices bound to this agent."""
    if device:
        ports = [await resolve(turn, device, ())]
    else:
        ports, _ = await _ports(turn)
    names = {p.child.id: p.name for p in ports}
    rows = await events_store.list_events(
        list(names), since=since, name=name, limit=limit
    )
    return [{**r, "device": names[r.pop("device_id")]} for r in rows]


def vendor_tool(name: str) -> str:
    """``device_call`` accepts only vendor names, so it cannot bypass the
    checks of the standard tools."""
    if name in v.STANDARD_TOOLS:
        raise DeviceError(
            "unsupported", 409, f"Use the dedicated device tool instead of {name}"
        )
    return name


async def hear_on_device(turn: Turn, port, seconds: int) -> Dict[str, Any]:
    """``mic.transcribe``: the device listens and answers with its own text.

    Same checks and consent as a recording; the text is untrusted like any
    transcript.
    """
    from src.tools.audio_transcribe import resolve_language

    args: Dict[str, Any] = {"seconds": seconds}
    language = resolve_language("")
    if language:
        args["language"] = language
    out = await invoke(turn, port, "mic.transcribe", args, timeout=seconds + 20)
    text = out.get("text")
    if not isinstance(text, str):
        raise DeviceError("device_error", 502, "The device returned no text")
    heard = {"transcript": text[: v.TRANSCRIPT_MAX_CHARS]}
    if isinstance(out.get("language"), str):
        heard["language"] = out["language"][:16]
    return heard


def require_transcription() -> None:
    """Refuse to listen when the recording could not be transcribed.

    Called before recording, so nobody is recorded for nothing and no model is
    ever downloaded as a side effect of using a microphone.
    """
    from src.tools.audio_transcribe import transcription_ready

    if not transcription_ready():
        raise DeviceError(
            "transcription_unavailable",
            503,
            "Listening is not set up: an administrator has to set up "
            "transcription first. Nothing was recorded.",
        )


def picture_warning(shot: Dict[str, Any]) -> Dict[str, str]:
    """``{warning, warning_note}`` for a snapshot the Node flagged as black.

    Only the known value is passed on: anything else from a Node is ignored.
    """
    if shot.get("warning") != "picture_black":
        return {}
    return {
        "warning": "picture_black",
        "warning_note": (
            "The picture is black: the lens may be covered or the place is dark."
        ),
    }
