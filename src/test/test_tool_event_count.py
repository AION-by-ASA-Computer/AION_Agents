"""Tests for ToolInvocationCounter, the counter behind the max_tool_events guard.

Covers the rule that one tool call counts once whatever the number of bus
events it emits (request_sync, tool_start, tool_end/tool_error, charts, plan
sidebar refreshes), and that calls refused before starting still count.
"""

from src.runtime.stream.tool_event_count import ToolInvocationCounter


def test_mcp_call_counts_once():
    """request_sync + tool_start + tool_end of one MCP call count as 1."""
    c = ToolInvocationCounter()
    c.observe({"type": "request_sync", "tool_name": "run"})
    c.observe({"type": "tool_start", "id": "a", "name": "run"})
    c.observe({"type": "chart", "id": "ch1", "tool_call_id": "a"})
    c.observe({"type": "tool_end", "id": "a", "name": "run"})
    assert c.count == 1


def test_started_call_ending_in_error_counts_once():
    """A started call that fails is still one invocation."""
    c = ToolInvocationCounter()
    c.observe({"type": "tool_start", "id": "a"})
    c.observe({"type": "tool_error", "id": "a"})
    assert c.count == 1


def test_error_without_start_counts():
    """A call refused before tool_start (dedupe, settlement) counts once."""
    c = ToolInvocationCounter()
    assert c.observe({"type": "tool_error", "id": "x", "name": "write"}) is True
    assert c.count == 1


def test_non_invocation_events_ignored():
    """Plan refreshes, sync signals and garbage never count."""
    c = ToolInvocationCounter()
    for evt in (
        {"type": "orchestration_plan_pending"},
        {"type": "request_sync"},
        {"type": "subagent_step"},
        None,
        "not-a-dict",
    ):
        assert c.observe(evt) is False
    assert c.count == 0


def test_many_calls_match_call_count():
    """Twenty MCP calls give a count of twenty, not sixty."""
    c = ToolInvocationCounter()
    for i in range(20):
        c.observe({"type": "request_sync"})
        c.observe({"type": "tool_start", "id": f"c{i}"})
        c.observe({"type": "tool_end", "id": f"c{i}"})
    assert c.count == 20
