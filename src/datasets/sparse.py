"""BM25 sparse vectors for hybrid search (Qdrant ``bm25`` named vector).

Production uses ``fastembed``'s ``Qdrant/bm25`` model, pre-downloaded in the
backend image so offline installs work (plan §12). A deterministic hashed
bag-of-words fallback keeps unit tests and development installs without
fastembed working; the vector shape is the same (sparse indices + values).
The language of the tokenizer follows ``datasets.language``.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import math
import re
from typing import Dict, List, Optional, Sequence, Tuple

logger = logging.getLogger("aion.datasets.sparse")

_MODELS: Dict[str, object] = {}
_STOP = {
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
    "the",
    "of",
    "and",
    "to",
    "in",
    "a",
    "is",
}


_FASTEMBED_LANGUAGES = {
    "ar": "arabic",
    "da": "danish",
    "de": "german",
    "el": "greek",
    "en": "english",
    "es": "spanish",
    "fi": "finnish",
    "fr": "french",
    "hu": "hungarian",
    "it": "italian",
    "nl": "dutch",
    "no": "norwegian",
    "pt": "portuguese",
    "ro": "romanian",
    "ru": "russian",
    "sv": "swedish",
    "ta": "tamil",
    "tr": "turkish",
}


def fastembed_language(value: str) -> str:
    """Map an ISO code or full name to a fastembed BM25 language name."""
    raw = (value or "it").strip().lower()
    if raw in _FASTEMBED_LANGUAGES:
        return _FASTEMBED_LANGUAGES[raw]
    if raw in _FASTEMBED_LANGUAGES.values():
        return raw
    return "english"


def _model_for(language: str):
    """Load (once) the fastembed BM25 sparse model for ``language``."""
    lang = fastembed_language(language)
    if lang in _MODELS:
        return _MODELS[lang]
    try:
        from fastembed import SparseTextEmbedding  # type: ignore

        import os

        cache_dir = (os.getenv("AION_FASTEMBED_CACHE_DIR") or "").strip() or None
        try:
            model = SparseTextEmbedding(
                model_name="Qdrant/bm25",
                language=lang,
                cache_dir=cache_dir,
            )
        except (TypeError, ValueError):
            # Older/newer fastembed versions may not accept this language:
            # the default English stemmer still works for most corpora.
            model = SparseTextEmbedding(model_name="Qdrant/bm25", cache_dir=cache_dir)
    except Exception as exc:  # noqa: BLE001 - optional dependency in tests
        logger.warning(
            "fastembed BM25 unavailable (%s); using hashed fallback", type(exc).__name__
        )
        model = None
    _MODELS[lang] = model
    return model


def _fallback_sparse(text: str) -> Tuple[List[int], List[float]]:
    counts: Dict[int, float] = {}
    tokens = re.findall(r"[\wÀ-ÿ']+", (text or "").lower())
    for token in tokens:
        if token in _STOP or len(token) < 2:
            continue
        idx = int.from_bytes(
            hashlib.blake2b(token.encode("utf-8"), digest_size=4).digest(), "big"
        )
        counts[idx] = counts.get(idx, 0.0) + 1.0
    if not counts:
        return [], []
    indices = list(counts.keys())
    values = [1.0 + math.log(v) for v in counts.values()]
    return indices, values


def _extract_pair(item) -> Tuple[List[int], List[float]]:
    # fastembed returns objects with .indices / .values (or dict-like).
    # They may be numpy arrays: never use ``or []`` (ambiguous truth value).
    indices = getattr(item, "indices", None)
    values = getattr(item, "values", None)
    if indices is None and isinstance(item, dict):
        indices = item.get("indices")
        values = item.get("values")
    if indices is None:
        indices = []
    if values is None:
        values = []
    return [int(i) for i in indices], [float(v) for v in values]


def _encode_sync(
    texts: Sequence[str], language: str
) -> List[Tuple[List[int], List[float]]]:
    model = _model_for(language)
    if model is None:
        return [_fallback_sparse(t) for t in texts]
    try:
        # ``embed`` is the generic API; ``query_embed`` exists on newer versions.
        raw = list(model.embed(list(texts)))
        return [_extract_pair(x) for x in raw]
    except Exception as exc:  # noqa: BLE001
        logger.warning("fastembed BM25 failed (%s); using fallback", type(exc).__name__)
        return [_fallback_sparse(t) for t in texts]


async def sparse_embed(
    texts: Sequence[str], language: str = "it", *, query: bool = False
) -> List[Tuple[List[int], List[float]]]:
    """Return sparse ``(indices, values)`` vectors for ``texts``."""
    items = [str(t or "") for t in texts]
    if not items:
        return []
    return await asyncio.to_thread(_encode_sync, items, language or "it")
