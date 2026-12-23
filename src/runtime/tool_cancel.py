"""Cancelling a turn while tools run: never block the loop, stop remote work.

Haystack 2 (``ToolInvoker``) runs tools in ``with ThreadPoolExecutor(...)``. When
the turn is cancelled (Stop, client disconnect, cancelled job) the block's exit
joins the tool threads **on the event loop thread**. A tool that takes a minute
froze the whole backend for a minute, and a tool waiting for a coroutine on that
same loop (MCP, devices, sub-agents) deadlocked it until its timeout.
Haystack 3 has no ``ToolInvoker``: its async step no longer joins the threads,
but what the tools wait for would still go on after a Stop.

:func:`install` adapts whichever version is installed (same approach as the
other Haystack adaptations in ``src.main``). Each tool step gets a *scope*:
:func:`run_on_loop` registers the coroutine a tool is waiting for in it, so
cancelling the turn also cancels that coroutine.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import contextvars
import functools
import importlib
import logging
import threading
from types import ModuleType
from typing import Any, Awaitable, Callable, Optional, Set

logger = logging.getLogger("aion.tool_cancel")


class _Scope:
    """What the tools of one step are waiting for, and whether it was cancelled."""

    def __init__(self) -> None:
        self.cancelled = False
        self._futures: Set[concurrent.futures.Future] = set()
        self._lock = threading.Lock()

    def add(self, future: concurrent.futures.Future) -> None:
        with self._lock:
            if not self.cancelled:
                self._futures.add(future)
                return
        future.cancel()

    def discard(self, future: concurrent.futures.Future) -> None:
        with self._lock:
            self._futures.discard(future)

    def cancel(self) -> None:
        with self._lock:
            self.cancelled = True
            futures, self._futures = list(self._futures), set()
        for future in futures:
            future.cancel()


# Copied into the tool threads by Haystack (``copy_context`` / ``to_thread``).
_scope: contextvars.ContextVar[Optional[_Scope]] = contextvars.ContextVar(
    "aion_tool_scope", default=None
)


def turn_cancelled() -> bool:
    """True in a tool thread whose turn was cancelled: its output is stale."""
    scope = _scope.get()
    return scope is not None and scope.cancelled


def run_on_loop(
    coro: Awaitable, loop: asyncio.AbstractEventLoop, timeout: float
) -> Any:
    """Wait, from a tool thread, for ``coro`` on ``loop``.

    The coroutine is cancelled when the turn is, or after ``timeout`` seconds;
    this raises ``concurrent.futures.CancelledError`` or ``TimeoutError``.
    """
    future = asyncio.run_coroutine_threadsafe(coro, loop)
    scope = _scope.get()
    if scope is not None:
        scope.add(future)
    try:
        return future.result(timeout=timeout)
    except concurrent.futures.TimeoutError:
        future.cancel()
        raise
    finally:
        if scope is not None:
            scope.discard(future)


class CancellableToolExecutor(concurrent.futures.ThreadPoolExecutor):
    """The tool step's pool: leaving it because of an exception never joins."""

    def __enter__(self):
        self._cancel_scope = _Scope()
        self._scope_token = _scope.set(self._cancel_scope)
        return super().__enter__()

    def __exit__(self, exc_type, exc_val, exc_tb):
        _scope.reset(self._scope_token)
        if exc_type is None:
            return super().__exit__(exc_type, exc_val, exc_tb)
        # Running tools cannot be interrupted: they finish on their own threads,
        # queued ones are dropped, and what they wait for on the loop is cancelled.
        self._cancel_scope.cancel()
        self.shutdown(wait=False, cancel_futures=True)
        return False


def _with_scope(step: Callable[..., Awaitable]) -> Callable[..., Awaitable]:
    """Give an async tool step (Haystack 3) a scope, cancelled when it fails."""

    @functools.wraps(step)
    async def scoped(*args: Any, **kwargs: Any) -> Any:
        scope = _Scope()
        token = _scope.set(scope)
        try:
            return await step(*args, **kwargs)
        except BaseException:  # CancelledError included: that is the Stop case
            scope.cancel()
            raise
        finally:
            _scope.reset(token)

    return scoped


def _optional_module(name: str) -> Optional[ModuleType]:
    """Import ``name``, or None when this Haystack version does not have it."""
    try:
        return importlib.import_module(name)
    except ModuleNotFoundError as exc:
        # A missing dependency of an existing module is a real error.
        if exc.name and (name == exc.name or name.startswith(exc.name + ".")):
            return None
        raise


def install() -> None:
    """Adapt the installed Haystack so a cancelled turn stops its tools.

    Called once at import by ``src.main``. ``requirements.txt`` has no upper
    bound on Haystack, so an unknown layout is logged and never stops startup.
    """
    # Haystack 2: one component runs the tools, always through a thread pool.
    invoker = _optional_module("haystack.components.tools.tool_invoker")
    if invoker is not None:
        invoker.ThreadPoolExecutor = CancellableToolExecutor
        return

    # Haystack 3: functions used by the Agent. The sync step has a thread pool;
    # the async one is imported by name into the agent module, so replace it there.
    calling = _optional_module("haystack.components.agents.tool_calling")
    agent = _optional_module("haystack.components.agents.agent")
    step = getattr(agent, "_run_tool_async", None)
    if calling is None or step is None or not hasattr(calling, "ThreadPoolExecutor"):
        logger.warning(
            "Unknown Haystack layout: stopping a turn will not stop its tools"
        )
        return
    calling.ThreadPoolExecutor = CancellableToolExecutor
    agent._run_tool_async = _with_scope(step)
