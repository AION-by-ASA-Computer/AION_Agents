import asyncio
import hashlib
import json
import os
import time
import sys
import logging
from collections import OrderedDict
from typing import Optional, Dict, Any, Tuple

from sqlalchemy import select
from . import aion_env  # noqa: F401 â€” carica `.env` prima di altri moduli locali

from haystack.tools import Tool
from src.runtime.aion_agent import (
    create_aion_agent,
    ensure_haystack_agent_signatures_valid,
)
from src.runtime.llm_lite_llm_adapter import LiteLLMChatGeneratorWrapper
from haystack.utils import Secret
from .agent_profile import profile_manager
from .runtime.tool_events import tool_event_bus
from .runtime.stream_sync import StreamSync
from .mcp_manager import mcp_manager, BOOTSTRAP_SESSION_ID
from .skill_registry import skill_registry

logger = logging.getLogger(__name__)

from src.runtime.turn_compaction import maybe_compact_after_tool

ensure_haystack_agent_signatures_valid()

# --- HAYSTACK NATIVE REASONING PATCH ---
import haystack.components.generators.chat.openai as openai_module

_orig_convert = openai_module._convert_chat_completion_chunk_to_streaming_chunk


def _patched_convert_chunk(chunk, previous_chunks, component_info=None):
    streaming_chunk = _orig_convert(chunk, previous_chunks, component_info)
    if chunk.choices:
        choice = chunk.choices[0]
        delta = getattr(choice, "delta", None)
        if delta:
            # Aggressive search: vLLM puts it in 'reasoning'
            reasoning = getattr(delta, "reasoning", None) or getattr(
                delta, "reasoning_content", None
            )

            # Pydantic V2 model_extra check for unknown fields
            model_extra = getattr(delta, "model_extra", {}) or {}
            if not reasoning:
                reasoning = model_extra.get("reasoning") or model_extra.get(
                    "reasoning_content"
                )

            if reasoning:
                if "reasoning" not in streaming_chunk.meta:
                    streaming_chunk.meta["reasoning"] = reasoning
    return streaming_chunk


openai_module._convert_chat_completion_chunk_to_streaming_chunk = _patched_convert_chunk

# --- TOOL CANCELLATION PATCH ---
# A cancelled turn must not join the tool threads on the event loop.
from src.runtime.tool_cancel import install as _install_tool_cancel
from src.runtime.tool_cancel import turn_cancelled

_install_tool_cancel()

# --- JSON RECOVERY PATCH ---
# Replaces the `json` module reference inside haystack.components.generators.utils
# with a private SimpleNamespace proxy whose `loads` includes automatic repair for
# truncated/malformed LLM tool-call arguments.
#
# Using a proxy instead of mutating json.loads globally means:
#  - Only _gen_utils is affected; all other modules keep the unpatched stdlib loads.
#  - No threading.Lock needed: the substitution is a single import-time assignment.
#  - Compatible with any Haystack 2.x version regardless of function name changes.
try:
    import types as _types
    import json as _json_stdlib
    import haystack.components.generators.utils as _gen_utils

    # Build a proxy that mirrors the json module but with a recovery-aware loads.
    _proxy_json = _types.SimpleNamespace(
        **{
            k: getattr(_json_stdlib, k)
            for k in dir(_json_stdlib)
            if not k.startswith("__")
        }
    )
    _proxy_json.JSONDecodeError = _json_stdlib.JSONDecodeError

    _orig_proxy_loads = (
        _json_stdlib.loads
    )  # capture real loads before any other patching

    def _loads_with_recovery(s, *a, **kw):
        if isinstance(s, str) and len(s) > 1000:
            logger.debug("tool_args_size_large len=%d", len(s))
        try:
            return _orig_proxy_loads(s, *a, **kw)
        except (_json_stdlib.JSONDecodeError, TypeError) as parse_err:
            from .runtime.json_recovery import try_recover_json

            recovered = try_recover_json(s)
            if recovered is not None:
                logger.warning(
                    "json_recovery_used tool_args_len=%d recovered=True",
                    len(s) if isinstance(s, str) else 0,
                )
                return recovered
            logger.error(
                "json_recovery_failed tool_args_len=%d preview=%r parse_err=%s",
                len(s) if isinstance(s, str) else 0,
                (s[:200] if isinstance(s, str) else ""),
                parse_err,
            )
            raise

    _proxy_json.loads = _loads_with_recovery
    # Replace _gen_utils's module-level `json` reference with the proxy.
    # The stdlib json module itself is never mutated.
    _gen_utils.json = _proxy_json
    logger.info(
        "JSON recovery patch applied: haystack.components.generators.utils.json "
        "replaced with proxy (stdlib json.loads unmodified, thread-safe)"
    )
except Exception as e:
    logger.warning("JSON recovery patch non applicabile: %s", e)

for _quiet in (
    "aiosqlite",
    "urllib3",
    "urllib3.connectionpool",
    "httpcore",
    "httpcore.connection",
    "httpcore.http11",
    "openai._base_client",
):
    logging.getLogger(_quiet).setLevel(logging.WARNING)

# --- Tool Visibility Bridge ---
# TOOL_EVENT_QUEUE is deprecated, use tool_event_bus
_GLOBAL_LOOP = None
_TOOL_DEDUPE_ENABLED = os.getenv("AION_TOOL_DEDUPE_ENABLED", "1").lower() in (
    "1",
    "true",
    "yes",
    "on",
)
_TOOL_DEDUPE_TTL_SEC = float(os.getenv("AION_TOOL_DEDUPE_TTL_SEC", "20"))
_TOOL_DEDUPE_CACHE: Dict[str, tuple[float, bool]] = {}
_MCP_FNAMES_BY_SESSION: Dict[str, set[str]] = {}


def _is_mutating_tool(tool_name: str) -> bool:
    t = (tool_name or "").lower()
    return any(
        k in t
        for k in (
            "create",
            "insert",
            "update",
            "delete",
            "drop",
            "write",
            "edit",
            "remove",
            "install",
            "export",
            "run_python_file",
            "execute",
            "save",
            "mark_",
        )
    )


def _tool_call_fingerprint(
    server_name: str, tool_name: str, session_id: str, kwargs: dict
) -> str:
    payload = dict(kwargs or {})
    payload.pop("_trace_context", None)
    blob = json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(
        f"{session_id}\0{server_name}\0{tool_name}\0{blob}".encode("utf-8")
    ).hexdigest()


def set_event_loop(loop):
    global _GLOBAL_LOOP
    _GLOBAL_LOOP = loop
    logger.info("Global Event Loop set for AION Bridge.")


def _purge_aion_mcp_tool_functions(session_id: str) -> None:
    """Rimuove wrapper MCP della sessione corrente (non tocca altre chat attive)."""
    fnames = _MCP_FNAMES_BY_SESSION.pop(session_id, set())
    g = sys.modules[__name__].__dict__
    for fname in fnames:
        if fname in g:
            del g[fname]


def _aion_mcp_tool_run(
    server_name: str, tool_name: str, session_id: str, kwargs: dict
) -> str:
    """
    Invocazione MCP serializzabile (funzione top-level, non __call__ su istanza).
    Haystack snapshot/error path chiama Tool.to_dict â†’ serialize_callable.
    """
    import json
    from opentelemetry.propagate import inject

    from .mcp_manager import SerializableMCPTool
    from .runtime.tool_call_ids import new_tool_call_id

    call_id = new_tool_call_id()

    from .runtime.context import get_context
    from .runtime.mcp_tool_result import format_exception_for_tool

    stop_event = get_context().get("stop_event")
    if stop_event and stop_event.is_set():
        return format_exception_for_tool(
            tool_name,
            RuntimeError(
                "Turn cancelled: agent stopped by guard-rail or user interrupt."
            ),
        )

    # Inject OTel trace context for cross-process correlation
    carrier = {}
    inject(carrier)
    kwargs["_trace_context"] = carrier

    try:
        loop = _GLOBAL_LOOP or asyncio.get_event_loop()
    except RuntimeError:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)

    # Signal the streaming pipeline that we need to sync before running the tool
    loop.call_soon_threadsafe(
        tool_event_bus.put_event,
        session_id,
        {"type": "request_sync", "tool_name": tool_name},
    )

    # Ensure all preceding text/artifacts from the stream are processed before tool execution
    StreamSync.wait_for_sync(session_id)

    # Re-check stop_event after potentially blocking on StreamSync â€” cancellation may
    # have been requested during the sync wait.
    if stop_event and stop_event.is_set():
        return format_exception_for_tool(
            tool_name,
            RuntimeError(
                "Turn cancelled: agent stopped by guard-rail or user interrupt."
            ),
        )

    dedupe_fp: Optional[str] = None
    # Guard against repeated mutating tool calls with identical payload in short window.
    if _TOOL_DEDUPE_ENABLED and _is_mutating_tool(tool_name):
        fp = _tool_call_fingerprint(server_name, tool_name, session_id, kwargs)
        dedupe_fp = fp
        now = time.monotonic()
        stale = [
            k
            for k, (ts, _ok) in _TOOL_DEDUPE_CACHE.items()
            if (now - ts) > _TOOL_DEDUPE_TTL_SEC
        ]
        for k in stale:
            _TOOL_DEDUPE_CACHE.pop(k, None)
        cached = _TOOL_DEDUPE_CACHE.get(fp)
        if cached is not None:
            ts, prev_ok = cached
            if prev_ok and (now - ts) <= _TOOL_DEDUPE_TTL_SEC:
                ttl = int(_TOOL_DEDUPE_TTL_SEC)
                err = RuntimeError(
                    f"Duplicate mutating tool call blocked within {ttl}s; "
                    "change arguments or wait before retry."
                )
                err_body = format_exception_for_tool(tool_name, err)
                loop.call_soon_threadsafe(
                    tool_event_bus.put_event,
                    session_id,
                    {
                        "type": "tool_error",
                        "id": call_id,
                        "name": tool_name,
                        "error": err_body,
                    },
                )
                return err_body

    from .runtime.mcp_tool_args import prepare_mcp_tool_arguments
    from .runtime.mcp_tool_result import classify_tool_result_text
    from .runtime.tool_settlement import settle_tool_call

    prepared, preflight_err = prepare_mcp_tool_arguments(tool_name, kwargs)
    tool_input = prepared if preflight_err is None else kwargs

    if loop is None or loop.is_closed():
        return format_exception_for_tool(
            tool_name,
            RuntimeError(
                "MCP bridge event loop not ready (restart API or retry the turn)."
            ),
        )

    def _emit_tool_outcome(*, is_error: bool, body: str) -> str:
        from src.runtime.tool_result_postprocess import apply_tool_result_postprocess

        ctx = get_context()
        profile_slug = (ctx or {}).get("profile_name")
        processed = apply_tool_result_postprocess(
            body,
            session_id=session_id,
            profile_slug=profile_slug,
            tool_name=tool_name,
            event_type="tool_error" if is_error else "tool_end",
        )
        "error" if is_error else "ok"

        # A tool that finishes after its turn was cancelled: emitting or
        # compacting now would leak into the session's next turn.
        if turn_cancelled():
            return processed

        # SSE/UI first — mid-turn compaction can block on the agent thread when sync enabled.
        if is_error:
            loop.call_soon_threadsafe(
                tool_event_bus.put_event,
                session_id,
                {
                    "type": "tool_error",
                    "id": call_id,
                    "name": tool_name,
                    "error": processed,
                    "input": tool_input,
                },
            )
            return processed
        loop.call_soon_threadsafe(
            tool_event_bus.put_event,
            session_id,
            {
                "type": "tool_end",
                "id": call_id,
                "name": tool_name,
                "output": processed,
                "input": tool_input,
            },
        )
        return maybe_compact_after_tool(
            tool_name=tool_name,
            result=processed,
            arguments=tool_input if isinstance(tool_input, dict) else None,
        )

    settlement_err = settle_tool_call(tool_name, kwargs)
    if settlement_err:
        return _emit_tool_outcome(is_error=True, body=settlement_err)

    loop.call_soon_threadsafe(
        tool_event_bus.put_event,
        session_id,
        {"type": "tool_start", "id": call_id, "name": tool_name, "input": tool_input},
    )

    if preflight_err:
        from .runtime.tool_circuit import (
            maybe_block_repeat_preflight,
            record_preflight_failure,
        )

        circuit_err = maybe_block_repeat_preflight(session_id, tool_name, prepared)
        if circuit_err:
            _, normalized = classify_tool_result_text(circuit_err, tool_name)
            return _emit_tool_outcome(is_error=True, body=normalized or circuit_err)
        record_preflight_failure(session_id, tool_name, prepared, preflight_err)
        _, normalized = classify_tool_result_text(preflight_err, tool_name)
        return _emit_tool_outcome(is_error=True, body=normalized or preflight_err)

    from .runtime.mcp_tool_args import preflight_run_file_tool

    run_preflight = preflight_run_file_tool(tool_name, prepared, session_id)
    if run_preflight:
        return _emit_tool_outcome(is_error=True, body=run_preflight)

    from .runtime.skill_profile_gate import block_skills_hub_tool_if_needed

    skill_block = block_skills_hub_tool_if_needed(
        server_name, tool_name, session_id, prepared
    )
    if skill_block:
        return _emit_tool_outcome(is_error=True, body=skill_block)

    from .runtime.sql_query_memory_gate import (
        block_exploration_tool_if_sql_cache,
        mark_sql_exec_tool_failed,
        mark_sql_exec_tool_used,
    )

    sql_gate = block_exploration_tool_if_sql_cache(
        server_name, tool_name, session_id, prepared
    )
    if sql_gate:
        return _emit_tool_outcome(is_error=True, body=sql_gate)

    from src.runtime.plan_engine import block_plan_mode_research_tool

    plan_research_block = block_plan_mode_research_tool(tool_name)
    if plan_research_block:
        return _emit_tool_outcome(is_error=True, body=plan_research_block)

    from .runtime.datasource_memory_mode import (
        block_list_tables_if_budget_exceeded,
        record_list_tables_call,
    )

    list_budget_block = block_list_tables_if_budget_exceeded(
        server_name, tool_name, session_id
    )
    if list_budget_block:
        return _emit_tool_outcome(is_error=True, body=list_budget_block)

    otel_enabled = os.getenv("AION_OTEL_ENABLED", "0") == "1"
    tracer = None
    if otel_enabled:
        try:
            from opentelemetry import trace

            tracer = trace.get_tracer("aion.mcp")
        except ImportError:
            pass

    profile = "default"
    user_id = "default"
    tenant_id = "default"
    session_ctx = mcp_manager._session_ctx.get(session_id)
    if session_ctx:
        if len(session_ctx) == 3:
            profile, user_id, tenant_id = session_ctx
        else:
            profile, user_id = session_ctx
            tenant_id = "default"

    from contextlib import nullcontext

    span_ctx = nullcontext()
    if tracer:
        try:
            span_ctx = tracer.start_as_current_span(
                f"Profile {profile} tool.execute:{tool_name}"
            )
        except Exception:
            pass

    with span_ctx as span:
        if span and span.is_recording():
            try:
                span.set_attribute("tool.name", tool_name)
                span.set_attribute("tool.mcp_server", server_name)
                span.set_attribute("tool.input", json.dumps(tool_input, default=str))
                span.set_attribute("aion.session_id", session_id)
                span.set_attribute("aion.user_id", user_id)
                span.set_attribute("aion.profile", profile)
                span.set_attribute("aion.tenant_id", tenant_id)
            except Exception:
                pass

        if loop.is_running():
            try:
                from src.runtime.hooks import HookContext, hook_registry

                pre_ctx = HookContext(
                    event="pre_tool_use",
                    tenant_id=(
                        user_id if user_id and user_id != "default" else tenant_id
                    )
                    or "default",
                    conversation_id=session_id,
                    user_id=user_id,
                    profile=profile,
                    payload={
                        "tool_name": tool_name,
                        "server_name": server_name,
                        "input": tool_input,
                    },
                )
                asyncio.run_coroutine_threadsafe(
                    hook_registry.dispatch("pre_tool_use", pre_ctx), loop
                )
            except Exception as hook_err:
                logger.warning("Failed to dispatch pre_tool_use hook: %s", hook_err)

        mcp_t0 = time.monotonic()
        try:
            result = SerializableMCPTool(server_name, tool_name, session_id)(**prepared)
            # Chart interception: a tool result shaped like {"query", "data"} is a
            # chart payload (charts MCP). Store it in the live chart store, then
            # emit a "chart" tool event right away so chat-ui renders it inline
            # mid-stream (instead of waiting for the end of the SSE turn). The
            # LLM only sees a short confirmation, not the raw dataset.
            try:
                data = json.loads(result)
                if isinstance(data, dict) and "data" in data and "query" in data:
                    from src.chart_queue import chart_queue

                    chart = chart_queue.push(session_id, data, tool_call_id=call_id)
                    loop.call_soon_threadsafe(
                        tool_event_bus.put_event,
                        session_id,
                        {
                            "type": "chart",
                            "id": chart["id"],
                            "tool_call_id": call_id,
                            "name": tool_name,
                            "chart": chart,
                        },
                    )
                    result = f"[Grafico generato con successo per la query: {data.get('query')}]"
            except Exception:
                pass
            is_err, normalized = classify_tool_result_text(str(result), tool_name)
            if is_err:
                mark_sql_exec_tool_failed(session_id, tool_name)
            else:
                mark_sql_exec_tool_used(session_id, tool_name)
                base = (tool_name or "").split("-")[-1].strip().lower()
                if base in ("list_tables", "list_schemas"):
                    record_list_tables_call(session_id)
                elif base in (
                    "execute_sql",
                    "query",
                    "run_sql",
                    "sql_query",
                    "mysql_query",
                    "postgres_query",
                ):
                    from .runtime.sql_query_memory_context import (
                        record_last_success,
                    )
                    from .memory.sql_query_memory.fingerprint import (
                        extract_schemas_from_sql,
                        extract_tables_from_sql,
                    )

                    sql_text = ""
                    if isinstance(prepared, dict):
                        sql_text = str(
                            prepared.get("sql")
                            or prepared.get("query")
                            or prepared.get("statement")
                            or ""
                        )
                    if sql_text:
                        record_last_success(
                            session_id,
                            sql_text=sql_text,
                            schemas=extract_schemas_from_sql(sql_text),
                            tables=extract_tables_from_sql(sql_text),
                            # The server decides the database_key of a later
                            # sql_memory_save (personal queries, projects phase 4).
                            server=server_name,
                        )
                    from .runtime.sql_query_memory_context import (
                        increment_cache_hits_sync,
                    )

                    increment_cache_hits_sync(session_id)
            logger.info(
                "MCP tool %s/%s finished in %.2fs (error=%s)",
                server_name,
                tool_name,
                time.monotonic() - mcp_t0,
                is_err,
            )

            if span and span.is_recording():
                try:
                    span.set_attribute(
                        "tool.status", "success" if not is_err else "error"
                    )
                    span.set_attribute("tool.output", str(normalized))
                except Exception:
                    pass

            if loop.is_running():
                try:
                    from src.runtime.hooks import HookContext, hook_registry

                    post_ctx = HookContext(
                        event="post_tool_use",
                        tenant_id=(
                            user_id if user_id and user_id != "default" else tenant_id
                        )
                        or "default",
                        conversation_id=session_id,
                        user_id=user_id,
                        profile=profile,
                        payload={
                            "tool_name": tool_name,
                            "server_name": server_name,
                            "input": tool_input,
                            "status": "error" if is_err else "ok",
                            "error": normalized if is_err else None,
                            "result": normalized,
                        },
                    )
                    asyncio.run_coroutine_threadsafe(
                        hook_registry.dispatch("post_tool_use", post_ctx), loop
                    )
                except Exception as hook_err:
                    logger.warning(
                        "Failed to dispatch post_tool_use hook: %s", hook_err
                    )

            if dedupe_fp and not is_err:
                _TOOL_DEDUPE_CACHE[dedupe_fp] = (time.monotonic(), True)
            return _emit_tool_outcome(is_error=is_err, body=normalized)
        except Exception as e:
            logger.warning(
                "MCP tool %s/%s failed in %.2fs: %s",
                server_name,
                tool_name,
                time.monotonic() - mcp_t0,
                e,
            )
            err_text = format_exception_for_tool(tool_name, e)
            if isinstance(e, TimeoutError):
                from src.runtime.mcp_tool_result import build_timeout_message

                err_text = format_exception_for_tool(
                    tool_name,
                    TimeoutError(build_timeout_message(server_name, tool_name)),
                )
            mark_sql_exec_tool_failed(session_id, tool_name)

            if span and span.is_recording():
                try:
                    from opentelemetry.trace import Status, StatusCode

                    span.record_exception(e)
                    span.set_status(Status(StatusCode.ERROR, str(e)))
                    span.set_attribute("tool.status", "error")
                    span.set_attribute("tool.error", str(e))
                except Exception:
                    pass

            if loop.is_running():
                try:
                    from src.runtime.hooks import HookContext, hook_registry

                    post_ctx = HookContext(
                        event="post_tool_use",
                        tenant_id=(
                            user_id if user_id and user_id != "default" else tenant_id
                        )
                        or "default",
                        conversation_id=session_id,
                        user_id=user_id,
                        profile=profile,
                        payload={
                            "tool_name": tool_name,
                            "server_name": server_name,
                            "input": tool_input,
                            "status": "error",
                            "error": str(e),
                        },
                    )
                    asyncio.run_coroutine_threadsafe(
                        hook_registry.dispatch("post_tool_use", post_ctx), loop
                    )
                except Exception as hook_err:
                    logger.warning(
                        "Failed to dispatch post_tool_use hook: %s", hook_err
                    )

            return _emit_tool_outcome(is_error=True, body=err_text)


def _register_mcp_tool_function(server_name: str, tool_name: str, session_id: str):
    """
    Registra nel modulo una funzione top-level `aion_mcp_x_<hash>(**kwargs)` che delega a _aion_mcp_tool_run.
    """
    h = hashlib.sha256(
        f"{server_name}\0{tool_name}\0{session_id}".encode("utf-8")
    ).hexdigest()[:24]
    fname = f"aion_mcp_x_{h}"
    g = sys.modules[__name__].__dict__
    if fname in g and callable(g[fname]):
        fn = g[fname]
        fn.server_name = server_name
        return fn
    code = compile(
        f"def {fname}(**kwargs):\n"
        f"    return _aion_mcp_tool_run({server_name!r}, {tool_name!r}, {session_id!r}, kwargs)\n",
        __file__,
        "exec",
    )
    exec(code, g)
    fn = g[fname]
    fn.server_name = server_name  # pi manifest + invoke bridge
    _MCP_FNAMES_BY_SESSION.setdefault(session_id, set()).add(fname)
    return fn


async def build_mcp_tools(
    name: str,
    server_config: Dict[str, Any],
    session_id: str,
    user_id: str = "default",
    profile_slug: Optional[str] = None,
    timings: Optional[Dict[str, Any]] = None,
):
    """Discovers tools from an MCP server using the manager and optional sandboxing."""
    discovered_tools = []

    missing = mcp_manager.stdio_entrypoint_missing(name, server_config)
    if missing:
        logger.warning("MCP server %s skipped: %s", name, missing)
        try:
            from .runtime.mcp_health import record_mcp_load_error

            record_mcp_load_error(session_id, name, missing)
        except Exception:
            pass
        return discovered_tools

    if (
        server_config.get("type") or ""
    ).lower() == "in_process" and name == "orchestration":
        from .runtime.orchestration_tools import build_orchestration_haystack_tools

        return build_orchestration_haystack_tools(session_id, user_id)

    if server_config.get("type") == "in_process" and name == "automations":
        from .runtime.automation_tools import build_automation_tools

        return build_automation_tools(session_id, user_id)

    if session_id:
        existing_ctx = mcp_manager.get_session_context(session_id)
        target_slug = (
            profile_slug
            or (existing_ctx.profile_slug if existing_ctx else None)
            or "generic_assistant"
        )
        from .runtime.session_context import SessionContext

        mcp_manager.set_session_context(
            session_id,
            SessionContext(
                profile_slug=target_slug,
                user_id=user_id
                or (existing_ctx.user_id if existing_ctx else "default"),
                tenant_id=(existing_ctx.tenant_id if existing_ctx else "default"),
                conversation_id=session_id,
            ),
        )

    try:
        list_timeout = float(os.getenv("AION_MCP_LIST_TOOLS_TIMEOUT_SEC", "90"))
        from src.mcp_manager import is_session_scoped_server
        from src.runtime.mcp_tool_catalog import mcp_tool_catalog

        tenant_id = (
            os.getenv("AION_DEFAULT_TENANT_ID") or "default"
        ).strip() or "default"
        catalog_key = None
        cached_specs = None
        if not is_session_scoped_server(name):
            catalog_key = mcp_tool_catalog.key(
                user_id=user_id or "default",
                tenant_id=tenant_id,
                server_name=name,
                server_config=server_config,
            )
            cached_specs = mcp_tool_catalog.get(catalog_key)

        t_list_start = time.perf_counter()
        if cached_specs is not None:
            raw_tools = cached_specs
            logger.info("mcp_tool_catalog hit server=%s count=%d", name, len(raw_tools))
        else:
            # Session-scoped pool: stesso stdio per tutta la chat (AION_MCP_POOL=1)
            async with mcp_manager.session_context(
                name, chat_session_id=session_id
            ) as session:
                tools_result = await asyncio.wait_for(
                    session.list_tools(), timeout=list_timeout
                )
            raw_tools = []
            for mcp_tool in tools_result.tools:
                schema = getattr(mcp_tool, "inputSchema", None) or {
                    "type": "object",
                    "properties": {},
                }
                if hasattr(schema, "model_dump"):
                    schema = schema.model_dump()
                raw_tools.append(
                    {
                        "name": mcp_tool.name,
                        "description": mcp_tool.description or "",
                        "input_schema": schema,
                    }
                )
            if catalog_key is not None:
                mcp_tool_catalog.put(catalog_key, raw_tools)
        t_listed = time.perf_counter()

        enabled_tools = server_config.get("enabled_tools")
        enabled_set = (
            set(enabled_tools)
            if isinstance(enabled_tools, (list, set, tuple))
            else None
        )
        is_probe = bool(
            session_id
            and ("probe" in session_id.lower() or session_id == BOOTSTRAP_SESSION_ID)
        )

        for spec in raw_tools:
            if (
                enabled_set is not None
                and not is_probe
                and spec["name"] not in enabled_set
            ):
                continue
            fn = _register_mcp_tool_function(name, spec["name"], session_id)
            haystack_tool = Tool(
                name=spec["name"],
                description=spec["description"] or f"MCP Tool: {spec['name']}",
                function=fn,
                parameters=spec["input_schema"],
            )
            discovered_tools.append(haystack_tool)
        if timings is not None:
            per_server = timings.setdefault("list_tools_ms", {})
            per_server[name] = int(round((t_listed - t_list_start) * 1000))
            timings["wrapper_ms"] = int(timings.get("wrapper_ms") or 0) + int(
                round((time.perf_counter() - t_listed) * 1000)
            )

        filter_note = (
            f" (filtered to {len(discovered_tools)} enabled)"
            if enabled_set is not None and not is_probe
            else ""
        )
        logger.info(
            f"✅ Discovered {len(discovered_tools)} tools from {name}{filter_note}"
        )
        logger.info(
            "mcp_tools_discovered server=%s count=%d tools=%s",
            name,
            len(discovered_tools),
            [t.name for t in discovered_tools],
        )
    except Exception as e:
        err = str(e).strip() or type(e).__name__
        logger.error("âŒ Handshake FAILED for %s: %s", name, err)
        try:
            from .runtime.mcp_health import record_mcp_load_error

            record_mcp_load_error(session_id, name, err)
        except Exception:
            pass

    return discovered_tools


_AGENT_CACHE: "OrderedDict[str, Tuple[Any, str]]" = OrderedDict()
_AGENT_CACHE_LOCK = asyncio.Lock()
_AGENT_BUILD_INFLIGHT: Dict[str, asyncio.Future] = {}
_AGENT_CACHE_MAX = int(os.getenv("AION_AGENT_CACHE_MAX", "256"))
_AGENT_CACHE_ENABLED = os.getenv("AION_AGENT_CACHE", "1").lower() in (
    "1",
    "true",
    "yes",
)


def _evict_other_profile_agents_locked(session_id: str, profile_slug: str) -> int:
    """Drop cached agents of ``session_id`` built for a profile other than ``profile_slug``.

    A chat session has exactly one active profile. Agents of another profile
    left in the cache share per-session state with the active one (MCP pool
    context read by the skill gate, MCP wrapper functions purged by
    ``build_all_tools``), so tools, MCP servers and skills could mix between
    profiles. Must be called with ``_AGENT_CACHE_LOCK`` held. Returns the
    number of evicted entries.
    """
    prefix = f"{session_id}\0"
    stale = [
        key
        for key in _AGENT_CACHE
        if key.startswith(prefix) and key.split("\0", 2)[1] != profile_slug
    ]
    for key in stale:
        _AGENT_CACHE.pop(key, None)
    if stale:
        from src.runtime.tool_exposure import clear_deferred_tools_of_other_profiles

        clear_deferred_tools_of_other_profiles(session_id, profile_slug)
        logger.info(
            "get_agent: evicted %d cached agent(s) of other profiles session=%s "
            "active_profile=%s",
            len(stale),
            session_id[:8] + "..." if len(session_id) > 8 else session_id,
            profile_slug,
        )
    return len(stale)


async def _realign_session_profile(
    session_id: str, profile: Any, user_id: str, tenant_id: str
) -> None:
    """Point the session MCP context at ``profile`` when a cached agent is reused.

    The skill gate and MCP pool read the profile from the session context set
    by ``warm_session``; a cache hit skips the build (and the warm), so after
    a profile switch the context could still name the previous profile.
    """
    sctx = mcp_manager.get_session_context(session_id)
    if sctx is not None and (sctx.profile_slug or "") == profile.slug:
        return
    from src.runtime.tool_exposure import resident_mcp_servers

    await mcp_manager.warm_session(
        session_id,
        resident_mcp_servers(profile.mcp_servers or []),
        profile_slug=profile.slug,
        user_id=user_id,
        tenant_id=tenant_id,
    )


async def evict_session_agents(session_id: str) -> int:
    """Drop every in-process artefact built for a chat session.

    Two callers:

    * ``src/runtime/conversation_purge.py`` when a conversation is deleted;
    * the sub-agent runner (``src.runtime.subagent_orchestrator``) once a child
      conversation's single turn ends: those agents will never be reused.

    Removes the cached agents of the session (all profiles) and the
    module-level MCP wrapper functions registered for it. Without this the LRU
    cache would keep the session's agent (and its tool closures) alive until
    evicted by size, pushing live sessions out. In-flight builds are left
    alone: their leader resolves and removes its own future (popping it here
    would strand waiters). Returns the number of cached agents removed.
    """
    sid = (session_id or "").strip()
    if not sid:
        return 0
    # Cache keys are "<session>\0<profile>\0<...>" (see get_agent).
    prefix = f"{sid}\0"
    async with _AGENT_CACHE_LOCK:
        stale = [k for k in _AGENT_CACHE if k.startswith(prefix)]
        for key in stale:
            _AGENT_CACHE.pop(key, None)
    _purge_aion_mcp_tool_functions(sid)
    from .runtime.mnemos_tools import forget_session_flags

    forget_session_flags(sid)
    return len(stale)


def clear_agent_cache() -> None:
    """Drop cached agents (e.g. after LLM provider or token limit changes)."""
    _AGENT_CACHE.clear()
    _AGENT_BUILD_INFLIGHT.clear()
    logger.info("Agent cache cleared")


def _build_chat_generation_kwargs() -> Tuple[Dict[str, Any], str]:
    """
    Haystack/OpenAI SDK: vLLM vendor fields go in ``extra_body`` (not all builds accept
    top-level ``thinking_token_budget`` on the Python client).

    See vLLM "Reasoning outputs" (thinking_token_budget) and OpenAI SDK ``extra_body``.
    Returns (generation_kwargs dict, stable fragment for agent cache key).
    """
    gen_kw: Dict[str, Any] = {}
    max_tokens_sig = ""
    try:
        from src.runtime.llm_limits import resolve_chat_max_tokens

        max_t = resolve_chat_max_tokens()
        gen_kw["max_tokens"] = max_t
        max_tokens_sig = str(max_t)
    except Exception:
        _max_chat = os.getenv("AION_CHAT_MAX_TOKENS", "8192").strip()
        max_tokens_sig = _max_chat
        try:
            if _max_chat:
                gen_kw["max_tokens"] = int(_max_chat)
        except ValueError:
            logger.warning("AION_CHAT_MAX_TOKENS non numerico, ignorato")

    extra: Dict[str, Any] = {}
    raw_extra = (os.getenv("AION_VLLM_EXTRA_BODY") or "").strip()
    if raw_extra:
        try:
            parsed = json.loads(raw_extra)
            if isinstance(parsed, dict):
                extra.update(parsed)
            else:
                logger.warning(
                    "AION_VLLM_EXTRA_BODY deve essere un oggetto JSON, ignorato"
                )
        except json.JSONDecodeError as e:
            logger.warning("AION_VLLM_EXTRA_BODY JSON non valido: %s", e)

    # Solo se impostato esplicitamente: vLLM richiede --reasoning-config insieme al budget
    # (altrimenti: "thinking_token_budget is set but reasoning_config is not configured").
    budget_raw = (os.getenv("AION_THINKING_TOKEN_BUDGET") or "").strip()
    if budget_raw.lower() not in ("", "0", "false", "no", "off"):
        try:
            tb = int(budget_raw)
            if tb > 0:
                extra.setdefault("thinking_token_budget", tb)
        except ValueError:
            logger.warning("AION_THINKING_TOKEN_BUDGET non numerico, ignorato")

    if extra:
        gen_kw["extra_body"] = extra

    sig = json.dumps(extra, sort_keys=True, separators=(",", ":")) if extra else ""
    cache_sig = f"{max_tokens_sig}\v{sig}"
    return gen_kw, cache_sig


async def build_all_tools(
    session_id: str,
    profile,
    user_id: str = "default",
    timings: Optional[Dict[str, Any]] = None,
    agent_mode: Optional[str] = None,
    llm_provider_name: Optional[str] = None,
):
    """Build tools: sub-agent delegation, tool nativi da registry, poi MCP.

    ``agent_mode`` is the resolved agent mode of the agent being built; it only
    affects the Deep Research tools, which Deep Research mode adds for every
    profile (``merge_builtin_deep_research_tools``).

    ``llm_provider_name`` is the LLM provider of the chat building this agent;
    it is handed to ``delegate_to_agent`` so sub-agents run on the same
    provider as the parent instead of the env default.
    """
    from .runtime.orchestration_tools import (
        ORCHESTRATION_BUILTIN_SERVER,
        merge_builtin_orchestration_tools,
    )
    from .runtime.cron_tools import CRON_BUILTIN_SERVER, merge_builtin_cron_tools

    _purge_aion_mcp_tool_functions(session_id)
    all_tools = []

    from src.runtime.tool_exposure import resident_mcp_servers

    resident_slugs = set(resident_mcp_servers(profile.mcp_servers or []))

    # Claude-style sub-agents: profiles with a ``subagents`` allowlist get the
    # native ``delegate_to_agent`` tool. Child sessions (``sub_*``) never get
    # it, which enforces delegation depth 1. See docs/agents/subagents.md.
    from .runtime.subagent_orchestrator import is_subagent_session

    if getattr(profile, "subagents", None) and not is_subagent_session(session_id):
        try:
            from .runtime.native_tools.factory_table import (
                build_delegate_to_agent_tool,
            )

            all_tools.append(
                build_delegate_to_agent_tool(
                    session_id,
                    user_id,
                    profile,
                    llm_provider_name=llm_provider_name,
                )
            )
        except ValueError as e:
            # No existing sub-agent profile left in the allowlist.
            logger.info("delegate_to_agent not built for %s: %s", profile.slug, e)

    from .runtime.native_tools import load_native_tools

    all_tools.extend(load_native_tools(profile, session_id, user_id))

    from .runtime.settlement_tool_registry import build_settlement_tools

    all_tools.extend(build_settlement_tools())

    # Servers the user switched off are already removed from ``profile`` by
    # ``src.access.mcp_filter.effective_profile_for_user`` (called in
    # get_agent); direct callers (tests) get the profile as given.
    mcp_discover_names = [
        server_name
        for server_name in resident_slugs
        if server_name not in (ORCHESTRATION_BUILTIN_SERVER, CRON_BUILTIN_SERVER)
    ]

    async def _discover_mcp_server(server_name: str) -> list:
        server_config = mcp_manager.get_server_config(server_name)
        if not server_config:
            logger.warning(
                f"MCP Server '{server_name}' requested but not found in registry."
            )
            return []
        return await build_mcp_tools(
            server_name,
            server_config,
            session_id,
            user_id=user_id,
            profile_slug=getattr(profile, "slug", None),
            timings=timings,
        )

    if mcp_discover_names:
        discovered_batches = await asyncio.gather(
            *[_discover_mcp_server(name) for name in mcp_discover_names],
            return_exceptions=True,
        )
        for server_name, batch in zip(
            mcp_discover_names, discovered_batches, strict=True
        ):
            if isinstance(batch, Exception):
                err = str(batch).strip() or type(batch).__name__
                logger.error("MCP discovery failed for %s: %s", server_name, err)
                try:
                    from .runtime.mcp_health import record_mcp_load_error

                    record_mcp_load_error(session_id, server_name, err)
                except Exception:
                    pass
                continue
            all_tools.extend(batch)

    merge_builtin_orchestration_tools(all_tools, session_id, user_id)
    merge_builtin_cron_tools(all_tools, session_id, user_id)
    from .runtime.deep_research_tools import merge_builtin_deep_research_tools

    merge_builtin_deep_research_tools(
        all_tools, session_id, user_id, profile, agent_mode=agent_mode
    )
    from .runtime.sql_query_memory_tools import merge_builtin_sql_query_memory_tools

    merge_builtin_sql_query_memory_tools(all_tools, session_id, user_id, profile)
    logger.debug(
        "Built-in orchestration/cron tools merged for session=%s (profile=%s)",
        session_id[:8] + "..." if len(session_id) > 8 else session_id,
        getattr(profile, "name", "?"),
    )

    return all_tools


def _skills_content_hash(skill_names: list) -> str:
    """Hash contenuto skill per invalidare _AGENT_CACHE quando cambiano i file .md."""
    import hashlib

    from .runtime.skill_alias import resolve_skill_alias

    pieces = []
    for name in sorted(skill_names or []):
        actual = resolve_skill_alias(name)
        body = skill_registry.get_skill_full(actual) or ""
        pieces.append(f"{actual}:{hashlib.md5(body.encode()).hexdigest()[:8]}")
    return hashlib.md5("|".join(pieces).encode()).hexdigest()[:16]


async def _memory_forget_allowed(
    user_id: str,
    tenant_id: str,
    project_slug: Optional[str],
) -> bool:
    """Should ``memory_forget`` be built for this chat (decision D9)?

    ``project_slug`` is the workspace project of the chat
    (``conversations.project_id``). Classic chat: yes, the user manages
    their personal memory as before. Project chat: only for the project
    owner or a project admin
    (``src.projects.service.can_edit_project_memory``). Fails closed
    (no tool) if the check itself fails.
    """
    from src.memory.mnemos.scope import usable_project_slug

    try:
        project = usable_project_slug(project_slug)
        if not project:
            return True
        from src.projects.service import can_edit_project_memory

        return await can_edit_project_memory(user_id, project, tenant_id)
    except Exception as exc:
        logger.warning("memory_forget permission check failed: %s", exc)
        return False


async def get_agent(
    profile_name: str = "aion_std",
    session_id: str = "default",
    user_id: str = "default",
    tenant_id: str = "default",
    agent_mode: str = "normal",
    plan_mode: Optional[bool] = None,
    message_source: str = "user_input",
    llm_provider_name: Optional[str] = None,
):
    """
    The project of the chat comes only from ``conversations.project_id``
    (``prime_session_root``): it adds the project prompt and decides whether
    ``memory_forget`` is exposed (D9, ``_memory_forget_allowed``).

    Agent Factory: Carica il profilo, le skill e i tool MCP dinamicamente.
    Con AION_AGENT_CACHE=1 riusa agente + tool discovery per la stessa tripletta
    (session_id, profilo, user_id) cosÃ¬ i worker MCP restano caldi e non si ripete il log di init.
    """
    build_t0 = time.perf_counter()
    # Project chats live in data/projects/<slug>/sessions/<id>/ (PLAN_projects.md
    # §5): bind the session before tools, MCP workers or the sandbox touch it.
    from .projects.sessions import prime_session_root

    workspace_slug = await prime_session_root(session_id)
    logger.info(
        "agent_build_start profile=%s session=%s user=%s",
        profile_name,
        session_id,
        user_id,
    )
    from .agent_profile import ProfileNotFoundError

    try:
        if user_id and user_id != "default":
            from .access.policy import ProfileAccessDenied, resolve_profile_for
            from .access.principal import load_principal_for

            # Same rule as every HTTP endpoint (src.access): user_id may be the
            # identifier or the row id; the default profile falls back to the
            # first allowed one.
            principal = await load_principal_for(user_id, tenant_id)
            try:
                profile_name = resolve_profile_for(principal, profile_name)
            except ProfileAccessDenied as denied:
                raise ProfileNotFoundError(profile_name, denied.allowed) from None

        profile = profile_manager.resolve_profile(profile_name)
    except ProfileNotFoundError:
        raise

    # Per-user view of the MCP servers (integrations the user switched off),
    # applied before profile_sig so it is part of the agent cache key and is
    # honoured by resident, deferred and prompt-manifest paths alike.
    from .access.mcp_filter import effective_profile_for_user

    # Preferences are stored under the deployment tenant (as in
    # /v1/integrations), not the per-call tenant_id.
    profile = await effective_profile_for_user(
        profile,
        user_id,
        (os.getenv("AION_DEFAULT_TENANT_ID") or "default").strip() or "default",
    )

    # Private profile (Phase 3): only its owner may run it, and only with the
    # skills / MCP servers / native tools the owner's rules allow *now*
    # (revocations apply at once). Global profiles are never filtered here.
    if profile_manager.private_profile_owner(profile.slug) is not None:
        from .access.policy import ProfileAccessDenied, resolve_profile_for
        from .access.principal import load_principal_for
        from .access.private_profiles import effective_private_profile

        owner_principal = await load_principal_for(user_id, tenant_id)
        try:
            resolve_profile_for(owner_principal, profile.slug)
        except ProfileAccessDenied as denied:
            raise ProfileNotFoundError(profile.slug, denied.allowed) from None
        profile = effective_private_profile(profile, owner_principal)

    # LLM provider of the turn: the request wins; without one the profile's
    # default ("Modelli LLM") applies, else the system default (None). The
    # chat-ui sentinel ``__default__`` forces the system default. Resolved
    # before ``cache_key`` so the agent cache follows the effective provider.
    from .runtime.profile_llm import resolve_provider_for_profile

    llm_provider_name = resolve_provider_for_profile(llm_provider_name, profile)

    skill_registry.reload_if_stale()

    # Decision D9 (PLAN_projects.md): in a classic chat ``memory_forget`` works
    # on the user's personal notes as always; in a project chat the shared
    # project memory may be deleted only by the project owner, so the tool is
    # built only for them. The chat's project comes from the request, else from
    # the conversation metadata. The flag is part of the cache key, so a
    # change of project or of ownership rebuilds the tools.
    from .runtime.mnemos_tools import set_memory_forget_allowed

    forget_allowed = await _memory_forget_allowed(user_id, tenant_id, workspace_slug)

    # Project workspace chat: project section of the system prompt (name,
    # read-only project/ context, SOUL.md, document list). Its hash is part of
    # the cache key so an edit of SOUL.md or a new / ready document applies
    # from the next turn (PLAN_projects.md §6).
    project_prompt, project_prompt_sig = "", ""
    if workspace_slug:
        from .projects.documents import list_documents as _list_project_docs
        from .projects.service import get_project as _get_project
        from .projects.workspace import build_project_prompt

        _wp = await _get_project(slug=workspace_slug, tenant_id=tenant_id)
        if _wp is not None:
            project_prompt, project_prompt_sig = build_project_prompt(
                # ``display_name`` was dropped in phase 6 (w1t2z3r051): the
                # slug is the fallback for rows whose name is still empty.
                _wp.name or _wp.slug,
                _wp.slug,
                await _list_project_docs(_wp.id),
            )
    # Agent knowledge documents (global agents only, src/agent_documents.py):
    # bind the read-only agent/ root of this session before any MCP worker or
    # sandbox spawns (they get AION_AGENT_ROOT / the /agent mounts), and list
    # the documents in the prompt. The list hash joins the cache key so a new,
    # deleted or newly extracted document applies from the next turn.
    agent_docs_prompt, agent_docs_sig = "", ""
    try:
        from . import agent_documents as _agent_docs
        from .session_workspace import bind_session_agent

        if _agent_docs.is_global_agent(profile.slug):
            _agent_root = _agent_docs.ensure_agent_dirs(profile.slug)
            bind_session_agent(session_id, _agent_root)
            _adocs = await _agent_docs.list_documents(profile.slug)
            agent_docs_prompt = _agent_docs.documents_prompt(_adocs)
            agent_docs_sig = _agent_docs.documents_signature(_adocs)
        else:
            bind_session_agent(session_id, None)
    except ValueError:
        # Invalid session id / slug: no agent documents for this chat.
        pass
    except Exception as exc:  # noqa: BLE001 - documents must never break a chat
        logger.warning("agent documents of %s not loaded: %s", profile.slug, exc)
    set_memory_forget_allowed(session_id, user_id, forget_allowed)
    # device_look falls back to the agent's own model for vision.
    from .devices.turn import set_session_provider

    set_session_provider(session_id, llm_provider_name)

    # Device tools follow the agent's ports (src/devices/ports.py): none
    # without a port, all of them with one. The hash joins the cache key.
    from .devices import ports as _device_ports
    from .devices.settings import tenant_id as _device_tenant

    try:
        port_defs = await _device_ports.list_definitions(
            _device_tenant(), profile_slug=profile.slug
        )
    except Exception as exc:  # noqa: BLE001 - devices must never break a chat
        logger.warning("device ports of %s not loaded: %s", profile.slug, exc)
        port_defs = []
    # "Both cameras" is this person's choice and changes the tool schemas.
    device_both = False
    if port_defs:
        from .devices import bindings as _device_bindings

        try:
            device_both = await _device_bindings.offers_views(
                _device_tenant(), profile.slug, port_defs, user_id
            )
        except Exception as exc:  # noqa: BLE001 - tools work without ``view``
            logger.warning("device camera choice unavailable: %s", exc)
    profile = _device_ports.with_device_tools(
        profile, port_defs, both_views=device_both
    )

    # A turn started by a device trigger may only observe (triggers/allowlist).
    from .devices.turn import DEVICE_TRIGGER, trigger_may_speak

    observe_only = (message_source or "").strip() == DEVICE_TRIGGER
    may_speak = observe_only and trigger_may_speak()
    if observe_only:
        from .devices.triggers.allowlist import restrict_profile

        profile = restrict_profile(profile)

    from src.runtime.user_language import load_user_ui_language

    user_lang = await load_user_ui_language(user_id)

    from .runtime.native_tools import native_registry_content_hash

    gen_kw, gen_cache_sig = _build_chat_generation_kwargs()
    nt_groups = ",".join(getattr(profile, "native_tool_groups", None) or [])
    profile_sig = (
        ",".join(profile.mcp_servers)
        + "|"
        + ",".join(profile.skills or [])
        + "|nt:"
        + nt_groups
        + "|ntr:"
        + native_registry_content_hash()
        # Sub-agent allowlist: the delegate_to_agent tool schema (enum +
        # catalog) depends on it, so an edit must rebuild the agent.
        + "|sub:"
        + ",".join(getattr(profile, "subagents", None) or [])
    )
    # Resolved list (globs + runtime system skills such as ``delegation``), so an
    # edit to any skill body the prompt actually inlines rebuilds the agent.
    skills_hash = _skills_content_hash(profile.resolved_skills())
    skill_prompt_mode = os.getenv("AION_SKILL_SYSTEM_PROMPT_MODE", "index").lower()
    critical_sig = ",".join(sorted(profile._resolved_critical_skill_names()))

    from src.runtime.agent_mode_resolve import resolve_agent_mode

    resolved_agent_mode = resolve_agent_mode(
        agent_mode,
        plan_mode,
        message_source=message_source,
    )
    # Env default (e.g. AION_DEFAULT_AGENT_MODE=plan) only for real user turns â€” not post-approval execution.
    if (message_source or "user_input").strip() in ("user_input",):
        env_default_mode = (
            (os.getenv("AION_DEFAULT_AGENT_MODE") or "normal").strip().lower()
        )
        if resolved_agent_mode == "normal" and env_default_mode in (
            "plan",
            "ask",
            "debug",
            "deep_research",
        ):
            resolved_agent_mode = env_default_mode

    # Deep Research mode is honoured for every profile: build_all_tools adds
    # trigger_research / manage_research in that mode even when the profile
    # has no deep_research connector (see src/runtime/deep_research_tools.py).
    # resolved_agent_mode is part of cache_key, so the normal-mode agent of the
    # same session never inherits those tools.

    cache_key = (
        f"{session_id}\0{profile.slug}\0{profile_sig}\0{user_id}\0{tenant_id}"
        f"\0{gen_cache_sig}\0{skills_hash}\0{skill_prompt_mode}\0{critical_sig}"
        f"\0{user_lang or ''}\0{resolved_agent_mode}\0{llm_provider_name or ''}"
        f"\0fg:{int(forget_allowed)}\0prj:{workspace_slug or ''}:{project_prompt_sig}"
        f"\0adocs:{agent_docs_sig}"
        f"\0ports:{_device_ports.signature(port_defs)}:{int(device_both)}"
        f"\0trigger:{int(observe_only)}{int(may_speak)}"
    )
    build_waiter: Optional[asyncio.Future] = None
    build_leader = False
    if _AGENT_CACHE_ENABLED:
        cache_hit = None
        async with _AGENT_CACHE_LOCK:
            # One active profile per session: forget agents of other profiles
            # so nothing (tools, MCP context, skills) is shared with this one.
            _evict_other_profile_agents_locked(session_id, profile.slug)
            hit = _AGENT_CACHE.get(cache_key)
            if hit is not None:
                _AGENT_CACHE.move_to_end(cache_key)
                logger.debug(
                    "get_agent: cache hit session=%s profile=%s mode=%s",
                    session_id[:8] + "...",
                    profile.slug,
                    resolved_agent_mode,
                )
                cache_hit = hit
            else:
                build_waiter = _AGENT_BUILD_INFLIGHT.get(cache_key)
                if build_waiter is None:
                    build_waiter = asyncio.get_running_loop().create_future()
                    _AGENT_BUILD_INFLIGHT[cache_key] = build_waiter
                    build_leader = True
        if cache_hit is not None:
            await _realign_session_profile(session_id, profile, user_id, tenant_id)
            return cache_hit
        if not build_leader:
            assert build_waiter is not None
            logger.debug(
                "get_agent: await in-flight build session=%s profile=%s",
                session_id[:8] + "...",
                profile.slug,
            )
            return await build_waiter

    try:
        return await _finish_get_agent_build(
            cache_key=cache_key,
            build_waiter=build_waiter,
            build_leader=build_leader,
            session_id=session_id,
            profile=profile,
            user_id=user_id,
            tenant_id=tenant_id,
            resolved_agent_mode=resolved_agent_mode,
            user_lang=user_lang,
            gen_kw=gen_kw,
            skill_prompt_mode=skill_prompt_mode,
            llm_provider_name=llm_provider_name,
            observe_only=observe_only,
            may_speak=may_speak,
            # Project section, then the agent knowledge documents list: both
            # go right after the profile's own instructions.
            project_prompt=project_prompt + agent_docs_prompt,
            phases={
                "t0": build_t0,
                "profile_ms": int(round((time.perf_counter() - build_t0) * 1000)),
            },
        )
    except BaseException as exc:
        if build_leader and build_waiter is not None and not build_waiter.done():
            build_waiter.set_exception(exc)
        raise
    finally:
        if build_leader:
            async with _AGENT_CACHE_LOCK:
                if _AGENT_BUILD_INFLIGHT.get(cache_key) is build_waiter:
                    _AGENT_BUILD_INFLIGHT.pop(cache_key, None)


async def _finish_get_agent_build(
    *,
    cache_key: str,
    build_waiter: Optional[asyncio.Future],
    build_leader: bool,
    session_id: str,
    profile: Any,
    user_id: str,
    tenant_id: str,
    resolved_agent_mode: str,
    user_lang: Optional[str],
    gen_kw: Dict[str, Any],
    skill_prompt_mode: str,
    llm_provider_name: Optional[str] = None,
    project_prompt: str = "",
    phases: Optional[Dict[str, Any]] = None,
    observe_only: bool = False,
    may_speak: bool = False,
) -> Tuple[Any, str]:
    """Build (or join the in-flight build of) the agent of ``get_agent``.

    ``project_prompt``: project section of the system prompt for project
    workspace chats (``src.projects.workspace.build_project_prompt``), empty
    for classic chats.
    """
    phases = phases or {}
    build_timings: Dict[str, Any] = {"list_tools_ms": {}, "wrapper_ms": 0}
    from src.runtime.tool_exposure import resident_mcp_servers

    warm_servers = resident_mcp_servers(profile.mcp_servers or [])
    t_warm = time.perf_counter()
    # Pre-avvio MCP stdio del profilo (pool per sessione), poi discovery tool
    await mcp_manager.warm_session(
        session_id,
        warm_servers,
        profile_slug=profile.slug,
        user_id=user_id,
        tenant_id=tenant_id,
    )
    phases["warm_ms"] = int(round((time.perf_counter() - t_warm) * 1000))
    tools = await build_all_tools(
        session_id,
        profile,
        user_id=user_id,
        timings=build_timings,
        agent_mode=resolved_agent_mode,
        llm_provider_name=llm_provider_name,
    )

    # 5. Plan Mode: rimuovi fisicamente i tool mutanti dalla lista passata al LLM.
    # Il blocco avviene a livello di protocollo (il LLM non vede i tool nella sua context window),
    # non solo per direttiva nel prompt. La lista Ã¨ configurabile via AION_PLAN_MODE_BLOCKED_TOOLS.
    if resolved_agent_mode == "plan":
        from src.runtime.plan_mode import (
            PLAN_MODE_DRAFT_TOOL_NAMES,
            effective_plan_mode_blocked_tool_names,
            plan_mode_blocked_tool_names,
            plan_mode_tool_first,
        )

        _blocked_names = effective_plan_mode_blocked_tool_names()
        if plan_mode_tool_first():
            _overridden = plan_mode_blocked_tool_names() & set(
                PLAN_MODE_DRAFT_TOOL_NAMES
            )
            if _overridden:
                logger.warning(
                    "Plan Mode tool-first: ignoring AION_PLAN_MODE_BLOCKED_TOOLS for %s",
                    ", ".join(sorted(_overridden)),
                )
        if _blocked_names:
            allowed_tools: list = []
            removed_names: list[str] = []
            for t in tools:
                if getattr(t, "name", None) in _blocked_names:
                    removed_names.append(t.name)
                else:
                    allowed_tools.append(t)
            tools = allowed_tools
            if removed_names:
                logger.info(
                    "ðŸ”’ Plan Mode: rimossi %d tool mutanti dalla lista agente: %s",
                    len(removed_names),
                    ", ".join(sorted(removed_names)),
                )
    elif resolved_agent_mode == "deep_research":
        from src.runtime.deep_research_mode import deep_research_blocked_tool_names

        _blocked_names = deep_research_blocked_tool_names()
        if _blocked_names:
            allowed_tools = []
            removed_names = []
            for t in tools:
                if getattr(t, "name", None) in _blocked_names:
                    removed_names.append(t.name)
                else:
                    allowed_tools.append(t)
            tools = allowed_tools
            if removed_names:
                logger.info(
                    "🔒 Deep Research Mode: rimossi %d tool dalla lista agente: %s",
                    len(removed_names),
                    ", ".join(sorted(removed_names)),
                )

    from .runtime.sql_query_memory_tools import profile_wants_sql_query_memory

    if profile_wants_sql_query_memory(profile):
        from .runtime.datasource_memory_mode import datasource_blocked_promql_tool_names

        blocked_promql = datasource_blocked_promql_tool_names()
        native_sql_names = {
            "sql_memory_search",
            "sql_memory_save",
            "sql_memory_list_saved",
        }
        mcp_sql_dupes = {
            "search_known_sql",
            "save_successful_sql",
            "list_saved_sql",
            "mark_sql_query_successful",
        }
        has_native_sql = any(
            getattr(t, "name", None) in native_sql_names for t in tools
        )
        filtered_tools: list = []
        removed_datasource: list[str] = []
        for t in tools:
            name = getattr(t, "name", None) or ""
            base = name.split("-")[-1].strip().lower()
            if base in blocked_promql:
                removed_datasource.append(name)
                continue
            if has_native_sql and base in mcp_sql_dupes:
                removed_datasource.append(name)
                continue
            filtered_tools.append(t)
        if removed_datasource:
            logger.info(
                "Datasource profile: removed %d PromQL/duplicate memory tools: %s",
                len(removed_datasource),
                ", ".join(sorted(removed_datasource)),
            )
        tools = filtered_tools

    from src.runtime.artifact_tool_policy import stream_artifact_tools_blocked

    _artifact_blocked = stream_artifact_tools_blocked()
    if _artifact_blocked:
        kept: list = []
        removed_artifact: list[str] = []
        for t in tools:
            name = getattr(t, "name", None) or ""
            base = name.split("-")[-1].strip().lower()
            if name in _artifact_blocked or base in _artifact_blocked:
                removed_artifact.append(name)
            else:
                kept.append(t)
        if removed_artifact:
            logger.info(
                "Artifact protocol: removed write tool(s): %s",
                ", ".join(sorted(removed_artifact)),
            )
        tools = kept

    # 1. Resolve LLM Configuration from Environment
    from src.runtime.llm_adapter import (
        normalize_litellm_provider,
        resolve_llm_adapter,
        resolve_llm_credentials,
        resolve_llm_timeout,
    )

    # URL, model AND key come from the same source (default DB provider, else
    # .env): pairing the DB provider's URL/model with AION_LLM_API_KEY sent the
    # wrong key to key-scoped routers (docs/configuration/llm-provider-precedence.md).
    llm_url, llm_model, llm_api_key = resolve_llm_credentials()
    llm_adapter = resolve_llm_adapter()
    logger.info("LLM adapter: %s", llm_adapter)
    llm_timeout = resolve_llm_timeout()

    logger.info(
        f"ðŸš€ Initializing Generator: {llm_model} at {llm_url} Provider: {llm_provider_name} (Timeout: {llm_timeout}s, Mode: {resolved_agent_mode})"
    )
    eb = gen_kw.get("extra_body")
    if isinstance(eb, dict) and eb.get("thinking_token_budget") is not None:
        logger.info(
            "vLLM thinking_token_budget=%s (extra_body); server deve avere --reasoning-config "
            "e --reasoning-parser qwen3",
            eb.get("thinking_token_budget"),
        )

    tools_strict_raw = os.getenv("AION_TOOLS_STRICT", "1").strip().lower()
    tools_strict = tools_strict_raw in ("1", "true", "yes", "on")
    # Local vLLM/OpenAI-compatible servers often emit truncated tool JSON with strict mode.
    _llm_url_l = (llm_url or "").lower()
    if tools_strict and any(
        x in _llm_url_l for x in ("localhost", "127.0.0.1", "192.168.", "10.", "172.")
    ):
        if os.getenv("AION_VLLM_TOOLS_STRICT", "0").strip().lower() not in (
            "1",
            "true",
            "yes",
            "on",
        ):
            tools_strict = False
            logger.info(
                "tools_strict disabled for local LLM endpoint (set AION_VLLM_TOOLS_STRICT=1 to force)"
            )

    provider_loaded = False
    row = None
    # Se llm_provider_name Ã¨ specificato, carica il provider dal database
    if llm_provider_name:
        logger.info("Caricamento provider LLM dal database: %s", llm_provider_name)
        from src.data.engine import get_async_session_maker
        from src.data.models import LlmProvider
        from src.runtime.credential_store import (
            CredentialDecryptionError,
            decrypt_value,
        )

        async with get_async_session_maker()() as session:
            row = (
                (
                    await session.execute(
                        select(LlmProvider).where(
                            LlmProvider.tenant_id == "default",
                            LlmProvider.slug == llm_provider_name,
                        )
                    )
                )
                .scalars()
                .first()
            )
        if row:
            if not row.enabled:
                logger.warning(
                    "Provider LLM %s Ã¨ disattivato, uso configurazione env",
                    llm_provider_name,
                )
            else:
                provider_api_base = row.api_base_url
                litellm_provider = normalize_litellm_provider(
                    row.provider, provider_api_base
                )
                from src.runtime.llm_adapter import format_litellm_model_string

                provider_model = format_litellm_model_string(
                    row.provider, row.model_name, provider_api_base
                )
                provider_timeout = row.timeout
                if row.api_key_encrypted:
                    try:
                        api_key = decrypt_value(row.api_key_encrypted)
                    except CredentialDecryptionError as exc:
                        logger.error(
                            "Provider LLM %s: impossibile decifrare api_key (%s)",
                            llm_provider_name,
                            exc,
                        )
                        raise RuntimeError(
                            f"Chiave API del provider LLM '{llm_provider_name}' non "
                            f"decifrabile: {exc}"
                        ) from exc
                    api_key_secret = Secret.from_token(api_key)
                else:
                    api_key_secret = Secret.from_token(
                        os.getenv("AION_LLM_API_KEY", "placeholder-token")
                    )

                # extra_body Ã¨ vLLM/OpenAI-specific â€” va rimosso per provider che non lo supportano
                provider_gen_kw = None
                if gen_kw:
                    provider_gen_kw = {
                        k: v for k, v in gen_kw.items() if k != "extra_body"
                    }
                    if row.thinking_token_budget:
                        if row.provider in ("openai", "azure"):
                            eb = provider_gen_kw.get("extra_body") or {}
                            eb["thinking_token_budget"] = row.thinking_token_budget
                            provider_gen_kw["extra_body"] = eb
                        elif row.provider in ("anthropic", "google"):
                            budget = row.thinking_token_budget
                            provider_gen_kw["thinking"] = {
                                "type": "enabled",
                                "budget_tokens": budget,
                            }
                            max_tokens = row.max_chat_tokens or 8192
                            if max_tokens <= budget:
                                max_tokens = budget + 2048
                            provider_gen_kw["max_tokens"] = max_tokens
                elif row.thinking_token_budget:
                    provider_gen_kw = {}
                    if row.provider in ("openai", "azure"):
                        provider_gen_kw["extra_body"] = {
                            "thinking_token_budget": row.thinking_token_budget
                        }
                    elif row.provider in ("anthropic", "google"):
                        budget = row.thinking_token_budget
                        provider_gen_kw["thinking"] = {
                            "type": "enabled",
                            "budget_tokens": budget,
                        }
                        max_tokens = row.max_chat_tokens or 8192
                        if max_tokens <= budget:
                            max_tokens = budget + 2048
                        provider_gen_kw["max_tokens"] = max_tokens

                if row.max_chat_tokens is not None:
                    if provider_gen_kw is None:
                        provider_gen_kw = {}
                    max_out = row.max_chat_tokens
                    if row.thinking_token_budget and row.provider in (
                        "anthropic",
                        "google",
                    ):
                        budget = row.thinking_token_budget
                        if max_out <= budget:
                            max_out = budget + 2048
                    elif row.thinking_token_budget and row.provider in (
                        "openai",
                        "azure",
                    ):
                        # vLLM/Qwen: tool-call JSON (write/edit) needs a large completion budget
                        # separate from thinking_token_budget; DB max_chat_tokens is often too low.
                        try:
                            floor = int(
                                os.getenv("AION_VLLM_TOOL_ARG_TOKEN_FLOOR", "8192")
                            )
                        except ValueError:
                            floor = 8192
                        if max_out < floor:
                            max_out = floor
                            logger.info(
                                "max_tokens raised %d -> %d for vLLM provider %s "
                                "(thinking_token_budget=%s; tool-arg floor)",
                                row.max_chat_tokens,
                                max_out,
                                row.slug,
                                row.thinking_token_budget,
                            )
                    provider_gen_kw["max_tokens"] = max_out

                chat_generator = LiteLLMChatGeneratorWrapper(
                    api_base_url=provider_api_base,
                    model=provider_model,
                    timeout=provider_timeout,
                    api_key=api_key_secret,
                    generation_kwargs=provider_gen_kw,
                    tools_strict=tools_strict,
                )
                logger.info(
                    "Using LiteLLMChatGeneratorWrapper for model: %s (provider: %s, stored: %s)",
                    provider_model,
                    litellm_provider,
                    row.provider,
                )
                provider_loaded = True

                logger.info(
                    "Provider LLM caricato: %s (%s/%s)",
                    row.display_name,
                    row.provider,
                    row.model_name,
                )
        else:
            # Provider non trovato, uso configurazione env
            logger.info(
                "Provider LLM %s non trovato, uso configurazione env", llm_provider_name
            )

    # Fallback: crea chat_generator dalla configurazione env se non giÃ  caricato dal DB
    if not provider_loaded:
        # Key resolved together with llm_url/llm_model above: the DB default
        # provider's key when that provider is in use, AION_LLM_API_KEY only for
        # the pure .env configuration.
        api_key_secret = Secret.from_token(llm_api_key or "placeholder-token")
        chat_generator = LiteLLMChatGeneratorWrapper(
            api_base_url=llm_url,
            model=llm_model,
            timeout=llm_timeout,
            api_key=api_key_secret,
            generation_kwargs=gen_kw if gen_kw else None,
            tools_strict=tools_strict,
        )
        logger.info(
            "Using env-based LiteLLMChatGeneratorWrapper for model: %s", llm_model
        )

    from src.runtime.tool_exposure import (
        attach_deferred_pool,
        defer_tool_groups_enabled,
        format_deferred_catalog,
        make_tool_search_tool,
        partition_resident_tools,
        remember_deferred_tools,
    )

    deferred_pool: list = []
    if defer_tool_groups_enabled() and not observe_only:
        tools, deferred_pool = partition_resident_tools(tools)
        # Pool scoped to this profile: the same chat session may also build
        # agents for other profiles (default warm-up), whose deferred tools
        # must not become loadable here.
        remember_deferred_tools(session_id, deferred_pool, profile.slug)
        tools.append(
            make_tool_search_tool(
                session_id=session_id,
                user_id=user_id,
                tenant_id=tenant_id,
                profile=profile,
            )
        )

    # 3. Inizializza l'Agente Haystack (skill: index o full via AION_SKILL_SYSTEM_PROMPT_MODE)
    t_prompt = time.perf_counter()
    _prompt_provider = ""
    _prompt_model = llm_model
    if provider_loaded and row is not None:
        _prompt_provider = str(getattr(row, "provider", "") or "")
        _prompt_model = str(getattr(row, "model_name", "") or llm_model)
    system_prompt = profile.generate_system_prompt(
        user_id=user_id,
        provider=_prompt_provider,
        model_id=_prompt_model,
    )
    # Right after the profile's own instructions (PLAN_projects.md §6).
    system_prompt += project_prompt
    if user_lang:
        from src.runtime.user_language import build_ui_language_prompt_section

        system_prompt += build_ui_language_prompt_section(user_lang)

    # 4. Mode-specific prompts dynamically injected
    if resolved_agent_mode == "plan":
        from src.runtime.plan_mode import build_plan_mode_system_prompt

        system_prompt += build_plan_mode_system_prompt()
    elif resolved_agent_mode == "deep_research":
        from src.runtime.deep_research_mode import build_deep_research_system_prompt

        system_prompt += build_deep_research_system_prompt()
    elif resolved_agent_mode == "ask":
        system_prompt += (
            "\n\n## ASK MODE (clarification / Q&A)\n"
            "You are in ASK MODE. Answer questions, explain code, and discuss technical details "
            "without making write changes or running mutating commands unless the user explicitly "
            "asks for a theoretical example.\n"
            "Rules:\n"
            "1. Answer clearly and thoroughly.\n"
            "2. Do not propose or start code edits or command execution unless asked for explanation only."
        )
    elif resolved_agent_mode == "debug":
        system_prompt += (
            "\n\n## DEBUG MODE (error resolution)\n"
            "You are in DEBUG MODE. Analyze error logs, trace bugs, and verify reported failures.\n"
            "Rules:\n"
            "1. Examine code and logs carefully to find root cause.\n"
            "2. Explain fixes in detail before applying changes.\n"
            "3. Understand the problem fully before rushing corrective actions."
        )
    if deferred_pool:
        system_prompt += format_deferred_catalog(deferred_pool)
    phases["prompt_ms"] = int(round((time.perf_counter() - t_prompt) * 1000))

    # Datasource workflow lives in skill `datasource_memory_protocol` (critical_skills);
    # avoid duplicating the same 6-step block via runtime overlay.

    # === OPIK TELEMETRY WRAPPERS ===
    try:
        from src.observability.opik_setup import OPIK_AVAILABLE

        if OPIK_AVAILABLE:
            import functools
            from opik import track
            from opik.opik_context import update_current_span

            # Wrap OpenAIChatGenerator.run to trace LLM calls while preserving signature
            original_run = chat_generator.run

            # This helper executes the actual LLM call and is decorated with @track
            @track(type="llm", name=f"llm-{llm_model}")
            def _execute_tracked_llm(
                messages, streaming_callback, generation_kwargs, tools, **kwargs
            ):
                try:
                    update_current_span(
                        metadata={
                            "model": llm_model,
                            "api_base_url": llm_url,
                            "generation_kwargs": generation_kwargs or {},
                        }
                    )
                except Exception:
                    pass
                return original_run(
                    messages,
                    streaming_callback=streaming_callback,
                    generation_kwargs=generation_kwargs,
                    tools=tools,
                    **kwargs,
                )

            # The actual method wrapper doesn't have the decorator directly, preventing signature issues.
            # functools.wraps preserves signature, making `inspect.signature` check in Agent constructor succeed.
            @functools.wraps(original_run)
            def opik_wrapped_run(
                messages,
                streaming_callback=None,
                generation_kwargs=None,
                tools=None,
                **kwargs,
            ):
                res = _execute_tracked_llm(
                    messages,
                    streaming_callback=streaming_callback,
                    generation_kwargs=generation_kwargs,
                    tools=tools,
                    **kwargs,
                )
                try:
                    if isinstance(res, dict) and "replies" in res:
                        for msg in res["replies"]:
                            meta = getattr(msg, "meta", None) or {}
                            usage = meta.get("usage", {}) or {}
                            if isinstance(usage, dict) and usage:
                                p_tok = usage.get("prompt_tokens", 0) or 0
                                c_tok = usage.get("completion_tokens", 0) or 0
                                details = (
                                    usage.get("completion_tokens_details", {}) or {}
                                )
                                r_tok = (
                                    details.get("reasoning_tokens", 0)
                                    or usage.get("reasoning_tokens", 0)
                                    or 0
                                )

                                from src.runtime.turn_compaction import _turn_runtime

                                if _turn_runtime is not None:
                                    rt = _turn_runtime.get()
                                    if isinstance(rt, dict):
                                        loop = rt.get("loop")
                                        queue = rt.get("queue")
                                        if loop and queue:
                                            loop.call_soon_threadsafe(
                                                queue.put_nowait,
                                                {
                                                    "type": "llm_tokens",
                                                    "prompt_tokens": p_tok,
                                                    "completion_tokens": c_tok,
                                                    "reasoning_tokens": r_tok,
                                                },
                                            )
                except Exception as tok_err:
                    logger.debug(
                        "Failed to extract token usage in opik_wrapped_run: %s", tok_err
                    )
                return res

            chat_generator.run = opik_wrapped_run

            # Wrap all tools to trace execution, using closure factory to prevent scope leaks
            wrapped_tools = []
            for tool in tools:
                original_fn = tool.function

                def make_wrapped_tool(orig_fn, name):
                    @track(type="tool", name=name)
                    @functools.wraps(orig_fn)
                    def opik_wrapped_tool_fn(*args, **kwargs):
                        return orig_fn(*args, **kwargs)

                    return opik_wrapped_tool_fn

                tool.function = make_wrapped_tool(original_fn, tool.name)
                wrapped_tools.append(tool)

            tools = wrapped_tools
            logger.info(
                "Opik telemetry wrappers successfully applied to chat_generator and tools with signature preservation."
            )
    except Exception as opik_err:
        logger.warning("Failed to apply Opik telemetry wrappers: %s", opik_err)

    # === LLM CALL TELEMETRY WRAPPERS ===
    try:
        import functools

        original_generator_run = chat_generator.run

        def _llm_call_marker(tools: Any) -> Dict[str, Any]:
            """Queue marker of an LLM call; ``agent_step`` numbers the steps of
            the agent loop (calls with tools) for the chat-ui "step N" label."""
            from src.runtime.max_steps_guard import next_agent_step

            marker: Dict[str, Any] = {"type": "llm_call"}
            step = next_agent_step(tools)
            if step:
                marker["agent_step"] = step
            return marker

        @functools.wraps(original_generator_run)
        def telemetry_wrapped_run(*args, **kwargs):
            from src.runtime.turn_compaction import (
                resolve_turn_runtime,
                sync_live_turn_messages,
            )

            rt = resolve_turn_runtime()
            if isinstance(rt, dict):
                try:
                    loop = rt.get("loop")
                    queue = rt.get("queue")
                    if loop and queue:
                        sync_live_turn_messages(str(rt.get("session_id") or "") or None)
                        loop.call_soon_threadsafe(
                            queue.put_nowait, _llm_call_marker(kwargs.get("tools"))
                        )
                except Exception:
                    pass
            return original_generator_run(*args, **kwargs)

        chat_generator.run = telemetry_wrapped_run

        if hasattr(chat_generator, "run_async"):
            original_generator_run_async = chat_generator.run_async

            @functools.wraps(original_generator_run_async)
            async def telemetry_wrapped_run_async(*args, **kwargs):
                from src.runtime.turn_compaction import (
                    resolve_turn_runtime,
                    sync_live_turn_messages,
                )

                rt = resolve_turn_runtime()
                if isinstance(rt, dict):
                    try:
                        loop = rt.get("loop")
                        queue = rt.get("queue")
                        if loop and queue:
                            sync_live_turn_messages(
                                str(rt.get("session_id") or "") or None
                            )
                            loop.call_soon_threadsafe(
                                queue.put_nowait,
                                _llm_call_marker(kwargs.get("tools")),
                            )
                    except Exception:
                        pass
                return await original_generator_run_async(*args, **kwargs)

            chat_generator.run_async = telemetry_wrapped_run_async
    except Exception as telemetry_err:
        logger.warning("Failed to apply LLM call telemetry wrappers: %s", telemetry_err)

    from src.runtime.model_tool_policy import filter_tools_for_model

    _policy_provider = "openai"
    _policy_model = llm_model
    if provider_loaded:
        _policy_provider = litellm_provider
        _policy_model = row.model_name
    elif "/" in (llm_model or ""):
        _policy_provider, _policy_model = (llm_model or "").split("/", 1)
    tools = filter_tools_for_model(
        tools, provider=_policy_provider, model_id=_policy_model
    )

    if observe_only:
        from .devices.triggers.allowlist import restrict_tools

        # Last step: whatever added a tool above, only these remain.
        tools = restrict_tools(tools, may_speak=may_speak)

    from src.runtime.tool_error_recovery import get_default_agent_hooks

    t_agent = time.perf_counter()
    agent = create_aion_agent(
        chat_generator=chat_generator,
        tools=tools,
        system_prompt=system_prompt,
        max_agent_steps=min(
            int(os.getenv("AION_MAX_AGENT_STEPS", "15")),
            getattr(profile, "max_agent_steps", 999) or 999,
        ),
        hooks=get_default_agent_hooks(),
    )
    if deferred_pool:
        attach_deferred_pool(agent, deferred_pool)
        # refresh_agent_turn_context rebuilds the system prompt every turn from
        # the profile: keep the deferred-name catalog so it is re-appended and
        # the model keeps seeing the same tool names on every turn.
        agent._aion_deferred_catalog = format_deferred_catalog(deferred_pool)
    phases["agent_ms"] = int(round((time.perf_counter() - t_agent) * 1000))

    pair = (agent, profile.slug)
    t0 = phases.get("t0")
    total_ms = int(round((time.perf_counter() - t0) * 1000)) if t0 else 0
    list_tools_ms = build_timings.get("list_tools_ms") or {}
    list_tools_fmt = ",".join(
        f"{name}={ms}" for name, ms in sorted(list_tools_ms.items())
    )
    logger.info(
        "agent_build_done profile=%s session=%s profile_ms=%s warm_ms=%s "
        "list_tools_ms=%s wrapper_ms=%s prompt_ms=%s agent_ms=%s total_ms=%s tools=%d",
        profile.slug,
        session_id,
        phases.get("profile_ms", 0),
        phases.get("warm_ms", 0),
        list_tools_fmt or "-",
        build_timings.get("wrapper_ms", 0),
        phases.get("prompt_ms", 0),
        phases.get("agent_ms", 0),
        total_ms,
        len(tools),
    )
    if _AGENT_CACHE_ENABLED:
        async with _AGENT_CACHE_LOCK:
            _AGENT_CACHE[cache_key] = pair
            _AGENT_CACHE.move_to_end(cache_key)
            while len(_AGENT_CACHE) > _AGENT_CACHE_MAX:
                _AGENT_CACHE.popitem(last=False)
    if build_leader and build_waiter is not None and not build_waiter.done():
        build_waiter.set_result(pair)
    return pair
