"""A chat turn with the real AgentPipeline, Agent and ToolInvoker, fake model.

Used by ``test_turn_cancel.py`` and ``test_device_turn_cancel.py`` to press
Stop while a tool is running and watch whether the event loop keeps serving.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any, Callable, List

from haystack import component
from haystack.dataclasses import ChatMessage, StreamingChunk, ToolCall
from haystack.tools import Tool

import src.main  # noqa: F401 - applies the Haystack adaptations
from src.agent_pipeline import AgentPipeline
from src.runtime.aion_agent import create_aion_agent
from src.runtime.redis_client import redis_set_stream_cancel

#: A user message containing this makes the fake model call the tool.
CALL = "use the tool"


@component
class ScriptedModel:
    """Calls ``tool`` once when asked to, otherwise answers ``all good``."""

    def __init__(self, tool: str, arguments: dict):
        self.tool = tool
        self.arguments = arguments
        # The pipeline checks a URL before every turn; nothing is ever called.
        self.api_base_url = "http://model.invalid/v1"

    def _reply(self, messages: List[ChatMessage]) -> ChatMessage:
        last = messages[-1]
        if last.tool_call_result is None and CALL in (last.text or ""):
            call = ToolCall(tool_name=self.tool, arguments=self.arguments, id="c1")
            return ChatMessage.from_assistant(tool_calls=[call])
        return ChatMessage.from_assistant("all good")

    @component.output_types(replies=list[ChatMessage])
    def run(
        self, messages: list[ChatMessage], tools=None, streaming_callback=None, **_
    ):
        return {"replies": [self._reply(messages)]}

    @component.output_types(replies=list[ChatMessage])
    async def run_async(
        self, messages: list[ChatMessage], tools=None, streaming_callback=None, **_
    ):
        reply = self._reply(messages)
        if reply.text and streaming_callback:
            await streaming_callback(StreamingChunk(content=reply.text))
        return {"replies": [reply]}


def make_pipeline(
    monkeypatch, tool: Tool, session_id: str, arguments: dict | None = None
):
    monkeypatch.setattr(
        "src.runtime.llm_health.check_llm_connection", lambda *_: (True, "")
    )
    agent = create_aion_agent(
        chat_generator=ScriptedModel(tool.name, arguments or {}), tools=[tool]
    )
    return AgentPipeline(agent=agent, session_id=session_id, profile_name="aion_std")


async def _consume(pipeline, message: str) -> str:
    return "".join([repr(chunk) async for chunk in pipeline.run_stream(message)])


async def stop_during_tool(
    pipeline, running: Callable[[], Any], *, stop=None
) -> tuple[float, str]:
    """Start a turn, stop it once ``running()``, then run a second turn.

    ``stop(task)`` is how the turn is cancelled (default: the Stop button).
    Returns the longest time the event loop did not run, and the second
    turn's output.
    """
    worst = 0.0

    async def ticker():
        nonlocal worst
        last = time.monotonic()
        while True:
            await asyncio.sleep(0.02)
            now = time.monotonic()
            worst, last = max(worst, now - last), now

    first = asyncio.create_task(_consume(pipeline, CALL))
    async with asyncio.timeout(15):
        while not running():
            assert not first.done(), first.result()
            await asyncio.sleep(0.02)
    tick = asyncio.create_task(ticker())
    await asyncio.sleep(0.05)
    if stop is None:
        await redis_set_stream_cancel(pipeline.session_id)
    else:
        stop(first)
    async with asyncio.timeout(15):
        await asyncio.wait({first})
    await asyncio.sleep(0.05)
    tick.cancel()
    async with asyncio.timeout(20):
        second = await _consume(pipeline, "hello")
    return worst, second
