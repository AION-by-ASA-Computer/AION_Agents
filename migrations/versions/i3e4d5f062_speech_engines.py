"""Speech engines of microphones and speakers.

Adds the catalogue ``speech_engines``, ``devices.speech_engine`` (the choice of
one device, NULL = AION default) and ``device_settings.allow_device_stt``.
Each step is skipped when ``ensure_bootstrap_schema`` already made it from the
ORM.

Revision ID: i3e4d5f062
Revises: h2d3c4f061
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "i3e4d5f062"
down_revision: Union[str, Sequence[str], None] = "h2d3c4f061"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _columns(table: str) -> set:
    return {c["name"] for c in sa.inspect(op.get_bind()).get_columns(table)}


def upgrade() -> None:
    if "speech_engines" not in sa.inspect(op.get_bind()).get_table_names():
        op.create_table(
            "speech_engines",
            sa.Column("id", sa.String(64), primary_key=True),
            sa.Column(
                "tenant_id",
                sa.String(64),
                sa.ForeignKey("tenants.id"),
                nullable=False,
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
            sa.Column(
                "enabled", sa.Boolean(), nullable=False, server_default=sa.true()
            ),
            sa.Column(
                "created_at", sa.DateTime(timezone=True), server_default=sa.func.now()
            ),
        )
        op.create_index("ix_speech_engines_tenant_id", "speech_engines", ["tenant_id"])
    if "speech_engine" not in _columns("devices"):
        op.add_column("devices", sa.Column("speech_engine", sa.String(64)))
    if "allow_device_stt" not in _columns("device_settings"):
        op.add_column(
            "device_settings",
            sa.Column(
                "allow_device_stt",
                sa.Boolean(),
                nullable=False,
                server_default=sa.true(),
            ),
        )


def downgrade() -> None:
    op.drop_column("device_settings", "allow_device_stt")
    op.drop_column("devices", "speech_engine")
    op.drop_table("speech_engines")
