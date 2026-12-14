"""Projects as shared workspaces, phase 0 (``PLAN_projects_phases.md``).

Covers:
- ``src/projects/service.py``: slug generation (immutable, unique), creation
  with the owner as member, invitations limited to existing / active / human
  users, members limit from ``project_settings``, the owner that cannot be
  removed, ownership transfer, deletion (Mnemos project notes included);
- the access rule: super-admin, or chat feature ``projects`` *and* member;
  a group deny wins over an allow;
- the legacy SQL QueryMemory project API now backed by ``project_members``;
- decision D9: the personal memory is unchanged; the project memory is
  added / deleted by hand only by the project owner, and in a project chat
  ``memory_forget`` exists only for the owner (classic chats keep it); it
  only touches notes of the current user / active project;
- Mnemos never writes into the legacy shared ``project:default`` scope;
- the Alembic data step that converts legacy members to ``users.id``.

Reuses the isolated-DB helpers of ``test_access_groups.py``.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest
from fastapi import HTTPException

from src.access.principal import load_principal
from test_access_groups import ADMIN, ANNA, BRUNO, _group, _setup


async def _add_user(user_id: str, ident: str, **extra) -> None:
    """Extra user row (service account, disabled user…)."""
    from src.data.engine import get_async_session_maker
    from src.data.models import User

    async with get_async_session_maker()() as session:
        session.add(User(id=user_id, tenant_id="default", identifier=ident, **extra))
        await session.commit()


async def _feature_group(members, *, allow=True):
    """Group allowing (or denying) the ``projects`` chat feature."""
    key = "allow" if allow else "deny"
    return await _group(
        f"proj-{key}-{'-'.join(members)}".lower(),
        members,
        rt="chat_feature",
        **{key: ["projects"]},
    )


# --- service: projects and members ---------------------------------------------


def test_slugify_is_ascii_and_bounded():
    """Slugs are ascii ``[a-z0-9-]``, at most 64 chars, never empty."""
    from src.projects.service import slugify

    assert slugify("Analisi Vendite Q3 – Nord") == "analisi-vendite-q3-nord"
    assert slugify("Città & Perù") == "citta-peru"
    assert slugify("!!!") == "project"
    assert len(slugify("x" * 200)) == 64


@pytest.mark.anyio
async def test_create_project_unique_slug_and_owner(monkeypatch, tmp_path):
    """Same name twice -> second slug suffixed; the owner is a member with
    role owner; renaming never changes the slug."""
    await _setup(monkeypatch, tmp_path)
    from src.projects import service

    p1 = await service.create_project(name="Vendite", owner_user_id=ANNA)
    p2 = await service.create_project(name="Vendite", owner_user_id=BRUNO)
    assert (p1.slug, p2.slug) == ("vendite", "vendite-2")
    assert p1.owner_user_id == ANNA and p1.name == "Vendite"
    assert await service.member_role(p1.id, ANNA) == "owner"
    renamed = await service.update_project(p1.id, name="Vendite 2027")
    assert renamed.slug == "vendite" and renamed.name == "Vendite 2027"


@pytest.mark.anyio
async def test_invite_only_existing_active_human_users(monkeypatch, tmp_path):
    """Unknown users, service accounts and disabled users cannot join;
    a user cannot be added twice."""
    await _setup(monkeypatch, tmp_path)
    from datetime import datetime, timezone

    from src.projects import service

    await _add_user("row-svc", "svc-bot", account_type="service")
    await _add_user("row-off", "gone", disabled_at=datetime.now(timezone.utc))
    p = await service.create_project(name="Team", owner_user_id=ANNA)
    for uid, code in (
        ("row-nobody", "user_not_found"),
        ("row-svc", "user_not_invitable"),
        ("row-off", "user_not_invitable"),
    ):
        with pytest.raises(service.ProjectError) as exc:
            await service.add_member(p.id, uid)
        assert exc.value.code == code, uid
    await service.add_member(p.id, BRUNO, added_by=ANNA)
    with pytest.raises(service.ProjectError) as exc:
        await service.add_member(p.id, BRUNO)
    assert exc.value.code == "already_member"
    members = await service.list_members(p.id)
    assert [(m["identifier"], m["role"]) for m in members] == [
        ("anna", "owner"),
        ("bruno", "member"),
    ]


@pytest.mark.anyio
async def test_members_limit_owner_removal_and_transfer(monkeypatch, tmp_path):
    """The members limit comes from ``project_settings``; the owner cannot be
    removed until the ownership is transferred."""
    await _setup(monkeypatch, tmp_path)
    from src.projects import service
    from src.projects.settings import clear_settings_cache, update_settings

    clear_settings_cache()
    await update_settings("default", {"max_members": 2})
    p = await service.create_project(name="Small", owner_user_id=ANNA)
    await service.add_member(p.id, BRUNO)
    with pytest.raises(service.ProjectError) as exc:
        await service.add_member(p.id, ADMIN)
    assert exc.value.code == "project_members_limit"
    assert exc.value.details["limit"] == 2

    with pytest.raises(service.ProjectError) as exc:
        await service.remove_member(p.id, ANNA)
    assert exc.value.code == "cannot_remove_owner"
    await service.transfer_ownership(p.id, BRUNO)
    assert (await service.get_project(p.id)).owner_user_id == BRUNO
    # The previous owner keeps managing the project as admin.
    assert await service.member_role(p.id, ANNA) == "admin"
    assert await service.remove_member(p.id, ANNA) is True
    clear_settings_cache()


@pytest.mark.anyio
async def test_admin_role_invite_change_and_permissions(monkeypatch, tmp_path):
    """Project admins: invited with ``role="admin"`` or promoted later; they
    manage the project and its memory like the owner, but cannot delete or
    transfer it (``can_own``). ``owner`` is never assignable and the owner's
    role cannot be changed; members are listed owner, admins, members."""
    await _setup(monkeypatch, tmp_path)
    from src.projects import service

    p = await service.create_project(name="Co", owner_user_id=ANNA)
    with pytest.raises(service.ProjectError) as exc:
        await service.add_member(p.id, BRUNO, role="owner")
    assert exc.value.code == "invalid_role"
    await service.add_member(p.id, BRUNO, role="admin")
    await service.add_member(p.id, ADMIN)
    assert [(m["user_id"], m["role"]) for m in await service.list_members(p.id)] == [
        (ANNA, "owner"),
        (BRUNO, "admin"),
        (ADMIN, "member"),
    ]

    await _feature_group([ANNA, BRUNO])
    anna, bruno = await load_principal(ANNA), await load_principal(BRUNO)
    assert await service.can_manage(bruno, p) and not await service.can_own(bruno, p)
    assert await service.can_own(anna, p)
    assert await service.can_edit_project_memory("bruno", p.slug)

    # Demote: no more management rights.
    await service.set_member_role(p.id, BRUNO, "member")
    assert not await service.can_manage(await load_principal(BRUNO), p)
    assert not await service.can_edit_project_memory("bruno", p.slug)

    for uid, role, code in (
        (ANNA, "member", "cannot_change_owner_role"),
        (BRUNO, "owner", "invalid_role"),
        ("row-nobody", "admin", "member_not_found"),
    ):
        with pytest.raises(service.ProjectError) as exc:
            await service.set_member_role(p.id, uid, role)
        assert exc.value.code == code, (uid, role)


@pytest.mark.anyio
async def test_access_rule_feature_and_membership(monkeypatch, tmp_path):
    """Super-admin always; others need the ``projects`` feature *and*
    membership; a deny from any group wins over an allow."""
    await _setup(monkeypatch, tmp_path)
    from src.projects import service

    p = await service.create_project(name="Secret", owner_user_id=ANNA)
    await service.add_member(p.id, BRUNO)
    # Members without the feature: no access, membership kept.
    assert not await service.can_access(await load_principal(ANNA), p)
    assert await service.can_access(await load_principal(ADMIN), p)
    assert await service.can_manage(await load_principal(ADMIN), p)

    await _feature_group([ANNA, BRUNO])
    anna, bruno = await load_principal(ANNA), await load_principal(BRUNO)
    assert await service.can_access(anna, p) and await service.can_manage(anna, p)
    assert await service.can_access(bruno, p) and not await service.can_manage(bruno, p)
    assert [x.slug for x in await service.projects_for(bruno)] == ["secret"]
    # The chat list of a super-admin holds only their own projects: the
    # tenant-wide list lives in the admin panel.
    assert await service.projects_for(await load_principal(ADMIN)) == []

    await _feature_group([BRUNO], allow=False)
    bruno = await load_principal(BRUNO)
    assert not await service.can_access(bruno, p)
    assert await service.projects_for(bruno) == []
    assert await service.member_role(p.id, BRUNO) == "member"


@pytest.mark.anyio
async def test_delete_project_removes_its_memory(monkeypatch, tmp_path):
    """Deleting a project removes its Mnemos notes (no FK on the slug), not
    the notes of other scopes."""
    await _setup(monkeypatch, tmp_path)
    from src.memory.mnemos import store as mstore
    from src.memory.mnemos.scope import project_scope, user_scope
    from src.projects import service

    p = await service.create_project(name="Gone", owner_user_id=ANNA)
    await mstore.insert_note(
        project_scope("default", p.slug), content="Deploy target is eu-1"
    )
    await mstore.insert_note(
        user_scope("default", "anna"), content="Prefers short answers"
    )
    assert await service.delete_project(p.id) is True
    assert await mstore.list_notes(project_scope("default", p.slug)) == []
    assert len(await mstore.list_notes(user_scope("default", "anna"))) == 1


@pytest.mark.anyio
async def test_admin_page_slug_from_name_and_invitable_users(monkeypatch, tmp_path):
    """Admin page: a project created without slug gets one derived from the
    name and its creator as owner; the member picker lists only active,
    human users that are not members yet."""
    await _setup(monkeypatch, tmp_path)
    from datetime import datetime, timezone

    from src.projects import service

    await _add_user("row-svc", "svc-bot", account_type="service")
    await _add_user("row-off", "gone", disabled_at=datetime.now(timezone.utc))
    out = await service.create_project(name="Analisi Vendite", owner_user_id=ADMIN)
    assert out.slug == "analisi-vendite"
    p = await service.get_project(slug="analisi-vendite")
    assert p.owner_user_id == ADMIN
    users = await service.invitable_users(p.id)
    assert [u["identifier"] for u in users] == ["anna", "bruno"]
    await service.add_member(p.id, ANNA)
    assert [u["identifier"] for u in await service.invitable_users(p.id)] == ["bruno"]


# --- D9: who writes and deletes notes -----------------------------------------------


@pytest.mark.anyio
async def test_only_the_owner_edits_project_memory_by_hand(monkeypatch, tmp_path):
    """Project notes: the owner (and super-admins) may add / delete them by
    hand, members may not (the HTTP side, ``403 project_memory_owner_only``,
    is covered by the project workspace memory API tests)."""
    await _setup(monkeypatch, tmp_path)
    from src.projects import service

    p = await service.create_project(name="Alpha", owner_user_id=ANNA)
    await service.add_member(p.id, BRUNO)
    assert await service.can_edit_project_memory("anna", "alpha")
    assert await service.can_edit_project_memory("boss", "alpha")  # super-admin
    assert not await service.can_edit_project_memory("bruno", "alpha")
    assert not await service.can_edit_project_memory("anna", "missing")


@pytest.mark.anyio
async def test_memory_forget_exposure_follows_the_chat(monkeypatch, tmp_path):
    """Classic chat: everybody keeps ``memory_forget`` (personal memory).
    Project chat: only the owner; the legacy ``default`` project counts as a
    classic chat. A refused flag means the tool is not built at all."""
    await _setup(monkeypatch, tmp_path)
    from src.main import _memory_forget_allowed
    from src.projects import service
    from src.runtime import mnemos_tools as mt

    p = await service.create_project(name="Alpha", owner_user_id=ANNA)
    await service.add_member(p.id, BRUNO)
    assert await _memory_forget_allowed("bruno", "default", None)
    assert await _memory_forget_allowed("bruno", "default", "default")
    assert not await _memory_forget_allowed("bruno", "default", "alpha")
    assert await _memory_forget_allowed("anna", "default", "alpha")

    mt.set_memory_forget_allowed("s-member", "bruno", False)
    with pytest.raises(ValueError):
        mt.build_memory_forget_tool("s-member", "bruno")
    mt.set_memory_forget_allowed("s-owner", "anna", True)
    assert mt.build_memory_forget_tool("s-owner", "anna").name == "memory_forget"
    mt.forget_session_flags("s-owner")
    assert not mt.memory_forget_allowed("s-owner", "anna")


@pytest.mark.anyio
async def test_memory_forget_stays_in_conversation_scopes(monkeypatch, tmp_path):
    """``memory_forget`` touches only the caller's personal notes and the
    active project's notes, the latter only for the project owner."""
    await _setup(monkeypatch, tmp_path)
    from src.memory.mnemos import store as mstore
    from src.memory.mnemos.scope import project_scope, user_scope
    from src.projects import service
    from src.runtime.mnemos_tools import _forget_in_scope

    p = await service.create_project(name="Alpha", owner_user_id=ANNA)
    await service.add_member(p.id, BRUNO)
    own = await mstore.insert_note(
        user_scope("default", "anna"), content="Likes tables"
    )
    other = await mstore.insert_note(
        user_scope("default", "bruno"), content="Private fact"
    )
    proj = await mstore.insert_note(
        project_scope("default", "alpha"), content="Uses Postgres"
    )
    proj2 = await mstore.insert_note(
        project_scope("default", "alpha"), content="Port 5432"
    )
    shared = await mstore.insert_note(
        project_scope("default", "default"), content="Legacy"
    )

    owner = dict(tenant="default", user_id="anna", project="alpha")
    assert (await _forget_in_scope(own.id, **owner))["ok"] is True
    assert (await _forget_in_scope(proj.id, **owner))["ok"] is True
    out = await _forget_in_scope(other.id, **owner)
    assert out == {"ok": False, "note_id": other.id, "error": "note_out_of_scope"}
    out = await _forget_in_scope(shared.id, **dict(owner, project="default"))
    assert out["error"] == "note_out_of_scope"
    member = dict(tenant="default", user_id="bruno", project="alpha")
    out = await _forget_in_scope(proj2.id, **member)
    assert out["error"] == "project_owner_only"
    # A member's own personal notes stay deletable (classic chat behaviour).
    assert (await _forget_in_scope(other.id, **dict(member, project=None)))["ok"]


def test_project_default_is_never_a_mnemos_scope():
    """Project notes without a project, or in the legacy shared ``default``
    project, stay personal; wake-up never reads ``project:default``."""
    from src.memory.mnemos.scope import (
        resolve_scope_for_write,
        resolve_scopes_for_wake,
        usable_project_slug,
    )

    assert usable_project_slug("default") is None
    assert usable_project_slug(" Alpha ") == "alpha"
    for project in (None, "", "default"):
        scope = resolve_scope_for_write(
            tenant_id="t",
            user_id="anna",
            scope_name="project",
            active_project_slug=project,
        )
        assert scope.scope_type == "user", project
    wake = resolve_scopes_for_wake(
        tenant_id="t", user_id="anna", active_project_slug="default"
    )
    assert [s.scope_type for s in wake] == ["user"]


# --- migration ----------------------------------------------------------------------


def _load_migration():
    path = (
        Path(__file__).resolve().parents[2]
        / "migrations"
        / "versions"
        / "q5n6t7l045_projects_workspace.py"
    )
    spec = importlib.util.spec_from_file_location("q5n6t7l045", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_migration_converts_legacy_members(tmp_path):
    """Legacy members (free-text identifiers) become ``users.id`` rows;
    identifiers matching no user are dropped; the owner is the creator."""
    import sqlalchemy as sa
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    engine = sa.create_engine(f"sqlite:///{tmp_path}/m.db")
    with engine.begin() as conn:
        for ddl in (
            "CREATE TABLE users (id VARCHAR(64) PRIMARY KEY, tenant_id VARCHAR(64), identifier VARCHAR(256))",
            "CREATE TABLE projects (id INTEGER PRIMARY KEY, tenant_id VARCHAR(64), slug VARCHAR(128),"
            " display_name VARCHAR(256), created_by VARCHAR(256), created_at DATETIME)",
            "CREATE TABLE sql_query_project_members (id INTEGER PRIMARY KEY, project_id INTEGER,"
            " user_identifier VARCHAR(256), role VARCHAR(16), invited_by VARCHAR(256))",
            "CREATE TABLE cached_sql_queries (id INTEGER PRIMARY KEY, project_id INTEGER)",
        ):
            conn.execute(sa.text(ddl))
        conn.execute(
            sa.text(
                "INSERT INTO users VALUES ('u-anna','default','Anna.Rossi'), ('u-bruno','default','bruno')"
            )
        )
        conn.execute(
            sa.text(
                "INSERT INTO projects VALUES (1,'default','alpha','Alpha','Anna.Rossi',NULL),"
                " (2,'default','beta','Beta','ghost',NULL)"
            )
        )
        conn.execute(
            sa.text(
                "INSERT INTO sql_query_project_members (project_id,user_identifier,role,invited_by) VALUES"
                " (1,'Anna.Rossi','owner','Anna.Rossi'), (1,'BRUNO','member','Anna.Rossi'),"
                " (1,'ghost','member','Anna.Rossi'), (2,'bruno','owner','ghost')"
            )
        )
        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx):
            mig = _load_migration()
            mig.upgrade()
            mig.upgrade()  # idempotent
        members = conn.execute(
            sa.text(
                "SELECT project_id, user_id, role, added_by FROM project_members ORDER BY project_id, user_id"
            )
        ).fetchall()
        owners = dict(
            conn.execute(sa.text("SELECT slug, owner_user_id FROM projects")).fetchall()
        )
        names = (
            conn.execute(sa.text("SELECT name FROM projects ORDER BY id"))
            .scalars()
            .all()
        )
        qcols = {c["name"] for c in sa.inspect(conn).get_columns("cached_sql_queries")}
    assert [tuple(m) for m in members] == [
        (1, "u-anna", "owner", "u-anna"),
        (1, "u-bruno", "member", "u-anna"),
        (2, "u-bruno", "owner", None),
    ]
    assert owners == {"alpha": "u-anna", "beta": "u-bruno"}
    assert names == ["Alpha", "Beta"]
    assert {"owner_user_id", "database_key"} <= qcols


@pytest.mark.anyio
async def test_project_memory_api_roles(monkeypatch, tmp_path):
    """``/v1/projects/{slug}/memory*`` (phase 4): members read and correct
    notes (with author), only the owner adds / deletes by hand (D9),
    outsiders get 404 like every other project route."""
    await _setup(monkeypatch, tmp_path)
    await _add_user("u-carla", "carla")
    await _feature_group([ANNA, BRUNO, "u-carla"])
    from src.api.auth_login import ChatAuthIdentity
    from src.api.v1 import project_workspace_memory as pwm
    from src.projects import service

    p = await service.create_project(name="Alpha", owner_user_id=ANNA)
    await service.add_member(p.id, BRUNO)
    anna = ChatAuthIdentity(user_row_id=ANNA, identifier="anna", via="chat_token")
    bruno = ChatAuthIdentity(user_row_id=BRUNO, identifier="bruno", via="chat_token")
    carla = ChatAuthIdentity(
        user_row_id="u-carla", identifier="carla", via="chat_token"
    )

    # Owner adds a note by hand; it records her as author.
    note = await pwm.create_note(
        "alpha", pwm.NoteCreate(content="Deploy target is eu-west"), auth=anna
    )
    assert note["author"] == "anna" and note["author_name"]
    overview = await pwm.memory_overview("alpha", auth=bruno)
    assert overview["can_edit"] is False
    assert (await pwm.memory_overview("alpha", auth=anna))["can_edit"] is True

    # Member: reads, corrects (new note supersedes the old), cannot add/delete.
    listed = await pwm.list_notes(
        "alpha", category=None, status="active", limit=100, offset=0, auth=bruno
    )
    assert [n["content"] for n in listed] == ["Deploy target is eu-west"]
    fixed = await pwm.correct_note(
        "alpha",
        note["id"],
        pwm.NotePatch(content="Deploy target is eu-south"),
        auth=bruno,
    )
    assert fixed["author"] == "bruno"
    for call in (
        pwm.create_note("alpha", pwm.NoteCreate(content="x"), auth=bruno),
        pwm.delete_note("alpha", fixed["id"], hard=False, auth=bruno),
    ):
        with pytest.raises(HTTPException) as exc:
            await call
        assert exc.value.status_code == 403
        assert exc.value.detail["code"] == "project_memory_owner_only"

    # Outsider with the feature but not a member: the project is not revealed.
    with pytest.raises(HTTPException) as exc:
        await pwm.list_notes(
            "alpha", category=None, status="active", limit=100, offset=0, auth=carla
        )
    assert exc.value.status_code == 404

    # A note of another project cannot be corrected through this one.
    await service.create_project(name="Beta", owner_user_id=BRUNO)
    with pytest.raises(HTTPException) as exc:
        await pwm.correct_note(
            "beta", fixed["id"], pwm.NotePatch(content="hijack"), auth=bruno
        )
    assert exc.value.status_code == 404

    # Owner deletes.
    assert (await pwm.delete_note("alpha", fixed["id"], hard=False, auth=anna))["ok"]


@pytest.mark.anyio
async def test_project_chat_gets_title_from_first_user_message(monkeypatch, tmp_path):
    """Project chats are created untitled; chat-ui saves the first user
    message through ``POST /chat-ui/conversations/{id}/messages`` before the
    stream, which must title the chat. The stream's later write of the same
    message (``upsert_message_content`` on an existing row) also titles a
    chat still untitled. An existing title is never replaced."""
    await _setup(monkeypatch, tmp_path)
    from src.api.chat_ui import MessageCreateBody, save_partial_message_chat_ui
    from src.data.engine import get_async_session_maker
    from src.data.history_bridge import UnifiedHistoryBridge
    from src.data.models import Conversation

    async def _new_chat(cid, title=None):
        async with get_async_session_maker()() as session:
            session.add(
                Conversation(
                    id=cid,
                    tenant_id="default",
                    user_id="anna",
                    profile_slug="aion_std",
                    title=title,
                )
            )
            await session.commit()

    async def _title(cid):
        async with get_async_session_maker()() as session:
            return (await session.get(Conversation, cid)).title

    await _new_chat("c-proj")
    await save_partial_message_chat_ui(
        "c-proj",
        MessageCreateBody(
            message_id="m1", role="user", content="ciao, quali documenti vedi?"
        ),
        user_id="anna",
    )
    assert await _title("c-proj") == "ciao, quali documenti vedi?"

    # Stream path on a message stored untitled by an older client.
    await _new_chat("c-old")
    bridge = UnifiedHistoryBridge(tenant_id="default")
    from src.data.models import Message

    async with get_async_session_maker()() as session:
        session.add(
            Message(
                id="m3",
                conversation_id="c-old",
                tenant_id="default",
                role="user",
                content="first question",
                seq=1,
            )
        )
        await session.commit()
    assert await _title("c-old") is None
    await bridge.upsert_message_content(
        "c-old", "m3", "user", "first question", user_id="anna"
    )
    assert await _title("c-old") == "first question"

    await _new_chat("c-named", title="Kept")
    await save_partial_message_chat_ui(
        "c-named",
        MessageCreateBody(message_id="m4", role="user", content="other"),
        user_id="anna",
    )
    assert await _title("c-named") == "Kept"
