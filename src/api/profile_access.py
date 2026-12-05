"""HTTP-facing helpers for per-user profile access.

Thin wrappers over ``src.access`` (the single decision point) kept for the
existing call sites: chat endpoints, conversations, cron, a2a, Telegram and
WhatsApp. They work the same for chat tokens and API keys (a key acts as its
owner). New code should use ``src.access`` directly.
"""

from __future__ import annotations

import logging
from typing import List, Optional

from fastapi import HTTPException

from src.access.policy import (
    DEFAULT_PROFILE_SLUG as _DEFAULT_PROFILE_SLUG,  # noqa: F401 (compat export)
)
from src.access.policy import ProfileAccessDenied, resolve_profile_for
from src.access.principal import load_principal, resolve_user_row_id


logger = logging.getLogger("aion.profile_access")


async def allowed_profile_slugs(user_row_id: Optional[str]) -> List[str]:
    """Allowed slugs for ``users.id``; empty list = no restriction (legacy shape).

    Deprecated: it cannot express "no profile at all" (also ``[]``). Use
    ``load_principal(...).allowed_ids("profile")`` (``None`` = no limit) instead.
    """
    principal = await load_principal(user_row_id)
    return list(principal.allowed_ids("profile") or [])


async def user_row_id_for(
    user_id: Optional[str], tenant_id: str = "default"
) -> Optional[str]:
    """``users.id`` from the chat identifier (or the id itself); see
    ``src.access.principal.resolve_user_row_id``."""
    return await resolve_user_row_id(user_id, tenant_id)


async def enforce_profile_access(user_row_id: Optional[str], profile_name: str) -> str:
    """Profile to use for the request; 403 ``profile_not_allowed`` if denied."""
    principal = await load_principal(user_row_id)
    try:
        return resolve_profile_for(principal, profile_name)
    except ProfileAccessDenied:
        raise HTTPException(
            403,
            detail={
                "code": "profile_not_allowed",
                "message": f"Profile '{profile_name}' is not allowed for this user",
            },
        ) from None


async def enforce_auth_profile_access(auth, profile_name: str) -> str:
    """Like ``enforce_profile_access`` but also honours the app limit (issue #197).

    For an on-behalf-of token (``auth.via == "app_obo"``) the profile must be in
    the app's allow-list *and* allowed for the real user (checked by
    ``enforce_profile_access``); for every other identity this is exactly
    ``enforce_profile_access(auth.user_row_id, ...)``.
    """
    if getattr(auth, "via", None) == "app_obo":
        app_profiles = list(getattr(auth, "app_profiles", []) or [])
        if "*" not in app_profiles:
            from src.agent_profile import ProfileNotFoundError, profile_manager

            try:
                slug = profile_manager.resolve_profile(profile_name).slug
            except ProfileNotFoundError:
                slug = profile_name
            if slug not in app_profiles:
                # The implicit default profile falls back to the app's first one.
                if slug == _DEFAULT_PROFILE_SLUG and app_profiles:
                    profile_name = app_profiles[0]
                else:
                    logger.warning(
                        "app %s denied access to profile %s", auth.app_id, slug
                    )
                    raise HTTPException(
                        status_code=403,
                        detail={"code": "profile_not_allowed", "profile": slug},
                    )
    return await enforce_profile_access(auth.user_row_id, profile_name)
