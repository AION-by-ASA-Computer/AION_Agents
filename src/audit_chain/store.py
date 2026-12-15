"""Database side of the audit chain: append, verify, list, export.

Single writer of ``audit_log`` (``src.data.audit.record_admin_action`` calls
``append``). Every event is written under a process lock and in one transaction
together with the chain head (``audit_chain_state``), so ``seq`` has no gaps or
duplicates and the head never diverges from the rows. The backend runs with one
worker (CLAUDE.md), so a process lock is enough; the head row is also read
``FOR UPDATE`` for databases that support it.

The first event ever creates the chain: a random ``K0``, sealed with AION's
public key (``sealing``; only the envelope is stored), the event
``audit.chain_started`` and then the rows written before the chain existed,
linked in ``id`` order. Chains started without the public key (development) keep
``K0`` in clear until ``seal_pending_genesis`` seals it.

On SQLite every chain transaction runs with ``secure_delete`` on, so the
overwritten keys do not linger in free pages of the database file.

Hash and signature rules live in ``crypto`` (pure, reused by the export verifier).
See ``docs/security/audit-chain.md``.
"""

from __future__ import annotations

import asyncio
import io
import json
import logging
import secrets
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from sqlalchemy import func, select

from sqlalchemy import text

from ..data.engine import get_async_session_maker
from ..data.models import AuditChainState, AuditLog
from . import context, crypto, sealing

logger = logging.getLogger("aion.audit_chain")

# One lock per event loop: asyncio locks must not be shared across loops (tests
# and helper threads run their own loop with ``asyncio.run``).
_LOCKS: Dict[int, asyncio.Lock] = {}

# Writes that failed since start (non-critical events are best effort): shown
# on the status page so a silent gap in the history does not go unnoticed.
_WRITE_FAILURES = {"count": 0, "last_error": None, "last_at": None}

_STATE_ID = 1


class AuditWriteError(RuntimeError):
    """A critical event could not be recorded: the caller must not go ahead."""


def _lock() -> asyncio.Lock:
    loop_id = id(asyncio.get_running_loop())
    lock = _LOCKS.get(loop_id)
    if lock is None:
        lock = _LOCKS[loop_id] = asyncio.Lock()
    return lock


def _now_iso() -> str:
    """UTC timestamp with microseconds: the exact string that is hashed."""
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def _decode(raw: Optional[str]) -> Any:
    """Stored JSON text -> value hashed in the canonical form (raw text if not JSON)."""
    if raw is None:
        return None
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return raw


def row_event(row: AuditLog) -> Dict[str, Any]:
    """An ``audit_log`` row as the dict hashed by ``crypto`` (plus hash fields)."""
    return {
        "seq": row.seq,
        "prev_hash": row.prev_hash,
        "chain_version": row.chain_version,
        "occurred_at": row.occurred_at,
        "tenant_id": row.tenant_id,
        "actor": row.actor,
        "actor_user_id": row.actor_user_id,
        "actor_roles": _decode(row.actor_roles),
        "client_ip": row.client_ip,
        "user_agent": row.user_agent,
        "operation": row.operation,
        "resource_type": row.resource_type,
        "resource_id": row.resource_id,
        "payload": _decode(row.payload),
        "trace_id": row.trace_id,
        "entry_hash": row.entry_hash,
        "signature": row.signature,
        "key_index": row.key_index,
    }


async def _secure_delete(session) -> None:
    """SQLite: zero overwritten content in this connection (old chain keys, clear ``K0``)."""
    if session.bind.dialect.name == "sqlite":
        await session.execute(text("PRAGMA secure_delete=ON"))


def _apply_seal(state: AuditChainState, k0: bytes) -> bool:
    """Seal ``k0`` into ``state`` and clear the clear copy; False without a shipped key.

    A shipped but invalid key raises ``SealingError`` (never silently kept in clear).
    """
    key = sealing.public_key()
    if key is None:
        return False
    envelope = sealing.seal(k0, key)
    state.genesis_sealed = sealing.envelope_json(envelope)
    state.sealed_key_id = envelope["key_id"]
    state.sealed_at = _now_iso()
    state.genesis_key = None
    return True


def _link(row: AuditLog, state: AuditChainState) -> None:
    """Give ``row`` the next position of the chain and advance the head (in memory).

    Sets ``seq``, ``prev_hash``, ``entry_hash``, ``signature`` (with the current
    key) and ``key_index``, then evolves the key: the old one is overwritten.
    """
    row.seq = state.head_seq + 1
    row.prev_hash = state.head_hash
    row.chain_version = crypto.CHAIN_VERSION
    row.key_index = state.head_seq
    row.entry_hash = crypto.entry_hash(row_event(row))
    key = bytes.fromhex(state.current_key)
    row.signature = crypto.sign(key, row.entry_hash)
    state.current_key = crypto.evolve(key).hex()
    state.head_seq = row.seq
    state.head_hash = row.entry_hash


async def _start_chain(session) -> AuditChainState:
    """Create the chain: ``K0``, the ``audit.chain_started`` event, the older rows.

    Rows written before the chain existed (``seq`` NULL) are linked after the
    start event, in ``id`` order: from now on any row outside the chain is a
    sign of tampering (``unchained_rows`` in ``verify``).
    """
    k0 = secrets.token_bytes(32)
    state = AuditChainState(
        id=_STATE_ID,
        head_seq=0,
        head_hash=crypto.GENESIS_HASH,
        current_key=k0.hex(),
        chain_version=crypto.CHAIN_VERSION,
        started_at=_now_iso(),
    )
    # K0 leaves the server only as the envelope; it stays in clear only where no
    # public key is shipped (development checkouts), until it is sealed.
    if not _apply_seal(state, k0):
        state.genesis_key = k0.hex()
        logger.warning(
            "audit chain started WITHOUT the AION public key (%s): K0 kept in clear "
            "until the key is added",
            sealing.PUBLIC_KEY_FILE,
        )
    session.add(state)
    legacy = (
        (
            await session.execute(
                select(AuditLog).where(AuditLog.seq.is_(None)).order_by(AuditLog.id)
            )
        )
        .scalars()
        .all()
    )
    start = AuditLog(
        tenant_id="default",
        actor="system",
        operation="audit.chain_started",
        resource_type="audit_chain",
        payload=json.dumps({"earlier_events": len(legacy)}, sort_keys=True),
        occurred_at=state.started_at,
    )
    _link(start, state)
    session.add(start)
    for row in legacy:
        row.occurred_at = row.created_at.isoformat() if row.created_at else None
        _link(row, state)
    await session.flush()
    logger.info("audit chain started (%d earlier events linked)", len(legacy))
    return state


async def append(
    *,
    tenant_id: str,
    actor: Optional[str],
    operation: str,
    resource_type: Optional[str] = None,
    resource_id: Optional[str] = None,
    payload: Optional[Dict[str, Any]] = None,
    trace_id: Optional[str] = None,
    request: Optional[Dict[str, Any]] = None,
) -> int:
    """Write one event at the head of the chain; returns its ``seq``.

    Caller details (IP, user agent, user id, roles) come from the request audit
    context when there is one (``context``); ``actor`` given by the caller wins.
    Raises on any database error: ``record_admin_action`` decides whether that
    is fatal (critical events) or only counted.
    """
    req = request if request is not None else (context.current() or {})
    roles = req.get("actor_roles")
    async with _lock():
        async with get_async_session_maker()() as session:
            async with session.begin():
                await _secure_delete(session)
                state = (
                    await session.execute(
                        select(AuditChainState)
                        .where(AuditChainState.id == _STATE_ID)
                        .with_for_update()
                    )
                ).scalar_one_or_none()
                if state is None:
                    state = await _start_chain(session)
                elif state.genesis_key and sealing.public_key() is not None:
                    # The key was added after the chain started: seal K0 now.
                    _apply_seal(state, bytes.fromhex(state.genesis_key))
                row = AuditLog(
                    tenant_id=tenant_id,
                    actor=actor or req.get("actor") or "system",
                    operation=operation,
                    resource_type=resource_type,
                    resource_id=resource_id,
                    payload=json.dumps(payload, ensure_ascii=False, sort_keys=True)
                    if payload
                    else None,
                    trace_id=trace_id,
                    occurred_at=_now_iso(),
                    actor_user_id=req.get("actor_user_id"),
                    actor_roles=json.dumps(roles) if roles else None,
                    client_ip=req.get("client_ip"),
                    user_agent=req.get("user_agent"),
                )
                _link(row, state)
                session.add(row)
            return int(row.seq)


async def seal_pending_genesis() -> bool:
    """Seal a ``K0`` still kept in clear, if AION's public key is now shipped.

    Called at backend start (``src/api/main.py``); ``append`` does the same on
    the next event. After sealing, the SQLite WAL is checkpointed so the clear
    ``K0`` does not survive in it. Returns True when a key was sealed.
    """
    if sealing.public_key() is None:
        return False
    async with _lock():
        async with get_async_session_maker()() as session:
            async with session.begin():
                await _secure_delete(session)
                state = await session.get(AuditChainState, _STATE_ID)
                if state is None or not state.genesis_key:
                    return False
                _apply_seal(state, bytes.fromhex(state.genesis_key))
            dialect = session.bind.dialect.name
        if dialect == "sqlite":
            # Outside any transaction: copy the WAL into the database file (where
            # secure_delete zeroed the old value) and truncate it.
            from ..data.engine import get_engine

            async with get_engine().connect() as conn:
                conn = await conn.execution_options(isolation_level="AUTOCOMMIT")
                await conn.exec_driver_sql("PRAGMA wal_checkpoint(TRUNCATE)")
    logger.info("audit chain: genesis key sealed with AION key %s", state.sealed_key_id)
    return True


def note_write_failure(operation: str, error: Exception) -> None:
    """Count a best-effort event that could not be written (shown in ``status``)."""
    _WRITE_FAILURES["count"] += 1
    _WRITE_FAILURES["last_error"] = f"{operation}: {error}"[:300]
    _WRITE_FAILURES["last_at"] = _now_iso()


# ───────────────────────── verification ─────────────────────────

_VERIFY_BATCH = 1000


async def verify() -> Dict[str, Any]:
    """Check the whole chain against its head; stores and returns the result.

    Reads one consistent snapshot (single read transaction): rows ``1..head_seq``
    in order, via ``crypto.verify_events``. With ``K0`` sealed (normal case) it
    checks hashes, links and head: the signatures can be checked only by AION,
    which opens the envelope (``scripts/aion_audit_unseal.py``). Where ``K0`` is
    still in clear (development) it also checks signatures and the current key.
    Any row outside the chain (``seq`` NULL) is reported as ``unchained_rows``.
    """
    async with get_async_session_maker()() as session:
        async with session.begin():
            state = await session.get(AuditChainState, _STATE_ID)
            if state is None:
                result: Dict[str, Any] = {
                    "ok": True,
                    "checked": 0,
                    "first_broken_seq": None,
                    "reason": "no_chain",
                    "detail": "no event recorded yet",
                    "signatures_checked": False,
                }
            else:
                head_seq, head_hash = state.head_seq, state.head_hash
                k0 = bytes.fromhex(state.genesis_key) if state.genesis_key else None
                current_key = state.current_key

                async def _rows():
                    last = 0
                    while True:
                        batch = (
                            (
                                await session.execute(
                                    select(AuditLog)
                                    .where(
                                        AuditLog.seq > last, AuditLog.seq <= head_seq
                                    )
                                    .order_by(AuditLog.seq)
                                    .limit(_VERIFY_BATCH)
                                )
                            )
                            .scalars()
                            .all()
                        )
                        if not batch:
                            return
                        for row in batch:
                            yield row_event(row)
                        last = batch[-1].seq

                events = [ev async for ev in _rows()]
                result = crypto.verify_events(
                    events,
                    k0=k0,
                    head_seq=head_seq,
                    head_hash=head_hash,
                    current_key=current_key,
                )
                result.setdefault("signatures_checked", k0 is not None)
                if result["ok"]:
                    unchained = (
                        await session.execute(
                            select(func.count())
                            .select_from(AuditLog)
                            .where((AuditLog.seq.is_(None)) | (AuditLog.seq > head_seq))
                        )
                    ).scalar_one()
                    if unchained:
                        result = {
                            "ok": False,
                            "checked": result["checked"],
                            "first_broken_seq": None,
                            "reason": "unchained_rows",
                            "detail": f"{unchained} rows were written outside the chain",
                            "signatures_checked": result["signatures_checked"],
                        }
            result["head_seq"] = state.head_seq if state else 0
            result["verified_at"] = _now_iso()

    if state is not None:
        # Remember the outcome for the status page (the head row is not part of
        # the chain itself, so updating it changes no hash).
        async with _lock():
            async with get_async_session_maker()() as session:
                async with session.begin():
                    st = await session.get(AuditChainState, _STATE_ID)
                    if st is not None:
                        st.last_verified_at = result["verified_at"]
                        st.last_verify_result = json.dumps(result)
    return result


# ───────────────────────── reading ─────────────────────────


def event_public(row: AuditLog) -> Dict[str, Any]:
    """An event as returned by the admin API (id, chain fields, decoded payload)."""
    ev = row_event(row)
    ev["id"] = row.id
    return ev


async def status() -> Dict[str, Any]:
    """Head of the chain, last verification and write failures since start."""
    async with get_async_session_maker()() as session:
        state = await session.get(AuditChainState, _STATE_ID)
        total = (
            await session.execute(select(func.count()).select_from(AuditLog))
        ).scalar_one()
    return {
        "started": state is not None,
        "started_at": state.started_at if state else None,
        "head_seq": state.head_seq if state else 0,
        "head_hash": state.head_hash if state else crypto.GENESIS_HASH,
        "chain_version": crypto.CHAIN_VERSION,
        "rows": total,
        # K0 sealed with AION's public key (normal) or still in clear (dev only).
        "sealed": bool(state and state.genesis_sealed and not state.genesis_key),
        "sealed_key_id": state.sealed_key_id if state else None,
        "genesis_key_on_server": bool(state and state.genesis_key),
        "public_key_shipped": sealing.public_key() is not None,
        "last_verified_at": state.last_verified_at if state else None,
        "last_verify_result": _decode(state.last_verify_result) if state else None,
        "write_failures": dict(_WRITE_FAILURES),
    }


async def list_events(
    *,
    limit: int = 50,
    before_seq: Optional[int] = None,
    operation: Optional[str] = None,
    actor: Optional[str] = None,
    resource: Optional[str] = None,
    since: Optional[str] = None,
    until: Optional[str] = None,
) -> Dict[str, Any]:
    """Newest-first page of chained events with optional filters.

    ``operation`` is a prefix (``mcp_custom.`` lists every custom MCP event),
    ``actor``/``resource`` are case-insensitive substrings, ``since``/``until``
    ISO dates compared with ``occurred_at``. ``next_before_seq`` pages further.
    """
    limit = max(1, min(int(limit), 200))
    q = select(AuditLog).where(AuditLog.seq.is_not(None))
    if before_seq:
        q = q.where(AuditLog.seq < before_seq)
    if operation:
        q = q.where(AuditLog.operation.startswith(operation))
    if actor:
        q = q.where(func.lower(AuditLog.actor).contains(actor.lower()))
    if resource:
        needle = resource.lower()
        q = q.where(
            func.lower(func.coalesce(AuditLog.resource_id, "")).contains(needle)
            | func.lower(func.coalesce(AuditLog.resource_type, "")).contains(needle)
        )
    if since:
        q = q.where(AuditLog.occurred_at >= since)
    if until:
        q = q.where(AuditLog.occurred_at <= until)
    async with get_async_session_maker()() as session:
        rows = (
            (await session.execute(q.order_by(AuditLog.seq.desc()).limit(limit + 1)))
            .scalars()
            .all()
        )
    page = rows[:limit]
    return {
        "events": [event_public(r) for r in page],
        "next_before_seq": page[-1].seq if len(rows) > limit and page else None,
    }


async def get_event(seq: int) -> Optional[Dict[str, Any]]:
    """One chained event by ``seq`` (None if absent)."""
    async with get_async_session_maker()() as session:
        row = (
            await session.execute(select(AuditLog).where(AuditLog.seq == seq))
        ).scalar_one_or_none()
    return event_public(row) if row else None


_EXPORT_README = """AION audit chain export
=======================

events.jsonl   one event per line, in chain order (seq 1, 2, 3, ...)
head.json      head of the chain at export time (head_seq, head_hash)
verify_chain.py  independent verifier, Python 3 standard library only

Check the chain (hashes and links, no secret needed):

    python verify_chain.py

The signatures are checked by AION: head.json holds the genesis key K0
sealed with AION's public key ("genesis_sealed"); AION opens it with its
private key and runs

    python verify_chain.py --k0 <hex>

Exit code 0 = intact; otherwise the JSON output names the first broken event
and the reason (missing_seq, prev_mismatch, hash_mismatch, signature_mismatch,
head_mismatch). Documentation: docs/security/audit-chain.md
"""


async def export_zip() -> bytes:
    """Zip with every chained event, the head and the stand-alone verifier.

    ``K0`` is never exported in clear: ``head.json`` carries its sealed envelope,
    which AION opens to check the signatures (``scripts/aion_audit_unseal.py``).
    Built in memory (the chain of a single installation stays small); streamed
    to the admin by the API.
    """
    async with get_async_session_maker()() as session:
        async with session.begin():
            state = await session.get(AuditChainState, _STATE_ID)
            rows = (
                (
                    await session.execute(
                        select(AuditLog)
                        .where(AuditLog.seq.is_not(None))
                        .order_by(AuditLog.seq)
                    )
                )
                .scalars()
                .all()
            )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "events.jsonl",
            "".join(
                json.dumps(row_event(r), ensure_ascii=False, sort_keys=True) + "\n"
                for r in rows
            ),
        )
        zf.writestr(
            "head.json",
            json.dumps(
                {
                    "head_seq": state.head_seq if state else 0,
                    "head_hash": state.head_hash if state else crypto.GENESIS_HASH,
                    "chain_version": crypto.CHAIN_VERSION,
                    "started_at": state.started_at if state else None,
                    "exported_at": _now_iso(),
                    "genesis_sealed": _decode(state.genesis_sealed) if state else None,
                    "sealed_key_id": state.sealed_key_id if state else None,
                },
                indent=2,
            ),
        )
        zf.writestr(
            "verify_chain.py", Path(crypto.__file__).read_text(encoding="utf-8")
        )
        zf.writestr("README.txt", _EXPORT_README)
    return buf.getvalue()
