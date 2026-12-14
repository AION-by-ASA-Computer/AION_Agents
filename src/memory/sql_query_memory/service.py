"""SQL QueryMemory: persistent validated SELECT cache with hybrid retrieval.

Saved queries are **personal** (phase 4 of ``PLAN_projects_phases.md``):
keyed by owner + database, the same in classic and project chats; see the
"Saved queries" section below.

The legacy project APIs that lived here (``/v1/query-memory/projects*``,
``/admin/query-memory/projects*``, auto-joined ``default`` project) were
removed in phase 6: projects are workspaces managed by ``src/projects/``.
"""

from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from sqlalchemy import delete, or_, select, update

from src.data.engine import get_async_session_maker
from src.data.models import CachedSqlQuery, TenantQueryMemorySettings
from src.projects import service as project_svc
from src.identity import sanitize_user_id

from .embedding import (
    bytes_to_embedding,
    cosine_similarity,
    embedding_to_bytes,
    get_embedding,
)
from .fingerprint import (
    build_save_metadata,
    normalize_request_intent,
    normalize_request_text,
    sql_fingerprint,
)
from .models import SqlQueryHit, TenantSqlQmSettingsOut
from .scope import default_tenant_id, env_default_scope

logger = logging.getLogger(__name__)


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, str(default)))
    except ValueError:
        return default


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except ValueError:
        return default


def sql_query_memory_enabled() -> bool:
    return os.getenv("AION_SQL_QM_ENABLED", "1").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )


class SqlQueryMemoryService:
    # Explicit override (tests patch it); ``None`` = the current factory.
    _session_maker_override = None

    @property
    def session_maker(self):
        """Current session factory, read on every use: the module-level
        singleton must follow engine re-inits (tests, DB switch) instead of
        keeping the factory that existed at import time."""
        return self._session_maker_override or get_async_session_maker()

    @session_maker.setter
    def session_maker(self, value) -> None:
        # ``patch.object`` restores the attribute by assigning the value it
        # read (the current factory): treat that as "no override" so the
        # singleton keeps following engine re-inits afterwards.
        current = get_async_session_maker()
        self._session_maker_override = None if value is current else value

    @session_maker.deleter
    def session_maker(self) -> None:
        self._session_maker_override = None

    async def get_tenant_settings(
        self, tenant_id: Optional[str] = None
    ) -> TenantSqlQmSettingsOut:
        tid = tenant_id or default_tenant_id()
        async with self.session_maker() as session:
            row = await session.get(TenantQueryMemorySettings, tid)
            if not row:
                return TenantSqlQmSettingsOut(
                    tenant_id=tid,
                    sql_default_scope=env_default_scope(),
                    sql_auto_learn=False,
                    sql_search_before_run=True,
                )
            return TenantSqlQmSettingsOut(
                tenant_id=tid,
                sql_default_scope=row.sql_default_scope,
                sql_auto_learn=bool(row.sql_auto_learn),
                sql_search_before_run=bool(row.sql_search_before_run),
            )

    async def patch_tenant_settings(
        self, patch: Dict[str, Any], tenant_id: Optional[str] = None
    ) -> TenantSqlQmSettingsOut:
        tid = tenant_id or default_tenant_id()
        async with self.session_maker() as session:
            row = await session.get(TenantQueryMemorySettings, tid)
            if not row:
                row = TenantQueryMemorySettings(tenant_id=tid)
                session.add(row)
            if "sql_default_scope" in patch and patch["sql_default_scope"]:
                row.sql_default_scope = patch["sql_default_scope"]
            if "sql_auto_learn" in patch and patch["sql_auto_learn"] is not None:
                row.sql_auto_learn = bool(patch["sql_auto_learn"])
            if (
                "sql_search_before_run" in patch
                and patch["sql_search_before_run"] is not None
            ):
                row.sql_search_before_run = bool(patch["sql_search_before_run"])
            row.updated_at = datetime.now(timezone.utc)
            await session.commit()
        return await self.get_tenant_settings(tid)

    # --- identities ----------------------------------------------------------

    async def _row_id(
        self, user_id: Optional[str], tenant_id: Optional[str] = None
    ) -> Optional[str]:
        """``users.id`` of a chat identifier (``None`` when no user matches):
        stored as ``cached_sql_queries.owner_user_id`` next to the identifier."""
        return await project_svc.resolve_user(user_id, tenant_id)

    # ------------------------------------------------------------------
    # Saved queries: personal, keyed by user + database (projects phase 4).
    #
    # ``user_scope_key`` holds the sanitised chat identifier of the owner
    # (the same key Mnemos uses for ``user:<id>``, so it also works without
    # login); ``owner_user_id`` adds the ``users.id`` when the identity has a
    # row. The search is the same in classic and project chats and only
    # returns the queries of who is asking.
    # ``database_key`` (``<server>:<host>/<db>``, see ``database_key.py``)
    # separates the same question asked on two databases; NULL = unknown
    # database (rows migrated from the old model), visible on every database
    # until the query is saved again.
    # ------------------------------------------------------------------

    @staticmethod
    def _owner_key(user_id: Optional[str]) -> str:
        """Owner key stored in ``user_scope_key`` (sanitised identifier)."""
        return sanitize_user_id(user_id or "default")

    @staticmethod
    def _owned_filter(tenant_id: str, owner: str, database_keys=None) -> list:
        """WHERE clauses: rows of ``owner`` in the tenant, optionally limited
        to ``database_keys`` (plus rows with an unknown database)."""
        clauses = [
            CachedSqlQuery.tenant_id == tenant_id,
            CachedSqlQuery.user_scope_key == owner,
        ]
        if database_keys is not None:
            keys = [k for k in database_keys if k]
            clauses.append(
                or_(
                    CachedSqlQuery.database_key.in_(keys),
                    CachedSqlQuery.database_key.is_(None),
                )
                if keys
                else CachedSqlQuery.database_key.is_(None)
            )
        return clauses

    @staticmethod
    def _validate_owned(
        row: Optional[CachedSqlQuery], *, tenant_id: str, owner: str
    ) -> str:
        """Error code for a mutation on ``row`` by ``owner`` ("" = allowed).

        Rows of other users answer ``not_found`` (not ``forbidden``) so ids
        of someone else's queries are not disclosed.
        """
        if row is None or row.tenant_id != tenant_id or row.user_scope_key != owner:
            return "not_found"
        return ""

    @staticmethod
    def format_mutation_error(code: str, *, entry_id: int) -> str:
        """Readable message for the agent / API for a mutation error code."""
        if code == "not_found":
            return (
                f"SQL query id={entry_id} not found among your saved queries. "
                "Use sql_memory_list_saved to list valid ids."
            )
        if code == "no_fields":
            return f"SQL query id={entry_id}: nothing to update (provide sql, request, or is_verified)."
        return f"SQL query id={entry_id}: mutation failed ({code or 'unknown'})."

    @staticmethod
    def _hit_from_row(row: CachedSqlQuery, score: float) -> SqlQueryHit:
        """Search hit DTO from a row (tables / metadata decoded from JSON)."""
        tables = None
        meta = None
        if row.tables_used_json:
            try:
                tables = json.loads(row.tables_used_json)
            except json.JSONDecodeError:
                tables = None
        if row.metadata_json:
            try:
                meta = json.loads(row.metadata_json)
            except json.JSONDecodeError:
                meta = None
        return SqlQueryHit(
            id=row.id,
            user_request=row.user_request,
            sql_text=row.sql_text,
            is_verified=bool(row.is_verified),
            success_count=row.success_count,
            score=score,
            database_key=row.database_key,
            tables_used=tables if isinstance(tables, list) else None,
            metadata=meta,
        )

    async def search(
        self,
        *,
        request_text: str,
        tenant_id: Optional[str] = None,
        user_id: str = "default",
        database_keys: Optional[List[str]] = None,
        sql_draft: Optional[str] = None,
        limit: int = 5,
        verified_only: bool = False,
    ) -> List[SqlQueryHit]:
        """Hybrid search among the caller's own saved queries.

        ``database_keys``: databases reachable from the active profile
        (``None`` = do not filter by database). Scoring: exact intent /
        request / fingerprint match first, then embeddings and substring
        heuristics; results above ``AION_SQL_QM_SEARCH_THRESHOLD``.
        """
        if not sql_query_memory_enabled():
            return []
        tid = tenant_id or default_tenant_id()
        owner = self._owner_key(user_id)
        norm_req = normalize_request_text(request_text)
        norm_intent = normalize_request_intent(request_text)
        fp = sql_fingerprint(sql_draft) if sql_draft else None
        emb_req = get_embedding(request_text)
        emb_intent = get_embedding(norm_intent) if norm_intent != norm_req else None
        emb_sql = get_embedding(sql_draft) if sql_draft else None
        threshold = _env_float("AION_SQL_QM_SEARCH_THRESHOLD", 0.78)
        struct_threshold = _env_float("AION_SQL_QM_STRUCT_MATCH_THRESHOLD", 0.85)

        async with self.session_maker() as session:
            q = select(CachedSqlQuery).where(
                *self._owned_filter(tid, owner, database_keys)
            )
            if verified_only:
                q = q.where(CachedSqlQuery.is_verified == 1)
            candidates = (await session.execute(q)).scalars().all()

        hits: List[SqlQueryHit] = []
        for cand in candidates:
            score = 0.0
            cand_meta = None
            if cand.metadata_json:
                try:
                    cand_meta = json.loads(cand.metadata_json)
                except json.JSONDecodeError:
                    cand_meta = None
            cand_intent = (cand_meta or {}).get(
                "intent_template"
            ) or normalize_request_intent(cand.user_request)
            if norm_intent and cand_intent and norm_intent == cand_intent:
                score = max(score, 0.98)
            elif norm_req and normalize_request_text(cand.user_request) == norm_req:
                score = 1.0
            elif fp and cand.sql_fingerprint == fp:
                score = 1.0
            else:
                if emb_req is not None:
                    cemb = bytes_to_embedding(cand.embedding_request)
                    if cemb is not None:
                        score = max(score, cosine_similarity(emb_req, cemb))
                if emb_intent is not None:
                    cemb_i = bytes_to_embedding(cand.embedding_request)
                    if cemb_i is not None:
                        score = max(score, cosine_similarity(emb_intent, cemb_i) * 0.95)
                if emb_sql is not None:
                    cemb_sql = bytes_to_embedding(cand.embedding_sql)
                    if cemb_sql is not None:
                        score = max(score, cosine_similarity(emb_sql, cemb_sql))
                if sql_draft and cand.sql_fingerprint:
                    draft_fp = sql_fingerprint(sql_draft)
                    if draft_fp == cand.sql_fingerprint:
                        score = max(score, struct_threshold)
                if norm_req and norm_req in normalize_request_text(cand.user_request):
                    score = max(score, 0.5)
                if norm_intent and norm_intent != "<FOLLOW_UP_DETAIL>":
                    if norm_intent in cand_intent or cand_intent in norm_intent:
                        score = max(score, 0.72)

            if score >= threshold or score >= 1.0:
                hits.append(self._hit_from_row(cand, score))

        hits.sort(
            key=lambda h: (h.is_verified, h.success_count, h.score),
            reverse=True,
        )
        return hits[:limit]

    async def save(
        self,
        *,
        request_text: str,
        sql_text: str,
        tenant_id: Optional[str] = None,
        user_id: str = "default",
        database_key: Optional[str] = None,
        is_verified: bool = False,
        tables_used: Optional[List[str]] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> int:
        """Save (or refresh) a personal query of ``user_id`` on ``database_key``.

        Dedup is semantic: a very similar query of the same user on the same
        database (score >= ``AION_SQL_QM_DEDUP_THRESHOLD``) is updated and its
        ``success_count`` bumped; a merely similar one (>= review threshold)
        is inserted with ``needs_review``. Returns the row id (-1 = disabled).
        """
        if not sql_query_memory_enabled():
            return -1
        tid = tenant_id or default_tenant_id()
        owner = self._owner_key(user_id)
        db_key = (database_key or "").strip() or None

        intent_template, parameterized_sql, auto_meta = build_save_metadata(
            request_text=request_text,
            sql_text=sql_text,
            extra=metadata,
        )
        merged_tables = tables_used or auto_meta.get("tables_used")
        merged_meta = {**auto_meta, **(metadata or {})}
        store_sql = parameterized_sql if parameterized_sql.strip() else sql_text.strip()
        store_request = intent_template if intent_template else request_text.strip()

        fp = sql_fingerprint(store_sql)
        emb_req = embedding_to_bytes(get_embedding(store_request))
        emb_sql = embedding_to_bytes(get_embedding(store_sql))
        tables_json = json.dumps(merged_tables) if merged_tables else None
        meta_json = json.dumps(merged_meta) if merged_meta else None

        dedup_threshold = _env_float("AION_SQL_QM_DEDUP_THRESHOLD", 0.90)
        similar = await self.search(
            request_text=store_request,
            tenant_id=tid,
            user_id=owner,
            # Same database only (plus rows of unknown database, which the
            # update below then pins to this database).
            database_keys=[db_key] if db_key else None,
            sql_draft=store_sql,
            limit=3,
            verified_only=False,
        )
        if similar and similar[0].score >= dedup_threshold:
            entry_id = similar[0].id
            async with self.session_maker() as session:
                row = await session.get(CachedSqlQuery, entry_id)
                if row:
                    row.user_request = request_text.strip()
                    row.sql_text = store_sql
                    row.embedding_request = emb_req
                    row.embedding_sql = emb_sql
                    row.sql_fingerprint = fp
                    row.tables_used_json = tables_json or row.tables_used_json
                    if db_key:
                        row.database_key = db_key
                    if merged_meta:
                        row.metadata_json = meta_json
                    row.success_count += 1
                    if is_verified:
                        row.is_verified = 1
                    row.updated_at = datetime.now(timezone.utc)
                    row.last_used_at = datetime.now(timezone.utc)
                    await session.commit()
            return entry_id

        review_lo = _env_float("AION_SQL_QM_REVIEW_THRESHOLD", 0.82)
        if similar and similar[0].score >= review_lo:
            merged_meta = dict(merged_meta)
            merged_meta["needs_review"] = True
            meta_json = json.dumps(merged_meta)

        owner_row_id = await self._row_id(owner, tid)
        async with self.session_maker() as session:
            row = CachedSqlQuery(
                tenant_id=tid,
                user_id=owner,
                user_scope_key=owner,
                owner_user_id=owner_row_id,
                database_key=db_key,
                user_request=request_text.strip(),
                sql_text=store_sql,
                sql_fingerprint=fp,
                embedding_request=emb_req,
                embedding_sql=emb_sql,
                tables_used_json=tables_json,
                metadata_json=meta_json,
                is_verified=1 if is_verified else 0,
            )
            session.add(row)
            await session.commit()
            await session.refresh(row)
            return row.id

    async def increment_success(
        self,
        entry_id: int,
        *,
        user_id: str = "default",
        tenant_id: Optional[str] = None,
    ) -> tuple[bool, str]:
        """Count a successful reuse of an own query; auto-verify after N uses."""
        tid = tenant_id or default_tenant_id()
        owner = self._owner_key(user_id)
        auto_thr = _env_int("AION_SQL_QM_AUTO_VERIFY_THRESHOLD", 3)
        if auto_thr <= 0:
            auto_thr = _env_int("AION_AUTO_VERIFY_THRESHOLD", 3)
        async with self.session_maker() as session:
            row = await session.get(CachedSqlQuery, entry_id)
            err = self._validate_owned(row, tenant_id=tid, owner=owner)
            if err:
                return False, err
            row.success_count += 1
            row.last_used_at = datetime.now(timezone.utc)
            if not row.is_verified and row.success_count >= auto_thr:
                row.is_verified = 1
            await session.commit()
            return True, ""

    async def touch_used(
        self,
        entry_id: int,
        *,
        user_id: str = "default",
        tenant_id: Optional[str] = None,
    ) -> bool:
        """Mark an own query as used now (chat-ui "use" button)."""
        tid = tenant_id or default_tenant_id()
        owner = self._owner_key(user_id)
        async with self.session_maker() as session:
            res = await session.execute(
                update(CachedSqlQuery)
                .where(CachedSqlQuery.id == entry_id, *self._owned_filter(tid, owner))
                .values(last_used_at=datetime.now(timezone.utc))
            )
            await session.commit()
            return bool(res.rowcount)

    async def delete_entry(
        self,
        entry_id: int,
        *,
        user_id: str = "default",
        tenant_id: Optional[str] = None,
        admin: bool = False,
    ) -> tuple[bool, str]:
        """Delete an own query (``admin=True``: any query of the tenant)."""
        tid = tenant_id or default_tenant_id()
        async with self.session_maker() as session:
            row = await session.get(CachedSqlQuery, entry_id)
            if admin:
                err = "" if row is not None and row.tenant_id == tid else "not_found"
            else:
                err = self._validate_owned(
                    row, tenant_id=tid, owner=self._owner_key(user_id)
                )
            if err:
                return False, err
            await session.execute(
                delete(CachedSqlQuery).where(CachedSqlQuery.id == entry_id)
            )
            await session.commit()
            return True, ""

    async def update_entry(
        self,
        entry_id: int,
        *,
        user_request: Optional[str] = None,
        sql_text: Optional[str] = None,
        is_verified: Optional[bool] = None,
        user_id: str = "default",
        tenant_id: Optional[str] = None,
        admin: bool = False,
    ) -> tuple[bool, str]:
        """Edit an own query (``admin=True``: any query of the tenant)."""
        tid = tenant_id or default_tenant_id()
        if user_request is None and sql_text is None and is_verified is None:
            return False, "no_fields"
        async with self.session_maker() as session:
            row = await session.get(CachedSqlQuery, entry_id)
            if admin:
                err = "" if row is not None and row.tenant_id == tid else "not_found"
            else:
                err = self._validate_owned(
                    row, tenant_id=tid, owner=self._owner_key(user_id)
                )
            if err:
                return False, err
            if user_request:
                row.user_request = user_request.strip()
                row.embedding_request = embedding_to_bytes(get_embedding(user_request))
            if sql_text:
                row.sql_text = sql_text.strip()
                row.sql_fingerprint = sql_fingerprint(sql_text)
                row.embedding_sql = embedding_to_bytes(get_embedding(sql_text))
            if is_verified is not None:
                row.is_verified = 1 if is_verified else 0
            row.updated_at = datetime.now(timezone.utc)
            await session.commit()
            return True, ""

    @staticmethod
    def _row_out(r: CachedSqlQuery) -> Dict[str, Any]:
        """API / tool shape of a saved query."""
        return {
            "id": r.id,
            "user_request": r.user_request,
            "sql_text": r.sql_text,
            "is_verified": bool(r.is_verified),
            "success_count": r.success_count,
            "failure_count": r.failure_count,
            "database_key": r.database_key,
            "last_used_at": r.last_used_at.isoformat() if r.last_used_at else None,
            "updated_at": r.updated_at.isoformat() if r.updated_at else None,
        }

    async def list_queries(
        self,
        *,
        tenant_id: Optional[str] = None,
        user_id: str = "default",
        q: Optional[str] = None,
        verified_only: bool = False,
        database_keys: Optional[List[str]] = None,
        limit: int = 50,
    ) -> List[Dict[str, Any]]:
        """The caller's saved queries, newest first (text filter ``q``)."""
        tid = tenant_id or default_tenant_id()
        owner = self._owner_key(user_id)
        async with self.session_maker() as session:
            stmt = (
                select(CachedSqlQuery)
                .where(*self._owned_filter(tid, owner, database_keys))
                .order_by(CachedSqlQuery.updated_at.desc())
            )
            if verified_only:
                stmt = stmt.where(CachedSqlQuery.is_verified == 1)
            rows = (await session.execute(stmt)).scalars().all()
        out: List[Dict[str, Any]] = []
        qn = (q or "").strip().lower()
        for r in rows:
            if qn and qn not in r.user_request.lower() and qn not in r.sql_text.lower():
                continue
            out.append(self._row_out(r))
            if len(out) >= limit:
                break
        return out

    async def admin_list_queries(
        self,
        *,
        tenant_id: Optional[str] = None,
        owner: Optional[str] = None,
        q: Optional[str] = None,
        limit: int = 100,
    ) -> List[Dict[str, Any]]:
        """Every saved query of the tenant (super-admin debug route), with owner."""
        tid = tenant_id or default_tenant_id()
        async with self.session_maker() as session:
            stmt = (
                select(CachedSqlQuery)
                .where(CachedSqlQuery.tenant_id == tid)
                .order_by(CachedSqlQuery.updated_at.desc())
            )
            if owner:
                stmt = stmt.where(
                    CachedSqlQuery.user_scope_key == self._owner_key(owner)
                )
            rows = (await session.execute(stmt)).scalars().all()
        out: List[Dict[str, Any]] = []
        qn = (q or "").strip().lower()
        for r in rows:
            if qn and qn not in r.user_request.lower() and qn not in r.sql_text.lower():
                continue
            out.append({**self._row_out(r), "owner": r.user_scope_key})
            if len(out) >= limit:
                break
        return out

    @staticmethod
    def format_list_results_markdown(rows: List[Dict[str, Any]]) -> str:
        """Tool output for ``sql_memory_list_saved``."""
        if not rows:
            return (
                "You have no saved SQL queries for the databases of this profile. "
                "Use sql_memory_save after a successful SELECT."
            )
        lines = [f"Your saved SQL queries ({len(rows)} shown):\n"]
        for r in rows:
            status = "verified" if r.get("is_verified") else "draft"
            db = r.get("database_key") or "unknown database"
            lines.append(
                f"- ID {r['id']} [{status}, successes={r.get('success_count', 0)}, db={db}] "
                f'"{r.get("user_request", "")}"\n'
                f"  SQL: {r.get('sql_text', '')}"
            )
        return "\n".join(lines)

    @staticmethod
    def format_search_results_markdown(hits: List[SqlQueryHit]) -> str:
        """Tool output for ``sql_memory_search`` (database shown per hit)."""
        if not hits:
            return (
                "No similar SQL queries found in your QueryMemory. "
                "Run a new query, then sql_memory_save after success."
            )
        lines = [
            "SQL queries found in your QueryMemory (by relevance). "
            "Check whether any match the request:\n",
        ]
        for h in hits:
            status = "verified" if h.is_verified else "suggested"
            db = h.database_key or "unknown database"
            lines.append(f"- ID: {h.id} [{status}] (score: {h.score:.2f}, db: {db})")
            lines.append(f'  Request: "{h.user_request}"')
            lines.append(f"  SQL: {h.sql_text}\n")
        return "\n".join(lines)


# Process-wide singleton used by the API, the native tools and the hooks.
sql_query_memory = SqlQueryMemoryService()
