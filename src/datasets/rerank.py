"""Optional cross-encoder reranker client (``/v1/rerank``, plan §13).

Configured from AION Settings (``AION_RERANK_BASE_URL``,
``AION_RERANK_MODEL``, ``AION_RERANK_API_KEY``). No built-in model (D13):
when unset or failing, retrieval falls back to RRF order and says so in the
output. The question is sent in the dedicated ``query`` field (not the
concatenation of the queries, §4.2) and content/keys are never logged.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

import httpx

logger = logging.getLogger("aion.datasets.rerank")

DEFAULT_MIN_SCORE = 0.30


class RerankError(RuntimeError):
    """Reranker unavailable or answered badly; retrieval ignores it."""


@dataclass(frozen=True)
class RerankSettings:
    base_url: str
    model: str
    api_key: str = ""
    allow_private: bool = field(default=False, compare=False, repr=False)

    @property
    def configured(self) -> bool:
        return bool(self.base_url and self.model)

    def endpoint(self) -> str:
        url = self.base_url.rstrip("/")
        if url.endswith("/rerank"):
            return url
        if url.endswith("/v1"):
            return f"{url}/rerank"
        return f"{url}/v1/rerank"


def current_settings() -> RerankSettings:
    """Read reranker settings from the environment at every call."""
    return RerankSettings(
        base_url=(os.getenv("AION_RERANK_BASE_URL") or "").strip(),
        model=(os.getenv("AION_RERANK_MODEL") or "").strip(),
        api_key=(os.getenv("AION_RERANK_API_KEY") or "").strip(),
        allow_private=True,
    )


def rerank_enabled() -> bool:
    return current_settings().configured


async def rerank(
    question: str,
    documents: Sequence[str],
    *,
    top_n: Optional[int] = None,
    settings: Optional[RerankSettings] = None,
) -> List[Tuple[int, float]]:
    """Rerank ``documents`` for ``question``.

    Returns ``(original_index, score)`` sorted by descending score. Raises
    ``RerankError`` when not configured or unreachable so callers can fall
    back to RRF order (never assigning a fake 0.5 score to everything, §4.2).
    """
    cfg = settings or current_settings()
    if not cfg.configured:
        raise RerankError("reranker_not_configured")
    if not documents:
        return []
    headers = {"Content-Type": "application/json"}
    if cfg.api_key:
        headers["Authorization"] = f"Bearer {cfg.api_key}"
    payload: Dict[str, Any] = {
        "model": cfg.model,
        "query": question,
        "documents": list(documents),
    }
    if top_n is not None:
        payload["top_n"] = int(top_n)
    try:
        timeout = float((os.getenv("AION_RERANK_TIMEOUT") or "30").strip() or 30)
    except ValueError:
        timeout = 30.0
    try:
        from src.security.endpoint_url import safe_async_client, validate_endpoint_url

        validate_endpoint_url(cfg.endpoint(), allow_private=cfg.allow_private)
        async with safe_async_client(
            allow_private=cfg.allow_private, timeout=timeout
        ) as client:
            resp = await client.post(cfg.endpoint(), json=payload, headers=headers)
            if resp.status_code >= 400:
                raise RerankError(f"rerank_http_{resp.status_code}")
            data = resp.json()
    except RerankError:
        raise
    except httpx.HTTPError as exc:
        raise RerankError(f"rerank_unavailable:{type(exc).__name__}") from exc
    except ValueError as exc:
        raise RerankError("rerank_bad_response") from exc

    # Some vLLM/proxy deployments answer HTTP 200 with an OpenAI-style error
    # body (e.g. Qwen3-Reranker loaded without the sequence-classification
    # hf_overrides: "The model does not support Rerank (Score) API"). Surface
    # that reason in the log instead of a generic bad response.
    if isinstance(data, dict) and ("error" in data or "detail" in data):
        err = data.get("error") if "error" in data else data.get("detail")
        if isinstance(err, dict):
            message = err.get("message") or err.get("detail") or err.get("code")
        else:
            message = err
        if message:
            raise RerankError(f"rerank_api_error:{str(message)[:200]}")
    items = data.get("results") if isinstance(data, dict) else None
    if not isinstance(items, list):
        raise RerankError("rerank_bad_response")
    out: List[Tuple[int, float]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        try:
            idx = int(item.get("index"))
            score = float(
                item.get("relevance_score", item.get("score", item.get("relevance")))
            )
        except (TypeError, ValueError):
            continue
        if 0 <= idx < len(documents):
            out.append((idx, score))
    if not out:
        raise RerankError("rerank_empty_response")
    out.sort(key=lambda pair: pair[1], reverse=True)
    return out
