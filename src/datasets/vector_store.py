"""The only module that talks to Qdrant for datasets (plan §12).

Collections are named after the embedding fingerprint
(``aion_ds_<hash8>`` from provider + model + dimension) and hold two named
vectors: ``dense`` (cosine) and ``bm25`` (sparse with ``modifier: idf``).
A point payload carries tenant/dataset/generation/document/version/page and
clean text, so retrieval can filter and cite without a DB round trip.

``search`` fails closed: ``dataset_id`` and ``generation`` are mandatory and
missing them raises ``ValueError`` before any network call. Tests use
``AION_QDRANT_URL=:memory:`` (``AsyncQdrantClient(location=":memory:")``).
"""

from __future__ import annotations

import logging
import os
import uuid
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from qdrant_client import AsyncQdrantClient, models

from src.datasets.embeddings import EmbeddingProfile

logger = logging.getLogger("aion.datasets.vector_store")

DENSE_VECTOR = "dense"
SPARSE_VECTOR = "bm25"
# Fixed namespace for deterministic point ids (uuid5) so re-running an index
# job overwrites the same points instead of duplicating them (plan §8.2.8).
_POINT_NAMESPACE = uuid.UUID("7f8e4f2a-5c3b-4c1e-9d0a-2b6f1e7d9c30")


class VectorStoreUnavailable(RuntimeError):
    """Qdrant is unreachable or answered with an error; jobs stay queued."""


def point_id(document_id: str, generation: int, chunk_index: int) -> str:
    """Deterministic point id for (document, generation, chunk)."""
    return str(
        uuid.uuid5(
            _POINT_NAMESPACE, f"{document_id}:{int(generation)}:{int(chunk_index)}"
        )
    )


def collection_name(profile: EmbeddingProfile) -> str:
    """Qdrant collection of an embedding model + dimension."""
    return f"aion_ds_{profile.fingerprint()}"


def _qdrant_url() -> str:
    return (os.getenv("AION_QDRANT_URL") or "http://qdrant:6333").strip()


def _qdrant_api_key() -> str:
    return (os.getenv("AION_QDRANT_API_KEY") or "").strip()


# Local in-memory clients are keyed per event loop too because AsyncQdrantClient
# uses an internal asyncio lock; tests create/destroy loops per test.
_CLIENTS: Dict[Tuple[str, str, int], AsyncQdrantClient] = {}


def _loop_key() -> int:
    import asyncio

    try:
        return id(asyncio.get_running_loop())
    except RuntimeError:
        return 0


def get_client() -> AsyncQdrantClient:
    """Process (and loop) wide async client; ``:memory:`` for tests."""
    url = _qdrant_url()
    key = (url, _qdrant_api_key(), _loop_key())
    client = _CLIENTS.get(key)
    if client is not None:
        return client
    if url.lower() in (":memory:", "memory", "local"):
        client = AsyncQdrantClient(location=":memory:")
    else:
        client = AsyncQdrantClient(url=url, api_key=_qdrant_api_key() or None)
    _CLIENTS[key] = client
    return client


async def reset_client() -> None:
    """Close cached clients (tests, after changing AION_QDRANT_URL)."""
    clients = list(_CLIENTS.values())
    _CLIENTS.clear()
    for client in clients:
        try:
            await client.close()
        except Exception:  # noqa: BLE001
            pass


async def health() -> Dict[str, Any]:
    """Cheap Qdrant connectivity probe for ``/health`` and the admin UI."""
    url = _qdrant_url()
    if url.lower() in (":memory:", "memory", "local"):
        return {"ok": True, "url": ":memory:"}
    try:
        ok = await get_client().get_collections()
        return {"ok": True, "url": url, "collections": len(ok.collections)}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "url": url, "error": type(exc).__name__}


async def ensure_collection(collection: str, dimension: int) -> None:
    """Create the collection and payload indexes if missing (idempotent)."""
    if dimension <= 0:
        raise ValueError("dimension must be positive")
    client = get_client()
    try:
        exists = await client.collection_exists(collection)
        if not exists:
            try:
                await client.create_collection(
                    collection_name=collection,
                    vectors_config={
                        DENSE_VECTOR: models.VectorParams(
                            size=int(dimension), distance=models.Distance.COSINE
                        )
                    },
                    sparse_vectors_config={
                        SPARSE_VECTOR: models.SparseVectorParams(
                            modifier=models.Modifier.IDF
                        )
                    },
                )
            except Exception:
                # Index jobs run in parallel: another one may have created it
                # between the check and this call (Qdrant answers 409).
                if not await client.collection_exists(collection):
                    raise
        # Payload indexes: dataset_id is the tenant-like key (is_tenant),
        # generation and document_id power filtered deletes/searches.
        index_specs: Sequence[Tuple[str, Any]] = (
            (
                "dataset_id",
                models.KeywordIndexParams(
                    type=models.KeywordIndexType.KEYWORD, is_tenant=True
                ),
            ),
            ("generation", models.PayloadSchemaType.INTEGER),
            ("document_id", models.PayloadSchemaType.KEYWORD),
            ("folder_path", models.PayloadSchemaType.KEYWORD),
            ("version", models.PayloadSchemaType.INTEGER),
        )
        for field, schema in index_specs:
            try:
                await client.create_payload_index(
                    collection_name=collection, field_name=field, field_schema=schema
                )
            except Exception as exc:  # noqa: BLE001 - already exists / local mode
                logger.debug("payload index %s on %s: %s", field, collection, exc)
    except Exception as exc:  # noqa: BLE001
        raise VectorStoreUnavailable(
            f"qdrant unavailable: {type(exc).__name__}"
        ) from exc


async def upsert_points(
    collection: str, points: Sequence[Dict[str, Any]], *, wait: bool = True
) -> int:
    """Upsert payload+vector points; returns how many were written.

    Each item has ``id``, ``payload``, ``dense`` (list[float]) and ``sparse``
    ((indices, values)). Qdrant errors surface as ``VectorStoreUnavailable``
    so the job is retried with backoff.
    """
    if not points:
        return 0
    structs: List[models.PointStruct] = []
    for p in points:
        indices, values = p["sparse"]
        vec: Dict[str, Any] = {
            DENSE_VECTOR: [float(x) for x in p["dense"]],
            SPARSE_VECTOR: models.SparseVector(
                indices=[int(i) for i in indices], values=[float(v) for v in values]
            ),
        }
        structs.append(
            models.PointStruct(id=p["id"], vector=vec, payload=dict(p["payload"]))
        )
    try:
        await get_client().upsert(collection_name=collection, points=structs, wait=wait)
    except Exception as exc:  # noqa: BLE001
        raise VectorStoreUnavailable(
            f"qdrant upsert failed: {type(exc).__name__}"
        ) from exc
    return len(structs)


def _required_filter(
    dataset_id: Optional[str],
    generation: Optional[int],
    extra_conditions: Optional[Iterable[Any]] = None,
) -> models.Filter:
    if not dataset_id or generation is None:
        # Fail closed (plan §13.2): a search without dataset + generation
        # could read another tenant/dataset's points.
        raise ValueError("dataset_id and generation are required")
    must: List[Any] = [
        models.FieldCondition(
            key="dataset_id", match=models.MatchValue(value=str(dataset_id))
        ),
        models.FieldCondition(
            key="generation", match=models.MatchValue(value=int(generation))
        ),
    ]
    if extra_conditions:
        must.extend(list(extra_conditions))
    return models.Filter(must=must)


async def delete_document(
    collection: str,
    *,
    dataset_id: str,
    generation: int,
    document_id: str,
    version: Optional[int] = None,
) -> None:
    """Delete every point of a document in one generation (filter based)."""
    conditions: List[Any] = [
        models.FieldCondition(
            key="document_id", match=models.MatchValue(value=str(document_id))
        )
    ]
    if version is not None:
        conditions.append(
            models.FieldCondition(
                key="version", match=models.MatchValue(value=int(version))
            )
        )
    flt = _required_filter(dataset_id, generation, conditions)
    try:
        await get_client().delete(
            collection_name=collection,
            points_selector=models.FilterSelector(filter=flt),
        )
    except Exception as exc:  # noqa: BLE001
        raise VectorStoreUnavailable(
            f"qdrant delete failed: {type(exc).__name__}"
        ) from exc


async def delete_document_old_versions(
    collection: str,
    *,
    dataset_id: str,
    generation: int,
    document_id: str,
    keep_version: int,
) -> None:
    """Remove points of a document that belong to versions other than ``keep``.

    Used after a successful re-index of a replaced document: old-version
    points stayed searchable during indexing and are dropped now.
    """
    flt = models.Filter(
        must=[
            models.FieldCondition(
                key="dataset_id", match=models.MatchValue(value=str(dataset_id))
            ),
            models.FieldCondition(
                key="generation", match=models.MatchValue(value=int(generation))
            ),
            models.FieldCondition(
                key="document_id", match=models.MatchValue(value=str(document_id))
            ),
        ],
        must_not=[
            models.FieldCondition(
                key="version", match=models.MatchValue(value=int(keep_version))
            )
        ],
    )
    try:
        await get_client().delete(
            collection_name=collection,
            points_selector=models.FilterSelector(filter=flt),
        )
    except Exception as exc:  # noqa: BLE001
        raise VectorStoreUnavailable(
            f"qdrant delete failed: {type(exc).__name__}"
        ) from exc


async def count_points(collection: str, *, dataset_id: str, generation: int) -> int:
    """Exact point count of one dataset generation (reconciliation)."""
    flt = _required_filter(dataset_id, generation)
    try:
        client = get_client()
        if not await client.collection_exists(collection):
            return -1
        res = await client.count(
            collection_name=collection, count_filter=flt, exact=True
        )
        return int(res.count or 0)
    except Exception as exc:  # noqa: BLE001
        raise VectorStoreUnavailable(
            f"qdrant count failed: {type(exc).__name__}"
        ) from exc


async def delete_generation(
    collection: str, *, dataset_id: str, generation: int
) -> None:
    """Remove all points of one generation after a blue/green swap."""
    flt = _required_filter(dataset_id, generation)
    try:
        await get_client().delete(
            collection_name=collection,
            points_selector=models.FilterSelector(filter=flt),
        )
    except Exception as exc:  # noqa: BLE001
        raise VectorStoreUnavailable(
            f"qdrant delete failed: {type(exc).__name__}"
        ) from exc


async def delete_dataset(collection: str, *, dataset_id: str) -> None:
    """Remove all points of a deleted dataset from a collection."""
    if not dataset_id:
        raise ValueError("dataset_id is required")
    flt = models.Filter(
        must=[
            models.FieldCondition(
                key="dataset_id", match=models.MatchValue(value=str(dataset_id))
            )
        ]
    )
    try:
        client = get_client()
        if not await client.collection_exists(collection):
            return
        await client.delete(
            collection_name=collection,
            points_selector=models.FilterSelector(filter=flt),
        )
    except Exception as exc:  # noqa: BLE001
        raise VectorStoreUnavailable(
            f"qdrant delete failed: {type(exc).__name__}"
        ) from exc


def _point_to_dict(point: Any) -> Dict[str, Any]:
    return {
        "id": str(point.id),
        "score": float(point.score or 0.0),
        "payload": dict(point.payload or {}),
    }


async def search(
    collection: str,
    *,
    dataset_id: Optional[str],
    generation: Optional[int],
    dense: Optional[Sequence[float]],
    sparse: Optional[Tuple[Sequence[int], Sequence[float]]],
    limit: int = 20,
    extra_conditions: Optional[Iterable[Any]] = None,
) -> List[Dict[str, Any]]:
    """Hybrid dense + BM25 search with RRF fusion (plan §13).

    Both vectors use the mandatory dataset/generation filter. When only one
    vector is available (embedding down -> sparse only) it queries that one.
    Returns ``[{"id", "score", "payload"}]`` highest score first.
    """
    flt = _required_filter(dataset_id, generation, extra_conditions)
    if dense is None and sparse is None:
        return []
    client = get_client()
    try:
        exists = await client.collection_exists(collection)
        if not exists:
            return []
        if dense is not None and sparse is not None:
            indices, values = sparse
            prefetch = [
                models.Prefetch(
                    query=[float(x) for x in dense],
                    using=DENSE_VECTOR,
                    limit=int(limit),
                    filter=flt,
                ),
                models.Prefetch(
                    query=models.SparseVector(
                        indices=[int(i) for i in indices],
                        values=[float(v) for v in values],
                    ),
                    using=SPARSE_VECTOR,
                    limit=int(limit),
                    filter=flt,
                ),
            ]
            res = await client.query_points(
                collection_name=collection,
                prefetch=prefetch,
                query=models.FusionQuery(fusion=models.Fusion.RRF),
                limit=int(limit),
                with_payload=True,
            )
        elif dense is not None:
            res = await client.query_points(
                collection_name=collection,
                query=[float(x) for x in dense],
                using=DENSE_VECTOR,
                query_filter=flt,
                limit=int(limit),
                with_payload=True,
            )
        else:
            indices, values = sparse  # type: ignore[misc]
            res = await client.query_points(
                collection_name=collection,
                query=models.SparseVector(
                    indices=[int(i) for i in indices],
                    values=[float(v) for v in values],
                ),
                using=SPARSE_VECTOR,
                query_filter=flt,
                limit=int(limit),
                with_payload=True,
            )
    except ValueError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise VectorStoreUnavailable(
            f"qdrant search failed: {type(exc).__name__}"
        ) from exc
    return [_point_to_dict(p) for p in (res.points or [])]


async def delete_collection(collection: str) -> None:
    """Drop a whole collection (dataset deletion when no other dataset uses it)."""
    try:
        client = get_client()
        if await client.collection_exists(collection):
            await client.delete_collection(collection)
    except Exception as exc:  # noqa: BLE001
        raise VectorStoreUnavailable(
            f"qdrant delete collection failed: {type(exc).__name__}"
        ) from exc
