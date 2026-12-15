"""Rescue the Mnemos notes of projects that no longer exist: move them to the
personal memory of the user whose chat produced them.

Revision ID: x2u3a4s052
Revises: w1t2z3r051

Projects phase 6 follow-up. Before the shared workspaces every chat without
an explicit project ran in the legacy shared ``default`` project
(``AION_SQL_QM_DEFAULT_PROJECT``), so every note the extractor classified as
``scope: project`` in an ordinary chat landed in ``project:default``. Those
notes come from the users' own classic chats: they must not be lost when
``w1t2z3r051`` deletes the ``default`` project. The same holds for notes in a
``project:<slug>`` scope whose project row no longer exists (legacy projects
removed before the workspaces, a custom ``AION_SQL_QM_DEFAULT_PROJECT`` that
never had a row). Notes of projects that still exist are untouched: the new
project reads its memory under the same ``project:<slug>`` scope, so they
already are the notes of the migrated project.

For every orphan project note (status ``active``, ``superseded`` or
``archived``; ``archived`` was only ever set on ``project:default`` notes by
an early build of ``w1t2z3r051``, and turns back into ``active``):

- the owner is the ``user_id`` of the conversation in ``source_session_id``
  (the same identifier the chat pipeline uses for the personal scope, then
  sanitised exactly like ``src.memory.mnemos.scope.user_scope``);
- the note moves to ``user:<owner>`` with a new ``seq`` appended after the
  existing ones (``uq_ltm_notes_scope_seq``), keeping its id, so
  ``superseded_by`` chains and embeddings stay valid; ``author`` is filled
  with the owner when empty;
- its FTS row (``ltm_notes_fts``, SQLite) follows the new scope;
- its entity links are re-pointed to an entity of the target scope with the
  same ``canonical_key`` (created when missing), so entity recall keeps
  working;
- notes whose owner cannot be resolved (no source chat, chat deleted) stay
  where they are with status ``archived``: never deleted, but not read.

Digests of the emptied scopes are removed (they summarise ``seq`` ranges of
a scope that no longer holds those notes), and so are its entities left
without notes. Idempotent: a second run finds no active orphan note to move.
The downgrade does not move notes back (the original scope is not recorded).
"""

from __future__ import annotations

import logging
import re
from collections import defaultdict
from typing import Dict, List, Optional, Sequence, Set, Tuple, Union

import sqlalchemy as sa
from alembic import op


revision: str = "x2u3a4s052"
down_revision: Union[str, Sequence[str], None] = "w1t2z3r051"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

logger = logging.getLogger("alembic.runtime.migration")

# Statuses of notes worth rescuing ("archived" only comes from w1t2z3r051).
MOVABLE_STATUSES = ("active", "superseded", "archived")


def _tables(bind) -> Set[str]:
    return set(sa.inspect(bind).get_table_names())


def _columns(bind, table: str) -> Set[str]:
    if table not in _tables(bind):
        return set()
    return {c["name"] for c in sa.inspect(bind).get_columns(table)}


def _sanitize_scope_key(key: Optional[str]) -> str:
    """Copy of ``src.memory.mnemos.scope.sanitize_scope_key`` (a migration must
    not change behaviour if that helper changes later)."""
    s = re.sub(r"[^a-z0-9_\-]", "_", (key or "default").lower())
    s = re.sub(r"_+", "_", s).strip("_")
    return s[:256] or "default"


def _existing_project_keys(bind) -> Set[Tuple[str, str]]:
    """``(tenant, scope_key)`` of the projects that still exist."""
    if "projects" not in _tables(bind):
        return set()
    rows = bind.execute(sa.text("SELECT tenant_id, slug FROM projects")).fetchall()
    return {(tenant or "default", _sanitize_scope_key(slug)) for tenant, slug in rows}


def _orphan_notes(bind) -> List[sa.Row]:
    """Project notes whose project is gone (see module doc), oldest first."""
    alive = _existing_project_keys(bind)
    marks = ", ".join(f":s{i}" for i in range(len(MOVABLE_STATUSES)))
    params = {f"s{i}": st for i, st in enumerate(MOVABLE_STATUSES)}
    rows = bind.execute(
        sa.text(
            "SELECT id, tenant_id, scope_key, seq, status, source_session_id, author "
            "FROM ltm_notes WHERE scope_type = 'project' "
            f"AND status IN ({marks}) ORDER BY tenant_id, scope_key, seq, id"
        ),
        params,
    ).fetchall()
    return [r for r in rows if ((r.tenant_id or "default"), r.scope_key) not in alive]


def _owners(bind, session_ids: Set[str]) -> Dict[str, str]:
    """``conversation id -> user_id`` for the given source chats."""
    if not session_ids or "conversations" not in _tables(bind):
        return {}
    out: Dict[str, str] = {}
    ids = sorted(session_ids)
    # Chunked IN lists: SQLite caps the number of bound parameters.
    for start in range(0, len(ids), 500):
        chunk = ids[start : start + 500]
        params = {f"c{i}": cid for i, cid in enumerate(chunk)}
        marks = ", ".join(f":{k}" for k in params)
        for cid, uid in bind.execute(
            sa.text(f"SELECT id, user_id FROM conversations WHERE id IN ({marks})"),
            params,
        ).fetchall():
            if uid:
                out[cid] = uid
    return out


def _next_seq(bind, tenant: str, scope_type: str, scope_key: str) -> int:
    val = bind.execute(
        sa.text(
            "SELECT COALESCE(MAX(seq), -1) FROM ltm_notes "
            "WHERE tenant_id = :t AND scope_type = :st AND scope_key = :sk"
        ),
        {"t": tenant, "st": scope_type, "sk": scope_key},
    ).scalar_one()
    return int(val) + 1


def _target_entity(bind, tenant: str, user_key: str, src_entity_id: int,
                   cache: Dict[Tuple[str, str, int], Optional[int]]) -> Optional[int]:
    """Entity of ``user:<user_key>`` matching ``src_entity_id`` (same
    ``canonical_key``), created as a copy when the user has none yet."""
    ck = (tenant, user_key, src_entity_id)
    if ck in cache:
        return cache[ck]
    src = bind.execute(
        sa.text(
            "SELECT kind, canonical_key, display_name, aliases_json, first_seen, "
            "last_seen, mention_count FROM ltm_entities WHERE id = :id"
        ),
        {"id": src_entity_id},
    ).first()
    if src is None:
        cache[ck] = None
        return None
    found = bind.execute(
        sa.text(
            "SELECT id FROM ltm_entities WHERE tenant_id = :t AND scope_type = 'user' "
            "AND scope_key = :sk AND canonical_key = :ck"
        ),
        {"t": tenant, "sk": user_key, "ck": src.canonical_key},
    ).first()
    if found is None:
        bind.execute(
            sa.text(
                "INSERT INTO ltm_entities (tenant_id, scope_type, scope_key, kind, "
                "canonical_key, display_name, aliases_json, first_seen, last_seen, "
                "mention_count) VALUES (:t, 'user', :sk, :kind, :ck, :dn, :al, :fs, :ls, :mc)"
            ),
            {
                "t": tenant,
                "sk": user_key,
                "kind": src.kind,
                "ck": src.canonical_key,
                "dn": src.display_name,
                "al": src.aliases_json,
                "fs": src.first_seen,
                "ls": src.last_seen,
                "mc": src.mention_count or 0,
            },
        )
        found = bind.execute(
            sa.text(
                "SELECT id FROM ltm_entities WHERE tenant_id = :t AND scope_type = 'user' "
                "AND scope_key = :sk AND canonical_key = :ck"
            ),
            {"t": tenant, "sk": user_key, "ck": src.canonical_key},
        ).first()
    cache[ck] = found[0] if found else None
    return cache[ck]


def _move_entity_links(bind, note_id: int, tenant: str, user_key: str,
                       cache: Dict[Tuple[str, str, int], Optional[int]]) -> None:
    """Re-point the entity links of a moved note to the user's entities."""
    links = bind.execute(
        sa.text("SELECT entity_id FROM ltm_note_entities WHERE note_id = :n"),
        {"n": note_id},
    ).fetchall()
    if not links:
        return
    bind.execute(sa.text("DELETE FROM ltm_note_entities WHERE note_id = :n"), {"n": note_id})
    for (entity_id,) in links:
        target = _target_entity(bind, tenant, user_key, entity_id, cache)
        if target is None:
            continue
        exists = bind.execute(
            sa.text("SELECT 1 FROM ltm_note_entities WHERE note_id = :n AND entity_id = :e"),
            {"n": note_id, "e": target},
        ).first()
        if exists is None:
            bind.execute(
                sa.text("INSERT INTO ltm_note_entities (note_id, entity_id) VALUES (:n, :e)"),
                {"n": note_id, "e": target},
            )


def _cleanup_scope(bind, tenant: str, scope_key: str, tables: Set[str]) -> None:
    """Drop the digests of an emptied orphan scope and its unlinked entities.
    Archived (unresolvable) notes may still be there: their entities stay."""
    remaining = bind.execute(
        sa.text(
            "SELECT COUNT(*) FROM ltm_notes WHERE tenant_id = :t "
            "AND scope_type = 'project' AND scope_key = :sk"
        ),
        {"t": tenant, "sk": scope_key},
    ).scalar_one()
    if "ltm_digests" in tables:
        bind.execute(
            sa.text(
                "DELETE FROM ltm_digests WHERE tenant_id = :t "
                "AND scope_type = 'project' AND scope_key = :sk"
            ),
            {"t": tenant, "sk": scope_key},
        )
    if "ltm_entities" in tables and "ltm_note_entities" in tables and not remaining:
        bind.execute(
            sa.text(
                "DELETE FROM ltm_entities WHERE tenant_id = :t AND scope_type = 'project' "
                "AND scope_key = :sk AND id NOT IN (SELECT entity_id FROM ltm_note_entities)"
            ),
            {"t": tenant, "sk": scope_key},
        )


def upgrade() -> None:
    bind = op.get_bind()
    tables = _tables(bind)
    if "ltm_notes" not in tables:
        return
    has_author = "author" in _columns(bind, "ltm_notes")
    has_fts = "ltm_notes_fts" in tables
    has_entities = {"ltm_entities", "ltm_note_entities"} <= tables

    notes = _orphan_notes(bind)
    if not notes:
        return
    owners = _owners(bind, {n.source_session_id for n in notes if n.source_session_id})

    # Next free seq per target personal scope, read once then advanced locally.
    next_seq: Dict[Tuple[str, str], int] = {}
    entity_cache: Dict[Tuple[str, str, int], Optional[int]] = {}
    moved: Dict[Tuple[str, str], int] = defaultdict(int)
    kept = 0
    touched_scopes: Set[Tuple[str, str]] = set()

    for n in notes:
        tenant = n.tenant_id or "default"
        touched_scopes.add((tenant, n.scope_key))
        owner = owners.get(n.source_session_id or "")
        if not owner:
            # Nobody to give it to: keep it, out of the agent's reach.
            if n.status != "archived":
                bind.execute(
                    sa.text("UPDATE ltm_notes SET status = 'archived' WHERE id = :id"),
                    {"id": n.id},
                )
            kept += 1
            continue

        user_key = _sanitize_scope_key(owner)
        slot = (tenant, user_key)
        if slot not in next_seq:
            next_seq[slot] = _next_seq(bind, tenant, "user", user_key)
        seq = next_seq[slot]
        next_seq[slot] = seq + 1

        status = "active" if n.status == "archived" else n.status
        sets = "scope_type = 'user', scope_key = :sk, seq = :seq, status = :st"
        params = {"sk": user_key, "seq": seq, "st": status, "id": n.id}
        if has_author and not n.author:
            sets += ", author = :au"
            params["au"] = owner
        bind.execute(sa.text(f"UPDATE ltm_notes SET {sets} WHERE id = :id"), params)

        if has_fts:
            bind.execute(
                sa.text(
                    "UPDATE ltm_notes_fts SET scope_type = 'user', scope_key = :sk "
                    "WHERE rowid = :id"
                ),
                {"sk": user_key, "id": n.id},
            )
        if has_entities:
            _move_entity_links(bind, n.id, tenant, user_key, entity_cache)
        moved[(tenant, n.scope_key)] += 1

    for tenant, scope_key in sorted(touched_scopes):
        _cleanup_scope(bind, tenant, scope_key, tables)

    for (tenant, scope_key), count in sorted(moved.items()):
        logger.info(
            "project notes rescue: %d note(s) of project:%s (tenant %s) moved to "
            "the personal memory of their authors",
            count, scope_key, tenant,
        )
    if kept:
        logger.warning(
            "project notes rescue: %d orphan project note(s) without a source chat "
            "kept as 'archived'",
            kept,
        )


def downgrade() -> None:
    """Nothing to undo: the original project scope of a moved note is not
    recorded, and the notes are valid personal notes."""
