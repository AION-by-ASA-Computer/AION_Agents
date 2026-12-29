"""Per-tenant dataset limits and retrieval parameters (plan §6.2).

Stored in ``dataset_settings`` (one row per tenant) and edited from
admin-ui -> Datasets -> Settings (``/admin/dataset-settings``). Defaults
match the plan: score threshold 0.30, 20 candidates/query, top 8, 200 MB
per file, 5000 documents, 10 GB per dataset, 3000 pages per document, 2000
files and 2 GB unpacked per archive, parse concurrency 2.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any, Dict

from src.data.engine import get_async_session_maker
from src.data.models import DatasetSettings

DEFAULT_SCORE_THRESHOLD = 0.30


class SettingsError(ValueError):
    """Invalid dataset setting value; ``str(exc)`` is the offending key."""


def _tenant(tenant_id: str | None = None) -> str:
    import os

    return (
        tenant_id or os.getenv("AION_DEFAULT_TENANT_ID") or "default"
    ).strip() or "default"


@dataclass(frozen=True)
class DatasetLimits:
    """Effective dataset settings of a tenant."""

    tenant_id: str
    score_threshold: float = DEFAULT_SCORE_THRESHOLD
    candidates_per_query: int = 20
    results_top_k: int = 8
    max_file_mb: int = 200
    max_documents_per_dataset: int = 5000
    max_dataset_mb: int = 10240
    max_pages_per_document: int = 3000
    max_archive_files: int = 2000
    max_archive_unpacked_mb: int = 2048
    parse_concurrency: int = 2

    def as_dict(self) -> Dict[str, Any]:
        return asdict(self)


_INT_FIELDS = (
    "candidates_per_query",
    "results_top_k",
    "max_file_mb",
    "max_documents_per_dataset",
    "max_dataset_mb",
    "max_pages_per_document",
    "max_archive_files",
    "max_archive_unpacked_mb",
    "parse_concurrency",
)


async def get_settings(tenant_id: str | None = None) -> DatasetLimits:
    """Read the tenant's dataset settings (defaults when the row is missing).

    Read from the DB on every call (single SQLite row, no cache) so a change
    from the admin panel applies immediately to the worker and the APIs.
    """
    tenant = _tenant(tenant_id)
    async with get_async_session_maker()() as session:
        row = await session.get(DatasetSettings, tenant)
    if row is None:
        return DatasetLimits(tenant_id=tenant)
    return DatasetLimits(
        tenant_id=tenant,
        score_threshold=float(row.score_threshold),
        **{f: int(getattr(row, f)) for f in _INT_FIELDS},
    )


async def update_settings(
    tenant_id: str | None, patch: Dict[str, Any]
) -> DatasetLimits:
    """Apply an admin change; raises ``SettingsError`` with the invalid key."""
    tenant = _tenant(tenant_id)
    async with get_async_session_maker()() as session:
        row = await session.get(DatasetSettings, tenant)
        if row is None:
            row = DatasetSettings(tenant_id=tenant)
            session.add(row)
        if "score_threshold" in patch and patch["score_threshold"] is not None:
            try:
                value = float(patch["score_threshold"])
            except (TypeError, ValueError) as exc:
                raise SettingsError("score_threshold") from exc
            if value < 0.0 or value > 1.0:
                raise SettingsError("score_threshold")
            row.score_threshold = value
        for key in _INT_FIELDS:
            if key in patch and patch[key] is not None:
                try:
                    value = int(patch[key])
                except (TypeError, ValueError) as exc:
                    raise SettingsError(key) from exc
                if value < 1:
                    raise SettingsError(key)
                if key == "parse_concurrency" and value > 16:
                    raise SettingsError(key)
                if key == "results_top_k" and value > 100:
                    raise SettingsError(key)
                if key == "candidates_per_query" and value > 200:
                    raise SettingsError(key)
                setattr(row, key, value)
        await session.commit()
    return await get_settings(tenant)


def chunk_defaults(provider: str) -> tuple[int, int]:
    """Default ``(chunk_size, chunk_overlap)`` in words for a provider.

    The built-in MiniLM accepts short inputs (~128 tokens), so it uses smaller
    chunks (80/20); external models use the KHub defaults 190/80 (plan §6.3).
    """
    if (provider or "").lower() == "builtin":
        return 80, 20
    return 190, 80


def max_input_tokens(provider: str) -> int:
    """Input token budget of the embedding model class (chunking limit)."""
    if (provider or "").lower() == "builtin":
        return 128
    return 512


def effective_chunking(
    chunk_size: int | None, chunk_overlap: int | None, provider: str
) -> tuple[int, int]:
    """Resolve dataset-side chunking overrides with provider defaults."""
    default_size, default_overlap = chunk_defaults(provider)
    size = int(chunk_size) if chunk_size and int(chunk_size) > 0 else default_size
    if chunk_overlap is None:
        overlap = (
            default_overlap
            if size == default_size
            else max(0, round(size * default_overlap / default_size))
        )
    else:
        overlap = max(0, int(chunk_overlap))
    overlap = min(overlap, max(0, size - 1))
    return size, overlap
