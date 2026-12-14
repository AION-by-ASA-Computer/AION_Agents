"""Data step of migration ``t8q9w0o048`` (personal SQL queries, projects phase 4).

Covers ``_migrate_rows`` on a small SQLite DB built from the ORM models:
- a shared row (``user_scope_key='__shared__'``) of a project is copied to
  every member and to the owner, with ``owner_user_id`` = their ``users.id``,
  then removed;
- a member who already has the same query (same fingerprint) gets no copy;
- personal rows lose their project and get ``owner_user_id`` resolved from
  the identifier;
- running it twice changes nothing (idempotent).
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import sqlalchemy as sa


def _migration():
    """Load the migration module by path (its id is not a valid module name)."""
    path = (
        Path(__file__).resolve().parents[2]
        / "migrations"
        / "versions"
        / "t8q9w0o048_personal_sql_queries.py"
    )
    spec = importlib.util.spec_from_file_location("t8q9w0o048", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _row(conn, **values):
    """Insert one ``cached_sql_queries`` row with the required defaults."""
    base = dict(
        tenant_id="default",
        user_request="sales by region",
        sql_text="SELECT 1",
        sql_fingerprint="fp1",
        success_count=1,
        is_verified=False,
    )
    base.update(values)
    names = ", ".join(base)
    params = ", ".join(f":{k}" for k in base)
    conn.execute(
        sa.text(f"INSERT INTO cached_sql_queries ({names}) VALUES ({params})"), base
    )


def _rows(conn):
    return sorted(
        conn.execute(
            sa.text(
                "SELECT user_scope_key, owner_user_id, project_id, sql_fingerprint "
                "FROM cached_sql_queries"
            )
        ).fetchall()
    )


def test_shared_rows_are_copied_to_members(tmp_path):
    """Shared queries become personal copies; personal rows are detached."""
    # Minimal tables with the columns the data step reads and copies.
    engine = sa.create_engine(f"sqlite:///{tmp_path}/m.db")
    with engine.begin() as conn:
        for ddl in (
            "CREATE TABLE users (id VARCHAR(64) PRIMARY KEY, tenant_id VARCHAR(64), identifier VARCHAR(256))",
            "CREATE TABLE projects (id INTEGER PRIMARY KEY, tenant_id VARCHAR(64), slug VARCHAR(128),"
            " display_name VARCHAR(256), owner_user_id VARCHAR(64))",
            "CREATE TABLE project_members (id INTEGER PRIMARY KEY, project_id INTEGER,"
            " user_id VARCHAR(64), role VARCHAR(16))",
            "CREATE TABLE cached_sql_queries (id INTEGER PRIMARY KEY, project_id INTEGER,"
            " tenant_id VARCHAR(64), user_id VARCHAR(256), user_scope_key VARCHAR(256),"
            " owner_user_id VARCHAR(64), user_request TEXT, sql_text TEXT, sql_fingerprint VARCHAR(64),"
            " embedding_request BLOB, embedding_sql BLOB, tables_used_json TEXT, metadata TEXT,"
            " is_verified BOOLEAN, success_count INTEGER, failure_count INTEGER,"
            " last_used_at DATETIME, created_at DATETIME, updated_at DATETIME)",
        ):
            conn.execute(sa.text(ddl))
    mod = _migration()
    with engine.begin() as conn:
        for uid, ident in (
            ("u-anna", "Anna.Rossi"),
            ("u-bruno", "bruno"),
            ("u-carla", "carla"),
        ):
            conn.execute(
                sa.text(
                    "INSERT INTO users (id, tenant_id, identifier) VALUES (:i, 'default', :n)"
                ),
                {"i": uid, "n": ident},
            )
        conn.execute(
            sa.text(
                "INSERT INTO projects (id, tenant_id, slug, display_name, owner_user_id) "
                "VALUES (1, 'default', 'alpha', 'Alpha', 'u-anna')"
            )
        )
        conn.execute(
            sa.text(
                "INSERT INTO project_members (project_id, user_id, role) VALUES "
                "(1, 'u-anna', 'owner'), (1, 'u-bruno', 'member')"
            )
        )
        _row(conn, project_id=1, user_id="__shared__", user_scope_key="__shared__")
        # Bruno already saved the same query: no duplicate copy for him.
        _row(conn, project_id=1, user_id="bruno", user_scope_key="bruno")
        # Carla's personal row in the project: kept, detached, owner resolved.
        _row(
            conn,
            project_id=1,
            user_id="carla",
            user_scope_key="carla",
            sql_fingerprint="fp2",
        )

        mod._migrate_rows(conn)
        after = _rows(conn)
        assert after == sorted(
            [
                ("Anna.Rossi", "u-anna", None, "fp1"),
                ("bruno", "u-bruno", None, "fp1"),
                ("carla", "u-carla", None, "fp2"),
            ]
        )
        mod._migrate_rows(conn)
        assert _rows(conn) == after
