"""SQL QueryMemory becomes personal: saved queries keyed by owner + database.

Revision ID: t8q9w0o048
Revises: s7p8v9n047

Phase 4 of ``PLAN_projects_phases.md`` (decision of 2026-12-03): a saved
SQL query belongs to the user who saved it and to the database it ran on,
and is used the same way in classic and project chats. The old drawers per
memory project (``project_id`` + ``user_scope_key`` ``__shared__`` / user)
go away:

- every row loses its project (``project_id`` becomes nullable and NULL);
- ``user_scope_key`` is the owner (sanitised chat identifier). Rows saved in
  a ``per_user`` project already carry it; rows of ``shared`` projects
  (``__shared__``, no author recorded) are **copied to every member** of the
  old project (owner included), skipping a member who already has the same
  query (same fingerprint), then the shared row is removed;
- ``owner_user_id`` is filled with the ``users.id`` of the owner when the
  identifier matches a user;
- ``database_key`` stays NULL (the database of old rows is unknown): the
  search shows such rows on every database until they are saved again;
- unique key ``(project_id, user_scope_key, sql_fingerprint)`` becomes
  ``(tenant_id, user_scope_key, database_key, sql_fingerprint)``, plus an
  index on ``(tenant_id, user_scope_key)``.

Idempotent (safe on SQLite DBs bootstrapped with ``create_all``). Downgrade
restores the old constraint only: the data reshuffle is not reversible
(rows without project are deleted on downgrade, since the old schema needs
one).
"""

from __future__ import annotations

import logging
import re
from typing import Dict, List, Sequence, Set, Tuple, Union

import sqlalchemy as sa
from alembic import op


revision: str = "t8q9w0o048"
down_revision: Union[str, Sequence[str], None] = "s7p8v9n047"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

logger = logging.getLogger("alembic.t8q9w0o048")

TABLE = "cached_sql_queries"
OLD_UQ = "uq_cached_sql_project_scope_fp"
NEW_UQ = "uq_cached_sql_owner_db_fp"
IX_OWNER = "ix_cached_sql_queries_owner"
SHARED = "__shared__"

# Columns copied when a shared row is duplicated for a member.
_COPY_COLS = (
    "tenant_id",
    "user_request",
    "sql_text",
    "sql_fingerprint",
    "embedding_request",
    "embedding_sql",
    "tables_used_json",
    "metadata",
    "is_verified",
    "success_count",
    "failure_count",
    "last_used_at",
    "created_at",
    "updated_at",
)


def _sanitize(raw: str) -> str:
    """Same rule as ``src.identity.sanitize_user_id`` (inlined: migrations must
    not import application code that may change later)."""
    s = re.sub(r"[^a-zA-Z0-9._@-]", "_", (raw or "").strip())
    return s[:128] or "default"


def _members_by_project(bind) -> Dict[int, List[Tuple[str, str]]]:
    """``project_id -> [(identifier, users.id)]`` for members and owners."""
    out: Dict[int, List[Tuple[str, str]]] = {}
    rows = bind.execute(
        sa.text(
            "SELECT pm.project_id, u.identifier, u.id FROM project_members pm "
            "JOIN users u ON u.id = pm.user_id"
        )
    ).fetchall()
    owners = bind.execute(
        sa.text(
            "SELECT p.id, u.identifier, u.id FROM projects p "
            "JOIN users u ON u.id = p.owner_user_id"
        )
    ).fetchall()
    for pid, ident, uid in list(rows) + list(owners):
        lst = out.setdefault(int(pid), [])
        if all(existing[1] != uid for existing in lst):
            lst.append((_sanitize(ident), uid))
    return out


def _user_row_ids(bind) -> Dict[Tuple[str, str], str]:
    """``(tenant_id, sanitised identifier) -> users.id``."""
    rows = bind.execute(sa.text("SELECT tenant_id, identifier, id FROM users")).fetchall()
    return {(t, _sanitize(i)): uid for t, i, uid in rows}


def _migrate_rows(bind) -> None:
    """Copy shared rows to members, detach every row from its project."""
    has_members = "project_members" in set(sa.inspect(bind).get_table_names())
    members = _members_by_project(bind) if has_members else {}
    row_ids = _user_row_ids(bind)
    # Existing personal keys, to avoid duplicates when copying shared rows.
    taken: Set[Tuple[str, str, str]] = {
        (t, k, fp)
        for t, k, fp in bind.execute(
            sa.text(
                f"SELECT tenant_id, user_scope_key, sql_fingerprint FROM {TABLE} "
                "WHERE user_scope_key <> :s"
            ),
            {"s": SHARED},
        ).fetchall()
    }
    cols = ", ".join(_COPY_COLS)
    shared = bind.execute(
        sa.text(f"SELECT id, project_id, {cols} FROM {TABLE} WHERE user_scope_key = :s"),
        {"s": SHARED},
    ).fetchall()
    copied = 0
    for row in shared:
        data = dict(zip(("id", "project_id") + _COPY_COLS, row))
        for ident, uid in members.get(int(data["project_id"] or 0), []):
            key = (data["tenant_id"], ident, data["sql_fingerprint"])
            if key in taken:
                continue
            taken.add(key)
            values = {c: data[c] for c in _COPY_COLS}
            values.update(user_id=ident, user_scope_key=ident, owner_user_id=uid)
            names = ", ".join(values)
            params = ", ".join(f":{k}" for k in values)
            bind.execute(sa.text(f"INSERT INTO {TABLE} ({names}) VALUES ({params})"), values)
            copied += 1
        bind.execute(sa.text(f"DELETE FROM {TABLE} WHERE id = :i"), {"i": data["id"]})
    if shared:
        logger.info(
            "personal SQL queries: %d shared rows copied as %d personal rows",
            len(shared),
            copied,
        )
    # Personal rows: owner = user_scope_key; resolve users.id; drop project.
    personal = bind.execute(
        sa.text(f"SELECT id, tenant_id, user_scope_key, owner_user_id FROM {TABLE}")
    ).fetchall()
    for rid, tenant, owner, owner_uid in personal:
        uid = owner_uid or row_ids.get((tenant, owner))
        bind.execute(
            sa.text(
                f"UPDATE {TABLE} SET project_id = NULL, user_id = :o, "
                "owner_user_id = :u WHERE id = :i"
            ),
            {"o": owner, "u": uid, "i": rid},
        )


def upgrade() -> None:
    bind = op.get_bind()
    insp = sa.inspect(bind)
    if TABLE not in set(insp.get_table_names()):
        return
    uqs = {u["name"] for u in insp.get_unique_constraints(TABLE)}
    nullable = next(
        (c["nullable"] for c in insp.get_columns(TABLE) if c["name"] == "project_id"),
        True,
    )
    # 1. Schema first, so rows can lose their project: nullable project_id,
    #    old unique key removed (batch mode rebuilds the table on SQLite).
    if not nullable or OLD_UQ in uqs:
        with op.batch_alter_table(TABLE, recreate="auto") as batch:
            if OLD_UQ in uqs:
                batch.drop_constraint(OLD_UQ, type_="unique")
            if not nullable:
                batch.alter_column(
                    "project_id", existing_type=sa.Integer(), nullable=True
                )
    # 2. Data.
    _migrate_rows(bind)
    # 3. New unique key and owner index.
    insp = sa.inspect(bind)
    uqs = {u["name"] for u in insp.get_unique_constraints(TABLE)}
    indexes = {i["name"] for i in insp.get_indexes(TABLE)}
    if NEW_UQ not in uqs:
        with op.batch_alter_table(TABLE, recreate="auto") as batch:
            batch.create_unique_constraint(
                NEW_UQ, ["tenant_id", "user_scope_key", "database_key", "sql_fingerprint"]
            )
    if IX_OWNER not in indexes:
        op.create_index(IX_OWNER, TABLE, ["tenant_id", "user_scope_key"])


def downgrade() -> None:
    bind = op.get_bind()
    insp = sa.inspect(bind)
    if TABLE not in set(insp.get_table_names()):
        return
    uqs = {u["name"] for u in insp.get_unique_constraints(TABLE)}
    indexes = {i["name"] for i in insp.get_indexes(TABLE)}
    if IX_OWNER in indexes:
        op.drop_index(IX_OWNER, table_name=TABLE)
    # The old schema requires a project: personal rows cannot be kept.
    bind.execute(sa.text(f"DELETE FROM {TABLE} WHERE project_id IS NULL"))
    with op.batch_alter_table(TABLE, recreate="auto") as batch:
        if NEW_UQ in uqs:
            batch.drop_constraint(NEW_UQ, type_="unique")
        batch.alter_column("project_id", existing_type=sa.Integer(), nullable=False)
        if OLD_UQ not in uqs:
            batch.create_unique_constraint(
                OLD_UQ, ["project_id", "user_scope_key", "sql_fingerprint"]
            )
