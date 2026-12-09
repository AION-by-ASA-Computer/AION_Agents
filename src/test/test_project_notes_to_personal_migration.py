"""Migration ``x2u3a4s052``: Mnemos notes of projects that no longer exist
move to the personal memory of the user whose chat produced them.

Runs the revision on a SQLite database (current schema + Mnemos FTS and
entity tables) shaped like an install right after ``w1t2z3r051`` and checks:

- notes of ``project:default`` (active, superseded, and ``archived`` by an
  early build of w1t2) and of an orphan project scope go to
  ``user:<owner of the source chat>``, appended after the user's notes, with
  ``author`` filled, FTS row and entity links following them;
- notes of a project that still exists are untouched;
- notes without a resolvable source chat stay put, ``archived``;
- digests of the emptied scopes and their unlinked entities are removed;
- a second run changes nothing (idempotent).
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import sqlalchemy as sa


def _load_migration():
    path = (
        Path(__file__).resolve().parents[2]
        / "migrations"
        / "versions"
        / "x2u3a4s052_project_notes_to_personal.py"
    )
    spec = importlib.util.spec_from_file_location("x2u3a4s052", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _schema(conn) -> None:
    """Current models plus the Mnemos tables created outside the ORM."""
    from src.data.models import Base

    Base.metadata.create_all(conn)
    conn.execute(
        sa.text(
            "CREATE VIRTUAL TABLE ltm_notes_fts USING fts5(content, tenant_id UNINDEXED,"
            " scope_type UNINDEXED, scope_key UNINDEXED, note_id UNINDEXED,"
            " tokenize='unicode61')"
        )
    )
    conn.execute(
        sa.text(
            "CREATE TABLE IF NOT EXISTS ltm_entities (id INTEGER PRIMARY KEY AUTOINCREMENT,"
            " tenant_id VARCHAR(64) NOT NULL, scope_type VARCHAR(16) NOT NULL,"
            " scope_key VARCHAR(255) NOT NULL, kind VARCHAR(32) NOT NULL DEFAULT 'generic',"
            " canonical_key VARCHAR(255) NOT NULL, display_name VARCHAR(255) NOT NULL,"
            " aliases_json TEXT, first_seen DATETIME, last_seen DATETIME,"
            " mention_count INTEGER NOT NULL DEFAULT 0)"
        )
    )
    conn.execute(
        sa.text(
            "CREATE TABLE IF NOT EXISTS ltm_note_entities (note_id INTEGER, entity_id INTEGER,"
            " PRIMARY KEY (note_id, entity_id))"
        )
    )


def _note(conn, nid, scope_type, key, seq, content, status="active", session=None):
    from src.data.models import LtmNote

    conn.execute(
        sa.insert(LtmNote.__table__).values(
            id=nid,
            tenant_id="default",
            scope_type=scope_type,
            scope_key=key,
            seq=seq,
            content=content,
            status=status,
            source_session_id=session,
        )
    )
    conn.execute(
        sa.text(
            "INSERT INTO ltm_notes_fts(rowid, content, tenant_id, scope_type, scope_key,"
            " note_id) VALUES (:id, :c, 'default', :st, :sk, :nid)"
        ),
        {"id": nid, "c": content, "st": scope_type, "sk": key, "nid": str(nid)},
    )


def _seed(conn) -> None:
    """One live project, two chats, notes in every situation the doc lists."""
    from src.data.models import Conversation

    conn.execute(
        sa.text(
            "INSERT INTO projects (id, tenant_id, slug, name) "
            "VALUES (2, 'default', 'vendite', 'Vendite')"
        )
    )
    for cid, uid in (("c-anna", "Anna.Rossi"), ("c-bruno", "bruno")):
        conn.execute(
            sa.insert(Conversation.__table__).values(
                id=cid,
                tenant_id="default",
                user_id=uid,
                title=cid,
                profile_slug="aion_std",
                message_count=2,
            )
        )
    _note(conn, 1, "user", "anna_rossi", 0, "anna personal")
    _note(conn, 2, "project", "default", 0, "default active", session="c-anna")
    _note(
        conn, 3, "project", "default", 1, "default superseded", "superseded", "c-anna"
    )
    _note(conn, 4, "project", "default", 2, "default archived", "archived", "c-anna")
    _note(conn, 5, "project", "default", 3, "default no chat")
    _note(conn, 6, "project", "default", 4, "default chat deleted", session="c-gone")
    _note(conn, 7, "project", "ghost", 0, "orphan project", session="c-bruno")
    _note(conn, 8, "project", "vendite", 0, "sales fact", session="c-bruno")
    conn.execute(
        sa.text(
            "INSERT INTO ltm_entities (id, tenant_id, scope_type, scope_key, canonical_key,"
            " display_name) VALUES (10, 'default', 'project', 'ghost', 'acme', 'ACME')"
        )
    )
    conn.execute(sa.text("INSERT INTO ltm_note_entities VALUES (7, 10)"))
    for key in ("default", "ghost"):
        conn.execute(
            sa.text(
                "INSERT INTO ltm_digests (tenant_id, scope_type, scope_key, level,"
                " range_start_seq, range_end_seq, ready) VALUES"
                " ('default', 'project', :k, 0, 0, 5, 1)"
            ),
            {"k": key},
        )


def test_orphan_project_notes_move_to_authors(tmp_path):
    """Full run, then a second idempotent run (see module doc)."""
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    engine = sa.create_engine(f"sqlite:///{tmp_path}/m.db")
    with engine.begin() as conn:
        _schema(conn)
        _seed(conn)

    mig = _load_migration()
    for _ in range(2):  # the second run must change nothing
        with engine.begin() as conn:
            ctx = MigrationContext.configure(conn)
            with Operations.context(ctx):
                mig.upgrade()

    with engine.connect() as conn:
        notes = {
            r.id: (r.scope_type, r.scope_key, r.seq, r.status, r.author)
            for r in conn.execute(
                sa.text(
                    "SELECT id, scope_type, scope_key, seq, status, author FROM ltm_notes"
                )
            )
        }
        fts = dict(
            conn.execute(
                sa.text("SELECT rowid, scope_key FROM ltm_notes_fts")
            ).fetchall()
        )
        entities = conn.execute(
            sa.text("SELECT id, scope_type, scope_key, canonical_key FROM ltm_entities")
        ).fetchall()
        links = conn.execute(
            sa.text("SELECT note_id, entity_id FROM ltm_note_entities")
        ).fetchall()
        digests = conn.execute(sa.text("SELECT scope_key FROM ltm_digests")).fetchall()

    # Anna's chat notes join her personal memory after her own note (seq 0).
    assert notes[1] == ("user", "anna_rossi", 0, "active", None)
    assert notes[2] == ("user", "anna_rossi", 1, "active", "Anna.Rossi")
    assert notes[3] == ("user", "anna_rossi", 2, "superseded", "Anna.Rossi")
    assert notes[4] == ("user", "anna_rossi", 3, "active", "Anna.Rossi")
    # No resolvable author: kept in place, out of the agent's reach.
    assert notes[5] == ("project", "default", 3, "archived", None)
    assert notes[6] == ("project", "default", 4, "archived", None)
    # Orphan project scope -> its author; live project untouched.
    assert notes[7] == ("user", "bruno", 0, "active", "bruno")
    assert notes[8] == ("project", "vendite", 0, "active", None)
    # FTS follows the notes.
    assert fts[2] == "anna_rossi" and fts[7] == "bruno" and fts[5] == "default"
    # Entity re-created in Bruno's scope, old orphan entity gone.
    assert [(e.scope_type, e.scope_key, e.canonical_key) for e in entities] == [
        ("user", "bruno", "acme")
    ]
    assert [(link.note_id, link.entity_id) for link in links] == [(7, entities[0].id)]
    # Digests of the emptied scopes dropped.
    assert digests == []
