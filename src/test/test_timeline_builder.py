"""Tests for TimelineBuilder outcome / error segments."""

from __future__ import annotations

from src.runtime.timeline_builder import TimelineBuilder


def test_timeline_builder_turn_outcome_warning_segment():
    tb = TimelineBuilder()
    tb.apply_chunk(
        {
            "type": "turn_outcome",
            "code": "reasoning_budget_no_answer",
            "message": "Interrotto: reasoning oltre soglia.",
            "details": {"reasoning_effort": "min"},
        }
    )
    segs = tb.to_list()
    assert len(segs) == 1
    assert segs[0]["kind"] == "status"
    assert segs[0]["tone"] == "warning"
    assert segs[0]["outcomeCode"] == "reasoning_budget_no_answer"


def test_timeline_builder_error_as_warning_status():
    tb = TimelineBuilder()
    tb.apply_chunk({"type": "error", "content": "Hard-stop reasoning guard"})
    segs = tb.to_list()
    assert len(segs) == 1
    assert segs[0]["kind"] == "status"
    assert segs[0]["tone"] == "warning"


def test_timeline_builder_stamps_agent_step_on_segments():
    """``llm_step`` events number the agent steps: reasoning, parallel tool
    calls and text record ``llmStep`` (chat-ui "step N" label), reasoning of
    two different steps is never merged, tool_end keeps the start step."""
    tb = TimelineBuilder()
    tb.apply_chunk({"type": "llm_step", "step": 1})
    tb.apply_chunk({"type": "reasoning", "reasoning": "plan "})
    tb.apply_chunk({"type": "reasoning", "reasoning": "more"})
    for tid in ("a", "b"):  # two parallel calls of the same step
        tb.apply_chunk(
            {
                "type": "tool_event",
                "event": {"type": "tool_start", "id": tid, "name": "t"},
            }
        )
    tb.apply_chunk({"type": "llm_step", "step": 2})
    tb.apply_chunk({"type": "reasoning", "reasoning": "next"})
    tb.apply_chunk(
        {
            "type": "tool_event",
            "event": {"type": "tool_end", "id": "a", "name": "t", "output": "ok"},
        }
    )
    tb.apply_chunk({"type": "token", "content": "Done."})

    segs = tb.to_list()
    assert [(s["kind"], s.get("llmStep")) for s in segs] == [
        ("reasoning", 1),
        ("tool", 1),
        ("tool", 1),
        ("reasoning", 2),
        ("text", 2),
    ]
    assert segs[0]["content"] == "plan more"
    assert segs[1]["status"] == "done"


def test_timeline_builder_without_llm_step_has_no_step_field():
    """Streams without ``llm_step`` (side calls, old backends) keep the old shape."""
    tb = TimelineBuilder()
    tb.apply_chunk({"type": "reasoning", "reasoning": "r"})
    tb.apply_chunk({"type": "token", "content": "t"})
    assert all("llmStep" not in s for s in tb.to_list())
