"""Count tool invocations for the per-turn "tool events" guard.

The stream loop (``src/runtime/stream/loop.py`` and the legacy inline loop in
``src/agent_pipeline.py``) stops a turn when it exceeds ``max_tool_events``
(``AION_TOOL_EVENTS_MAX_PER_TURN``, "Eventi tool massimi" in chat-ui). The bus
``tool_event_bus`` carries several events for one tool call: an internal
``request_sync`` before every MCP call, then ``tool_start`` and
``tool_end``/``tool_error``, plus sidebar refreshes such as
``orchestration_plan_pending``. Counting every one of them made the limit hit
after about a third of the configured value, so turns with many tools were cut
right after a tool, without a final answer.

This counter makes the guard count **one unit per tool invocation**: each
``tool_start`` counts once, and a ``tool_end``/``tool_error`` counts only when
no ``tool_start`` was seen for its call id (calls rejected before they start,
e.g. duplicate mutating calls or settlement errors in ``src/main.py``). Every
other event type is ignored.
"""

from __future__ import annotations

from typing import Any, Dict, Optional, Set

# Event types that close a tool call; they count only for calls never started.
_CLOSING_TYPES = frozenset({"tool_end", "tool_error"})


class ToolInvocationCounter:
    """Per-turn counter of tool invocations seen on the tool event stream.

    One instance lives for one turn (created with the stream loop state).
    ``count`` is the value compared against ``max_tool_events``.
    """

    def __init__(self) -> None:
        self.count: int = 0
        # Call ids already counted through their tool_start, so the matching
        # tool_end / tool_error is not counted a second time.
        self._started_ids: Set[str] = set()

    def observe(self, event: Optional[Dict[str, Any]]) -> bool:
        """Record one bus event; return True when it starts a new invocation.

        Side effect: increments ``count`` when the event counts.
        """
        if not isinstance(event, dict):
            return False
        etype = event.get("type")
        call_id = event.get("id")
        if etype == "tool_start":
            if call_id:
                self._started_ids.add(str(call_id))
            self.count += 1
            return True
        if etype in _CLOSING_TYPES:
            # Closing event of a call already counted at its start.
            if call_id and str(call_id) in self._started_ids:
                return False
            # Call refused before tool_start: still an invocation attempt.
            self.count += 1
            return True
        # request_sync, chart, plan sidebar refreshes, ...: not invocations.
        return False
