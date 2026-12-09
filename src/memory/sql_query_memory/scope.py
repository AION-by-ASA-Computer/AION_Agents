"""Tenant helpers for SQL QueryMemory.

Since phase 4 of ``PLAN_projects_phases.md`` saved queries are personal
(owner + database, see ``database_key.py``): the old per-project scope modes
(``shared`` / ``per_user``, ``__shared__`` key) are gone. What remains:

- ``default_tenant_id``: tenant of the single-tenant deployment;
- ``env_default_scope``: default value still reported by the tenant settings
  DTO (legacy field, no longer read when saving or searching).
"""

from __future__ import annotations

import os


def default_tenant_id() -> str:
    """Tenant id from ``AION_DEFAULT_TENANT_ID`` (``default`` when unset)."""
    return (os.getenv("AION_DEFAULT_TENANT_ID") or "default").strip() or "default"


def env_default_scope() -> str:
    """Legacy ``sql_default_scope`` value for the tenant settings DTO."""
    raw = (os.getenv("AION_SQL_QM_DEFAULT_SCOPE") or "per_user").strip().lower()
    return raw if raw in ("shared", "per_user") else "per_user"
