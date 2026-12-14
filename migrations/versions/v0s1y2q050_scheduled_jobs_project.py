"""Automations inside project workspaces: ``scheduled_jobs.project_id``.

Revision ID: v0s1y2q050
Revises: u9r0x1p049

Phase 5 of ``PLAN_projects_phases.md``. A scheduled job is either personal
(``project_id`` NULL: sidebar "Automazioni", personal memory and SQL queries)
or belongs to one project workspace: its runs are chats of that project
(``data/projects/<slug>/sessions/``) with the project context. The job stays
private to its creator in both cases.

- ``scheduled_jobs.project_id``: nullable FK to ``projects.id``
  (``ON DELETE CASCADE``: deleting a project deletes its jobs) + index
  ``ix_scheduled_jobs_project_id``;
- ``scheduled_jobs.pause_reason`` (VARCHAR 64, nullable): stable code set when
  the system pauses a job (e.g. ``project_access_lost``), shown by chat-ui.

The legacy ``sql_query_project`` slug is **not** converted: it has been
ignored since phase 4 (jobs are personal) and is dropped with the migration of
the legacy projects (phase 6).

Idempotent: ``src/data/bootstrap.py`` may already have added the columns on
SQLite (``ALTER TABLE ... ADD COLUMN``, allowed with a FK whose default is
NULL), so no table rebuild is needed there either.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "v0s1y2q050"
down_revision: Union[str, Sequence[str], None] = "u9r0x1p049"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "scheduled_jobs"
FK_NAME = "fk_scheduled_jobs_project_id"
IX_PROJECT = "ix_scheduled_jobs_project_id"


def _columns(bind) -> set[str]:
    return {c["name"] for c in sa.inspect(bind).get_columns(TABLE)}


def _indexes(bind) -> set[str]:
    return {i["name"] for i in sa.inspect(bind).get_indexes(TABLE)}


def upgrade() -> None:
    bind = op.get_bind()
    if TABLE not in set(sa.inspect(bind).get_table_names()):
        return
    cols = _columns(bind)
    if "project_id" not in cols:
        if bind.dialect.name == "sqlite":
            # Plain ADD COLUMN with an inline REFERENCES: SQLite accepts it
            # (NULL default) and it avoids a batch rebuild of the table, which
            # would cascade-delete the runs of every job with FKs on.
            bind.execute(
                sa.text(
                    f"ALTER TABLE {TABLE} ADD COLUMN project_id INTEGER "
                    "REFERENCES projects(id) ON DELETE CASCADE"
                )
            )
        else:
            op.add_column(TABLE, sa.Column("project_id", sa.Integer(), nullable=True))
            op.create_foreign_key(
                FK_NAME, TABLE, "projects", ["project_id"], ["id"], ondelete="CASCADE"
            )
    if "pause_reason" not in cols:
        op.add_column(TABLE, sa.Column("pause_reason", sa.String(64), nullable=True))
    if IX_PROJECT not in _indexes(bind):
        op.create_index(IX_PROJECT, TABLE, ["project_id"], unique=False)


def downgrade() -> None:
    bind = op.get_bind()
    if TABLE not in set(sa.inspect(bind).get_table_names()):
        return
    # Project jobs cannot exist without the column: delete them first, so a
    # downgraded install does not turn them into personal jobs silently.
    cols = _columns(bind)
    if "project_id" in cols:
        bind.execute(sa.text(f"DELETE FROM {TABLE} WHERE project_id IS NOT NULL"))
    if IX_PROJECT in _indexes(bind):
        op.drop_index(IX_PROJECT, table_name=TABLE)
    if bind.dialect.name != "sqlite" and "project_id" in cols:
        op.drop_constraint(FK_NAME, TABLE, type_="foreignkey")
    with op.batch_alter_table(TABLE) as batch:
        if "pause_reason" in cols:
            batch.drop_column("pause_reason")
        if "project_id" in cols:
            batch.drop_column("project_id")
