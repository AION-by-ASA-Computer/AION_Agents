"""Built-in MCP server ``automations``: agents create automations on events.

In-process, like ``orchestration`` (``type: in_process`` in the MCP registry):
an agent has these tools when its profile lists the server. Automations at a
time have their own tools (``src/runtime/cron_tools.py``). They act as the person
who is chatting, with that person's rights, through the same checks as the form
(``src/devices/triggers/store.py``). Changes need a person in the chat: what a
camera shows or a schedule starts must not be able to create new automations.
"""

from __future__ import annotations

import json
from typing import Any, Awaitable, Callable, Dict, List, Optional

from haystack.tools import Tool

from src.devices import settings as device_settings
from src.devices import turn as device_turn
from src.devices.errors import DeviceError
from src.devices.triggers import store
from src.runtime.native_tool_events import (
    emit_tool_end,
    emit_tool_error,
    emit_tool_start,
)
from src.runtime.tool_cancel import run_on_loop

AUTOMATIONS_BUILTIN_SERVER = "automations"
AUTOMATIONS_TOOL_NAMES = (
    "automation_options",
    "save_event_automation",
    "manage_event_automation",
)
_TIMEOUT_SEC = 60
_READ_ONLY = ("list", "history")


async def _person(user_id: str) -> str:
    from src.access.principal import resolve_user_row_id

    row_id = await resolve_user_row_id(user_id, "default")
    if not row_id:
        raise DeviceError("user_not_active", 403)
    return row_id


def _brief(view: Dict[str, Any]) -> Dict[str, Any]:
    """An automation as the agent needs it to talk about it."""
    keep = ("id", "name", "enabled", "pause_reason", *store.DRAFT_FIELDS)
    out = {k: view[k] for k in keep if view.get(k) is not None}
    last = view.get("last_run")
    if last:
        out["last_run"] = {k: last[k] for k in ("outcome", "reason", "started_at")}
    return out


async def _save(user_id: str, args: Dict[str, Any]) -> Dict[str, Any]:
    tenant = device_settings.tenant_id()
    await device_settings.require_enabled(tenant)
    person = await _person(user_id)
    grant = bool(args.pop("allow_device_events", False))
    automation_id = args.pop("automation_id", None)
    data = {k: v for k, v in args.items() if v is not None}
    actor = f"agent:{user_id}"
    try:
        if automation_id:
            row = await store.update(
                tenant, person, automation_id, data, grant_events=grant, actor=actor
            )
        else:
            row = await store.create(
                tenant, person, data, grant_events=grant, actor=actor
            )
    except DeviceError as exc:
        if exc.code != "event_grant_required":
            raise
        raise DeviceError(
            exc.code,
            exc.status,
            "The person's device is not allowed to report this yet. Ask them; "
            "only after a clear yes, call again with allow_device_events=true.",
        )
    return {"automation": _brief(await store.view(row))}


async def _manage(
    user_id: str, action: str, automation_id: Optional[str]
) -> Dict[str, Any]:
    from src.devices.triggers.engine import engine

    tenant = device_settings.tenant_id()
    person = await _person(user_id)
    if action == "list":
        return {
            "automations": [_brief(v) for v in await store.list_own(tenant, person)]
        }
    if not automation_id:
        raise DeviceError("trigger_not_found", 404, "automation_id is required")
    actor = f"agent:{user_id}"
    row = await store.get_own(tenant, person, automation_id)
    if action == "history":
        return {"runs": await store.runs(row.id, 15)}
    if action in ("pause", "resume"):
        row = await store.set_enabled(
            tenant, person, row.id, action == "resume", actor=actor
        )
        return {"automation": _brief(await store.view(row))}
    if action == "delete":
        await store.remove(tenant, person, row.id, actor=actor)
        return {"deleted": row.id}
    if action == "test":
        await device_settings.require_enabled(tenant)
        await store.principal_of(person, tenant)
        await engine.test(row)
        return {"started": row.id, "note": "It runs now; see action=history."}
    raise DeviceError("unknown_action", 422, "Unknown action")


def build_automation_tools(session_id: str, user_id: str) -> List[Tool]:
    """The three tools for one chat of one person."""

    def run(
        name: str,
        inp: Dict[str, Any],
        work: Callable[[], Awaitable[Dict[str, Any]]],
        *,
        changes: bool,
    ) -> str:
        from src.main import _GLOBAL_LOOP

        call_id = emit_tool_start(session_id, name, inp)
        try:
            if changes and not (
                device_turn.turn_is_attended() or device_turn.attended_node()
            ):
                raise DeviceError(
                    "needs_person",
                    403,
                    "Automations are only changed while a person is in the chat",
                )
            if _GLOBAL_LOOP is None:
                raise RuntimeError("No event loop for automation tools")
            result = {"ok": True, **run_on_loop(work(), _GLOBAL_LOOP, _TIMEOUT_SEC)}
        except DeviceError as exc:
            result = {
                "ok": False,
                "error": exc.code,
                "message": exc.message,
                **exc.detail,
            }
        except Exception as exc:  # noqa: BLE001 - surfaced by the tool invoker
            emit_tool_error(session_id, name, call_id, str(exc))
            raise
        out = json.dumps(result, ensure_ascii=False)
        emit_tool_end(session_id, name, call_id, out[:24000])
        return out

    def automation_options() -> str:
        async def work() -> Dict[str, Any]:
            from src.devices.triggers import assistant

            return await assistant.options(
                device_settings.tenant_id(), await _person(user_id)
            )

        return run("automation_options", {}, work, changes=False)

    def save_event_automation(**args: Any) -> str:
        return run(
            "save_event_automation",
            dict(args),
            lambda: _save(user_id, dict(args)),
            changes=True,
        )

    def manage_event_automation(
        action: str, automation_id: Optional[str] = None
    ) -> str:
        return run(
            "manage_event_automation",
            {"action": action, "automation_id": automation_id},
            lambda: _manage(user_id, action, automation_id),
            changes=action not in _READ_ONLY,
        )

    text = {"type": "string"}
    flag = {"type": "boolean"}
    return [
        Tool(
            name="automation_options",
            description=(
                "What the person can automate: agents, device ports (cameras, "
                "microphones, sensors) and the events each port can notice, with "
                "their parameters. Call it before save_event_automation."
            ),
            parameters={"type": "object", "properties": {}},
            function=automation_options,
        ),
        Tool(
            name="save_event_automation",
            description=(
                "Create an automation that starts an agent when a device notices "
                "something, or change one (automation_id and only what changes). "
                "For automations at a time use create_scheduled_job. Say what you "
                "are about to create and get the person's agreement first."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "automation_id": {**text, "description": "Only to change one."},
                    "name": text,
                    "agent_slug": text,
                    "port": text,
                    "events": {
                        "type": "array",
                        "minItems": 1,
                        "maxItems": store.MAX_EVENTS,
                        "description": "Any of them starts it, e.g. person_entered "
                        "and motion_started. 'described' only alone.",
                        "items": {
                            "type": "object",
                            "properties": {"kind": text, "params": {"type": "object"}},
                            "required": ["kind"],
                        },
                    },
                    "check_text": {
                        **text,
                        "description": "One yes/no question about the picture, asked "
                        "before the agent starts, e.g. 'Is the person holding "
                        "something?'. Empty for none.",
                    },
                    "keep_looking": {
                        **flag,
                        "description": "Look again while the person or the movement "
                        "is there, instead of only at the first moment.",
                    },
                    "instructions": {
                        **text,
                        "description": "For the agent that will run: what to do and "
                        "when not to. It is told how long ago it last ran and "
                        "whether anybody left the view since.",
                    },
                    "cooldown_sec": {
                        "type": "integer",
                        "description": "Shortest time between two starts, 5 to 86400 "
                        "(default 60).",
                    },
                    "max_runs_per_hour": {"type": "integer"},
                    "reasoning": {
                        **text,
                        "enum": list(store.REASONING),
                        "description": "'off' to react quickly. Omit for the "
                        "agent's own level.",
                    },
                    "may_speak": {
                        **flag,
                        "description": "The agent may speak through the device.",
                    },
                    "session_mode": {**text, "enum": list(store.SESSION_MODES)},
                    "schedule": {
                        "type": "object",
                        "description": "Only in these hours: {days: [1-7, 1 is "
                        "Monday], from: 'HH:MM', to: 'HH:MM', tz}.",
                    },
                    "deliver": {
                        "type": "object",
                        "properties": {"telegram": flag, "email": flag},
                        "description": "Copies of the answer; the chat always has it.",
                    },
                    "allow_device_events": {
                        **flag,
                        "description": "Only after the person said yes to letting "
                        "their device report these events.",
                    },
                },
            },
            function=save_event_automation,
        ),
        Tool(
            name="manage_event_automation",
            description=(
                "List the person's automations on events, read what one did "
                "(history), pause, resume, test or delete it. Delete only when the "
                "person asked for it."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "action": {
                        **text,
                        "enum": [
                            "list",
                            "history",
                            "pause",
                            "resume",
                            "test",
                            "delete",
                        ],
                    },
                    "automation_id": text,
                },
                "required": ["action"],
            },
            function=manage_event_automation,
        ),
    ]
