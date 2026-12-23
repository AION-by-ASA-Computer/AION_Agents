"""Chat sharing and real-time collaboration in project workspaces.

Revision ID: c0h1a2t3s065
Revises: e9a0f1c058

Adds:

- ``conversations.visibility`` (``private`` default / ``project``),
  ``shared_at``, ``shared_by_user_id`` and ``revision`` (monotonic SSE
  snapshot counter);
- ``messages.author_user_id`` with backfill of existing user messages to the
  conversation owner;
- ``projects.default_chat_visibility`` for new chats of a project;
- ``conversation_share_links`` for revocable public read-only links.

Idempotent: missing tables/columns are skipped so fresh SQLite databases
created by ``create_all`` before this migration can be upgraded safely.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "c0h1a2t3s065"
down_revision: Union[str, None] = "e9a0f1c058"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _tables(bind) -> set[str]:
    return set(sa.inspect(bind).get_table_names())


def _columns(bind, table: str) -> set[str]:
    if table not in _tables(bind):
        return set()
    return {c["name"] for c in sa.inspect(bind).get_columns(table)}


def _add_columns(table: str, cols) -> None:
    bind = op.get_bind()
    existing = _columns(bind, table)
    for name, factory in cols:
        if name not in existing:
            op.add_column(table, factory())


def _drop_columns(table: str, names) -> None:
    bind = op.get_bind()
    existing = _columns(bind, table)
    to_drop = [n for n in names if n in existing]
    if not to_drop:
        return
    with op.batch_alter_table(table) as batch:
        for n in to_drop:
            batch.drop_column(n)


_SHARE_LINKS = [
    ("id", lambda: sa.Column("id", sa.String(64), primary_key=True)),
    (
        "conversation_id",
        lambda: sa.Column(
            "conversation_id",
            sa.String(64),
            sa.ForeignKey("conversations.id", ondelete="CASCADE"),
            nullable=False,
        ),
    ),
    (
        "tenant_id",
        lambda: sa.Column(
            "tenant_id", sa.String(64), nullable=False, server_default="default"
        ),
    ),
    (
        "created_by_user_id",
        lambda: sa.Column("created_by_user_id", sa.String(256), nullable=False),
    ),
    (
        "created_at",
        lambda: sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now()
        ),
    ),
    (
        "expires_at",
        lambda: sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
    ),
    (
        "revoked_at",
        lambda: sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
    ),
    (
        "include_files",
        lambda: sa.Column(
            "include_files", sa.Boolean(), nullable=False, server_default="0"
        ),
    ),
]


def upgrade() -> None:
    bind = op.get_bind()
    tables = _tables(bind)
    if "conversations" in tables:
        _add_columns(
            "conversations",
            [
                (
                    "visibility",
                    lambda: sa.Column(
                        "visibility",
                        sa.String(16),
                        nullable=False,
                        server_default="private",
                    ),
                ),
                (
                    "shared_at",
                    lambda: sa.Column(
                        "shared_at", sa.DateTime(timezone=True), nullable=True
                    ),
                ),
                (
                    "shared_by_user_id",
                    lambda: sa.Column(
                        "shared_by_user_id", sa.String(256), nullable=True
                    ),
                ),
                (
                    "revision",
                    lambda: sa.Column(
                        "revision", sa.Integer(), nullable=False, server_default="0"
                    ),
                ),
            ],
        )
        op.create_index(
            "ix_conversations_project_visibility",
            "conversations",
            ["project_id", "visibility"],
            unique=False,
            if_not_exists=True,
        )
    if "messages" in tables:
        _add_columns(
            "messages",
            [
                (
                    "author_user_id",
                    lambda: sa.Column("author_user_id", sa.String(256), nullable=True),
                ),
            ],
        )
        op.create_index(
            "ix_messages_author_user_id",
            "messages",
            ["author_user_id"],
            unique=False,
            if_not_exists=True,
        )
        # Backfill: before collaboration every user message belonged to the
        # conversation owner. Only rows still NULL are touched (idempotent).
        bind.execute(
            sa.text(
                """
                UPDATE messages
                SET author_user_id = (
                    SELECT conversations.user_id
                    FROM conversations
                    WHERE conversations.id = messages.conversation_id
                )
                WHERE author_user_id IS NULL AND role = 'user'
                """
            )
        )
    if "projects" in tables:
        _add_columns(
            "projects",
            [
                (
                    "default_chat_visibility",
                    lambda: sa.Column(
                        "default_chat_visibility",
                        sa.String(16),
                        nullable=False,
                        server_default="private",
                    ),
                ),
            ],
        )
    if "conversations" in tables and "conversation_share_links" not in tables:
        op.create_table(
            "conversation_share_links",
            *[factory() for _, factory in _SHARE_LINKS],
        )
    if "conversation_share_links" in _tables(bind):
        op.create_index(
            "ix_conversation_share_links_conversation_id",
            "conversation_share_links",
            ["conversation_id"],
            unique=False,
            if_not_exists=True,
        )
        op.create_index(
            "ix_conversation_share_links_conv_created",
            "conversation_share_links",
            ["conversation_id", "created_at"],
            unique=False,
            if_not_exists=True,
        )


def downgrade() -> None:
    bind = op.get_bind()
    tables = _tables(bind)
    if "conversation_share_links" in tables:
        op.drop_table("conversation_share_links")
    if "messages" in tables:
        _drop_columns("messages", ["author_user_id"])
    if "projects" in tables:
        _drop_columns("projects", ["default_chat_visibility"])
    if "conversations" in tables:
        try:
            op.drop_index(
                "ix_conversations_project_visibility", table_name="conversations"
            )
        except Exception:
            pass
        _drop_columns(
            "conversations",
            ["visibility", "shared_at", "shared_by_user_id", "revision"],
        )
