"""OCR of one image through the OpenAI-compatible OCR service, from the backend.

The ``ocr`` MCP server (``config_std/plugins/aion/servers/ocr_mcp/server.py``) does the same
call for chat sessions; this module is the session-less twin used where the
backend itself extracts text, today the project documents pipeline
(``src.datasets.parsers.pdf``: scanned PDF pages and images). Same settings:
``AION_OCR_BASE_URL``, ``AION_OCR_API_KEY``, ``AION_OCR_MODEL``,
``AION_OCR_MAX_TOKENS``, ``AION_OCR_TIMEOUT``.
"""

from __future__ import annotations

import asyncio
import base64
import os

import httpx

# One OCR request at a time per event loop: the OCR model is a single GPU
# service and parallel pages only queue up there (and may time out).
_LOCKS: dict[int, asyncio.Lock] = {}


def ocr_enabled() -> bool:
    """``True`` when an OCR service is configured (base URL + real API key)."""
    base = (os.environ.get("AION_OCR_BASE_URL") or "").strip()
    key = (os.environ.get("AION_OCR_API_KEY") or "").strip()
    return bool(base) and bool(key) and key != "EMPTY"


def _env_int(name: str, default: int) -> int:
    try:
        return int((os.environ.get(name) or "").strip() or default)
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    try:
        return float((os.environ.get(name) or "").strip() or default)
    except ValueError:
        return default


def _lock() -> asyncio.Lock:
    """Lock bound to the running loop (ingestion runs ``asyncio.run`` in
    worker threads, each with its own loop)."""
    loop_id = id(asyncio.get_running_loop())
    lock = _LOCKS.get(loop_id)
    if lock is None:
        lock = _LOCKS[loop_id] = asyncio.Lock()
    return lock


async def ocr_image(
    image_bytes: bytes,
    mime: str,
    instruction: str,
    *,
    base_url: str | None = None,
    model: str | None = None,
    api_key: str | None = None,
    max_tokens: int | None = None,
    timeout: float | None = None,
    allow_private: bool | None = None,
) -> str:
    """Return the text the OCR model reads in ``image_bytes``.

    Optional keyword overrides let a dataset use its own custom OCR endpoint
    (plan extension); without them the global ``AION_OCR_*`` settings apply.
    Raises ``RuntimeError`` on HTTP errors or an empty answer, so callers can
    mark the page as failed instead of storing an error string as content.
    """
    base = (
        (
            base_url
            if base_url is not None
            else os.environ.get("AION_OCR_BASE_URL") or ""
        )
        .strip()
        .rstrip("/")
    )
    key = (
        api_key
        if api_key is not None
        else (os.environ.get("AION_OCR_API_KEY") or "EMPTY")
    ).strip() or "EMPTY"
    model_name = (
        model if model is not None else os.environ.get("AION_OCR_MODEL", "")
    ).strip()
    data_url = (
        f"data:{mime};base64,{base64.standard_b64encode(image_bytes).decode('ascii')}"
    )
    payload = {
        "model": model_name,
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": instruction},
                    {"type": "image_url", "image_url": {"url": data_url}},
                ],
            }
        ],
        "max_tokens": min(
            int(max_tokens)
            if max_tokens is not None
            else _env_int("AION_OCR_MAX_TOKENS", 4096),
            4096,
        ),
    }
    headers = {"Content-Type": "application/json", "Authorization": f"Bearer {key}"}
    from src.security.endpoint_url import safe_async_client, validate_endpoint_url

    private_allowed = (
        bool(base_url is None) if allow_private is None else bool(allow_private)
    )
    try:
        validate_endpoint_url(f"{base}/chat/completions", allow_private=private_allowed)
    except ValueError as exc:
        raise RuntimeError(f"OCR endpoint blocked: {exc}") from exc
    async with _lock():
        async with safe_async_client(
            allow_private=private_allowed,
            timeout=float(timeout)
            if timeout is not None
            else _env_float("AION_OCR_TIMEOUT", 120.0),
        ) as client:
            try:
                r = await client.post(
                    f"{base}/chat/completions", json=payload, headers=headers
                )
                r.raise_for_status()
            except httpx.HTTPError as exc:
                raise RuntimeError(f"OCR request failed: {exc}") from exc
            data = r.json()
    choices = data.get("choices") or []
    content = choices[0].get("message", {}).get("content") if choices else None
    if not isinstance(content, str) or not content.strip():
        raise RuntimeError("empty OCR answer")
    return content
