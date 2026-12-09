"""Chat folders inside project workspaces (``/v1/projects/<slug>/folders*``).

Covers:
- a member creates, lists, renames and deletes **their own** folders of a
  project; the same name may exist in another project and among the classic
  folders, but not twice in the same project (409 ``folder_name_taken``);
- filing a project chat in a project folder (``folder_id`` in the chat list,
  ``conversation_count`` on the folder) and taking it out again;
- scope isolation: a classic folder is invisible from the project (404), a
  project chat cannot go in a classic folder and a classic chat cannot go in
  a project folder (422 ``folder_project_mismatch``);
- folders are private: another member sees none of them;
- deleting the project deletes its folders;
- ``last_activity_at`` in the project list follows the caller's chats.
- the project list card fields: ``chats_count`` (own chats only),
  ``soul_excerpt`` (plain text) and ``members_preview`` (owner first).
"""

from __future__ import annotations

import httpx
import pytest

from test_access_groups import ANNA, BRUNO, _group
from test_projects_api import _app, _env, _headers


async def _project_with_member(c: httpx.AsyncClient, anna: dict) -> None:
    """Anna owns "Alfa" and "Beta"; Bruno is a member of "Alfa". Both may use
    the ``aion_std`` profile (needed to open a chat)."""
    await _group("profile-users", [ANNA, BRUNO], allow=["aion_std"], rt="profile")
    for name in ("Alfa", "Beta"):
        r = await c.post("/v1/projects", json={"name": name}, headers=anna)
        assert r.status_code == 201, r.text
    r = await c.post("/v1/projects/alfa/members", json={"user_id": BRUNO}, headers=anna)
    assert r.status_code == 201, r.text


@pytest.mark.anyio
async def test_project_folders_crud_and_filing(monkeypatch, tmp_path):
    """Folders of a project: create, file a chat, counts, rename, delete."""
    await _env(monkeypatch, tmp_path)
    anna, bruno = _headers(ANNA, "anna"), _headers(BRUNO, "bruno")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=_app()), base_url="http://t"
    ) as c:
        await _project_with_member(c, anna)

        r = await c.post(
            "/v1/projects/alfa/folders", json={"name": "Bozze"}, headers=anna
        )
        assert r.status_code == 201, r.text
        folder = r.json()
        # Same name: refused in the same project, allowed in another one.
        r = await c.post(
            "/v1/projects/alfa/folders", json={"name": "bozze"}, headers=anna
        )
        assert r.status_code == 409 and r.json()["detail"] == "folder_name_taken"
        r = await c.post(
            "/v1/projects/beta/folders", json={"name": "Bozze"}, headers=anna
        )
        assert r.status_code == 201, r.text

        # A chat of the project goes in the folder.
        r = await c.post(
            "/v1/projects/alfa/conversations",
            json={"profile": "aion_std"},
            headers=anna,
        )
        assert r.status_code == 201, r.text
        chat = r.json()
        r = await c.put(
            f"/v1/projects/alfa/conversations/{chat['id']}/folder",
            json={"folder_id": folder["id"]},
            headers=anna,
        )
        assert r.status_code == 200, r.text
        chats = (await c.get("/v1/projects/alfa/conversations", headers=anna)).json()
        assert [x["folder_id"] for x in chats] == [folder["id"]]
        listed = (await c.get("/v1/projects/alfa/folders", headers=anna)).json()
        assert [(f["name"], f["conversation_count"]) for f in listed] == [("Bozze", 1)]

        # The Beta folder is another scope: the Alfa chat cannot go there.
        beta_folder = (await c.get("/v1/projects/beta/folders", headers=anna)).json()[0]
        r = await c.put(
            f"/v1/projects/alfa/conversations/{chat['id']}/folder",
            json={"folder_id": beta_folder["id"]},
            headers=anna,
        )
        assert r.status_code == 404

        # Folders are private: Bruno, a member of Alfa, sees none.
        assert (await c.get("/v1/projects/alfa/folders", headers=bruno)).json() == []

        # Rename, then delete: the chat stays in the project, without folder.
        r = await c.patch(
            f"/v1/projects/alfa/folders/{folder['id']}",
            json={"name": "Archivio"},
            headers=anna,
        )
        assert r.status_code == 200 and r.json()["name"] == "Archivio"
        r = await c.delete(f"/v1/projects/alfa/folders/{folder['id']}", headers=anna)
        assert r.status_code == 200 and r.json()["released_conversations"] == 1
        chats = (await c.get("/v1/projects/alfa/conversations", headers=anna)).json()
        assert [x["folder_id"] for x in chats] == [None]

        # The project list exposes the activity timestamp used by the sidebar.
        projects = (await c.get("/v1/projects", headers=anna)).json()
        assert all(p["last_activity_at"] for p in projects)


@pytest.mark.anyio
async def test_scopes_do_not_mix(monkeypatch, tmp_path):
    """Classic and project folders never take each other's chats."""
    await _env(monkeypatch, tmp_path)
    anna = _headers(ANNA, "anna")
    from fastapi import HTTPException

    from src.api import chat_folders
    from src.data.engine import get_async_session_maker
    from src.data.models import Conversation

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=_app()), base_url="http://t"
    ) as c:
        await _project_with_member(c, anna)
        r = await c.post(
            "/v1/projects/alfa/conversations",
            json={"profile": "aion_std"},
            headers=anna,
        )
        assert r.status_code == 201, r.text
        chat = r.json()
        project_folder = (
            await c.post(
                "/v1/projects/alfa/folders", json={"name": "Bozze"}, headers=anna
            )
        ).json()

    # The chat owner id used by the project API (effective_user_id).
    async with get_async_session_maker()() as session:
        owner = (await session.get(Conversation, chat["id"])).user_id
        classic = Conversation(
            id="classic-1", tenant_id="default", user_id=owner, profile_slug="x"
        )
        session.add(classic)
        await session.commit()

    # Same name as the project folder: allowed among classic folders.
    classic_folder = await chat_folders.create_folder(owner, "Bozze")
    assert [f["name"] for f in await chat_folders.list_folders(owner)] == ["Bozze"]

    # Project chat -> classic folder (via the classic route): 422.
    with pytest.raises(HTTPException) as exc:
        await chat_folders.move_conversation(owner, chat["id"], classic_folder["id"])
    assert (
        exc.value.status_code == 422 and exc.value.detail == "folder_project_mismatch"
    )

    # Classic chat -> project folder (classic scope cannot see it): 404.
    with pytest.raises(HTTPException) as exc:
        await chat_folders.move_conversation(owner, "classic-1", project_folder["id"])
    assert exc.value.status_code == 404


@pytest.mark.anyio
async def test_delete_project_removes_its_folders(monkeypatch, tmp_path):
    """Deleting a project also deletes the members' folders of that project."""
    await _env(monkeypatch, tmp_path)
    anna = _headers(ANNA, "anna")
    from sqlalchemy import select

    from src.data.engine import get_async_session_maker
    from src.data.models import ChatFolder

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=_app()), base_url="http://t"
    ) as c:
        await _project_with_member(c, anna)
        await c.post("/v1/projects/alfa/folders", json={"name": "Bozze"}, headers=anna)
        await c.post("/v1/projects/beta/folders", json={"name": "Bozze"}, headers=anna)
        assert (await c.delete("/v1/projects/alfa", headers=anna)).status_code == 200

    async with get_async_session_maker()() as session:
        left = (await session.execute(select(ChatFolder.project_id))).scalars().all()
    assert len(left) == 1  # only Beta's folder survives


@pytest.mark.anyio
async def test_project_list_card_fields(monkeypatch, tmp_path):
    """The project list carries what the /projects cards show: the caller's
    own chat count (chats are private), a plain-text SOUL.md excerpt and a
    members preview with the owner first."""
    await _env(monkeypatch, tmp_path)
    anna, bruno = _headers(ANNA, "anna"), _headers(BRUNO, "bruno")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=_app()), base_url="http://t"
    ) as c:
        await _project_with_member(c, anna)
        r = await c.put(
            "/v1/projects/alfa/soul",
            json={"content": "# Ruolo\n- Rispondi **sempre** in italiano"},
            headers=anna,
        )
        assert r.status_code == 200, r.text
        r = await c.post(
            "/v1/projects/alfa/conversations",
            json={"profile": "aion_std"},
            headers=anna,
        )
        assert r.status_code == 201, r.text

        by_slug = {
            p["slug"]: p for p in (await c.get("/v1/projects", headers=anna)).json()
        }
        alfa = by_slug["alfa"]
        assert alfa["chats_count"] == 1
        assert alfa["soul_excerpt"] == "Ruolo Rispondi sempre in italiano"
        assert [m["is_owner"] for m in alfa["members_preview"]] == [True, False]
        assert by_slug["beta"]["soul_excerpt"] is None

        # Bruno sees the project but not Anna's chat.
        alfa_b = {
            p["slug"]: p for p in (await c.get("/v1/projects", headers=bruno)).json()
        }["alfa"]
        assert alfa_b["chats_count"] == 0
