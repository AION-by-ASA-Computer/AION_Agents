"""Graceful end of a turn at the agent step limit (``src/runtime/max_steps_guard.py``).

Covers:
- the last allowed agent step gets ``tool_choice="none"`` and the
  ``MAX_STEPS_PROMPT``, while the tool list, the agent tools and the agent
  state messages are left untouched (loaded tools survive to the next turn);
- side calls without tools are neither counted nor changed;
- the counter is per turn (cleared with the turn runtime);
- ``limit_reason`` recognises the step and tool-call limits only;
- the post-turn summary replaces the diagnostic warning, and its transcript
  carries the tool calls and results as plain text;
- the kill switch ``AION_MAX_STEPS_GRACEFUL=0``.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from haystack.dataclasses import ChatMessage, ToolCall

from src.runtime import max_steps_guard as guard
from src.runtime.turn_compaction import clear_turn_runtime, set_turn_runtime

SID = "max-steps-guard-test"


def _start_turn(max_steps: int, tools=None) -> SimpleNamespace:
    """Bind a fake turn runtime with an agent limited to ``max_steps``."""
    agent = SimpleNamespace(max_agent_steps=max_steps, tools=list(tools or []))
    set_turn_runtime(
        session_id=SID,
        loop=None,
        queue=None,
        stop_event=None,
        agent=agent,
        profile_name="aion_std",
        user_id="tester",
    )
    return agent


@pytest.fixture(autouse=True)
def _cleanup(monkeypatch):
    monkeypatch.delenv("AION_MAX_STEPS_GRACEFUL", raising=False)
    yield
    clear_turn_runtime(SID)


def test_last_step_forbids_tools_without_detaching_them():
    """Steps 1..cap-1 pass through; the cap-th call gets tool_choice=none and
    the closing prompt on a copy of the messages. Tools stay in the request
    and on the agent, so the next question keeps every loaded tool."""
    tools = ["tool_search", "web_fetch_page", "sandbox_run_python_file"]
    agent = _start_turn(3, tools)
    history = [ChatMessage.from_user("Fai un excel")]
    for _ in range(2):
        msgs, gk = guard.apply_final_step_guard(history, {"temperature": 0.2}, tools)
        assert msgs is history and gk == {"temperature": 0.2}

    msgs, gk = guard.apply_final_step_guard(history, {"temperature": 0.2}, tools)
    assert gk == {"temperature": 0.2, "tool_choice": "none"}
    assert len(msgs) == 2 and "MAXIMUM STEPS REACHED" in (msgs[-1].text or "")
    # The agent state / history and the tool lists are untouched.
    assert len(history) == 1
    assert agent.tools == tools and tools == [
        "tool_search",
        "web_fetch_page",
        "sandbox_run_python_file",
    ]
    assert guard.agent_llm_calls() == 3


def test_calls_without_tools_are_ignored_and_counter_is_per_turn():
    """Side calls (no tools) are not agent steps; a new turn starts from 0."""
    _start_turn(1)
    history = [ChatMessage.from_user("x")]
    msgs, gk = guard.apply_final_step_guard(history, None, None)
    assert msgs is history and gk is None and guard.agent_llm_calls() == 0

    msgs, gk = guard.apply_final_step_guard(history, None, ["t"])
    assert gk == {"tool_choice": "none"}
    clear_turn_runtime(SID)
    _start_turn(5)
    assert guard.agent_llm_calls() == 0


def test_kill_switch_keeps_old_behaviour(monkeypatch):
    """AION_MAX_STEPS_GRACEFUL=0: no guard, no limit summary."""
    monkeypatch.setenv("AION_MAX_STEPS_GRACEFUL", "0")
    _start_turn(1)
    history = [ChatMessage.from_user("x")]
    assert guard.apply_final_step_guard(history, None, ["t"]) == (history, None)
    assert (
        guard.limit_reason(stop_reason="completed", llm_steps=1, max_agent_steps=1)
        is None
    )


def test_limit_reason():
    """Steps exhausted on a silent end, or the tool-call guard; nothing else."""
    assert (
        guard.limit_reason(stop_reason="completed", llm_steps=5, max_agent_steps=5)
        == "steps"
    )
    assert (
        guard.limit_reason(stop_reason="completed", llm_steps=4, max_agent_steps=5)
        is None
    )
    assert (
        guard.limit_reason(
            stop_reason="tool_calls_limit", llm_steps=2, max_agent_steps=5
        )
        == "tool_calls"
    )
    assert (
        guard.limit_reason(stop_reason="user_cancelled", llm_steps=5, max_agent_steps=5)
        is None
    )
    assert (
        guard.limit_reason(stop_reason="doom_loop", llm_steps=5, max_agent_steps=5)
        is None
    )


def _turn_messages():
    """Assistant tool call + its result, as Haystack returns them."""
    call = ToolCall(
        tool_name="sandbox_run_python_file",
        arguments={"relative_path": "workspace/a.py"},
    )
    return [
        ChatMessage.from_assistant("Scrivo lo script", tool_calls=[call]),
        ChatMessage.from_tool("Traceback: KeyError 'temp'", origin=call, error=True),
    ]


def test_transcript_is_plain_text_with_calls_and_results():
    text = guard.build_turn_transcript(_turn_messages())
    assert "[tool call] sandbox_run_python_file" in text
    assert "[tool result (ERROR)] sandbox_run_python_file: Traceback" in text
    assert "[assistant note] Scrivo lo script" in text


class _FakeGenerator:
    """Records the summary call and answers with a fixed text."""

    def __init__(
        self, reply: str = "Sono arrivato fin qui, ma ho raggiunto il limite."
    ):
        self.reply = reply
        self.calls = []

    async def run_async(self, messages):
        self.calls.append(messages)
        return {"replies": [ChatMessage.from_assistant(self.reply)]}


@pytest.mark.anyio
async def test_post_turn_summary_replaces_warning():
    """Steps exhausted without text: the extra call (no tools, plain-text
    transcript) becomes the answer and no warning chunk is sent."""
    from src.runtime.turn.post_turn import finalize_turn_outcome

    gen = _FakeGenerator()
    agent = SimpleNamespace(max_agent_steps=5, chat_generator=gen)
    # Five agent calls in this turn: the step limit is used up.
    _start_turn(5)
    for _ in range(5):
        guard.apply_final_step_guard([], None, ["t"])
    final_text, chunk = await finalize_turn_outcome(
        session_id=SID,
        profile_name="aion_std",
        stop_reason="completed",
        final_text="",
        full_reasoning="",
        tool_calls=5,
        tool_events=10,
        turn_new_messages=_turn_messages(),
        turn_context_stats={},
        agent=agent,
        pending_db_steps=[],
        timeline_builder=None,
        user_request="Fai un excel del meteo",
    )
    assert final_text == gen.reply
    assert chunk is None
    sent = gen.calls[-1]
    assert "Fai un excel del meteo" in (sent[1].text or "")
    assert "sandbox_run_python_file" in (sent[1].text or "")


@pytest.mark.anyio
async def test_post_turn_keeps_warning_when_summary_fails():
    """Summary call fails: the step-limit warning names the limit."""
    from src.runtime.turn.post_turn import finalize_turn_outcome

    class _Broken:
        async def run_async(self, messages):
            raise RuntimeError("llm down")

    agent = SimpleNamespace(max_agent_steps=2, chat_generator=_Broken())
    _start_turn(2)
    guard.apply_final_step_guard([], None, ["t"])
    guard.apply_final_step_guard([], None, ["t"])
    final_text, chunk = await finalize_turn_outcome(
        session_id=SID,
        profile_name="aion_std",
        stop_reason="completed",
        final_text="",
        full_reasoning="",
        tool_calls=2,
        tool_events=4,
        turn_new_messages=_turn_messages(),
        turn_context_stats={},
        agent=agent,
        pending_db_steps=[],
        timeline_builder=None,
    )
    assert chunk["code"] == "step_limit_no_answer"
    assert "2/2" in final_text


def test_next_agent_step_numbers_tool_calls_even_with_kill_switch(monkeypatch):
    """The "step N" label (llm_step SSE event) reads the agent-step counter:
    it numbers only calls with tools and keeps counting when the graceful
    guard is turned off."""
    monkeypatch.setenv("AION_MAX_STEPS_GRACEFUL", "0")
    _start_turn(5)
    history = [ChatMessage.from_user("x")]
    assert guard.next_agent_step(None) is None
    assert guard.next_agent_step(["t"]) == 1
    guard.apply_final_step_guard(history, None, ["t"])
    assert guard.next_agent_step(["t"]) == 2
    clear_turn_runtime(SID)
    assert guard.next_agent_step(["t"]) is None
