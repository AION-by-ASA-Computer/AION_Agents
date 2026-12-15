"""Audit chain: sealed genesis key (``audit_chain_state.genesis_sealed``).

Revision ID: d8f9e0c057
Revises: c7e8d9b056

The genesis key ``K0`` of the chain is no longer kept in clear: it is encrypted
with AION's public key (shipped in ``src/audit_chain/keys/``) and only the
envelope is stored. New columns: ``genesis_sealed`` (envelope JSON),
``sealed_key_id`` (fingerprint of the public key that sealed it, ``SHA256:...``)
and ``sealed_at``. Existing chains are sealed by the application at the next
start (``store.seal_pending_genesis``), which then clears ``genesis_key``: the
migration cannot do it because it has no crypto code.

Idempotent: SQLite bootstraps may already have added the columns
(``src/data/bootstrap.py``). See ``docs/security/audit-chain.md``.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "d8f9e0c057"
down_revision: Union[str, Sequence[str], None] = "c7e8d9b056"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_COLUMNS = (
    sa.Column("genesis_sealed", sa.Text(), nullable=True),
    sa.Column("sealed_key_id", sa.String(80), nullable=True),
    sa.Column("sealed_at", sa.String(40), nullable=True),
)


def upgrade() -> None:
    existing = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("audit_chain_state")}
    for col in _COLUMNS:
        if col.name not in existing:
            op.add_column("audit_chain_state", col.copy())


def downgrade() -> None:
    with op.batch_alter_table("audit_chain_state") as batch:
        for col in reversed(_COLUMNS):
            batch.drop_column(col.name)
