"""Stopping a turn while a tool runs never blocks the event loop.

Haystack 2's ``ToolInvoker`` joins its tool threads on the loop when the turn is
cancelled; a tool that takes long, or that waits for a coroutine on that same
loop (MCP, devices, sub-agents), then froze the whole backend.
"""

from __future__ import annotations

import asyncio
import threading
import time
from pathlib import Path

import pytest
from haystack.tools import Tool

from src.runtime.tool_cancel import run_on_loop
from src.test.test_api_endpoints import _reset_unified_db
from src.test.turn_cancel_harness import make_pipeline, stop_during_tool


def _tool(function) -> Tool:
    return Tool(
        name="slow",
        description="slow",
        parameters={"type": "object", "properties": {}},
        function=function,
    )


async def _setup(monkeypatch, tmp_path: Path):
    await _reset_unified_db(monkeypatch, tmp_path)
    monkeypatch.setenv("AION_LTM_EXTRACT", "0")
    monkeypatch.setenv("AION_DATA_DIR", str(tmp_path / "data"))
    from src.data.bootstrap import ensure_bootstrap_schema
    from src.data.engine import get_engine

    await ensure_bootstrap_schema(get_engine())
    import src.main

    monkeypatch.setattr(src.main, "_GLOBAL_LOOP", asyncio.get_running_loop())
    return asyncio.get_running_loop()


def _busy(started: threading.Event, _loop):
    """An ordinary blocking tool."""
    started.set()
    time.sleep(3)
    return "late"


def _bridged(started: threading.Event, loop):
    """A tool thread waiting for the loop, as MCP and device tools do."""

    async def work():
        started.set()
        await asyncio.sleep(3)
        return "late"

    return asyncio.run_coroutine_threadsafe(work(), loop).result(timeout=4)


@pytest.mark.anyio
@pytest.mark.parametrize("body", [_busy, _bridged])
@pytest.mark.parametrize("how", ["stop", "task"])
async def test_cancel_keeps_the_loop_serving(monkeypatch, tmp_path, body, how):
    """``stop`` is the Stop button; ``task`` a disconnect or cancelled job."""
    loop = await _setup(monkeypatch, tmp_path)
    started = threading.Event()
    pipeline = make_pipeline(
        monkeypatch, _tool(lambda: body(started, loop)), f"s-{how}"
    )

    worst, second = await stop_during_tool(
        pipeline,
        started.is_set,
        stop=(lambda task: task.cancel()) if how == "task" else None,
    )

    assert worst < 1.0, f"the loop was blocked for {worst:.1f}s"
    assert "all good" in second


@pytest.mark.anyio
async def test_cancel_stops_the_coroutine_a_tool_waits_for(monkeypatch, tmp_path):
    """``run_on_loop`` (devices, sub-agents) cancels the work, not just the wait."""
    loop = await _setup(monkeypatch, tmp_path)
    started, cancelled = threading.Event(), threading.Event()

    async def work():
        started.set()
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            cancelled.set()
            raise

    pipeline = make_pipeline(
        monkeypatch, _tool(lambda: run_on_loop(work(), loop, 20)), "s-on-loop"
    )

    worst, second = await stop_during_tool(pipeline, started.is_set)

    assert worst < 1.0 and "all good" in second
    assert cancelled.is_set()
