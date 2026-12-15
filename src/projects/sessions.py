"""Bind chat sessions to their project folder (``PLAN_projects.md`` §5, phase 1).

``src.session_workspace`` resolves session folders synchronously and never
reads the DB. The async backend therefore *primes* it: before a chat writes
anything (agent build, uploads, file listings, purge) ``prime_session_root``
reads ``conversations.project_id`` once and records the binding, so the
session lives in ``data/projects/<slug>/sessions/<id>/`` instead of
``data/sessions/<id>/``.

Only the ``project_id`` column counts: the legacy SQL QueryMemory link
(``metadata["sql_query_project"]``) never moves a chat folder, so classic
chats keep their current folders. A chat never changes project (§5.5): once
bound, the binding is not re-read.

Also hands the session location to processes started for the session (MCP
workers, sandbox subprocesses and containers) through ``session_process_env``.
"""

from __future__ import annotations

import logging
from typing import Dict, Optional

from src.session_workspace import (
    bind_session_project,
    ensure_project_dirs,
    normalize_session_id,
    session_project_root,
    session_project_slug,
    session_binding,
    session_root,
)

logger = logging.getLogger("aion.projects.sessions")


async def project_slug_for_conversation(session_id: str) -> tuple[bool, Optional[str]]:
    """``(row_exists, slug)`` for a conversation: ``slug`` from
    ``conversations.project_id`` (``None`` for classic chats). A missing row
    or an unavailable DB answers ``(False, None)``."""
    try:
        from sqlalchemy import select

        from src.data.engine import get_async_session_maker
        from src.data.models import Conversation, Project

        async with get_async_session_maker()() as session:
            row = (
                await session.execute(
                    select(Conversation.id, Project.slug)
                    .outerjoin(Project, Project.id == Conversation.project_id)
                    .where(Conversation.id == session_id)
                )
            ).first()
        if row is None:
            return False, None
        return True, row[1]
    except Exception as exc:  # DB unavailable: fall back to the disk probe
        logger.debug("project lookup for session %s failed: %s", session_id[:8], exc)
        return False, None


async def prime_session_root(session_id: str) -> Optional[str]:
    """Make the session resolve to its project folder; return the slug.

    Idempotent and cheap after the first call: the binding is cached, also
    "classic chat" once the conversation row exists (a chat never changes
    project). Before the row exists nothing is cached, so the chat can still
    be bound when it is created. Invalid ids are ignored (``None``).
    """
    try:
        sid = normalize_session_id(session_id)
    except ValueError:
        return None
    known, bound = session_binding(sid)
    if known:
        return bound
    exists, slug = await project_slug_for_conversation(sid)
    if slug:
        ensure_project_dirs(slug)
        bind_session_project(sid, slug)
    elif exists:
        bind_session_project(sid, None)
    return slug


def session_process_env(session_id: str) -> Dict[str, str]:
    """Env vars telling a process started for ``session_id`` where it lives.

    ``AION_SESSION_ROOT`` (absolute session folder) for every session;
    ``AION_PROJECT_SLUG`` / ``AION_PROJECT_ROOT`` (read-only context) for
    project chats; ``AION_AGENT_ROOT`` (read-only agent documents) when the
    chat's agent has a documents folder. ``src.session_workspace`` honours them only when
    ``AION_CHAT_SESSION_ID`` names the same session.
    """
    try:
        sid = normalize_session_id(session_id)
    except ValueError:
        return {}
    env = {"AION_SESSION_ROOT": str(session_root(sid))}
    slug = session_project_slug(sid)
    proot = session_project_root(sid)
    if slug and proot is not None:
        env["AION_PROJECT_SLUG"] = slug
        env["AION_PROJECT_ROOT"] = str(proot)
    # Agent knowledge documents (read-only ``agent/``): the agent folder of
    # the chat's current global agent, bound by ``get_agent`` each turn.
    from src.session_workspace import session_agent_root

    aroot = session_agent_root(sid)
    if aroot is not None:
        env["AION_AGENT_ROOT"] = str(aroot)
    return env
