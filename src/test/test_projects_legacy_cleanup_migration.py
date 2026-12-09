"""Migration ``w1t2z3r051`` (projects phase 6): legacy projects cleanup.

Runs the revision on a SQLite database shaped like a pre-phase-6 install
(current schema + the legacy columns / table it removes) and checks:

- the legacy ``default`` project is gone, its chats became classic chats
  (session folder moved to ``data/sessions/``), its Mnemos notes left
  untouched for ``x2u3a4s052``;
- the members of a legacy project join the group "Progetti (migrazione)"
  (chat feature ``projects`` allowed), super-admins and service accounts
  excepted; projects created by the new API add nobody;
- legacy projects get their folder and a ``SOUL.md`` from the description;
- the legacy columns and table are dropped without losing member rows (no
  cascade from a table rebuild);
- a second run changes nothing (idempotent).
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import sqlalchemy as sa


def _load_migration():
    path = (
        Path(__file__).resolve().parents[2]
        / "migrations"
        / "versions"
        / "w1t2z3r051_projects_legacy_cleanup.py"
    )
    spec = importlib.util.spec_from_file_location("w1t2z3r051", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _legacy_schema(conn) -> None:
    """Current schema plus what phase 6 removes."""
    from src.data.models import Base

    Base.metadata.create_all(conn)
    for ddl in (
        "ALTER TABLE projects ADD COLUMN display_name VARCHAR(256)",
        "ALTER TABLE projects ADD COLUMN datasource_key VARCHAR(128)",
        "ALTER TABLE projects ADD COLUMN profile_slug VARCHAR(256)",
        "ALTER TABLE projects ADD COLUMN scope_mode VARCHAR(16) DEFAULT 'inherit'",
        "ALTER TABLE scheduled_jobs ADD COLUMN sql_query_project VARCHAR(128)",
        "CREATE TABLE sql_query_project_members (id INTEGER PRIMARY KEY, project_id INTEGER"
        " REFERENCES projects(id) ON DELETE CASCADE, user_identifier VARCHAR(256),"
        " role VARCHAR(16), invited_by VARCHAR(256), created_at DATETIME)",
        "CREATE TABLE tg_sessions (id INTEGER PRIMARY KEY, chat_id INTEGER,"
        " project_slug VARCHAR(128))",
    ):
        conn.execute(sa.text(ddl))
    # cached_sql_queries.project_id carries a FK (SQLite accepts ADD COLUMN
    # with REFERENCES when the default is NULL), like the legacy schema.
    conn.execute(
        sa.text(
            "ALTER TABLE cached_sql_queries ADD COLUMN project_id INTEGER "
            "REFERENCES projects(id) ON DELETE CASCADE"
        )
    )


def _seed(conn) -> None:
    """Users, the three kinds of project, a chat in two of them, notes.

    Core ``insert(table)`` applies the models' Python-side defaults (NOT NULL
    columns such as ``users.metadata``); the legacy columns go in raw SQL.
    """
    from src.data.models import Conversation, LtmNote, ProjectMember, User

    for uid, ident, roles, kind in (
        ("u-anna", "anna", "[]", "human"),
        ("u-bruno", "bruno", "[]", "human"),
        ("u-boss", "boss", '["admin"]', "human"),
        ("u-svc", "svc-bot", "[]", "service"),
        ("u-carla", "carla", "[]", "human"),
    ):
        conn.execute(
            sa.insert(User.__table__).values(
                id=uid,
                tenant_id="default",
                identifier=ident,
                roles=roles,
                account_type=kind,
            )
        )
    # 1 = legacy shared default, 2 = legacy project, 3 = created by the new API.
    conn.execute(
        sa.text(
            "INSERT INTO projects (id, tenant_id, slug, display_name, name, description,"
            " datasource_key, owner_user_id) VALUES"
            " (1, 'default', 'default', 'Default', 'Default', NULL, 'default', 'u-boss'),"
            " (2, 'default', 'vendite', 'Vendite', NULL, 'Analisi delle vendite', 'default', 'u-anna'),"
            " (3, 'default', 'nuovo', 'Nuovo', 'Nuovo', 'Nuovo progetto', NULL, 'u-carla')"
        )
    )
    for pid, uid, role in (
        (1, "u-anna", "member"),
        (1, "u-bruno", "member"),
        (2, "u-anna", "owner"),
        (2, "u-bruno", "member"),
        (2, "u-boss", "member"),
        (2, "u-svc", "member"),
        (3, "u-carla", "owner"),
    ):
        conn.execute(
            sa.insert(ProjectMember.__table__).values(
                project_id=pid, user_id=uid, role=role
            )
        )
    conn.execute(
        sa.text(
            "INSERT INTO sql_query_project_members (project_id, user_identifier, role)"
            " VALUES (2, 'anna', 'owner')"
        )
    )
    for cid, pid in (("c-def", 1), ("c-ven", 2)):
        conn.execute(
            sa.insert(Conversation.__table__).values(
                id=cid,
                tenant_id="default",
                user_id="anna",
                title=cid,
                profile_slug="aion_std",
                project_id=pid,
                message_count=2,
            )
        )
    for seq, key, content in (
        (1, "default", "shared fact"),
        (2, "vendite", "sales fact"),
    ):
        conn.execute(
            sa.insert(LtmNote.__table__).values(
                tenant_id="default",
                scope_type="project",
                scope_key=key,
                content=content,
                status="active",
                seq=seq,
            )
        )


def test_legacy_cleanup_migration(monkeypatch, tmp_path):
    """Full data + schema step, then a second idempotent run (see module doc)."""
    data = tmp_path / "data"
    (data / "projects" / "default" / "sessions" / "c-def").mkdir(parents=True)
    (data / "projects" / "default" / "sessions" / "c-def" / "a.txt").write_text("x")
    monkeypatch.setenv("AION_DATA_DIR", str(data))
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    engine = sa.create_engine(f"sqlite:///{tmp_path}/m.db")
    with engine.begin() as conn:
        _legacy_schema(conn)
        _seed(conn)

    mig = _load_migration()
    for _ in range(2):  # the second run must change nothing
        with engine.begin() as conn:
            ctx = MigrationContext.configure(conn)
            with Operations.context(ctx):
                mig.upgrade()

    with engine.connect() as conn:
        slugs = conn.execute(
            sa.text("SELECT slug, name FROM projects ORDER BY id")
        ).fetchall()
        members = conn.execute(
            sa.text(
                "SELECT project_id, user_id FROM project_members ORDER BY project_id, user_id"
            )
        ).fetchall()
        convs = dict(
            conn.execute(sa.text("SELECT id, project_id FROM conversations")).fetchall()
        )
        notes = dict(
            conn.execute(sa.text("SELECT scope_key, status FROM ltm_notes")).fetchall()
        )
        groups = conn.execute(
            sa.text("SELECT id, slug, name FROM user_groups")
        ).fetchall()
        group_members = sorted(
            conn.execute(sa.text("SELECT user_id FROM user_group_members"))
            .scalars()
            .all()
        )
        grants = conn.execute(
            sa.text("SELECT resource_type, resource_id, action FROM access_grants")
        ).fetchall()
        insp = sa.inspect(conn)
        pcols = {c["name"] for c in insp.get_columns("projects")}
        qcols = {c["name"] for c in insp.get_columns("cached_sql_queries")}
        jcols = {c["name"] for c in insp.get_columns("scheduled_jobs")}
        tcols = {c["name"] for c in insp.get_columns("tg_sessions")}
        tables = set(insp.get_table_names())

    # default deleted, its chat is classic now; the other projects are intact.
    assert [tuple(r) for r in slugs] == [("vendite", "Vendite"), ("nuovo", "Nuovo")]
    assert convs == {"c-def": None, "c-ven": 2}
    assert [tuple(m) for m in members] == [
        (2, "u-anna"),
        (2, "u-boss"),
        (2, "u-bruno"),
        (2, "u-svc"),
        (3, "u-carla"),
    ]
    # Notes untouched here: x2u3a4s052 moves the default ones to their authors.
    assert notes == {"default": "active", "vendite": "active"}
    # Migration group: once, with the projects feature, legacy members only.
    assert [(g.slug, g.name) for g in groups] == [
        ("progetti-migrazione", "Progetti (migrazione)")
    ]
    assert group_members == ["u-anna", "u-bruno"]
    assert [tuple(g) for g in grants] == [("chat_feature", "projects", "allow")]
    # Schema: legacy columns and table gone.
    assert not pcols & {"display_name", "datasource_key", "profile_slug", "scope_mode"}
    assert "project_id" not in qcols and "user_scope_key" in qcols
    assert "sql_query_project" not in jcols and "project_slug" not in tcols
    assert "sql_query_project_members" not in tables
    # Filesystem: session moved, folders + SOUL.md for the legacy project only.
    assert (data / "sessions" / "c-def" / "a.txt").read_text() == "x"
    soul = data / "projects" / "vendite" / "context" / "SOUL.md"
    assert soul.read_text(encoding="utf-8") == "# Vendite\n\nAnalisi delle vendite\n"
    assert (data / "projects" / "vendite" / "sessions").is_dir()
    assert not (data / "projects" / "nuovo").exists()


def test_reserved_default_slug(monkeypatch, tmp_path):
    """After the cleanup a new project named "Default" never gets the legacy
    slug ``default`` (ignored as a Mnemos scope): it gets ``default-2``."""
    import anyio

    from test_access_groups import ANNA, _setup

    async def run():
        await _setup(monkeypatch, tmp_path)
        from src.projects import service

        p = await service.create_project(name="Default", owner_user_id=ANNA)
        assert p.slug == "default-2"

    anyio.run(run)
