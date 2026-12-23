"""The "Listen" button of chat messages: an assistant answer read aloud.

chat-ui asks how many pieces a message has and then fetches the sound of each,
so the first sentence starts while the rest is still to be made. The voice is
the one of Settings -> Audio (``src/tools/speech_synthesis.py``). A message is
named by id only, never by free text, and only its owner reaches it (chats are
private, also inside a project). Nothing is stored or logged.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List

from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy import select

from src.api.ownership import assert_conversation_access, chat_user_id
from src.data.engine import get_async_session_maker
from src.data.message_roles import (
    looks_like_internal_content,
    looks_like_raw_plan_content,
    normalize_message_role,
)
from src.data.models import Message
from src.runtime.redis_client import rate_limiter_check
from src.tools import speech_synthesis as tts

router = APIRouter(prefix="/speech", tags=["v1-speech"])

# The longest part of an answer that is read: about six minutes of speech.
MAX_CHARS = 6000
# Per user and minute: starting a message, and fetching its pieces (one long
# message is a few dozen pieces).
_START_LIMIT = 20
_PIECE_LIMIT = 120

_THINKING = re.compile(r"<(think|thinking)>.*?(</\1>|\Z)", re.DOTALL | re.IGNORECASE)
# A Markdown table row: read aloud it is a list of cells with no meaning.
_TABLE_ROW = re.compile(r"^\s*\|.*\|\s*$", re.MULTILINE)


def pieces_of(content: str) -> List[str]:
    """What is said of an answer: no reasoning, code blocks or tables."""
    text = _TABLE_ROW.sub("", _THINKING.sub("", content or ""))
    return tts.split_sentences(tts.limit_text(tts.clean_for_speech(text), MAX_CHARS))


async def _limit(kind: str, user: str, limit: int) -> None:
    allowed, *_ = await rate_limiter_check(f"speech:{kind}:{user}", limit, 60)
    if not allowed:
        raise HTTPException(429, detail={"code": "rate_limited"})


async def _pieces(message_id: str, user: str) -> List[str]:
    """Pieces of the caller's own assistant message; 404 for anything else."""
    missing = HTTPException(404, detail={"code": "message_not_found"})
    async with get_async_session_maker()() as session:
        message = (
            await session.execute(select(Message).where(Message.id == message_id))
        ).scalar_one_or_none()
    if message is None or normalize_message_role(message.role) != "assistant":
        raise missing
    try:
        await assert_conversation_access(message.conversation_id, user)
    except HTTPException:
        # One answer for "not there" and "not yours".
        raise missing
    content = message.content or ""
    if looks_like_internal_content(content) or looks_like_raw_plan_content(content):
        raise missing
    return pieces_of(content)


def _require_voice() -> None:
    if not tts.integrated_status().ready:
        raise HTTPException(503, detail={"code": "speech_unavailable"})


@router.get("")
async def speech_status(user: str = Depends(chat_user_id)) -> Dict[str, bool]:
    """Whether chat-ui shows the "Listen" button."""
    return {"available": tts.integrated_status().ready}


@router.post("/messages/{message_id}")
async def start_message(
    message_id: str, user: str = Depends(chat_user_id)
) -> Dict[str, int]:
    """How many sounds make up this answer (0 = nothing to say)."""
    _require_voice()
    await _limit("start", user, _START_LIMIT)
    return {"pieces": len(await _pieces(message_id, user))}


@router.get("/messages/{message_id}/{index}")
async def message_sound(
    message_id: str, index: int, user: str = Depends(chat_user_id)
) -> Any:
    """The sound of one piece; made now, or taken from the short-lived cache."""
    _require_voice()
    await _limit("piece", user, _PIECE_LIMIT)
    pieces = await _pieces(message_id, user)
    if not 0 <= index < len(pieces):
        raise HTTPException(404, detail={"code": "piece_not_found"})
    try:
        sound = await tts.synthesize(f"chat:{user}", pieces[index], (tts.WAV, tts.MP3))
    except tts.SpeechError as exc:
        if exc.code == "busy":
            raise HTTPException(503, detail={"code": "speech_busy"})
        raise HTTPException(502, detail={"code": "speech_failed"})
    return Response(
        sound.data,
        media_type=sound.mime,
        headers={"Cache-Control": "private, no-store"},
    )
