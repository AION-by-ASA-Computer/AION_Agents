"""Projects as shared workspaces, phase 0: new columns and tables.

Revision ID: q5n6t7l045
Revises: p4m5s6k044

First step of ``PLAN_projects.md`` / ``PLAN_projects_phases.md`` (phase 0).
Projects stop being only a SQL QueryMemory drawer and become workspaces
owned by a user; this revision prepares the data without changing anything
visible:

- ``projects``: ``name`` (copy of ``display_name``), ``owner_user_id``
  (``users.id`` of the owner), ``updated_at``, ``archived_at``. The legacy
  columns (``display_name``, ``datasource_key``, ``profile_slug``,
  ``scope_mode``, ``created_by``) stay until phase 6.
- ``project_members``: membership keyed by ``users.id`` (the legacy table
  ``sql_query_project_members`` stored a free-text identifier and never
  checked that the user existed). Rows are copied from the legacy table;
  identifiers that match no user are dropped and logged.
- ``project_settings``: one row per tenant with the project limits
  (§10b), edited only from the admin panel. Defaults live in the model.
- ``cached_sql_queries``: ``owner_user_id`` and ``database_key`` (filled from
  phase 4). ``project_id`` stays NOT NULL until phase 4, which is the first
  phase that saves personal (project-less) queries.

Idempotent: SQLite bootstraps may already have created tables and columns
through ``Base.metadata.create_all`` / ``src/data/bootstrap.py``.
"""

from __future__ import annotations

import logging
import re
from typing import Dict, Optional, Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "q5n6t7l045"
down_revision: Union[str, Sequence[str], None] = "p4m5s6k044"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

logger = logging.getLogger("alembic.q5n6t7l045")


def _columns(bind, table: str) -> set[str]:
    """Column names of ``table`` (empty set when the table does not exist)."""
    insp = sa.inspect(bind)
    if table not in set(insp.get_table_names()):
        return set()
    return {c["name"] for c in insp.get_columns(table)}


def _sanitize(raw: str) -> str:
    """Same rule as ``src.identity.sanitize_user_id`` (inlined: migrations must
    not import application code that may change later)."""
    s = re.sub(r"[^a-zA-Z0-9._@-]", "_", (raw or "").strip())
    return s[:128] or "default"


def _user_index(bind) -> Dict[tuple, str]:
    """``(tenant, key) -> users.id`` for every way the legacy tables named a
    user: row id, identifier, lower-case identifier, sanitized identifier."""
    index: Dict[tuple, str] = {}
    rows = bind.execute(
        sa.text("SELECT id, tenant_id, identifier FROM users")
    ).fetchall()
    for uid, tenant, ident in rows:
        for key in (uid, ident, (ident or "").lower(), _sanitize(ident or "")):
            if key:
                index.setdefault((tenant, key), uid)
                index.setdefault((tenant, key.lower()), uid)
    return index


def _resolve(index: Dict[tuple, str], tenant: str, key: Optional[str]) -> Optional[str]:
    """``users.id`` for a legacy identifier, ``None`` when no user matches."""
    k = (key or "").strip()
    if not k or k in ("default", "system", "admin_ui"):
        return None
    return index.get((tenant, k)) or index.get((tenant, k.lower()))


def upgrade() -> None:
    bind = op.get_bind()
    tables = set(sa.inspect(bind).get_table_names())

    # --- projects: new columns -------------------------------------------------
    cols = _columns(bind, "projects")
    if "name" not in cols:
        op.add_column("projects", sa.Column("name", sa.String(256), nullable=True))
    if "owner_user_id" not in cols:
        op.add_column(
            "projects", sa.Column("owner_user_id", sa.String(64), nullable=True)
        )
    if "updated_at" not in cols:
        op.add_column(
            "projects",
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        )
    if "archived_at" not in cols:
        op.add_column(
            "projects",
            sa.Column("archived_at", sa.DateTime(timezone=True), nullable=True),
        )
    bind.execute(sa.text("UPDATE projects SET name = display_name WHERE name IS NULL"))
    bind.execute(
        sa.text("UPDATE projects SET updated_at = created_at WHERE updated_at IS NULL")
    )

    # --- project_members --------------------------------------------------------
    if "project_members" not in tables:
        op.create_table(
            "project_members",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column(
                "project_id",
                sa.Integer(),
                sa.ForeignKey("projects.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "user_id",
                sa.String(64),
                sa.ForeignKey("users.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("role", sa.String(16), nullable=False, server_default="member"),
            sa.Column("added_by", sa.String(64), nullable=True),
            sa.Column(
                "added_at", sa.DateTime(timezone=True), server_default=sa.func.now()
            ),
            sa.UniqueConstraint("project_id", "user_id", name="uq_project_member"),
        )
        op.create_index("ix_project_members_user_id", "project_members", ["user_id"])

    # --- project_settings -------------------------------------------------------
    if "project_settings" not in tables:
        op.create_table(
            "project_settings",
            sa.Column("tenant_id", sa.String(64), primary_key=True),
            sa.Column(
                "max_document_mb", sa.Integer(), nullable=False, server_default="50"
            ),
            sa.Column(
                "max_documents", sa.Integer(), nullable=False, server_default="200"
            ),
            sa.Column(
                "max_storage_mb", sa.Integer(), nullable=False, server_default="1024"
            ),
            sa.Column("max_pages", sa.Integer(), nullable=False, server_default="1000"),
            sa.Column("allowed_types", sa.Text(), nullable=True),
            sa.Column(
                "max_members", sa.Integer(), nullable=False, server_default="100"
            ),
            sa.Column(
                "max_soul_chars", sa.Integer(), nullable=False, server_default="12000"
            ),
            sa.Column(
                "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now()
            ),
        )

    # --- cached_sql_queries: owner + database ----------------------------------
    qcols = _columns(bind, "cached_sql_queries")
    if qcols and "owner_user_id" not in qcols:
        op.add_column(
            "cached_sql_queries",
            sa.Column("owner_user_id", sa.String(64), nullable=True),
        )
    if qcols and "database_key" not in qcols:
        op.add_column(
            "cached_sql_queries",
            sa.Column("database_key", sa.String(256), nullable=True),
        )

    # --- data: owners and members -----------------------------------------------
    index = _user_index(bind)
    projects = bind.execute(
        sa.text("SELECT id, tenant_id, slug, created_by, owner_user_id FROM projects")
    ).fetchall()
    legacy_members = []
    if "sql_query_project_members" in tables:
        legacy_members = bind.execute(
            sa.text(
                "SELECT project_id, user_identifier, role, invited_by "
                "FROM sql_query_project_members ORDER BY id"
            )
        ).fetchall()
    existing = {
        (r[0], r[1])
        for r in bind.execute(
            sa.text("SELECT project_id, user_id FROM project_members")
        ).fetchall()
    }
    tenant_of = {p[0]: p[1] for p in projects}
    dropped = 0
    for project_id, ident, role, invited_by in legacy_members:
        tenant = tenant_of.get(project_id)
        if tenant is None:
            continue
        uid = _resolve(index, tenant, ident)
        if uid is None:
            dropped += 1
            logger.warning(
                "project %s: member %r matches no user, not migrated", project_id, ident
            )
            continue
        if (project_id, uid) in existing:
            continue
        existing.add((project_id, uid))
        bind.execute(
            sa.text(
                "INSERT INTO project_members (project_id, user_id, role, added_by) "
                "VALUES (:p, :u, :r, :a)"
            ),
            {
                "p": project_id,
                "u": uid,
                "r": role if role in ("owner", "member") else "member",
                "a": _resolve(index, tenant, invited_by),
            },
        )
    if dropped:
        logger.warning("project members not migrated (no matching user): %d", dropped)

    # Owner: the creator when it is a user, else the first migrated owner.
    for project_id, tenant, slug, created_by, owner in projects:
        if owner:
            continue
        uid = _resolve(index, tenant, created_by)
        if uid is None:
            row = bind.execute(
                sa.text(
                    "SELECT user_id FROM project_members "
                    "WHERE project_id = :p AND role = 'owner' ORDER BY id LIMIT 1"
                ),
                {"p": project_id},
            ).first()
            uid = row[0] if row else None
        if uid is None:
            logger.warning("project %s (%s): no owner user found", project_id, slug)
            continue
        bind.execute(
            sa.text("UPDATE projects SET owner_user_id = :u WHERE id = :p"),
            {"u": uid, "p": project_id},
        )


def downgrade() -> None:
    """Drop what ``upgrade`` added. Members added after the upgrade exist only
    in ``project_members`` and are lost (the legacy table is not rewritten)."""
    bind = op.get_bind()
    tables = set(sa.inspect(bind).get_table_names())
    if "project_settings" in tables:
        op.drop_table("project_settings")
    if "project_members" in tables:
        op.drop_index("ix_project_members_user_id", "project_members")
        op.drop_table("project_members")
    qcols = _columns(bind, "cached_sql_queries")
    with op.batch_alter_table("cached_sql_queries") as batch:
        for col in ("database_key", "owner_user_id"):
            if col in qcols:
                batch.drop_column(col)
    pcols = _columns(bind, "projects")
    with op.batch_alter_table("projects") as batch:
        for col in ("archived_at", "updated_at", "owner_user_id", "name"):
            if col in pcols:
                batch.drop_column(col)
