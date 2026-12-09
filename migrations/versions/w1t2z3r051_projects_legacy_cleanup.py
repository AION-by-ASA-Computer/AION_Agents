"""Projects phase 6: migrate the legacy projects and drop the legacy schema.

Revision ID: w1t2z3r051
Revises: v0s1y2q050

Phase 6 of ``PLAN_projects_phases.md``. Projects are optional shared
workspaces: nobody is auto-joined to a project any more and the old SQL
QueryMemory "drawer" model is gone. This revision has a **data step** and a
**schema step**, both idempotent (a second run changes nothing).

Data step
---------
1. The legacy shared ``default`` project (every user was auto-joined to it)
   is deleted in every tenant:

   - its chats become classic chats (``conversations.project_id`` and
     project ``folder_id`` cleared) and their session folders move from
     ``data/projects/default/sessions/<sid>`` to ``data/sessions/<sid>``;
   - its Mnemos notes (``ltm_notes`` scope ``project`` / ``default``) are
     left untouched here: the next revision (``x2u3a4s052``) moves them to
     the personal memory of the user whose chat produced them;
   - its members, documents rows, chat folders and automations are removed,
     then the row itself. ``data/projects/default/`` is left on disk for a
     human to inspect; the slug ``default`` stays reserved
     (``src.projects.service.RESERVED_SLUGS``).

2. Every remaining **legacy** project (created by the old API: it has a
   ``datasource_key`` or rows in ``sql_query_project_members``):

   - its human, active, non-super-admin members and owner join the group
     ``progetti-migrazione`` ("Progetti (migrazione)"), created once with the
     chat feature ``projects`` allowed, so they keep seeing their projects
     (access = super-admin OR (feature ``projects`` AND member));
   - ``data/projects/<slug>/`` is created and, when the project has a
     description and no ``SOUL.md`` yet, ``context/SOUL.md`` is written from it.

3. ``projects.name`` is filled from ``display_name`` where still empty.

Schema step
-----------
- ``projects``: drop ``display_name``, ``datasource_key``, ``profile_slug``,
  ``scope_mode``;
- drop table ``sql_query_project_members``;
- ``cached_sql_queries``: drop ``project_id`` (NULL everywhere since phase 4);
- ``scheduled_jobs``: drop ``sql_query_project`` (ignored since phase 4);
- ``tg_sessions`` / ``tg_bots`` / ``tg_pending_creations``: drop
  ``project_slug`` (the Telegram ``/project`` command is removed).

On SQLite plain columns go with ``ALTER TABLE ... DROP COLUMN`` (SQLite >=
3.35): rebuilding ``projects`` with a batch operation would drop the parent
table and, with foreign keys on, cascade-delete members, documents and jobs.
``cached_sql_queries.project_id`` carries a FK, so that child table (nothing
references it) is rebuilt with a batch operation.

The downgrade re-adds the columns / table empty (``display_name`` copied back
from ``name``); deleted ``default`` data is not restored.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
from datetime import datetime, timezone
from typing import Dict, List, Optional, Sequence, Set, Union

import sqlalchemy as sa
from alembic import op


revision: str = "w1t2z3r051"
down_revision: Union[str, Sequence[str], None] = "v0s1y2q050"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

logger = logging.getLogger("alembic.runtime.migration")

# Slug of the legacy project every user was auto-joined to.
LEGACY_DEFAULT_SLUG = "default"
# Group that keeps the members of the legacy projects able to open them.
MIGRATION_GROUP_SLUG = "progetti-migrazione"
MIGRATION_GROUP_NAME = "Progetti (migrazione)"
MIGRATION_GROUP_DESCRIPTION = (
    "Created by the projects migration (phase 6): members of the projects "
    "created before the shared workspaces keep the Projects feature."
)
# Super-admin role: in no group, unrestricted (CLAUDE.md, access control).
SUPER_ADMIN_ROLE = "admin"

PROJECT_LEGACY_COLUMNS = ("display_name", "datasource_key", "profile_slug", "scope_mode")
TG_TABLES = ("tg_sessions", "tg_bots", "tg_pending_creations")


# --- inspection helpers -------------------------------------------------------------


def _tables(bind) -> Set[str]:
    return set(sa.inspect(bind).get_table_names())


def _columns(bind, table: str) -> Set[str]:
    if table not in _tables(bind):
        return set()
    return {c["name"] for c in sa.inspect(bind).get_columns(table)}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _new_id() -> str:
    """Group id: a uuid7 string like the rest of ``user_groups`` (time-ordered)."""
    try:
        from src.data.ids import new_uuid7_str

        return new_uuid7_str()
    except Exception:  # pragma: no cover - migration run outside the repo
        import uuid

        return str(uuid.uuid4())


# --- filesystem helpers (best effort: a failure never blocks the schema step) -------


def _data_root():
    """``data/`` as the backend resolves it (``AION_DATA_DIR``), or ``None``."""
    try:
        from src.session_workspace import data_root

        return data_root()
    except Exception as exc:  # pragma: no cover - defensive
        logger.warning("projects cleanup: data dir not resolvable (%s)", exc)
        return None


def _move_default_sessions(session_ids: List[str]) -> None:
    """Move the session folders of the ex-``default`` chats to ``data/sessions/``,
    where classic chats live, so their files stay reachable. A folder whose
    target exists already is left in place (never overwrite user files)."""
    root = _data_root()
    if root is None or not session_ids:
        return
    src_base = os.path.join(str(root), "projects", LEGACY_DEFAULT_SLUG, "sessions")
    dst_base = os.path.join(str(root), "sessions")
    for sid in session_ids:
        src = os.path.join(src_base, sid)
        dst = os.path.join(dst_base, sid)
        try:
            if not os.path.isdir(src) or os.path.lexists(dst):
                continue
            os.makedirs(dst_base, exist_ok=True)
            shutil.move(src, dst)
        except OSError as exc:
            logger.warning("projects cleanup: session %s not moved (%s)", sid, exc)


def _ensure_project_folder(slug: str, name: str, description: Optional[str]) -> None:
    """Create ``data/projects/<slug>/`` and seed ``context/SOUL.md`` from the
    legacy description (only when there is one and no SOUL.md yet)."""
    try:
        from src.session_workspace import ensure_project_dirs, project_context_root

        ensure_project_dirs(slug)
        text = (description or "").strip()
        if not text:
            return
        soul = os.path.join(str(project_context_root(slug)), "SOUL.md")
        if os.path.exists(soul):
            return
        with open(soul, "w", encoding="utf-8") as fh:
            fh.write(f"# {name}\n\n{text}\n")
    except Exception as exc:
        logger.warning("projects cleanup: folder of %s not prepared (%s)", slug, exc)


# --- data step ----------------------------------------------------------------------


def _delete_default_projects(bind) -> None:
    """Delete the legacy ``default`` project of every tenant (see module doc)."""
    tables = _tables(bind)
    rows = bind.execute(
        sa.text("SELECT id FROM projects WHERE slug = :s"), {"s": LEGACY_DEFAULT_SLUG}
    ).fetchall()
    for (pid,) in rows:
        moved: List[str] = []
        if "conversations" in tables:
            moved = [
                r[0]
                for r in bind.execute(
                    sa.text("SELECT id FROM conversations WHERE project_id = :p"), {"p": pid}
                ).fetchall()
            ]
            # Classic chats from now on: no project, no project folder.
            if "chat_folders" in tables:
                bind.execute(
                    sa.text(
                        "UPDATE conversations SET folder_id = NULL WHERE folder_id IN "
                        "(SELECT id FROM chat_folders WHERE project_id = :p)"
                    ),
                    {"p": pid},
                )
            bind.execute(
                sa.text("UPDATE conversations SET project_id = NULL WHERE project_id = :p"),
                {"p": pid},
            )
        if "chat_folders" in tables:
            bind.execute(sa.text("DELETE FROM chat_folders WHERE project_id = :p"), {"p": pid})
        # Automations of the project and their runs (FK cascades are not
        # guaranteed on the migration connection).
        if "scheduled_jobs" in tables and "project_id" in _columns(bind, "scheduled_jobs"):
            if "scheduled_job_runs" in tables:
                bind.execute(
                    sa.text(
                        "DELETE FROM scheduled_job_runs WHERE job_id IN "
                        "(SELECT job_id FROM scheduled_jobs WHERE project_id = :p)"
                    ),
                    {"p": pid},
                )
            bind.execute(sa.text("DELETE FROM scheduled_jobs WHERE project_id = :p"), {"p": pid})
        for table in ("project_members", "project_documents", "sql_query_project_members"):
            if table in tables:
                bind.execute(sa.text(f"DELETE FROM {table} WHERE project_id = :p"), {"p": pid})
        if "cached_sql_queries" in tables and "project_id" in _columns(bind, "cached_sql_queries"):
            bind.execute(
                sa.text("UPDATE cached_sql_queries SET project_id = NULL WHERE project_id = :p"),
                {"p": pid},
            )
        bind.execute(sa.text("DELETE FROM projects WHERE id = :p"), {"p": pid})
        _move_default_sessions(moved)
        logger.info("projects cleanup: legacy project 'default' (id %s) deleted", pid)
    # Its Mnemos notes are not touched here: x2u3a4s052 moves them to the
    # personal memory of their authors (they come from classic chats).


def _legacy_project_rows(bind) -> List[sa.Row]:
    """Projects created by the old SQL QueryMemory API (see module doc)."""
    cols = _columns(bind, "projects")
    conds = []
    if "datasource_key" in cols:
        conds.append("p.datasource_key IS NOT NULL")
    if "sql_query_project_members" in _tables(bind):
        conds.append("p.id IN (SELECT project_id FROM sql_query_project_members)")
    if not conds:
        return []
    name_expr = "COALESCE(p.name, p.display_name)" if "display_name" in cols else "p.name"
    return bind.execute(
        sa.text(
            f"SELECT p.id, p.tenant_id, p.slug, {name_expr} AS name, p.description "
            f"FROM projects p WHERE {' OR '.join(conds)}"
        )
    ).fetchall()


def _eligible_users(bind, project_ids: List[int]) -> Dict[str, Set[str]]:
    """``tenant -> users.id`` of the human, active, non-super-admin members
    (owners included) of the given projects."""
    out: Dict[str, Set[str]] = {}
    if not project_ids or "project_members" not in _tables(bind):
        return out
    params = {f"p{i}": pid for i, pid in enumerate(project_ids)}
    marks = ", ".join(f":{k}" for k in params)
    rows = bind.execute(
        sa.text(
            "SELECT pr.tenant_id, u.id, u.roles, u.account_type, u.disabled_at "
            "FROM project_members m JOIN projects pr ON pr.id = m.project_id "
            f"JOIN users u ON u.id = m.user_id WHERE m.project_id IN ({marks})"
        ),
        params,
    ).fetchall()
    for tenant, uid, roles_raw, account_type, disabled_at in rows:
        if disabled_at is not None or (account_type or "human") != "human":
            continue
        try:
            roles = json.loads(roles_raw or "[]")
        except (TypeError, ValueError):
            roles = []
        if isinstance(roles, list) and SUPER_ADMIN_ROLE in roles:
            continue  # super-admins are in no group and see every project
        out.setdefault(tenant or "default", set()).add(uid)
    return out


def _grant_projects_feature(bind, users_by_tenant: Dict[str, Set[str]]) -> None:
    """Create (once) the migration group with ``chat_feature:projects`` allowed
    and add the users to it."""
    tables = _tables(bind)
    if not {"user_groups", "user_group_members", "access_grants"} <= tables:
        return
    for tenant, users in users_by_tenant.items():
        if not users:
            continue
        row = bind.execute(
            sa.text("SELECT id FROM user_groups WHERE tenant_id = :t AND slug = :s"),
            {"t": tenant, "s": MIGRATION_GROUP_SLUG},
        ).first()
        if row is None:
            gid = _new_id()
            bind.execute(
                sa.text(
                    "INSERT INTO user_groups (id, tenant_id, slug, name, description, "
                    "members_can_edit, created_by, created_at, updated_at) VALUES "
                    "(:id, :t, :s, :n, :d, :mce, 'migration', :now, :now)"
                ),
                {
                    "id": gid,
                    "t": tenant,
                    "s": MIGRATION_GROUP_SLUG,
                    "n": MIGRATION_GROUP_NAME,
                    "d": MIGRATION_GROUP_DESCRIPTION,
                    "mce": False,
                    "now": _now(),
                },
            )
        else:
            gid = row[0]
        grant = bind.execute(
            sa.text(
                "SELECT 1 FROM access_grants WHERE tenant_id = :t AND subject_type = 'group' "
                "AND subject_id = :g AND resource_type = 'chat_feature' "
                "AND resource_id = 'projects' AND action = 'allow'"
            ),
            {"t": tenant, "g": gid},
        ).first()
        if grant is None:
            bind.execute(
                sa.text(
                    "INSERT INTO access_grants (tenant_id, subject_type, subject_id, "
                    "resource_type, resource_id, action, created_by, created_at) VALUES "
                    "(:t, 'group', :g, 'chat_feature', 'projects', 'allow', 'migration', :now)"
                ),
                {"t": tenant, "g": gid, "now": _now()},
            )
        existing = {
            r[0]
            for r in bind.execute(
                sa.text("SELECT user_id FROM user_group_members WHERE group_id = :g"), {"g": gid}
            ).fetchall()
        }
        for uid in sorted(users - existing):
            bind.execute(
                sa.text(
                    "INSERT INTO user_group_members (group_id, user_id, tenant_id, "
                    "added_by, added_at) VALUES (:g, :u, :t, 'migration', :now)"
                ),
                {"g": gid, "u": uid, "t": tenant, "now": _now()},
            )
        logger.info(
            "projects cleanup: %d user(s) in group %s (tenant %s)",
            len(users - existing), MIGRATION_GROUP_SLUG, tenant,
        )


def _migrate_legacy_projects(bind) -> None:
    """Group, folders and SOUL.md for the legacy projects (see module doc)."""
    rows = _legacy_project_rows(bind)
    if not rows:
        return
    _grant_projects_feature(bind, _eligible_users(bind, [r.id for r in rows]))
    for r in rows:
        _ensure_project_folder(r.slug, r.name or r.slug, r.description)


def _data_step(bind) -> None:
    if "projects" not in _tables(bind):
        return
    _delete_default_projects(bind)
    _migrate_legacy_projects(bind)
    if "display_name" in _columns(bind, "projects"):
        bind.execute(
            sa.text(
                "UPDATE projects SET name = display_name "
                "WHERE (name IS NULL OR name = '') AND display_name IS NOT NULL"
            )
        )


# --- schema step --------------------------------------------------------------------


def _drop_plain_columns(bind, table: str, columns: Sequence[str]) -> None:
    """Drop columns that are in no constraint (indexes on them go first)."""
    present = [c for c in columns if c in _columns(bind, table)]
    if not present:
        return
    insp = sa.inspect(bind)
    for ix in insp.get_indexes(table):
        if set(ix.get("column_names") or []) & set(present):
            op.drop_index(ix["name"], table_name=table)
    for col in present:
        if bind.dialect.name == "sqlite":
            bind.execute(sa.text(f"ALTER TABLE {table} DROP COLUMN {col}"))
        else:
            op.drop_column(table, col)


def _drop_cached_queries_project(bind) -> None:
    """``cached_sql_queries.project_id`` has a FK: batch rebuild on SQLite."""
    table = "cached_sql_queries"
    if "project_id" not in _columns(bind, table):
        return
    if bind.dialect.name == "sqlite":
        with op.batch_alter_table(table, recreate="always") as batch:
            batch.drop_column("project_id")
        return
    for fk in sa.inspect(bind).get_foreign_keys(table):
        if fk.get("constrained_columns") == ["project_id"] and fk.get("name"):
            op.drop_constraint(fk["name"], table, type_="foreignkey")
    op.drop_column(table, "project_id")


def upgrade() -> None:
    bind = op.get_bind()
    _data_step(bind)

    if "projects" in _tables(bind):
        _drop_plain_columns(bind, "projects", PROJECT_LEGACY_COLUMNS)
    if "sql_query_project_members" in _tables(bind):
        op.drop_table("sql_query_project_members")
    _drop_cached_queries_project(bind)
    _drop_plain_columns(bind, "scheduled_jobs", ("sql_query_project",))
    for table in TG_TABLES:
        _drop_plain_columns(bind, table, ("project_slug",))


def downgrade() -> None:
    """Re-add the legacy columns and table, empty (data is not restored)."""
    bind = op.get_bind()
    tables = _tables(bind)
    for table in TG_TABLES:
        if table in tables and "project_slug" not in _columns(bind, table):
            op.add_column(table, sa.Column("project_slug", sa.String(128), nullable=True))
    if "scheduled_jobs" in tables and "sql_query_project" not in _columns(bind, "scheduled_jobs"):
        op.add_column("scheduled_jobs", sa.Column("sql_query_project", sa.String(128), nullable=True))
    if "cached_sql_queries" in tables and "project_id" not in _columns(bind, "cached_sql_queries"):
        op.add_column("cached_sql_queries", sa.Column("project_id", sa.Integer(), nullable=True))
    if "projects" in tables:
        cols = _columns(bind, "projects")
        if "display_name" not in cols:
            op.add_column("projects", sa.Column("display_name", sa.String(256), nullable=True))
            bind.execute(sa.text("UPDATE projects SET display_name = COALESCE(name, slug)"))
        if "datasource_key" not in cols:
            op.add_column("projects", sa.Column("datasource_key", sa.String(128), nullable=True))
        if "profile_slug" not in cols:
            op.add_column("projects", sa.Column("profile_slug", sa.String(256), nullable=True))
        if "scope_mode" not in cols:
            op.add_column(
                "projects",
                sa.Column("scope_mode", sa.String(16), nullable=True, server_default="inherit"),
            )
    if "sql_query_project_members" not in tables:
        op.create_table(
            "sql_query_project_members",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column(
                "project_id",
                sa.Integer(),
                sa.ForeignKey("projects.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("user_identifier", sa.String(256), nullable=False),
            sa.Column("role", sa.String(16), nullable=False, server_default="member"),
            sa.Column("invited_by", sa.String(256)),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
            sa.UniqueConstraint(
                "project_id", "user_identifier", name="uq_sql_query_project_member"
            ),
        )
