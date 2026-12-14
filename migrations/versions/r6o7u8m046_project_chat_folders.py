"""Chat folders inside project workspaces: ``chat_folders.project_id``.

Revision ID: r6o7u8m046
Revises: q5n6t7l045

Users can now organise their own chats of a project in folders, exactly like
the folders of their classic chats (one level, no nesting). A folder belongs
to one scope: ``project_id`` NULL = classic chats, otherwise that project.

- ``chat_folders.project_id``: nullable FK to ``projects.id`` (``ON DELETE
  CASCADE``) + index ``ix_chat_folders_project_id``.
- The unique name constraint moves from ``(tenant_id, user_id, name)`` to
  ``(tenant_id, user_id, project_id, name)`` (``uq_chat_folders_scope_name``)
  so the same folder name can exist once per project. NULLs are distinct for
  the DB, the API still refuses duplicate names among project-less folders.

SQLite cannot drop a constraint in place: batch mode rebuilds the table.
Idempotent, because ``src/data/bootstrap.py`` may already have patched a
SQLite database (``Base.metadata.create_all`` + its own table rebuild).
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "r6o7u8m046"
down_revision: Union[str, Sequence[str], None] = "q5n6t7l045"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

OLD_UQ = "uq_chat_folders_tenant_user_name"
NEW_UQ = "uq_chat_folders_scope_name"
FK_NAME = "fk_chat_folders_project_id"
IX_PROJECT = "ix_chat_folders_project_id"


def _columns(bind, table: str) -> set[str]:
    return {c["name"] for c in sa.inspect(bind).get_columns(table)}


def _uniques(bind, table: str) -> set[str]:
    return {u["name"] for u in sa.inspect(bind).get_unique_constraints(table) if u.get("name")}


def _indexes(bind, table: str) -> set[str]:
    return {i["name"] for i in sa.inspect(bind).get_indexes(table)}


def upgrade() -> None:
    bind = op.get_bind()
    if "chat_folders" not in set(sa.inspect(bind).get_table_names()):
        return
    has_col = "project_id" in _columns(bind, "chat_folders")
    uniques = _uniques(bind, "chat_folders")
    needs_swap = OLD_UQ in uniques or NEW_UQ not in uniques

    if not has_col or needs_swap:
        # SQLite rebuilds the table (copy, drop, rename): with foreign keys on,
        # dropping the old table would SET NULL every conversations.folder_id.
        # Save the links first and restore them afterwards.
        sqlite = bind.dialect.name == "sqlite" and "conversations" in set(
            sa.inspect(bind).get_table_names()
        )
        if sqlite:
            bind.execute(sa.text("DROP TABLE IF EXISTS temp._chat_folder_links"))
            bind.execute(
                sa.text(
                    "CREATE TEMP TABLE _chat_folder_links AS "
                    "SELECT id, folder_id FROM conversations WHERE folder_id IS NOT NULL"
                )
            )
        # One batch: on SQLite a single table rebuild covers column, FK and
        # constraint swap; on other dialects these are plain ALTERs.
        with op.batch_alter_table("chat_folders") as batch_op:
            if not has_col:
                batch_op.add_column(sa.Column("project_id", sa.Integer(), nullable=True))
                batch_op.create_foreign_key(
                    FK_NAME, "projects", ["project_id"], ["id"], ondelete="CASCADE"
                )
            if OLD_UQ in uniques:
                batch_op.drop_constraint(OLD_UQ, type_="unique")
            if NEW_UQ not in uniques:
                batch_op.create_unique_constraint(
                    NEW_UQ, ["tenant_id", "user_id", "project_id", "name"]
                )
        if sqlite:
            bind.execute(
                sa.text(
                    "UPDATE conversations SET folder_id = "
                    "(SELECT l.folder_id FROM temp._chat_folder_links l "
                    "WHERE l.id = conversations.id) "
                    "WHERE id IN (SELECT id FROM temp._chat_folder_links)"
                )
            )
            bind.execute(sa.text("DROP TABLE temp._chat_folder_links"))

    if IX_PROJECT not in _indexes(bind, "chat_folders"):
        op.create_index(IX_PROJECT, "chat_folders", ["project_id"], unique=False)


def downgrade() -> None:
    bind = op.get_bind()
    if "chat_folders" not in set(sa.inspect(bind).get_table_names()):
        return
    if "project_id" not in _columns(bind, "chat_folders"):
        return
    # Project folders cannot exist without the column: release their chats
    # and drop them before restoring the old (project-less) uniqueness.
    bind.execute(
        sa.text(
            "UPDATE conversations SET folder_id = NULL WHERE folder_id IN "
            "(SELECT id FROM chat_folders WHERE project_id IS NOT NULL)"
        )
    )
    bind.execute(sa.text("DELETE FROM chat_folders WHERE project_id IS NOT NULL"))
    if IX_PROJECT in _indexes(bind, "chat_folders"):
        op.drop_index(IX_PROJECT, table_name="chat_folders")
    uniques = _uniques(bind, "chat_folders")
    with op.batch_alter_table("chat_folders") as batch_op:
        if NEW_UQ in uniques:
            batch_op.drop_constraint(NEW_UQ, type_="unique")
        batch_op.drop_column("project_id")
        batch_op.create_unique_constraint(OLD_UQ, ["tenant_id", "user_id", "name"])
