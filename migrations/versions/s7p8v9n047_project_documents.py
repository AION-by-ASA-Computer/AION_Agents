"""Context documents of project workspaces: table ``project_documents``.

Revision ID: s7p8v9n047
Revises: r6o7u8m046

Phase 3 of ``PLAN_projects_phases.md``. The project owner uploads documents
from the project page; every member's chat sees them under the read-only
``project/`` prefix. One row per document: display name, safe file name in
``data/projects/<slug>/context/docs/``, folder of the extracted text in
``context/derived/docs/``, size, ``sha256`` (no duplicates in a project),
extraction ``status`` (``processing`` / ``ready`` / ``failed``), page
counts and the progress of a running extraction (``pages_done``). Rows go
with the project (``ON DELETE CASCADE``).

Idempotent: SQLite bootstraps may already have created the table through
``Base.metadata.create_all``; a table created by an early build of this
revision (before ``pages_done``) gets the missing column.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "s7p8v9n047"
down_revision: Union[str, Sequence[str], None] = "r6o7u8m046"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "project_documents"
IX_PROJECT = "ix_project_documents_project_id"


def upgrade() -> None:
    bind = op.get_bind()
    if TABLE in set(sa.inspect(bind).get_table_names()):
        cols = {c["name"] for c in sa.inspect(bind).get_columns(TABLE)}
        if "pages_done" not in cols:
            op.add_column(TABLE, sa.Column("pages_done", sa.Integer(), nullable=True))
        return
    op.create_table(
        TABLE,
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column(
            "project_id",
            sa.Integer(),
            sa.ForeignKey("projects.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("original_name", sa.String(512), nullable=False),
        sa.Column("stored_name", sa.String(255), nullable=False),
        sa.Column("derived_slug", sa.String(128), nullable=False),
        sa.Column("mime", sa.String(128), nullable=True),
        sa.Column("size_bytes", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column(
            "status", sa.String(16), nullable=False, server_default="processing"
        ),
        sa.Column("page_count", sa.Integer(), nullable=True),
        sa.Column("pages_total", sa.Integer(), nullable=True),
        sa.Column("pages_done", sa.Integer(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column(
            "uploaded_by",
            sa.String(64),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "uploaded_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=True,
        ),
        sa.Column("processed_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint(
            "project_id", "stored_name", name="uq_project_doc_stored_name"
        ),
        sa.UniqueConstraint(
            "project_id", "derived_slug", name="uq_project_doc_derived_slug"
        ),
        sa.UniqueConstraint("project_id", "sha256", name="uq_project_doc_sha256"),
    )
    op.create_index(IX_PROJECT, TABLE, ["project_id"])


def downgrade() -> None:
    bind = op.get_bind()
    if TABLE not in set(sa.inspect(bind).get_table_names()):
        return
    op.drop_index(IX_PROJECT, table_name=TABLE)
    op.drop_table(TABLE)
