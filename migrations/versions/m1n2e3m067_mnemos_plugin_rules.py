"""Access rules of the plugin ``aion`` copied to the new plugin ``mnemos``.

Revision ID: m1n2e3m067
Revises: l0o1o2k066

The long-term memory was a part of the plugin AION and is now a plugin of its own
(AION Mnemos). A rule on ``aion`` also decided about the memory: without a copy,
the people allowed to use AION would lose it, and those denied would get it from
another group. Every group or user with a rule on ``aion`` gets the same rule on
``mnemos``, unless one is already there. Rules on the single parts (older
installations) name the parts, not the plugin, and need nothing.

Idempotent. The downgrade changes nothing: older versions ignore rules on plugins
they do not have, and a copied rule cannot be told from one set by the admin.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "m1n2e3m067"
down_revision: Union[str, Sequence[str], None] = "l0o1o2k066"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    if "access_grants" not in set(sa.inspect(bind).get_table_names()):
        return
    bind.execute(
        sa.text(
            "INSERT INTO access_grants (tenant_id, subject_type, subject_id, "
            "resource_type, resource_id, action, created_by) "
            "SELECT g.tenant_id, g.subject_type, g.subject_id, 'plugin', 'mnemos', "
            "g.action, g.created_by FROM access_grants g "
            "WHERE g.resource_type = 'plugin' AND g.resource_id = 'aion' "
            "AND NOT EXISTS (SELECT 1 FROM access_grants m "
            "WHERE m.tenant_id = g.tenant_id AND m.subject_type = g.subject_type "
            "AND m.subject_id = g.subject_id AND m.resource_type = 'plugin' "
            "AND m.resource_id = 'mnemos')"
        )
    )


def downgrade() -> None:
    """Nothing to undo (see the module)."""
