"""Merge revision: admin RBAC / granular permissions + main.

Revision ID: p4m5s6k044
Revises: o3l4r5j043, k9m0g1p040

No schema change. The admin-rbac branch (``j8g9m0e038`` -> ... ->
``o3l4r5j043``: private profiles, group allow/deny rules, members_can_edit,
managed resources) and ``main`` (``k9m0g1p040``, which already joined user
groups with subagent conversations) both descend from ``j8g9m0e038``, which
left Alembic with two heads and made ``alembic upgrade head`` fail at startup
("Multiple heads are present"). A merge revision (instead of re-parenting one
side) keeps every database upgradable whichever of the two heads it was
stamped at.
"""

from typing import Sequence, Union


revision: str = "p4m5s6k044"
down_revision: Union[str, Sequence[str], None] = ("o3l4r5j043", "k9m0g1p040")
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """No-op: this revision only joins the two migration branches."""


def downgrade() -> None:
    """No-op: downgrading splits back into the two parent heads."""
