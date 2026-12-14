"""Per-tenant project limits (``PLAN_projects.md`` §10b, decision A6).

Limits live in the DB (``project_settings``, one row per tenant) and are
edited only from the admin panel (page Progetti, from phase 6), never through
environment variables, so a change applies without restarting. Reads go
through a short in-process cache (the backend runs with ``--workers 1``);
``update_settings`` clears it.

Used by ``src.projects.service`` (members limit) and, from phase 3, by the
document upload checks. There is deliberately no limit on the number of
projects a user may create.
"""

from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from src.data.engine import get_async_session_maker
from src.data.models import ProjectSettings

# File types the extraction pipeline can read (phase 3); others are refused.
DEFAULT_ALLOWED_TYPES: Tuple[str, ...] = (
    "pdf",
    "docx",
    "doc",
    "xlsx",
    "xls",
    "csv",
    "pptx",
    "txt",
    "md",
    "json",
    "png",
    "jpg",
)

_CACHE_TTL_SEC = 30.0
# tenant -> (expires_at monotonic, limits)
_CACHE: Dict[str, Tuple[float, "ProjectLimits"]] = {}

_INT_FIELDS = (
    "max_document_mb",
    "max_documents",
    "max_storage_mb",
    "max_pages",
    "max_members",
    "max_soul_chars",
)


@dataclass(frozen=True)
class ProjectLimits:
    """Effective limits of a tenant (defaults when no row exists)."""

    tenant_id: str
    max_document_mb: int = 50
    max_documents: int = 200
    max_storage_mb: int = 1024
    max_pages: int = 1000
    allowed_types: Tuple[str, ...] = field(default=DEFAULT_ALLOWED_TYPES)
    max_members: int = 100
    max_soul_chars: int = 12000

    def as_dict(self) -> Dict[str, Any]:
        out = asdict(self)
        out["allowed_types"] = list(self.allowed_types)
        return out


def _parse_types(raw: Optional[str]) -> Tuple[str, ...]:
    """Allowed extensions from the JSON column (``NULL``/invalid = defaults)."""
    if not raw:
        return DEFAULT_ALLOWED_TYPES
    try:
        items = json.loads(raw)
    except (TypeError, ValueError):
        return DEFAULT_ALLOWED_TYPES
    clean = tuple(str(x).strip().lower().lstrip(".") for x in items if str(x).strip())
    return clean or DEFAULT_ALLOWED_TYPES


def clear_settings_cache() -> None:
    """Forget the cached limits (tests, after an update)."""
    _CACHE.clear()


async def get_settings(tenant_id: str) -> ProjectLimits:
    """Effective limits of ``tenant_id`` (cached for 30 s)."""
    now = time.monotonic()
    hit = _CACHE.get(tenant_id)
    if hit is not None and hit[0] > now:
        return hit[1]
    async with get_async_session_maker()() as session:
        row = await session.get(ProjectSettings, tenant_id)
    if row is None:
        limits = ProjectLimits(tenant_id=tenant_id)
    else:
        limits = ProjectLimits(
            tenant_id=tenant_id,
            allowed_types=_parse_types(row.allowed_types),
            **{f: int(getattr(row, f)) for f in _INT_FIELDS},
        )
    _CACHE[tenant_id] = (now + _CACHE_TTL_SEC, limits)
    return limits


async def update_settings(tenant_id: str, patch: Dict[str, Any]) -> ProjectLimits:
    """Apply an admin change (only known keys; integers must be >= 1).

    Lowering a limit never touches existing documents or members: only new
    uploads / invitations are blocked (§10b). Raises ``ValueError`` with the
    offending key on invalid values.
    """
    async with get_async_session_maker()() as session:
        row = await session.get(ProjectSettings, tenant_id)
        if row is None:
            row = ProjectSettings(tenant_id=tenant_id)
            session.add(row)
        for key in _INT_FIELDS:
            if key in patch and patch[key] is not None:
                value = int(patch[key])
                if value < 1:
                    raise ValueError(key)
                setattr(row, key, value)
        if "allowed_types" in patch:
            types: Optional[List[str]] = patch["allowed_types"]
            row.allowed_types = (
                json.dumps([str(t).strip().lower().lstrip(".") for t in types])
                if types
                else None
            )
        await session.commit()
    _CACHE.pop(tenant_id, None)
    return await get_settings(tenant_id)
