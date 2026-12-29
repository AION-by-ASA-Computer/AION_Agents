"""Read-only chat API of agent datasets (chat-ui files panel, plan §15.2).

A global agent (profile) can be linked to library datasets by an admin. Every
user allowed to use that agent can list the datasets and their files and
download the originals when ``datasets.users_can_download`` is true (default).
Uploads and management stay in the admin API.

Routes (all return 404 for unknown/denied agents, same rule as chat):
- ``GET /v1/agents/{slug}/datasets`` -> linked datasets
- ``GET /v1/agents/{slug}/datasets/{dataset_id}/documents`` -> document list
- ``GET /v1/agents/{slug}/datasets/{dataset_id}/documents/{doc_id}/download``
- ``GET /v1/agents/{slug}/documents?q=`` -> documents of all linked datasets
- ``GET /v1/agents/{slug}/documents/{doc_id}/download`` (direct shortcut)
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse

from src.access.policy import ProfileAccessDenied, resolve_profile_for
from src.access.principal import load_principal
from src.api.auth_login import ChatAuthIdentity, require_chat_auth
from src.datasets import access as ds_access
from src.datasets import service as ds_service
from src.datasets import storage as ds_storage

router = APIRouter(prefix="/agents", tags=["v1-agent-datasets"])


async def _usable_agent(slug: str, auth: ChatAuthIdentity) -> str:
    """Existing global agent the caller may use, else 404 (no enumeration)."""
    from src.agent_profile import profile_manager

    if not slug or profile_manager.private_profile_owner(slug) is not None:
        raise HTTPException(404, detail={"code": "profile_not_found"})
    profile_manager.load_all_if_stale()
    if slug not in profile_manager._by_slug:
        raise HTTPException(404, detail={"code": "profile_not_found"})
    principal = await load_principal(auth.user_row_id)
    try:
        resolved = resolve_profile_for(principal, slug)
    except ProfileAccessDenied:
        resolved = None
    if resolved != slug:
        raise HTTPException(404, detail={"code": "profile_not_found"})
    return slug


async def _linked_dataset(slug: str, dataset_id: str):
    ds = await ds_service.get_dataset(dataset_id)
    if ds is None or ds.kind != "library":
        raise HTTPException(404, detail={"code": "dataset_not_found"})
    linked = await ds_access.linked_agent_datasets(slug)
    if all(d.id != ds.id for d in linked):
        raise HTTPException(404, detail={"code": "dataset_not_found"})
    return ds


async def _linked_document(slug: str, doc_id: str):
    """``(Dataset, DatasetDocument)`` for a linked dataset, else 404."""
    for ds in await ds_access.linked_agent_datasets(slug):
        doc = await ds_service.get_document(ds.id, doc_id)
        if doc is not None:
            return ds, doc
    raise HTTPException(404, detail={"code": "document_not_found"})


def _dataset_summary(ds, count: int) -> Dict[str, Any]:
    return {
        "id": ds.id,
        "name": ds.name,
        "description": ds.description,
        "documents_count": count,
        "users_can_download": bool(ds.users_can_download),
        "show_original_documents": bool(ds.show_original_documents),
        "language": ds.language,
    }


@router.get("/{slug}/datasets")
async def list_agent_datasets(
    slug: str, auth: ChatAuthIdentity = Depends(require_chat_auth)
) -> Dict[str, Any]:
    slug = await _usable_agent(slug, auth)
    datasets = await ds_access.linked_agent_datasets(slug)
    counts = await ds_access.dataset_file_counts([d.id for d in datasets])
    return {"datasets": [_dataset_summary(d, counts.get(d.id, 0)) for d in datasets]}


@router.get("/{slug}/datasets/{dataset_id}/documents")
async def list_agent_dataset_documents(
    slug: str,
    dataset_id: str,
    folder: Optional[str] = Query(default=None),
    q: Optional[str] = Query(default=None),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=200, ge=1, le=500),
    auth: ChatAuthIdentity = Depends(require_chat_auth),
) -> Dict[str, Any]:
    slug = await _usable_agent(slug, auth)
    ds = await _linked_dataset(slug, dataset_id)
    docs, total = await ds_service.list_documents(
        ds.id, folder=folder, q=q, offset=offset, limit=limit
    )
    # Failed/stored_only files are still listed (downloadable by name); the
    # search returns only searchable pages.
    return {
        "dataset_id": ds.id,
        "documents": [ds_service.document_out(d) for d in docs],
        "total": total,
        "users_can_download": bool(ds.users_can_download),
        "show_original_documents": bool(ds.show_original_documents),
    }


@router.get("/{slug}/documents/{doc_id}")
async def get_agent_document(
    slug: str,
    doc_id: str,
    auth: ChatAuthIdentity = Depends(require_chat_auth),
) -> Dict[str, Any]:
    """Metadata of one linked document (chat viewer resolution by id)."""
    slug = await _usable_agent(slug, auth)
    ds, doc = await _linked_document(slug, doc_id)
    out = ds_service.document_out(doc)
    out["dataset_name"] = ds.name
    out["users_can_download"] = bool(ds.users_can_download)
    out["show_original_documents"] = bool(ds.show_original_documents)
    return out


@router.get("/{slug}/documents/{doc_id}/pages")
async def list_agent_document_pages(
    slug: str,
    doc_id: str,
    auth: ChatAuthIdentity = Depends(require_chat_auth),
) -> Dict[str, Any]:
    """Extracted page metadata of a linked document (members can read)."""
    slug = await _usable_agent(slug, auth)
    _ds, doc = await _linked_document(slug, doc_id)
    pages = await ds_service.document_pages(doc.id, version=doc.version)
    return {
        "pages": [ds_service.page_out(p) for p in pages],
        "version": doc.version,
    }


@router.get("/{slug}/documents/{doc_id}/pages/{page_no}")
async def get_agent_document_page(
    slug: str,
    doc_id: str,
    page_no: int,
    auth: ChatAuthIdentity = Depends(require_chat_auth),
) -> Dict[str, Any]:
    """Extracted text of one page of a linked document."""
    from src.datasets.errors import DatasetError

    slug = await _usable_agent(slug, auth)
    ds, _doc = await _linked_document(slug, doc_id)
    try:
        return await ds_service.read_page_text(ds.id, doc_id, page_no)
    except DatasetError as exc:
        raise HTTPException(exc.status, detail=exc.detail()) from exc


@router.get("/{slug}/documents/{doc_id}/preview.pdf")
async def preview_agent_document_pdf(
    slug: str,
    doc_id: str,
    auth: ChatAuthIdentity = Depends(require_chat_auth),
):
    """Inline PDF preview of a linked document (requires users_can_download)."""
    slug = await _usable_agent(slug, auth)
    ds, doc = await _linked_document(slug, doc_id)
    if not ds.show_original_documents:
        raise HTTPException(403, detail={"code": "original_documents_disabled"})
    if not ds.users_can_download:
        raise HTTPException(403, detail={"code": "document_download_disabled"})
    path = ds_storage.preview_pdf_path(
        ds.id,
        doc.id,
        doc.original_name,
        doc.stored_name,
        doc.mime,
        doc.version,
    )
    if path is None:
        raise HTTPException(404, detail={"code": "preview_unavailable"})
    return FileResponse(
        path,
        media_type="application/pdf",
        headers={
            "Content-Disposition": 'inline; filename="document.pdf"',
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, max-age=60",
        },
    )


async def _serve_download(ds, doc_id: str):
    if not ds.users_can_download:
        raise HTTPException(403, detail={"code": "document_download_disabled"})
    doc = await ds_service.get_document(ds.id, doc_id)
    if doc is None:
        raise HTTPException(404, detail={"code": "document_not_found"})
    path = ds_storage.original_path(ds.id, doc.id, doc.stored_name)
    if not path.is_file():
        raise HTTPException(404, detail={"code": "document_not_found"})
    return FileResponse(
        path,
        media_type=doc.mime or "application/octet-stream",
        filename=doc.original_name,
        headers={"X-Content-Type-Options": "nosniff"},
    )


@router.get("/{slug}/datasets/{dataset_id}/documents/{doc_id}/download")
async def download_agent_dataset_document(
    slug: str,
    dataset_id: str,
    doc_id: str,
    auth: ChatAuthIdentity = Depends(require_chat_auth),
):
    slug = await _usable_agent(slug, auth)
    ds = await _linked_dataset(slug, dataset_id)
    return await _serve_download(ds, doc_id)


@router.get("/{slug}/documents")
async def list_agent_documents_flat(
    slug: str,
    q: Optional[str] = Query(default=None),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=200, ge=1, le=500),
    auth: ChatAuthIdentity = Depends(require_chat_auth),
) -> Dict[str, Any]:
    """Flat document list across all linked datasets (name search for chat-ui)."""
    slug = await _usable_agent(slug, auth)
    datasets = await ds_access.linked_agent_datasets(slug)
    items: List[Dict[str, Any]] = []
    for ds in datasets:
        docs = await ds_service.list_all_documents(ds.id, q=q)
        for d in docs:
            out = ds_service.document_out(d)
            out["dataset_name"] = ds.name
            out["users_can_download"] = bool(ds.users_can_download)
            out["show_original_documents"] = bool(ds.show_original_documents)
            items.append(out)
    items.sort(
        key=lambda d: (
            d.get("dataset_name") or "",
            (d.get("original_name") or "").lower(),
        )
    )
    total = len(items)
    page = items[max(0, offset) : max(0, offset) + limit]
    return {"documents": page, "total": total}


@router.get("/{slug}/documents/{doc_id}/download")
async def download_agent_document_flat(
    slug: str,
    doc_id: str,
    auth: ChatAuthIdentity = Depends(require_chat_auth),
):
    """Download a document of any linked dataset by its id."""
    slug = await _usable_agent(slug, auth)
    datasets = await ds_access.linked_agent_datasets(slug)
    for ds in datasets:
        doc = await ds_service.get_document(ds.id, doc_id)
        if doc is not None:
            return await _serve_download(ds, doc.id)
    raise HTTPException(404, detail={"code": "document_not_found"})
