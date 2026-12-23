"""Validation of the ``com.aion-asa/device`` manifest a Node declares.

Everything here is untrusted input: names are bounded and stripped of control
characters, unknown members are ignored, and one bad child makes the whole
manifest invalid (silently dropping devices would hide them from the approver).
Used at pairing and after every ``server/discover``.
"""

from __future__ import annotations

import json
import re
from typing import Any, Dict, List

from src.devices.errors import DeviceError
from src.devices.protocol import vocabulary as v

EXTENSION_KEY = "com.aion-asa/device"
EVENTS_EXTENSION_KEY = "io.modelcontextprotocol/events"

MAX_MANIFEST_BYTES = 64 * 1024
MAX_CHILDREN = 64
MAX_ITEMS = 64
LABEL_MAX = 120
# Cameras of a phone: ``front`` looks at the person holding it.
FACINGS = ("front", "back")
# ``detects`` (ADL draft.10): what the node's models can report.
DETECT_KINDS = ("object", "pose", "gesture", "sound")
MAX_MODELS = 8
MAX_LABELS = 200
LABEL_RE = re.compile(r"^[a-z0-9_]{1,40}$")
MODEL_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")

CHILD_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
# Tool / event names: dotted segments (``camera.snapshot``, ``com.acme.valve.open``).
NAME_RE = re.compile(r"^[a-zA-Z0-9_-]{1,64}(\.[a-zA-Z0-9_-]{1,64}){1,7}$")
# Vendor extensions of a child, ``com.example/name``.
VENDOR_RE = re.compile(r"^[a-z0-9-]{1,63}(\.[a-z0-9-]{1,63}){1,7}/[a-z0-9_.-]{1,64}$")


def clean_text(value: Any, limit: int = LABEL_MAX) -> str:
    """Printable, bounded version of a device-supplied string."""
    text = "".join(c for c in str(value or "") if c.isprintable())
    return " ".join(text.split())[:limit]


def _fail(reason: str) -> DeviceError:
    return DeviceError("invalid_manifest", 422, f"invalid manifest: {reason}")


def _names(value: Any, what: str) -> List[str]:
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > MAX_ITEMS:
        raise _fail(what)
    out: List[str] = []
    for item in value:
        if not isinstance(item, str) or not NAME_RE.match(item):
            raise _fail(what)
        if item not in out:
            out.append(item)
    return out


def _detects(value: Any) -> List[Dict[str, Any]]:
    """The models of a child. An invalid entry or label is dropped, not fatal:
    it only hides a choice. Titles are untrusted text."""
    out: List[Dict[str, Any]] = []
    seen: set = set()
    for item in value if isinstance(value, list) else []:
        if not isinstance(item, dict) or item.get("kind") not in DETECT_KINDS:
            continue
        model = item.get("model")
        if not isinstance(model, str) or not MODEL_RE.match(model) or model in seen:
            continue
        seen.add(model)
        labels = item.get("labels")
        out.append(
            {
                "model": model,
                "title": clean_text(item.get("title"), 120),
                "kind": item["kind"],
                "labels": list(
                    dict.fromkeys(
                        x
                        for x in (labels if isinstance(labels, list) else [])
                        if isinstance(x, str) and LABEL_RE.match(x)
                    )
                )[:MAX_LABELS],
                "custom": item.get("custom") is True,
            }
        )
    return out[:MAX_MODELS]


def _child(raw: Any) -> Dict[str, Any]:
    if not isinstance(raw, dict):
        raise _fail("child")
    cid = raw.get("id")
    if not isinstance(cid, str) or not CHILD_ID_RE.match(cid):
        raise _fail("child id")
    cls = raw.get("class")
    if cls not in v.CHILD_CLASSES:
        raise _fail("child class")
    caps = raw.get("capabilities") or {}
    if not isinstance(caps, dict) or len(caps) > MAX_ITEMS:
        raise _fail("capabilities")
    for name, spec in caps.items():
        known = NAME_RE.match(str(name)) or VENDOR_RE.match(str(name))
        if not known or not isinstance(spec, dict):
            raise _fail("capabilities")

    def _enum(key: str, allowed: tuple, default: str) -> str:
        value = raw.get(key, default)
        if value not in allowed:
            raise _fail(f"child {key}")
        return value

    out = {
        "id": cid,
        "class": cls,
        "label": clean_text(raw.get("label")) or cid,
        "bus": _enum("bus", v.BUSES, "other"),
        "stableId": _enum("stableId", v.STABLE_IDS, "port"),
        "state": _enum("state", v.CHILD_STATES, "online"),
        "indicator": _enum("indicator", v.INDICATORS, "none"),
        "capabilities": caps,
        "events": _names(raw.get("events"), "events"),
    }
    # Optional (ADL draft.7). An unknown value is dropped like an unknown member.
    if cls == "camera" and raw.get("facing") in FACINGS:
        out["facing"] = raw["facing"]
    # "Whoever is at the device allows captures without a question", until the
    # node sends a manifest without it. Only the literal ``true`` counts; it
    # is honoured for personal nodes only (``registry.unattended``).
    if raw.get("unattended") is True:
        out["unattended"] = True
    detects = _detects(raw.get("detects"))
    if detects:
        out["detects"] = detects
    # Events the node could report if a model were installed on it.
    available = [
        a["kind"]
        for a in (
            raw.get("available") if isinstance(raw.get("available"), list) else []
        )[:MAX_ITEMS]
        if isinstance(a, dict)
        and a.get("reason") == "model_not_installed"
        and isinstance(a.get("kind"), str)
    ]
    if available:
        out["available"] = [k for k in available if k in DETECT_KINDS]
    return out


def validate_manifest(raw: Any) -> Dict[str, Any]:
    """Return the normalised manifest or raise ``invalid_manifest``."""
    if not isinstance(raw, dict):
        raise _fail("not an object")
    try:
        size = len(json.dumps(raw))
    except (TypeError, ValueError, RecursionError):
        raise _fail("not JSON")
    if size > MAX_MANIFEST_BYTES:
        raise _fail("too large")
    if not str(raw.get("adlVersion") or "").startswith("1."):
        raise _fail("adlVersion")
    if raw.get("class") not in v.NODE_CLASSES:
        raise _fail("class")
    revision = raw.get("revision", 0)
    if not isinstance(revision, int):
        raise _fail("revision")
    children = raw.get("children")
    if not isinstance(children, list) or len(children) > MAX_CHILDREN:
        raise _fail("children")
    out_children = [_child(c) for c in children]
    if len({c["id"] for c in out_children}) != len(out_children):
        raise _fail("duplicate child id")
    software = raw.get("software") or {}
    limits = raw.get("limits") or {}
    if not isinstance(software, dict) or not isinstance(limits, dict):
        raise _fail("software/limits")
    try:
        concurrent = int(limits.get("maxConcurrentCalls") or 4)
    except (TypeError, ValueError):
        raise _fail("limits")
    return {
        "adlVersion": clean_text(raw.get("adlVersion"), 16),
        "revision": revision,
        "class": raw["class"],
        "platform": clean_text(raw.get("platform"), 32),
        "software": {
            "name": clean_text(software.get("name"), 64),
            "version": clean_text(software.get("version"), 32),
        },
        "limits": {"maxConcurrentCalls": max(1, min(concurrent, 16))},
        "children": out_children,
    }
