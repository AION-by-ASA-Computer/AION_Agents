"""Admin API of agent knowledge documents (admin-ui → Agents → Documents tab).

An admin attaches company documents to a global agent; every chat that uses
the agent reads them (read-only, prefix ``agent/``). Routes:

- ``GET    /admin/profiles/{slug}/documents``                list + usage + limits
- ``POST   /admin/profiles/{slug}/documents``                upload one file
- ``GET    /admin/profiles/{slug}/documents/{id}/download``  original file
- ``POST   /admin/profiles/{slug}/documents/{id}/retry``     extract again
- ``DELETE /admin/profiles/{slug}/documents/{id}``           delete

They fall under ``/admin/profiles(/.*)?`` in ``src/access/admin_areas.py``
(permission ``profiles``). Like the profile editor, a delegated admin reads
the documents of any agent but changes only the agents they may manage
(``src/access/manage.py``); super-admins change all. Logic, limits (the
project ones) and extraction live in ``src/agent_documents.py``.
"""

from __future__ import annotations

import os
from typing import Any, Dict, List

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from fastapi.responses import FileResponse

from src import agent_documents as docs
from src.access import manage
from src.api.auth_login import ChatAuthIdentity, require_admin_role

router = APIRouter(tags=["admin-agent-documents"])


def _tenant() -> str:
    return (os.getenv("AION_DEFAULT_TENANT_ID") or "default").strip() or "default"


def _doc_error(exc: docs.DocumentError) -> HTTPException:
    return HTTPException(exc.status, detail={"code": exc.code, **exc.details})


def _agent(slug: str) -> str:
    """404 unless ``slug`` is an existing global agent (personal agents have
    no documents)."""
    if not docs.is_global_agent(slug):
        raise HTTPException(404, detail={"code": "profile_not_found"})
    return slug


async def _manageable(slug: str, auth: ChatAuthIdentity) -> str:
    """Existing agent the caller may change (403 ``resource_not_manageable``)."""
    _agent(slug)
    await manage.ensure_can_manage(auth, manage.RT_PROFILE, slug)
    return slug


async def _document(slug: str, doc_id: int):
    doc = await docs.get_document(slug, doc_id)
    if doc is None:
        raise HTTPException(404, detail={"code": "agent_document_not_found"})
    return doc


@router.get("/profiles/{slug}/documents")
async def list_agent_documents(
    slug: str,
    _auth: ChatAuthIdentity = Depends(require_admin_role),
) -> Dict[str, Any]:
    """Documents of an agent with their extraction state, usage and the
    upload limits (shown next to the upload area)."""
    from src.projects.settings import get_settings

    _agent(slug)
    limits = await get_settings(_tenant())
    count, used = await docs.usage(slug)
    return {
        "documents": [docs.document_out(d) for d in await docs.list_documents(slug)],
        "usage": {"documents": count, "bytes": used},
        "limits": {
            "max_document_mb": limits.max_document_mb,
            "max_documents": limits.max_documents,
            "max_storage_mb": limits.max_storage_mb,
            "max_pages": limits.max_pages,
            "allowed_types": list(limits.allowed_types),
        },
    }


@router.post("/profiles/{slug}/documents", status_code=201)
async def upload_agent_document(
    slug: str,
    file: UploadFile = File(...),
    auth: ChatAuthIdentity = Depends(require_admin_role),
) -> Dict[str, Any]:
    """Upload one document. The text is extracted in the background: the
    answer has ``status: processing`` and admin-ui polls the list."""
    from src.projects.settings import get_settings

    await _manageable(slug, auth)
    name = (file.filename or "").strip()
    limits = await get_settings(_tenant())
    # Cheap checks before reading (type, count, space); the size is known
    # only while reading, which stops one chunk past the limit.
    try:
        await docs.check_upload_allowed(slug, name, 0)
    except docs.DocumentError as exc:
        raise _doc_error(exc) from exc
    max_bytes = limits.max_document_mb * 1024 * 1024
    chunks: List[bytes] = []
    size = 0
    while True:
        chunk = await file.read(1024 * 1024)
        if not chunk:
            break
        size += len(chunk)
        if size > max_bytes:
            raise HTTPException(
                413,
                detail={
                    "code": "agent_document_too_large",
                    "limit": limits.max_document_mb,
                },
            )
        chunks.append(chunk)
    if size == 0:
        raise HTTPException(422, detail={"code": "agent_document_empty"})
    try:
        doc = await docs.add_document(
            slug,
            original_name=name,
            data=b"".join(chunks),
            mime=file.content_type,
            uploaded_by=auth.user_row_id,
        )
    except docs.DocumentError as exc:
        raise _doc_error(exc) from exc
    return docs.document_out(doc)


@router.get("/profiles/{slug}/documents/{doc_id}/download")
async def download_agent_document(
    slug: str,
    doc_id: int,
    _auth: ChatAuthIdentity = Depends(require_admin_role),
) -> FileResponse:
    """The original file, under its display name."""
    _agent(slug)
    doc = await _document(slug, doc_id)
    path = docs.document_path(slug, doc)
    if not path.is_file():
        raise HTTPException(404, detail={"code": "agent_document_not_found"})
    return FileResponse(
        path,
        media_type=doc.mime or "application/octet-stream",
        filename=doc.original_name,
    )


@router.post("/profiles/{slug}/documents/{doc_id}/retry")
async def retry_agent_document(
    slug: str,
    doc_id: int,
    auth: ChatAuthIdentity = Depends(require_admin_role),
) -> Dict[str, Any]:
    """Extract the text again, e.g. after OCR was configured."""
    await _manageable(slug, auth)
    doc = await _document(slug, doc_id)
    if doc.status == docs.STATUS_PROCESSING:
        raise HTTPException(409, detail={"code": "agent_document_processing"})
    try:
        return docs.document_out(await docs.retry_document(slug, doc))
    except docs.DocumentError as exc:
        raise _doc_error(exc) from exc


@router.delete("/profiles/{slug}/documents/{doc_id}")
async def delete_agent_document(
    slug: str,
    doc_id: int,
    auth: ChatAuthIdentity = Depends(require_admin_role),
) -> Dict[str, Any]:
    """Delete a document and its extracted text; gone from the prompt of
    every chat of the agent from their next turn."""
    await _manageable(slug, auth)
    await docs.delete_document(slug, await _document(slug, doc_id))
    return {"ok": True}
