"""HTTP guard for the chat-ui functions governed by ``chat_feature`` rules.

Phase 6 of ``PLAN_access_control.md``: a user may create private profiles,
schedule their own jobs, link WhatsApp and create / link Telegram bots only
when one of their groups allows the matching ``chat_feature`` (and none
denies it). The admin-panel counterparts are separate ``admin_section``
permissions. The rule itself lives in ``src.access.policy.can_use_feature``;
this module only turns a refusal into ``403 feature_not_allowed``.

Used as a router or endpoint dependency by ``src/api/cron_user.py``,
``src/api/v1/me_telegram.py``, ``src/api/v1/whatsapp.py`` and
``src/api/v1/me_profiles.py``. API keys act as their owner, like everywhere.
"""

from __future__ import annotations

from fastapi import Depends, HTTPException

from src.api.auth_login import ChatAuthIdentity, require_chat_auth


async def ensure_chat_feature(auth: ChatAuthIdentity, feature: str) -> None:
    """Raise ``403 {"code": "feature_not_allowed", "feature": ...}`` unless the
    caller may use ``feature`` (one of ``src.access.policy.CHAT_FEATURES``)."""
    from src.access.policy import can_use_feature
    from src.access.principal import load_principal_for

    principal = await load_principal_for(auth.user_row_id or auth.identifier)
    if not can_use_feature(principal, feature):
        raise HTTPException(
            403,
            detail={
                "code": "feature_not_allowed",
                "feature": feature,
                "message": "This function is not enabled for your account",
            },
        )


def require_chat_feature(feature: str):
    """FastAPI dependency factory: ``Depends(require_chat_feature("schedules"))``.

    Returns the caller's ``ChatAuthIdentity`` (so it can replace
    ``require_chat_auth`` in an endpoint signature).
    """

    async def _dep(
        auth: ChatAuthIdentity = Depends(require_chat_auth),
    ) -> ChatAuthIdentity:
        await ensure_chat_feature(auth, feature)
        return auth

    return _dep
