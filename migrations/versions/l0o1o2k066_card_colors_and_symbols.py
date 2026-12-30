"""Look of the cards: ``user_profiles.color|symbol``, ``projects.color`` and
``scheduled_jobs.color``.

Revision ID: l0o1o2k066
Revises: c0h1a2t3s065

chat-ui draws agents, projects and automations as coloured cards, with a colour
(and, for agents, a symbol) chosen by the user. The columns hold short ids from
``src/ui_look.py``. They are nullable and no data is written: NULL = never
chosen, chat-ui derives a stable colour, so existing rows need nothing.

Idempotent: ``src/data/bootstrap.py`` may already have added the columns on
SQLite.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "l0o1o2k066"
down_revision: Union[str, Sequence[str], None] = "c0h1a2t3s065"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

COLUMNS = (
    ("user_profiles", "color", 16),
    ("user_profiles", "symbol", 32),
    ("projects", "color", 16),
    ("scheduled_jobs", "color", 16),
)


def _has(bind, table: str, column: str) -> bool | None:
    """Whether the column exists; ``None`` when the table does not."""
    inspector = sa.inspect(bind)
    if table not in set(inspector.get_table_names()):
        return None
    return column in {c["name"] for c in inspector.get_columns(table)}


def upgrade() -> None:
    bind = op.get_bind()
    for table, column, size in COLUMNS:
        if _has(bind, table, column) is False:
            op.add_column(table, sa.Column(column, sa.String(size), nullable=True))


def downgrade() -> None:
    bind = op.get_bind()
    for table, column, _size in reversed(COLUMNS):
        if _has(bind, table, column):
            # batch mode: older SQLite versions cannot DROP COLUMN directly.
            with op.batch_alter_table(table) as batch:
                batch.drop_column(column)
