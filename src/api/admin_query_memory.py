"""Admin API for SQL QueryMemory: cross-user list / verify / delete of the
saved queries, memory debug endpoints reserved to super-admins.

The legacy project routes (``/admin/query-memory/projects*``) were removed in
projects phase 6: the admin page Progetti uses ``src/api/admin_projects.py``.
"""

from __future__ import annotations

import os
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query

from src.api.auth_login import require_admin_role
from src.memory.sql_query_memory import sql_query_memory, sql_query_memory_enabled

router = APIRouter(prefix="/query-memory", tags=["admin-query-memory"])


def _tenant() -> str:
    return (os.getenv("AION_DEFAULT_TENANT_ID") or "default").strip() or "default"


@router.get("/queries")
async def admin_list_queries(
    owner: Optional[str] = Query(None, description="Owner identifier filter"),
    q: Optional[str] = None,
    limit: int = Query(100, ge=1, le=500),
    _admin=Depends(require_admin_role),
) -> List[Dict[str, Any]]:
    """Super-admin debug list: saved SQL queries of every user, with owner
    (queries are personal since projects phase 4)."""
    if not sql_query_memory_enabled():
        return []
    return await sql_query_memory.admin_list_queries(
        tenant_id=_tenant(), owner=owner, q=q, limit=limit
    )


@router.post("/queries/{entry_id}/verify")
async def admin_verify_query(entry_id: int, _admin=Depends(require_admin_role)):
    """Mark any query of the tenant as verified (super-admin)."""
    ok, err = await sql_query_memory.update_entry(
        entry_id, is_verified=True, tenant_id=_tenant(), admin=True
    )
    if not ok:
        raise HTTPException(status_code=404, detail=err or "Not found")
    return {"status": "ok"}


@router.delete("/queries/{entry_id}")
async def admin_delete_query(entry_id: int, _admin=Depends(require_admin_role)):
    """Delete any query of the tenant (super-admin)."""
    ok, err = await sql_query_memory.delete_entry(
        entry_id, tenant_id=_tenant(), admin=True
    )
    if not ok:
        raise HTTPException(status_code=404, detail=err or "Not found")
    return {"status": "ok"}
