"""The speech engine moves from the device to the agent's port.

Adds ``device_ports.speech`` (JSON, NULL = the default of the port's kind) and
removes what ``i3e4d5f062`` added: the ``speech_engines`` catalogue,
``devices.speech_engine`` and ``device_settings.allow_device_stt``. Each step
is skipped when already done (``ensure_bootstrap_schema`` builds from the ORM).

Revision ID: j4f5e6a063
Revises: i3e4d5f062
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "j4f5e6a063"
down_revision: Union[str, Sequence[str], None] = "i3e4d5f062"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _columns(table: str) -> set:
    return {c["name"] for c in sa.inspect(op.get_bind()).get_columns(table)}


def _has_table(table: str) -> bool:
    return table in sa.inspect(op.get_bind()).get_table_names()


def upgrade() -> None:
    if "speech" not in _columns("device_ports"):
        op.add_column("device_ports", sa.Column("speech", sa.Text()))
    if "speech_engine" in _columns("devices"):
        op.drop_column("devices", "speech_engine")
    if "allow_device_stt" in _columns("device_settings"):
        op.drop_column("device_settings", "allow_device_stt")
    if _has_table("speech_engines"):
        op.drop_table("speech_engines")


def downgrade() -> None:
    op.drop_column("device_ports", "speech")
    # The previous revision's upgrade recreates what is missing.
    op.add_column("devices", sa.Column("speech_engine", sa.String(64)))
    op.add_column(
        "device_settings",
        sa.Column(
            "allow_device_stt", sa.Boolean(), nullable=False, server_default=sa.true()
        ),
    )
    op.create_table(
        "speech_engines",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column(
            "tenant_id", sa.String(64), sa.ForeignKey("tenants.id"), nullable=False
        ),
        sa.Column("kind", sa.String(8), nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("base_url", sa.String(500), nullable=False),
        sa.Column("api_key_encrypted", sa.Text()),
        sa.Column("model", sa.String(200)),
        sa.Column("voice", sa.String(200)),
        sa.Column("speed", sa.Float()),
        sa.Column("language", sa.String(16)),
        sa.Column("timeout", sa.Integer(), nullable=False, server_default="30"),
        sa.Column(
            "available_to_users",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now()
        ),
    )
    op.create_index("ix_speech_engines_tenant_id", "speech_engines", ["tenant_id"])
