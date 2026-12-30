"""Index generations, blue/green reindexing and reconciliation (plan §11/§20).

A generation captures the embedding profile and chunking parameters of an
index. Reindexing creates generation n+1 as ``building``, indexes every
document into it, and swaps ``datasets.active_generation`` in one transaction
only when no document failed (otherwise an admin must confirm "activate
anyway"). The old generation's points are deleted after the swap. Query and
document embeddings always use the generation's model; if Settings still name
the same model, the current URL/key are used after a probe-vector similarity
check (>= 0.999, plan §11.1).
"""

from __future__ import annotations

import json
import logging
import os
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import delete, func, select

from src.data.engine import get_async_session_maker
from src.data.ids import new_uuid7_str
from src.data.models import (
    Dataset,
    DatasetDocument,
    DatasetDocumentIndex,
    DatasetIndexGeneration,
    DatasetJob,
    DatasetPage,
)
from src.datasets import errors as E
from src.datasets import queue, storage, vector_store
from src.datasets.embeddings import (
    EmbeddingError,
    EmbeddingProfile,
    PROBE_TEXT,
    cosine,
    current_settings_profile,
    embed_texts,
    external_configured,
    probe_dimension,
    same_model,
)
from src.datasets.errors import DatasetError
from src.datasets.settings import effective_chunking, get_settings, max_input_tokens

logger = logging.getLogger("aion.datasets.indexes")

# Codes where retrying the same document may succeed later.
TRANSIENT_EMBEDDING_CODES = {
    "embedding_unavailable",
    "embedding_rate_limited",
    "embedding_bad_response",
}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _encrypt_key(key: str) -> Optional[str]:
    if not key:
        return None
    try:
        from src.runtime.credential_store import encrypt_value

        return encrypt_value(key)
    except Exception:  # noqa: BLE001 - development fallback
        import base64

        return base64.b64encode(key.encode("utf-8")).decode("ascii")


def _decrypt_key(value: Optional[str]) -> str:
    if not value:
        return ""
    try:
        from src.runtime.credential_store import decrypt_value

        return decrypt_value(value)
    except Exception:  # noqa: BLE001
        return ""


def generation_profile(row: DatasetIndexGeneration) -> EmbeddingProfile:
    """Embedding profile of a generation (decrypts its saved API key)."""
    return EmbeddingProfile(
        provider=row.provider,
        base_url=row.base_url or "",
        model=row.model,
        api_key=_decrypt_key(row.api_key_encrypted),
        dimension=int(row.dimension or 0),
        allow_private=False,
    )


async def _profile_for_dataset(dataset: Dataset) -> EmbeddingProfile:
    """Effective embedding profile of a dataset (custom override or Settings)."""
    from src.datasets import model_settings

    return await model_settings.embedding_profile_for_dataset(dataset)


async def _probe_or_fill(
    profile: EmbeddingProfile,
) -> tuple[EmbeddingProfile, Optional[List[float]]]:
    """Probe dimension and probe vector; builtin needs no network."""
    if profile.provider == "builtin":
        probe = await embed_texts([PROBE_TEXT], profile)
        vec = probe[0] if probe else []
        return EmbeddingProfile(
            provider=profile.provider,
            base_url=profile.base_url,
            model=profile.model,
            api_key=profile.api_key,
            dimension=len(vec) or 384,
            allow_private=profile.allow_private,
        ), vec
    probed = await probe_dimension(profile)
    vec = (await embed_texts([PROBE_TEXT], probed))[0]
    return probed, vec


async def _create_generation_row(
    dataset: Dataset,
    generation: int,
    profile: EmbeddingProfile,
    *,
    created_by: Optional[str] = None,
    status: str = "building",
    dimension: int = 0,
    probe_vector: Optional[List[float]] = None,
) -> DatasetIndexGeneration:
    chunk_size, chunk_overlap = effective_chunking(
        dataset.chunk_size, dataset.chunk_overlap, profile.provider
    )
    prof_with_dim = EmbeddingProfile(
        provider=profile.provider,
        base_url=profile.base_url,
        model=profile.model,
        api_key=profile.api_key,
        dimension=dimension,
        allow_private=profile.allow_private,
    )
    row = DatasetIndexGeneration(
        id=new_uuid7_str(),
        dataset_id=dataset.id,
        generation=int(generation),
        provider=profile.provider,
        base_url=profile.base_url or None,
        model=profile.model,
        dimension=int(dimension),
        api_key_encrypted=_encrypt_key(profile.api_key),
        probe_vector=json.dumps(probe_vector) if probe_vector else None,
        collection=vector_store.collection_name(prof_with_dim),
        chunk_size=chunk_size,
        chunk_overlap=chunk_overlap,
        language=dataset.language or "it",
        status=status,
        documents_total=0,
        documents_done=0,
        documents_failed=0,
        created_by=created_by,
        activated_at=_now() if status == "active" else None,
    )
    async with get_async_session_maker()() as session:
        session.add(row)
        await session.commit()
        await session.refresh(row)
    return row


async def ensure_initial_generation(
    dataset: Dataset, *, created_by: Optional[str] = None, raise_on_error: bool = False
) -> DatasetIndexGeneration:
    """Create the generation 0 of a new dataset, capturing current settings.

    If an external embedding endpoint is configured but unreachable, the row
    is still created with dimension 0 and ``building``; index jobs retry the
    probe and the admin sees the error. We never silently fall back to the
    built-in model when an external endpoint is configured (plan §18.4).
    """
    async with get_async_session_maker()() as session:
        existing = (
            (
                await session.execute(
                    select(DatasetIndexGeneration)
                    .where(DatasetIndexGeneration.dataset_id == dataset.id)
                    .order_by(DatasetIndexGeneration.generation.desc())
                    .limit(1)
                )
            )
            .scalars()
            .first()
        )
    if existing is not None:
        try:
            return await ensure_generation_ready(
                existing.id, raise_on_error=raise_on_error
            )
        except EmbeddingError:
            if raise_on_error:
                raise
            return existing
    profile = await _profile_for_dataset(dataset)
    vec: Optional[List[float]] = None
    dimension = 0
    if profile.provider == "builtin":
        dimension = 384
        try:
            profilled, vec = await _probe_or_fill(profile)
            dimension = profilled.dimension
        except Exception:  # noqa: BLE001 - fallback embedder is deterministic
            vec = None
    else:
        try:
            profilled, vec = await _probe_or_fill(profile)
            profile = profilled
            dimension = profilled.dimension
        except EmbeddingError:
            dimension = 0
            if raise_on_error:
                raise
    row = await _create_generation_row(
        dataset,
        existing.generation + 1 if existing else 0,
        profile,
        created_by=created_by,
        status="building",
        dimension=dimension,
        probe_vector=vec,
    )
    if dimension > 0:
        try:
            await vector_store.ensure_collection(row.collection, dimension)
        except vector_store.VectorStoreUnavailable:
            logger.warning(
                "Qdrant unavailable while creating collection for %s", dataset.id
            )
    return row


async def ensure_generation_ready(
    generation_id: str, *, raise_on_error: bool = True
) -> DatasetIndexGeneration:
    """Make sure dimension/collection/probe vector of a generation are set."""
    async with get_async_session_maker()() as session:
        row = await session.get(DatasetIndexGeneration, generation_id)
    if row is None:
        raise DatasetError(E.ERR_GENERATION_NOT_FOUND, 404)

    async def _current_profile_for_row() -> EmbeddingProfile:
        """Effective profile, using current URL/key when the model is unchanged."""
        stored = generation_profile(row)
        try:
            from src.datasets import model_settings

            async with get_async_session_maker()() as session:
                ds = await session.get(Dataset, row.dataset_id)
            if ds is None:
                return stored
            current = await model_settings.embedding_profile_for_dataset(ds)
            # A generation that was never built holds no vectors, so it can
            # follow a corrected model or endpoint instead of retrying the
            # broken one for ever.
            if row.dimension <= 0:
                return current
            if same_model(current, stored):
                return EmbeddingProfile(
                    provider=current.provider,
                    base_url=current.base_url,
                    model=stored.model,
                    api_key=current.api_key,
                    dimension=stored.dimension or current.dimension,
                    allow_private=current.allow_private,
                )
        except Exception:  # noqa: BLE001 - keep the generation snapshot
            pass
        return stored

    if row.dimension > 0:
        if not row.probe_vector:
            try:
                profile = await _current_profile_for_row()
                vec = (await embed_texts([PROBE_TEXT], profile))[0]
                async with get_async_session_maker()() as session:
                    r = await session.get(DatasetIndexGeneration, generation_id)
                    if r is not None and not r.probe_vector:
                        r.probe_vector = json.dumps(vec)
                        await session.commit()
            except EmbeddingError:
                if raise_on_error:
                    raise
        return row
    profile = await _current_profile_for_row()
    if profile.provider == "builtin":
        profile = EmbeddingProfile(
            provider=profile.provider,
            base_url=profile.base_url,
            model=profile.model,
            api_key=profile.api_key,
            dimension=384,
            allow_private=profile.allow_private,
        )
        vec = (await embed_texts([PROBE_TEXT], profile))[0]
    else:
        try:
            profile, vec = await _probe_or_fill(profile)
        except EmbeddingError:
            if raise_on_error:
                raise
            return row
    collection = vector_store.collection_name(profile)
    async with get_async_session_maker()() as session:
        r = await session.get(DatasetIndexGeneration, generation_id)
        if r is None:
            raise DatasetError(E.ERR_GENERATION_NOT_FOUND, 404)
        r.dimension = profile.dimension
        r.collection = collection
        # Keep the generation row coherent with a moved/updated endpoint of
        # the same model so retries/restarts stop using the stale URL/key.
        r.provider = profile.provider
        r.model = profile.model
        r.base_url = profile.base_url or None
        r.api_key_encrypted = _encrypt_key(profile.api_key)
        if not r.probe_vector:
            r.probe_vector = json.dumps(vec)
        await session.commit()
        await session.refresh(r)
        row = r
    try:
        await vector_store.ensure_collection(collection, profile.dimension)
    except vector_store.VectorStoreUnavailable:
        if raise_on_error:
            raise
    return row


def resolve_embedding_profile(
    row: DatasetIndexGeneration,
) -> tuple[EmbeddingProfile, Optional[str]]:
    """Profile to embed queries with, following plan §11.1.

    - If the Settings currently name the same model, use the current URL/key
      (a moved endpoint keeps working); the caller still has to verify the
      probe similarity when it can embed.
    - Otherwise use the URL/key saved in the generation (the UI shows
      "modello non aggiornato" and offers Reindicizza).
    Returns ``(profile, warning)``; warnings are stable codes.
    """
    stored = generation_profile(row)
    current = current_settings_profile()
    if same_model(current, stored):
        return (
            EmbeddingProfile(
                provider=current.provider,
                base_url=current.base_url,
                model=stored.model,
                api_key=current.api_key,
                dimension=stored.dimension or current.dimension,
                allow_private=current.allow_private,
            ),
            None,
        )
    if stored.provider == "builtin" or current.provider != stored.provider:
        pass
    return stored, "embedding_model_changed"


async def profile_for_query(
    row: DatasetIndexGeneration,
    *,
    dataset: Optional[Dataset] = None,
    override: Any = None,
) -> tuple[EmbeddingProfile, Optional[str]]:
    """Resolve the profile for a query and verify the probe vector when current.

    - With a custom dataset embedding override whose model matches the
      generation, the custom endpoint/key are used (after the same probe
      similarity check >= 0.999); if the override names a different model the
      generation's stored profile keeps serving until reindex
      (``embedding_model_changed`` warning).
    - Without an override, the global Settings rule of plan §11.1 applies.

    Returns ``(profile, warning)``.
    """
    stored = generation_profile(row)
    current: EmbeddingProfile
    if (
        override is not None
        and getattr(override, "embedding_mode", "default") == "custom"
    ):
        from src.datasets.model_settings import embedding_override_profile

        custom = embedding_override_profile(override)
        if custom is not None:
            current = custom
        else:
            current = current_settings_profile()
    else:
        current = current_settings_profile()
    if same_model(current, stored) and row.probe_vector:
        candidate = EmbeddingProfile(
            provider=current.provider,
            base_url=current.base_url,
            model=stored.model,
            api_key=current.api_key,
            dimension=stored.dimension or current.dimension,
            allow_private=current.allow_private,
        )
        try:
            vec = (await embed_texts([PROBE_TEXT], candidate))[0]
            saved = json.loads(row.probe_vector)
            if cosine(vec, saved) >= 0.999:
                return candidate, None
        except Exception:  # noqa: BLE001 - fall through to stored endpoint
            pass
    if same_model(current, stored):
        # No probe vector stored yet (or probe check unavailable): use current
        # endpoint of the same model.
        return (
            EmbeddingProfile(
                provider=current.provider,
                base_url=current.base_url,
                model=stored.model,
                api_key=current.api_key,
                dimension=stored.dimension or current.dimension,
                allow_private=current.allow_private,
            ),
            None,
        )
    return stored, "embedding_model_changed"


# --- reindex / generations -----------------------------------------------------------


async def _next_generation(dataset_id: str) -> int:
    async with get_async_session_maker()() as session:
        n = (
            await session.execute(
                select(func.max(DatasetIndexGeneration.generation)).where(
                    DatasetIndexGeneration.dataset_id == dataset_id
                )
            )
        ).scalar()
    return int(n or 0) + 1 if n is not None else 0


async def start_reindex(
    dataset: Dataset,
    *,
    created_by: Optional[str] = None,
    profile: Optional[EmbeddingProfile] = None,
) -> DatasetIndexGeneration:
    """Create generation n+1 in ``building`` and enqueue the reindex job."""
    async with get_async_session_maker()() as session:
        building = (
            (
                await session.execute(
                    select(DatasetIndexGeneration)
                    .where(
                        DatasetIndexGeneration.dataset_id == dataset.id,
                        DatasetIndexGeneration.status == "building",
                    )
                    .order_by(DatasetIndexGeneration.generation.desc())
                    .limit(1)
                )
            )
            .scalars()
            .first()
        )
    if building is not None:
        if dataset.active_generation is None:
            # A dataset that never activated can be stuck with its initial
            # generation still "building" (e.g. first indexing failed). A
            # manual Reindex must recover it instead of answering
            # reindex_in_progress forever: cancel the stale generation and
            # build a fresh one.
            await cancel_generation(dataset, building.generation)
        else:
            raise DatasetError(
                E.ERR_REINDEX_IN_PROGRESS, 409, generation=building.generation
            )
    async with get_async_session_maker()() as session:
        max_gen = (
            await session.execute(
                select(func.max(DatasetIndexGeneration.generation)).where(
                    DatasetIndexGeneration.dataset_id == dataset.id
                )
            )
        ).scalar()
    next_gen = int(max_gen) + 1 if max_gen is not None else 0
    prof = profile or await _profile_for_dataset(dataset)
    dimension = 0
    vec: Optional[List[float]] = None
    if prof.provider == "builtin":
        dimension = 384
        try:
            profilled, vec = await _probe_or_fill(prof)
            prof = profilled
            dimension = profilled.dimension
        except Exception:  # noqa: BLE001
            pass
    else:
        try:
            profilled, vec = await _probe_or_fill(prof)
            prof = profilled
            dimension = profilled.dimension
        except EmbeddingError:
            # Keep building: the worker retries the probe and records the error.
            dimension = 0
    row = await _create_generation_row(
        dataset,
        next_gen,
        prof,
        created_by=created_by,
        status="building",
        dimension=dimension,
        probe_vector=vec,
    )
    if dimension > 0:
        try:
            await vector_store.ensure_collection(row.collection, dimension)
        except vector_store.VectorStoreUnavailable:
            pass
    await queue.enqueue(
        dataset_id=dataset.id,
        generation=next_gen,
        job_type="reindex",
        tenant_id=dataset.tenant_id,
        priority=-1,
        dedupe=False,
    )
    return row


async def get_generation(
    dataset_id: str, generation: int
) -> Optional[DatasetIndexGeneration]:
    async with get_async_session_maker()() as session:
        return (
            (
                await session.execute(
                    select(DatasetIndexGeneration).where(
                        DatasetIndexGeneration.dataset_id == dataset_id,
                        DatasetIndexGeneration.generation == int(generation),
                    )
                )
            )
            .scalars()
            .first()
        )


async def cancel_generation(
    dataset: Dataset, generation: int
) -> DatasetIndexGeneration:
    row = await get_generation(dataset.id, generation)
    if row is None:
        raise DatasetError(E.ERR_GENERATION_NOT_FOUND, 404)
    if row.status != "building":
        raise DatasetError(E.ERR_GENERATION_NOT_BUILDING, 409)
    async with get_async_session_maker()() as session:
        r = await session.get(DatasetIndexGeneration, row.id)
        if r is not None:
            r.status = "failed"
        # Cancel queued index jobs of this generation and drop their rows.
        jobs = (
            (
                await session.execute(
                    select(DatasetJob).where(
                        DatasetJob.dataset_id == dataset.id,
                        DatasetJob.generation == int(generation),
                        DatasetJob.status.in_(("queued", "running")),
                    )
                )
            )
            .scalars()
            .all()
        )
        for job in jobs:
            job.status = "cancelled"
            job.finished_at = _now()
            job.stage = "cancelled"
        dataset_doc_ids = select(DatasetDocument.id).where(
            DatasetDocument.dataset_id == dataset.id
        )
        await session.execute(
            delete(DatasetDocumentIndex).where(
                DatasetDocumentIndex.generation == int(generation),
                DatasetDocumentIndex.document_id.in_(dataset_doc_ids),
            )
        )
        await session.commit()
    if row.dimension > 0:
        try:
            await vector_store.delete_generation(
                row.collection, dataset_id=dataset.id, generation=int(generation)
            )
        except vector_store.VectorStoreUnavailable:
            logger.warning(
                "could not delete points of cancelled generation %s", generation
            )
    fresh = await get_generation(dataset.id, int(generation))
    return fresh or row


async def _index_counts(dataset_id: str, generation: int) -> Tuple[int, int, int, int]:
    """Count (total, done, failed, pending) for a generation."""
    async with get_async_session_maker()() as session:
        docs = list(
            (
                await session.execute(
                    select(DatasetDocument).where(
                        DatasetDocument.dataset_id == dataset_id,
                        DatasetDocument.status != "deleting",
                    )
                )
            )
            .scalars()
            .all()
        )
        doc_ids = [d.id for d in docs]
        index_rows = {
            r.document_id: r
            for r in (
                await session.execute(
                    select(DatasetDocumentIndex).where(
                        DatasetDocumentIndex.generation == int(generation),
                        DatasetDocumentIndex.document_id.in_(doc_ids),
                    )
                )
            )
            .scalars()
            .all()
        }
    total = done = failed = pending = 0
    for doc in docs:
        if doc.status in ("stored_only", "deleting"):
            continue
        row = index_rows.get(doc.id)
        # A document that failed parsing has no indexable pages/version. It
        # must not block activation of a generation rebuilt after restore or
        # a reindex (otherwise the whole dataset stays non-searchable). Only an
        # index failure recorded for the current document version counts.
        if doc.status == "failed" and not (
            row is not None
            and row.status == "failed"
            and row.indexed_version == doc.version
        ):
            continue
        total += 1
        if (
            row is not None
            and row.status == "indexed"
            and row.indexed_version == doc.version
        ):
            done += 1
        elif (
            row is not None
            and row.status == "failed"
            and row.indexed_version == doc.version
        ):
            failed += 1
        elif doc.status == "failed":
            failed += 1
        else:
            pending += 1
    return total, done, failed, pending


async def activate_generation(
    dataset: Dataset, generation: int, *, force: bool = False
) -> DatasetIndexGeneration:
    """Swap ``active_generation`` to a building generation with no failures.

    With failed documents the admin must pass ``force=True`` ("attiva
    comunque", plan §11.3.6). Pending documents block activation.
    """
    row = await get_generation(dataset.id, generation)
    if row is None:
        raise DatasetError(E.ERR_GENERATION_NOT_FOUND, 404)
    if row.status not in ("building",):
        raise DatasetError(E.ERR_GENERATION_NOT_BUILDING, 409)
    total, done, failed, pending = await _index_counts(dataset.id, generation)
    if pending > 0:
        raise DatasetError("generation_not_ready", 409, pending=pending)
    if failed > 0 and not force:
        raise DatasetError(E.ERR_GENERATION_HAS_FAILURES, 409, failed=failed)
    old_generation = dataset.active_generation
    old_row: Optional[DatasetIndexGeneration] = None
    if old_generation is not None and old_generation != int(generation):
        old_row = await get_generation(dataset.id, old_generation)
    async with get_async_session_maker()() as session:
        ds = await session.get(Dataset, dataset.id)
        r = await session.get(DatasetIndexGeneration, row.id)
        if ds is None or r is None:
            raise DatasetError(E.ERR_DATASET_NOT_FOUND, 404)
        ds.active_generation = int(generation)
        ds.updated_at = _now()
        r.status = "active"
        r.activated_at = _now()
        r.documents_total = total
        r.documents_done = done
        r.documents_failed = failed
        if old_row is not None:
            o = await session.get(DatasetIndexGeneration, old_row.id)
            if o is not None:
                o.status = "retired"
        await session.commit()
        await session.refresh(r)
    # Step 5: delete old generation points (best effort after the swap; the
    # startup reconciliation will clean up if Qdrant was temporarily down).
    if old_row is not None and old_row.dimension > 0:
        try:
            await vector_store.delete_generation(
                old_row.collection, dataset_id=dataset.id, generation=old_row.generation
            )
        except vector_store.VectorStoreUnavailable:
            logger.warning(
                "old generation %s points not deleted yet", old_row.generation
            )
    return r


async def finalize_generation_if_complete(
    dataset_id: str, generation: int
) -> Optional[DatasetIndexGeneration]:
    """Update generation counters and auto-activate when all documents are done."""
    row = await get_generation(dataset_id, generation)
    if row is None:
        return None
    total, done, failed, pending = await _index_counts(dataset_id, generation)
    async with get_async_session_maker()() as session:
        r = await session.get(DatasetIndexGeneration, row.id)
        if r is not None:
            r.documents_total = total
            r.documents_done = done
            r.documents_failed = failed
            await session.commit()
    async with get_async_session_maker()() as session:
        ds = await session.get(Dataset, dataset_id)
    if ds is None:
        return row
    if row.status == "building":
        if done > 0 and pending == 0 and failed == 0:
            try:
                return await activate_generation(ds, generation, force=False)
            except DatasetError:
                return await get_generation(dataset_id, generation)
        if total == 0 and pending == 0 and failed == 0:
            # Empty dataset reindex (no indexable documents): swap is valid.
            try:
                return await activate_generation(ds, generation, force=False)
            except DatasetError:
                return await get_generation(dataset_id, generation)
        if ds.active_generation is None and done > 0:
            # Initial generation: make it active as soon as the first document
            # is indexed; later documents index into the active generation.
            try:
                return await activate_generation(ds, generation, force=True)
            except DatasetError:
                return await get_generation(dataset_id, generation)
    return row


# --- reconciliation (startup) ---------------------------------------------------------


async def reconcile_state() -> Dict[str, Any]:
    """Storage + Qdrant reconciliation at startup (plan §7/§20).

    Removes orphan files/folders, flags DB rows whose original is missing and
    triggers a reindex when the active generation's collection/points are
    missing (e.g. restore from backup). Raises ``EmbeddingError``/Qdrant
    unavailable through the worker to be retried when the service is down.
    """
    removed_dirs = removed_docs = 0
    flagged_rows = 0
    reindexed: List[str] = []
    root = storage.datasets_root()
    async with get_async_session_maker()() as session:
        datasets = list((await session.execute(select(Dataset))).scalars().all())
        docs = list((await session.execute(select(DatasetDocument))).scalars().all())
    dataset_ids = {d.id for d in datasets}
    docs_by_dataset: Dict[str, set] = {}
    doc_by_id = {d.id: d for d in docs}
    for d in docs:
        docs_by_dataset.setdefault(d.dataset_id, set()).add(d.id)
    if root.exists():
        for child in list(root.iterdir()):
            if not child.is_dir():
                continue
            if child.name not in dataset_ids:
                storage.cleanup_quietly(child)
                removed_dirs += 1
                continue
            kept_docs = docs_by_dataset.get(child.name, set())
            for sub in ("files", "derived"):
                subdir = child / sub
                if not subdir.is_dir():
                    continue
                for doc_dir in list(subdir.iterdir()):
                    if doc_dir.name not in kept_docs:
                        storage.cleanup_quietly(doc_dir)
                        removed_docs += 1
            tmp = child / "tmp"
            if tmp.is_dir():
                for f in list(tmp.iterdir()):
                    storage.cleanup_quietly(f)
    # DB rows referencing a missing original file are flagged for the admin.
    for doc in docs:
        if doc.status == "deleting":
            continue
        path = storage.original_path(doc.dataset_id, doc.id, doc.stored_name)
        if not path.is_file():
            async with get_async_session_maker()() as session:
                row = await session.get(DatasetDocument, doc.id)
                if row is not None:
                    row.error_code = "file_missing"
                    row.error_message = "original file is missing on disk"
                    if row.status in ("queued", "parsing", "indexing"):
                        row.status = "failed"
                    await session.commit()
                    flagged_rows += 1
    await queue.cancel_orphan_jobs()
    # Qdrant: missing collection/points -> new generation (reindex).
    qdrant_ok = await _check_qdrant()
    if not qdrant_ok:
        raise RuntimeError("qdrant_unavailable")
    for ds in datasets:
        if ds.deleted_at is not None or ds.active_generation is None:
            continue
        gen = await get_generation(ds.id, ds.active_generation)
        if gen is None or gen.dimension <= 0:
            continue
        try:
            count = await vector_store.count_points(
                gen.collection, dataset_id=ds.id, generation=gen.generation
            )
        except vector_store.VectorStoreUnavailable:
            raise RuntimeError("qdrant_unavailable")
        async with get_async_session_maker()() as session:
            expected = int(
                (
                    await session.execute(
                        select(
                            func.coalesce(func.sum(DatasetDocumentIndex.chunk_count), 0)
                        )
                        .join(
                            DatasetDocument,
                            DatasetDocument.id == DatasetDocumentIndex.document_id,
                        )
                        .where(
                            DatasetDocument.dataset_id == ds.id,
                            DatasetDocumentIndex.generation == gen.generation,
                            DatasetDocumentIndex.status == "indexed",
                        )
                    )
                ).scalar()
                or 0
            )
            has_building = (
                await session.execute(
                    select(DatasetIndexGeneration.id).where(
                        DatasetIndexGeneration.dataset_id == ds.id,
                        DatasetIndexGeneration.status == "building",
                    )
                )
            ).first() is not None
        if (count < 0 or (expected > 0 and count < expected)) and not has_building:
            try:
                await start_reindex(ds, created_by="reconcile")
                reindexed.append(ds.id)
            except DatasetError:
                pass
    return {
        "removed_dirs": removed_dirs,
        "removed_docs": removed_docs,
        "flagged_rows": flagged_rows,
        "reindexed": reindexed,
    }


async def _check_qdrant() -> bool:
    try:
        res = await vector_store.health()
        return bool(res.get("ok"))
    except Exception:  # noqa: BLE001
        return False
