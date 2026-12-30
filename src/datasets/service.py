"""CRUD of datasets and documents, uploads, links to agents, project datasets.

The service layer owns the database side of the dataset lifecycle and asks
``src.datasets.queue`` to enqueue background work; all heavy work (parsing,
OCR, embedding) runs in the worker/child processes. Access decisions live in
``src.datasets.access`` and are only called by the API/tool layers.
"""

from __future__ import annotations

import json
import logging
import os
import re
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from typing import (
    Any,
    AsyncIterable,
    AsyncIterator,
    Dict,
    Iterable,
    List,
    Optional,
    Sequence,
    Tuple,
)

from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.exc import IntegrityError

from src.data.engine import get_async_session_maker
from src.data.ids import new_uuid7_str
from src.data.models import (
    AgentDataset,
    Dataset,
    DatasetDocument,
    DatasetDocumentIndex,
    DatasetIndexGeneration,
    DatasetJob,
    DatasetPage,
    Project,
)
from src.datasets import queue, storage
from src.datasets import errors as E
from src.datasets.errors import DatasetError
from src.datasets.settings import DatasetLimits, get_settings

logger = logging.getLogger("aion.datasets.service")

SLUG_MAX = 64
MB = 1024 * 1024


def _tenant(tenant_id: Optional[str] = None) -> str:
    return (
        tenant_id or os.getenv("AION_DEFAULT_TENANT_ID") or "default"
    ).strip() or "default"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def datasets_enabled() -> bool:
    """Feature flag ``AION_DATASETS_ENABLED`` (active by default in v1)."""
    raw = (os.getenv("AION_DATASETS_ENABLED") or "1").strip().lower()
    return raw not in ("0", "false", "no", "off")


# --- slug / outputs ------------------------------------------------------------------


def slugify(name: str) -> str:
    ascii_name = (
        unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode()
    )
    s = re.sub(r"[^a-z0-9]+", "-", ascii_name.lower()).strip("-")
    return s[:SLUG_MAX].strip("-") or "dataset"


async def _unique_slug(session, tenant: str, base: str) -> str:
    taken = set(
        (
            await session.execute(
                select(Dataset.slug).where(
                    Dataset.tenant_id == tenant,
                    Dataset.slug.like(f"{base[: SLUG_MAX - 4]}%"),
                )
            )
        )
        .scalars()
        .all()
    )
    if base not in taken:
        return base
    n = 2
    while True:
        suffix = f"-{n}"
        cand = base[: SLUG_MAX - len(suffix)] + suffix
        if cand not in taken:
            return cand
        n += 1


def generation_out(row: Optional[DatasetIndexGeneration]) -> Optional[Dict[str, Any]]:
    if row is None:
        return None
    return {
        "id": row.id,
        "dataset_id": row.dataset_id,
        "generation": row.generation,
        "provider": row.provider,
        "base_url": row.base_url,
        "model": row.model,
        "dimension": row.dimension,
        "collection": row.collection,
        "chunk_size": row.chunk_size,
        "chunk_overlap": row.chunk_overlap,
        "language": row.language,
        "status": row.status,
        "documents_total": row.documents_total,
        "documents_done": row.documents_done,
        "documents_failed": row.documents_failed,
        "created_by": row.created_by,
        "created_at": row.created_at,
        "activated_at": row.activated_at,
    }


def dataset_out(
    ds: Dataset,
    *,
    documents_count: Optional[int] = None,
    size_bytes: Optional[int] = None,
    generation: Optional[DatasetIndexGeneration] = None,
    agents: Optional[List[str]] = None,
) -> Dict[str, Any]:
    return {
        "id": ds.id,
        "tenant_id": ds.tenant_id,
        "kind": ds.kind,
        "project_id": ds.project_id,
        "name": ds.name,
        "slug": ds.slug,
        "description": ds.description,
        "chunk_size": ds.chunk_size,
        "chunk_overlap": ds.chunk_overlap,
        "language": ds.language,
        "active_generation": ds.active_generation,
        "users_can_download": bool(ds.users_can_download),
        "show_original_documents": bool(ds.show_original_documents),
        "created_by": ds.created_by,
        "created_at": ds.created_at,
        "updated_at": ds.updated_at,
        "deleted_at": ds.deleted_at,
        "documents_count": documents_count,
        "size_bytes": size_bytes,
        "generation": generation_out(generation),
        "agents": agents or [],
    }


def document_out(doc: DatasetDocument) -> Dict[str, Any]:
    return {
        "id": doc.id,
        "dataset_id": doc.dataset_id,
        "folder_path": doc.folder_path or "",
        "original_name": doc.original_name,
        # Compatibility alias for UIs expecting ``name``.
        "name": doc.original_name,
        "stored_name": doc.stored_name,
        "mime": doc.mime,
        "size_bytes": doc.size_bytes,
        "sha256": doc.sha256,
        "version": doc.version,
        "status": doc.status,
        "parser": doc.parser,
        "parser_version": doc.parser_version,
        "page_count": doc.page_count,
        "pages_total": doc.page_count,
        "pages_done": doc.pages_done,
        "pages_failed": doc.pages_failed,
        "error_code": doc.error_code,
        "error_message": doc.error_message,
        "message": doc.error_message,
        "warning": doc.warning,
        "source_type": doc.source_type,
        "external_id": doc.external_id,
        "external_version": doc.external_version,
        "external_url": doc.external_url,
        "uploaded_by": doc.uploaded_by,
        "uploaded_at": doc.uploaded_at,
        "parsed_at": doc.parsed_at,
        "processed_at": doc.parsed_at,
        "path": (
            f"{doc.folder_path}/{doc.original_name}"
            if doc.folder_path
            else doc.original_name
        ),
    }


def page_out(page: DatasetPage) -> Dict[str, Any]:
    return {
        "page_no": page.page_no,
        "kind": page.kind,
        "status": page.status,
        "char_count": page.char_count,
        "section": page.section,
        "version": page.version,
    }


# --- datasets ------------------------------------------------------------------------


async def _usage(session, dataset_id: str) -> Tuple[int, int]:
    row = (
        await session.execute(
            select(
                func.count(DatasetDocument.id),
                func.coalesce(func.sum(DatasetDocument.size_bytes), 0),
            ).where(
                DatasetDocument.dataset_id == dataset_id,
                DatasetDocument.status != "deleting",
            )
        )
    ).one()
    return int(row[0] or 0), int(row[1] or 0)


async def usage(dataset_id: str) -> Tuple[int, int]:
    """``(documents_count, size_bytes)`` of non-deleting documents."""
    async with get_async_session_maker()() as session:
        return await _usage(session, dataset_id)


async def get_dataset(
    dataset_id: str,
    *,
    tenant_id: Optional[str] = None,
    include_deleted: bool = False,
) -> Optional[Dataset]:
    async with get_async_session_maker()() as session:
        ds = await session.get(Dataset, dataset_id)
    if ds is None:
        return None
    if tenant_id is not None and ds.tenant_id != _tenant(tenant_id):
        return None
    if ds.deleted_at is not None and not include_deleted:
        return None
    return ds


async def get_dataset_or_404(
    dataset_id: str, *, tenant_id: Optional[str] = None
) -> Dataset:
    ds = await get_dataset(dataset_id, tenant_id=tenant_id)
    if ds is None:
        raise DatasetError(E.ERR_DATASET_NOT_FOUND, 404)
    return ds


async def get_active_generation(dataset: Dataset) -> Optional[DatasetIndexGeneration]:
    if dataset.active_generation is None:
        return None
    async with get_async_session_maker()() as session:
        return (
            (
                await session.execute(
                    select(DatasetIndexGeneration).where(
                        DatasetIndexGeneration.dataset_id == dataset.id,
                        DatasetIndexGeneration.generation == dataset.active_generation,
                    )
                )
            )
            .scalars()
            .first()
        )


async def list_generations(dataset_id: str) -> List[DatasetIndexGeneration]:
    async with get_async_session_maker()() as session:
        rows = (
            (
                await session.execute(
                    select(DatasetIndexGeneration)
                    .where(DatasetIndexGeneration.dataset_id == dataset_id)
                    .order_by(DatasetIndexGeneration.generation.desc())
                )
            )
            .scalars()
            .all()
        )
    return list(rows)


async def create_dataset(
    *,
    tenant_id: Optional[str] = None,
    name: str,
    description: Optional[str] = None,
    language: str = "it",
    chunk_size: Optional[int] = None,
    chunk_overlap: Optional[int] = None,
    users_can_download: bool = True,
    show_original_documents: bool = True,
    created_by: Optional[str] = None,
    kind: str = "library",
    project_id: Optional[int] = None,
    slug: Optional[str] = None,
) -> Dataset:
    """Create a dataset row and its initial index generation.

    The initial generation captures the embedding settings at creation time
    (provider/model/URL/key) so changing Settings later never affects an
    existing index without an explicit blue/green reindex.
    """
    if not datasets_enabled():
        raise DatasetError(E.ERR_DATASETS_DISABLED, 503)
    tenant = _tenant(tenant_id)
    clean_name = (name or "").strip()
    if not clean_name:
        raise DatasetError(E.ERR_DATASET_INVALID, 422, field="name")
    if kind not in ("library", "project"):
        raise DatasetError(E.ERR_DATASET_INVALID, 422, field="kind")
    if kind == "project" and project_id is None:
        raise DatasetError(E.ERR_DATASET_PROJECT_FORBIDDEN, 422)
    if kind == "library" and project_id is not None:
        raise DatasetError(E.ERR_DATASET_PROJECT_FORBIDDEN, 422)
    if chunk_size is not None and chunk_size < 16:
        raise DatasetError(E.ERR_DATASET_INVALID, 422, field="chunk_size")
    if (
        chunk_overlap is not None
        and chunk_size is not None
        and chunk_overlap >= chunk_size
    ):
        raise DatasetError(E.ERR_DATASET_INVALID, 422, field="chunk_overlap")
    async with get_async_session_maker()() as session:
        if kind == "project":
            existing = (
                (
                    await session.execute(
                        select(Dataset).where(
                            Dataset.project_id == project_id,
                            Dataset.kind == "project",
                        )
                    )
                )
                .scalars()
                .first()
            )
            if existing is not None:
                return existing
        final_slug = slug or await _unique_slug(session, tenant, slugify(clean_name))
        ds = Dataset(
            id=new_uuid7_str(),
            tenant_id=tenant,
            kind=kind,
            project_id=project_id,
            name=clean_name,
            slug=final_slug,
            description=(description or "").strip() or None,
            chunk_size=chunk_size,
            chunk_overlap=chunk_overlap,
            language=(language or "it").strip().lower()[:8] or "it",
            users_can_download=bool(users_can_download),
            show_original_documents=bool(show_original_documents),
            created_by=created_by,
            updated_at=_now(),
        )
        session.add(ds)
        try:
            await session.commit()
        except IntegrityError as exc:
            await session.rollback()
            raise DatasetError(E.ERR_DATASET_SLUG_EXISTS, 409) from exc
        await session.refresh(ds)
    # Initial generation (best effort: if the external embedding is down the
    # row stays building with dimension 0 and the worker retries the probe).
    try:
        from src.datasets import indexes

        await indexes.ensure_initial_generation(ds, created_by=created_by)
    except Exception as exc:  # noqa: BLE001 - upload/index jobs surface the error
        logger.warning("initial generation for dataset %s not ready: %s", ds.id, exc)
    return ds


async def ensure_project_dataset(
    project: Project, created_by: Optional[str] = None
) -> Dataset:
    """Hidden ``kind='project'`` dataset of a project, created on first upload."""
    if not datasets_enabled():
        raise DatasetError(E.ERR_DATASETS_DISABLED, 503)
    async with get_async_session_maker()() as session:
        existing = (
            (
                await session.execute(
                    select(Dataset).where(
                        Dataset.project_id == project.id, Dataset.kind == "project"
                    )
                )
            )
            .scalars()
            .first()
        )
    if existing is not None and existing.deleted_at is None:
        return existing
    name = project.name or project.slug
    return await create_dataset(
        tenant_id=project.tenant_id,
        name=f"File del progetto {name}",
        description=f"Dataset nascosto del progetto {name}",
        kind="project",
        project_id=project.id,
        slug=f"project-{project.slug}",
        created_by=created_by or project.owner_user_id,
    )


async def update_dataset(
    dataset_id: str, patch: Dict[str, Any], *, actor: Optional[str] = None
) -> Dataset:
    """PATCH dataset fields; chunking/language changes trigger a reindex."""
    fields_changed = {"chunk_size", "chunk_overlap", "language"}
    needs_reindex = False
    async with get_async_session_maker()() as session:
        ds = await session.get(Dataset, dataset_id)
        if ds is None or ds.deleted_at is not None:
            raise DatasetError(E.ERR_DATASET_NOT_FOUND, 404)
        if patch.get("name") is not None:
            clean = str(patch["name"]).strip()
            if not clean:
                raise DatasetError(E.ERR_DATASET_INVALID, 422, field="name")
            ds.name = clean[:256]
        if "description" in patch:
            ds.description = str(patch.get("description") or "").strip() or None
        if patch.get("language") is not None:
            lang = str(patch["language"]).strip().lower()[:8]
            if len(lang) < 2:
                raise DatasetError(E.ERR_DATASET_INVALID, 422, field="language")
            if lang != ds.language:
                ds.language = lang
                needs_reindex = True
        if "chunk_size" in patch:
            val = patch.get("chunk_size")
            if val is not None and (int(val) < 16 or int(val) > 4000):
                raise DatasetError(E.ERR_DATASET_INVALID, 422, field="chunk_size")
            new_val = int(val) if val is not None else None
            if new_val != ds.chunk_size:
                ds.chunk_size = new_val
                needs_reindex = True
        if "chunk_overlap" in patch:
            val = patch.get("chunk_overlap")
            if val is not None and (int(val) < 0 or int(val) > 2000):
                raise DatasetError(E.ERR_DATASET_INVALID, 422, field="chunk_overlap")
            new_val = int(val) if val is not None else None
            if new_val != ds.chunk_overlap:
                ds.chunk_overlap = new_val
                needs_reindex = True
        if "users_can_download" in patch and patch["users_can_download"] is not None:
            ds.users_can_download = bool(patch["users_can_download"])
        if (
            "show_original_documents" in patch
            and patch["show_original_documents"] is not None
        ):
            ds.show_original_documents = bool(patch["show_original_documents"])
        if (
            ds.chunk_overlap is not None
            and ds.chunk_size is not None
            and ds.chunk_overlap >= ds.chunk_size
        ):
            raise DatasetError(E.ERR_DATASET_INVALID, 422, field="chunk_overlap")
        ds.updated_at = _now()
        await session.commit()
        await session.refresh(ds)
    if needs_reindex and ds.active_generation is not None:
        try:
            from src.datasets import indexes

            await indexes.start_reindex(ds, created_by=actor or ds.created_by)
        except Exception as exc:  # noqa: BLE001 - PATCH still saved, admin can retry
            logger.warning("reindex after update of %s failed to start: %s", ds.id, exc)
    return ds


async def list_datasets(
    *,
    tenant_id: Optional[str] = None,
    kind: str = "library",
    search: Optional[str] = None,
    include_deleted: bool = False,
) -> List[Dataset]:
    tenant = _tenant(tenant_id)
    async with get_async_session_maker()() as session:
        q = select(Dataset).where(Dataset.tenant_id == tenant, Dataset.kind == kind)
        if not include_deleted:
            q = q.where(Dataset.deleted_at.is_(None))
        if search:
            like = f"%{search.strip().lower()}%"
            q = q.where(
                or_(
                    func.lower(Dataset.name).like(like),
                    func.lower(Dataset.slug).like(like),
                    func.lower(func.coalesce(Dataset.description, "")).like(like),
                )
            )
        rows = (
            (
                await session.execute(
                    q.order_by(Dataset.created_at.desc(), Dataset.id.desc())
                )
            )
            .scalars()
            .all()
        )
    return list(rows)


async def dataset_details(ds: Dataset) -> Dict[str, Any]:
    """Full admin view of a dataset: counters, active generation, linked agents."""
    async with get_async_session_maker()() as session:
        count, size = await _usage(session, ds.id)
        total_count = int(
            (
                await session.execute(
                    select(func.count(DatasetDocument.id)).where(
                        DatasetDocument.dataset_id == ds.id
                    )
                )
            ).scalar()
            or 0
        )
        gen = None
        if ds.active_generation is not None:
            gen = (
                (
                    await session.execute(
                        select(DatasetIndexGeneration).where(
                            DatasetIndexGeneration.dataset_id == ds.id,
                            DatasetIndexGeneration.generation == ds.active_generation,
                        )
                    )
                )
                .scalars()
                .first()
            )
        agents = list(
            (
                await session.execute(
                    select(AgentDataset.profile_slug)
                    .where(AgentDataset.dataset_id == ds.id)
                    .order_by(AgentDataset.profile_slug)
                )
            )
            .scalars()
            .all()
        )
    out = dataset_out(
        ds,
        documents_count=count,
        size_bytes=size,
        generation=gen,
        agents=agents,
    )
    out["documents_total_including_deleting"] = total_count
    return out


async def delete_dataset(dataset_id: str) -> Dataset:
    """Soft-delete now, enqueue the physical purge (Qdrant + disk + rows)."""
    ds = await get_dataset_or_404(dataset_id)
    async with get_async_session_maker()() as session:
        row = await session.get(Dataset, dataset_id)
        if row is None:
            raise DatasetError(E.ERR_DATASET_NOT_FOUND, 404)
        row.deleted_at = _now()
        row.updated_at = _now()
        await session.commit()
    await queue.cancel_for_dataset(dataset_id)
    job_id = await queue.enqueue(
        dataset_id=dataset_id,
        job_type="delete_dataset",
        tenant_id=ds.tenant_id,
        priority=100,
        dedupe=False,
    )
    return ds


# --- agent links ---------------------------------------------------------------------


async def list_agent_datasets(
    profile_slug: str, tenant_id: Optional[str] = None
) -> List[Dataset]:
    tenant = _tenant(tenant_id)
    async with get_async_session_maker()() as session:
        rows = (
            (
                await session.execute(
                    select(Dataset)
                    .join(AgentDataset, AgentDataset.dataset_id == Dataset.id)
                    .where(
                        AgentDataset.tenant_id == tenant,
                        AgentDataset.profile_slug == profile_slug,
                        Dataset.deleted_at.is_(None),
                    )
                    .order_by(AgentDataset.position, Dataset.name)
                )
            )
            .scalars()
            .all()
        )
    return list(rows)


async def dataset_agent_slugs(dataset_id: str) -> List[str]:
    async with get_async_session_maker()() as session:
        return list(
            (
                await session.execute(
                    select(AgentDataset.profile_slug)
                    .where(AgentDataset.dataset_id == dataset_id)
                    .order_by(AgentDataset.profile_slug)
                )
            )
            .scalars()
            .all()
        )


async def set_agent_datasets(
    profile_slug: str,
    dataset_ids: Sequence[str],
    *,
    tenant_id: Optional[str] = None,
    created_by: Optional[str] = None,
) -> List[Dataset]:
    """Replace the ordered dataset links of one global agent."""
    tenant = _tenant(tenant_id)
    clean_ids = [str(x) for x in dataset_ids if str(x).strip()]
    if len(set(clean_ids)) != len(clean_ids):
        raise DatasetError(E.ERR_DATASET_INVALID, 422, field="dataset_ids")
    async with get_async_session_maker()() as session:
        if clean_ids:
            found = (
                (
                    await session.execute(
                        select(Dataset).where(
                            Dataset.id.in_(clean_ids),
                            Dataset.tenant_id == tenant,
                            Dataset.kind == "library",
                            Dataset.deleted_at.is_(None),
                        )
                    )
                )
                .scalars()
                .all()
            )
            missing = set(clean_ids) - {d.id for d in found}
            if missing:
                raise DatasetError(E.ERR_DATASET_NOT_FOUND, 404, ids=sorted(missing))
        await session.execute(
            delete(AgentDataset).where(
                AgentDataset.tenant_id == tenant,
                AgentDataset.profile_slug == profile_slug,
            )
        )
        for pos, did in enumerate(clean_ids):
            session.add(
                AgentDataset(
                    tenant_id=tenant,
                    profile_slug=profile_slug,
                    dataset_id=did,
                    position=pos,
                    created_by=created_by,
                )
            )
        await session.commit()
    return await list_agent_datasets(profile_slug, tenant)


async def delete_agent_datasets(
    profile_slug: str, tenant_id: Optional[str] = None
) -> int:
    """Remove links of a deleted agent (datasets themselves stay)."""
    tenant = _tenant(tenant_id)
    async with get_async_session_maker()() as session:
        res = await session.execute(
            delete(AgentDataset).where(
                AgentDataset.tenant_id == tenant,
                AgentDataset.profile_slug == profile_slug,
            )
        )
        await session.commit()
        return int(res.rowcount or 0)


# --- documents -----------------------------------------------------------------------


_DOCUMENT_SORT_COLUMNS = {
    "name": func.lower(DatasetDocument.original_name),
    "folder": func.lower(DatasetDocument.folder_path),
    "size": DatasetDocument.size_bytes,
    "status": DatasetDocument.status,
    "pages": func.coalesce(DatasetDocument.page_count, 0),
    "uploaded": DatasetDocument.uploaded_at,
}


async def list_all_documents(
    dataset_id: str,
    *,
    folder: Optional[str] = None,
    q: Optional[str] = None,
) -> List[DatasetDocument]:
    """All documents of a dataset (paginated internally; never silently caps)."""
    out: List[DatasetDocument] = []
    offset = 0
    page_size = 500
    while True:
        docs, total = await list_documents(
            dataset_id,
            folder=folder,
            q=q,
            offset=offset,
            limit=page_size,
        )
        if not docs:
            break
        out.extend(docs)
        offset += len(docs)
        if offset >= total:
            break
    return out


async def document_summary(dataset_id: str) -> Dict[str, Any]:
    """Status counts (non-deleting documents) for the Files tab summary bar."""
    async with get_async_session_maker()() as session:
        rows = (
            await session.execute(
                select(
                    DatasetDocument.status,
                    func.count(DatasetDocument.id),
                    func.coalesce(func.sum(DatasetDocument.size_bytes), 0),
                )
                .where(
                    DatasetDocument.dataset_id == dataset_id,
                    DatasetDocument.status != "deleting",
                )
                .group_by(DatasetDocument.status)
            )
        ).all()
    by_status = {
        str(status): (int(count), int(total or 0)) for status, count, total in rows
    }
    total = sum(v[0] for v in by_status.values())
    total_bytes = sum(v[1] for v in by_status.values())
    indexed = by_status.get("ready", (0, 0))[0]
    partial = by_status.get("partial", (0, 0))[0]
    in_progress = sum(
        by_status.get(s, (0, 0))[0] for s in ("queued", "parsing", "indexing")
    )
    errors = by_status.get("failed", (0, 0))[0] + partial
    stored_only = by_status.get("stored_only", (0, 0))[0]
    return {
        "total": total,
        "indexed": indexed,
        "partial": partial,
        "in_progress": in_progress,
        "errors": errors,
        "stored_only": stored_only,
        "bytes": total_bytes,
    }


async def folder_stats(dataset_id: str) -> List[Dict[str, Any]]:
    """Per-folder direct file counts and sizes (non-deleting), for the sidebar tree."""
    async with get_async_session_maker()() as session:
        rows = (
            await session.execute(
                select(
                    DatasetDocument.folder_path,
                    func.count(DatasetDocument.id),
                    func.coalesce(func.sum(DatasetDocument.size_bytes), 0),
                )
                .where(
                    DatasetDocument.dataset_id == dataset_id,
                    DatasetDocument.status != "deleting",
                )
                .group_by(DatasetDocument.folder_path)
            )
        ).all()
    out = []
    for path, files, size_bytes in rows:
        clean = (path or "").strip("/")
        out.append({"path": clean, "files": int(files), "bytes": int(size_bytes or 0)})
    out.sort(key=lambda r: r["path"])
    return out


async def list_documents(
    dataset_id: str,
    *,
    folder: Optional[str] = None,
    status: Optional[str] = None,
    q: Optional[str] = None,
    offset: int = 0,
    limit: int = 100,
    sort: Optional[str] = None,
    order: Optional[str] = None,
) -> Tuple[List[DatasetDocument], int]:
    _, total = await usage(dataset_id)
    async with get_async_session_maker()() as session:
        base = select(DatasetDocument).where(
            DatasetDocument.dataset_id == dataset_id,
            DatasetDocument.status != "deleting",
        )
        if folder is not None:
            clean_folder = storage.sanitize_folder_path(folder)
            base = base.where(DatasetDocument.folder_path == clean_folder)
        if status:
            statuses = [x.strip() for x in str(status).split(",") if x.strip()]
            if len(statuses) == 1:
                base = base.where(DatasetDocument.status == statuses[0])
            elif statuses:
                base = base.where(DatasetDocument.status.in_(statuses))
        if q:
            like = f"%{q.strip().lower()}%"
            base = base.where(
                or_(
                    func.lower(DatasetDocument.original_name).like(like),
                    func.lower(DatasetDocument.folder_path).like(like),
                )
            )
        count_q = select(func.count()).select_from(base.subquery())
        total_filtered = int((await session.execute(count_q)).scalar() or 0)
        sort_key = (sort or "").strip().lower()
        column = _DOCUMENT_SORT_COLUMNS.get(sort_key)
        descending = (order or "").strip().lower() == "desc"
        if column is not None:
            order_by = (
                column.desc() if descending else column.asc(),
                DatasetDocument.id.asc(),
            )
        else:
            order_by = (
                DatasetDocument.folder_path,
                func.lower(DatasetDocument.original_name),
                DatasetDocument.id,
            )
        rows = (
            (
                await session.execute(
                    base.order_by(*order_by)
                    .offset(max(0, int(offset)))
                    .limit(min(max(1, int(limit)), 500))
                )
            )
            .scalars()
            .all()
        )
    return list(rows), total_filtered


_DUP_NAME_STOP = frozenset(
    {
        "rev",
        "revisione",
        "versione",
        "version",
        "ver",
        "copia",
        "copy",
        "old",
        "new",
        "nuovo",
        "nuova",
        "final",
        "finale",
        "def",
        "definitivo",
        "bozza",
        "draft",
        "documento",
        "document",
        "file",
        "allegato",
        "allegati",
        "pdf",
        "doc",
        "docx",
        "xls",
        "xlsx",
        "ppt",
        "pptx",
        "di",
        "del",
        "della",
        "delle",
        "dei",
        "degli",
        "il",
        "lo",
        "la",
        "i",
        "le",
        "un",
        "una",
        "uno",
        "e",
        "ed",
        "a",
        "al",
        "alla",
        "per",
        "con",
        "su",
        "da",
        "in",
        "of",
        "the",
        "and",
        "to",
    }
)


def _normalize_doc_name(name: str) -> tuple[str, set[str]]:
    import unicodedata

    raw = unicodedata.normalize("NFKD", name or "")
    raw = raw.encode("ascii", "ignore").decode("ascii").lower()
    raw = re.sub(r"\.[a-z0-9]{1,8}$", "", raw)
    tokens = {
        t
        for t in re.findall(r"[a-z0-9]+", raw)
        if len(t) >= 2 and t not in _DUP_NAME_STOP and not re.fullmatch(r"v?\d{1,3}", t)
    }
    return " ".join(sorted(tokens)) or raw, tokens


async def find_duplicate_groups(dataset_id: str) -> List[Dict[str, Any]]:
    """Group documents that share the same content hash or a very similar name.

    Similarity is intentionally conservative: exact SHA-256 equality, or
    filenames with meaningful token overlap (Jaccard >= 0.6 and >= 2 shared
    tokens). Groups are returned with all members so the admin can decide which
    copy to keep and discard the others.
    """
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
    if len(docs) < 2:
        return []
    parent = list(range(len(docs)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    by_sha: Dict[str, int] = {}
    for i, doc in enumerate(docs):
        sha = (doc.sha256 or "").strip().lower()
        if sha:
            if sha in by_sha:
                union(by_sha[sha], i)
            else:
                by_sha[sha] = i

    names = [_normalize_doc_name(doc.original_name or "") for doc in docs]
    for i in range(len(docs)):
        ni, ti = names[i]
        if not ti:
            continue
        for j in range(i + 1, len(docs)):
            nj, tj = names[j]
            if not tj:
                continue
            inter = len(ti & tj)
            if inter < 2:
                continue
            union_score = inter / len(ti | tj)
            if union_score >= 0.6 or (ni and ni == nj):
                union(i, j)

    grouped: Dict[int, List[int]] = {}
    for i in range(len(docs)):
        grouped.setdefault(find(i), []).append(i)
    out: List[Dict[str, Any]] = []
    for indices in grouped.values():
        if len(indices) < 2:
            continue
        members = [docs[i] for i in indices]
        shas = {m.sha256 for m in members if m.sha256}
        reason = "same_content" if len(shas) == 1 and members[0].sha256 else "similar"
        members.sort(key=lambda d: d.uploaded_at or d.id)
        out.append(
            {
                "reason": reason,
                "count": len(members),
                "bytes": sum(int(m.size_bytes or 0) for m in members),
                "members": [document_out(m) for m in members],
            }
        )
    out.sort(key=lambda g: (-g["bytes"], -g["count"]))
    return out


async def get_document(
    dataset_id: str, document_id: str, *, include_deleting: bool = False
) -> Optional[DatasetDocument]:
    async with get_async_session_maker()() as session:
        doc = await session.get(DatasetDocument, document_id)
    if doc is None or doc.dataset_id != dataset_id:
        return None
    if not include_deleting and doc.status == "deleting":
        return None
    return doc


async def get_document_or_404(dataset_id: str, document_id: str) -> DatasetDocument:
    doc = await get_document(dataset_id, document_id)
    if doc is None:
        raise DatasetError(E.ERR_DOCUMENT_NOT_FOUND, 404)
    return doc


async def document_pages(
    document_id: str, version: Optional[int] = None
) -> List[DatasetPage]:
    async with get_async_session_maker()() as session:
        q = select(DatasetPage).where(DatasetPage.document_id == document_id)
        if version is not None:
            q = q.where(DatasetPage.version == int(version))
        else:
            doc = await session.get(DatasetDocument, document_id)
            if doc is None:
                return []
            q = q.where(DatasetPage.version == doc.version)
        rows = (await session.execute(q.order_by(DatasetPage.page_no))).scalars().all()
    return list(rows)


async def read_page_text(
    dataset_id: str, document_id: str, page_no: int, *, version: Optional[int] = None
) -> Dict[str, Any]:
    doc = await get_document_or_404(dataset_id, document_id)
    ver = int(version or doc.version)
    async with get_async_session_maker()() as session:
        page = (
            (
                await session.execute(
                    select(DatasetPage).where(
                        DatasetPage.document_id == document_id,
                        DatasetPage.version == ver,
                        DatasetPage.page_no == int(page_no),
                    )
                )
            )
            .scalars()
            .first()
        )
    if page is None:
        raise DatasetError(E.ERR_PAGE_NOT_FOUND, 404)
    text = ""
    if page.status == "ok":
        path = storage.page_path(dataset_id, document_id, page.page_no, ver)
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            text = ""
    return {"page": page_out(page), "text": text}


async def _existing_in_folder(
    session, dataset_id: str, folder_path: str
) -> List[DatasetDocument]:
    return list(
        (
            await session.execute(
                select(DatasetDocument).where(
                    DatasetDocument.dataset_id == dataset_id,
                    DatasetDocument.folder_path == folder_path,
                )
            )
        )
        .scalars()
        .all()
    )


def _detect_is_zip(path: Path, filename: str) -> bool:
    from src.datasets.parsers.base import OFFICE_ZIP_EXTS, detect_kind, extension

    if extension(filename) in OFFICE_ZIP_EXTS:
        return False
    try:
        return detect_kind(path, filename) == "zip"
    except Exception:  # noqa: BLE001
        return False


async def _precheck_limits(
    dataset: Dataset, limits: DatasetLimits, *, add_count: int = 1, add_bytes: int = 0
) -> None:
    count, used = await usage(dataset.id)
    if count + add_count > limits.max_documents_per_dataset:
        raise DatasetError(
            E.ERR_DATASET_DOCUMENTS_LIMIT,
            409,
            limit=limits.max_documents_per_dataset,
        )
    if used + add_bytes > limits.max_dataset_mb * MB:
        raise DatasetError(
            E.ERR_DATASET_STORAGE_LIMIT, 409, limit=limits.max_dataset_mb
        )


async def _find_duplicate(
    session, dataset_id: str, sha256: str, exclude_id: Optional[str] = None
) -> Optional[str]:
    q = select(DatasetDocument.id, DatasetDocument.original_name).where(
        DatasetDocument.dataset_id == dataset_id,
        DatasetDocument.sha256 == sha256,
        DatasetDocument.status != "deleting",
    )
    if exclude_id:
        q = q.where(DatasetDocument.id != exclude_id)
    row = (await session.execute(q.limit(1))).first()
    return row[1] if row else None


async def upload_document(
    dataset: Dataset,
    *,
    filename: str,
    chunks: Iterable[bytes] | AsyncIterable[bytes],
    folder_path: str = "",
    mime: Optional[str] = None,
    uploaded_by: Optional[str] = None,
    on_conflict: str = "rename",
    priority: int = 10,
) -> Tuple[DatasetDocument, Dict[str, Any]]:
    """Stream one upload to ``tmp/``, enforce limits, create/replace the row.

    Returns ``(document, info)`` where ``info`` may carry ``duplicate_of`` and
    ``replaced``. Raises ``DatasetError`` with stable codes on refusal; the
    temp file is removed on every error path.
    """
    if not datasets_enabled():
        raise DatasetError(E.ERR_DATASETS_DISABLED, 503)
    if on_conflict not in ("replace", "rename"):
        raise DatasetError(E.ERR_INVALID_CONFLICT_MODE, 422)
    limits = await get_settings(dataset.tenant_id)
    try:
        clean_folder = storage.sanitize_folder_path(folder_path)
    except storage.StorageError as exc:
        raise DatasetError(exc.code, 422, **exc.details) from exc
    tmp: Optional[Path] = None
    try:
        tmp, sha, size = await storage.stream_to_tmp(
            dataset.id, chunks, max_bytes=limits.max_file_mb * MB
        )
        if size <= 0:
            raise DatasetError(E.ERR_FILE_EMPTY, 422)
        clean_name = storage.display_name(filename)
        async with get_async_session_maker()() as session:
            docs = await _existing_in_folder(session, dataset.id, clean_folder)
            existing = next(
                (d for d in docs if d.original_name.lower() == clean_name.lower()),
                None,
            )
            taken = {f"{d.folder_path}/{d.original_name}".lower() for d in docs}
            dup = await _find_duplicate(session, dataset.id, sha)
            replacing = existing is not None and on_conflict == "replace"
            current_count, current_bytes = await _usage(session, dataset.id)
            if replacing:
                # The replaced version frees its old bytes; no new document row.
                current_count -= 1
                current_bytes -= int(existing.size_bytes or 0)
            if current_count + 1 > limits.max_documents_per_dataset:
                raise DatasetError(
                    E.ERR_DATASET_DOCUMENTS_LIMIT,
                    409,
                    limit=limits.max_documents_per_dataset,
                )
            if current_bytes + size > limits.max_dataset_mb * MB:
                raise DatasetError(
                    E.ERR_DATASET_STORAGE_LIMIT, 409, limit=limits.max_dataset_mb
                )
            # Disk-full guard (plan §20/§24): refuse an upload that cannot fit
            # in the dataset volume instead of failing half-way during rename.
            try:
                import shutil as _shutil

                root = storage.datasets_root()
                root.mkdir(parents=True, exist_ok=True)
                free = _shutil.disk_usage(root).free
                if size > free:
                    raise DatasetError(
                        "insufficient_disk_space", 507, free_bytes=int(free)
                    )
            except DatasetError:
                raise
            except OSError:
                pass
            if replacing:
                # Replace keeps the row/ID and bumps the version; old derived
                # pages and Qdrant points stay searchable until the new index
                # job succeeds (blue/green per document, plan §8.4).
                existing.version = int(existing.version or 1) + 1
                existing.size_bytes = size
                existing.sha256 = sha
                existing.mime = (mime or "").split(";")[0].strip()[
                    :128
                ] or existing.mime
                existing.status = "queued"
                existing.parser = None
                existing.parser_version = None
                existing.page_count = None
                existing.pages_done = None
                existing.pages_failed = None
                existing.error_code = None
                existing.error_message = None
                existing.warning = None
                existing.parsed_at = None
                existing.uploaded_by = uploaded_by
                existing.uploaded_at = _now()
                doc = existing
                replaced = True
            else:
                display = storage.unique_display_name(
                    clean_name,
                    clean_folder,
                    taken,
                    on_conflict="rename",
                )
                stored = storage.sanitize_stored_name(display)
                doc = DatasetDocument(
                    id=new_uuid7_str(),
                    tenant_id=dataset.tenant_id,
                    dataset_id=dataset.id,
                    folder_path=clean_folder,
                    original_name=display,
                    stored_name=stored,
                    mime=(mime or "").split(";")[0].strip()[:128] or None,
                    size_bytes=size,
                    sha256=sha,
                    version=1,
                    status="queued",
                    source_type="upload",
                    uploaded_by=uploaded_by,
                )
                session.add(doc)
                replaced = False
            await session.commit()
            await session.refresh(doc)
        # Move the temp upload atomically into files/<doc>/<stored> (after the
        # row exists so a crash leaves no unreferenced original? rename first
        # then commit would be ideal; a failed commit cleans tmp. We commit
        # row then move and if move fails mark failed).
        try:
            storage.commit_file(dataset.id, doc.id, doc.stored_name, tmp)
            tmp = None
        except Exception as exc:  # noqa: BLE001
            async with get_async_session_maker()() as session:
                row = await session.get(DatasetDocument, doc.id)
                if row is not None:
                    row.status = "failed"
                    row.error_code = "storage_error"
                    row.error_message = str(exc)[:300]
                    await session.commit()
            raise DatasetError("storage_error", 500) from exc
        if replaced:
            # A replaced version must get a fresh parse even if the old
            # parse/extract job is still running (dedupe would otherwise
            # reuse it and leave the new version stuck in "queued").
            try:
                from src.datasets import worker as worker_mod

                worker_mod.cancel_children_for_document(doc.id)
            except Exception:  # noqa: BLE001
                pass
        if _detect_is_zip(
            storage.original_path(dataset.id, doc.id, doc.stored_name),
            doc.original_name,
        ):
            await queue.enqueue(
                dataset_id=dataset.id,
                document_id=doc.id,
                job_type="extract_archive",
                tenant_id=dataset.tenant_id,
                priority=priority,
                dedupe=not replaced,
                payload={"on_conflict": on_conflict},
            )
        else:
            await queue.enqueue(
                dataset_id=dataset.id,
                document_id=doc.id,
                job_type="parse",
                tenant_id=dataset.tenant_id,
                priority=priority,
                dedupe=not replaced,
            )
        return doc, {"duplicate_of": dup, "replaced": replaced}
    finally:
        if tmp is not None:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass


async def archive_existing_document(
    dataset_id: str, folder_path: str, filename: str
) -> Optional[DatasetDocument]:
    """Existing document at folder/filename (ZIP replace conflict lookup)."""
    clean_folder = storage.sanitize_folder_path(folder_path)
    clean_name = storage.display_name(filename)
    async with get_async_session_maker()() as session:
        docs = await _existing_in_folder(session, dataset_id, clean_folder)
    return next(
        (
            d
            for d in docs
            if d.original_name.lower() == clean_name.lower() and d.status != "deleting"
        ),
        None,
    )


async def snapshot_document_fields(doc_id: str) -> Optional[Dict[str, Any]]:
    """Fields changed by a staged replace, for atomic multi-entry rollback."""
    async with get_async_session_maker()() as session:
        row = await session.get(DatasetDocument, doc_id)
        if row is None:
            return None
        return {
            "id": row.id,
            "version": row.version,
            "size_bytes": row.size_bytes,
            "sha256": row.sha256,
            "mime": row.mime,
            "status": row.status,
            "parser": row.parser,
            "parser_version": row.parser_version,
            "page_count": row.page_count,
            "pages_done": row.pages_done,
            "pages_failed": row.pages_failed,
            "error_code": row.error_code,
            "error_message": row.error_message,
            "warning": row.warning,
            "parsed_at": row.parsed_at,
            "folder_path": row.folder_path,
            "original_name": row.original_name,
            "stored_name": row.stored_name,
            "uploaded_by": row.uploaded_by,
            "uploaded_at": row.uploaded_at,
        }


async def restore_document_fields(snapshot: Dict[str, Any]) -> None:
    async with get_async_session_maker()() as session:
        row = await session.get(DatasetDocument, str(snapshot["id"]))
        if row is None:
            return
        for field_name, value in snapshot.items():
            if field_name == "id":
                continue
            if hasattr(row, field_name):
                setattr(row, field_name, value)
        await session.commit()


async def create_staged_document(
    dataset: Dataset,
    *,
    src_path: Path,
    filename: str,
    folder_path: str,
    mime: Optional[str] = None,
    uploaded_by: Optional[str] = None,
    on_conflict: str = "rename",
    priority: int = 10,
    enqueue_job: bool = True,
    stored_only: bool = False,
    commit_file: bool = True,
) -> DatasetDocument:
    """Create a document from an already extracted/staged file (ZIP/mail).

    Used by the worker for ZIP entries and email attachments. Callers that
    extract many files should validate the batch limits first to keep the
    archive all-or-nothing guarantee.
    """
    clean_folder = storage.sanitize_folder_path(folder_path)
    clean_name = storage.display_name(filename)
    size = src_path.stat().st_size
    sha = _sha256_file(src_path)
    async with get_async_session_maker()() as session:
        docs = await _existing_in_folder(session, dataset.id, clean_folder)
        existing = next(
            (d for d in docs if d.original_name.lower() == clean_name.lower()), None
        )
        taken = {f"{d.folder_path}/{d.original_name}".lower() for d in docs}
        replaced = existing is not None and on_conflict == "replace"
        if replaced:
            existing.version = int(existing.version or 1) + 1
            existing.size_bytes = size
            existing.sha256 = sha
            existing.mime = mime or existing.mime
            existing.status = "stored_only" if stored_only else "queued"
            existing.parser = None
            existing.parser_version = None
            existing.page_count = None
            existing.pages_done = None
            existing.pages_failed = None
            existing.error_code = None
            existing.error_message = None
            existing.warning = None
            existing.parsed_at = _now() if stored_only else None
            existing.folder_path = clean_folder
            existing.uploaded_by = uploaded_by
            existing.uploaded_at = _now()
            doc = existing
        else:
            display = storage.unique_display_name(
                clean_name, clean_folder, taken, on_conflict="rename"
            )
            stored = storage.sanitize_stored_name(display)
            doc = DatasetDocument(
                id=new_uuid7_str(),
                tenant_id=dataset.tenant_id,
                dataset_id=dataset.id,
                folder_path=clean_folder,
                original_name=display,
                stored_name=stored,
                mime=mime,
                size_bytes=size,
                sha256=sha,
                version=1,
                status="stored_only" if stored_only else "queued",
                source_type="upload",
                uploaded_by=uploaded_by,
                parsed_at=_now() if stored_only else None,
            )
            session.add(doc)
        await session.commit()
        await session.refresh(doc)
    if commit_file:
        target = storage.original_path(dataset.id, doc.id, doc.stored_name)
        target.parent.mkdir(parents=True, exist_ok=True)
        # shutil.move works across filesystems (staged extracted dir is under
        # data/datasets, same volume, os.replace is atomic; fallback copy).
        import shutil

        try:
            os.replace(src_path, target)
        except OSError:
            shutil.move(str(src_path), str(target))
    if enqueue_job and not stored_only:
        if replaced:
            try:
                from src.datasets import worker as worker_mod

                worker_mod.cancel_children_for_document(doc.id)
            except Exception:  # noqa: BLE001
                pass
        await queue.enqueue(
            dataset_id=dataset.id,
            document_id=doc.id,
            job_type="parse",
            tenant_id=dataset.tenant_id,
            priority=priority,
            dedupe=not replaced,
        )
    return doc


def _sha256_file(path: Path) -> str:
    import hashlib

    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


async def update_document(
    dataset: Dataset, doc: DatasetDocument, patch: Dict[str, Any]
) -> DatasetDocument:
    """Move / rename a document (no disk move: paths use IDs)."""
    async with get_async_session_maker()() as session:
        row = await session.get(DatasetDocument, doc.id)
        if row is None or row.dataset_id != dataset.id or row.status == "deleting":
            raise DatasetError(E.ERR_DOCUMENT_NOT_FOUND, 404)
        new_folder = row.folder_path
        if "folder_path" in patch and patch["folder_path"] is not None:
            try:
                new_folder = storage.sanitize_folder_path(patch["folder_path"])
            except storage.StorageError as exc:
                raise DatasetError(exc.code, 422) from exc
        new_name = row.original_name
        if patch.get("original_name"):
            new_name = storage.display_name(str(patch["original_name"]))
        docs = await _existing_in_folder(session, dataset.id, new_folder)
        conflict = next(
            (
                d
                for d in docs
                if d.id != row.id and d.original_name.lower() == new_name.lower()
            ),
            None,
        )
        if conflict is not None:
            raise DatasetError(
                "document_name_conflict", 409, name=conflict.original_name
            )
        changed_meta = (new_folder != row.folder_path) or (
            new_name != row.original_name
        )
        row.folder_path = new_folder
        row.original_name = new_name
        await session.commit()
        await session.refresh(row)
    if changed_meta and row.status in ("ready", "partial", "indexing"):
        # File name/folder are embedded and in the payload: reindex the
        # document in the active generation to keep search/citations aligned.
        if dataset.active_generation is not None:
            await queue.enqueue(
                dataset_id=dataset.id,
                document_id=row.id,
                generation=dataset.active_generation,
                job_type="index",
                tenant_id=dataset.tenant_id,
                priority=20,
                dedupe=False,
            )
    return row


async def delete_document(dataset: Dataset, doc: DatasetDocument) -> DatasetDocument:
    """Mark ``deleting`` immediately (search discards it) and enqueue purge."""
    async with get_async_session_maker()() as session:
        row = await session.get(DatasetDocument, doc.id)
        if row is None or row.dataset_id != dataset.id:
            raise DatasetError(E.ERR_DOCUMENT_NOT_FOUND, 404)
        row.status = "deleting"
        await session.commit()
        await session.refresh(row)
    await queue.cancel_for_document(doc.id)
    try:
        from src.datasets import worker as worker_mod

        await worker_mod.cancel_document(doc.id)
    except Exception:  # noqa: BLE001
        pass
    await queue.enqueue(
        dataset_id=dataset.id,
        document_id=doc.id,
        job_type="delete_document",
        tenant_id=dataset.tenant_id,
        priority=50,
        dedupe=False,
    )
    return row


async def retry_document(dataset: Dataset, doc: DatasetDocument) -> DatasetDocument:
    """Parse (and index) a document again, e.g. after configuring OCR."""
    if doc.status in ("queued", "parsing", "indexing", "deleting"):
        raise DatasetError(E.ERR_DOCUMENT_PROCESSING, 409)
    async with get_async_session_maker()() as session:
        row = await session.get(DatasetDocument, doc.id)
        if row is None or row.dataset_id != dataset.id:
            raise DatasetError(E.ERR_DOCUMENT_NOT_FOUND, 404)
        row.status = "queued"
        row.error_code = None
        row.error_message = None
        row.warning = None
        row.pages_done = 0
        row.pages_failed = None
        row.parsed_at = None
        await session.commit()
        await session.refresh(row)
    await queue.enqueue(
        dataset_id=dataset.id,
        document_id=doc.id,
        job_type="parse",
        tenant_id=dataset.tenant_id,
        priority=20,
        dedupe=False,
    )
    return row


async def bulk_documents(
    dataset: Dataset,
    action: str,
    document_ids: Sequence[str],
    *,
    folder_path: Optional[str] = None,
    actor: Optional[str] = None,
) -> Dict[str, Any]:
    """Apply retry/delete/move to several documents; returns counts/errors."""
    done: List[str] = []
    errors: List[Dict[str, Any]] = []
    for doc_id in document_ids:
        doc = await get_document(dataset.id, doc_id)
        if doc is None:
            errors.append({"id": doc_id, "code": E.ERR_DOCUMENT_NOT_FOUND})
            continue
        try:
            if action == "retry":
                await retry_document(dataset, doc)
            elif action == "delete":
                await delete_document(dataset, doc)
            elif action == "move":
                if folder_path is None:
                    raise DatasetError(E.ERR_INVALID_FOLDER_PATH, 422)
                await update_document(dataset, doc, {"folder_path": folder_path})
            else:
                raise DatasetError("invalid_bulk_action", 422)
            done.append(doc_id)
        except DatasetError as exc:
            errors.append({"id": doc_id, "code": exc.code})
    return {"ok": len(errors) == 0, "done": done, "errors": errors}


# --- archive commit helper (used by worker) -----------------------------------------


def archive_child_folder(base_folder: str, archive_name: str, entry_folder: str) -> str:
    """Virtual folder of a file extracted from ``archive_name``."""
    root = Path(archive_name).stem or "archive"
    parts = [base_folder.strip("/"), root.strip("/")]
    if entry_folder:
        parts.append(entry_folder.strip("/"))
    joined = "/".join(p for p in parts if p)
    try:
        return storage.sanitize_folder_path(joined)
    except storage.StorageError:
        # Fall back to the archive root if a weird entry path slipped through.
        return storage.sanitize_folder_path(
            "/".join(p for p in (base_folder, root) if p)
        )


async def read_manifest(
    dataset_id: str, document_id: str, version: int
) -> Optional[Dict[str, Any]]:
    path = storage.manifest_path(dataset_id, document_id, version)
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


async def dataset_for_project(project_id: int) -> Optional[Dataset]:
    async with get_async_session_maker()() as session:
        return (
            (
                await session.execute(
                    select(Dataset).where(
                        Dataset.project_id == project_id,
                        Dataset.kind == "project",
                        Dataset.deleted_at.is_(None),
                    )
                )
            )
            .scalars()
            .first()
        )


async def project_files_counters(project_id: int) -> Tuple[int, int]:
    """``(documents, bytes)`` of the hidden project dataset (admin summary)."""
    ds = await dataset_for_project(project_id)
    if ds is None:
        return 0, 0
    return await usage(ds.id)
