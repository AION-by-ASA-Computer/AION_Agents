"""Node endpoints of "talk to the agent" (``/v1/devices/talk``).

Authentication is the node ticket, as for media upload: a chat login or an API
key is never accepted here. A ticket lives ten minutes; a node opens a new
session when it gets ``401 invalid_ticket`` and can go on reading its turn,
which belongs to the node, not to the ticket. Logic in ``src/devices/talk.py``;
see ``docs/devices/talk.md``.
"""

from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from src.api.device_common import device_errors
from src.api.v1.devices import _limit, require_node
from src.data.models import Device
from src.devices import talk
from src.devices.errors import DeviceError

router = APIRouter(prefix="/devices/talk", tags=["v1-devices"])

# Per node. Reading is polled about once a second.
START_LIMIT = (10, 60)
READ_LIMIT = (180, 60)
STOP_LIMIT = (30, 60)


class TalkBody(BaseModel):
    agent: str = Field(..., min_length=1, max_length=128)
    # A recording AION transcribes, or the text the phone recognised itself
    # (only for a microphone set to use its own engine).
    mediaId: Optional[str] = Field(None, min_length=1, max_length=64)
    text: Optional[str] = Field(None, min_length=1, max_length=4000)
    conversationId: Optional[str] = Field(None, max_length=64)


@router.get("")
@device_errors
async def talk_overview(node: Device = Depends(require_node)) -> Dict[str, Any]:
    """Whether this node can talk, and to which agents."""
    await _limit(f"devtalkread:{node.id}", READ_LIMIT)
    return await talk.overview(node)


@router.post("", status_code=202)
@device_errors
async def start_talk(
    body: TalkBody, node: Device = Depends(require_node)
) -> Dict[str, Any]:
    """Start a turn from a recording this node uploaded, or from its text."""
    await _limit(f"devtalk:{node.id}", START_LIMIT)
    if (body.mediaId is None) == (body.text is None):
        raise DeviceError("invalid_request", 422, "Send mediaId or text")
    turn = await talk.start(
        node,
        agent=body.agent,
        media_id=body.mediaId,
        text=body.text,
        conversation_id=body.conversationId,
    )
    return {"turnId": turn.id, "conversationId": turn.conversation_id}


@router.get("/{turn_id}")
@device_errors
async def read_talk(
    turn_id: str, node: Device = Depends(require_node)
) -> Dict[str, Any]:
    """State of a turn started by this node."""
    await _limit(f"devtalkread:{node.id}", READ_LIMIT)
    return talk.get(node, turn_id).view()


@router.post("/{turn_id}/stop")
@device_errors
async def stop_talk(
    turn_id: str, node: Device = Depends(require_node)
) -> Dict[str, Any]:
    await _limit(f"devtalkstop:{node.id}", STOP_LIMIT)
    return (await talk.stop(node, turn_id)).view()
