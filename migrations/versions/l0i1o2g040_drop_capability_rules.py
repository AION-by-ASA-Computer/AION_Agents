"""Drop the ``capability`` access rules (access control, Phase 5 follow-up).

Revision ID: l0i1o2g040
Revises: k9h0n1f039

The rule type ``capability`` (admin-ui tab "Funzioni": private profiles,
admin panel access, Telegram, WhatsApp, API keys) was removed: private
profiles are always allowed, the admin panel opens only with an admin area,
API keys are a setting of the user account. Leftover rows would be loaded
by ``src/access/principal.py`` for nothing, so they are deleted. Not
reversible: the rules were switches that no longer exist.
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "l0i1o2g040"
down_revision: Union[str, Sequence[str], None] = "k9h0n1f039"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    # Fresh databases may not have the table yet (bootstrap creates it later).
    if "access_grants" not in set(sa.inspect(bind).get_table_names()):
        return
    op.execute(sa.text("DELETE FROM access_grants WHERE resource_type = 'capability'"))


def downgrade() -> None:
    # Nothing to restore: the deleted rules have no meaning any more.
    pass
