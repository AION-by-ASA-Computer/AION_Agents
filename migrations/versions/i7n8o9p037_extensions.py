"""Extension registry and one-time pairing codes (AION Apps and other extensions).

Revision ID: i7n8o9p037
Revises: f3a4b5c034, h6m7r8g036

Also merges the two heads present on main (smb_servers and the
charts/service-accounts merge): ``alembic upgrade head`` needs a single head.
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "i7n8o9p037"
down_revision: Union[str, Sequence[str], None] = ("f3a4b5c034", "h6m7r8g036")
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has(table: str) -> bool:
    return table in sa.inspect(op.get_bind()).get_table_names()


def upgrade() -> None:
    if not _has("extensions"):
        op.create_table(
            "extensions",
            sa.Column("id", sa.String(64), primary_key=True),
            sa.Column(
                "tenant_id", sa.String(64), sa.ForeignKey("tenants.id"), nullable=False
            ),
            sa.Column("slug", sa.String(64), nullable=False),
            sa.Column("name", sa.String(128), nullable=False),
            sa.Column("url", sa.String(512), nullable=False),
            sa.Column("icon", sa.String(64), nullable=True),
            sa.Column(
                "status", sa.String(16), nullable=False, server_default="pending"
            ),
            sa.Column(
                "visible_to", sa.String(16), nullable=False, server_default="admins"
            ),
            sa.Column(
                "service_account_id",
                sa.String(64),
                sa.ForeignKey("users.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("scopes", sa.Text(), nullable=False, server_default="[]"),
            sa.Column("created_by", sa.String(256), nullable=True),
            sa.Column(
                "created_at", sa.DateTime(timezone=True), server_default=sa.func.now()
            ),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("paired_at", sa.DateTime(timezone=True), nullable=True),
        )
        op.create_index(
            "ux_extensions_tenant_slug",
            "extensions",
            ["tenant_id", "slug"],
            unique=True,
        )
    if not _has("extension_pairing_codes"):
        op.create_table(
            "extension_pairing_codes",
            sa.Column("id", sa.String(64), primary_key=True),
            sa.Column(
                "tenant_id", sa.String(64), sa.ForeignKey("tenants.id"), nullable=False
            ),
            sa.Column(
                "extension_id",
                sa.String(64),
                sa.ForeignKey("extensions.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("prefix", sa.String(16), nullable=False),
            sa.Column("code_hash", sa.String(128), nullable=False),
            sa.Column("created_by", sa.String(256), nullable=True),
            sa.Column(
                "created_at", sa.DateTime(timezone=True), server_default=sa.func.now()
            ),
            sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("max_attempts", sa.Integer(), nullable=False, server_default="5"),
            sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        )
        op.create_index(
            "ix_extension_pairing_codes_extension_id",
            "extension_pairing_codes",
            ["extension_id"],
        )
        op.create_index(
            "ux_ext_pairing_prefix", "extension_pairing_codes", ["prefix"], unique=True
        )


def downgrade() -> None:
    if _has("extension_pairing_codes"):
        op.drop_table("extension_pairing_codes")
    if _has("extensions"):
        op.drop_table("extensions")
