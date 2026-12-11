"""Read-only chat API of agent knowledge documents (chat-ui files panel).

The documents an admin attached to a global agent (``src/agent_documents.py``)
are visible to every user who may use that agent: chat-ui lists them in the
right-hand files panel of a chat and lets the user open / download the
originals. Upload, retry and delete stay admin-only
(``/admin/profiles/{slug}/documents*``).

- ``GET /v1/agents/{slug}/documents``                     list (``ready`` text state)
- ``GET /v1/agents/{slug}/documents/{doc_id}/download``   original file

Access: the caller must be allowed to use the agent (``src.access`` decides,
same rule as starting a chat with it); a denied or unknown agent answers 404
so the list never reveals which agents exist. API keys act as their owner.
"""

from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse

from src import agent_documents as docs
from src.access.policy import ProfileAccessDenied, resolve_profile_for
from src.access.principal import load_principal
from src.api.auth_login import ChatAuthIdentity, require_chat_auth

router = APIRouter(prefix="/agents", tags=["v1-agent-documents"])


async def _usable_agent(slug: str, auth: ChatAuthIdentity) -> str:
    """``slug`` when it is a global agent the caller may use, else 404.

    ``resolve_profile_for`` may fall back to another profile (the default
    one) for a denied request: only an exact match counts here.
    """
    if not docs.is_global_agent(slug):
        raise HTTPException(404, detail={"code": "profile_not_found"})
    principal = await load_principal(auth.user_row_id)
    try:
        resolved = resolve_profile_for(principal, slug)
    except ProfileAccessDenied:
        resolved = None
    if resolved != slug:
        raise HTTPException(404, detail={"code": "profile_not_found"})
    return slug


@router.get("/{slug}/documents")
async def list_agent_documents(
    slug: str,
    auth: ChatAuthIdentity = Depends(require_chat_auth),
) -> Dict[str, Any]:
    """Documents of an agent the caller may use (name, size, extraction state)."""
    await _usable_agent(slug, auth)
    return {
        "documents": [docs.document_out(d) for d in await docs.list_documents(slug)]
    }


@router.get("/{slug}/documents/{doc_id}/download")
async def download_agent_document(
    slug: str,
    doc_id: int,
    auth: ChatAuthIdentity = Depends(require_chat_auth),
) -> FileResponse:
    """The original file, under its display name (read-only for users)."""
    await _usable_agent(slug, auth)
    doc = await docs.get_document(slug, doc_id)
    path = docs.document_path(slug, doc) if doc is not None else None
    if doc is None or path is None or not path.is_file():
        raise HTTPException(404, detail={"code": "agent_document_not_found"})
    return FileResponse(
        path,
        media_type=doc.mime or "application/octet-stream",
        filename=doc.original_name,
    )
