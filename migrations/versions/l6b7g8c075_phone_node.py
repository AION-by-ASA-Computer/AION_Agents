"""Phones through a company node: the chosen node and who relays whom.

Revision ID: l6b7g8c075
Revises: k5a6f7b064
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "l6b7g8c075"
down_revision: Union[str, None] = "k5a6f7b064"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_COLUMNS = (("devices", "via_node_id"), ("device_settings", "phone_node_id"))


def _has(table: str, column: str) -> bool:
    inspector = sa.inspect(op.get_bind())
    return column in {c["name"] for c in inspector.get_columns(table)}


def upgrade() -> None:
    for table, column in _COLUMNS:
        # Idempotent: a database created from the models already has them.
        if not _has(table, column):
            op.add_column(table, sa.Column(column, sa.String(64), nullable=True))


def downgrade() -> None:
    for table, column in reversed(_COLUMNS):
        if _has(table, column):
            with op.batch_alter_table(table) as batch:
                batch.drop_column(column)
