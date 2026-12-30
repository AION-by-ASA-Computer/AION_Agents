"""Create tables + FTS5 for unified DB."""

from __future__ import annotations

import logging

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from .models import Base

logger = logging.getLogger("aion.data.bootstrap")


async def _sqlite_table_exists(conn, table: str) -> bool:
    r = await conn.execute(
        text("SELECT 1 FROM sqlite_master WHERE type='table' AND name=:t LIMIT 1"),
        {"t": table},
    )
    return r.first() is not None


async def _sqlite_column_names(conn, table: str) -> set[str]:
    info = await conn.execute(text(f"PRAGMA table_info({table})"))
    return {row[1] for row in info.fetchall()}


async def _sqlite_add_column_if_missing(
    conn, table: str, column: str, col_ddl: str
) -> None:
    cols = await _sqlite_column_names(conn, table)
    if column in cols:
        return
    await conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {col_ddl}"))
    logger.info("SQLite schema patch: added %s.%s", table, column)


async def _sqlite_create_index_if_missing(conn, index_name: str, ddl: str) -> None:
    r = await conn.execute(
        text("SELECT 1 FROM sqlite_master WHERE type='index' AND name=:n LIMIT 1"),
        {"n": index_name},
    )
    if r.first() is not None:
        return
    await conn.execute(text(ddl))
    logger.info("SQLite schema patch: created index %s", index_name)


# Chain columns of ``audit_log`` (``src/audit_chain``), shared with migration
# c7e8d9b056 so that patched and migrated databases are identical.
AUDIT_CHAIN_COLUMNS = (
    ("seq", "seq INTEGER"),
    ("prev_hash", "prev_hash VARCHAR(64)"),
    ("entry_hash", "entry_hash VARCHAR(64)"),
    ("signature", "signature VARCHAR(64)"),
    ("key_index", "key_index INTEGER"),
    ("chain_version", "chain_version INTEGER"),
    ("occurred_at", "occurred_at VARCHAR(40)"),
    ("actor_user_id", "actor_user_id VARCHAR(64)"),
    ("actor_roles", "actor_roles TEXT"),
    ("client_ip", "client_ip VARCHAR(64)"),
    ("user_agent", "user_agent VARCHAR(256)"),
)

# ``audit_log`` is append-only: chained rows can never be updated and no row can
# be deleted (the chain links the older rows once, while their ``seq`` is NULL).
# Whoever has root can drop the triggers, but the chain verification then shows
# the change; the triggers stop accidental edits and ordinary SQL access.
AUDIT_LOG_SQLITE_TRIGGERS = (
    """CREATE TRIGGER IF NOT EXISTS audit_log_no_update BEFORE UPDATE ON audit_log
WHEN OLD.seq IS NOT NULL
BEGIN SELECT RAISE(ABORT, 'audit_log is append-only'); END""",
    """CREATE TRIGGER IF NOT EXISTS audit_log_no_delete BEFORE DELETE ON audit_log
BEGIN SELECT RAISE(ABORT, 'audit_log is append-only'); END""",
)


async def _patch_sqlite_columns(engine: AsyncEngine, conn) -> None:
    """Aggiunge colonne mancanti su DB creati prima di un aggiornamento ORM (create_all non altera)."""
    if engine.dialect.name != "sqlite":
        return

    # feedbacks.step_id (storico)
    if await _sqlite_table_exists(conn, "feedbacks"):
        await _sqlite_add_column_if_missing(
            conn, "feedbacks", "step_id", "step_id VARCHAR(64)"
        )

    # users.roles + users.must_change_password (introdotti con la migration
    # d1a23b4f0001). Necessario quando alembic ha "stampato" un DB
    # pre-esistente senza eseguire la migration (vedi
    # src/data/migrations.py:_needs_stamp_baseline).
    if await _sqlite_table_exists(conn, "users"):
        cols = await _sqlite_column_names(conn, "users")
        if "roles" not in cols:
            await conn.execute(
                text("ALTER TABLE users ADD COLUMN roles TEXT NOT NULL DEFAULT '[]'")
            )
            logger.info("SQLite schema patch: added users.roles")
        if "must_change_password" not in cols:
            await conn.execute(
                text(
                    "ALTER TABLE users ADD COLUMN must_change_password BOOLEAN NOT NULL DEFAULT 0"
                )
            )
            logger.info("SQLite schema patch: added users.must_change_password")

    # 2FA TOTP (v4w5x6y024): stesso motivo del blocco users.roles qui sopra.
    if await _sqlite_table_exists(conn, "users"):
        for col, ddl in (
            ("totp_secret_encrypted", "totp_secret_encrypted TEXT"),
            ("totp_enabled_at", "totp_enabled_at DATETIME"),
            ("totp_last_used_step", "totp_last_used_step INTEGER"),
            ("totp_failed_count", "totp_failed_count INTEGER NOT NULL DEFAULT 0"),
            ("totp_locked_until", "totp_locked_until DATETIME"),
        ):
            await _sqlite_add_column_if_missing(conn, "users", col, ddl)
    if await _sqlite_table_exists(conn, "auth_settings"):
        await _sqlite_add_column_if_missing(
            conn,
            "auth_settings",
            "totp_required",
            "totp_required BOOLEAN NOT NULL DEFAULT 0",
        )
        await _sqlite_add_column_if_missing(
            conn,
            "auth_settings",
            "totp_required_changed_at",
            "totp_required_changed_at DATETIME",
        )
        # Policy nuovi account SSO (z8a9b0c028).
        await _sqlite_add_column_if_missing(
            conn,
            "auth_settings",
            "sso_signup_policy",
            "sso_signup_policy VARCHAR(16) NOT NULL DEFAULT 'open'",
        )
        await _sqlite_add_column_if_missing(
            conn,
            "auth_settings",
            "sso_signup_allowlist",
            "sso_signup_allowlist TEXT",
        )

    # API key per-utente (y7z8a9b027): stesso motivo del blocco users.roles qui sopra.
    # ``can_create_api_keys`` non è più nel modello ORM ma la migrazione
    # z4w5c6u054 la legge per creare le regole personali ``api_keys``.
    if await _sqlite_table_exists(conn, "users"):
        for col, ddl in (
            ("can_create_api_keys", "can_create_api_keys BOOLEAN NOT NULL DEFAULT 0"),
            ("max_api_keys", "max_api_keys INTEGER NOT NULL DEFAULT 5"),
            (
                "api_key_max_ttl_days",
                "api_key_max_ttl_days INTEGER NOT NULL DEFAULT 90",
            ),
        ):
            await _sqlite_add_column_if_missing(conn, "users", col, ddl)
        # Service accounts (g5b6c7d035): same reason as the users.roles block.
        for col, ddl in (
            ("account_type", "account_type VARCHAR(16) NOT NULL DEFAULT 'human'"),
            ("disabled_at", "disabled_at DATETIME"),
            # Local accounts under SSO (e9a0f1c058).
            ("local_account", "local_account BOOLEAN NOT NULL DEFAULT 0"),
        ):
            await _sqlite_add_column_if_missing(conn, "users", col, ddl)
        await _sqlite_create_index_if_missing(
            conn,
            "ix_users_account_type",
            "CREATE INDEX IF NOT EXISTS ix_users_account_type ON users(account_type)",
        )
    if await _sqlite_table_exists(conn, "api_keys"):
        await _sqlite_add_column_if_missing(
            conn, "api_keys", "user_id", "user_id VARCHAR(64)"
        )
        await _sqlite_create_index_if_missing(
            conn,
            "ix_api_keys_user_id",
            "CREATE INDEX IF NOT EXISTS ix_api_keys_user_id ON api_keys(user_id)",
        )
        await _sqlite_create_index_if_missing(
            conn,
            "ux_api_keys_hash",
            "CREATE UNIQUE INDEX IF NOT EXISTS ux_api_keys_hash ON api_keys(hash)",
        )
        # Chiavi legacy senza proprietario: revocate (l'auth le rifiuta comunque).
        await conn.execute(
            text(
                "UPDATE api_keys SET revoked_at = CURRENT_TIMESTAMP "
                "WHERE user_id IS NULL AND revoked_at IS NULL"
            )
        )

    # Side threads (w5x6y7z025): stesso motivo del blocco users.roles qui sopra.
    if await _sqlite_table_exists(conn, "conversations"):
        for col, ddl in (
            ("parent_conversation_id", "parent_conversation_id VARCHAR(64)"),
            ("parent_message_id", "parent_message_id VARCHAR(64)"),
            ("anchor_json", "anchor_json TEXT NOT NULL DEFAULT '{}'"),
            ("root_conversation_id", "root_conversation_id VARCHAR(64)"),
            ("forked_from_id", "forked_from_id VARCHAR(64)"),
            ("forked_at_message_id", "forked_at_message_id VARCHAR(64)"),
            ("fork_seq", "fork_seq INTEGER"),
            # Chat folders (i7f8l9d037). create_all has already created
            # chat_folders, so the REFERENCES target exists; SQLite allows
            # ADD COLUMN with a FK because the default is NULL.
            (
                "folder_id",
                "folder_id VARCHAR(64) REFERENCES chat_folders(id) ON DELETE SET NULL",
            ),
        ):
            await _sqlite_add_column_if_missing(conn, "conversations", col, ddl)
        await _sqlite_create_index_if_missing(
            conn,
            "ix_conversations_parent_conversation_id",
            "CREATE INDEX IF NOT EXISTS ix_conversations_parent_conversation_id "
            "ON conversations(parent_conversation_id)",
        )
        await _sqlite_create_index_if_missing(
            conn,
            "ix_conversations_root_conversation_id",
            "CREATE INDEX IF NOT EXISTS ix_conversations_root_conversation_id "
            "ON conversations(root_conversation_id)",
        )
        await _sqlite_create_index_if_missing(
            conn,
            "ix_conversations_forked_from_id",
            "CREATE INDEX IF NOT EXISTS ix_conversations_forked_from_id "
            "ON conversations(forked_from_id)",
        )
        await _sqlite_create_index_if_missing(
            conn,
            "ix_conversations_folder_id",
            "CREATE INDEX IF NOT EXISTS ix_conversations_folder_id "
            "ON conversations(folder_id)",
        )
        # Sub-agent child conversations (s9b1a2g039): same reason as the side
        # thread columns above (SQLite DBs created before the migration).
        await _sqlite_add_column_if_missing(
            conn,
            "conversations",
            "spawned_by_conversation_id",
            "spawned_by_conversation_id VARCHAR(64)",
        )
        await _sqlite_create_index_if_missing(
            conn,
            "ix_conversations_spawned_by_conversation_id",
            "CREATE INDEX IF NOT EXISTS ix_conversations_spawned_by_conversation_id "
            "ON conversations(spawned_by_conversation_id)",
        )

    # Observability + timeline columns (migrate_v3 / g3h4i5j6k007). Skipped when
    # alembic stamp head marks a legacy DB as up-to-date without running migrations.
    if await _sqlite_table_exists(conn, "messages"):
        await _sqlite_add_column_if_missing(
            conn, "messages", "trace_id", "trace_id VARCHAR(64)"
        )
        await _sqlite_add_column_if_missing(
            conn, "messages", "timeline_json", "timeline_json TEXT"
        )
        await _sqlite_add_column_if_missing(
            conn, "messages", "metadata_json", "metadata_json TEXT"
        )
        await _sqlite_add_column_if_missing(
            conn,
            "messages",
            "forked_from_message_id",
            "forked_from_message_id VARCHAR(64)",
        )
        await _sqlite_create_index_if_missing(
            conn,
            "idx_messages_trace",
            "CREATE INDEX IF NOT EXISTS idx_messages_trace ON messages(trace_id)",
        )
        await _sqlite_create_index_if_missing(
            conn,
            "idx_messages_forked_from",
            "CREATE INDEX IF NOT EXISTS idx_messages_forked_from ON messages(forked_from_message_id)",
        )
    if await _sqlite_table_exists(conn, "steps"):
        await _sqlite_add_column_if_missing(
            conn, "steps", "trace_id", "trace_id VARCHAR(64)"
        )
        await _sqlite_create_index_if_missing(
            conn,
            "idx_steps_trace",
            "CREATE INDEX IF NOT EXISTS idx_steps_trace ON steps(trace_id)",
        )
    if await _sqlite_table_exists(conn, "audit_log"):
        await _sqlite_add_column_if_missing(
            conn, "audit_log", "trace_id", "trace_id VARCHAR(64)"
        )
        await _sqlite_create_index_if_missing(
            conn,
            "idx_audit_log_trace",
            "CREATE INDEX IF NOT EXISTS idx_audit_log_trace ON audit_log(trace_id)",
        )
        # Audit chain (c7e8d9b056): same columns as the migration, for DBs built
        # by create_all before the chain existed.
        for col, ddl in AUDIT_CHAIN_COLUMNS:
            await _sqlite_add_column_if_missing(conn, "audit_log", col, ddl)
        await _sqlite_create_index_if_missing(
            conn,
            "ux_audit_log_seq",
            "CREATE UNIQUE INDEX IF NOT EXISTS ux_audit_log_seq ON audit_log(seq)",
        )
        for stmt in AUDIT_LOG_SQLITE_TRIGGERS:
            await conn.execute(text(stmt))
    # Sealed genesis key of the audit chain (d8f9e0c057).
    if await _sqlite_table_exists(conn, "audit_chain_state"):
        for col, ddl in (
            ("genesis_sealed", "genesis_sealed TEXT"),
            ("sealed_key_id", "sealed_key_id VARCHAR(80)"),
            ("sealed_at", "sealed_at VARCHAR(40)"),
        ):
            await _sqlite_add_column_if_missing(conn, "audit_chain_state", col, ddl)

    # Esito dell'invio del link password (a9b0c1d029): la tabella puo' esistere gia'
    # da create_all senza queste colonne.
    if await _sqlite_table_exists(conn, "password_setup_tokens"):
        await _sqlite_add_column_if_missing(
            conn, "password_setup_tokens", "sent_at", "sent_at DATETIME"
        )
        await _sqlite_add_column_if_missing(
            conn, "password_setup_tokens", "send_error", "send_error VARCHAR(64)"
        )

    # Per-profile LLM defaults of private profiles (y3v4b5t053): nullable
    # columns, safe to add on an existing SQLite table while alembic is behind.
    if await _sqlite_table_exists(conn, "user_profiles"):
        await _sqlite_add_column_if_missing(
            conn, "user_profiles", "llm_provider", "llm_provider VARCHAR(128)"
        )
        await _sqlite_add_column_if_missing(
            conn, "user_profiles", "reasoning_level", "reasoning_level VARCHAR(8)"
        )
        # Card look (l0o1o2k066), nullable as well.
        await _sqlite_add_column_if_missing(
            conn, "user_profiles", "color", "color VARCHAR(16)"
        )
        await _sqlite_add_column_if_missing(
            conn, "user_profiles", "symbol", "symbol VARCHAR(32)"
        )

    # Project automations (v0s1y2q050). create_all() does not ALTER existing
    # tables; legacy DBs can have scheduled_jobs without these columns while
    # alembic is behind. SQLite allows ADD COLUMN with a FK because the
    # default is NULL. (The legacy ``sql_query_project`` column is no longer
    # added: phase 6, w1t2z3r051, drops it.)
    if await _sqlite_table_exists(conn, "scheduled_jobs"):
        await _sqlite_add_column_if_missing(
            conn,
            "scheduled_jobs",
            "project_id",
            "project_id INTEGER REFERENCES projects(id) ON DELETE CASCADE",
        )
        await _sqlite_add_column_if_missing(
            conn, "scheduled_jobs", "pause_reason", "pause_reason VARCHAR(64)"
        )
        # Card colour (l0o1o2k066).
        await _sqlite_add_column_if_missing(
            conn, "scheduled_jobs", "color", "color VARCHAR(16)"
        )
        await _sqlite_create_index_if_missing(
            conn,
            "ix_scheduled_jobs_project_id",
            "CREATE INDEX ix_scheduled_jobs_project_id ON scheduled_jobs (project_id)",
        )
    # Projects as workspaces, phase 0 (q5n6t7l045): create_all() builds the new
    # tables (project_members, project_settings) but not the new columns of
    # existing tables. The data copy (members, owners) is done by the migration.
    if await _sqlite_table_exists(conn, "projects"):
        for col, ddl in (
            ("name", "name VARCHAR(256)"),
            ("owner_user_id", "owner_user_id VARCHAR(64)"),
            ("updated_at", "updated_at DATETIME"),
            ("archived_at", "archived_at DATETIME"),
            # Card colour (l0o1o2k066).
            ("color", "color VARCHAR(16)"),
            # Chat sharing (c0h1a2t3s065): default visibility for new chats.
            (
                "default_chat_visibility",
                "default_chat_visibility VARCHAR(16) NOT NULL DEFAULT 'private'",
            ),
        ):
            await _sqlite_add_column_if_missing(conn, "projects", col, ddl)
    # Chat sharing + realtime collaboration (c0h1a2t3s065). create_all builds
    # conversation_share_links; existing SQLite databases still need the new
    # columns (safe ADD COLUMN, constants defaults).
    if await _sqlite_table_exists(conn, "conversations"):
        for col, ddl in (
            (
                "visibility",
                "visibility VARCHAR(16) NOT NULL DEFAULT 'private'",
            ),
            ("shared_at", "shared_at DATETIME"),
            ("shared_by_user_id", "shared_by_user_id VARCHAR(256)"),
            ("revision", "revision INTEGER NOT NULL DEFAULT 0"),
        ):
            await _sqlite_add_column_if_missing(conn, "conversations", col, ddl)
        await _sqlite_create_index_if_missing(
            conn,
            "ix_conversations_project_visibility",
            "CREATE INDEX IF NOT EXISTS ix_conversations_project_visibility "
            "ON conversations(project_id, visibility)",
        )
    if await _sqlite_table_exists(conn, "messages"):
        await _sqlite_add_column_if_missing(
            conn,
            "messages",
            "author_user_id",
            "author_user_id VARCHAR(256)",
        )
        await _sqlite_create_index_if_missing(
            conn,
            "ix_messages_author_user_id",
            "CREATE INDEX IF NOT EXISTS ix_messages_author_user_id "
            "ON messages(author_user_id)",
        )
    if await _sqlite_table_exists(conn, "cached_sql_queries"):
        for col, ddl in (
            ("owner_user_id", "owner_user_id VARCHAR(64)"),
            ("database_key", "database_key VARCHAR(256)"),
        ):
            await _sqlite_add_column_if_missing(conn, "cached_sql_queries", col, ddl)
    # Author / profile of Mnemos notes.
    if await _sqlite_table_exists(conn, "ltm_notes"):
        for col, ddl in (
            ("author", "author VARCHAR(256)"),
            ("source_profile", "source_profile VARCHAR(128)"),
        ):
            await _sqlite_add_column_if_missing(conn, "ltm_notes", col, ddl)
    # Group anti-escalation flag (n2k3q4i042): same reason as the blocks above.
    if await _sqlite_table_exists(conn, "user_groups"):
        await _sqlite_add_column_if_missing(
            conn,
            "user_groups",
            "members_can_edit",
            "members_can_edit BOOLEAN NOT NULL DEFAULT 0",
        )
        # Default group flag (z4w5c6u054).
        await _sqlite_add_column_if_missing(
            conn,
            "user_groups",
            "is_default",
            "is_default BOOLEAN NOT NULL DEFAULT 0",
        )
    # Project chat folders (r6o7u8m046): same reason as the blocks above.
    await _sqlite_patch_chat_folders_scope(conn)


# New ``chat_folders`` layout (r6o7u8m046): ``project_id`` + uniqueness per
# (tenant, user, project, name). Kept in sync with ``ChatFolder`` in models.py.
_CHAT_FOLDERS_TABLE_SQL = """
CREATE TABLE chat_folders__new (
    id VARCHAR(64) NOT NULL PRIMARY KEY,
    tenant_id VARCHAR(64) NOT NULL DEFAULT 'default' REFERENCES tenants(id),
    user_id VARCHAR(256) NOT NULL,
    name VARCHAR(128) NOT NULL,
    project_id INTEGER REFERENCES projects(id) ON DELETE CASCADE,
    position INTEGER NOT NULL DEFAULT 0,
    created_at DATETIME DEFAULT (CURRENT_TIMESTAMP),
    updated_at DATETIME DEFAULT (CURRENT_TIMESTAMP),
    CONSTRAINT uq_chat_folders_scope_name UNIQUE (tenant_id, user_id, project_id, name)
)
"""


async def _sqlite_patch_chat_folders_scope(conn) -> None:
    """Bring a SQLite ``chat_folders`` table to the project-aware layout.

    ``create_all`` never alters an existing table, and the old unique
    constraint ``(tenant_id, user_id, name)`` would refuse the same folder
    name in two projects, so the table is rebuilt when it still carries it.
    ``conversations.folder_id`` is saved and restored around the rebuild:
    dropping the old table with foreign keys on would ``SET NULL`` it.
    """
    if not await _sqlite_table_exists(conn, "chat_folders"):
        return
    row = (
        await conn.execute(
            text(
                "SELECT sql FROM sqlite_master WHERE type='table' AND name='chat_folders'"
            )
        )
    ).first()
    ddl = (row[0] if row else "") or ""
    if "uq_chat_folders_tenant_user_name" not in ddl and "project_id" in ddl:
        await _sqlite_create_index_if_missing(
            conn,
            "ix_chat_folders_project_id",
            "CREATE INDEX IF NOT EXISTS ix_chat_folders_project_id ON chat_folders(project_id)",
        )
        return
    logger.info("SQLite chat_folders: rebuild for project folders (r6o7u8m046)")
    has_conversations = await _sqlite_table_exists(conn, "conversations")
    if has_conversations:
        await conn.execute(text("DROP TABLE IF EXISTS temp._chat_folder_links"))
        await conn.execute(
            text(
                "CREATE TEMP TABLE _chat_folder_links AS "
                "SELECT id, folder_id FROM conversations WHERE folder_id IS NOT NULL"
            )
        )
    cols = await _sqlite_column_names(conn, "chat_folders")
    project_expr = "project_id" if "project_id" in cols else "NULL"
    await conn.execute(text("DROP TABLE IF EXISTS chat_folders__new"))
    await conn.execute(text(_CHAT_FOLDERS_TABLE_SQL))
    await conn.execute(
        text(
            "INSERT INTO chat_folders__new "
            "(id, tenant_id, user_id, name, project_id, position, created_at, updated_at) "
            f"SELECT id, tenant_id, user_id, name, {project_expr}, position, created_at, updated_at "
            "FROM chat_folders"
        )
    )
    await conn.execute(text("DROP TABLE chat_folders"))
    await conn.execute(text("ALTER TABLE chat_folders__new RENAME TO chat_folders"))
    await conn.execute(
        text(
            "CREATE INDEX IF NOT EXISTS ix_chat_folders_tenant_user "
            "ON chat_folders(tenant_id, user_id)"
        )
    )
    await conn.execute(
        text(
            "CREATE INDEX IF NOT EXISTS ix_chat_folders_project_id ON chat_folders(project_id)"
        )
    )
    if has_conversations:
        await conn.execute(
            text(
                "UPDATE conversations SET folder_id = "
                "(SELECT l.folder_id FROM temp._chat_folder_links l WHERE l.id = conversations.id) "
                "WHERE id IN (SELECT id FROM temp._chat_folder_links)"
            )
        )
        await conn.execute(text("DROP TABLE temp._chat_folder_links"))


async def patch_sqlite_schema_drift(engine: AsyncEngine) -> None:
    """Idempotent SQLite column/index patches (safe after alembic stamp head)."""
    if engine.dialect.name != "sqlite":
        return
    async with engine.begin() as conn:
        await _patch_sqlite_columns(engine, conn)


# Allineato a ``Message`` in ``models.py`` (fts_rowid = chiave FTS5, id = uuid string).
_MESSAGES_TABLE_SQL = """
CREATE TABLE messages (
    fts_rowid INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT,
    id VARCHAR(64) NOT NULL,
    conversation_id VARCHAR(64) NOT NULL,
    tenant_id VARCHAR(64) NOT NULL,
    seq INTEGER NOT NULL,
    role VARCHAR(32) NOT NULL,
    content TEXT NOT NULL,
    reasoning TEXT,
    tool_name VARCHAR(256),
    tool_call_id VARCHAR(128),
    tokens_in INTEGER,
    tokens_out INTEGER,
    finish_reason VARCHAR(64),
    promoted_to_ltm INTEGER NOT NULL DEFAULT 0,
    created_at DATETIME NOT NULL DEFAULT (CURRENT_TIMESTAMP),
    profile_name VARCHAR(256) NOT NULL DEFAULT 'default',
    UNIQUE (id),
    UNIQUE (conversation_id, seq),
    FOREIGN KEY (conversation_id) REFERENCES conversations (id) ON DELETE CASCADE
);
"""

# Prefisso deterministico per id messaggio migrati da INTEGER legacy (evita collisioni con uuid7).
_MSG_LEGACY_SQL_PREFIX = "aionm-"


async def _migrate_sqlite_messages_legacy_to_fts_rowid(
    engine: AsyncEngine, conn
) -> bool:
    """DB unificato vecchio: ``messages.id`` INTEGER PK + FTS ``content_rowid=id`` → schema ORM attuale.

    Returns True se è stata eseguita una migrazione (serve rebuild FTS5).
    """
    if engine.dialect.name != "sqlite":
        return False
    r = await conn.execute(
        text(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='messages' LIMIT 1"
        )
    )
    if r.first() is None:
        return False
    info = await conn.execute(text("PRAGMA table_info(messages)"))
    rows = info.fetchall()
    col_names = {row[1] for row in rows}
    if "fts_rowid" in col_names:
        return False
    id_row = next((row for row in rows if row[1] == "id"), None)
    if id_row is None:
        return False
    id_type = (id_row[2] or "").upper()
    if "INT" not in id_type:
        logger.warning(
            "SQLite messages migration: tipo colonna id inatteso (%s), skip", id_type
        )
        return False

    logger.info(
        "SQLite messages migration: INTEGER id → fts_rowid + id stringa (%s…), rebuild FTS5",
        _MSG_LEGACY_SQL_PREFIX,
    )
    await conn.execute(text("PRAGMA foreign_keys=OFF"))
    for trig in ("messages_ai", "messages_ad", "messages_au"):
        await conn.execute(text(f"DROP TRIGGER IF EXISTS {trig}"))
    await conn.execute(text("DROP TABLE IF EXISTS messages_fts"))
    await conn.execute(text("ALTER TABLE messages RENAME TO messages_legacy"))
    await conn.execute(text(_MESSAGES_TABLE_SQL))
    await conn.execute(
        text(
            """
            INSERT INTO messages (
                id, conversation_id, tenant_id, seq, role, content, reasoning,
                tool_name, tool_call_id, tokens_in, tokens_out, finish_reason,
                promoted_to_ltm, profile_name, created_at
            )
            SELECT
                :pfx || CAST(id AS TEXT),
                conversation_id, tenant_id, seq, role, content, reasoning,
                tool_name, tool_call_id, tokens_in, tokens_out, finish_reason,
                promoted_to_ltm, profile_name, created_at
            FROM messages_legacy
            """
        ),
        {"pfx": _MSG_LEGACY_SQL_PREFIX},
    )
    await conn.execute(
        text(
            "UPDATE attachments SET message_id = :pfx || CAST(message_id AS TEXT) "
            "WHERE message_id IS NOT NULL"
        ),
        {"pfx": _MSG_LEGACY_SQL_PREFIX},
    )
    await conn.execute(
        text(
            "UPDATE steps SET message_id = :pfx || CAST(message_id AS TEXT) "
            "WHERE message_id IS NOT NULL"
        ),
        {"pfx": _MSG_LEGACY_SQL_PREFIX},
    )
    await conn.execute(
        text(
            "UPDATE feedbacks SET message_id = :pfx || CAST(message_id AS TEXT) "
            "WHERE message_id IS NOT NULL"
        ),
        {"pfx": _MSG_LEGACY_SQL_PREFIX},
    )
    await conn.execute(text("DROP TABLE messages_legacy"))
    await conn.execute(text("PRAGMA foreign_keys=ON"))
    return True


_FTS_DDL = """
CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts USING fts5(
    content,
    conversation_id UNINDEXED,
    tenant_id UNINDEXED,
    role UNINDEXED,
    seq UNINDEXED,
    created_at UNINDEXED,
    content='messages',
    content_rowid='fts_rowid',
    tokenize='unicode61 remove_diacritics 2'
);
"""


async def ensure_bootstrap_schema(engine: AsyncEngine) -> None:
    dialect = engine.dialect.name
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        migrated_messages = await _migrate_sqlite_messages_legacy_to_fts_rowid(
            engine, conn
        )
        await _patch_sqlite_columns(engine, conn)
        # FTS5 is SQLite-only: running its DDL on PostgreSQL would raise inside
        # the bootstrap transaction and roll back the whole schema creation.
        if dialect == "sqlite":
            try:
                await conn.execute(text(_FTS_DDL))
                for stmt in (
                    """CREATE TRIGGER IF NOT EXISTS messages_ai AFTER INSERT ON messages BEGIN
    INSERT INTO messages_fts(rowid, content, conversation_id, tenant_id, role, seq, created_at)
    VALUES (new.fts_rowid, new.content, new.conversation_id, new.tenant_id, new.role, new.seq, new.created_at);
END""",
                    """CREATE TRIGGER IF NOT EXISTS messages_ad AFTER DELETE ON messages BEGIN
    INSERT INTO messages_fts(messages_fts, rowid, content) VALUES ('delete', old.fts_rowid, old.content);
END""",
                    """CREATE TRIGGER IF NOT EXISTS messages_au AFTER UPDATE ON messages BEGIN
    INSERT INTO messages_fts(messages_fts, rowid, content) VALUES ('delete', old.fts_rowid, old.content);
    INSERT INTO messages_fts(rowid, content, conversation_id, tenant_id, role, seq, created_at)
    VALUES (new.fts_rowid, new.content, new.conversation_id, new.tenant_id, new.role, new.seq, new.created_at);
END""",
                ):
                    await conn.execute(text(stmt))
                if migrated_messages:
                    await conn.execute(
                        text("INSERT INTO messages_fts(messages_fts) VALUES('rebuild')")
                    )
                    logger.info("FTS5: rebuild dopo migrazione messages")
            except Exception as e:
                logger.warning("FTS5 bootstrap skipped: %s", e)
        try:
            if dialect == "postgresql":
                await conn.execute(
                    text(
                        "INSERT INTO tenants (id, name, metadata) "
                        "VALUES ('default', 'Default Tenant', '{}') "
                        "ON CONFLICT (id) DO NOTHING"
                    )
                )
            else:
                await conn.execute(
                    text(
                        "INSERT OR IGNORE INTO tenants (id, name, metadata) "
                        "VALUES ('default', 'Default Tenant', '{}')"
                    )
                )
        except Exception as e:
            logger.debug("tenant seed: %s", e)
