"""Merge the device gateway and chat sharing migration branches.

Revision ID: n8d9i0e077
Revises: m7c8h9d076, c0h1a2t3s065

Both branches start from ``e9a0f1c058`` and touch different tables, so this
revision changes nothing: it only gives Alembic a single head again.
"""

from typing import Sequence, Union

revision: str = "n8d9i0e077"
down_revision: Union[str, Sequence[str], None] = ("m7c8h9d076", "c0h1a2t3s065")
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Nothing to change: the two branches are independent."""


def downgrade() -> None:
    """Nothing to change: the two branches are independent."""
