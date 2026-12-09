"""Mnemos notes record their author and agent profile.

Revision ID: u9r0x1p049
Revises: t8q9w0o048

Phase 4 of ``PLAN_projects_phases.md``: the project memory is shared by all
members, so each note shows who produced it (chat identifier of the user
whose turn or request wrote it) and with which agent profile, next to the
chat of origin (``source_session_id``, already present).

- ``ltm_notes.author`` (VARCHAR 256, nullable);
- ``ltm_notes.source_profile`` (VARCHAR 128, nullable).

Older notes keep NULL (unknown author). Idempotent: SQLite DBs may already
have the columns from ``create_all`` or ``ensure_ltm_schema``.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "u9r0x1p049"
down_revision: Union[str, Sequence[str], None] = "t8q9w0o048"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "ltm_notes"
COLUMNS = (
    ("author", sa.String(256)),
    ("source_profile", sa.String(128)),
)


def upgrade() -> None:
    bind = op.get_bind()
    insp = sa.inspect(bind)
    if TABLE not in set(insp.get_table_names()):
        return
    existing = {c["name"] for c in insp.get_columns(TABLE)}
    for name, type_ in COLUMNS:
        if name not in existing:
            op.add_column(TABLE, sa.Column(name, type_, nullable=True))


def downgrade() -> None:
    bind = op.get_bind()
    insp = sa.inspect(bind)
    if TABLE not in set(insp.get_table_names()):
        return
    existing = {c["name"] for c in insp.get_columns(TABLE)}
    with op.batch_alter_table(TABLE) as batch:
        for name, _type in reversed(COLUMNS):
            if name in existing:
                batch.drop_column(name)
