"""Chat sharing inside projects, public read-only links and realtime events.

Covers the security and behaviour added by the collaboration feature:

- private project chats stay invisible to other members (404);
- the owner sets ``visibility=project``: every project member can read it,
  list it in the shared section, and cannot perform owner-only actions;
- the project default visibility applies only to newly created chats;
- removing a member or making the chat private revokes access immediately;
- a public share link returns a sanitized transcript (internal messages
  hidden), can be revoked, and rejects forged tokens;
- the realtime hub replays events after a cursor, asks clients to resync when
  the gap is lost, and tracks presence;
- message authors are exposed to authenticated readers (never to public links).
"""

from __future__ import annotations

import json
import uuid

import httpx
import pytest
from fastapi import FastAPI

from test_access_groups import ANNA, BRUNO, _group, _setup


def _app() -> FastAPI:
    from src.api import chat_sharing, conversation_events, session_uploads
    from src.api import chat_ui, chat_folders
    from src.api.v1 import chat, conversations, projects

    app = FastAPI()
    app.include_router(chat_ui.router)
    app.include_router(chat_folders.router)
    app.include_router(chat_sharing.router)
    app.include_router(chat_sharing.public_router)
    app.include_router(session_uploads.router)
    app.include_router(conversation_events.router)
    app.include_router(conversations.router, prefix="/v1")
    app.include_router(projects.router, prefix="/v1")
    app.include_router(chat.router, prefix="/v1")
    return app


def _headers(row_id: str, ident: str, roles=()) -> dict:
    from src.api.auth_login import issue_chat_token

    token = issue_chat_token(
        user_row_id=row_id, user_identifier=ident, roles=list(roles)
    )
    return {"Authorization": f"Bearer {token}"}


async def _env(monkeypatch, tmp_path):
    await _setup(monkeypatch, tmp_path)
    monkeypatch.setenv("AION_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("AION_CHAT_PASSWORD_AUTH", "1")
    monkeypatch.setenv("AION_CHAT_AUTH_SECRET", "s" * 40)
    monkeypatch.setenv("AION_SHARE_LINK_SECRET", "share-secret-for-tests")
    monkeypatch.setenv("AION_UNIFIED_DB", "1")
    from src.session_workspace import clear_session_bindings

    clear_session_bindings()
    await _group("projects-users", [ANNA, BRUNO], allow=["projects"], rt="chat_feature")
    await _group("profile-users", [ANNA, BRUNO], allow=["aion_std"], rt="profile")


async def _add_message(
    conversation_id: str, role: str, content: str, user_id: str, mid: str
):
    from src.data.history_bridge import UnifiedHistoryBridge

    await UnifiedHistoryBridge().upsert_message_content(
        conversation_id,
        mid,
        role,
        content,
        profile_name="aion_std",
        user_id=user_id,
    )


@pytest.mark.anyio
async def test_project_visibility_members_and_shared_list(monkeypatch, tmp_path):
    """Private stays private; owner shares; all members see and can read it;
    only the owner can change metadata/visibility; removing a member revokes."""
    await _env(monkeypatch, tmp_path)
    anna, bruno = _headers(ANNA, "anna"), _headers(BRUNO, "bruno")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=_app()), base_url="http://t"
    ) as c:
        r = await c.post("/v1/projects", json={"name": "Alfa"}, headers=anna)
        assert r.status_code == 201, r.text
        r = await c.post(
            "/v1/projects/alfa/members", json={"user_id": BRUNO}, headers=anna
        )
        assert r.status_code == 201, r.text

        cid = str(uuid.uuid4())
        r = await c.post(
            "/v1/projects/alfa/conversations",
            json={"profile": "aion_std", "id": cid, "title": "Segreta"},
            headers=anna,
        )
        assert r.status_code == 201, r.text
        assert r.json()["visibility"] == "private"

        # Private: other member sees 404, shared list is empty.
        assert (
            await c.get(f"/chat-ui/conversations/{cid}", headers=bruno)
        ).status_code == 404
        assert (
            await c.get("/v1/projects/alfa/shared-conversations", headers=bruno)
        ).json() == []

        await _add_message(cid, "user", "ciao", "anna", "m-user-1")
        await _add_message(cid, "assistant", "risposta", "anna", "m-ass-1")
        await _add_message(cid, "internal", "piano interno", "anna", "m-int-1")

        # Member cannot change visibility / metadata.
        r = await c.patch(
            f"/chat-ui/conversations/{cid}/visibility",
            json={"visibility": "project"},
            headers=bruno,
        )
        assert r.status_code == 404

        # Owner shares.
        r = await c.patch(
            f"/chat-ui/conversations/{cid}/visibility",
            json={"visibility": "project"},
            headers=anna,
        )
        assert r.status_code == 200, r.text
        assert r.json()["visibility"] == "project"
        assert r.json()["revision"] >= 1

        # Member now reads details, messages with author info, shared list.
        r = await c.get(f"/chat-ui/conversations/{cid}", headers=bruno)
        assert r.status_code == 200, r.text
        detail = r.json()
        assert detail["is_owner"] is False
        assert detail["visibility"] == "project"
        assert detail["capabilities"]["can_read"] is True
        assert detail["capabilities"]["can_manage_chat"] is False
        assert detail["project"]["slug"] == "alfa"
        assert detail["project"]["can_manage"] is False
        # The chat header draws the project's stamp with it (null = by slug).
        assert detail["project"]["color"] is None
        assert (
            detail["owner"]["display_name"] == "anna"
            or detail["owner"]["user_id"] == "anna"
        )
        assert isinstance(detail["event_seq"], int)

        r = await c.get(f"/chat-ui/conversations/{cid}/messages", headers=bruno)
        assert r.status_code == 200, r.text
        msgs = r.json()["messages"]
        assert [m["content"] for m in msgs] == ["ciao", "risposta"]
        assert msgs[0]["author"]["user_id"] == "anna"

        shared = (
            await c.get("/v1/projects/alfa/shared-conversations", headers=bruno)
        ).json()
        assert [x["id"] for x in shared] == [cid]
        assert shared[0]["is_owner"] is False
        assert shared[0]["owner"]["display_name"]

        # Member cannot rename / delete / fork / change visibility.
        assert (
            await c.patch(
                f"/chat-ui/conversations/{cid}/metadata",
                json={"title": "Hack"},
                headers=bruno,
            )
        ).status_code == 403
        assert (
            await c.delete(f"/chat-ui/conversations/{cid}", headers=bruno)
        ).status_code == 403
        assert (
            await c.patch(
                f"/chat-ui/conversations/{cid}/visibility",
                json={"visibility": "private"},
                headers=bruno,
            )
        ).status_code == 403

        # Removing the member revokes access immediately.
        r = await c.delete("/v1/projects/alfa/members/row-bruno", headers=anna)
        assert r.status_code == 200, r.text
        assert (
            await c.get(f"/chat-ui/conversations/{cid}", headers=bruno)
        ).status_code == 404
        assert (
            await c.get(f"/chat-ui/conversations/{cid}/messages", headers=bruno)
        ).status_code == 404

        # Owner can still read/write their chat and hide it again.
        r = await c.patch(
            f"/chat-ui/conversations/{cid}/visibility",
            json={"visibility": "private"},
            headers=anna,
        )
        assert r.status_code == 200 and r.json()["visibility"] == "private"


@pytest.mark.anyio
async def test_project_default_visibility_applies_to_new_chats(monkeypatch, tmp_path):
    """The owner sets the project default; the next chat is created shared and
    an existing chat stays private; members cannot change the default."""
    await _env(monkeypatch, tmp_path)
    anna, bruno = _headers(ANNA, "anna"), _headers(BRUNO, "bruno")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=_app()), base_url="http://t"
    ) as c:
        assert (
            await c.post("/v1/projects", json={"name": "Beta"}, headers=anna)
        ).status_code == 201
        assert (
            await c.post(
                "/v1/projects/beta/members", json={"user_id": BRUNO}, headers=anna
            )
        ).status_code == 201
        before = str(uuid.uuid4())
        r = await c.post(
            "/v1/projects/beta/conversations",
            json={"profile": "aion_std", "id": before},
            headers=anna,
        )
        assert r.status_code == 201 and r.json()["visibility"] == "private"

        # Member cannot change project settings.
        assert (
            await c.patch(
                "/v1/projects/beta",
                json={"default_chat_visibility": "project"},
                headers=bruno,
            )
        ).status_code == 403
        r = await c.patch(
            "/v1/projects/beta",
            json={"default_chat_visibility": "project"},
            headers=anna,
        )
        assert r.status_code == 200, r.text
        assert r.json()["default_chat_visibility"] == "project"

        after = str(uuid.uuid4())
        r = await c.post(
            "/v1/projects/beta/conversations",
            json={"profile": "aion_std", "id": after},
            headers=anna,
        )
        assert r.status_code == 201, r.text
        assert r.json()["visibility"] == "project"
        # Existing chat untouched.
        assert (
            await c.get(f"/chat-ui/conversations/{before}", headers=bruno)
        ).status_code == 404
        assert (
            await c.get(f"/chat-ui/conversations/{after}", headers=bruno)
        ).status_code == 200

        # Invalid value -> 422.
        assert (
            await c.patch(
                "/v1/projects/beta",
                json={"default_chat_visibility": "everyone"},
                headers=anna,
            )
        ).status_code == 422


@pytest.mark.anyio
async def test_public_share_link_sanitized_and_revocable(monkeypatch, tmp_path):
    """Public link: owner-only create, sanitized read-only snapshot, forged
    token refused, revoke effective immediately, member cannot create it."""
    await _env(monkeypatch, tmp_path)
    anna, bruno = _headers(ANNA, "anna"), _headers(BRUNO, "bruno")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=_app()), base_url="http://t"
    ) as c:
        await c.post("/v1/projects", json={"name": "Gamma"}, headers=anna)
        await c.post(
            "/v1/projects/gamma/members", json={"user_id": BRUNO}, headers=anna
        )
        cid = str(uuid.uuid4())
        await c.post(
            "/v1/projects/gamma/conversations",
            json={"profile": "aion_std", "id": cid, "title": "Report"},
            headers=anna,
        )
        await _add_message(cid, "user", "domanda visibile", "anna", "m1")
        await _add_message(cid, "assistant", "risposta visibile", "anna", "m2")
        await _add_message(cid, "internal", "segreto interno", "anna", "m3")
        await c.patch(
            f"/chat-ui/conversations/{cid}/visibility",
            json={"visibility": "project"},
            headers=anna,
        )

        # Member cannot manage links.
        assert (
            await c.get(f"/chat-ui/conversations/{cid}/share-link", headers=bruno)
        ).status_code == 403
        assert (
            await c.post(f"/chat-ui/conversations/{cid}/share-link", headers=bruno)
        ).status_code == 403

        r = await c.get(f"/chat-ui/conversations/{cid}/share-link", headers=anna)
        assert r.status_code == 200 and r.json() == {"active": False}

        r = await c.post(
            f"/chat-ui/conversations/{cid}/share-link",
            json={"expires_in_days": 7},
            headers=anna,
        )
        assert r.status_code == 201, r.text
        created = r.json()
        assert (
            created["active"]
            and created["token"]
            and created["path"].startswith("/share/")
        )
        assert created["expires_at"]
        token = created["token"]

        # Owner can re-read the same link (recomputed from stored id, not stored token).
        again = (
            await c.get(f"/chat-ui/conversations/{cid}/share-link", headers=anna)
        ).json()
        assert again["token"] == token and again["active"]

        # Public read-only snapshot: visible roles only, no author/internal metadata.
        r = await c.get(f"/v1/public/shares/{token}")
        assert r.status_code == 200, r.text
        snap = r.json()
        assert snap["conversation"]["title"] == "Report"
        assert [m["content"] for m in snap["messages"]] == [
            "domanda visibile",
            "risposta visibile",
        ]
        assert all("author" not in m and "metadata" not in m for m in snap["messages"])
        assert r.headers.get("x-robots-tag") == "noindex"
        assert "no-store" in r.headers.get("cache-control", "")

        # Forged signature / unknown id -> 404 without revealing details.
        bad = token[:-4] + "xxxx"
        assert (await c.get(f"/v1/public/shares/{bad}")).status_code == 404
        assert (
            await c.get("/v1/public/shares/nonexistent.deadbeef")
        ).status_code == 404

        # Rotation invalidates the previous token.
        r = await c.post(
            f"/chat-ui/conversations/{cid}/share-link",
            json={},
            headers=anna,
        )
        assert r.status_code == 201
        token2 = r.json()["token"]
        assert token2 != token
        assert (await c.get(f"/v1/public/shares/{token}")).status_code == 404
        assert (await c.get(f"/v1/public/shares/{token2}")).status_code == 200

        # Revoke: immediate 404.
        r = await c.delete(f"/chat-ui/conversations/{cid}/share-link", headers=anna)
        assert r.status_code == 200 and r.json()["revoked"] >= 1
        assert (await c.get(f"/v1/public/shares/{token2}")).status_code == 404
        assert (
            await c.get(f"/chat-ui/conversations/{cid}/share-link", headers=anna)
        ).json() == {"active": False}


@pytest.mark.anyio
async def test_realtime_hub_replay_resync_and_presence(monkeypatch, tmp_path):
    """Hub keeps a ring for reconnect, asks resync when the gap is unknown,
    exposes active turn snapshots and cleans presence on disconnect."""
    from src.runtime.conversation_events import ConversationEventHub

    hub = ConversationEventHub()
    sub, replay, resync = hub.subscribe("conv1")
    assert replay == [] and resync is False
    hub.publish_sync("conv1", "turn_started", {"turn_id": "t1"}, actor="anna")
    hub.publish_sync(
        "conv1", "chunk", {"chunk": {"type": "token", "content": "hi"}}, actor="anna"
    )
    hub.set_active_turn(
        "conv1", {"turn_id": "t1", "assistant_message_id": "a1"}, chunks=[]
    )
    sub2, replay2, resync2 = hub.subscribe("conv1", after=0)
    assert resync2 is False and len(replay2) == 2
    assert [e["type"] for e in replay2] == ["turn_started", "chunk"]
    assert hub.get_active_turn("conv1")["turn_id"] == "t1"
    hub.clear_active_turn("conv1")
    assert hub.get_active_turn("conv1") is None

    # A cursor from a previous run (after > current seq) asks for resync.
    _sub3, _rep3, resync3 = hub.subscribe("conv1", after=999)
    assert resync3 is True

    # Old cursor lost from the ring.
    hub2 = ConversationEventHub()
    from src.runtime import conversation_events as ce

    old_size = ce.RING_SIZE
    ce.RING_SIZE = 2
    try:
        hub2 = ConversationEventHub()
        # ring is created with maxlen at first push; still uses RING_SIZE at creation
        for i in range(4):
            hub2.publish_sync("c2", "message_updated", {"i": i})
        _s, _r, resync_old = hub2.subscribe("c2", after=0)
        assert resync_old is True
        _s2, replay_old, resync_recent = hub2.subscribe("c2", after=2)
        assert resync_recent is False and len(replay_old) == 2
    finally:
        ce.RING_SIZE = old_size

    # Presence is ephemeral and lists one entry per connection.
    p1 = hub.join_presence("conv1", "conn1", user_id="anna", display_name="Anna")
    p2 = hub.join_presence("conv1", "conn2", user_id="bruno", display_name="Bruno")
    assert len(p1) == 1 and len(p2) == 2
    left = hub.leave_presence("conv1", "conn1")
    assert [p["user_id"] for p in left] == ["bruno"]
    # Project-wide presence rooms can be attached to the same subscriber queue.
    room_sub, _r, _rs = hub.subscribe("chat-a")
    hub.listen_room(room_sub, "project:1")
    hub.publish_room_event(
        "project:1", "project_presence", {"participants": [{"user_id": "anna"}]}
    )
    queued = room_sub.queue.get_nowait()
    assert (
        queued["type"] == "project_presence"
        and queued["participants"][0]["user_id"] == "anna"
    )
    hub.unlisten_room(room_sub, "project:1")
    hub.unsubscribe(room_sub)
    hub.clear_conversation("conv1")
    assert hub.current_seq("conv1") == 0
    assert hub.presence_list("conv1") == []


@pytest.mark.anyio
async def test_shared_chat_turn_concurrency_and_broadcast(monkeypatch, tmp_path):
    """One turn at a time in a shared chat: a collaborator's POST gets 409
    `turn_in_progress` while the owner's turn is running (never cancels it),
    and the turn chunks are published to the conversation event hub."""
    import asyncio
    from src.runtime.conversation_events import conversation_events

    await _env(monkeypatch, tmp_path)
    anna, bruno = _headers(ANNA, "anna"), _headers(BRUNO, "bruno")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=_app()), base_url="http://t"
    ) as c:
        await c.post("/v1/projects", json={"name": "Delta"}, headers=anna)
        await c.post(
            "/v1/projects/delta/members", json={"user_id": BRUNO}, headers=anna
        )
        cid = str(uuid.uuid4())
        await c.post(
            "/v1/projects/delta/conversations",
            json={"profile": "aion_std", "id": cid},
            headers=anna,
        )
        await c.patch(
            f"/chat-ui/conversations/{cid}/visibility",
            json={"visibility": "project"},
            headers=anna,
        )

        import src.api.v1.chat as chat_api

        async def fake_pipeline(
            *, conversation_id, body, uid, resolved_agent_mode, att, turn_att=None
        ):
            run = chat_api._background_runs.get(conversation_id)
            try:
                chunk = {"type": "token", "content": "ciao collaborativo"}
                ev = {"event": "message", "data": json.dumps(chunk)}
                run.history.append(ev)
                for q in list(run.queues):
                    await q.put(ev)
                conversation_events.publish_sync(
                    conversation_id,
                    "chunk",
                    {
                        "turn_id": run.turn_id,
                        "user_message_id": run.user_message_id,
                        "assistant_message_id": run.assistant_message_id,
                        "chunk": chunk,
                    },
                    actor=uid,
                )
                await asyncio.sleep(0.45)
            finally:
                run.is_done = True
                for q in list(run.queues):
                    await q.put(None)
                chat_api._background_runs.pop(conversation_id, None)
                conversation_events.clear_active_turn(conversation_id)

        monkeypatch.setattr(chat_api, "_run_pipeline_in_background", fake_pipeline)

        sub, _replay, _resync = conversation_events.subscribe(cid)
        first_task = asyncio.create_task(
            c.post(
                "/v1/chat/stream",
                json={
                    "conversation_id": cid,
                    "message": "domanda",
                    "profile": "aion_std",
                },
                headers=anna,
                timeout=10.0,
            )
        )
        # Wait until the run is registered.
        for _ in range(50):
            if cid in chat_api._background_runs:
                break
            await asyncio.sleep(0.02)
        assert cid in chat_api._background_runs

        r = await c.post(
            "/v1/chat/stream",
            json={"conversation_id": cid, "message": "ciao", "profile": "aion_std"},
            headers=bruno,
            timeout=5.0,
        )
        assert r.status_code == 409, r.text
        assert r.json()["detail"]["code"] == "turn_in_progress"
        assert r.json()["detail"]["started_by"]

        # The collaborator's failed attempt must not have cancelled the owner's turn.
        first = await first_task
        assert first.status_code == 200, first.text
        assert "ciao collaborativo" in first.text

        # The hub received turn_started and the chunk (delivered to subscribers).
        events = []
        while not sub.queue.empty():
            ev = sub.queue.get_nowait()
            if ev is not None:
                events.append(ev)
        types = [e["type"] for e in events]
        assert "turn_started" in types and "chunk" in types
        chunk_ev = next(e for e in events if e["type"] == "chunk")
        assert chunk_ev["chunk"]["content"] == "ciao collaborativo"
        assert chunk_ev["actor"] == "anna"
        conversation_events.unsubscribe(sub)


def test_public_event_filter_drops_tools_names_and_reasoning():
    """Public SSE never forwards tool/reasoning chunks, named presence or
    internal event payloads; only safe text chunks and reloads."""
    from src.api.chat_sharing import _public_event

    assert (
        _public_event(
            {
                "type": "chunk",
                "chunk": {"type": "tool_event", "event": {"name": "gmail"}},
            }
        )
        is None
    )
    assert (
        _public_event({"type": "chunk", "chunk": {"type": "reasoning", "content": "x"}})
        is None
    )
    token_ev = _public_event(
        {"type": "chunk", "chunk": {"type": "token", "content": "ciao"}}
    )
    assert token_ev and token_ev["chunk"]["content"] == "ciao"
    presence = _public_event(
        {
            "type": "presence",
            "participants": [{"user_id": "anna", "display_name": "Anna"}],
            "anonymous_viewers": 2,
        }
    )
    assert presence == {"type": "presence", "anonymous_viewers": 2}
    reload_ev = _public_event(
        {"type": "conversation_updated", "visibility": "project", "actor": "anna"}
    )
    assert reload_ev["type"] == "reload" and "actor" not in reload_ev


@pytest.mark.anyio
async def test_classic_chat_cannot_be_shared_to_project(monkeypatch, tmp_path):
    """Visibility=project only applies to project chats (409); a classic chat
    still supports a public link of its owner."""
    await _env(monkeypatch, tmp_path)
    anna = _headers(ANNA, "anna")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=_app()), base_url="http://t"
    ) as c:
        r = await c.post(
            "/chat-ui/conversations",
            json={"profile": "aion_std", "title": "Classica"},
            headers=anna,
        )
        assert r.status_code == 200, r.text
        cid = r.json()["id"]
        r = await c.patch(
            f"/chat-ui/conversations/{cid}/visibility",
            json={"visibility": "project"},
            headers=anna,
        )
        assert r.status_code == 409
        assert r.json()["detail"]["code"] == "not_a_project_chat"
        r = await c.post(
            f"/chat-ui/conversations/{cid}/share-link", json={}, headers=anna
        )
        assert r.status_code == 201, r.text
        token = r.json()["token"]
        assert (await c.get(f"/v1/public/shares/{token}")).status_code == 200


@pytest.mark.anyio
async def test_new_chat_is_usable_before_and_after_first_message(monkeypatch, tmp_path):
    """Contract chat-ui relies on to open a new chat.

    ``/c/{uuid}`` exists before the first message creates the row: the details
    endpoint must say ``is_new`` (while the events stream answers 404), and the
    client must not read that 404 as revoked access. Once created, the owner can
    read the chat and another user gets 404 on both endpoints.
    """
    await _env(monkeypatch, tmp_path)
    anna, bruno = _headers(ANNA, "anna"), _headers(BRUNO, "bruno")
    cid = str(uuid.uuid4())
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=_app()), base_url="http://t"
    ) as c:
        r = await c.get(f"/chat-ui/conversations/{cid}", headers=anna)
        assert r.status_code == 200, r.text
        assert r.json()["is_new"] is True
        assert r.json()["capabilities"]["can_send_turn"] is True
        r = await c.get(f"/v1/conversations/{cid}/events", headers=anna)
        assert r.status_code == 404

        await _add_message(cid, "user", "ciao", "anna", "m-new-1")

        r = await c.get(f"/chat-ui/conversations/{cid}", headers=anna)
        assert r.status_code == 200, r.text
        assert not r.json().get("is_new")
        # The stream of a readable chat never ends under ASGITransport, so
        # assert the access check the events endpoint runs instead.
        from src.access.conversations import get_conversation_access

        row, access = await get_conversation_access(cid, "anna")
        assert row is not None and access.can_read

        r = await c.get(f"/chat-ui/conversations/{cid}", headers=bruno)
        assert r.status_code == 404
        r = await c.get(f"/v1/conversations/{cid}/events", headers=bruno)
        assert r.status_code == 404
