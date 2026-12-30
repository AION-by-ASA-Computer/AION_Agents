from fastapi import APIRouter, Depends, HTTPException, Header, Request
from pydantic import BaseModel
from typing import Dict, Any, Optional
from ..a2a.agent_card import get_agent_card
from ..main import get_agent
from ..agent_pipeline import AgentPipeline
from ..identity import sanitize_user_id
from ..projects.workspace import project_for_turn
from ..session_workspace import normalize_session_id
from .auth.scopes import Scope
from .auth_login import ChatAuthIdentity, require_chat_scope
from .profile_access import enforce_auth_profile_access
from .ownership import claim_conversation_for_write, effective_user_id
import uuid

router = APIRouter(prefix="/a2a", tags=["agent-to-agent"])


class A2AMessage(BaseModel):
    jsonrpc: str = "2.0"
    method: str
    params: Dict[str, Any]
    id: Optional[str] = None


@router.get("/card/{profile_name}")
async def read_agent_card(profile_name: str, request: Request):
    base_url = str(request.base_url).rstrip("/")
    return get_agent_card(profile_name, base_url=base_url)


@router.post("/invoke")
async def invoke_agent(
    msg: A2AMessage,
    x_aion_origin: str = Header(None),
    auth: ChatAuthIdentity = Depends(require_chat_scope(Scope.CHAT)),
):
    """
    JSON-RPC entry point per chiamate Agent-to-Agent.
    Permette a un agente esterno di inviare un prompt e ricevere una risposta.

    Con password auth attiva richiede token/API key; il chiamante puo' usare
    solo le proprie sessioni (``session_id`` di altri utenti -> 404).
    """
    if msg.method != "agent.ask":
        raise HTTPException(
            status_code=400, detail="Method not supported. Use 'agent.ask'"
        )

    profile_name = msg.params.get("profile", "AION Core")
    prompt = msg.params.get("prompt")
    session_id = msg.params.get("session_id", f"a2a_{uuid.uuid4().hex[:8]}")

    if not prompt:
        raise HTTPException(status_code=400, detail="Missing 'prompt' in params")
    try:
        session_id = normalize_session_id(session_id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e

    profile_name = await enforce_auth_profile_access(auth, profile_name)

    if auth.via == "anonymous":
        user_id = sanitize_user_id(f"a2a_{x_aion_origin or 'external'}")
    else:
        user_id = effective_user_id(auth)
    await claim_conversation_for_write(session_id, user_id)
    # Same per-turn check as the other entry points: a session that belongs to a
    # project (and so reads its files) needs the caller to still have access.
    # No ``except``: if the check cannot run, the call must fail.
    _, project_error = await project_for_turn(session_id, auth.user_row_id or user_id)
    if project_error:
        raise HTTPException(
            status_code=403,
            detail={"code": "project_access_denied", "message": project_error},
        )

    try:
        # 1. Get the agent instance
        agent_instance, p_name = await get_agent(
            profile_name,
            session_id=session_id,
            user_id=user_id,
        )

        # 2. Setup pipeline
        pipeline = AgentPipeline(
            agent_instance,
            session_id=session_id,
            profile_name=p_name,
            user_id=user_id,
        )

        # 3. Run (A2A è tipicamente sincrono/bloccante via JSON-RPC)
        result = await pipeline.run(prompt)

        return {
            "jsonrpc": "2.0",
            "id": msg.id,
            "result": {
                "text": result.get("text"),
                "session_id": session_id,
                "agent": p_name,
            },
        }
    except Exception as e:
        return {
            "jsonrpc": "2.0",
            "id": msg.id,
            "error": {"code": -32000, "message": str(e)},
        }
