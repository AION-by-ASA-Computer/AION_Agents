"""The project a conversation belongs to (``PLAN_projects.md`` §4).

One helper instead of ad-hoc reads scattered in the code: the new link is the
``conversations.project_id`` column (written from phase 2, fixed at the first
request of a chat). Since phase 4 it is the only link: the legacy slug in
``conversations.metadata["sql_query_project"]`` never makes a chat a project
chat (old rows may still carry it; it is ignored).
"""

from __future__ import annotations

from typing import Optional

from src.data.models import Conversation, Project


async def get_conversation_project(conversation: Conversation) -> Optional[Project]:
    """Project of ``conversation`` from ``project_id``. ``None`` for classic
    chats (whatever their legacy metadata says) or a project that no longer
    exists."""
    from src.projects.service import get_project

    if conversation.project_id is None:
        return None
    return await get_project(conversation.project_id)
