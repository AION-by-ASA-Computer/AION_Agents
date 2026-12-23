"""Device triggers: an agent starts when a device notices something.

Adds ``device_triggers``, ``device_trigger_runs`` and
``device_events.evaluated_at``. Each step is skipped when already done
(``ensure_bootstrap_schema`` builds from the ORM).

Revision ID: k5a6f7b064
Revises: j4f5e6a063
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "k5a6f7b064"
down_revision: Union[str, Sequence[str], None] = "j4f5e6a063"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has_table(table: str) -> bool:
    return table in sa.inspect(op.get_bind()).get_table_names()


def _columns(table: str) -> set:
    return {c["name"] for c in sa.inspect(op.get_bind()).get_columns(table)}


def upgrade() -> None:
    now = sa.func.now()
    if not _has_table("device_triggers"):
        op.create_table(
            "device_triggers",
            sa.Column("id", sa.String(64), primary_key=True),
            sa.Column(
                "tenant_id", sa.String(64), sa.ForeignKey("tenants.id"), nullable=False
            ),
            sa.Column(
                "user_id",
                sa.String(64),
                sa.ForeignKey("users.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("name", sa.String(120), nullable=False),
            sa.Column("enabled", sa.Boolean(), nullable=False),
            sa.Column("agent_slug", sa.String(128), nullable=False),
            sa.Column("port", sa.String(64), nullable=False),
            sa.Column("kind", sa.String(32), nullable=False),
            sa.Column("params", sa.Text(), nullable=False),
            sa.Column("schedule", sa.Text()),
            sa.Column("check_text", sa.String(300)),
            sa.Column("instructions", sa.Text(), nullable=False),
            sa.Column("deliver", sa.Text(), nullable=False),
            sa.Column("may_speak", sa.Boolean(), nullable=False),
            sa.Column("session_mode", sa.String(8), nullable=False),
            sa.Column("session_id", sa.String(64)),
            sa.Column("session_day", sa.String(10)),
            sa.Column("cooldown_sec", sa.Integer(), nullable=False),
            sa.Column("max_runs_per_hour", sa.Integer(), nullable=False),
            sa.Column("pause_reason", sa.String(32)),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=now),
            sa.Column("updated_at", sa.DateTime(timezone=True), server_default=now),
        )
        op.create_index("ix_device_triggers_user_id", "device_triggers", ["user_id"])
    if not _has_table("device_trigger_runs"):
        op.create_table(
            "device_trigger_runs",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column(
                "trigger_id",
                sa.String(64),
                sa.ForeignKey("device_triggers.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("event_row_id", sa.Integer()),
            sa.Column("outcome", sa.String(16), nullable=False),
            sa.Column("reason", sa.String(64)),
            sa.Column("is_test", sa.Boolean(), nullable=False),
            sa.Column("merged_count", sa.Integer(), nullable=False),
            sa.Column("check_answer", sa.Text()),
            sa.Column("media_id", sa.String(64)),
            sa.Column("conversation_id", sa.String(64)),
            sa.Column("error", sa.String(500)),
            sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("finished_at", sa.DateTime(timezone=True)),
        )
        op.create_index(
            "ix_device_trigger_runs_trigger",
            "device_trigger_runs",
            ["trigger_id", "started_at"],
        )
    if "evaluated_at" not in _columns("device_events"):
        op.add_column(
            "device_events", sa.Column("evaluated_at", sa.DateTime(timezone=True))
        )


def downgrade() -> None:
    op.drop_column("device_events", "evaluated_at")
    op.drop_table("device_trigger_runs")
    op.drop_table("device_triggers")
