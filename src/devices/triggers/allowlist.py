"""What an agent may use in a turn started by a trigger: it observes only.

Anybody can stand in front of a camera holding a written instruction, so the
tools are cut in code (``get_agent``), not by asking the model. Everything not
named here is left out, MCP tools and sub-agents included.
"""

from __future__ import annotations

import copy
from typing import Any, List

OBSERVE = frozenset(
    {
        "device_list",
        "device_look",
        "device_watch",
        "device_read",
        "device_events",
        # Read-only memory search of the person.
        "memory_recall",
    }
)
SPEAK = "device_say"


def restrict_profile(profile: Any) -> Any:
    """``profile`` without what would load other tools (a copy)."""
    out = copy.copy(profile)
    # Not loaded at all: an MCP tool could carry an allowed name.
    out.mcp_servers = []
    out.subagents = []
    return out


def restrict_tools(tools: List[Any], *, may_speak: bool) -> List[Any]:
    allowed = OBSERVE | {SPEAK} if may_speak else OBSERVE
    kept = [t for t in tools if getattr(t, "name", None) in allowed]
    return list({t.name: t for t in kept}.values())
