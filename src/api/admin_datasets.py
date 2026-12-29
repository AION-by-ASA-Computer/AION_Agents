"""Admin API for datasets (admin-ui -> Dataset page, plan §15.1).

Routes under ``/admin/datasets*`` need the ``datasets`` admin area
(``src/access/admin_areas.py``) and, for library datasets, the ``dataset``
manage scope (creator or allowed via group rule). ``/admin/dataset-settings``
belongs to the ``settings`` area. Project datasets never appear here; the
Project page only shows their counters.

All mutating endpoints write explicit audit events (``dataset.*``) without
file contents, queries or secrets in the payload.
"""

from __future__ import annotations

import io
import os
import time
from typing import Any, Dict, List, Optional

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    UploadFile,
)
from fastapi.responses import FileResponse

from src.access import manage
from src.api.auth_login import ChatAuthIdentity, require_admin_role
from src.api.admin_projects import _project as _get_project  # reuse error shape
from src.data.audit import record_admin_action
from src.data.engine import get_async_session_maker
from src.datasets import (
    access,
    indexes,
    model_settings,
    queue,
    retrieval,
    service,
    storage,
    vector_store,
)
from src.datasets import errors as E
from src.datasets.errors import DatasetError
from src.datasets.schemas import (
    ActivateRequest,
    AgentDatasetsPut,
    DatasetModelSettingsPut,
    ModelSettingsProbeRequest,
    DatasetCreate,
    DatasetPatch,
    DatasetSettingsPatch,
    DocumentBulkAction,
    DocumentPatch,
    ReindexRequest,
    SearchRequest,
)
from src.datasets.settings import SettingsError, get_settings, update_settings


async def _require_datasets_enabled() -> None:
    if not service.datasets_enabled():
        raise HTTPException(503, detail={"code": E.ERR_DATASETS_DISABLED})


router = APIRouter(
    tags=["admin-datasets"], dependencies=[Depends(_require_datasets_enabled)]
)


def _tenant() -> str:
    return (os.getenv("AION_DEFAULT_TENANT_ID") or "default").strip() or "default"


def _actor(auth: ChatAuthIdentity) -> str:
    return auth.identifier or auth.user_row_id or "admin"


def _http(exc: DatasetError | storage.StorageError | SettingsError) -> HTTPException:
    if isinstance(exc, SettingsError):
        return HTTPException(
            422, detail={"code": E.ERR_DATASET_SETTINGS_INVALID, "field": str(exc)}
        )
    if isinstance(exc, storage.StorageError):
        return HTTPException(exc.status, detail={"code": exc.code, **exc.details})
    status = getattr(exc, "status", 400)
    return HTTPException(status, detail=exc.detail())


async def _library_dataset(dataset_id: str):
    """Existing non-deleted library dataset (project ones are 404 here)."""
    ds = await service.get_dataset(dataset_id, tenant_id=_tenant())
    if ds is None or ds.kind != "library":
        raise HTTPException(404, detail={"code": E.ERR_DATASET_NOT_FOUND})
    return ds


async def _manageable(
    auth: ChatAuthIdentity, dataset_id: str, *, kind: str = "library"
):
    ds = (
        await _library_dataset(dataset_id)
        if kind == "library"
        else await service.get_dataset_or_404(dataset_id, tenant_id=_tenant())
    )
    if ds.kind == "project":
        raise HTTPException(404, detail={"code": E.ERR_DATASET_NOT_FOUND})
    try:
        await manage.ensure_can_manage(auth, manage.RT_DATASET, ds.id)
    except HTTPException:
        raise
    return ds


async def _audit(
    auth: ChatAuthIdentity, operation: str, ds_id: Optional[str], **payload: Any
) -> None:
    try:
        await record_admin_action(
            tenant_id=_tenant(),
            actor=_actor(auth),
            operation=operation,
            resource_type="dataset",
            resource_id=ds_id,
            payload=payload or None,
        )
    except Exception:  # noqa: BLE001 - audit must not break a completed action
        pass


# --- list / create / detail ----------------------------------------------------------


@router.get("/datasets/health")
async def datasets_health(_auth: ChatAuthIdentity = Depends(require_admin_role)):
    """Qdrant + embedding availability shown on the Dataset page."""
    q = await vector_store.health()
    from src.datasets.embeddings import current_settings_profile, external_configured

    profile = current_settings_profile()
    return {
        "datasets_enabled": service.datasets_enabled(),
        "qdrant": q,
        "embedding": {
            "provider": profile.provider,
            "model": profile.model,
            "builtin": not external_configured(),
        },
        "reranker": {
            "configured": __import__(
                "src.datasets.rerank", fromlist=["rerank_enabled"]
            ).rerank_enabled()
        },
    }


@router.get("/dataset-migration")
async def get_dataset_migration(
    _auth: ChatAuthIdentity = Depends(require_admin_role),
) -> Dict[str, Any]:
    """Banner data: legacy documents migration counts/errors (plan §18.6)."""
    from src.datasets.migration import migration_status

    return await migration_status()


@router.post("/dataset-migration/retry")
async def retry_dataset_migration(
    auth: ChatAuthIdentity = Depends(require_admin_role),
) -> Dict[str, Any]:
    """Run the idempotent legacy documents migration again (e.g. after fixing OCR/embedding)."""
    from src.datasets.migration import migrate_existing_documents, migration_status

    await migrate_existing_documents()
    return await migration_status()


@router.get("/datasets")
async def list_datasets(
    q: Optional[str] = Query(default=None, max_length=200),
    auth: ChatAuthIdentity = Depends(require_admin_role),
) -> List[Dict[str, Any]]:
    """Library datasets visible to the caller, with counts and linked agents."""
    rows = await service.list_datasets(tenant_id=_tenant(), search=q)
    scope = await manage.manageable_ids(auth, manage.RT_DATASET)
    out: List[Dict[str, Any]] = []
    for ds in rows:
        if scope is not None and ds.id not in scope:
            continue
        item = await service.dataset_details(ds)
        item["manageable"] = True
        out.append(item)
    return out


@router.post("/datasets", status_code=201)
async def create_dataset(
    body: DatasetCreate, auth: ChatAuthIdentity = Depends(require_admin_role)
) -> Dict[str, Any]:
    """Create a library dataset; an initial generation captures embedding settings."""
    try:
        ds = await service.create_dataset(
            tenant_id=_tenant(),
            name=body.name,
            description=body.description,
            language=body.language,
            chunk_size=body.chunk_size,
            chunk_overlap=body.chunk_overlap,
            users_can_download=body.users_can_download,
            show_original_documents=body.show_original_documents,
            created_by=auth.user_row_id or auth.identifier,
            kind="library",
        )
    except DatasetError as exc:
        raise _http(exc) from exc
    await manage.record_created(auth, manage.RT_DATASET, ds.id)
    await _audit(auth, "dataset.create", ds.id, name=ds.name, slug=ds.slug)
    return await service.dataset_details(ds)


@router.post("/datasets/reindex-all")
async def reindex_all(
    auth: ChatAuthIdentity = Depends(require_admin_role),
) -> Dict[str, Any]:
    """Start a blue/green reindex for every library dataset that is not busy."""
    started: List[str] = []
    skipped: List[Dict[str, str]] = []
    scope = await manage.manageable_ids(auth, manage.RT_DATASET)
    for ds in await service.list_datasets(tenant_id=_tenant()):
        if scope is not None and ds.id not in scope:
            continue
        try:
            await indexes.start_reindex(ds, created_by=_actor(auth))
            started.append(ds.id)
        except DatasetError as exc:
            skipped.append({"id": ds.id, "code": exc.code})
    await _audit(auth, "dataset.reindex", None, datasets=started, skipped=len(skipped))
    return {"started": started, "skipped": skipped}


@router.get("/datasets/{dataset_id}")
async def get_dataset(
    dataset_id: str, auth: ChatAuthIdentity = Depends(require_admin_role)
) -> Dict[str, Any]:
    ds = await _manageable(auth, dataset_id)
    out = await service.dataset_details(ds)
    out["generations"] = [
        service.generation_out(g) for g in await service.list_generations(ds.id)
    ]
    out["limits"] = (await get_settings(_tenant())).as_dict()
    return out


@router.patch("/datasets/{dataset_id}")
async def patch_dataset(
    dataset_id: str,
    body: DatasetPatch,
    auth: ChatAuthIdentity = Depends(require_admin_role),
) -> Dict[str, Any]:
    await _manageable(auth, dataset_id)
    patch = body.model_dump(exclude_unset=True)
    try:
        ds = await service.update_dataset(
            dataset_id, patch, actor=auth.user_row_id or auth.identifier
        )
    except DatasetError as exc:
        raise _http(exc) from exc
    await _audit(auth, "dataset.update", dataset_id, fields=sorted(patch.keys()))
    return await service.dataset_details(ds)


@router.delete("/datasets/{dataset_id}")
async def delete_dataset(
    dataset_id: str, auth: ChatAuthIdentity = Depends(require_admin_role)
) -> Dict[str, Any]:
    await _manageable(auth, dataset_id)
    try:
        ds = await service.delete_dataset(dataset_id)
    except DatasetError as exc:
        raise _http(exc) from exc
    await manage.forget(manage.RT_DATASET, dataset_id)
    await _audit(auth, "dataset.delete", dataset_id, name=ds.name)
    return {"ok": True, "id": dataset_id}


# --- documents -----------------------------------------------------------------------


@router.get("/datasets/{dataset_id}/documents")
async def list_documents(
    dataset_id: str,
    folder: Optional[str] = Query(default=None),
    status: Optional[str] = Query(default=None),
    q: Optional[str] = Query(default=None),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=100, ge=1, le=500),
    sort: Optional[str] = Query(default=None),
    order: Optional[str] = Query(default=None),
    auth: ChatAuthIdentity = Depends(require_admin_role),
) -> Dict[str, Any]:
    ds = await _manageable(auth, dataset_id)
    docs, total = await service.list_documents(
        ds.id,
        folder=folder,
        status=status,
        q=q,
        offset=offset,
        limit=limit,
        sort=sort,
        order=order,
    )
    count, bytes_used = await service.usage(ds.id)
    limits = await get_settings(_tenant())
    return {
        "documents": [service.document_out(d) for d in docs],
        "total": total,
        "usage": {"documents": count, "bytes": bytes_used},
        "summary": await service.document_summary(ds.id),
        "folders": await service.folder_stats(ds.id),
        "limits": limits.as_dict(),
    }


@router.get("/datasets/{dataset_id}/duplicates")
async def list_document_duplicates(
    dataset_id: str,
    auth: ChatAuthIdentity = Depends(require_admin_role),
) -> Dict[str, Any]:
    """Groups of duplicate/similar documents for the manual keep/discard UI."""
    ds = await _manageable(auth, dataset_id)
    groups = await service.find_duplicate_groups(ds.id)
    return {
        "groups": groups,
        "total_groups": len(groups),
        "total_documents": sum(g["count"] for g in groups),
    }


@router.post("/datasets/{dataset_id}/documents", status_code=201)
async def upload_document(
    dataset_id: str,
    request: Request,
    file: UploadFile = File(...),
    folder_path: Optional[str] = Form(default=None),
    on_conflict: Optional[str] = Form(default=None),
    auth: ChatAuthIdentity = Depends(require_admin_role),
) -> Dict[str, Any]:
    """Upload one file (streamed to disk) with folder_path/on_conflict options."""
    ds = await _manageable(auth, dataset_id)
    # Accept folder_path/on_conflict as query parameters too (clients vary).
    if folder_path is None:
        folder_path = request.query_params.get("folder_path", "")
    if on_conflict is None:
        on_conflict = request.query_params.get("on_conflict", "rename")
    name = (file.filename or "").strip() or "document"
    try:
        doc, info = await service.upload_document(
            ds,
            filename=name,
            chunks=storage.upload_chunks(file),
            folder_path=folder_path or "",
            mime=file.content_type,
            uploaded_by=auth.user_row_id,
            on_conflict=on_conflict or "rename",
        )
    except (DatasetError, storage.StorageError) as exc:
        raise _http(exc) from exc
    op = "dataset.document_replace" if info.get("replaced") else "dataset.document_add"
    await _audit(
        auth, op, ds.id, document_id=doc.id, name=doc.original_name, size=doc.size_bytes
    )
    out = service.document_out(doc)
    out.update(
        {"duplicate_of": info.get("duplicate_of"), "replaced": info.get("replaced")}
    )
    return out


@router.post("/datasets/{dataset_id}/documents/bulk")
async def bulk_documents(
    dataset_id: str,
    body: DocumentBulkAction,
    auth: ChatAuthIdentity = Depends(require_admin_role),
) -> Dict[str, Any]:
    ds = await _manageable(auth, dataset_id)
    res = await service.bulk_documents(
        ds,
        body.action,
        body.document_ids,
        folder_path=body.folder_path,
        actor=auth.user_row_id,
    )
    await _audit(
        auth, "dataset.document_bulk", ds.id, action=body.action, count=len(res["done"])
    )
    if body.action == "delete" and res["done"]:
        # One explicit delete event per affected document id list (stable
        # audit operation dataset.document_delete, plan §16).
        await _audit(
            auth,
            "dataset.document_delete",
            ds.id,
            document_ids=res["done"],
            count=len(res["done"]),
        )
    return res


async def _document(ds, doc_id: str):
    doc = await service.get_document(ds.id, doc_id, include_deleting=True)
    if doc is None:
        raise HTTPException(404, detail={"code": E.ERR_DOCUMENT_NOT_FOUND})
    return doc


@router.get("/datasets/{dataset_id}/documents/{document_id}")
async def get_document(
    dataset_id: str,
    document_id: str,
    auth: ChatAuthIdentity = Depends(require_admin_role),
) -> Dict[str, Any]:
    ds = await _manageable(auth, dataset_id)
    doc = await _document(ds, document_id)
    out = service.document_out(doc)
    pages = await service.document_pages(doc.id, version=doc.version)
    out["pages"] = [service.page_out(p) for p in pages]
    return out


@router.patch("/datasets/{dataset_id}/documents/{document_id}")
async def patch_document(
    dataset_id: str,
    document_id: str,
    body: DocumentPatch,
    auth: ChatAuthIdentity = Depends(require_admin_role),
) -> Dict[str, Any]:
    ds = await _manageable(auth, dataset_id)
    doc = await _document(ds, document_id)
    try:
        updated = await service.update_document(
            ds, doc, body.model_dump(exclude_unset=True)
        )
    except DatasetError as exc:
        raise _http(exc) from exc
    await _audit(auth, "dataset.document_update", ds.id, document_id=doc.id)
    return service.document_out(updated)


@router.delete("/datasets/{dataset_id}/documents/{document_id}")
async def delete_document(
    dataset_id: str,
    document_id: str,
    auth: ChatAuthIdentity = Depends(require_admin_role),
) -> Dict[str, Any]:
    ds = await _manageable(auth, dataset_id)
    doc = await _document(ds, document_id)
    if doc.status != "deleting":
        try:
            doc = await service.delete_document(ds, doc)
        except DatasetError as exc:
            raise _http(exc) from exc
        await _audit(
            auth,
            "dataset.document_delete",
            ds.id,
            document_id=document_id,
            name=doc.original_name,
        )
    return service.document_out(doc)


@router.post("/datasets/{dataset_id}/documents/{document_id}/retry")
async def retry_document(
    dataset_id: str,
    document_id: str,
    auth: ChatAuthIdentity = Depends(require_admin_role),
) -> Dict[str, Any]:
    ds = await _manageable(auth, dataset_id)
    doc = await _document(ds, document_id)
    try:
        updated = await service.retry_document(ds, doc)
    except DatasetError as exc:
        raise _http(exc) from exc
    await _audit(auth, "dataset.document_retry", ds.id, document_id=document_id)
    return service.document_out(updated)


@router.get("/datasets/{dataset_id}/documents/{document_id}/download")
async def download_document(
    dataset_id: str,
    document_id: str,
    auth: ChatAuthIdentity = Depends(require_admin_role),
):
    ds = await _manageable(auth, dataset_id)
    doc = await _document(ds, document_id)
    path = storage.original_path(ds.id, doc.id, doc.stored_name)
    if not path.is_file():
        raise HTTPException(404, detail={"code": E.ERR_DOCUMENT_NOT_FOUND})
    # Always served as an attachment with nosniff (plan §21.4): HTML/SVG are
    # never rendered inline from the admin origin.
    return FileResponse(
        path,
        media_type=doc.mime or "application/octet-stream",
        filename=doc.original_name,
        headers={"X-Content-Type-Options": "nosniff"},
    )


@router.get("/datasets/{dataset_id}/documents/{document_id}/pages")
async def list_document_pages(
    dataset_id: str,
    document_id: str,
    auth: ChatAuthIdentity = Depends(require_admin_role),
) -> Dict[str, Any]:
    ds = await _manageable(auth, dataset_id)
    doc = await _document(ds, document_id)
    pages = await service.document_pages(doc.id, version=doc.version)
    return {"pages": [service.page_out(p) for p in pages], "version": doc.version}


@router.get("/datasets/{dataset_id}/documents/{document_id}/pages/{page_no}")
async def get_document_page(
    dataset_id: str,
    document_id: str,
    page_no: int,
    auth: ChatAuthIdentity = Depends(require_admin_role),
) -> Dict[str, Any]:
    ds = await _manageable(auth, dataset_id)
    try:
        return await service.read_page_text(ds.id, document_id, page_no)
    except DatasetError as exc:
        raise _http(exc) from exc


# --- per-dataset model overrides (embedding / rerank / OCR) ---------------------------


@router.get("/datasets/{dataset_id}/model-settings")
async def get_dataset_model_settings(
    dataset_id: str, auth: ChatAuthIdentity = Depends(require_admin_role)
) -> Dict[str, Any]:
    """Effective endpoints/models of this dataset (default vs custom) and if
    the embedding model needs a reindex; secrets are masked."""
    ds = await _manageable(auth, dataset_id)
    return await model_settings.model_settings_payload(ds)


@router.put("/datasets/{dataset_id}/model-settings")
async def put_dataset_model_settings(
    dataset_id: str,
    body: DatasetModelSettingsPut,
    auth: ChatAuthIdentity = Depends(require_admin_role),
) -> Dict[str, Any]:
    """Set default/custom overrides for embedding, reranking and OCR.

    Changing the embedding model starts a blue/green reindex automatically;
    API keys are encrypted and returned masked.
    """
    ds = await _manageable(auth, dataset_id)
    payload = body.model_dump(exclude_unset=True)
    try:
        out = await model_settings.save_model_settings(
            ds, payload, actor=auth.user_row_id or auth.identifier
        )
    except DatasetError as exc:
        raise _http(exc) from exc
    await _audit(
        auth,
        "dataset.model_settings_update",
        ds.id,
        sections=sorted(payload.keys()),
        embedding_changed=bool(out.get("reindex_started")),
    )
    return out


@router.post("/datasets/{dataset_id}/model-settings/probe")
async def probe_dataset_model_settings(
    dataset_id: str,
    body: ModelSettingsProbeRequest,
    auth: ChatAuthIdentity = Depends(require_admin_role),
) -> Dict[str, Any]:
    """Probe GET /models for an override card using the stored key when masked."""
    ds = await _manageable(auth, dataset_id)
    try:
        return await model_settings.probe_model_endpoint(
            ds,
            body.section,
            body.base_url,
            provider=body.provider,
            api_key=body.api_key,
        )
    except DatasetError as exc:
        raise _http(exc) from exc


# --- generations / jobs / search -----------------------------------------------------


@router.post("/datasets/{dataset_id}/reindex")
async def reindex_dataset(
    dataset_id: str,
    body: Optional[ReindexRequest] = None,
    auth: ChatAuthIdentity = Depends(require_admin_role),
) -> Dict[str, Any]:
    ds = await _manageable(auth, dataset_id)
    try:
        gen = await indexes.start_reindex(
            ds, created_by=auth.user_row_id or auth.identifier
        )
    except DatasetError as exc:
        raise _http(exc) from exc
    await _audit(auth, "dataset.reindex", ds.id, generation=gen.generation)
    return service.generation_out(gen) or {}


@router.get("/datasets/{dataset_id}/generations")
async def list_generations(
    dataset_id: str, auth: ChatAuthIdentity = Depends(require_admin_role)
) -> List[Dict[str, Any]]:
    ds = await _manageable(auth, dataset_id)
    return [
        service.generation_out(g) or {} for g in await service.list_generations(ds.id)
    ]


@router.post("/datasets/{dataset_id}/reindex/{generation}/cancel")
async def cancel_reindex(
    dataset_id: str,
    generation: int,
    auth: ChatAuthIdentity = Depends(require_admin_role),
) -> Dict[str, Any]:
    ds = await _manageable(auth, dataset_id)
    try:
        gen = await indexes.cancel_generation(ds, generation)
    except DatasetError as exc:
        raise _http(exc) from exc
    await _audit(auth, "dataset.reindex_cancel", ds.id, generation=generation)
    return {"ok": True, "generation": service.generation_out(gen)}


@router.post("/datasets/{dataset_id}/reindex/{generation}/activate")
async def activate_reindex(
    dataset_id: str,
    generation: int,
    body: Optional[ActivateRequest] = None,
    auth: ChatAuthIdentity = Depends(require_admin_role),
) -> Dict[str, Any]:
    ds = await _manageable(auth, dataset_id)
    try:
        gen = await indexes.activate_generation(
            ds, generation, force=bool(body.force if body else False)
        )
    except DatasetError as exc:
        raise _http(exc) from exc
    await _audit(auth, "dataset.reindex_activate", ds.id, generation=generation)
    return {"ok": True, "generation": service.generation_out(gen)}


@router.get("/datasets/{dataset_id}/jobs")
async def list_jobs(
    dataset_id: str,
    status: Optional[str] = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    auth: ChatAuthIdentity = Depends(require_admin_role),
) -> List[Dict[str, Any]]:
    ds = await _manageable(auth, dataset_id)
    return await queue.list_jobs(ds.id, status=status, limit=limit)


@router.post("/datasets/{dataset_id}/search")
async def search_dataset(
    dataset_id: str,
    body: SearchRequest,
    auth: ChatAuthIdentity = Depends(require_admin_role),
) -> Dict[str, Any]:
    """Admin "try search": query and results with scores per stage."""
    ds = await _manageable(auth, dataset_id)
    started = time.monotonic()
    try:
        res = await retrieval.retrieve(
            question=body.question,
            queries=body.queries,
            explicit_datasets=[ds],
            top_k=body.top_k,
            folder=body.folder,
            document_ids=body.document_ids,
        )
    except DatasetError as exc:
        raise _http(exc) from exc
    res["elapsed_ms"] = int((time.monotonic() - started) * 1000)
    res["dataset_id"] = ds.id
    return res


# --- agent links ---------------------------------------------------------------------


async def _global_agent_slug(slug: str) -> str:
    from src.agent_profile import profile_manager
    from src.runtime import profile_layout

    if (
        not profile_layout.is_valid_slug(slug or "")
        or profile_manager.private_profile_owner(slug) is not None
    ):
        raise HTTPException(404, detail={"code": "profile_not_found"})
    profile_manager.load_all_if_stale()
    if slug not in profile_manager._by_slug:
        raise HTTPException(404, detail={"code": "profile_not_found"})
    return slug


@router.get("/profiles/{slug}/datasets")
async def get_profile_datasets(
    slug: str, auth: ChatAuthIdentity = Depends(require_admin_role)
) -> Dict[str, Any]:
    slug = await _global_agent_slug(slug)
    await manage.ensure_can_manage(auth, manage.RT_PROFILE, slug)
    rows = await service.list_agent_datasets(slug, _tenant())
    return {
        "profile_slug": slug,
        "datasets": [service.dataset_out(d) for d in rows],
        "dataset_ids": [d.id for d in rows],
    }


@router.put("/profiles/{slug}/datasets")
async def put_profile_datasets(
    slug: str,
    body: AgentDatasetsPut,
    auth: ChatAuthIdentity = Depends(require_admin_role),
) -> Dict[str, Any]:
    """Replace the datasets of a global agent; needs managing agent + datasets."""
    slug = await _global_agent_slug(slug)
    await manage.ensure_can_manage(auth, manage.RT_PROFILE, slug)
    current = {d.id for d in await service.list_agent_datasets(slug, _tenant())}
    wanted = list(dict.fromkeys(body.dataset_ids))
    changed = current.symmetric_difference(set(wanted))
    for ds_id in changed:
        try:
            await manage.ensure_can_manage(auth, manage.RT_DATASET, ds_id)
        except HTTPException as exc:
            raise exc
    try:
        rows = await service.set_agent_datasets(
            slug,
            wanted,
            tenant_id=_tenant(),
            created_by=auth.user_row_id or auth.identifier,
        )
    except DatasetError as exc:
        raise _http(exc) from exc
    await _audit(
        auth,
        "dataset.attach",
        None,
        profile_slug=slug,
        added=sorted(set(wanted) - current),
    )
    await _audit(
        auth,
        "dataset.detach",
        None,
        profile_slug=slug,
        removed=sorted(current - set(wanted)),
    )
    return {
        "profile_slug": slug,
        "datasets": [service.dataset_out(d) for d in rows],
        "dataset_ids": [d.id for d in rows],
    }


# --- tenant dataset settings ---------------------------------------------------------


@router.get("/dataset-settings")
async def get_dataset_settings(
    _auth: ChatAuthIdentity = Depends(require_admin_role),
) -> Dict[str, Any]:
    return (await get_settings(_tenant())).as_dict()


@router.put("/dataset-settings")
async def put_dataset_settings(
    body: DatasetSettingsPatch,
    auth: ChatAuthIdentity = Depends(require_admin_role),
) -> Dict[str, Any]:
    patch = body.model_dump(exclude_unset=True)
    try:
        limits = await update_settings(_tenant(), patch)
    except SettingsError as exc:
        raise _http(exc) from exc
    await record_admin_action(
        tenant_id=_tenant(),
        actor=_actor(auth),
        operation="dataset_settings.update",
        resource_type="dataset_settings",
        resource_id=_tenant(),
        payload={"fields": sorted(patch.keys())},
    )
    return limits.as_dict()
