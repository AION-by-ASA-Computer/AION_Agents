"""Small DB lookups on ``llm_providers`` shared by the profile APIs.

Used to validate the per-profile LLM default (admin ``POST /admin/profiles``
and ``/v1/me/profiles``, see ``src/runtime/profile_llm.py``) before it is
stored, so a typo cannot silently send a profile's chats to the system default.
"""

from __future__ import annotations

from sqlalchemy import select

# ``get_agent`` reads providers of the deployment tenant "default" (see
# ``src/main.py``): validation must look in the same place.
_PROVIDER_TENANT = "default"


async def provider_slug_exists(slug: str) -> bool:
    """True when an LLM provider with this slug exists (enabled or not)."""
    from src.data.engine import get_async_session_maker
    from src.data.models import LlmProvider

    async with get_async_session_maker()() as session:
        found = (
            await session.execute(
                select(LlmProvider.id)
                .where(
                    LlmProvider.tenant_id == _PROVIDER_TENANT,
                    LlmProvider.slug == slug,
                )
                .limit(1)
            )
        ).scalar_one_or_none()
    return found is not None
