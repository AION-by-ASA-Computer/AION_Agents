"""Merge the datasets and the plugins migration heads.

Both branches were developed from ``c0h1a2t3s065``. A merge revision (instead of
re-pointing one chain) keeps databases that already applied either side valid.

Revision ID: n2p3q4r069
Revises: f3o4r5i068, m1n2e3m067
"""

from __future__ import annotations

from typing import Sequence, Union

revision: str = "n2p3q4r069"
down_revision: Union[str, Sequence[str], None] = ("f3o4r5i068", "m1n2e3m067")
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Nothing to do: the two chains touch different tables and rows."""


def downgrade() -> None:
    """Nothing to do."""
