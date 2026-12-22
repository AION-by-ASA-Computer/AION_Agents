"""Spoken turns through the real agent pipeline.

Only the language model is faked: a Haystack ``Agent`` with the real
``device_list`` tool runs inside the real ``AgentPipeline``. Covers what the
fake pipeline of ``test_device_talk.py`` cannot: the node that is speaking
reaching a device tool across tasks and threads, and stopping an answer while
it streams.
"""

from __future__ import annotations

import asyncio
import gc
import logging
import threading
from types import SimpleNamespace
from typing import Any, List, Optional

import pytest
from haystack import component
from haystack.components.agents import Agent
from haystack.dataclasses import ChatMessage, StreamingChunk, ToolCall

from src.devices import talk
from src.test.test_device_talk import (  # noqa: F401 - fixtures
    _final,
    _h,
    _phone,
    _start,
    _until,
    env,
    fakes,
)

ANSWER = "Your phone microphone is connected."


@component
class _Model:
    """Asks for the device list once, then streams the answer word by word."""

    # The pipeline refuses a turn without an endpoint; nothing connects to it.
    api_base_url = "http://llm.invalid/v1"

    def __init__(self) -> None:
        self.endless = False
        self.streaming = threading.Event()
        self.tool_results: List[str] = []

    @component.output_types(replies=List[ChatMessage])
    def run(
        self,
        messages: List[ChatMessage],
        streaming_callback: Optional[Any] = None,
        tools: Optional[Any] = None,
        generation_kwargs: Optional[dict] = None,
    ) -> dict:
        raise AssertionError("the pipeline runs the agent asynchronously")

    @component.output_types(replies=List[ChatMessage])
    async def run_async(
        self,
        messages: List[ChatMessage],
        streaming_callback: Optional[Any] = None,
        tools: Optional[Any] = None,
        generation_kwargs: Optional[dict] = None,
    ) -> dict:
        results = [r.result for m in messages for r in m.tool_call_results]
        if not results:
            call = ToolCall(tool_name="device_list", arguments={}, id="call_1")
            return {"replies": [ChatMessage.from_assistant(tool_calls=[call])]}
        self.tool_results = results
        words = ANSWER.split(" ")
        sent = []
        index = 0
        while index < len(words) or self.endless:
            word = words[index % len(words)] + " "
            sent.append(word)
            if streaming_callback is not None:
                await streaming_callback(StreamingChunk(content=word))
            self.streaming.set()
            await asyncio.sleep(0.02)
            index += 1
        return {"replies": [ChatMessage.from_assistant("".join(sent).strip())]}


@pytest.fixture()
def model(env, fakes, monkeypatch):  # noqa: F811
    """Swap the fake pipeline of ``fakes`` for the real one with a fake model."""
    from src import agent_pipeline
    from src.devices import actions
    from src.runtime import headless_turn
    from src.runtime.native_tools.device_tools import build_device_list_tool

    fake = _Model()
    fake.turns = []

    async def get_agent(profile: str, *, session_id: str, user_id: str, **_kw: Any):
        tool = build_device_list_tool(
            session_id, user_id, SimpleNamespace(slug=profile)
        )
        return Agent(chat_generator=fake, tools=[tool]), profile

    real_list = actions.list_devices

    async def list_devices(turn, *args: Any):
        fake.turns.append(turn)
        return await real_list(turn, *args)

    # No endpoint to ping: the model is in this process.
    monkeypatch.setattr(
        "src.runtime.llm_health.check_llm_connection", lambda *_a: (True, "")
    )
    monkeypatch.setattr(headless_turn, "get_agent", get_agent)
    monkeypatch.setattr(headless_turn, "AgentPipeline", agent_pipeline.AgentPipeline)
    monkeypatch.setattr(actions, "list_devices", list_devices)
    return fake


def test_speaking_node_reaches_the_device_tools(env, model):  # noqa: F811
    node = _phone(env)

    ids = _start(env, node).json()
    body = _final(env, node, ids["turnId"])

    assert body["state"] == "done", body
    assert body["text"] == ANSWER
    (turn,) = model.turns
    assert turn.attended_node == node.node_id
    assert turn.attended_for(node.node_id)
    assert not turn.attended_for("another-node")
    assert '"voice"' in model.tool_results[0]


def test_stop_while_the_answer_streams(env, model, caplog):  # noqa: F811
    """A stop ends the turn and leaves no half-closed generator behind."""
    node = _phone(env)
    model.endless = True
    caplog.set_level(logging.ERROR)
    ids = _start(env, node).json()
    assert model.streaming.wait(10)

    res = env.client.post(f"/v1/devices/talk/{ids['turnId']}/stop", headers=_h(node))
    assert res.status_code == 200, res.text
    _until(lambda: talk._turns[ids["turnId"]].state == "error")

    async def collect() -> None:
        # Run what the loop does with an abandoned async generator.
        for _ in range(3):
            gc.collect()
            await asyncio.sleep(0.1)

    env.call(collect)
    problems = [
        f"{r.name}: {r.getMessage()} {r.exc_info[1] if r.exc_info else ''}"
        for r in caplog.records
        if "GeneratorExit" in str(r.exc_info[1] if r.exc_info else r.getMessage())
        or "asynchronous generator" in r.getMessage()
    ]
    assert problems == []
    # The pipeline reached the end of its turn: what was said so far is saved.
    saved = env.call(_assistant_text, ids["conversationId"])
    assert saved.startswith(ANSWER.split(" ")[0])


async def _assistant_text(conversation_id: str) -> str:
    from sqlalchemy import select

    from src.data.engine import get_async_session_maker
    from src.data.models import Message

    async with get_async_session_maker()() as session:
        rows = await session.execute(
            select(Message.content).where(
                Message.conversation_id == conversation_id, Message.role == "assistant"
            )
        )
        return "".join(r or "" for r in rows.scalars())
