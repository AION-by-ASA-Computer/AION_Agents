"""Project workspaces API and chat runtime, phase 2 (``PLAN_projects_phases.md``).

Covers, over HTTP with real chat tokens (``/v1/projects*``):
- the ``projects`` chat feature gate (403 without it);
- create (caller = owner, slug from the name), list, detail; a project the
  caller cannot enter is 404;
- owner-only actions (rename, SOUL.md, invite, remove, delete) refused to
  members with ``403 project_owner_only``;
- invitations: unknown users, service accounts and users without the
  ``projects`` permission are refused; members can leave, the owner cannot;
- SOUL.md length limit (``422 project_soul_too_long``);
- chats of the project: created with ``project_id`` in the project folder,
  listed only for their owner;
- per-turn access (``project_for_turn``): revoked membership blocks the next
  turn; the project prompt carries SOUL.md and its hash changes with it.
"""

from __future__ import annotations

import httpx
import pytest
from fastapi import APIRouter, FastAPI

from test_access_groups import ADMIN, ANNA, BRUNO, _group, _setup


def _app() -> FastAPI:
    """Mini app with the projects router under /v1 (as in src/api/v1)."""
    from src.api.v1 import projects

    v1 = APIRouter(prefix="/v1")
    v1.include_router(projects.router)
    app = FastAPI()
    app.include_router(v1)
    return app


def _headers(row_id: str, ident: str, roles=()) -> dict:
    from src.api.auth_login import issue_chat_token

    token = issue_chat_token(
        user_row_id=row_id, user_identifier=ident, roles=list(roles)
    )
    return {"Authorization": f"Bearer {token}"}


async def _env(monkeypatch, tmp_path, *, feature_for=(ANNA, BRUNO)):
    """Isolated DB + data dir, chat auth on, ``projects`` feature for users."""
    await _setup(monkeypatch, tmp_path)
    monkeypatch.setenv("AION_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("AION_CHAT_PASSWORD_AUTH", "1")
    monkeypatch.setenv("AION_CHAT_AUTH_SECRET", "s" * 40)
    from src.session_workspace import clear_session_bindings

    clear_session_bindings()
    if feature_for:
        await _group(
            "projects-users", list(feature_for), allow=["projects"], rt="chat_feature"
        )


@pytest.mark.anyio
async def test_feature_gate(monkeypatch, tmp_path):
    """Without the ``projects`` chat feature every route answers 403."""
    await _env(monkeypatch, tmp_path, feature_for=())
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=_app()), base_url="http://t"
    ) as c:
        r = await c.get("/v1/projects", headers=_headers(ANNA, "anna"))
        assert r.status_code == 403
        assert r.json()["detail"]["code"] == "feature_not_allowed"


@pytest.mark.anyio
async def test_owner_and_member_flow(monkeypatch, tmp_path):
    """Create, invite, member view, owner-only actions, leave, delete."""
    await _env(monkeypatch, tmp_path)
    anna, bruno = _headers(ANNA, "anna"), _headers(BRUNO, "bruno")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=_app()), base_url="http://t"
    ) as c:
        r = await c.post("/v1/projects", json={"name": "Analisi Vendite"}, headers=anna)
        assert r.status_code == 201, r.text
        p = r.json()
        assert (
            p["slug"] == "analisi-vendite" and p["role"] == "owner" and p["can_manage"]
        )

        # Not a member yet: the project does not exist for Bruno.
        assert (
            await c.get("/v1/projects/analisi-vendite", headers=bruno)
        ).status_code == 404

        # The owner sees who can be invited and invites Bruno.
        inv = (
            await c.get("/v1/projects/analisi-vendite/invitable-users", headers=anna)
        ).json()
        # Super-admins hold every feature, so "boss" is invitable too.
        assert [u["identifier"] for u in inv] == ["boss", "bruno"]
        r = await c.post(
            "/v1/projects/analisi-vendite/members",
            json={"user_id": BRUNO},
            headers=anna,
        )
        assert r.status_code == 201, r.text

        detail = (await c.get("/v1/projects/analisi-vendite", headers=bruno)).json()
        assert detail["role"] == "member" and detail["can_manage"] is False
        assert [
            x["slug"] for x in (await c.get("/v1/projects", headers=bruno)).json()
        ] == ["analisi-vendite"]

        # Members cannot change the project.
        for method, path, body in (
            ("PATCH", "/v1/projects/analisi-vendite", {"name": "X"}),
            ("PUT", "/v1/projects/analisi-vendite/soul", {"content": "x"}),
            ("POST", "/v1/projects/analisi-vendite/members", {"user_id": ADMIN}),
            ("DELETE", "/v1/projects/analisi-vendite", None),
        ):
            r = await c.request(method, path, json=body, headers=bruno)
            assert r.status_code == 403, (method, path, r.text)
            assert r.json()["detail"]["code"] == "project_owner_only"

        # SOUL.md: owner writes, member reads.
        r = await c.put(
            "/v1/projects/analisi-vendite/soul",
            json={"content": "Rispondi in italiano."},
            headers=anna,
        )
        assert r.status_code == 200
        soul = (await c.get("/v1/projects/analisi-vendite/soul", headers=bruno)).json()
        assert soul["content"] == "Rispondi in italiano." and soul["max_chars"] == 12000

        # The owner cannot leave; a member can.
        r = await c.delete(f"/v1/projects/analisi-vendite/members/{ANNA}", headers=anna)
        assert (
            r.status_code == 400 and r.json()["detail"]["code"] == "cannot_remove_owner"
        )
        assert (
            await c.delete(
                f"/v1/projects/analisi-vendite/members/{BRUNO}", headers=bruno
            )
        ).status_code == 200
        assert (
            await c.get("/v1/projects/analisi-vendite", headers=bruno)
        ).status_code == 404

        assert (
            await c.delete("/v1/projects/analisi-vendite", headers=anna)
        ).status_code == 200
        assert (await c.get("/v1/projects", headers=anna)).json() == []


@pytest.mark.anyio
async def test_invitation_rules(monkeypatch, tmp_path):
    """Unknown users, service accounts and users without the ``projects``
    permission cannot be invited; SOUL.md has a length limit."""
    await _env(monkeypatch, tmp_path, feature_for=(ANNA,))
    from test_projects_service import _add_user

    await _add_user("row-svc", "svc-bot", account_type="service")
    anna = _headers(ANNA, "anna")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=_app()), base_url="http://t"
    ) as c:
        await c.post("/v1/projects", json={"name": "Team"}, headers=anna)
        for uid, status, code in (
            ("row-nobody", 404, "user_not_found"),
            ("row-svc", 400, "user_without_projects_permission"),
            (BRUNO, 400, "user_without_projects_permission"),
        ):
            r = await c.post(
                "/v1/projects/team/members", json={"user_id": uid}, headers=anna
            )
            assert r.status_code == status and r.json()["detail"]["code"] == code, uid
        # Only users allowed to use projects are offered (here: the super-admin).
        inv = (await c.get("/v1/projects/team/invitable-users", headers=anna)).json()
        assert [u["identifier"] for u in inv] == ["boss"]
        r = await c.put(
            "/v1/projects/team/soul", json={"content": "x" * 12001}, headers=anna
        )
        assert r.status_code == 422 and r.json()["detail"]["limit"] == 12000


@pytest.mark.anyio
async def test_project_chats_live_in_the_project(monkeypatch, tmp_path):
    """A chat opened from the project is bound to it (folder, listing) and
    only its owner sees it."""
    await _env(monkeypatch, tmp_path)
    await _group("profile-users", [ANNA, BRUNO], allow=["aion_std"], rt="profile")
    from src.session_workspace import session_root

    anna, bruno = _headers(ANNA, "anna"), _headers(BRUNO, "bruno")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=_app()), base_url="http://t"
    ) as c:
        await c.post("/v1/projects", json={"name": "Alpha"}, headers=anna)
        await c.post(
            "/v1/projects/alpha/members", json={"user_id": BRUNO}, headers=anna
        )
        r = await c.post(
            "/v1/projects/alpha/conversations",
            json={"profile": "aion_std"},
            headers=anna,
        )
        assert r.status_code == 201, r.text
        cid = r.json()["id"]
        root = session_root(cid)
        assert root.parent.parent.name == "alpha" and root.is_dir()
        mine = (await c.get("/v1/projects/alpha/conversations", headers=anna)).json()
        assert [x["id"] for x in mine] == [cid]
        assert (
            await c.get("/v1/projects/alpha/conversations", headers=bruno)
        ).json() == []


@pytest.mark.anyio
async def test_turn_access_and_project_prompt(monkeypatch, tmp_path):
    """Every turn re-checks access; the project prompt follows SOUL.md."""
    await _env(monkeypatch, tmp_path)
    from test_project_folders import _conversation

    from src.projects import service
    from src.projects.workspace import (
        build_project_prompt,
        project_for_turn,
        write_soul,
    )

    p = await service.create_project(name="Alpha", owner_user_id=ANNA)
    await service.add_member(p.id, BRUNO)
    await _conversation("chat-bruno-0001", project_id=p.id)

    project, err = await project_for_turn("chat-bruno-0001", BRUNO)
    assert project.slug == "alpha" and err is None
    await service.remove_member(p.id, BRUNO)
    _, err = await project_for_turn("chat-bruno-0001", BRUNO)
    assert err and "no longer have access" in err
    assert await project_for_turn("chat-unknown-0001", BRUNO) == (None, None)

    section, sig1 = build_project_prompt("Alpha", "alpha")
    assert (
        "Project workspace: Alpha" in section
        and "<project_instructions>" not in section
    )
    await write_soul(p, "Usa sempre tabelle.")
    section, sig2 = build_project_prompt("Alpha", "alpha")
    assert "Usa sempre tabelle." in section and sig1 != sig2
