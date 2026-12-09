"""DTOs for SQL QueryMemory API and tools."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from pydantic import BaseModel


class SqlQueryHit(BaseModel):
    id: int
    user_request: str
    sql_text: str
    is_verified: bool
    success_count: int
    score: float
    # Database the query ran on (``<server>:<host>/<db>``; None = unknown).
    database_key: Optional[str] = None
    tables_used: Optional[List[str]] = None
    metadata: Optional[Dict[str, Any]] = None


class TenantSqlQmSettingsOut(BaseModel):
    tenant_id: str
    sql_default_scope: str = "per_user"
    sql_auto_learn: bool = True
    sql_search_before_run: bool = True


class TenantSqlQmSettingsPatch(BaseModel):
    sql_default_scope: Optional[str] = None  # shared | per_user
    sql_auto_learn: Optional[bool] = None
    sql_search_before_run: Optional[bool] = None
