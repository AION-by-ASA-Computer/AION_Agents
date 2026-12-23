"""Device gateway tables (``docs/devices/``).

Creates ``devices``, ``device_pairing_codes``, ``device_bindings``,
``device_media``, ``device_events`` and ``device_settings``. Each table is
created from the ORM definition and skipped when it already exists, because
``ensure_bootstrap_schema`` may have created it on SQLite
(``src/data/bootstrap.py``).

Revision ID: f0b1a2d059
Revises: e9a0f1c058
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "f0b1a2d059"
down_revision: Union[str, Sequence[str], None] = "e9a0f1c058"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# Parents before children (foreign keys).
_TABLES = (
    "devices",
    "device_pairing_codes",
    "device_bindings",
    "device_media",
    "device_events",
    "device_settings",
)


def upgrade() -> None:
    """Create the missing device tables."""
    from src.data.models import Base

    bind = op.get_bind()
    inspector = sa.inspect(bind)
    for name in _TABLES:
        if not inspector.has_table(name):
            Base.metadata.tables[name].create(bind)


def downgrade() -> None:
    """Drop the device tables."""
    inspector = sa.inspect(op.get_bind())
    for name in reversed(_TABLES):
        if inspector.has_table(name):
            op.drop_table(name)
