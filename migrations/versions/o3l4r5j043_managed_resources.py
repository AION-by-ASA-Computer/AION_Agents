"""Table ``managed_resources`` (access control Phase 6, granular admin permissions).

Revision ID: o3l4r5j043
Revises: n2k3q4i042

Records who created a profile or a skill from the admin panel, so a user
holding the ``profiles`` / ``skills`` admin permission keeps managing the
items they created even when no group allows them yet
(``src/access/manage.py``). Idempotent: SQLite bootstraps may already have
created the table (``Base.metadata.create_all``).
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "o3l4r5j043"
down_revision: Union[str, Sequence[str], None] = "n2k3q4i042"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    if "managed_resources" in set(sa.inspect(bind).get_table_names()):
        return
    op.create_table(
        "managed_resources",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column(
            "tenant_id", sa.String(64), nullable=False, server_default="default"
        ),
        sa.Column("resource_type", sa.String(32), nullable=False),
        sa.Column("resource_id", sa.String(256), nullable=False),
        sa.Column("created_by", sa.String(64), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
        ),
        sa.UniqueConstraint(
            "tenant_id", "resource_type", "resource_id", name="uq_managed_resources"
        ),
    )
    op.create_index(
        "ix_managed_resources_created_by", "managed_resources", ["created_by"]
    )


def downgrade() -> None:
    bind = op.get_bind()
    if "managed_resources" in set(sa.inspect(bind).get_table_names()):
        op.drop_index("ix_managed_resources_created_by", "managed_resources")
        op.drop_table("managed_resources")
