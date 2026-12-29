"""Dataset visibility flag for original documents (show_original_documents).

Revision ID: f3o4r5i068
Revises: e2t3s4m067
Create Date: 2026-12-28
"""

from alembic import op
import sqlalchemy as sa

revision = "f3o4r5i068"
down_revision = "e2t3s4m067"
branch_labels = None
depends_on = None


def _columns(bind) -> set[str]:
    if "datasets" not in set(sa.inspect(bind).get_table_names()):
        return set()
    return {c["name"] for c in sa.inspect(bind).get_columns("datasets")}


def upgrade() -> None:
    # Bootstraps running Base.metadata.create_all() already create the new
    # column before Alembic reaches this revision: adding it again fails with
    # "duplicate column name". Make the upgrade idempotent.
    bind = op.get_bind()
    if "datasets" not in set(sa.inspect(bind).get_table_names()):
        return
    if "show_original_documents" not in _columns(bind):
        op.add_column(
            "datasets",
            sa.Column(
                "show_original_documents",
                sa.Boolean(),
                nullable=False,
                server_default=sa.true(),
            ),
        )


def downgrade() -> None:
    bind = op.get_bind()
    if "show_original_documents" in _columns(bind):
        op.drop_column("datasets", "show_original_documents")
