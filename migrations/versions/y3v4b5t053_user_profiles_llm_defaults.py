"""Per-profile LLM defaults on private profiles: ``user_profiles.llm_provider``
and ``user_profiles.reasoning_level``.

Revision ID: y3v4b5t053
Revises: x2u3a4s052

A profile can name the base model (``llm_providers.slug``) and the reasoning
level (``off|min|medium|max``) its chats start with ("Modelli LLM" section in
admin-ui and in chat-ui → I miei profili). Global profiles keep them in the
YAML (``llm`` block, no schema change); private profiles live in the DB, so
they need two nullable columns. NULL = system default (default provider,
thinking on at ``medium``). See ``src/runtime/profile_llm.py``.

Idempotent: ``src/data/bootstrap.py`` may already have added the columns on
SQLite.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "y3v4b5t053"
down_revision: Union[str, Sequence[str], None] = "x2u3a4s052"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "user_profiles"


def _columns(bind) -> set[str]:
    return {c["name"] for c in sa.inspect(bind).get_columns(TABLE)}


def upgrade() -> None:
    bind = op.get_bind()
    if TABLE not in set(sa.inspect(bind).get_table_names()):
        return
    cols = _columns(bind)
    if "llm_provider" not in cols:
        op.add_column(TABLE, sa.Column("llm_provider", sa.String(128), nullable=True))
    if "reasoning_level" not in cols:
        op.add_column(TABLE, sa.Column("reasoning_level", sa.String(8), nullable=True))


def downgrade() -> None:
    bind = op.get_bind()
    if TABLE not in set(sa.inspect(bind).get_table_names()):
        return
    cols = _columns(bind)
    # batch mode: SQLite cannot DROP COLUMN on older versions without a rebuild.
    with op.batch_alter_table(TABLE) as batch:
        if "reasoning_level" in cols:
            batch.drop_column("reasoning_level")
        if "llm_provider" in cols:
            batch.drop_column("llm_provider")
