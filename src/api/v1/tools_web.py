"""Web search / web fetch as an HTTP API for integrations (``/v1/tools/*``).

Role: lets extensions such as AION Apps use the **same provider and settings the
admin configured once in AION Agents** (Tavily/Brave/SearXNG, fallback order,
host allow-lists) without ever receiving provider keys, and without spending
LLM tokens on an agent turn. Search reuses ``web_search_data`` and fetch reuses
the page extractors of ``src/runtime/native_tools/web_providers.py``; nothing is
configured twice.

Security model:
* deny by default: callers need an API key (personal or service account) with
  the dedicated ``tools:web`` scope (``require_scope``);
* fetch only reaches public addresses (see ``src/security/ssrf_fetch.py``);
* per-key rate limit (``AION_TOOLS_WEB_RATE_LIMIT_PER_MIN``, default 30);
* one audit row per call with sizes/provider/host only: never the key, the full
  query or the full URL (URLs and queries may embed secrets).
"""

from __future__ import annotations

import logging
import os
import re
import time
from collections import deque
from typing import Deque, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

from src.api.auth import AuthContext, Scope, require_scope
from src.data.audit import record_admin_action
from src.runtime.native_tools import web_providers as wp
from src.runtime.native_tools.allowlist import (
    effective_host_patterns,
    hostname_from_url,
    url_matches_hostlist,
)
from src.runtime.web_search_context import (
    WebSearchRequestContext,
    reset_web_search_request_context,
    set_web_search_request_context,
)
from src.security.ssrf_fetch import FetchBlocked, FetchFailed, safe_fetch, validate_url

logger = logging.getLogger("aion.tools_web")

router = APIRouter(prefix="/tools", tags=["v1-tools-web"])

_RATE_WINDOW_SEC = 60.0
# Sliding-window timestamps per API key id. In-process on purpose: the backend
# runs with a single worker (see CLAUDE.md "Operational notes").
_rate_hits: Dict[str, Deque[float]] = {}


def _rate_limit_per_min() -> int:
    try:
        return max(1, int(os.getenv("AION_TOOLS_WEB_RATE_LIMIT_PER_MIN", "30")))
    except ValueError:
        return 30


def _enforce_rate_limit(ctx: AuthContext) -> None:
    """Raise 429 when the calling key exceeded its per-minute budget."""
    key = ctx.api_key_id or ctx.user_id or "anon"
    now = time.monotonic()
    # Evict idle keys so the table cannot grow with every key ever seen.
    if len(_rate_hits) > 256:
        for k in [
            k for k, h in _rate_hits.items() if not h or now - h[-1] > _RATE_WINDOW_SEC
        ]:
            del _rate_hits[k]
    hits = _rate_hits.setdefault(key, deque())
    while hits and now - hits[0] > _RATE_WINDOW_SEC:
        hits.popleft()
    if len(hits) >= _rate_limit_per_min():
        retry = max(1, int(_RATE_WINDOW_SEC - (now - hits[0])))
        raise HTTPException(
            429,
            detail={"code": "rate_limited", "message": "Too many requests"},
            headers={"Retry-After": str(retry)},
        )
    hits.append(now)


async def _audit(ctx: AuthContext, operation: str, payload: dict) -> None:
    """Minimal audit entry (best effort); payload must never hold secrets or full queries."""
    await record_admin_action(
        tenant_id=ctx.tenant_id,
        actor=ctx.user_id,
        operation=operation,
        resource_type="api_key",
        resource_id=ctx.api_key_id,
        payload=payload,
    )


class WebSearchBody(BaseModel):
    query: str = Field(..., min_length=1, max_length=1000)
    max_results: Optional[int] = Field(None, ge=1, le=20)
    restrict_hosts: Optional[List[str]] = Field(None, max_length=50)


class WebFetchBody(BaseModel):
    url: str = Field(..., min_length=1, max_length=2048)
    max_chars: Optional[int] = Field(None, ge=500)


@router.get("/web-search/availability")
async def web_search_availability(
    ctx: AuthContext = Depends(require_scope(Scope.TOOLS_WEB)),
):
    """200 with the enabled providers (no secrets); 404 when none is configured.

    404 (not 503) is the contract the AION Apps client reads as "feature absent".
    """
    info = wp.web_search_availability()
    if not info["any_enabled"]:
        raise HTTPException(
            404,
            detail={
                "code": "web_search_not_configured",
                "message": "No web search provider is enabled by the admin",
            },
        )
    return info


def _search_sync(body: WebSearchBody) -> dict:
    """Run the shared search in a worker thread with the caller's host restriction."""
    token = set_web_search_request_context(
        WebSearchRequestContext(
            enabled=True, restrict_hosts=tuple(body.restrict_hosts or ())
        )
    )
    try:
        return wp.web_search_data(body.query, max_results=body.max_results)
    finally:
        reset_web_search_request_context(token)


@router.post("/web-search")
async def web_search(
    body: WebSearchBody,
    ctx: AuthContext = Depends(require_scope(Scope.TOOLS_WEB)),
):
    """Structured results ``[{title,url,snippet,provider}]`` from the admin's providers."""
    _enforce_rate_limit(ctx)
    data = await run_in_threadpool(_search_sync, body)
    err = data.get("error")
    results = data.get("results") or []
    await _audit(
        ctx,
        "tools.web_search",
        {
            "query_len": len(body.query),
            "provider": data.get("provider_used"),
            "results": len(results),
            "error": err,
        },
    )
    if err == "web_search_disabled":
        raise HTTPException(
            503,
            detail={
                "code": "web_search_not_configured",
                "message": "No web search provider is enabled by the admin",
            },
        )
    if err and not results:
        status = 403 if err == "host_not_in_org_allowlist" else 502
        # Provider error details can echo upstream text: expose only the code.
        raise HTTPException(status, detail={"code": err, "message": "Search failed"})
    return {
        "provider": data.get("provider_used"),
        "results": [
            {
                "title": r.get("title") or "",
                "url": r.get("url") or "",
                "snippet": r.get("snippet") or "",
                "provider": r.get("provider") or data.get("provider_used"),
            }
            for r in results
        ],
    }


def _fetch_url_policy(url: str) -> Optional[str]:
    """Admin policy for a fetch target; returns an error code or None (also per redirect)."""
    patterns, perr = effective_host_patterns([])
    if perr:
        return "host_not_in_org_allowlist"
    if patterns and not url_matches_hostlist(url, patterns):
        return "url_not_in_allowlist"
    allow = (os.getenv("AION_WEB_FETCH_ALLOWLIST_REGEX") or "").strip()
    if allow:
        try:
            if not re.search(allow, url):
                return "url_not_in_allowlist"
        except re.error:
            return "allowlist_regex_invalid"
    return None


@router.post("/web-fetch")
async def web_fetch(
    body: WebFetchBody,
    ctx: AuthContext = Depends(require_scope(Scope.TOOLS_WEB)),
):
    """Download a public page and return cleaned, truncated text."""
    host = hostname_from_url(body.url) or ""
    try:
        timeout = float(os.getenv("AION_WEB_FETCH_TIMEOUT_SEC", "25"))
        max_bytes = int(os.getenv("AION_WEB_FETCH_MAX_BYTES", "1500000"))
    except ValueError:
        timeout, max_bytes = 25.0, 1_500_000
    max_chars = wp._web_fetch_max_chars()
    if body.max_chars:
        max_chars = min(max_chars, body.max_chars)
    outcome = "ok"
    try:
        # Reject malformed URLs before spending the caller's rate-limit budget.
        validate_url(body.url)
        _enforce_rate_limit(ctx)
        page = await safe_fetch(
            body.url,
            timeout=timeout,
            max_bytes=max_bytes,
            url_allowed=_fetch_url_policy,
        )
        ctype = page.content_type
        if "application/pdf" in ctype or page.body[:5] == b"%PDF-":
            raise FetchFailed("unsupported_content", "PDF is not text-extractable")
        if ctype and not (
            "html" in ctype
            or ctype.startswith("text/")
            or "json" in ctype
            or "xml" in ctype
        ):
            raise FetchFailed("unsupported_content", f"content type {ctype}")
        raw = page.body.decode("utf-8", errors="replace")
        if "html" in ctype:
            text, mode = await run_in_threadpool(
                wp._extract_main_text, raw, url=page.url, max_chars=max_chars
            )
        else:
            text, mode = raw[:max_chars], "raw"
        return {
            "url": page.url,
            "mode": mode,
            "chars": len(text),
            "truncated": page.truncated or len(raw) > max_chars,
            "text": text,
        }
    except HTTPException:
        outcome = "rate_limited"
        raise
    except FetchBlocked as exc:
        outcome = exc.code
        raise HTTPException(
            403
            if exc.code.endswith("allowlist") or exc.code.startswith("host_")
            else 400,
            detail={"code": exc.code, "message": str(exc)},
        ) from exc
    except FetchFailed as exc:
        outcome = exc.code
        status = (
            504
            if exc.code == "timeout"
            else 415
            if exc.code == "unsupported_content"
            else 502
        )
        raise HTTPException(
            status, detail={"code": exc.code, "message": str(exc)}
        ) from exc
    finally:
        # Host only: full URLs may carry tokens in the path or query string.
        await _audit(ctx, "tools.web_fetch", {"host": host, "outcome": outcome})
