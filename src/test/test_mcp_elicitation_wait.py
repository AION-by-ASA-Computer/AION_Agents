"""MCP approval wait registry (src/runtime/elicitation_wait_registry.py).

Covers the chat side of form elicitation: the pending card event, answers
checked against owner and offered choices, timeout -> cancel, one card per
tool and batch (coalescing + short reuse), and that the timeline keeps only a
small outcome segment accepted by the SSE schema.
"""

from __future__ import annotations

import asyncio
from typing import Any, Dict, List

import pytest

from src.api.v1.sse_schema import chat_stream_event_adapter
from src.mcp_native_http import ElicitationPrompt
from src.runtime import elicitation_wait_registry as reg
from src.runtime.timeline_builder import TimelineBuilder

PROMPT = ElicitationPrompt(
    server_name="gmail",
    tool_name="get_thread",
    request_key="approval_choice",
    field="approval_choice",
    title="Allow?",
    message="**Read 5 emails**",
    options=(("ALLOW_ONCE", "Allow once"), ("DENY_ONCE", "Don't allow")),
)


@pytest.fixture
def events(monkeypatch) -> List[Dict[str, Any]]:
    """Capture events instead of pushing them on the tool event bus."""
    captured: List[Dict[str, Any]] = []
    monkeypatch.setattr(reg, "_emit", lambda sid, evt: captured.append(evt))
    # Fresh coalescing / reuse state for every test.
    monkeypatch.setattr(reg, "_inflight", {})
    monkeypatch.setattr(reg, "_recent", {})
    monkeypatch.setattr(reg, "_POLL_SEC", 0.01)
    # In-process store: tests must not depend on the Redis of the local .env.
    from src.runtime.redis_client import _LocalFallback

    store = _LocalFallback()
    monkeypatch.setattr(reg, "get_redis", lambda: store)
    return captured


async def _pending_id(events: List[Dict[str, Any]]) -> str:
    for _ in range(200):
        if events:
            return events[0]["id"]
        await asyncio.sleep(0.01)
    raise AssertionError("no mcp_elicitation event")


@pytest.mark.anyio
async def test_answer_resumes_waiting_call(events):
    """The owner's valid choice is returned to the transport and a resolved event follows."""
    task = asyncio.create_task(
        reg.request_user_choice(
            PROMPT, session_id="conv-1", user_id="alice", timeout_sec=10
        )
    )
    eid = await _pending_id(events)
    assert events[0]["type"] == "mcp_elicitation"
    assert events[0]["options"][0] == {"value": "ALLOW_ONCE", "label": "Allow once"}

    res = await reg.resolve_elicitation(
        eid, session_id="conv-1", user_id="alice", action="accept", value="ALLOW_ONCE"
    )
    assert res == {"ok": True}
    answer = await task
    assert (answer.action, answer.value) == ("accept", "ALLOW_ONCE")
    assert events[-1] == {
        "type": "mcp_elicitation_resolved",
        "id": eid,
        "status": "answered",
        "choice": "ALLOW_ONCE",
        "choice_label": "Allow once",
    }
    # A second click is refused.
    again = await reg.resolve_elicitation(
        eid, session_id="conv-1", user_id="alice", action="accept", value="ALLOW_ONCE"
    )
    assert again["error"] == "already_answered"


@pytest.mark.anyio
async def test_other_user_or_unoffered_choice_is_rejected(events):
    """Answers are bound to conversation + user and to the choices the server offered."""
    task = asyncio.create_task(
        reg.request_user_choice(
            PROMPT, session_id="conv-2", user_id="alice", timeout_sec=10
        )
    )
    eid = await _pending_id(events)
    wrong_user = await reg.resolve_elicitation(
        eid, session_id="conv-2", user_id="mallory", action="accept", value="ALLOW_ONCE"
    )
    assert wrong_user["error"] == "not_found"
    invented = await reg.resolve_elicitation(
        eid,
        session_id="conv-2",
        user_id="alice",
        action="accept",
        value="ALLOW_TOOL_ALWAYS",
    )
    assert invented["error"] == "invalid_choice"
    await reg.resolve_elicitation(
        eid, session_id="conv-2", user_id="alice", action="decline"
    )
    answer = await task
    assert answer.action == "decline"


@pytest.mark.anyio
async def test_timeout_cancels(events, monkeypatch):
    """Nobody answers: the call gets ``cancel`` and a late click sees ``expired``."""
    answer = await reg.request_user_choice(
        PROMPT, session_id="conv-3", user_id="alice", timeout_sec=0.05
    )
    assert answer.action == "cancel"
    assert events[-1]["status"] == "expired"
    late = await reg.resolve_elicitation(
        events[0]["id"],
        session_id="conv-3",
        user_id="alice",
        action="accept",
        value="ALLOW_ONCE",
    )
    assert late["error"] == "expired"


def test_no_handler_without_chat_session():
    """Warm-up / bootstrap sessions cannot show cards."""
    assert reg.make_chat_elicitation_handler(session_id="", user_id="a") is None
    assert (
        reg.make_chat_elicitation_handler(session_id="__bootstrap__", user_id="a")
        is None
    )
    assert reg.make_chat_elicitation_handler(session_id="conv", user_id="a") is not None


@pytest.mark.anyio
async def test_parallel_calls_share_one_card_and_next_batch_reuses_it(events):
    """4 parallel get_thread calls -> 1 card; a 5th call right after is not asked."""
    tasks = [
        asyncio.create_task(
            reg.request_user_choice(
                PROMPT, session_id="conv-5", user_id="alice", timeout_sec=10
            )
        )
        for _ in range(4)
    ]
    eid = await _pending_id(events)
    await asyncio.sleep(0.05)
    assert [e["type"] for e in events] == ["mcp_elicitation"]
    await reg.resolve_elicitation(
        eid, session_id="conv-5", user_id="alice", action="accept", value="ALLOW_ONCE"
    )
    answers = await asyncio.gather(*tasks)
    assert {(a.action, a.value) for a in answers} == {("accept", "ALLOW_ONCE")}
    fifth = await reg.request_user_choice(
        PROMPT, session_id="conv-5", user_id="alice", timeout_sec=10
    )
    assert fifth.value == "ALLOW_ONCE"
    assert sum(e["type"] == "mcp_elicitation" for e in events) == 1
    # Another conversation is still asked.
    other = asyncio.create_task(
        reg.request_user_choice(
            PROMPT, session_id="conv-6", user_id="alice", timeout_sec=0.05
        )
    )
    await other
    assert sum(e["type"] == "mcp_elicitation" for e in events) == 2


@pytest.mark.anyio
async def test_reuse_window_zero_and_timeout_are_not_reused(events, monkeypatch):
    """AION_MCP_ELICITATION_REUSE_SEC=0 disables reuse; an expired card is never reused."""
    monkeypatch.setenv("AION_MCP_ELICITATION_REUSE_SEC", "0")
    first = await reg.request_user_choice(
        PROMPT, session_id="c7", user_id="a", timeout_sec=0.05
    )
    assert first.action == "cancel"
    second = await reg.request_user_choice(
        PROMPT, session_id="c7", user_id="a", timeout_sec=0.05
    )
    assert second.action == "cancel"
    assert sum(e["type"] == "mcp_elicitation" for e in events) == 2
    # "Always" answers are kept even with the short window disabled.
    reg._remember(
        reg._answer_key(PROMPT, "c8", "a"),
        reg.ElicitationAnswer("accept", "ALLOW_ONCE"),
    )
    assert reg._reusable_answer(reg._answer_key(PROMPT, "c8", "a"), PROMPT) is None


def test_events_persist_outcome_and_match_schema():
    """The timeline keeps a small outcome segment (no message); the SSE contract accepts the events."""
    pending = {
        "type": "tool_event",
        "event": {
            "type": "mcp_elicitation",
            "id": "e1",
            "server": "gmail",
            "tool_name": "get_thread",
            "field": "approval_choice",
            "options": [{"value": "ALLOW_ONCE", "label": "Allow once"}],
        },
    }
    resolved = {
        "type": "tool_event",
        "event": {
            "type": "mcp_elicitation_resolved",
            "id": "e1",
            "status": "answered",
            "choice": "ALLOW_ONCE",
            "choice_label": "Allow once",
        },
    }
    tb = TimelineBuilder()
    tb.apply_chunk(pending)
    tb.apply_chunk(resolved)
    assert tb.to_list() == [
        {
            "kind": "elicitation",
            "id": "e1",
            "server": "gmail",
            "toolName": "get_thread",
            "options": [],
            "status": "answered",
            "choice": "ALLOW_ONCE",
            "choiceLabel": "Allow once",
        }
    ]
    chat_stream_event_adapter.validate_python(pending)
    chat_stream_event_adapter.validate_python(resolved)
