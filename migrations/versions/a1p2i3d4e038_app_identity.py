"""App identity (issue #197): ``app_identity_apps`` registry of third-party apps.

Each row holds the app's own credential hash, its allowed scopes/profiles/groups
and revocation state. Idempotent (the table may already exist when
``ensure_bootstrap_schema``/``create_all`` ran first).

This revision also merges the two heads that existed on ``main`` (SMB servers
and the charts/service-accounts merge point), so ``alembic upgrade head`` has a
single target again.

Revision ID: a1p2i3d4e038
Revises: f3a4b5c034, h6m7r8g036
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "a1p2i3d4e038"
down_revision: Union[str, Sequence[str], None] = ("f3a4b5c034", "h6m7r8g036")
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_TABLE = "app_identity_apps"


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if _TABLE in inspector.get_table_names():
        return
    op.create_table(
        _TABLE,
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("tenant_id", sa.String(64), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("slug", sa.String(64), nullable=False),
        sa.Column("name", sa.String(256), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("token_prefix", sa.String(16), nullable=False),
        sa.Column("token_hash", sa.String(128), nullable=False),
        sa.Column("token_version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("allowed_scopes", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("allowed_profiles", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("allowed_groups", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("created_by", sa.String(256), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("rotated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("disabled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("tenant_id", "slug", name="uq_app_identity_tenant_slug"),
    )
    op.create_index("ux_app_identity_token_hash", _TABLE, ["token_hash"], unique=True)


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if _TABLE in inspector.get_table_names():
        op.drop_table(_TABLE)
