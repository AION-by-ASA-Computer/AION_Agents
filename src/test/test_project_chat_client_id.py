"""Project chats opened with a client-chosen id (``POST /v1/projects/<slug>/conversations`` with ``id``).

The project page composer picks the chat id up front so files attached before
the first message land in the project chat's session folder. Covers:
- the chat is created with exactly that id, bound to the project;
- calling again with the same id (upload first, then send) is idempotent for
  the owner of the chat;
- the same id cannot be claimed by another member or from another project
  (409 ``conversation_exists``);
- a non-UUID id is refused (422 ``invalid_conversation_id``), since the id
  becomes a folder name on disk.
"""

from __future__ import annotations

import uuid

import httpx
import pytest

from test_access_groups import ANNA, BRUNO, _group
from test_projects_api import _app, _env, _headers


@pytest.mark.anyio
async def test_client_chosen_chat_id(monkeypatch, tmp_path):
    """Create with an id, retry is a no-op, other callers / projects get 409."""
    await _env(monkeypatch, tmp_path)
    anna, bruno = _headers(ANNA, "anna"), _headers(BRUNO, "bruno")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=_app()), base_url="http://t"
    ) as c:
        await _group("profile-users", [ANNA, BRUNO], allow=["aion_std"], rt="profile")
        for name in ("Alfa", "Beta"):
            assert (
                await c.post("/v1/projects", json={"name": name}, headers=anna)
            ).status_code == 201
        r = await c.post(
            "/v1/projects/alfa/members", json={"user_id": BRUNO}, headers=anna
        )
        assert r.status_code == 201, r.text

        cid = str(uuid.uuid4())
        body = {"profile": "aion_std", "id": cid}
        r = await c.post("/v1/projects/alfa/conversations", json=body, headers=anna)
        assert r.status_code == 201, r.text
        assert r.json()["id"] == cid
        chats = (await c.get("/v1/projects/alfa/conversations", headers=anna)).json()
        assert [x["id"] for x in chats] == [cid]

        # Same caller, same project: idempotent (still one chat).
        r = await c.post("/v1/projects/alfa/conversations", json=body, headers=anna)
        assert r.status_code == 201 and r.json()["id"] == cid
        assert (
            len((await c.get("/v1/projects/alfa/conversations", headers=anna)).json())
            == 1
        )

        # Another member, or another project: the id is taken.
        r = await c.post("/v1/projects/alfa/conversations", json=body, headers=bruno)
        assert r.status_code == 409 and r.json()["detail"] == "conversation_exists"
        r = await c.post("/v1/projects/beta/conversations", json=body, headers=anna)
        assert r.status_code == 409 and r.json()["detail"] == "conversation_exists"

        r = await c.post(
            "/v1/projects/alfa/conversations",
            json={"profile": "aion_std", "id": "../../etc"},
            headers=anna,
        )
        assert r.status_code == 422 and r.json()["detail"] == "invalid_conversation_id"
