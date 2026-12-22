"""Which camera a port means, and the "both cameras" choice of a binding.

Adds ``device_ports.facing`` (the designer's hint: front, back or none) and
``device_bindings.both_views`` (the person let a single camera port use both
cameras of their phone). Existing bindings mean "only this camera". Skipped
when ``ensure_bootstrap_schema`` already made the columns from the ORM.

Revision ID: h2d3c4f061
Revises: g1c2b3e060
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "h2d3c4f061"
down_revision: Union[str, Sequence[str], None] = "g1c2b3e060"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _columns(table: str) -> set:
    return {c["name"] for c in sa.inspect(op.get_bind()).get_columns(table)}


def upgrade() -> None:
    if "facing" not in _columns("device_ports"):
        op.add_column("device_ports", sa.Column("facing", sa.String(8)))
    if "both_views" not in _columns("device_bindings"):
        op.add_column(
            "device_bindings",
            sa.Column(
                "both_views", sa.Boolean(), nullable=False, server_default=sa.false()
            ),
        )


def downgrade() -> None:
    for table, column in (
        ("device_ports", "facing"),
        ("device_bindings", "both_views"),
    ):
        if column in _columns(table):
            with op.batch_alter_table(table) as batch:
                batch.drop_column(column)
