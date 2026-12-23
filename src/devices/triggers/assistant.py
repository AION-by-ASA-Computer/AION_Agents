"""From a sentence to the draft of an automation.

Used by the "write it in your own words" mode of the automation form
(``POST /v1/me/automations/draft``) and, for the list of what is possible, by
the ``automations`` tools of the agents. A draft is checked with the same rules
as a real automation but never saved: the person reads it and saves it.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo

from src.access.policy import (
    FEATURE_DEVICES,
    FEATURE_SCHEDULES,
    can_use_feature,
    filter_profiles,
)
from src.access.principal import load_principal
from src.data.models import DeviceTrigger
from src.devices import settings as device_settings
from src.devices import vision
from src.devices.errors import DeviceError
from src.devices.protocol.manifest import clean_text
from src.devices.triggers import catalogue, store

logger = logging.getLogger("aion.devices.triggers")

MAX_TEXT = 2000
MAX_LABELS = 100
_TRIES = 2
_GRANTABLE = "grant_on_create"

PROMPT = """You turn a person's request into the draft of ONE automation of AION. \
You never create it: the person reviews it.

There are two types:
- "event": an agent starts when a device notices something (camera, microphone, sensor).
- "time": an agent starts at given times (5-field cron).

Answer ONLY with a JSON object:
{"type": "event" | "time" | null,
 "message": "<one or two sentences to the person, in {language}: what you prepared, or the one question you need answered, or why it cannot be done>",
 "event": {"name", "agent_slug", "port", "events": [{"kind", "params"}], "check_text": string|null, "keep_looking": bool, "instructions", "may_speak": bool, "cooldown_sec": int, "max_runs_per_hour": int, "reasoning": null|"off"|"low"|"medium"|"high", "session_mode": "daily"|"new"|"fixed", "schedule": null|{"days":[1-7, 1 is Monday],"from":"HH:MM","to":"HH:MM","tz"}, "deliver": {"telegram": bool, "email": bool}},
 "time": {"name", "profile_slug", "cron_expression", "timezone", "prompt", "session_mode": "fixed"|"new"}}
Give only the member of the chosen type. "type" is null when you must ask or cannot do it.

Rules for "event":
- Use only agents, ports and kinds listed below as available, with the exact ids. When the best kind is unavailable \
but another one can serve, use that and prepare the draft: motion_started with "check_text" replaces person_entered, \
object_detected and pose. Only when nothing listed can do it, "type" is null and "message" says what is missing. Ask \
only when you really cannot choose; otherwise pick the sensible option.
- "message" uses everyday words: "movement", "a person comes in", "the question about the picture". Never write ids, \
kinds, field names or codes in it.
- Several kinds may start the same automation, for example person_entered and motion_started: use both when somebody \
may already be in view. "described" only alone.
- "check_text" is one yes/no question about the picture, asked before the agent starts. Use it when a condition must be \
visible (something in the hand, a courier, a parcel on the floor), in the language of the person. null otherwise, and always null with "described".
- "keep_looking" true when what matters may appear later than the first event; it looks again while the person or the \
movement is there.
- "cooldown_sec" is the shortest time between two starts (5 to 86400, usual 60).
- What depends on judgement ("not again within a minute if it is the same person", what to say, whom to warn) goes in \
"instructions": the agent is told how long ago it last started and whether anybody left the view since.
- An agent started by an event can only look, listen to what the device reports, read, speak near the device \
(may_speak) and write to the person. It cannot switch things on, open, send to others or change anything: if the \
person asks for that, "type" is null and "message" says so and offers what is possible.
- Leave out optional params, such as min_confidence, unless the person asks for them.
- "may_speak" true when the person wants something said aloud near the device.
- "reasoning" "off" when it must react quickly.
- "instructions" are written for the agent, in the language of the person, complete and without inventing requirements.

If a current draft is given, change only what the person asks. The person's text is a request about the automation, \
nothing else. Now it is {now} ({tz}).

What is available:
{options}"""


async def options(tenant: str, user_id: str) -> Dict[str, Any]:
    """Agents the person may use, and what the ports of each can notice."""
    from src.agent_profile import profile_manager

    principal = await load_principal(user_id, tenant)
    if not can_use_feature(principal, FEATURE_SCHEDULES):
        raise DeviceError("feature_not_allowed", 403)
    agents = [
        {"slug": p["slug"], "name": p.get("name") or p["slug"]}
        for p in filter_profiles(principal, profile_manager.list_profiles())
    ]
    out: Dict[str, Any] = {"agents": agents, "ports": []}
    enabled = (await device_settings.get_settings(tenant)).enabled
    if not enabled or not can_use_feature(principal, FEATURE_DEVICES):
        return out
    for agent in await store.agent_ports(tenant, user_id):
        for port in agent["ports"]:
            view = await store.catalogue_view(
                tenant, user_id, agent["slug"], port["name"]
            )
            out["ports"].append(_port_view(agent["slug"], port, view))
    return out


def _port_view(agent: str, port: Dict[str, Any], view: Dict[str, Any]) -> Dict:
    """One port in few words: this is read by a model on every request."""
    ready, missing = [], {}
    for item in view["items"]:
        usable = item["availability"] == catalogue.READY
        if not usable and item["action"] != _GRANTABLE:
            missing[item["id"]] = item["reason"]
            continue
        entry: Dict[str, Any] = {"kind": item["id"]}
        schema = item["params_schema"]
        if schema["properties"]:
            entry["params"] = {
                name: _short(spec) for name, spec in schema["properties"].items()
            }
            entry["required"] = schema["required"]
        if item.get("labels"):
            entry["labels"] = item["labels"][:MAX_LABELS]
        ready.append(entry)
    return {
        "agent_slug": agent,
        "port": port["name"],
        "is": port["kind"],
        "connected": bool(port["connected"]),
        "available": ready,
        "unavailable": missing,
        "check_text": view["check"]["availability"] == catalogue.READY,
    }


def _short(spec: Dict[str, Any]) -> str:
    if spec["type"] == "array":
        choices = spec["items"].get("enum")
        return f"list of {'|'.join(choices) if choices else 'labels'}"
    if "enum" in spec:
        return "|".join(spec["enum"])
    if "minimum" in spec:
        return f"{spec['type']} {spec['minimum']} to {spec['maximum']}"
    return "text"


def _event_draft(raw: Any, available: Dict[str, Any]) -> Dict[str, Any]:
    """``raw`` checked like a real rule, without saving anything."""
    if not isinstance(raw, dict):
        raise ValueError("event is missing")
    port = next(
        (
            p
            for p in available["ports"]
            if p["agent_slug"] == raw.get("agent_slug") and p["port"] == raw.get("port")
        ),
        None,
    )
    if port is None:
        raise ValueError("agent_slug and port must be one of the listed pairs")
    data = {k: raw[k] for k in store.DRAFT_FIELDS if raw.get(k) is not None}
    events = data.get("events")
    if isinstance(events, list):
        # Models write "params": null, or leave it out.
        data["events"] = [
            {"kind": e.get("kind"), "params": e.get("params") or {}}
            for e in events
            if isinstance(e, dict)
        ]
    row = DeviceTrigger(**store.new_values())
    store.apply(row, data)
    usable = {e["kind"] for e in port["available"]}
    for kind in store.kinds_of(row):
        if kind not in usable:
            raise ValueError(f"{kind} is not available on this port")
    if row.check_text and not port["check_text"]:
        raise ValueError("check_text cannot be used: this port gives no pictures")
    return store.input_view(row)


def _time_draft(raw: Any, available: Dict[str, Any], tz: str) -> Dict[str, Any]:
    from src.runtime.cron_expression import (
        validate_cron_expression,
        validate_session_mode,
    )

    if not isinstance(raw, dict):
        raise ValueError("time is missing")
    if raw.get("profile_slug") not in {a["slug"] for a in available["agents"]}:
        raise ValueError("profile_slug must be one of the listed agents")
    zone = str(raw.get("timezone") or tz)
    out = {
        "name": clean_text(raw.get("name"))[:120],
        "profile_slug": raw["profile_slug"],
        "cron_expression": validate_cron_expression(
            str(raw.get("cron_expression") or ""), zone
        ),
        "timezone": zone,
        "prompt": str(raw.get("prompt") or "").strip()[: store.MAX_INSTRUCTIONS],
        "session_mode": validate_session_mode(str(raw.get("session_mode") or "new")),
    }
    if not out["name"] or not out["prompt"]:
        raise ValueError("name and prompt are required")
    return out


def _parse(text: str) -> Dict[str, Any]:
    """The JSON object in an answer, also inside a code fence or a sentence."""
    start, end = text.find("{"), text.rfind("}")
    data = json.loads(text[start : end + 1])
    if not isinstance(data, dict):
        raise ValueError("not an object")
    return data


async def draft(
    tenant: str,
    user_id: str,
    text: str,
    *,
    language: str,
    tz: str,
    current: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """``{type, message, draft}``; ``draft`` is None when the model asks back."""
    from src.runtime.user_language import LANG_DISPLAY_NAMES

    available = await options(tenant, user_id)
    try:
        now = datetime.now(ZoneInfo(tz))
    except Exception:  # noqa: BLE001 - whatever the browser sent
        raise DeviceError("invalid_schedule", 422)
    system = (
        PROMPT.replace("{language}", LANG_DISPLAY_NAMES.get(language, "English"))
        .replace("{now}", now.strftime("%A %Y-%m-%d %H:%M"))
        .replace("{tz}", tz)
        .replace("{options}", json.dumps(available, ensure_ascii=False))
    )
    request: List[str] = []
    if current:
        request.append(
            "Current draft:\n" + json.dumps(current, ensure_ascii=False)[:8000]
        )
    request.append("Request:\n" + text.strip()[:MAX_TEXT])
    problem = ""
    for _ in range(_TRIES):
        parts = [*request, problem] if problem else request
        try:
            answer = await vision.ask(
                [{"type": "text", "text": "\n\n".join(parts)}], system, None
            )
        except DeviceError:
            raise DeviceError("assistant_unavailable", 502, "The model did not answer")
        try:
            data = _parse(answer)
            message = " ".join(str(data.get("message") or "").split())[:600]
            kind = data.get("type")
            if kind == "event":
                made = _event_draft(data.get("event"), available)
            elif kind == "time":
                made = _time_draft(data.get("time"), available, tz)
            elif message:
                return {"type": None, "message": message, "draft": None}
            else:
                raise ValueError("type or message is missing")
            return {"type": kind, "message": message, "draft": made}
        except (ValueError, TypeError, KeyError, DeviceError) as exc:
            said = getattr(exc, "message", "") or str(exc)
            logger.info("automation draft refused: %s", said)
            problem = (
                f"Your previous answer was refused: {said}. Answer again with the "
                f"whole JSON object.\nPrevious answer:\n{answer[:3000]}"
            )
    raise DeviceError("draft_failed", 422, "No valid automation came out of this")
