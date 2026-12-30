"""Embedding profiles and async batch client for datasets.

The embedding configuration lives in the AION Settings (``/admin/settings``,
``data/runtime.env``), never in a dataset-specific setting (plan §6.1, Q1).
When no external endpoint is configured the built-in multilingual MiniLM
model (384 dimensions, via ``fastembed``) is used so a fresh install works
offline and right after an upgrade.

The profile is captured **per index generation** (provider, base URL, model,
key, dimension) so query and documents always use the same model, even after
an admin changes the Settings (plan §11). Text and keys are never logged.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
import os
import re
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Sequence

import httpx

logger = logging.getLogger("aion.datasets.embeddings")

BUILTIN_PROVIDER = "builtin"
BUILTIN_MODEL = "paraphrase-multilingual-MiniLM-L12-v2"
BUILTIN_DIMENSION = 384
# Fixed short texts used to measure the vector dimension and to verify that an
# endpoint still serves the same model (cosine >= 0.999, plan §11.1).
PROBE_TEXT = "AION dataset embedding probe"
MODEL_MATCH_MIN_COSINE = 0.999
_DEFAULT_BATCH = 32


class EmbeddingError(RuntimeError):
    """Embedding request failed. ``code`` is a stable API/job error code."""

    def __init__(
        self, code: str, message: Optional[str] = None, *, retryable: bool = True
    ):
        super().__init__(message or code)
        self.code = code
        self.retryable = retryable


@dataclass(frozen=True)
class EmbeddingProfile:
    """Snapshot of the embedding model used by one index generation.

    ``provider`` is ``builtin`` or one of the OpenAI-compatible providers
    (``openai``, ``vllm``, ``ollama``, ``google``). ``api_key`` is kept in
    memory only; the generation row stores it encrypted.
    """

    provider: str
    base_url: str
    model: str
    api_key: str = ""
    dimension: int = 0
    # Internal policy flag (never serialized/compared): global admin Settings
    # may target private/on-prem hosts, custom project endpoints must stay public.
    allow_private: bool = field(default=False, compare=False, repr=False)

    def to_public_dict(self) -> Dict[str, Any]:
        """Safe representation (no key) for prompt/API answers."""
        return {
            "provider": self.provider,
            "base_url": self.base_url,
            "model": self.model,
            "dimension": self.dimension,
        }

    def fingerprint(self) -> str:
        # One Qdrant collection per model + dimension (plan §12): a moved
        # endpoint or rotated key must keep using the same collection.
        raw = f"{self.provider}:{self.model}:{self.dimension}"
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:8]


def _env(name: str) -> str:
    return (os.getenv(name) or "").strip()


def builtin_profile() -> EmbeddingProfile:
    return EmbeddingProfile(
        provider=BUILTIN_PROVIDER,
        base_url="",
        model=BUILTIN_MODEL,
        api_key="",
        dimension=BUILTIN_DIMENSION,
        allow_private=True,
    )


# Value shipped in .env.example. Installations that never configured an endpoint
# still carry it, and it cannot work as written (no scheme, and inside the
# container "localhost" is the backend itself).
_TEMPLATE_PLACEHOLDER_URL = "localhost:11434/v1/embeddings"


def current_settings_profile() -> EmbeddingProfile:
    """Profile currently configured in AION Settings (read at every call).

    External endpoints need both URL and model; an empty URL/model (or an
    explicit ``builtin``/``local`` provider) selects the built-in model.
    """
    provider = (_env("AION_EMBEDDINGS_PROVIDER") or "openai").lower()
    url = _env("AION_EMBEDDING_URL")
    model = _env("AION_EMBEDDING_MODEL")
    key = _env("AION_EMBEDDINGS_API_KEY")
    if (
        provider in (BUILTIN_PROVIDER, "local", "fastembed")
        or not url
        or not model
        or url == _TEMPLATE_PLACEHOLDER_URL
    ):
        return builtin_profile()
    # "host:port/path" is accepted elsewhere in AION; datasets need a scheme.
    if "://" not in url:
        url = f"http://{url}"
    if provider in ("gemini",):
        provider = "google"
    return EmbeddingProfile(
        provider=provider,
        base_url=url,
        model=model,
        api_key=key,
        dimension=0,
        allow_private=True,
    )


def external_configured() -> bool:
    """True when an external embedding endpoint is set in Settings."""
    return current_settings_profile().provider != BUILTIN_PROVIDER


_FALLBACK_STOP = {
    "di",
    "a",
    "da",
    "in",
    "con",
    "su",
    "per",
    "tra",
    "fra",
    "il",
    "lo",
    "la",
    "i",
    "gli",
    "le",
    "un",
    "uno",
    "una",
    "e",
    "ed",
    "o",
    "del",
    "della",
    "dei",
    "delle",
    "che",
    "non",
    "è",
    "the",
    "of",
    "and",
    "to",
    "in",
    "a",
}


def _fallback_embedding(text: str, dim: int = BUILTIN_DIMENSION) -> List[float]:
    """Deterministic hashed bag-of-words vector used only when fastembed is absent.

    The production image ships fastembed and the real MiniLM model; this
    fallback keeps unit tests and light development installs functional
    without downloading a model. It must never be silently used in place of a
    configured external endpoint (the caller still raises on HTTP errors).
    """
    vec = [0.0] * dim
    tokens = re.findall(r"[\wÀ-ÿ']+", (text or "").lower())
    for token in tokens:
        if token in _FALLBACK_STOP:
            continue
        digest = hashlib.blake2b(token.encode("utf-8"), digest_size=8).digest()
        h = int.from_bytes(digest, "big")
        idx = h % dim
        sign = 1.0 if (h >> 8) & 1 else -1.0
        # Sublinear term frequency plus a cheap bigram feature.
        vec[idx] += sign
    for a, b in zip(tokens, tokens[1:]):
        digest = hashlib.blake2b(f"{a}_{b}".encode("utf-8"), digest_size=8).digest()
        h = int.from_bytes(digest, "big")
        vec[h % dim] += 0.5 if (h >> 8) & 1 else -0.5
    norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    return [v / norm for v in vec]


_BUILTIN_MODELS: Dict[str, Any] = {}
_BUILTIN_LOCK: Optional[asyncio.Lock] = None


def _load_builtin_model():
    """Load the fastembed MiniLM model once (``None`` when unavailable)."""
    if "model" in _BUILTIN_MODELS:
        return _BUILTIN_MODELS["model"]
    try:
        from fastembed import TextEmbedding  # type: ignore

        # The fastembed id uses a ``sentence-transformers/`` prefix.
        model = TextEmbedding(
            model_name=f"sentence-transformers/{BUILTIN_MODEL}",
            cache_dir=os.getenv("AION_FASTEMBED_CACHE_DIR") or None,
        )
    except Exception as exc:  # noqa: BLE001 - optional dependency in dev/tests
        logger.warning(
            "Built-in embedding model unavailable (%s); using hashed fallback",
            type(exc).__name__,
        )
        model = None
    _BUILTIN_MODELS["model"] = model
    return model


def _embed_builtin_sync(texts: Sequence[str]) -> List[List[float]]:
    model = _load_builtin_model()
    if model is None:
        return [_fallback_embedding(t) for t in texts]
    try:
        vectors = list(model.embed(list(texts)))
        return [[float(x) for x in v] for v in vectors]
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "Built-in embedding failed (%s); using fallback", type(exc).__name__
        )
        return [_fallback_embedding(t) for t in texts]


def _auth_headers(profile: EmbeddingProfile) -> Dict[str, str]:
    headers = {"Content-Type": "application/json"}
    if profile.provider == "google":
        if profile.api_key:
            headers["x-goog-api-key"] = profile.api_key
    elif profile.api_key:
        headers["Authorization"] = f"Bearer {profile.api_key}"
    return headers


async def _embed_external(
    texts: Sequence[str], profile: EmbeddingProfile
) -> List[List[float]]:
    url = (profile.base_url or "").strip()
    if not url:
        raise EmbeddingError(
            "embedding_not_configured", "AION_EMBEDDING_URL is empty", retryable=False
        )
    if not profile.model:
        raise EmbeddingError(
            "embedding_not_configured", "AION_EMBEDDING_MODEL is empty", retryable=False
        )
    timeout = float(_env("AION_EMBEDDING_TIMEOUT") or 60)
    batch_size = max(1, int(_env("AION_EMBEDDING_BATCH_SIZE") or _DEFAULT_BATCH))
    headers = _auth_headers(profile)
    out: List[List[float]] = []
    try:
        from src.security.endpoint_url import safe_async_client, validate_endpoint_url

        validate_endpoint_url(url, allow_private=profile.allow_private)
        async with safe_async_client(
            allow_private=profile.allow_private, timeout=timeout
        ) as client:
            if profile.provider == "google":
                # Gemini accepts one content per call in the endpoint shape used
                # by the existing Settings probe; keep concurrency bounded.
                sem = asyncio.Semaphore(4)

                async def _one(text: str) -> List[float]:
                    payload = {
                        "model": profile.model,
                        "content": {"parts": [{"text": text}]},
                        "taskType": "SEMANTIC_SIMILARITY",
                    }
                    async with sem:
                        resp = await client.post(url, json=payload, headers=headers)
                    if resp.status_code >= 400:
                        raise _http_error(resp.status_code)
                    data = resp.json()
                    if "embedding" in data:
                        return [float(x) for x in data["embedding"]["values"]]
                    if "embeddings" in data and data["embeddings"]:
                        first = data["embeddings"][0]
                        return [float(x) for x in (first.get("values") or first)]
                    raise EmbeddingError("embedding_bad_response", retryable=True)

                for i in range(0, len(texts), batch_size):
                    batch = texts[i : i + batch_size]
                    out.extend(await asyncio.gather(*[_one(t) for t in batch]))
                return out

            for i in range(0, len(texts), batch_size):
                batch = list(texts[i : i + batch_size])
                # OpenAI-compatible embeddings accept a list in one request.
                payload = {"input": batch, "model": profile.model}
                resp = await client.post(url, json=payload, headers=headers)
                if resp.status_code >= 400:
                    raise _http_error(resp.status_code)
                data = resp.json()
                items = data.get("data")
                if not isinstance(items, list) or len(items) != len(batch):
                    # Some servers accept only one string at a time: fall back.
                    if len(batch) == 1:
                        raise EmbeddingError("embedding_bad_response", retryable=True)
                    for text in batch:
                        single = await client.post(
                            url,
                            json={"input": text, "model": profile.model},
                            headers=headers,
                        )
                        if single.status_code >= 400:
                            raise _http_error(single.status_code)
                        sdata = single.json()
                        try:
                            out.append(
                                [float(x) for x in sdata["data"][0]["embedding"]]
                            )
                        except Exception as exc:  # noqa: BLE001
                            raise EmbeddingError(
                                "embedding_bad_response", retryable=True
                            ) from exc
                    continue
                for item in sorted(items, key=lambda x: int(x.get("index", 0))):
                    out.append([float(x) for x in item.get("embedding") or []])
                if any(not v for v in out[-len(batch) :]):
                    raise EmbeddingError("embedding_bad_response", retryable=True)
    except EmbeddingError:
        raise
    except httpx.HTTPError as exc:
        raise EmbeddingError(
            "embedding_unavailable", type(exc).__name__, retryable=True
        ) from exc
    except ValueError as exc:
        raise EmbeddingError(
            "embedding_bad_response", str(exc)[:200], retryable=True
        ) from exc
    return out


def _http_error(status: int) -> EmbeddingError:
    if status in (401, 403):
        return EmbeddingError(
            "embedding_auth_failed", f"HTTP {status}", retryable=False
        )
    if status in (400, 404, 422):
        return EmbeddingError(
            "embedding_bad_request", f"HTTP {status}", retryable=False
        )
    if status == 429:
        return EmbeddingError("embedding_rate_limited", "HTTP 429", retryable=True)
    return EmbeddingError("embedding_unavailable", f"HTTP {status}", retryable=True)


async def embed_texts(
    texts: Sequence[str],
    profile: Optional[EmbeddingProfile] = None,
    *,
    query: bool = False,
) -> List[List[float]]:
    """Embed ``texts`` with ``profile`` (defaults to the Settings profile).

    Returns one float vector per input, in order. Raises ``EmbeddingError`` on
    transport/HTTP failures (never silently substitutes an unrelated model for
    a configured external endpoint, plan §18.4). ``query`` is accepted for
    symmetry; the OpenAI-compatible protocol uses the same input shape.
    """
    prof = profile or current_settings_profile()
    items = [str(t or "") for t in texts]
    if not items:
        return []
    if prof.provider == BUILTIN_PROVIDER:
        vectors = await asyncio.to_thread(_embed_builtin_sync, items)
    else:
        vectors = await _embed_external(items, prof)
    if prof.dimension and vectors and len(vectors[0]) != prof.dimension:
        raise EmbeddingError(
            "embedding_dimension_mismatch",
            f"expected {prof.dimension}, got {len(vectors[0])}",
            retryable=False,
        )
    return vectors


async def embed_query(text: str, profile: EmbeddingProfile) -> List[float]:
    """Embed one search query with the generation's profile."""
    vectors = await embed_texts([text], profile)
    return vectors[0]


async def probe_dimension(profile: EmbeddingProfile) -> EmbeddingProfile:
    """Embed a fixed probe text and return the profile with ``dimension`` set.

    Raises ``EmbeddingError`` when the endpoint is unreachable so callers can
    surface the error instead of creating a broken generation.
    """
    vec = (await embed_texts([PROBE_TEXT], profile))[0]
    if not vec:
        raise EmbeddingError("embedding_bad_response", retryable=False)
    return EmbeddingProfile(
        provider=profile.provider,
        base_url=profile.base_url,
        model=profile.model,
        api_key=profile.api_key,
        dimension=len(vec),
        allow_private=profile.allow_private,
    )


async def probe_vector(profile: EmbeddingProfile) -> List[float]:
    """Return the probe vector for the profile (used for model equality)."""
    return (await embed_texts([PROBE_TEXT], profile))[0]


def cosine(a: Sequence[float], b: Sequence[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(float(x) * float(y) for x, y in zip(a, b))
    na = math.sqrt(sum(float(x) * float(x) for x in a))
    nb = math.sqrt(sum(float(y) * float(y) for y in b))
    if na <= 1e-12 or nb <= 1e-12:
        return 0.0
    return dot / (na * nb)


def profile_from_generation(row: Any, api_key: str) -> EmbeddingProfile:
    """Build a profile from a ``DatasetIndexGeneration`` row."""
    return EmbeddingProfile(
        provider=row.provider,
        base_url=row.base_url or "",
        model=row.model,
        api_key=api_key or "",
        dimension=int(row.dimension or 0),
        allow_private=False,
    )


def same_model(a: EmbeddingProfile, b: EmbeddingProfile) -> bool:
    """Model identity check ignoring URL/API key (they may have moved)."""
    return (
        a.provider == b.provider
        and a.model == b.model
        and (not a.dimension or not b.dimension or a.dimension == b.dimension)
    )
