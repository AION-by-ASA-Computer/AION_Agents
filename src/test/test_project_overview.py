"""The project assistant chat (``src/projects/overview.py``).

Covers:
- ``POST /v1/projects/<slug>/overview-chat`` is idempotent, ``reset`` starts a
  new one, the chat is private and stays out of the chat lists;
- the tools read the caller's own chats and the shared ones, never another
  member's private chat, and follow un-sharing at once;
- the chat cannot be shared and nobody else can open it.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest

from src.data.engine import get_async_session_maker
from src.data.models import Conversation, Message
from src.projects import overview
from test_access_groups import ANNA, BRUNO
from test_project_chat_folders import _project_with_member
from test_projects_api import _app, _env, _headers


async def _chat_with_message(c, headers: dict, text: str) -> str:
    """Open a project chat and store one user message in it."""
    r = await c.post(
        "/v1/projects/alfa/conversations", json={"profile": "aion_std"}, headers=headers
    )
    assert r.status_code == 201, r.text
    cid = r.json()["id"]
    async with get_async_session_maker()() as session:
        row = await session.get(Conversation, cid)
        row.title, row.message_count = text[:40], 1
        session.add(
            Message(
                id=f"m-{cid}",
                conversation_id=cid,
                role="user",
                content=text,
                seq=1,
            )
        )
        await session.commit()
    return cid


async def _share(cid: str, visibility: str) -> None:
    async with get_async_session_maker()() as session:
        row = await session.get(Conversation, cid)
        row.visibility = visibility
        await session.commit()


async def _agent_tools(session_id: str) -> list:
    """The tools ``get_agent`` would build for a session (no MCP servers)."""
    from src.main import build_all_tools

    profile = SimpleNamespace(
        slug="aion_std",
        mcp_servers=[],
        native_tool_groups=[],
        subagents=["aion_std"],
        skills=[],
    )
    return await build_all_tools(session_id, profile, "anna")


@pytest.mark.anyio
async def test_overview_chat_scope_and_privacy(monkeypatch, tmp_path):
    """Anna's assistant sees Anna's chats plus what Bruno shared, nothing else."""
    await _env(monkeypatch, tmp_path)
    anna, bruno = _headers(ANNA, "anna"), _headers(BRUNO, "bruno")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=_app()), base_url="http://t"
    ) as c:
        await _project_with_member(c, anna)
        mine = await _chat_with_message(c, anna, "budget zebra di Anna")
        his = await _chat_with_message(c, bruno, "budget zebra segreto di Bruno")

        url = "/v1/projects/alfa/overview-chat"
        # Two requests at once (the page may do that) give one and the same chat.
        r, twin = await asyncio.gather(
            c.post(url, json={}, headers=anna), c.post(url, json={}, headers=anna)
        )
        assert r.status_code == 200, r.text
        assistant = r.json()["id"]
        assert twin.json()["id"] == assistant
        assert (await c.post(url, json={}, headers=anna)).json()["id"] == assistant
        # Not listed among the chats, not counted on the project card.
        chats = (await c.get("/v1/projects/alfa/conversations", headers=anna)).json()
        assert [x["id"] for x in chats] == [mine]
        cards = (await c.get("/v1/projects", headers=anna)).json()
        assert next(p for p in cards if p["slug"] == "alfa")["chats_count"] == 1

        found = await overview.search_chats(assistant, "zebra")
        assert {m["chat_id"] for m in found["matches"]} == {mine}
        assert (await overview.read_chat(assistant, his)) == {"error": "chat_not_found"}

        # Sharing makes it readable; un-sharing hides it again at once.
        await _share(his, "project")
        found = await overview.search_chats(assistant, "zebra")
        assert {m["chat_id"] for m in found["matches"]} == {mine, his}
        listed = await overview.list_chats(assistant)
        assert {x["chat_id"] for x in listed["chats"]} == {mine, his}
        assert "segreto" in json.dumps(await overview.read_chat(assistant, his))
        await _share(his, "private")
        assert (await overview.read_chat(assistant, his)) == {"error": "chat_not_found"}

        # The agent of the assistant chat gets the tools (and only that chat).
        names = {t.name for t in await _agent_tools(assistant)}
        assert {"project_chats_list", "project_chats_search"} <= names
        assert "delegate_to_agent" not in names
        assert "project_chats_search" not in {t.name for t in await _agent_tools(mine)}
        search = next(
            t for t in await _agent_tools(assistant) if t.name == "project_chats_search"
        )
        out = await asyncio.to_thread(search.invoke, query="zebra")
        assert out.startswith("<untrusted_chat_content>") and mine in out

        # The assistant is a fixed agent: nothing of the base agent but its slug.
        fixed = overview.assistant_profile(
            SimpleNamespace(slug="aion_std", cite_original_sources=True)
        )
        assert fixed.slug == "aion_std"
        assert not fixed.mcp_servers and not fixed.skills and not fixed.subagents
        assert fixed.generate_system_prompt(user_id="anna").startswith(
            "# Role: Project assistant"
        )

        # The tools only work from an overview chat.
        with pytest.raises(overview.OverviewScopeError):
            await overview.resolve_scope(mine)

        # Never shareable, never readable by others (even if the column says so).
        from src.access.conversations import get_conversation_access

        _, access = await get_conversation_access(assistant, "anna")
        assert access.is_owner and not access.can_share
        await _share(assistant, "project")
        _, access = await get_conversation_access(assistant, "bruno")
        assert not access.can_read
        with pytest.raises(overview.OverviewScopeError):
            await overview.resolve_scope(assistant)
        await _share(assistant, "private")

        from fastapi import HTTPException

        from src.api import chat_sharing

        with pytest.raises(HTTPException) as refused:
            await chat_sharing.update_conversation_visibility(
                assistant,
                chat_sharing.VisibilityBody(visibility="project"),
                user_id="anna",
            )
        assert refused.value.status_code == 409

        r = await c.post(url, json={"reset": True}, headers=anna)
        assert r.status_code == 200 and r.json()["id"] != assistant


@pytest.mark.anyio
async def test_overview_chat_stays_restricted(monkeypatch, tmp_path):
    """The assistant can only read, and neither a side thread nor a metadata
    rewrite turns it back into an ordinary (shareable, full-agent) chat."""
    from src.api import chat_ui
    from src.api.v1 import conversations as v1_conversations

    await _env(monkeypatch, tmp_path)
    anna = _headers(ANNA, "anna")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=_app()), base_url="http://t"
    ) as c:
        await _project_with_member(c, anna)
        assistant = (
            await c.post("/v1/projects/alfa/overview-chat", json={}, headers=anna)
        ).json()["id"]

    names = {t.name for t in await _agent_tools(assistant)}
    assert "project_chats_search" in names
    assert names <= overview.ASSISTANT_TOOL_NAMES

    async with get_async_session_maker()() as session:
        session.add(
            Message(
                id="m-answer",
                conversation_id=assistant,
                role="assistant",
                content="dato privato",
                seq=1,
            )
        )
        await session.commit()
    thread = await chat_ui.create_side_thread_chat_ui(
        assistant,
        chat_ui.SideThreadCreateBody(parent_message_id="m-answer", quote="dato"),
        user_id="anna",
    )
    assert await overview.is_overview_session(thread["id"])
    assert {
        t.name for t in await _agent_tools(thread["id"])
    } <= overview.ASSISTANT_TOOL_NAMES

    ctx = SimpleNamespace(user_id="anna", tenant_id="default")

    async def _access(_row, _ctx):
        return SimpleNamespace(can_read=True, is_owner=True, as_dict=dict)

    monkeypatch.setattr(v1_conversations, "_access_for", _access)
    await v1_conversations.patch_conversation(assistant, {"metadata": {}}, ctx)
    async with get_async_session_maker()() as session:
        row = await session.get(Conversation, assistant)
    assert overview.is_overview_metadata(row.metadata_json)


@pytest.mark.anyio
async def test_a2a_refuses_a_project_session_without_access(monkeypatch, tmp_path):
    """``/a2a/invoke`` on a project session checks the caller's access, like
    the other chat entry points (regression: the check used to be skipped)."""
    from fastapi import HTTPException

    from src.api import a2a_server

    async def _denied(*_args):
        return None, "no access"

    async def _allow(*_args, **_kwargs):
        return "aion_std"

    async def _no_claim(*_args):
        return None

    async def _agent(*_args, **_kwargs):
        raise AssertionError("the agent must not be built")

    monkeypatch.setattr(a2a_server, "project_for_turn", _denied)
    monkeypatch.setattr(a2a_server, "enforce_auth_profile_access", _allow)
    monkeypatch.setattr(a2a_server, "claim_conversation_for_write", _no_claim)
    monkeypatch.setattr(a2a_server, "effective_user_id", lambda _auth: "anna")
    monkeypatch.setattr(a2a_server, "get_agent", _agent)
    with pytest.raises(HTTPException) as refused:
        await a2a_server.invoke_agent(
            a2a_server.A2AMessage(
                method="agent.ask",
                params={"prompt": "x", "session_id": "a2a_0123456789"},
                id="1",
            ),
            x_aion_origin=None,
            auth=SimpleNamespace(via="token", user_row_id="anna"),
        )
    assert refused.value.status_code == 403
