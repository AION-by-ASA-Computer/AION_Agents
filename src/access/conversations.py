"""Central access policy for conversations (sharing + collaboration).

Before chat sharing every endpoint checked ``Conversation.user_id == caller``
in its own way (``owned_by``, ``assert_conversation_access``, ad-hoc SQL
comparisons). Collaborative project chats make that rule incomplete, so every
reader/writer must ask this module instead: it is the single place that knows
whether a caller is the **owner**, a **member of the project** the chat is
shared with, or has no access at all.

Rules (docs/security/chat-sharing.md):

* owner: ``conversations.user_id`` matches the caller's chat identity
  (``sanitize_user_id``; API keys are ``apikey_<id>`` as before);
* project member: the chat has a ``project_id``, ``visibility == "project"``,
  the project is active, the caller is a member/owner of the project and has
  the ``projects`` chat feature. The super-admin shortcut of project access does
  **not** apply here: an admin who is not a member cannot read shared chats;
* side threads and sub-agent transcripts remain private to their creator
  (only the owner branch above applies) — they may contain delegated tool
  output or a private conversation branch;
* public links use a separate read-only path (``src/api/public_shares.py``)
  and never get write capabilities.

The backend runs with ``--workers 1``; decisions here are computed from the DB
per request (no cross-request authorization cache) so removing a member,
hiding a chat or revoking a feature applies immediately.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any, Dict, Optional

from src.identity import sanitize_user_id
from src.projects.overview import is_overview_metadata

VISIBILITY_PRIVATE = "private"
VISIBILITY_PROJECT = "project"
VISIBILITIES = (VISIBILITY_PRIVATE, VISIBILITY_PROJECT)

ROLE_OWNER = "owner"
ROLE_PROJECT_MEMBER = "project_member"
ROLE_PUBLIC = "public"
ROLE_NONE = "none"

FEATURE_PROJECTS = "projects"


@dataclass(frozen=True)
class ConversationAccess:
    """Capabilities of one caller on one conversation.

    ``access`` is always a value object, even when the caller has no access
    (``can_read`` and every other flag are False); callers answer 404 so they
    never reveal whether the chat exists.
    """

    role: str = ROLE_NONE
    is_owner: bool = False
    can_read: bool = False
    can_send_turn: bool = False
    can_stop_turn: bool = False
    can_manage_chat: bool = False
    can_share: bool = False
    can_delete: bool = False
    can_manage_messages: bool = False
    can_read_files: bool = False
    can_write_files: bool = False
    can_create_side_thread: bool = False
    can_export: bool = False
    can_rate: bool = False
    can_approve_tools: bool = False
    can_read_subagents: bool = False
    project_id: Optional[int] = None

    def as_dict(self) -> Dict[str, Any]:
        return {
            "role": self.role,
            "is_owner": self.is_owner,
            "can_read": self.can_read,
            "can_send_turn": self.can_send_turn,
            "can_stop_turn": self.can_stop_turn,
            "can_manage_chat": self.can_manage_chat,
            "can_share": self.can_share,
            "can_delete": self.can_delete,
            "can_manage_messages": self.can_manage_messages,
            "can_read_files": self.can_read_files,
            "can_write_files": self.can_write_files,
            "can_create_side_thread": self.can_create_side_thread,
            "can_export": self.can_export,
            "can_rate": self.can_rate,
        }


NO_ACCESS = ConversationAccess()


def owner_access(project_id: Optional[int] = None) -> ConversationAccess:
    """Full capabilities of the conversation owner."""
    return ConversationAccess(
        role=ROLE_OWNER,
        is_owner=True,
        can_read=True,
        can_send_turn=True,
        can_stop_turn=True,
        can_manage_chat=True,
        can_share=True,
        can_delete=True,
        can_manage_messages=True,
        can_read_files=True,
        can_write_files=True,
        can_create_side_thread=True,
        can_export=True,
        can_rate=True,
        can_approve_tools=True,
        can_read_subagents=True,
        project_id=project_id,
    )


def project_member_access(project_id: int) -> ConversationAccess:
    """Collaborator capabilities on a project-shared conversation.

    A member can read, receive realtime updates, send new turns and use the
    conversation's shared session files. Destructive/metadata/visibility
    actions stay with the owner; stopping a turn is restricted to the turn
    initiator by the chat endpoints (``can_stop_turn`` is false as a generic
    capability and checked against the active run's initiator).
    """
    return ConversationAccess(
        role=ROLE_PROJECT_MEMBER,
        is_owner=False,
        can_read=True,
        can_send_turn=True,
        can_stop_turn=False,
        can_manage_chat=False,
        can_share=False,
        can_delete=False,
        can_manage_messages=False,
        can_read_files=True,
        can_write_files=True,
        can_create_side_thread=False,
        can_export=False,
        can_rate=False,
        can_approve_tools=False,  # only the turn initiator may approve (checked per turn)
        can_read_subagents=False,
        project_id=project_id,
    )


def public_access(project_id: Optional[int] = None) -> ConversationAccess:
    """Read-only capabilities of a valid public share link."""
    return ConversationAccess(
        role=ROLE_PUBLIC,
        is_owner=False,
        can_read=True,
        can_send_turn=False,
        can_stop_turn=False,
        can_manage_chat=False,
        can_share=False,
        can_delete=False,
        can_manage_messages=False,
        can_read_files=False,
        can_write_files=False,
        can_create_side_thread=False,
        can_export=False,
        can_rate=False,
        can_approve_tools=False,
        can_read_subagents=False,
        project_id=project_id,
    )


def _tenant(tenant_id: Optional[str]) -> str:
    import os

    return (
        tenant_id or os.getenv("AION_DEFAULT_TENANT_ID") or "default"
    ).strip() or "default"


async def project_member_allowed(caller: str, project_id: int, tenant_id: str) -> bool:
    """True if ``caller`` is an actual member/owner of active ``project_id``
    with the ``projects`` chat feature (no super-admin bypass)."""
    from sqlalchemy import select

    from src.access.policy import can_use_feature
    from src.access.principal import load_principal_for, resolve_user_row_id
    from src.data.engine import get_async_session_maker
    from src.data.models import Project, ProjectMember

    row_id = await resolve_user_row_id(caller, tenant_id)
    if not row_id:
        return False
    async with get_async_session_maker()() as session:
        project = await session.get(Project, project_id)
        if (
            project is None
            or project.tenant_id != tenant_id
            or project.archived_at is not None
        ):
            return False
        member = (
            await session.execute(
                select(ProjectMember.id)
                .where(
                    ProjectMember.project_id == project_id,
                    ProjectMember.user_id == row_id,
                )
                .limit(1)
            )
        ).first()
        if member is None and project.owner_user_id != row_id:
            return False
    try:
        principal = await load_principal_for(row_id, tenant_id)
        return can_use_feature(principal, FEATURE_PROJECTS)
    except Exception:
        return False


async def resolve_conversation_access(
    conversation: Any,
    caller: Optional[str],
    *,
    tenant_id: Optional[str] = None,
) -> ConversationAccess:
    """Capabilities of ``caller`` on an already loaded ``Conversation`` row.

    ``conversation`` may be ``None`` (missing row → no access). The owner
    always keeps access to their own chat, even if they later leave the
    project; sharing with the project is evaluated against current membership.
    """
    if conversation is None or not (caller or "").strip():
        return NO_ACCESS
    tenant = _tenant(tenant_id)
    if (getattr(conversation, "tenant_id", None) or "default") != tenant:
        return NO_ACCESS
    caller_key = sanitize_user_id(caller)
    owner_key = sanitize_user_id(getattr(conversation, "user_id", "") or "")
    project_id = getattr(conversation, "project_id", None)
    # A project assistant chat quotes its owner's private chats: it can never
    # be shared, whatever its visibility column says.
    overview = is_overview_metadata(getattr(conversation, "metadata_json", None))
    if caller_key == owner_key:
        access = owner_access(project_id)
        return replace(access, can_share=False) if overview else access
    if overview:
        return NO_ACCESS
    # Side threads and sub-agent transcripts stay private to their creator.
    if getattr(conversation, "parent_conversation_id", None) or getattr(
        conversation, "spawned_by_conversation_id", None
    ):
        return NO_ACCESS
    if (
        project_id is None
        or (getattr(conversation, "visibility", None) or VISIBILITY_PRIVATE)
        != VISIBILITY_PROJECT
    ):
        return NO_ACCESS
    if await project_member_allowed(caller_key, int(project_id), tenant):
        return project_member_access(int(project_id))
    return NO_ACCESS


async def get_conversation_access(
    conversation_id: str,
    caller: Optional[str],
    *,
    tenant_id: Optional[str] = None,
) -> tuple[Any, ConversationAccess]:
    """Load the conversation row and compute the caller's access.

    Returns ``(row, access)``; ``row`` is ``None`` when it does not exist or
    belongs to another tenant (use 404 without revealing existence).
    """
    from src.data.engine import get_async_session_maker
    from src.data.models import Conversation

    if not (conversation_id or "").strip():
        return None, NO_ACCESS
    async with get_async_session_maker()() as session:
        row = await session.get(Conversation, conversation_id)
    access = await resolve_conversation_access(row, caller, tenant_id=tenant_id)
    return row, access


def is_owner(
    conversation: Any, caller: Optional[str], *, tenant_id: Optional[str] = None
) -> bool:
    """Pure owner check (no DB), same identity rule as the access module."""
    if conversation is None or not (caller or "").strip():
        return False
    tenant = _tenant(tenant_id)
    if (getattr(conversation, "tenant_id", None) or "default") != tenant:
        return False
    return sanitize_user_id(
        getattr(conversation, "user_id", "") or ""
    ) == sanitize_user_id(caller)
