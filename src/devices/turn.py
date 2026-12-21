"""Per-session facts the device tools need that are not in the tool arguments."""

from __future__ import annotations

from typing import Dict, Optional

from src.runtime.context import get_context

# session_id -> LLM provider slug of the agent built for it (None = default).
_providers: Dict[str, Optional[str]] = {}
_MAX = 5000

# Only a message typed by a person counts as attended. Schedules, automations,
# sub-agents and anything unknown are unattended (fail closed).
ATTENDED_SOURCES = frozenset({"user_input"})


def set_session_provider(session_id: str, provider: Optional[str]) -> None:
    while len(_providers) >= _MAX:
        _providers.pop(next(iter(_providers)))
    _providers[session_id] = provider


def session_provider(session_id: str) -> Optional[str]:
    return _providers.get(session_id)


def turn_is_attended() -> bool:
    return str(get_context().get("message_source") or "") in ATTENDED_SOURCES
