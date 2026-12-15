"""Group flag ``members_can_edit`` (access control anti-escalation).

Revision ID: n2k3q4i042
Revises: m1j2p3h041

Adds ``user_groups.members_can_edit`` (boolean, default false). When false,
members of the group who hold the "access" admin area can see the group but
cannot change its rules, members or name, so nobody can grant themself
permissions through their own group (``src/access/escalation.py``).
Idempotent: SQLite bootstraps may already have added the column
(``src/data/bootstrap.py``).
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "n2k3q4i042"
down_revision: Union[str, Sequence[str], None] = "m1j2p3h041"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "user_groups" not in set(inspector.get_table_names()):
        return
    columns = {c["name"] for c in inspector.get_columns("user_groups")}
    if "members_can_edit" in columns:
        return
    op.add_column(
        "user_groups",
        sa.Column(
            "members_can_edit",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
    )


def downgrade() -> None:
    bind = op.get_bind()
    columns = {c["name"] for c in sa.inspect(bind).get_columns("user_groups")}
    if "members_can_edit" in columns:
        op.drop_column("user_groups", "members_can_edit")
