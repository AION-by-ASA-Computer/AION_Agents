"""Unified aion.db ORM (subset used by chat history + v1 API)."""

from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from .encrypted_types import EncryptedOAuthConfigJSON


class Base(DeclarativeBase):
    pass


class Tenant(Base):
    __tablename__ = "tenants"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(256), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    metadata_json: Mapped[str] = mapped_column("metadata", Text, default="{}")


class User(Base):
    __tablename__ = "users"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("tenants.id"), nullable=False
    )
    identifier: Mapped[str] = mapped_column(String(256), nullable=False)
    display_name: Mapped[Optional[str]] = mapped_column(String(256))
    email: Mapped[Optional[str]] = mapped_column(String(256))
    password_hash: Mapped[Optional[str]] = mapped_column(String(256))
    metadata_json: Mapped[str] = mapped_column("metadata", Text, default="{}")
    # JSON list di ruoli (es. ["admin"]). Default vuoto. Verificare con
    # ``user_password.has_role(u, "admin")`` invece di parsing inline.
    roles_json: Mapped[str] = mapped_column(
        "roles", Text, default="[]", server_default="[]", nullable=False
    )
    # Stile Grafana: True dopo creazione admin di default; il client mostra
    # un banner non-bloccante per cambiare la password al primo accesso.
    must_change_password: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="0", nullable=False
    )
    # SSO migration: esonero dal conteggio utenti in attesa (§1.2).
    sso_migration_exempt: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="0", nullable=False
    )
    # Password temporanea generata dall'admin per la migrazione SSO (§1.2).
    # Valorizzata solo quando password_hash contiene una temp password.
    temp_password_expires_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    last_active_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    # 2FA TOTP (migration v4w5x6y024). Secret cifrato AES-GCM (credential_store).
    # ``totp_enabled_at`` NULL = enrollment non confermato (secret pending).
    totp_secret_encrypted: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    totp_enabled_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    totp_last_used_step: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    totp_failed_count: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    totp_locked_until: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # API key personali (migration y7z8a9b027): quante chiavi attive l'utente
    # può avere e la loro durata massima. Il permesso di crearle è la
    # ``chat_feature`` ``api_keys`` (src/access/policy.py, migration
    # z4w5c6u054); la vecchia colonna ``can_create_api_keys`` resta nel DB ma
    # non è più letta.
    max_api_keys: Mapped[int] = mapped_column(
        Integer, default=5, server_default="5", nullable=False
    )
    api_key_max_ttl_days: Mapped[int] = mapped_column(
        Integer, default=90, server_default="90", nullable=False
    )
    # Service accounts (migration g5b6c7d035): ``"human"`` for people,
    # ``"service"`` for non-human accounts managed by admins that can only
    # authenticate with API keys (no password, SSO, 2FA or channels). Extra
    # service settings (description, ltm_enabled, created_by) live in
    # ``metadata["service"]``; see ``src/data/service_accounts.py``.
    account_type: Mapped[str] = mapped_column(
        String(16), default="human", server_default="human", nullable=False, index=True
    )
    # Local (username + password) account created on purpose by an admin while an
    # SSO login mode is active, e.g. for third parties who cannot use the company
    # IdP (migration e9a0f1c058). A local account is ALWAYS also
    # ``sso_migration_exempt`` (so every migration count/list/mode-switch filter
    # already skips it); this flag only unlocks password login under SSO, which
    # a plain "exempt" user does not get. Never combined with the admin role.
    local_account: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="0", nullable=False
    )
    # Reversible deactivation: while set, every API key of the account is
    # rejected (``api_key_owner_disabled``) but the keys are kept, so
    # re-enabling the account restores the integration without rotating keys.
    disabled_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    __table_args__ = (
        UniqueConstraint("tenant_id", "identifier", name="uq_users_tenant_identifier"),
    )


class ApiKey(Base):
    __tablename__ = "api_keys"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("tenants.id"), nullable=False
    )
    # Proprietario: la chiave agisce come questo utente. NULL solo sulle righe
    # legacy (pre y7z8a9b027), sempre rifiutate in autenticazione.
    user_id: Mapped[Optional[str]] = mapped_column(
        String(64),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    name: Mapped[str] = mapped_column(String(256), nullable=False)
    # Solo per la visualizzazione (``aion_<prefix>_…``); il lookup usa ``hash``.
    prefix: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    # SHA-256 hex della chiave completa (vedi ``src/api/auth/api_key.py``).
    hash: Mapped[str] = mapped_column(String(256), nullable=False)
    scopes_json: Mapped[str] = mapped_column("scopes", Text, default="[]")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    last_used_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))

    __table_args__ = (Index("ux_api_keys_hash", "hash", unique=True),)


class AppIdentityApp(Base):
    """Third-party application registered to use AION identity (issue #197).

    The app holds its own credential (``aionapp_<prefix>_<secret>``, only the
    SHA-256 is stored) and can exchange a user assertion for a short-lived,
    scope-limited on-behalf-of token. The credential never grants anything on
    its own: no chat, no admin, no impersonation. See
    ``docs/security/app-identity.md`` and ``src/auth/app_identity.py``.
    """

    __tablename__ = "app_identity_apps"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("tenants.id"), nullable=False
    )
    # Stable audience of the tokens issued for this app (``aud`` claim).
    slug: Mapped[str] = mapped_column(String(64), nullable=False)
    name: Mapped[str] = mapped_column(String(256), nullable=False)
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # Display-only prefix; lookup goes through ``token_hash``.
    token_prefix: Mapped[str] = mapped_column(String(16), nullable=False)
    token_hash: Mapped[str] = mapped_column(String(128), nullable=False)
    # Bumped on rotate/revoke: every assertion/OBO token minted before the bump
    # (they embed the version) stops working immediately.
    token_version: Mapped[int] = mapped_column(
        Integer, default=1, server_default="1", nullable=False
    )
    # JSON lists. Scopes: subset of ``APP_SCOPES``. Profiles: slugs the app may
    # reach (``["*"]`` = any profile of the user). Groups: roles a user needs to
    # be let in by forward-auth (empty = any authenticated user).
    allowed_scopes_json: Mapped[str] = mapped_column(
        "allowed_scopes", Text, default="[]", server_default="[]", nullable=False
    )
    allowed_profiles_json: Mapped[str] = mapped_column(
        "allowed_profiles", Text, default="[]", server_default="[]", nullable=False
    )
    allowed_groups_json: Mapped[str] = mapped_column(
        "allowed_groups", Text, default="[]", server_default="[]", nullable=False
    )
    created_by: Mapped[Optional[str]] = mapped_column(String(256), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    rotated_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    last_used_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    # Reversible switch (credential kept) vs. permanent revocation.
    disabled_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        UniqueConstraint("tenant_id", "slug", name="uq_app_identity_tenant_slug"),
        Index("ux_app_identity_token_hash", "token_hash", unique=True),
    )


class ChatFolder(Base):
    """Per-user folder that groups conversations in the chat-ui sidebar.

    Purely organisational: a folder does not change the agent's context,
    memory or profile (that is what ``Project`` is for). Conversations point
    to a folder via ``Conversation.folder_id``; ``NULL`` means "no folder"
    (the default for new chats, channel chats and every pre-existing chat).
    Managed by the ``/chat-ui/folders`` endpoints in ``src/api/chat_folders.py``;
    see ``docs/clients/chat-folders.md``.

    ``project_id`` scopes the folder: ``NULL`` = a folder of the user's
    classic chats (sidebar "Chat" section), otherwise a folder of the user's
    own chats inside that project workspace (``/v1/projects/<slug>/folders``,
    migration ``r6o7u8m046``). A chat can only go in a folder of its own
    scope, and folders never nest (one level).
    """

    __tablename__ = "chat_folders"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("tenants.id"), nullable=False, default="default"
    )
    # Same identity space as ``Conversation.user_id`` (chat user id, not users.id).
    user_id: Mapped[str] = mapped_column(String(256), nullable=False)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    # Project workspace of the folder; NULL = classic (project-less) chats.
    # Deleting the project deletes its folders (also done explicitly by
    # ``src.projects.service.delete_project``, SQLite may run without FKs).
    project_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("projects.id", ondelete="CASCADE"), nullable=True
    )
    # Manual ordering in the sidebar (ascending); new folders go last.
    position: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    __table_args__ = (
        # Two folders with the same name in the same place would be
        # indistinguishable in the sidebar. The scope includes the project, so
        # "Drafts" can exist once per project. NULL project_ids are distinct
        # for the DB: the API checks project-less duplicates itself
        # (``_name_taken`` in ``src/api/chat_folders.py``, case-insensitive).
        UniqueConstraint(
            "tenant_id",
            "user_id",
            "project_id",
            "name",
            name="uq_chat_folders_scope_name",
        ),
        Index("ix_chat_folders_tenant_user", "tenant_id", "user_id"),
        Index("ix_chat_folders_project_id", "project_id"),
    )


class Conversation(Base):
    __tablename__ = "conversations"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("tenants.id"), nullable=False, default="default"
    )
    user_id: Mapped[str] = mapped_column(String(256), nullable=False)
    profile_slug: Mapped[str] = mapped_column(String(256), nullable=False)
    title: Mapped[Optional[str]] = mapped_column(String(512))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    archived_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    message_count: Mapped[int] = mapped_column(Integer, default=0)
    project_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("projects.id", ondelete="SET NULL"), nullable=True
    )
    metadata_json: Mapped[str] = mapped_column("metadata", Text, default="{}")
    tags_json: Mapped[str] = mapped_column("tags", Text, default="[]")
    # Side thread: conversazione figlia aperta da un passaggio di un messaggio
    # assistant della conversazione madre (un solo livello di annidamento).
    parent_conversation_id: Mapped[Optional[str]] = mapped_column(
        String(64), nullable=True, index=True
    )
    parent_message_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    anchor_json: Mapped[str] = mapped_column(Text, default="{}")

    # Conversation branching / message forking
    root_conversation_id: Mapped[Optional[str]] = mapped_column(
        String(64), nullable=True, index=True
    )
    forked_from_id: Mapped[Optional[str]] = mapped_column(
        String(64), nullable=True, index=True
    )
    forked_at_message_id: Mapped[Optional[str]] = mapped_column(
        String(64), nullable=True, index=True
    )
    fork_seq: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)

    # Sub-agent run: set on the isolated child conversation created by the
    # ``delegate_to_agent`` tool and pointing at the conversation that spawned it.
    # Such rows are hidden from the sidebar and read-only (migration s9b1a2g039,
    # docs/agents/subagents.md). Distinct from parent_conversation_id (side threads).
    spawned_by_conversation_id: Mapped[Optional[str]] = mapped_column(
        String(64), nullable=True, index=True
    )
    # Sidebar folder (migration i7f8l9d037). NULL = "no folder": shown under
    # "Recent" in chat-ui. Deleting a folder sends its chats back to NULL.
    folder_id: Mapped[Optional[str]] = mapped_column(
        String(64),
        ForeignKey("chat_folders.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    # Per-chat sharing inside the project workspace (docs/clients/chat-sharing.md).
    # ``private`` = owner only (the historical behaviour); ``project`` = every
    # current and future member of ``project_id`` can read the chat and, for
    # collaborative chats, send new turns. Only valid on project chats.
    visibility: Mapped[str] = mapped_column(
        String(16), default="private", server_default="private", nullable=False
    )
    shared_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Chat identity (same space as ``user_id``) that last changed visibility.
    shared_by_user_id: Mapped[Optional[str]] = mapped_column(String(256), nullable=True)
    # Monotonic counter bumped on every durable state change of this chat.
    # Clients pass it to the SSE event stream to detect gaps and ask for a
    # snapshot resync (src/runtime/conversation_events.py).
    revision: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )

    messages: Mapped[list["Message"]] = relationship(
        back_populates="conversation", cascade="all, delete-orphan"
    )


class Message(Base):
    __tablename__ = "messages"
    fts_rowid: Mapped[int] = mapped_column(
        Integer, primary_key=True, autoincrement=True
    )
    id: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    conversation_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("conversations.id", ondelete="CASCADE"), nullable=False
    )
    tenant_id: Mapped[str] = mapped_column(
        String(64), nullable=False, default="default"
    )
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    role: Mapped[str] = mapped_column(String(32), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    reasoning: Mapped[Optional[str]] = mapped_column(Text)
    timeline_json: Mapped[Optional[str]] = mapped_column(Text)
    metadata_json: Mapped[Optional[str]] = mapped_column(Text)
    tool_name: Mapped[Optional[str]] = mapped_column(String(256))
    tool_call_id: Mapped[Optional[str]] = mapped_column(String(128))
    tokens_in: Mapped[Optional[int]] = mapped_column(Integer)
    tokens_out: Mapped[Optional[int]] = mapped_column(Integer)
    finish_reason: Mapped[Optional[str]] = mapped_column(String(64))
    promoted_to_ltm: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    profile_name: Mapped[str] = mapped_column(String(256), default="default")
    trace_id: Mapped[Optional[str]] = mapped_column(String(64), index=True)
    forked_from_message_id: Mapped[Optional[str]] = mapped_column(
        String(64), nullable=True, index=True
    )
    rating: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    feedback_comment: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    archived_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    archived_reason: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    # Chat identity that produced the message: sender for user messages, turn
    # initiator for assistant messages (None for legacy rows / system). Used
    # to label messages in collaborative project chats.
    author_user_id: Mapped[Optional[str]] = mapped_column(
        String(256), nullable=True, index=True
    )

    conversation: Mapped["Conversation"] = relationship(back_populates="messages")

    __table_args__ = (
        UniqueConstraint("conversation_id", "seq", name="uq_msg_conv_seq"),
    )


class Attachment(Base):
    __tablename__ = "attachments"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    conversation_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("conversations.id", ondelete="CASCADE"), nullable=False
    )
    tenant_id: Mapped[str] = mapped_column(
        String(64), nullable=False, default="default"
    )
    message_id: Mapped[Optional[str]] = mapped_column(
        String(64), ForeignKey("messages.id", ondelete="SET NULL")
    )
    storage_key: Mapped[str] = mapped_column(String(1024), nullable=False)
    original_name: Mapped[str] = mapped_column(String(512), nullable=False)
    mime: Mapped[str] = mapped_column(String(256), nullable=False)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class Step(Base):
    __tablename__ = "steps"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    conversation_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("conversations.id", ondelete="CASCADE"), nullable=False
    )
    parent_id: Mapped[Optional[str]] = mapped_column(String(64))
    message_id: Mapped[Optional[str]] = mapped_column(
        String(64), ForeignKey("messages.id", ondelete="SET NULL")
    )
    tenant_id: Mapped[str] = mapped_column(
        String(64), nullable=False, default="default"
    )
    name: Mapped[str] = mapped_column(String(256), nullable=False)
    type: Mapped[str] = mapped_column(String(64), nullable=False)
    input: Mapped[Optional[str]] = mapped_column(Text)
    output: Mapped[Optional[str]] = mapped_column(Text)
    is_error: Mapped[int] = mapped_column(Integer, default=0)
    streaming: Mapped[int] = mapped_column(Integer, default=0)
    wait_for_answer: Mapped[Optional[int]] = mapped_column(Integer)
    start: Mapped[Optional[str]] = mapped_column(Text)
    end: Mapped[Optional[str]] = mapped_column(Text)
    indent: Mapped[Optional[int]] = mapped_column(Integer)
    metadata_json: Mapped[Optional[str]] = mapped_column("metadata", Text)
    tags_json: Mapped[Optional[str]] = mapped_column("tags", Text)
    trace_id: Mapped[Optional[str]] = mapped_column(String(64), index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class SessionChart(Base):
    """Chart rendered in a chat turn (emitted by the ``charts`` MCP tools).

    Redis keeps charts for the live turn (fast, TTL-bound); at the end of the SSE
    turn they are copied here so chat-ui can re-render them after a reload or a
    chat switch, inline at the point of the assistant timeline where the tool ran.

    ``id`` is the chart id referenced by the ``{"kind": "chart"}`` timeline
    segment. Rows disappear with the conversation (FK cascade on hard purge,
    explicit delete on soft delete / turn delete, see ``src/charts_store.py``).
    """

    __tablename__ = "session_charts"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    conversation_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("conversations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    tenant_id: Mapped[str] = mapped_column(
        String(64), nullable=False, default="default"
    )
    # Assistant message the chart belongs to. No FK on purpose: charts are
    # persisted at turn end and must not fail if the message row is written
    # later (or collapsed); turn deletion removes them explicitly.
    message_id: Mapped[Optional[str]] = mapped_column(String(64), index=True)
    # Id of the tool call that produced the chart (links to ``steps.id``).
    tool_call_id: Mapped[Optional[str]] = mapped_column(String(128))
    # Normalized chart payload (see ``src/chart_payload.py``) as JSON text.
    payload_json: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class Feedback(Base):
    __tablename__ = "feedbacks"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    message_id: Mapped[Optional[str]] = mapped_column(
        String(64), ForeignKey("messages.id"), nullable=True
    )
    step_id: Mapped[Optional[str]] = mapped_column(
        String(64), ForeignKey("steps.id", ondelete="CASCADE"), nullable=True
    )
    conversation_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("conversations.id", ondelete="CASCADE"), nullable=False
    )
    tenant_id: Mapped[str] = mapped_column(
        String(64), nullable=False, default="default"
    )
    value: Mapped[int] = mapped_column(Integer, nullable=False)
    comment: Mapped[Optional[str]] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class AuditLog(Base):
    """One audit event, linked into the tamper-evident chain (``src/audit_chain``).

    ``id`` is the row's auto-increment id; ``seq`` is the gap-free position in the
    chain (1, 2, 3, ...), assigned under a lock by ``src.audit_chain.store``.
    ``prev_hash``/``entry_hash`` link the events (SHA-256 of the canonical form),
    ``signature`` is the HMAC with the evolving chain key ``K[key_index]``.
    ``occurred_at`` is the hashed timestamp (ISO string set by the application,
    so it re-reads byte for byte); ``created_at`` is kept for old readers.
    Rows are append-only: database triggers refuse UPDATE of chained rows and
    every DELETE (``src/data/bootstrap.py``, migration ``c7e8d9b056``).
    """

    __tablename__ = "audit_log"
    # Unique index (not an inline constraint) so that SQLite DBs patched with
    # ALTER TABLE ADD COLUMN get exactly the same schema as new ones.
    __table_args__ = (Index("ux_audit_log_seq", "seq", unique=True),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False)
    actor: Mapped[str] = mapped_column(String(256), nullable=False)
    operation: Mapped[str] = mapped_column(String(128), nullable=False)
    resource_type: Mapped[Optional[str]] = mapped_column(String(128))
    resource_id: Mapped[Optional[str]] = mapped_column(String(256))
    payload: Mapped[Optional[str]] = mapped_column(Text)
    trace_id: Mapped[Optional[str]] = mapped_column(String(64), index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    # --- chain (c7e8d9b056) ---
    seq: Mapped[Optional[int]] = mapped_column(Integer)
    prev_hash: Mapped[Optional[str]] = mapped_column(String(64))
    entry_hash: Mapped[Optional[str]] = mapped_column(String(64))
    signature: Mapped[Optional[str]] = mapped_column(String(64))
    key_index: Mapped[Optional[int]] = mapped_column(Integer)
    chain_version: Mapped[Optional[int]] = mapped_column(Integer)
    occurred_at: Mapped[Optional[str]] = mapped_column(String(40))
    actor_user_id: Mapped[Optional[str]] = mapped_column(String(64))
    actor_roles: Mapped[Optional[str]] = mapped_column(Text)
    client_ip: Mapped[Optional[str]] = mapped_column(String(64))
    user_agent: Mapped[Optional[str]] = mapped_column(String(256))


class AuditChainState(Base):
    """Head of the audit chain: one row (``id = 1``), updated with every event.

    Written in the same transaction as the event, so head and rows never diverge.
    ``current_key`` is ``K[head_seq]``, the key that signs the next event; the
    previous keys are gone. ``genesis_sealed`` is the envelope of ``K0``
    encrypted with AION's public key (``src/audit_chain/sealing.py``,
    ``sealed_key_id`` = fingerprint of that key): only AION can open it.
    ``genesis_key`` holds ``K0`` in clear only on installations without the
    shipped public key (development); it is sealed and cleared as soon as the
    key is present (migration ``d8f9e0c057``).
    """

    __tablename__ = "audit_chain_state"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    head_seq: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    head_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    current_key: Mapped[str] = mapped_column(String(64), nullable=False)
    genesis_key: Mapped[Optional[str]] = mapped_column(String(64))
    genesis_sealed: Mapped[Optional[str]] = mapped_column(Text)
    sealed_key_id: Mapped[Optional[str]] = mapped_column(String(80))
    sealed_at: Mapped[Optional[str]] = mapped_column(String(40))
    chain_version: Mapped[int] = mapped_column(Integer, nullable=False)
    started_at: Mapped[str] = mapped_column(String(40), nullable=False)
    last_verified_at: Mapped[Optional[str]] = mapped_column(String(40))
    last_verify_result: Mapped[Optional[str]] = mapped_column(Text)


class ApprovalRule(Base):
    __tablename__ = "approval_rules"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False)
    user_id: Mapped[Optional[str]] = mapped_column(String(256))
    tool_name: Mapped[str] = mapped_column(String(256), nullable=False)
    input_pattern: Mapped[str] = mapped_column(Text, nullable=False)
    decision: Mapped[str] = mapped_column(String(16), nullable=False)
    rationale: Mapped[Optional[str]] = mapped_column(Text)
    source: Mapped[str] = mapped_column(String(32), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    uses: Mapped[int] = mapped_column(Integer, default=0)
    last_used_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))


class CachedQuery(Base):
    __tablename__ = "cached_queries"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_request: Mapped[str] = mapped_column(Text, nullable=False)
    promql_query: Mapped[str] = mapped_column(Text, nullable=False)
    is_verified: Mapped[int] = mapped_column(Integer, default=0)
    success_count: Mapped[int] = mapped_column(Integer, default=0)
    namespace: Mapped[str] = mapped_column(String(128), default="default")
    metadata_json: Mapped[Optional[str]] = mapped_column("metadata", Text)
    embedding: Mapped[Optional[bytes]] = mapped_column(LargeBinary)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    __table_args__ = (
        UniqueConstraint(
            "user_request", "namespace", name="uq_cached_query_request_ns"
        ),
    )


class TenantQueryMemorySettings(Base):
    __tablename__ = "tenant_query_memory_settings"

    tenant_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    sql_default_scope: Mapped[str] = mapped_column(
        String(16), default="per_user", server_default="per_user"
    )
    sql_auto_learn: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default="1"
    )
    sql_search_before_run: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default="1"
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class Project(Base):
    """A project: shared workspace owned by a user (``PLAN_projects.md``).

    Born as the SQL QueryMemory drawer; phase 0 (migration ``q5n6t7l045``)
    added the workspace fields and phase 6 (``w1t2z3r051``) dropped the
    legacy ones. ``slug`` is immutable: it names the project folder
    ``data/projects/<slug>/`` and the Mnemos scope ``project:<slug>``.
    ``owner_user_id`` holds the owner's ``users.id``; ``created_by`` keeps
    the creator's identifier string (audit only). Members live in
    ``project_members``.
    """

    __tablename__ = "projects"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[str] = mapped_column(
        String(64), nullable=False, default="default"
    )
    slug: Mapped[str] = mapped_column(String(128), nullable=False)
    # Display name. Nullable only for databases created before phase 6;
    # the API always sets it.
    name: Mapped[Optional[str]] = mapped_column(String(256), nullable=True)
    owner_user_id: Mapped[Optional[str]] = mapped_column(
        String(64), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    updated_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    archived_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    description: Mapped[Optional[str]] = mapped_column(Text)
    # Card colour chosen by the user (id from ``src/ui_look.py``, l0o1o2k066);
    # NULL = never chosen, chat-ui derives one.
    color: Mapped[Optional[str]] = mapped_column(String(16))
    created_by: Mapped[Optional[str]] = mapped_column(String(256))
    # Visibility new chats of this project are created with (owner/admin
    # setting). Existing chats are untouched when this changes.
    default_chat_visibility: Mapped[str] = mapped_column(
        String(16), default="private", server_default="private", nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    __table_args__ = (
        UniqueConstraint("tenant_id", "slug", name="uq_projects_tenant_slug"),
    )

    workspace_members: Mapped[list["ProjectMember"]] = relationship(
        "ProjectMember",
        back_populates="project",
        cascade="all, delete-orphan",
    )


class ConversationShareLink(Base):
    """Public read-only share link of a conversation outside the platform.

    The URL token is ``<id>.<HMAC-SHA256(id)>`` (see
    ``src/api/public_shares.py``): only ``id`` is stored, the signature is
    recomputed and checked in constant time, and no secret or token is written
    to the DB or logs. A link can be revoked immediately or expire; rotating
    creates a new row and revokes the previous active links of the chat.
    """

    __tablename__ = "conversation_share_links"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    conversation_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("conversations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    tenant_id: Mapped[str] = mapped_column(
        String(64), nullable=False, default="default"
    )
    created_by_user_id: Mapped[str] = mapped_column(String(256), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    expires_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    revoked_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    include_files: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="0", nullable=False
    )

    __table_args__ = (
        Index(
            "ix_conversation_share_links_conv_created", "conversation_id", "created_at"
        ),
    )


class ProjectMember(Base):
    """Membership of a user in a project (role ``owner`` or ``member``).

    Source of truth since phase 0 of ``PLAN_projects.md``; replaces the
    legacy ``sql_query_project_members`` (free-text identifiers, never
    validated), which is no longer written and is dropped in phase 6.
    Read and written only through ``src/projects/service.py``.
    """

    __tablename__ = "project_members"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("projects.id", ondelete="CASCADE"), nullable=False
    )
    user_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    role: Mapped[str] = mapped_column(
        String(16), nullable=False, default="member", server_default="member"
    )
    # ``users.id`` of who added the member (``None`` = system / migration).
    added_by: Mapped[Optional[str]] = mapped_column(String(64))
    added_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    project: Mapped["Project"] = relationship(
        "Project", back_populates="workspace_members"
    )

    __table_args__ = (
        UniqueConstraint("project_id", "user_id", name="uq_project_member"),
    )


class ProjectSettings(Base):
    """Per-tenant project limits (``PLAN_projects.md`` §10b).

    Edited only from the admin panel (no env vars, so changes apply without
    a restart); read through ``src.projects.settings`` with a short cache.
    A missing row means "defaults" (the column defaults below).
    """

    __tablename__ = "project_settings"

    tenant_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    max_document_mb: Mapped[int] = mapped_column(
        Integer, nullable=False, default=50, server_default="50"
    )
    max_documents: Mapped[int] = mapped_column(
        Integer, nullable=False, default=200, server_default="200"
    )
    max_storage_mb: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1024, server_default="1024"
    )
    max_pages: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1000, server_default="1000"
    )
    # JSON list of allowed file extensions; ``NULL`` = the built-in default list.
    allowed_types: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    max_members: Mapped[int] = mapped_column(
        Integer, nullable=False, default=100, server_default="100"
    )
    max_soul_chars: Mapped[int] = mapped_column(
        Integer, nullable=False, default=12000, server_default="12000"
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class ProjectDocument(Base):
    """A context document of a project (``PLAN_projects.md`` §4, phase 3).

    Uploaded only by the project owner from the project page; every member's
    chat sees it. The file lives in
    ``data/projects/<slug>/context/docs/<stored_name>`` and its extracted text
    in ``context/derived/docs/<derived_slug>/pages/pNNNN.txt``, both readable
    by the sandbox under ``project/``. Written only through
    ``src/projects/documents.py``.
    """

    __tablename__ = "project_documents"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("projects.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    # Name shown to people (as uploaded, possibly with " (2)" on clashes).
    original_name: Mapped[str] = mapped_column(String(512), nullable=False)
    # Safe file name in ``context/docs/`` (``[A-Za-z0-9._-]``, unique per project).
    stored_name: Mapped[str] = mapped_column(String(255), nullable=False)
    # Folder of the extracted text in ``context/derived/docs/`` (unique per project).
    derived_slug: Mapped[str] = mapped_column(String(128), nullable=False)
    mime: Mapped[Optional[str]] = mapped_column(String(128))
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # Content hash: the same file cannot be uploaded twice in a project.
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    # ``processing`` | ``ready`` | ``failed`` (text extraction state).
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="processing", server_default="processing"
    )
    # Extracted text units (PDF pages, slides, sheets, text parts); NULL until ready.
    page_count: Mapped[Optional[int]] = mapped_column(Integer)
    # Pages of the source when known (PDF): > page_count when the limit cut it.
    pages_total: Mapped[Optional[int]] = mapped_column(Integer)
    # Pages / parts written so far by a running extraction (progress).
    pages_done: Mapped[Optional[int]] = mapped_column(Integer)
    # Short reason when ``failed``, or a note when ``ready`` with caveats.
    error: Mapped[Optional[str]] = mapped_column(Text)
    uploaded_by: Mapped[Optional[str]] = mapped_column(
        String(64), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    uploaded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    processed_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    __table_args__ = (
        UniqueConstraint(
            "project_id", "stored_name", name="uq_project_doc_stored_name"
        ),
        UniqueConstraint(
            "project_id", "derived_slug", name="uq_project_doc_derived_slug"
        ),
        UniqueConstraint("project_id", "sha256", name="uq_project_doc_sha256"),
    )


class AgentDocument(Base):
    """A knowledge document of a global agent (profile), uploaded by an admin.

    An agent is a profile (instructions) + skills + MCP servers; its documents
    give it company knowledge (procedures, data layouts…) that every chat
    using the agent can read, whoever the user, as long as they may use the
    agent. The file lives in ``config/profiles/<slug>/docs/<stored_name>`` and
    its extracted text in ``config/profiles/<slug>/derived/docs/<derived_slug>/
    pages/pNNNN.txt`` (same layout and extraction as ``ProjectDocument``),
    readable by the sandbox under the read-only ``agent/`` prefix. Written
    legacy table kept for one release for rollback/migration (plan §18);
    datasets replaced it and no code writes it anymore. Profiles are files, not
    rows, so ``profile_slug`` is a plain column.
    """

    __tablename__ = "agent_documents"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    # Slug of the global profile (``config/profiles/<slug>/``).
    profile_slug: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    # Name shown to people (as uploaded, possibly with " (2)" on clashes).
    original_name: Mapped[str] = mapped_column(String(512), nullable=False)
    # Safe file name in ``docs/`` (``[A-Za-z0-9._-]``, unique per agent).
    stored_name: Mapped[str] = mapped_column(String(255), nullable=False)
    # Folder of the extracted text in ``derived/docs/`` (unique per agent).
    derived_slug: Mapped[str] = mapped_column(String(128), nullable=False)
    mime: Mapped[Optional[str]] = mapped_column(String(128))
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # Content hash: the same file cannot be uploaded twice to one agent.
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    # ``processing`` | ``ready`` | ``failed`` (text extraction state).
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="processing", server_default="processing"
    )
    # Extracted text units (PDF pages, slides, sheets, text parts); NULL until ready.
    page_count: Mapped[Optional[int]] = mapped_column(Integer)
    # Pages of the source when known (PDF): > page_count when the limit cut it.
    pages_total: Mapped[Optional[int]] = mapped_column(Integer)
    # Pages / parts written so far by a running extraction (progress).
    pages_done: Mapped[Optional[int]] = mapped_column(Integer)
    # Short reason when ``failed``, or a note when ``ready`` with caveats.
    error: Mapped[Optional[str]] = mapped_column(Text)
    uploaded_by: Mapped[Optional[str]] = mapped_column(
        String(64), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    uploaded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    processed_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    __table_args__ = (
        UniqueConstraint(
            "profile_slug", "stored_name", name="uq_agent_doc_stored_name"
        ),
        UniqueConstraint(
            "profile_slug", "derived_slug", name="uq_agent_doc_derived_slug"
        ),
        UniqueConstraint("profile_slug", "sha256", name="uq_agent_doc_sha256"),
    )


class DatasetSettings(Base):
    """Per-tenant dataset limits and retrieval parameters (plan §6.2).

    One row per tenant, edited from admin-ui -> Datasets -> Settings
    (``src/api/admin_datasets.py``). A missing row means the defaults below.
    The old document limits lived in ``project_settings``; they now belong
    here while ``max_members`` / ``max_soul_chars`` stay on ``project_settings``.
    """

    __tablename__ = "dataset_settings"

    tenant_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    score_threshold: Mapped[float] = mapped_column(
        Float, nullable=False, default=0.30, server_default="0.30"
    )
    candidates_per_query: Mapped[int] = mapped_column(
        Integer, nullable=False, default=20, server_default="20"
    )
    results_top_k: Mapped[int] = mapped_column(
        Integer, nullable=False, default=8, server_default="8"
    )
    max_file_mb: Mapped[int] = mapped_column(
        Integer, nullable=False, default=200, server_default="200"
    )
    max_documents_per_dataset: Mapped[int] = mapped_column(
        Integer, nullable=False, default=5000, server_default="5000"
    )
    max_dataset_mb: Mapped[int] = mapped_column(
        Integer, nullable=False, default=10240, server_default="10240"
    )
    max_pages_per_document: Mapped[int] = mapped_column(
        Integer, nullable=False, default=3000, server_default="3000"
    )
    max_archive_files: Mapped[int] = mapped_column(
        Integer, nullable=False, default=2000, server_default="2000"
    )
    max_archive_unpacked_mb: Mapped[int] = mapped_column(
        Integer, nullable=False, default=2048, server_default="2048"
    )
    parse_concurrency: Mapped[int] = mapped_column(
        Integer, nullable=False, default=2, server_default="2"
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class DatasetModelSettings(Base):
    """Per-dataset model endpoint overrides (default vs custom, plan extension).

    Each section (embedding, rerank, OCR) can be ``default`` (use the global
    AION Settings) or ``custom`` (use the endpoint/model/key stored here only
    for this dataset/project). API keys are encrypted with
    ``src.runtime.credential_store.encrypt_value`` and never returned in clear.
    """

    __tablename__ = "dataset_model_settings"

    dataset_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("datasets.id", ondelete="CASCADE"),
        primary_key=True,
    )
    embedding_mode: Mapped[str] = mapped_column(
        String(16), nullable=False, default="default", server_default="default"
    )
    embedding_provider: Mapped[str] = mapped_column(
        String(32), nullable=False, default="openai", server_default="openai"
    )
    embedding_base_url: Mapped[Optional[str]] = mapped_column(
        String(512), nullable=True
    )
    embedding_model: Mapped[Optional[str]] = mapped_column(String(256), nullable=True)
    embedding_api_key_encrypted: Mapped[Optional[str]] = mapped_column(
        Text, nullable=True
    )
    rerank_mode: Mapped[str] = mapped_column(
        String(16), nullable=False, default="default", server_default="default"
    )
    rerank_base_url: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    rerank_model: Mapped[Optional[str]] = mapped_column(String(256), nullable=True)
    rerank_api_key_encrypted: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    ocr_mode: Mapped[str] = mapped_column(
        String(16), nullable=False, default="default", server_default="default"
    )
    ocr_base_url: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    ocr_model: Mapped[Optional[str]] = mapped_column(String(256), nullable=True)
    ocr_api_key_encrypted: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class Dataset(Base):
    """A collection of indexed files (plan §6.3).

    ``kind='library'`` datasets are managed by admins and attached many-to-many
    to global agents (``agent_datasets``); ``kind='project'`` is the hidden
    dataset of one project (unique ``project_id``) created on first upload.
    """

    __tablename__ = "datasets"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(
        String(64), nullable=False, default="default", index=True
    )
    kind: Mapped[str] = mapped_column(
        String(16), nullable=False, default="library", server_default="library"
    )
    project_id: Mapped[Optional[int]] = mapped_column(
        Integer,
        ForeignKey("projects.id", ondelete="CASCADE"),
        nullable=True,
        unique=True,
    )
    name: Mapped[str] = mapped_column(String(256), nullable=False)
    slug: Mapped[str] = mapped_column(String(128), nullable=False)
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # NULL means automatic: 190/80 with an external model, 80/20 with builtin.
    chunk_size: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    chunk_overlap: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    language: Mapped[str] = mapped_column(
        String(8), nullable=False, default="it", server_default="it"
    )
    active_generation: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    users_can_download: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="1"
    )
    # Whether the chat viewer may show original documents (PDF/normalized PDF)
    # instead of only the extracted page text. Controlled per dataset from the
    # dataset settings panel; defaults to true for existing datasets.
    show_original_documents: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="1"
    )
    created_by: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    deleted_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    __table_args__ = (
        UniqueConstraint("tenant_id", "slug", name="uq_datasets_tenant_slug"),
    )


class DatasetDocument(Base):
    """A file uploaded to a dataset (plan §6.4).

    The original lives in ``data/datasets/<dataset_id>/files/<doc_id>/`` and
    the extracted pages in ``derived/<doc_id>/v<version>/pages/``; the row is
    the only source of truth for its lifecycle (``queued``, ``parsing``,
    ``indexing``, ``ready``, ``partial``, ``failed``, ``stored_only``,
    ``deleting``).
    """

    __tablename__ = "dataset_documents"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(
        String(64), nullable=False, default="default"
    )
    dataset_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("datasets.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    folder_path: Mapped[str] = mapped_column(
        String(1024), nullable=False, default="", server_default=""
    )
    original_name: Mapped[str] = mapped_column(String(512), nullable=False)
    stored_name: Mapped[str] = mapped_column(String(255), nullable=False)
    mime: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="queued", server_default="queued"
    )
    parser: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    parser_version: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    page_count: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    pages_done: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    pages_failed: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    error_code: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    error_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    warning: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    source_type: Mapped[str] = mapped_column(
        String(16), nullable=False, default="upload", server_default="upload"
    )
    external_id: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    external_version: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    external_url: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    uploaded_by: Mapped[Optional[str]] = mapped_column(
        String(64), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    uploaded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    parsed_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    __table_args__ = (
        UniqueConstraint(
            "dataset_id",
            "folder_path",
            "original_name",
            name="uq_dataset_doc_name",
        ),
        Index("ix_dataset_documents_dataset_sha", "dataset_id", "sha256"),
    )


class DatasetPage(Base):
    """One extracted page (or part) of a document version (plan §6.5).

    The text lives on disk in ``derived/<doc_id>/v<version>/pages/pNNNN.md``;
    this table only records metadata so page preview and retrieval can skip
    failed pages. ``version`` keeps pages of an old version reachable while a
    blue/green reindex is in progress.
    """

    __tablename__ = "dataset_pages"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    document_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("dataset_documents.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    page_no: Mapped[int] = mapped_column(Integer, nullable=False)
    kind: Mapped[str] = mapped_column(
        String(16), nullable=False, default="text", server_default="text"
    )
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="ok", server_default="ok"
    )
    char_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    section: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)

    __table_args__ = (
        UniqueConstraint(
            "document_id", "version", "page_no", name="uq_dataset_page_doc_ver_no"
        ),
    )


class DatasetIndexGeneration(Base):
    """An index generation (embedding model + chunking) of a dataset (plan §6.6).

    Reindexing builds generation n+1 in ``building`` while n stays active,
    then swaps ``datasets.active_generation`` in one transaction. The API key
    is encrypted with ``src.runtime.credential_store.encrypt_value``.
    """

    __tablename__ = "dataset_index_generations"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    dataset_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("datasets.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    generation: Mapped[int] = mapped_column(Integer, nullable=False)
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    base_url: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    model: Mapped[str] = mapped_column(String(256), nullable=False)
    dimension: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    api_key_encrypted: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    probe_vector: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    collection: Mapped[str] = mapped_column(String(128), nullable=False)
    chunk_size: Mapped[int] = mapped_column(Integer, nullable=False)
    chunk_overlap: Mapped[int] = mapped_column(Integer, nullable=False)
    language: Mapped[str] = mapped_column(String(8), nullable=False, default="it")
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="building", server_default="building"
    )
    documents_total: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    documents_done: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    documents_failed: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_by: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    activated_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    __table_args__ = (
        UniqueConstraint("dataset_id", "generation", name="uq_dataset_generation"),
    )


class DatasetDocumentIndex(Base):
    """Index state of one document in one generation (plan §6.7)."""

    __tablename__ = "dataset_document_index"

    document_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("dataset_documents.id", ondelete="CASCADE"),
        primary_key=True,
    )
    generation: Mapped[int] = mapped_column(Integer, primary_key=True)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="pending", server_default="pending"
    )
    chunk_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    indexed_version: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    indexed_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)


class DatasetJob(Base):
    """Persistent background job queue of datasets (plan §6.8).

    The backend worker claims queued jobs with a short ``UPDATE ... WHERE
    status='queued'`` transaction, heartbeats the lease while it runs and
    requeues expired leases at startup. ``priority`` lets interactive uploads
    go before reindexing; errors are classified transient vs permanent by
    the worker.
    """

    __tablename__ = "dataset_jobs"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(
        String(64), nullable=False, default="default"
    )
    dataset_id: Mapped[Optional[str]] = mapped_column(
        String(64),
        ForeignKey("datasets.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    document_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    generation: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    type: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="queued",
        server_default="queued",
        index=True,
    )
    priority: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=5)
    next_run_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    lease_until: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    heartbeat_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    progress_done: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    progress_total: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    stage: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    error_code: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    error_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # JSON arguments of the action (e.g. on_conflict of an archive upload)
    payload_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    finished_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    __table_args__ = (Index("ix_dataset_jobs_status_next", "status", "next_run_at"),)


class AgentDataset(Base):
    """Many-to-many link between a global agent and a library dataset (plan §6.9).

    ``profile_slug`` has no FK because agents are YAML files: deleting an agent
    removes its links (``agent_datasets``) but never the datasets themselves.
    """

    __tablename__ = "agent_datasets"

    tenant_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    profile_slug: Mapped[str] = mapped_column(String(128), primary_key=True)
    dataset_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("datasets.id", ondelete="CASCADE"),
        primary_key=True,
    )
    position: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_by: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class CachedSqlQuery(Base):
    __tablename__ = "cached_sql_queries"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    # Saved SQL queries are personal (projects phase 4): no project link.
    tenant_id: Mapped[str] = mapped_column(
        String(64), nullable=False, default="default"
    )
    user_id: Mapped[Optional[str]] = mapped_column(String(256))
    # Owner of the query: sanitised chat identifier (same key as the Mnemos
    # ``user:<id>`` scope, works without login too).
    user_scope_key: Mapped[str] = mapped_column(String(256), nullable=False)
    # ``users.id`` of the owner when the identity has a row, and the database
    # the query ran on (``<mcp server>:<host>/<db>``; NULL = unknown, rows
    # migrated from the old model).
    owner_user_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    database_key: Mapped[Optional[str]] = mapped_column(String(256), nullable=True)
    user_request: Mapped[str] = mapped_column(Text, nullable=False)
    sql_text: Mapped[str] = mapped_column(Text, nullable=False)
    sql_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    embedding_request: Mapped[Optional[bytes]] = mapped_column(LargeBinary)
    embedding_sql: Mapped[Optional[bytes]] = mapped_column(LargeBinary)
    tables_used_json: Mapped[Optional[str]] = mapped_column(Text)
    metadata_json: Mapped[Optional[str]] = mapped_column("metadata", Text)
    is_verified: Mapped[int] = mapped_column(Integer, default=0)
    success_count: Mapped[int] = mapped_column(Integer, default=0)
    failure_count: Mapped[int] = mapped_column(Integer, default=0)
    last_used_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        # One row per owner, database and SQL shape (migration t8q9w0o048).
        UniqueConstraint(
            "tenant_id",
            "user_scope_key",
            "database_key",
            "sql_fingerprint",
            name="uq_cached_sql_owner_db_fp",
        ),
        Index("ix_cached_sql_queries_owner", "tenant_id", "user_scope_key"),
    )


class LtmNote(Base):
    __tablename__ = "ltm_notes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[str] = mapped_column(
        String(64), nullable=False, default="default"
    )
    scope_type: Mapped[str] = mapped_column(String(16), nullable=False)
    scope_key: Mapped[str] = mapped_column(String(256), nullable=False)
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    content: Mapped[str] = mapped_column(String(500), nullable=False)
    category: Mapped[str] = mapped_column(String(32), nullable=False, default="fact")
    importance: Mapped[int] = mapped_column(Integer, nullable=False, default=3)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")
    superseded_by: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("ltm_notes.id", ondelete="SET NULL"), nullable=True
    )
    source_session_id: Mapped[Optional[str]] = mapped_column(String(64))
    source_message_id: Mapped[Optional[str]] = mapped_column(String(64))
    # Who wrote the note (chat identifier of the user whose turn produced it,
    # or who added it by hand) and the agent profile of that turn. Shown in
    # the shared project memory (projects phase 4, migration u9r0x1p049);
    # NULL for notes written before.
    author: Mapped[Optional[str]] = mapped_column(String(256), nullable=True)
    source_profile: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    embedding: Mapped[Optional[bytes]] = mapped_column(LargeBinary, nullable=True)
    confidence: Mapped[float] = mapped_column(Float, nullable=False, default=1.0)
    confidence_source: Mapped[Optional[str]] = mapped_column(String(24))
    valid_from: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    valid_to: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    last_recalled_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True)
    )
    recall_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "scope_type",
            "scope_key",
            "seq",
            name="uq_ltm_notes_scope_seq",
        ),
        Index(
            "ix_ltm_notes_scope_status",
            "tenant_id",
            "scope_type",
            "scope_key",
            "status",
        ),
    )


class LtmDigest(Base):
    __tablename__ = "ltm_digests"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[str] = mapped_column(
        String(64), nullable=False, default="default"
    )
    scope_type: Mapped[str] = mapped_column(String(16), nullable=False)
    scope_key: Mapped[str] = mapped_column(String(256), nullable=False)
    level: Mapped[int] = mapped_column(Integer, nullable=False)
    range_start_seq: Mapped[int] = mapped_column(Integer, nullable=False)
    range_end_seq: Mapped[int] = mapped_column(Integer, nullable=False)
    summary_text: Mapped[Optional[str]] = mapped_column(String(500))
    ready: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "scope_type",
            "scope_key",
            "range_start_seq",
            "range_end_seq",
            name="uq_ltm_digests_scope_range",
        ),
    )


class TrustedPath(Base):
    __tablename__ = "trusted_paths"
    path: Mapped[str] = mapped_column(String(1024), primary_key=True)
    added_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class EvalRun(Base):
    __tablename__ = "eval_runs"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    dataset_name: Mapped[str] = mapped_column(String(256), nullable=False)
    profile_name: Mapped[str] = mapped_column(String(256), nullable=False)
    benchmark_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    status: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    config_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    metrics_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    log_path: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    pid: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    started_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    finished_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    overall_score: Mapped[Optional[float]] = mapped_column(
        Integer
    )  # scaled to float logic
    metadata_json: Mapped[str] = mapped_column("metadata", Text, default="{}")


class EvalResult(Base):
    __tablename__ = "eval_results"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("eval_runs.id", ondelete="CASCADE"), nullable=False
    )
    case_id: Mapped[str] = mapped_column(String(256), nullable=False)
    input_text: Mapped[str] = mapped_column(Text, nullable=False)
    expected_output: Mapped[Optional[str]] = mapped_column(Text)
    actual_output: Mapped[Optional[str]] = mapped_column(Text)
    score: Mapped[float] = mapped_column(Integer, nullable=False)
    reasoning: Mapped[Optional[str]] = mapped_column(Text)
    latency_sec: Mapped[Optional[float]] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class ExecutionPlanRecord(Base):
    """Piano orchestrazione (draft / approvato / rifiutato)."""

    __tablename__ = "execution_plans"
    plan_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    session_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    user_id: Mapped[str] = mapped_column(String(256), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    draft_json: Mapped[str] = mapped_column(Text, nullable=False)
    draft_markdown: Mapped[Optional[str]] = mapped_column(Text)
    approved_json: Mapped[Optional[str]] = mapped_column(Text)
    approved_markdown: Mapped[Optional[str]] = mapped_column(Text)
    annotations_json: Mapped[Optional[str]] = mapped_column("annotations", Text)
    todos_json: Mapped[Optional[str]] = mapped_column("todos", Text)
    revision: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    approved_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    audit_meta_json: Mapped[Optional[str]] = mapped_column("audit_meta", Text)


class OrchestrationAudit(Base):
    """Audit approve/reject / timeout piani."""

    __tablename__ = "orchestration_audit"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    plan_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    session_id: Mapped[str] = mapped_column(String(128), nullable=False)
    actor: Mapped[str] = mapped_column(String(256), nullable=False)
    action: Mapped[str] = mapped_column(String(64), nullable=False)
    payload_json: Mapped[Optional[str]] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class SecurityScan(Base):
    """Storico delle scansioni di sicurezza statiche (Antivirus)."""

    __tablename__ = "security_scans"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    timestamp: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    target_path: Mapped[str] = mapped_column(String(1024), nullable=False)
    is_safe: Mapped[bool] = mapped_column(Boolean, nullable=False)
    results_json: Mapped[str] = mapped_column("results", Text, nullable=False)


class McpServerConfig(Base):
    """Admin: quali server MCP sono esposti agli utenti e schema credenziali."""

    __tablename__ = "mcp_server_configs"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    server_slug: Mapped[str] = mapped_column(String(128), nullable=False, unique=True)
    display_name: Mapped[str] = mapped_column(String(256), nullable=False)
    description: Mapped[Optional[str]] = mapped_column(Text)
    icon_url: Mapped[Optional[str]] = mapped_column(String(512))
    is_enabled_for_users: Mapped[bool] = mapped_column(
        Boolean, default=False, nullable=False
    )
    requires_user_credentials: Mapped[bool] = mapped_column(
        Boolean, default=False, nullable=False
    )
    # none | org_shared | per_user — allineato al catalogo connettori e registry env
    credential_mode: Mapped[str] = mapped_column(
        String(32), default="none", nullable=False
    )
    aion_connector_id: Mapped[Optional[str]] = mapped_column(String(64))
    user_may_disable: Mapped[bool] = mapped_column(
        Boolean, default=True, nullable=False
    )
    credential_schema_json: Mapped[Optional[str]] = mapped_column(
        "credential_schema", Text
    )
    # client_secret cifrato a riposo (AION_CREDENTIAL_ENCRYPTION_KEY)
    oauth_config_json: Mapped[Optional[str]] = mapped_column(
        "oauth_config", EncryptedOAuthConfigJSON
    )
    category: Mapped[Optional[str]] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class UserMcpPreference(Base):
    """Preferenza utente: integrazione MCP opzionale attiva/disattiva."""

    __tablename__ = "user_mcp_preferences"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(256), nullable=False, index=True)
    tenant_id: Mapped[str] = mapped_column(
        String(64), nullable=False, default="default"
    )
    server_slug: Mapped[str] = mapped_column(String(128), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        UniqueConstraint(
            "user_id",
            "tenant_id",
            "server_slug",
            name="uq_user_mcp_preference",
        ),
    )


class ScheduledJob(Base):
    """Cron job per-utente (prompt ricorrente verso l'agente)."""

    __tablename__ = "scheduled_jobs"
    job_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(
        String(64), nullable=False, default="default", index=True
    )
    user_id: Mapped[str] = mapped_column(String(256), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(256), nullable=False)
    description: Mapped[Optional[str]] = mapped_column(Text)
    cron_expression: Mapped[str] = mapped_column(String(128), nullable=False)
    timezone: Mapped[str] = mapped_column(String(64), nullable=False, default="UTC")
    profile_slug: Mapped[str] = mapped_column(String(256), nullable=False)
    prompt: Mapped[str] = mapped_column(Text, nullable=False)
    session_mode: Mapped[str] = mapped_column(
        String(16), nullable=False, default="fixed"
    )
    session_id: Mapped[Optional[str]] = mapped_column(String(128))
    # Project workspace of the job (projects phase 5, migration v0s1y2q050):
    # NULL = personal job (sidebar "Automazioni", personal memory only);
    # otherwise the job runs inside that project (its chats, SOUL.md,
    # documents and project memory). Fixed at creation, like a chat's project.
    # Still private to its creator. Deleted with the project.
    project_id: Mapped[Optional[int]] = mapped_column(
        Integer,
        ForeignKey("projects.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    # Why the system paused the job (stable code, e.g. ``project_access_lost``
    # when the creator left the project or lost a permission); NULL when the
    # job is enabled or was paused by hand. Cleared when the job is resumed.
    pause_reason: Mapped[Optional[str]] = mapped_column(String(64))
    # Card colour chosen by the user (id from ``src/ui_look.py``, l0o1o2k066);
    # NULL = never chosen, chat-ui derives one.
    color: Mapped[Optional[str]] = mapped_column(String(16))
    enabled: Mapped[bool] = mapped_column(
        Boolean, default=True, nullable=False, index=True
    )
    agent_mode: Mapped[str] = mapped_column(
        String(32), nullable=False, default="normal"
    )
    metadata_json: Mapped[Optional[str]] = mapped_column("metadata", Text)
    created_by: Mapped[str] = mapped_column(String(32), nullable=False, default="user")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    next_run_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), index=True
    )

    runs: Mapped[list["ScheduledJobRun"]] = relationship(
        back_populates="job", cascade="all, delete-orphan"
    )


class ScheduledJobRun(Base):
    """Esecuzione di un scheduled job."""

    __tablename__ = "scheduled_job_runs"
    run_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    job_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("scheduled_jobs.job_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, index=True
    )
    finished_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    session_id: Mapped[Optional[str]] = mapped_column(String(128))
    conversation_id: Mapped[Optional[str]] = mapped_column(String(128))
    error_message: Mapped[Optional[str]] = mapped_column(Text)
    assistant_preview: Mapped[Optional[str]] = mapped_column(Text)

    job: Mapped["ScheduledJob"] = relationship(back_populates="runs")


class UserMcpCredential(Base):
    """Credenziali MCP per utente (valore cifrato)."""

    __tablename__ = "user_mcp_credentials"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(256), nullable=False, index=True)
    tenant_id: Mapped[str] = mapped_column(
        String(64), nullable=False, default="default"
    )
    server_slug: Mapped[str] = mapped_column(String(128), nullable=False)
    credential_key: Mapped[str] = mapped_column(String(128), nullable=False)
    value_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    display_hint: Mapped[Optional[str]] = mapped_column(String(128))
    expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        UniqueConstraint(
            "user_id",
            "tenant_id",
            "server_slug",
            "credential_key",
            name="uq_user_mcp_credential",
        ),
    )


class LlmProvider(Base):
    """Provider LLM configurabile (multi-tenant, multi-model)."""

    __tablename__ = "llm_providers"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(
        String(64), nullable=False, default="default"
    )
    slug: Mapped[str] = mapped_column(String(128), nullable=False)
    display_name: Mapped[str] = mapped_column(String(256), nullable=False)
    description: Mapped[Optional[str]] = mapped_column(Text)
    icon_url: Mapped[Optional[str]] = mapped_column(String(512))
    provider: Mapped[str] = mapped_column(String(64), nullable=False)
    model_name: Mapped[str] = mapped_column(String(256), nullable=False)
    api_base_url: Mapped[Optional[str]] = mapped_column(String(1024))
    api_key_encrypted: Mapped[Optional[str]] = mapped_column(Text)
    timeout: Mapped[int] = mapped_column(Integer, default=120)
    max_chat_tokens: Mapped[Optional[int]] = mapped_column(Integer)
    thinking_token_budget: Mapped[Optional[int]] = mapped_column(Integer)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    is_default: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    metadata_json: Mapped[str] = mapped_column("metadata", Text, default="{}")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        UniqueConstraint("tenant_id", "slug", name="uq_llm_provider_tenant_slug"),
    )


class UserProfileAccess(Base):
    """Mappa l'accesso di ogni utente ai soli profili selezionati."""

    __tablename__ = "user_profile_access"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    tenant_id: Mapped[str] = mapped_column(
        String(64), nullable=False, default="default", server_default="default"
    )
    profile_slug: Mapped[str] = mapped_column(String(256), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    __table_args__ = (
        UniqueConstraint(
            "user_id",
            "tenant_id",
            "profile_slug",
            name="uq_user_profile_access",
        ),
    )


class UserGroup(Base):
    """Admin-managed group of users (access control, Phase 1).

    A group carries the access rules (``AccessGrant`` rows with
    ``subject_type="group"``, action ``allow`` / ``deny``) of its members;
    users may also have personal rules, which win over their groups. Groups
    are optional: a user may be in none. At most one group per tenant is the
    **default group** (``is_default``), joined by every new account. Managed
    via ``/admin/groups`` (``src/api/admin_groups.py``); see
    ``docs/security/groups-and-permissions.md``.
    """

    __tablename__ = "user_groups"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(
        String(64), nullable=False, default="default", server_default="default"
    )
    # Stable machine name (``[a-z0-9_-]+``), unique per tenant.
    slug: Mapped[str] = mapped_column(String(64), nullable=False)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    description: Mapped[Optional[str]] = mapped_column(Text)
    # Anti-escalation: may members holding the "groups" admin permission edit this
    # group (rules, members, name)? Off by default, so nobody can grant
    # themself permissions through their own group (``src/access/escalation.py``).
    members_can_edit: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="0", nullable=False
    )
    # Default group of the tenant: new accounts (admin-ui creation, SSO first
    # login) join it automatically. At most one per tenant, enforced by
    # ``src/access/store.py`` (migration z4w5c6u054).
    is_default: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="0", nullable=False
    )
    created_by: Mapped[Optional[str]] = mapped_column(String(256))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        UniqueConstraint("tenant_id", "slug", name="uq_user_groups_tenant_slug"),
    )


class UserGroupMember(Base):
    """Membership of a user (``users.id``) in a ``UserGroup``.

    Rows are removed explicitly when the user or the group is deleted (the FK
    cascades are not enforced on patched SQLite databases).
    """

    __tablename__ = "user_group_members"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    group_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("user_groups.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    user_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    tenant_id: Mapped[str] = mapped_column(
        String(64), nullable=False, default="default", server_default="default"
    )
    added_by: Mapped[Optional[str]] = mapped_column(String(256))
    added_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    __table_args__ = (
        UniqueConstraint("group_id", "user_id", name="uq_user_group_members"),
    )


class AccessGrant(Base):
    """One access rule entry: a group or a user allows or denies one resource.

    ``subject_type`` is ``group`` (``subject_id`` = ``user_groups.id``) or
    ``user`` (``subject_id`` = ``users.id``, a personal rule). ``action`` is
    ``allow`` or ``deny``: across groups deny always wins; a personal rule
    wins over every group rule on the same resource. Every query must filter
    ``subject_type`` explicitly. ``resource_type`` is one of the types in
    ``src/access/store.py`` (``profile``, ``skill``, ``mcp_server``,
    ``native_tool_group``, ``admin_section``) and ``resource_id`` an exact
    slug / area name. No row = the group says nothing about that resource.
    The autoincrement id gives a stable order (default-profile fallback).
    Read by ``src/access/principal.py``, written by ``src/access/store.py``.
    """

    __tablename__ = "access_grants"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[str] = mapped_column(
        String(64), nullable=False, default="default", server_default="default"
    )
    subject_type: Mapped[str] = mapped_column(String(16), nullable=False)
    subject_id: Mapped[str] = mapped_column(String(64), nullable=False)
    resource_type: Mapped[str] = mapped_column(String(32), nullable=False)
    resource_id: Mapped[str] = mapped_column(String(256), nullable=False)
    action: Mapped[str] = mapped_column(
        String(16), nullable=False, default="use", server_default="use"
    )
    created_by: Mapped[Optional[str]] = mapped_column(String(256))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "subject_type",
            "subject_id",
            "resource_type",
            "resource_id",
            "action",
            name="uq_access_grants",
        ),
        Index("ix_access_grants_subject", "tenant_id", "subject_type", "subject_id"),
    )


class ManagedResource(Base):
    """Who created a profile or a skill from the admin panel (Phase 6).

    A user holding the ``profiles`` / ``skills`` admin permission may edit
    the items their groups allow **or** that they created: without this row a
    delegated admin would lose the profile they just created, since no group
    allows it yet. ``resource_type`` is ``profile`` or ``skill``,
    ``resource_id`` the slug / skill name, ``created_by`` the ``users.id``.
    Written and read by ``src/access/manage.py``; the row is removed when the
    item is deleted. Super-admin creations are recorded too (harmless).
    """

    __tablename__ = "managed_resources"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[str] = mapped_column(
        String(64), nullable=False, default="default", server_default="default"
    )
    resource_type: Mapped[str] = mapped_column(String(32), nullable=False)
    resource_id: Mapped[str] = mapped_column(String(256), nullable=False)
    created_by: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "resource_type",
            "resource_id",
            name="uq_managed_resources",
        ),
    )


class UserProfile(Base):
    """Private agent profile created by an end user (access control, Phase 3).

    Usable only by its owner. Stored in the DB (not YAML) so ownership,
    backups and multi-container deployments work without files. ``slug`` is
    generated by the backend (``usr_<owner hash>_<name>``) so it never
    collides with the global YAML profiles; it is unique per tenant.
    Skills, MCP servers and native tool groups are filtered against the
    owner's *current* rules every time the profile is used, so a revoked
    item disappears at once and comes back if re-granted
    (``src/access/private_profiles.py``). Managed via ``/v1/me/profiles``.
    """

    __tablename__ = "user_profiles"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(
        String(64), nullable=False, default="default", server_default="default"
    )
    owner_user_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    slug: Mapped[str] = mapped_column(String(128), nullable=False)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    description: Mapped[Optional[str]] = mapped_column(Text)
    instructions: Mapped[Optional[str]] = mapped_column(Text)
    # JSON lists of ids (skill names, MCP server slugs, native tool groups).
    skills_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    mcp_servers_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    native_tool_groups_json: Mapped[str] = mapped_column(
        Text, nullable=False, default="[]"
    )
    # LLM defaults of the profile ("Modelli LLM", migration y3v4b5t053):
    # ``llm_providers.slug`` and reasoning level off|min|medium|max.
    # NULL = system default (default provider, thinking medium).
    llm_provider: Mapped[Optional[str]] = mapped_column(String(128))
    reasoning_level: Mapped[Optional[str]] = mapped_column(String(8))
    # Colour and symbol of the card (ids from ``src/ui_look.py``, l0o1o2k066);
    # NULL = never chosen, chat-ui derives them.
    color: Mapped[Optional[str]] = mapped_column(String(16))
    symbol: Mapped[Optional[str]] = mapped_column(String(32))
    # Only "private" in v1; "group" / "tenant" reserved for sharing later.
    visibility: Mapped[str] = mapped_column(
        String(16), nullable=False, default="private", server_default="private"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        UniqueConstraint("tenant_id", "slug", name="uq_user_profiles_slug"),
    )


class SsoProvider(Base):
    """Configurazione provider SSO (Microsoft/Google) per tenant."""

    __tablename__ = "sso_providers"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("tenants.id"), nullable=False
    )
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    client_id: Mapped[str] = mapped_column(String(256), nullable=False)
    client_secret_encrypted: Mapped[Optional[str]] = mapped_column(Text)
    directory_tenant_id: Mapped[Optional[str]] = mapped_column(String(64))
    allowed_domains: Mapped[Optional[str]] = mapped_column(Text)
    auto_provision: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default="1"
    )
    default_roles: Mapped[str] = mapped_column(
        Text, default='["user"]', server_default='["user"]'
    )
    enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    validated_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    validated_by_user_id: Mapped[Optional[str]] = mapped_column(
        String(64), ForeignKey("users.id")
    )
    client_secret_expires_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True)
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "provider", name="uq_sso_providers_tenant_provider"
        ),
    )


class UserSsoIdentity(Base):
    """Collegamento tra utente AION e identità esterna SSO."""

    __tablename__ = "user_sso_identities"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False)
    user_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    subject: Mapped[str] = mapped_column(String(256), nullable=False)
    email: Mapped[Optional[str]] = mapped_column(String(256))
    display_name: Mapped[Optional[str]] = mapped_column(String(256))
    access_token_encrypted: Mapped[Optional[str]] = mapped_column(Text)
    token_expires_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True)
    )
    scope: Mapped[Optional[str]] = mapped_column(Text)
    last_login_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "provider",
            "subject",
            name="uq_user_sso_identities_provider_subject",
        ),
        # Fix 0.10: impedisce a un utente di avere due identità dello stesso provider.
        UniqueConstraint(
            "tenant_id",
            "user_id",
            "provider",
            name="uq_user_sso_identities_user_provider",
        ),
    )


class SsoAuthState(Base):
    """Stati di autorizzazione OAuth per l'uso durante il login."""

    __tablename__ = "sso_auth_states"

    state_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    purpose: Mapped[str] = mapped_column(String(32), nullable=False)
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    nonce: Mapped[Optional[str]] = mapped_column(String(64))
    code_verifier_encrypted: Mapped[Optional[str]] = mapped_column(Text)
    user_id: Mapped[Optional[str]] = mapped_column(String(64))
    return_to: Mapped[Optional[str]] = mapped_column(String(2048))
    payload_json: Mapped[Optional[str]] = mapped_column(Text)
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    consumed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))


class AuthSettings(Base):
    """Impostazioni di autenticazione per tenant (§1.1).

    Una riga per tenant. Fonte di verità per login_mode.
    """

    __tablename__ = "auth_settings"

    tenant_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("tenants.id"), primary_key=True
    )
    # Valori: 'password', 'microsoft', 'google'
    login_mode: Mapped[str] = mapped_column(
        String(16), default="password", server_default="password", nullable=False
    )
    # Valori: 'first_setup', 'migration', oppure NULL
    sso_origin: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    migration_started_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Solo informativo; la visibilità è calcolata in tempo reale
    migration_completed_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Se True, cancella password_hash al link (solo per non-admin)
    clear_password_on_link: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default="1", nullable=False
    )
    # 2FA TOTP obbligatorio per il login con password (migration v4w5x6y024)
    totp_required: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="0", nullable=False
    )
    totp_required_changed_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Chi puo' ottenere un nuovo account al primo login SSO (migration z8a9b0c028).
    # Valori: 'open', 'allowlist', 'closed'
    sso_signup_policy: Mapped[str] = mapped_column(
        String(16), default="open", server_default="open", nullable=False
    )
    # JSON list di email complete o domini "@azienda.it" (solo con 'allowlist')
    sso_signup_allowlist: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    updated_by_user_id: Mapped[Optional[str]] = mapped_column(
        String(64), ForeignKey("users.id"), nullable=True
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class WhatsAppChannel(Base):
    """Configurazione del canale WhatsApp (Cloud API) per tenant.

    Una riga per tenant: il numero aziendale collegato all'app Meta del cliente.
    Token, app secret e verify token sono cifrati con ``credential_store``.
    """

    __tablename__ = "whatsapp_channels"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("tenants.id"), nullable=False, unique=True
    )
    enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    waba_id: Mapped[Optional[str]] = mapped_column(String(64))
    phone_number_id: Mapped[Optional[str]] = mapped_column(String(64), index=True)
    display_phone_number: Mapped[Optional[str]] = mapped_column(String(32))
    verified_name: Mapped[Optional[str]] = mapped_column(String(256))
    access_token_encrypted: Mapped[Optional[str]] = mapped_column(Text)
    app_secret_encrypted: Mapped[Optional[str]] = mapped_column(Text)
    verify_token_encrypted: Mapped[Optional[str]] = mapped_column(Text)
    default_profile_slug: Mapped[Optional[str]] = mapped_column(String(128))
    # Thinking level for WhatsApp turns: off | min | medium | max.
    # NULL = system default (AION_DEFAULT_REASONING_EFFORT / AION_THINKING_ENABLED).
    default_thinking_level: Mapped[Optional[str]] = mapped_column(String(8))
    validated_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    validated_by_user_id: Mapped[Optional[str]] = mapped_column(
        String(64), ForeignKey("users.id", ondelete="SET NULL")
    )
    webhook_verified_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True)
    )
    last_webhook_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[Optional[str]] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class WhatsAppIdentity(Base):
    """Collegamento tra un utente WhatsApp (BSUID) e un utente AION."""

    __tablename__ = "whatsapp_identities"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False)
    # Business-scoped user ID di Meta; il numero puo' mancare (username WhatsApp).
    bsuid: Mapped[str] = mapped_column(String(128), nullable=False)
    phone_e164: Mapped[Optional[str]] = mapped_column(String(32))
    wa_profile_name: Mapped[Optional[str]] = mapped_column(String(256))
    user_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    active_conversation_id: Mapped[Optional[str]] = mapped_column(String(64))
    linked_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    last_inbound_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    # JSON list of AttachmentRef dicts (+ ``added_at``) for media received
    # without a caption: they are attached to the user's next text message.
    pending_attachments_json: Mapped[Optional[str]] = mapped_column(Text)

    __table_args__ = (
        UniqueConstraint("tenant_id", "bsuid", name="uq_whatsapp_identities_bsuid"),
        UniqueConstraint("tenant_id", "user_id", name="uq_whatsapp_identities_user"),
    )


class WhatsAppLinkCode(Base):
    """Codici monouso ``COLLEGA <codice>`` generati dalla chat-ui."""

    __tablename__ = "whatsapp_link_codes"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False)
    user_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    # SHA-256 hex del codice normalizzato (maiuscolo, senza spazi).
    code_hash: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    used_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class WhatsAppMessage(Base):
    """Messaggi WhatsApp in entrata/uscita: dedup dei webhook e stato di consegna."""

    __tablename__ = "whatsapp_messages"

    wamid: Mapped[str] = mapped_column(String(256), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False)
    # 'in' | 'out'
    direction: Mapped[str] = mapped_column(String(8), nullable=False)
    bsuid: Mapped[Optional[str]] = mapped_column(String(128))
    conversation_id: Mapped[Optional[str]] = mapped_column(String(64))
    # in: received/processing/done/failed — out: sent/delivered/read/failed
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    error_code: Mapped[Optional[str]] = mapped_column(String(32))
    # Solo inbound, svuotato a fine elaborazione.
    payload_json: Mapped[Optional[str]] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (Index("ix_whatsapp_messages_status", "direction", "status"),)


class SmtpSettings(Base):
    """Server SMTP per le email di piattaforma (migration a9b0c1d029).

    Una riga per tenant. La password e' cifrata con credential_store.
    """

    __tablename__ = "smtp_settings"

    tenant_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("tenants.id"), primary_key=True
    )
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1")
    host: Mapped[Optional[str]] = mapped_column(String(256))
    port: Mapped[int] = mapped_column(Integer, default=587, server_default="587")
    # Valori: 'starttls', 'ssl', 'none'
    security: Mapped[str] = mapped_column(
        String(16), default="starttls", server_default="starttls", nullable=False
    )
    username: Mapped[Optional[str]] = mapped_column(String(256))
    password_encrypted: Mapped[Optional[str]] = mapped_column(Text)
    from_address: Mapped[Optional[str]] = mapped_column(String(256))
    from_name: Mapped[Optional[str]] = mapped_column(String(256))
    reply_to: Mapped[Optional[str]] = mapped_column(String(256))
    # Valori: 'it', 'en'
    email_language: Mapped[str] = mapped_column(
        String(8), default="it", server_default="it", nullable=False
    )
    last_test_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    last_test_ok: Mapped[Optional[bool]] = mapped_column(Boolean)
    last_test_error: Mapped[Optional[str]] = mapped_column(String(64))
    updated_by_user_id: Mapped[Optional[str]] = mapped_column(
        String(64), ForeignKey("users.id"), nullable=True
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class SmbSettings(Base):
    """Global switch and limits of the ``smb_files`` MCP connector (migration e2f3a4b033).

    One row per tenant, written by the admin API (``src/api/admin_smb.py``) and
    read by the MCP server through ``src/tools/smb_files/settings_store.py``.
    The file servers themselves live in :class:`SmbServer` (migration
    f3a4b5c034).  No secret here: each user's Windows credentials live in the
    per-user credential store and reach the MCP process as env at spawn time.
    """

    __tablename__ = "smb_settings"

    tenant_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("tenants.id"), primary_key=True
    )
    # Disabled by default: the connector stays off until the admin opts in.
    enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    max_read_mb: Mapped[int] = mapped_column(Integer, default=25, server_default="25")
    max_write_mb: Mapped[int] = mapped_column(Integer, default=25, server_default="25")
    # How long a local AD-lockout block lasts (see smb_files/auth_guard.py).
    lockout_minutes: Mapped[int] = mapped_column(
        Integer, default=30, server_default="30"
    )
    updated_by_user_id: Mapped[Optional[str]] = mapped_column(
        String(64), ForeignKey("users.id"), nullable=True
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class SmbServer(Base):
    """One Windows file server reachable through ``smb_files`` (migration f3a4b5c034).

    The agent addresses it as ``<alias>/<Share>/<path>``.  Servers sharing a
    ``credential_set`` (typically: the same AD domain) share the user's
    credentials; ``DEFAULT`` maps to the ``SMB_USERNAME``/``SMB_PASSWORD``
    keys, any other set to ``SMB_USERNAME__<SET>``/``SMB_PASSWORD__<SET>``.
    Holds no secret.
    """

    __tablename__ = "smb_servers"
    __table_args__ = (
        UniqueConstraint("tenant_id", "alias", name="uq_smb_servers_tenant_alias"),
        # smbclient caches one session per host: two rows on the same host would
        # silently share a session (and credentials).
        UniqueConstraint("tenant_id", "host", name="uq_smb_servers_tenant_host"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("tenants.id"), nullable=False, index=True
    )
    alias: Mapped[str] = mapped_column(String(32), nullable=False)
    label: Mapped[Optional[str]] = mapped_column(String(128))
    # Stored lowercase: host names are case-insensitive.
    host: Mapped[str] = mapped_column(String(256), nullable=False)
    port: Mapped[int] = mapped_column(Integer, default=445, server_default="445")
    # Used for bare usernames ("mario.rossi" -> "DOMAIN\mario.rossi").
    default_domain: Mapped[Optional[str]] = mapped_column(String(128))
    credential_set: Mapped[str] = mapped_column(
        String(24), default="DEFAULT", server_default="DEFAULT", nullable=False
    )
    # JSON list: [{"name": "Documenti", "read_only": false, "label": "..."}]
    shares_json: Mapped[str] = mapped_column(
        Text, default="[]", server_default="[]", nullable=False
    )
    # Values: 'ntlm', 'negotiate' (negotiate prepares the Kerberos roadmap).
    auth_protocol: Mapped[str] = mapped_column(
        String(16), default="ntlm", server_default="ntlm", nullable=False
    )
    require_encryption: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="0"
    )
    # Lets the admin take one server offline without losing its configuration.
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1")
    sort_order: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    last_test_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    last_test_ok: Mapped[Optional[bool]] = mapped_column(Boolean)
    last_test_error: Mapped[Optional[str]] = mapped_column(String(64))
    updated_by_user_id: Mapped[Optional[str]] = mapped_column(
        String(64), ForeignKey("users.id"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class PasswordSetupToken(Base):
    """Link monouso inviati via email per impostare la password.

    Si salva solo lo SHA-256 del token: il valore in chiaro esiste solo
    nell'email inviata all'utente (migration a9b0c1d029).
    """

    __tablename__ = "password_setup_tokens"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False)
    user_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    # Valori: 'invite', 'reset', 'migration'
    purpose: Mapped[str] = mapped_column(String(16), nullable=False)
    # NULL = richiesta self-service ("Password dimenticata?")
    created_by_user_id: Mapped[Optional[str]] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    sent_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    # Codice dell'errore SMTP se l'invio e' fallito (es. smtp_auth_failed)
    send_error: Mapped[Optional[str]] = mapped_column(String(64))
    consumed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))


class Extension(Base):
    """Registered extension of AION Agents, e.g. AION Apps (migration i7n8o9p037).

    Agents is the control plane; an extension is a separate product (own URL)
    that is shown in the navigation and acts on Agents through a dedicated
    service account. The row never holds a secret: the extension's API key
    lives in ``api_keys`` (hash only) and is shown once at pairing time.
    """

    __tablename__ = "extensions"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("tenants.id"), nullable=False
    )
    # Stable machine name; also the suffix of the service account (svc-ext-<slug>).
    slug: Mapped[str] = mapped_column(String(64), nullable=False)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    url: Mapped[str] = mapped_column(String(512), nullable=False)
    # Lucide icon name or a short emoji; rendered by the UIs, never fetched.
    icon: Mapped[Optional[str]] = mapped_column(String(64))
    # pending (registered, not paired) | active | disabled
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="pending", server_default="pending"
    )
    # Who sees the navigation entry: "admins" or "all" (signed-in users).
    visible_to: Mapped[str] = mapped_column(
        String(16), nullable=False, default="admins", server_default="admins"
    )
    # Service account created at pairing; SET NULL if an admin deletes it.
    service_account_id: Mapped[Optional[str]] = mapped_column(
        String(64), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    # Scopes minted into the extension key at pairing/rotation (JSON list).
    scopes_json: Mapped[str] = mapped_column(
        "scopes", Text, nullable=False, default="[]", server_default="[]"
    )
    created_by: Mapped[Optional[str]] = mapped_column(String(256))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    paired_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        Index("ux_extensions_tenant_slug", "tenant_id", "slug", unique=True),
    )


class ExtensionPairingCode(Base):
    """One-time pairing code issued by an admin for an extension (migration i7n8o9p037).

    Only the SHA-256 of the secret part is stored. A code is single use, short
    lived and burns after ``max_attempts`` wrong guesses.
    """

    __tablename__ = "extension_pairing_codes"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("tenants.id"), nullable=False
    )
    extension_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("extensions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    # Public lookup part of the code (``aionpair_<prefix>_<secret>``).
    prefix: Mapped[str] = mapped_column(String(16), nullable=False)
    code_hash: Mapped[str] = mapped_column(String(128), nullable=False)
    created_by: Mapped[Optional[str]] = mapped_column(String(256))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    used_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    max_attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, default=5, server_default="5"
    )
    # Set when the code is invalidated early (admin revoke, too many attempts).
    revoked_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))

    __table_args__ = (Index("ux_ext_pairing_prefix", "prefix", unique=True),)


class BrandingSettings(Base):
    """Tenant branding colours shown by chat-ui and admin-ui (migration b7r8n9d038).

    One row per tenant, edited from admin-ui (Settings -> Brand) via
    ``/admin/branding`` and exposed pre-login by the public ``GET /branding``.
    A NULL colour means "use the AION default" for that theme; the frontends
    fall back from dark to light when only the light colour is set.
    """

    __tablename__ = "branding_settings"

    tenant_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("tenants.id"), primary_key=True
    )
    # Hex colour "#rrggbb" applied to --primary & co. in the light theme.
    primary_color_light: Mapped[Optional[str]] = mapped_column(String(7))
    # Hex colour "#rrggbb" for the dark theme (NULL -> reuse the light one).
    primary_color_dark: Mapped[Optional[str]] = mapped_column(String(7))
    updated_by_user_id: Mapped[Optional[str]] = mapped_column(
        String(64), ForeignKey("users.id"), nullable=True
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class BrandingAsset(Base):
    """Tenant branding image (logo / favicon) stored as bytes (migration b7r8n9d038).

    Images live in the DB rather than on the data volume so they are part of
    every backup and need no path handling. They are small by construction
    (size limits enforced in ``src/branding/service.py``).
    ``kind`` is one of ``logo_light``, ``logo_dark``, ``favicon``.
    """

    __tablename__ = "branding_assets"

    tenant_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("tenants.id"), primary_key=True
    )
    kind: Mapped[str] = mapped_column(String(16), primary_key=True)
    # MIME type detected from the magic bytes at upload time, never the client header.
    mime: Mapped[str] = mapped_column(String(64), nullable=False)
    data: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    # Hex sha256 of ``data``: used as ETag and as cache-busting ``?v=`` in URLs.
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    size: Mapped[int] = mapped_column(Integer, nullable=False)
    updated_by_user_id: Mapped[Optional[str]] = mapped_column(
        String(64), ForeignKey("users.id"), nullable=True
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
