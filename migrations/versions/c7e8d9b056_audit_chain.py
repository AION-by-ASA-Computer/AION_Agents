"""Tamper-evident audit chain: chain columns on ``audit_log``, ``audit_chain_state``, triggers.

Revision ID: c7e8d9b056
Revises: b6d7c8a055

Every audit event is linked to the previous one (``prev_hash`` / ``entry_hash``,
SHA-256 of a canonical form) and signed with an evolving key (``signature``,
``key_index``); ``seq`` is the gap-free position in the chain (unique index).
``occurred_at`` is the hashed timestamp; ``actor_user_id``, ``actor_roles``,
``client_ip`` and ``user_agent`` say who made the change and from where.
``audit_chain_state`` holds the single head row (head seq/hash, current key and,
for now, the genesis key K0). The existing rows are left with ``seq`` NULL: the
first event written by the application starts the chain and links them
(``src/audit_chain/store.py``).

Triggers make ``audit_log`` append-only (no UPDATE of chained rows, no DELETE).
Idempotent: SQLite bootstraps may already have added columns, index, table and
triggers (``src/data/bootstrap.py``). See ``docs/security/audit-chain.md``.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "c7e8d9b056"
down_revision: Union[str, Sequence[str], None] = "b6d7c8a055"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_COLUMNS = (
    sa.Column("seq", sa.Integer(), nullable=True),
    sa.Column("prev_hash", sa.String(64), nullable=True),
    sa.Column("entry_hash", sa.String(64), nullable=True),
    sa.Column("signature", sa.String(64), nullable=True),
    sa.Column("key_index", sa.Integer(), nullable=True),
    sa.Column("chain_version", sa.Integer(), nullable=True),
    sa.Column("occurred_at", sa.String(40), nullable=True),
    sa.Column("actor_user_id", sa.String(64), nullable=True),
    sa.Column("actor_roles", sa.Text(), nullable=True),
    sa.Column("client_ip", sa.String(64), nullable=True),
    sa.Column("user_agent", sa.String(256), nullable=True),
)

# Same statements as ``AUDIT_LOG_SQLITE_TRIGGERS`` in ``src/data/bootstrap.py``
# (copied: migrations do not import application code).
_SQLITE_TRIGGERS = (
    """CREATE TRIGGER IF NOT EXISTS audit_log_no_update BEFORE UPDATE ON audit_log
WHEN OLD.seq IS NOT NULL
BEGIN SELECT RAISE(ABORT, 'audit_log is append-only'); END""",
    """CREATE TRIGGER IF NOT EXISTS audit_log_no_delete BEFORE DELETE ON audit_log
BEGIN SELECT RAISE(ABORT, 'audit_log is append-only'); END""",
)

_PG_FUNCTION = """
CREATE OR REPLACE FUNCTION audit_log_append_only() RETURNS trigger AS $$
BEGIN
    IF TG_OP = 'DELETE' OR OLD.seq IS NOT NULL THEN
        RAISE EXCEPTION 'audit_log is append-only';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql
"""


def upgrade() -> None:
    bind = op.get_bind()
    insp = sa.inspect(bind)
    existing = {c["name"] for c in insp.get_columns("audit_log")}
    for col in _COLUMNS:
        if col.name not in existing:
            op.add_column("audit_log", col.copy())
    if "ux_audit_log_seq" not in {ix["name"] for ix in insp.get_indexes("audit_log")}:
        op.create_index("ux_audit_log_seq", "audit_log", ["seq"], unique=True)
    if "audit_chain_state" not in set(insp.get_table_names()):
        op.create_table(
            "audit_chain_state",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("head_seq", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("head_hash", sa.String(64), nullable=False),
            sa.Column("current_key", sa.String(64), nullable=False),
            sa.Column("genesis_key", sa.String(64), nullable=True),
            sa.Column("chain_version", sa.Integer(), nullable=False),
            sa.Column("started_at", sa.String(40), nullable=False),
            sa.Column("last_verified_at", sa.String(40), nullable=True),
            sa.Column("last_verify_result", sa.Text(), nullable=True),
        )
    if bind.dialect.name == "sqlite":
        for stmt in _SQLITE_TRIGGERS:
            op.execute(stmt)
    elif bind.dialect.name == "postgresql":
        op.execute(_PG_FUNCTION)
        op.execute("DROP TRIGGER IF EXISTS audit_log_append_only ON audit_log")
        op.execute(
            "CREATE TRIGGER audit_log_append_only BEFORE UPDATE OR DELETE ON audit_log "
            "FOR EACH ROW EXECUTE FUNCTION audit_log_append_only()"
        )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "sqlite":
        op.execute("DROP TRIGGER IF EXISTS audit_log_no_update")
        op.execute("DROP TRIGGER IF EXISTS audit_log_no_delete")
    elif bind.dialect.name == "postgresql":
        op.execute("DROP TRIGGER IF EXISTS audit_log_append_only ON audit_log")
        op.execute("DROP FUNCTION IF EXISTS audit_log_append_only()")
    op.drop_table("audit_chain_state")
    op.drop_index("ux_audit_log_seq", table_name="audit_log")
    with op.batch_alter_table("audit_log") as batch:
        for col in reversed(_COLUMNS):
            batch.drop_column(col.name)
