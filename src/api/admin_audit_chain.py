"""Admin endpoints of the tamper-evident audit chain (``/admin/audit-chain``).

Used by the admin-ui page "Registro attività" (``app/audit/page.tsx``):

- ``GET /events``: newest-first page of events, filters on operation (prefix),
  actor, resource and dates; ``next_before_seq`` pages further;
- ``GET /events/{seq}``: one event with its hashes and signature;
- ``GET /status``: head of the chain, last verification, write failures;
- ``POST /verify``: recompute the whole chain (hashes, links, signatures, head)
  and return the first broken event, if any;
- ``GET /export``: zip with every event, the head and the stand-alone verifier
  (``verify_chain.py``, standard library only) for an independent expert.

Included by ``src/api/admin.py`` (inherits ``require_admin_role``); the route
table in ``src/access/admin_areas.py`` restricts it to super-admins. These
routes never write audit events themselves (the middleware skips them).
Logic in ``src/audit_chain/store.py``; see ``docs/security/audit-chain.md``.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, Optional

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import Response

from src.audit_chain import store

router = APIRouter(prefix="/audit-chain", tags=["admin-audit-chain"])


@router.get("/events")
async def list_audit_events(
    limit: int = Query(50, ge=1, le=200),
    before_seq: Optional[int] = Query(None, ge=1),
    operation: Optional[str] = Query(None, max_length=128),
    actor: Optional[str] = Query(None, max_length=256),
    resource: Optional[str] = Query(None, max_length=256),
    since: Optional[str] = Query(None, max_length=40),
    until: Optional[str] = Query(None, max_length=40),
) -> Dict[str, Any]:
    """Page of chained events (newest first) with optional filters."""
    return await store.list_events(
        limit=limit,
        before_seq=before_seq,
        operation=operation or None,
        actor=actor or None,
        resource=resource or None,
        since=since or None,
        until=until or None,
    )


@router.get("/events/{seq}")
async def get_audit_event(seq: int) -> Dict[str, Any]:
    """One event by its position in the chain (404 if absent)."""
    event = await store.get_event(seq)
    if event is None:
        raise HTTPException(
            404,
            detail={
                "code": "audit_event_not_found",
                "message": f"event {seq} not found",
            },
        )
    return event


@router.get("/status")
async def audit_chain_status() -> Dict[str, Any]:
    """Head of the chain, last verification and write failures since start."""
    return await store.status()


@router.post("/verify")
async def verify_audit_chain() -> Dict[str, Any]:
    """Verify the whole chain now; the result is also kept for ``/status``."""
    return await store.verify()


@router.get("/export")
async def export_audit_chain() -> Response:
    """Download the chain as a zip with the independent verifier."""
    data = await store.export_zip()
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    return Response(
        content=data,
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="aion-audit-chain-{stamp}.zip"'
        },
    )
