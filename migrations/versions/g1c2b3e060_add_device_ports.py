"""Port definitions of agents, and the tenant's personal device settings.

Adds ``device_ports`` and ``device_settings.personal_kinds`` / ``vision_check``,
then backfills a definition for every existing binding: a company binding makes
a ``company`` port; personal bindings make a ``user`` port unless a company
binding has the same name, in which case the personal ones are dropped (a
personal device no longer takes the place of a company one).

Each step is skipped when already done, because ``ensure_bootstrap_schema`` may
have created the table from the ORM on SQLite before this runs.

Revision ID: g1c2b3e060
Revises: f0b1a2d059
"""

import uuid
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "g1c2b3e060"
down_revision: Union[str, Sequence[str], None] = "f0b1a2d059"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_KINDS = ("camera", "microphone", "speaker", "display", "sensor")


def upgrade() -> None:
    """Create the table and columns, then derive ports from bindings."""
    from src.data.models import DEFAULT_PERSONAL_KINDS_JSON, Base

    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not inspector.has_table("device_ports"):
        Base.metadata.tables["device_ports"].create(bind)
    columns = {c["name"] for c in inspector.get_columns("device_settings")}
    if "personal_kinds" not in columns:
        op.add_column(
            "device_settings",
            sa.Column(
                "personal_kinds",
                sa.Text(),
                nullable=False,
                server_default=DEFAULT_PERSONAL_KINDS_JSON,
            ),
        )
    if "vision_check" not in columns:
        op.add_column("device_settings", sa.Column("vision_check", sa.Text()))
    _backfill(bind)


def _backfill(bind) -> None:
    rows = bind.execute(
        sa.text(
            "SELECT b.id, b.tenant_id, b.profile_slug, b.port_name, b.scope, "
            "d.device_class FROM device_bindings b "
            "JOIN devices d ON d.id = b.device_id ORDER BY b.created_at, b.id"
        )
    ).fetchall()
    defined = {
        (r[0], r[1], r[2])
        for r in bind.execute(
            sa.text("SELECT tenant_id, profile_slug, name FROM device_ports")
        )
    }
    ports: dict = {}
    for row in rows:
        ports.setdefault((row[1], row[2], row[3]), []).append(row)
    insert = sa.text(
        "INSERT INTO device_ports (id, tenant_id, profile_slug, name, kind, "
        "provided_by, required, description) VALUES (:id, :tenant, :slug, :name, "
        ":kind, :provided_by, :required, '')"
    )
    drop = sa.text("DELETE FROM device_bindings WHERE id = :id")
    for key, bindings in ports.items():
        if key in defined:
            continue
        company = [b for b in bindings if b[4] == ""]
        kind = (company or bindings)[0][5]
        side = "company" if company else "user"
        for binding in bindings:
            # Wrong side, or another class than the port's: it cannot be kept.
            if (binding[4] == "") != bool(company) or binding[5] != kind:
                bind.execute(drop, {"id": binding[0]})
        if kind not in _KINDS:
            for binding in bindings:
                bind.execute(drop, {"id": binding[0]})
            continue
        bind.execute(
            insert,
            {
                "id": str(uuid.uuid4()),
                "tenant": key[0],
                "slug": key[1],
                "name": key[2],
                "kind": kind,
                "provided_by": side,
                "required": False,
            },
        )


def downgrade() -> None:
    """Drop the definitions and settings columns; bindings stay as they are."""
    inspector = sa.inspect(op.get_bind())
    if inspector.has_table("device_ports"):
        op.drop_table("device_ports")
    columns = {c["name"] for c in inspector.get_columns("device_settings")}
    with op.batch_alter_table("device_settings") as batch:
        for name in ("personal_kinds", "vision_check"):
            if name in columns:
                batch.drop_column(name)
