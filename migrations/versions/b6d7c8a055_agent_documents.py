"""Knowledge documents of global agents: table ``agent_documents``.

Revision ID: b6d7c8a055
Revises: z4w5c6u054

An admin uploads documents to a global agent (profile) from admin-ui →
Agents → Documents; every chat that uses the agent reads them under the
read-only ``agent/`` prefix. One row per document, same shape as
``project_documents``: display name, safe file name in
``config/profiles/<slug>/docs/``, folder of the extracted text in
``config/profiles/<slug>/derived/docs/``, size, ``sha256`` (no duplicates
per agent), extraction ``status`` and page counts / progress. Profiles are
YAML files, not rows, so ``profile_slug`` has no foreign key: deleting an
agent deletes its rows through ``src/agent_documents.py``.

Idempotent: SQLite bootstraps may already have created the table through
``Base.metadata.create_all``.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "b6d7c8a055"
down_revision: Union[str, Sequence[str], None] = "z4w5c6u054"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "agent_documents"
IX_PROFILE = "ix_agent_documents_profile_slug"


def upgrade() -> None:
    bind = op.get_bind()
    if TABLE in set(sa.inspect(bind).get_table_names()):
        return
    op.create_table(
        TABLE,
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("profile_slug", sa.String(128), nullable=False),
        sa.Column("original_name", sa.String(512), nullable=False),
        sa.Column("stored_name", sa.String(255), nullable=False),
        sa.Column("derived_slug", sa.String(128), nullable=False),
        sa.Column("mime", sa.String(128), nullable=True),
        sa.Column("size_bytes", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="processing"),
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
            "profile_slug", "stored_name", name="uq_agent_doc_stored_name"
        ),
        sa.UniqueConstraint(
            "profile_slug", "derived_slug", name="uq_agent_doc_derived_slug"
        ),
        sa.UniqueConstraint("profile_slug", "sha256", name="uq_agent_doc_sha256"),
    )
    op.create_index(IX_PROFILE, TABLE, ["profile_slug"])


def downgrade() -> None:
    bind = op.get_bind()
    if TABLE not in set(sa.inspect(bind).get_table_names()):
        return
    op.drop_index(IX_PROFILE, table_name=TABLE)
    op.drop_table(TABLE)
