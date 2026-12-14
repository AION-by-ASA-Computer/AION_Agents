"""Merge the app-identity and extensions migration heads (no schema change).

Both branches were developed in parallel from the same parent; this revision only
joins them so ``alembic upgrade head`` has a single head.

Revision ID: m2g3h4e045
Revises: a1p2i3d4e038, i7n8o9p037
"""

from typing import Sequence, Union


revision: str = "m2g3h4e045"
down_revision: Union[str, Sequence[str], None] = ("a1p2i3d4e038", "i7n8o9p037")
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
