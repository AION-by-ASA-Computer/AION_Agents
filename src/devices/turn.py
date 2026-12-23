"""Per-session facts the device tools need that are not in the tool arguments."""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from typing import Dict, Iterator, Optional

from src.runtime.context import get_context

# session_id -> LLM provider slug of the agent built for it (None = default).
_providers: Dict[str, Optional[str]] = {}
_MAX = 5000

# Only a message typed by a person counts as attended. Schedules, automations,
# sub-agents and anything unknown are unattended (fail closed).
ATTENDED_SOURCES = frozenset({"user_input"})

# ``message_source`` of a turn spoken into a paired node ("talk to the agent").
# It is attended only for the devices of that node, see ``attended_node``.
DEVICE_VOICE = "device_voice"
_voice_node: ContextVar[Optional[str]] = ContextVar("aion_voice_node", default=None)

# ``message_source`` of a turn started by a device trigger: never attended.
DEVICE_TRIGGER = "device_trigger"
_may_speak: ContextVar[bool] = ContextVar("aion_trigger_may_speak", default=False)


@contextmanager
def trigger_turn(*, may_speak: bool) -> Iterator[None]:
    """Run the enclosed turn with the choices of its trigger."""
    token = _may_speak.set(may_speak)
    try:
        yield
    finally:
        _may_speak.reset(token)


def trigger_may_speak() -> bool:
    return _may_speak.get()


def set_session_provider(session_id: str, provider: Optional[str]) -> None:
    while len(_providers) >= _MAX:
        _providers.pop(next(iter(_providers)))
    _providers[session_id] = provider


def session_provider(session_id: str) -> Optional[str]:
    return _providers.get(session_id)


@contextmanager
def voice_turn(node_id: str) -> Iterator[None]:
    """Run the enclosed turn as spoken into ``node_id``. The value follows the
    tasks and tool threads started inside, and nothing else."""
    token = _voice_node.set(node_id)
    try:
        yield
    finally:
        _voice_node.reset(token)


def attended_node() -> Optional[str]:
    """Node whose holder is present in this turn, if it was spoken into one.

    The message source is checked too: a sub-agent started by such a turn
    inherits the context but is not attended.
    """
    if str(get_context().get("message_source") or "") != DEVICE_VOICE:
        return None
    return _voice_node.get()


def turn_is_attended() -> bool:
    return str(get_context().get("message_source") or "") in ATTENDED_SOURCES
