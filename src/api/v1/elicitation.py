"""Answer endpoint for MCP approval cards (form elicitation).

chat-ui calls ``POST /v1/conversations/{conversation_id}/elicitations/{elicitation_id}``
when the user clicks a choice on the approval card that a remote MCP server
(e.g. Google Gmail) requested. The waiting tool call is resumed by
``src/runtime/elicitation_wait_registry.py``. See
``docs/mcp/native-http-elicitation.md``.
"""

from __future__ import annotations

from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from src.api.auth.scopes import Scope
from src.api.ownership import assert_conversation_access, chat_user_id_scope
from src.identity import sanitize_user_id
from src.runtime.elicitation_wait_registry import resolve_elicitation

router = APIRouter(tags=["v1-mcp-elicitation"])

# Registry error code -> HTTP status shown to chat-ui.
_ERROR_STATUS = {
    "invalid_action": 400,
    "invalid_choice": 400,
    "not_found": 404,
    "expired": 410,
    "already_answered": 409,
    "storage_unavailable": 503,
}


class ElicitationAnswerBody(BaseModel):
    """User's answer. ``choice`` is required with ``accept`` and must be one of the offered values."""

    action: Literal["accept", "decline", "cancel"] = "accept"
    choice: Optional[str] = Field(default=None, max_length=128)


@router.post("/conversations/{conversation_id}/elicitations/{elicitation_id}")
async def answer_elicitation(
    conversation_id: str,
    elicitation_id: str,
    body: ElicitationAnswerBody,
    uid: str = Depends(chat_user_id_scope(Scope.CHAT)),
):
    """Resolve a pending approval of the caller's own conversation.

    Same auth as ``/v1/chat/stop``: chat scope plus ownership of the
    conversation; the registry also checks the request belongs to this user.
    """
    await assert_conversation_access(conversation_id, uid)
    if body.action == "accept" and not body.choice:
        raise HTTPException(400, detail="choice required")
    res = await resolve_elicitation(
        elicitation_id.strip(),
        session_id=conversation_id.strip(),
        user_id=sanitize_user_id(uid),
        action=body.action,
        value=body.choice,
    )
    if not res.get("ok"):
        code = str(res.get("error") or "not_found")
        raise HTTPException(_ERROR_STATUS.get(code, 400), detail=code)
    return {"ok": True}
