"""The kinds of trigger: parameters, matching and availability on a port.

A code constant: a new kind is added here, with the event it listens to. The
API shows every kind of a port, unavailable ones with the reason.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Mapping, Optional, Tuple

from src.devices.errors import DeviceError
from src.devices.protocol.manifest import LABEL_RE, MODEL_RE, clean_text

READY = "ready"
NEEDS_APPROVAL = "needs_approval"
NEEDS_STATION = "needs_station"
NEEDS_VISION_MODEL = "needs_vision_model"
NEEDS_NODE_MODEL = "needs_node_model"
NEEDS_NODE = "needs_node"
NOT_SUPPORTED = "not_supported"

MOTION = "vision.motion"
PERSON_ENTERED = "vision.person_entered"
PERSON_LEFT = "vision.person_left"
OBJECT = "vision.object_detected"
POSE = "vision.pose"
GESTURE = "vision.gesture"
SPEECH = "audio.speech_started"
SOUND = "audio.sound_detected"
THRESHOLD = "sensor.threshold"
BUTTON = "input.button"

POSES = ("fallen", "lying", "hands_raised")
GESTURES = (
    "open_palm",
    "closed_fist",
    "thumb_up",
    "thumb_down",
    "victory",
    "pointing_up",
)
# ``described.after`` -> the event that says when to look.
AFTER = {
    "motion_started": MOTION,
    "motion_ended": MOTION,
    "person_entered": PERSON_ENTERED,
}
ALL_PORTS = ("camera", "microphone", "speaker", "display", "sensor")
_SENSOR_RE = re.compile(r"^[A-Za-z0-9 ._-]{1,64}$")

# Events a phone can only report through a node that looks at its pictures.
MODEL_EVENTS = frozenset({PERSON_ENTERED, PERSON_LEFT, OBJECT, POSE, GESTURE})

_CONFIDENCE = {"type": "number", "minimum": 0, "maximum": 1}
_MINUTES = {"type": "integer", "minimum": 1, "maximum": 120}


def _labels(options: Tuple[str, ...] = ()) -> Dict[str, Any]:
    item: Dict[str, Any] = {"type": "string", "pattern": LABEL_RE.pattern}
    if options:
        item = {"type": "string", "enum": list(options)}
    return {"type": "array", "items": item, "minItems": 1, "maxItems": 32}


@dataclass(frozen=True)
class Kind:
    id: str
    port_kinds: Tuple[str, ...]
    # Events the port's device must report; none for the gateway's own.
    events: Tuple[str, ...] = ()
    properties: Mapping[str, Any] = field(default_factory=dict)
    required: Tuple[str, ...] = ()
    # Kind of the node model (``detects``) that produces it, if any.
    detects: Optional[str] = None

    def schema(self) -> Dict[str, Any]:
        return {
            "type": "object",
            "properties": dict(self.properties),
            "required": list(self.required),
            "additionalProperties": False,
        }


_CAM = ("camera",)
KINDS: Dict[str, Kind] = {
    k.id: k
    for k in (
        Kind("motion_started", _CAM, (MOTION,)),
        Kind("motion_ended", _CAM, (MOTION,)),
        Kind(
            "person_entered",
            _CAM,
            (PERSON_ENTERED,),
            {"min_confidence": _CONFIDENCE},
        ),
        Kind("person_left", _CAM, (PERSON_LEFT,), {"min_confidence": _CONFIDENCE}),
        Kind(
            "person_stays",
            _CAM,
            (PERSON_ENTERED, PERSON_LEFT),
            {"minutes": _MINUTES},
            ("minutes",),
        ),
        Kind(
            "object_detected",
            _CAM,
            (OBJECT,),
            {
                "labels": _labels(),
                "model": {"type": "string", "pattern": MODEL_RE.pattern},
                "min_confidence": _CONFIDENCE,
            },
            ("labels",),
            "object",
        ),
        Kind(
            "pose",
            _CAM,
            (POSE,),
            {"states": _labels(POSES)},
            ("states",),
            "pose",
        ),
        Kind(
            "gesture",
            _CAM,
            (GESTURE,),
            {"labels": _labels(GESTURES)},
            ("labels",),
            "gesture",
        ),
        Kind(
            "described",
            _CAM,
            (),
            {
                "text": {"type": "string", "minLength": 1, "maxLength": 300},
                "after": {"type": "string", "enum": list(AFTER)},
            },
            ("text", "after"),
        ),
        Kind("speech_started", ("microphone",), (SPEECH,)),
        Kind(
            "sound_detected",
            ("microphone",),
            (SOUND,),
            {"labels": _labels()},
            ("labels",),
            "sound",
        ),
        Kind(
            "sensor_threshold",
            ("sensor",),
            (THRESHOLD,),
            {
                "sensor": {"type": "string", "pattern": _SENSOR_RE.pattern},
                "state": {"type": "string", "enum": ["above", "below"]},
            },
            ("state",),
        ),
        # No port can be an ``input`` device yet, so no port offers it.
        Kind(
            "button",
            ("input",),
            (BUTTON,),
            {"gesture": {"type": "string", "pattern": _SENSOR_RE.pattern}},
        ),
        Kind("device_offline", ALL_PORTS, (), {"minutes": _MINUTES}, ("minutes",)),
        Kind("device_online", ALL_PORTS),
    )
}


def _invalid(message: str) -> DeviceError:
    return DeviceError("invalid_params", 422, message)


def _value(name: str, spec: Mapping[str, Any], value: Any) -> Any:
    """``value`` checked against the few JSON Schema keywords used above."""
    kind = spec["type"]
    if kind == "array":
        if not isinstance(value, list) or not 1 <= len(value) <= spec["maxItems"]:
            raise _invalid(f"{name}: a list of 1 to {spec['maxItems']} values")
        return list(dict.fromkeys(_value(name, spec["items"], v) for v in value))
    if kind == "string":
        if not isinstance(value, str):
            raise _invalid(f"{name}: a text")
        if "enum" in spec and value not in spec["enum"]:
            raise _invalid(f"{name}: one of {', '.join(spec['enum'])}")
        if "pattern" in spec and not re.match(spec["pattern"], value):
            raise _invalid(f"{name}: not a valid value")
        if "maxLength" in spec:
            value = clean_text(value, spec["maxLength"] + 1)
            if not 1 <= len(value) <= spec["maxLength"]:
                raise _invalid(f"{name}: 1 to {spec['maxLength']} characters")
        return value
    number = (int,) if kind == "integer" else (int, float)
    if isinstance(value, bool) or not isinstance(value, number):
        raise _invalid(f"{name}: a number")
    if not spec["minimum"] <= value <= spec["maximum"]:
        raise _invalid(f"{name}: {spec['minimum']} to {spec['maximum']}")
    return value


def get(kind: str) -> Kind:
    found = KINDS.get(str(kind))
    if found is None:
        raise DeviceError("unknown_trigger_kind", 422)
    return found


def clean_params(kind: str, params: Any) -> Dict[str, Any]:
    found = get(kind)
    params = params or {}
    if not isinstance(params, dict):
        raise _invalid("params must be an object")
    unknown = set(params) - set(found.properties)
    if unknown:
        raise _invalid(f"unknown parameter {sorted(unknown)[0]}"[:80])
    out = {
        name: _value(name, found.properties[name], value)
        for name, value in params.items()
        if value is not None
    }
    for name in found.required:
        if name not in out:
            raise _invalid(f"{name} is required")
    return out


def events_of(kind: str, params: Mapping[str, Any]) -> Tuple[str, ...]:
    """The events a trigger listens to."""
    if kind == "described":
        return (AFTER[params["after"]],)
    return get(kind).events


# What goes on for a while: it starts with an event and ends with another.
PERSON, MOVEMENT = "person", "motion"
_SIGNALS = {"motion_started": MOVEMENT, "person_entered": PERSON}


def signal_of(kind: str, params: Mapping[str, Any]) -> Optional[str]:
    """What must still be going on for this event to be looked at again."""
    if kind == "described":
        kind = params["after"]
    return _SIGNALS.get(kind)


def signal_change(name: str, data: Mapping[str, Any]) -> Optional[Tuple[str, bool]]:
    """``(signal, on)`` when an event starts or ends one."""
    if name in (PERSON_ENTERED, PERSON_LEFT):
        return PERSON, name == PERSON_ENTERED
    if name == MOTION and data.get("state") in ("started", "ended"):
        return MOVEMENT, data["state"] == "started"
    return None


def matches(kind: str, params: Mapping[str, Any], name: str, data: Mapping) -> bool:
    """Whether an event of ``events_of`` satisfies the parameters.

    ``data`` is device-supplied: compared, never interpreted.
    """
    if name not in events_of(kind, params):
        return False
    wanted = params.get("min_confidence")
    confidence = data.get("confidence")
    if wanted is not None and isinstance(confidence, (int, float)):
        if confidence < wanted:
            return False
    if kind == "described":
        kind = params["after"]
    if kind in ("motion_started", "motion_ended"):
        return data.get("state") == kind.split("_")[1]
    if kind == "person_stays":
        return name == PERSON_ENTERED
    if kind == "object_detected":
        if params.get("model") and data.get("model") != params["model"]:
            return False
        return data.get("label") in params["labels"]
    if kind == "pose":
        return data.get("state") in params["states"] and data.get("phase") != "ended"
    if kind in ("gesture", "sound_detected"):
        return data.get("label") in params["labels"]
    if kind == "sensor_threshold":
        if params.get("sensor") and data.get("sensor") != params["sensor"]:
            return False
        return data.get("state") == params["state"]
    if kind == "button":
        return not params.get("gesture") or data.get("gesture") == params["gesture"]
    return True


@dataclass(frozen=True)
class Availability:
    availability: str = READY
    reason: Optional[str] = None
    action: Optional[str] = None
    # Declared by the device and not granted yet.
    events_to_grant: Tuple[str, ...] = ()

    def view(self) -> Dict[str, Any]:
        return {
            "availability": self.availability,
            "reason": self.reason,
            "action": self.action,
            "events_to_grant": list(self.events_to_grant),
        }


def availability(
    kind: str,
    params: Mapping[str, Any],
    *,
    manifest: Optional[Mapping[str, Any]],
    granted: List[str],
    personal: bool,
    check: Availability,
    no_node: Optional[Availability] = None,
    keep_looking: bool = False,
) -> Availability:
    """What stands between a port's device and this kind.

    ``manifest`` is the connected child's, None when nothing is connected;
    ``check`` is the state of the picture check (only ``described`` needs it).
    Without ``params`` (the catalogue) ``described`` counts every ``after``.
    ``no_node`` is given for a phone that connects directly: it has no models.
    """
    found = get(kind)
    if manifest is None:
        return Availability(NOT_SUPPORTED, "device_not_connected", "connect_device")
    events = found.events
    resting = (manifest.get("resting") or {}).get("events") or []
    declared = {*(manifest.get("events") or []), *resting}
    if kind == "described":
        if params.get("after"):
            events = (AFTER[params["after"]],)
        else:
            offered = [e for e in (MOTION, PERSON_ENTERED) if e in declared]
            events = tuple(offered[:1]) or (MOTION,)
    missing = [e for e in events if e not in declared]
    if missing:
        if no_node is not None and MODEL_EVENTS.intersection(missing):
            return no_node
        if found.detects and found.detects in (manifest.get("available") or []):
            return Availability(
                NEEDS_NODE_MODEL, "model_not_installed", "install_model"
            )
        return Availability(NOT_SUPPORTED, "event_not_reported", None)
    # To look until the person leaves, the device must also say that they left.
    if keep_looking and signal_of(kind, params) == PERSON and PERSON_LEFT in declared:
        events = tuple(dict.fromkeys((*events, PERSON_LEFT)))
    ungranted = tuple(e for e in events if e not in granted)
    if ungranted:
        return Availability(
            NEEDS_APPROVAL,
            "event_not_granted",
            "grant_on_create" if personal else "ask_admin",
            ungranted,
        )
    if kind == "described" and check.availability != READY:
        return check
    return Availability()


def is_resting(kind: str, manifest: Optional[Mapping[str, Any]]) -> bool:
    """Whether the kind waits for the phone to be back in station mode."""
    resting = ((manifest or {}).get("resting") or {}).get("events") or []
    return bool(set(get(kind).events).intersection(resting))


def labels_offered(kind: str, manifest: Optional[Mapping[str, Any]]) -> List[str]:
    """Labels the connected device's models can report for this kind."""
    detects = get(kind).detects
    if not detects or manifest is None:
        return []
    out: Dict[str, None] = {}
    resting = manifest.get("resting") or {}
    for model in manifest.get("detects") or resting.get("detects") or []:
        if model.get("kind") == detects:
            out.update(dict.fromkeys(model.get("labels") or []))
    return list(out)
