"""Audit of sensitive actions (table ``audit_log``), linked into the tamper-evident chain.

Every event goes through ``src.audit_chain.store.append`` (hash chain + signature
with the evolving key, see ``docs/security/audit-chain.md``).

- Ordinary events are best effort: a write error is logged and counted (shown on
  the admin page "Registro attività") but does not block the operation.
- ``critical=True`` events (e.g. the acceptance of an MCP with known
  vulnerabilities) fail closed: ``AuditWriteError`` is raised and the caller must
  not go ahead, so the action never happens without its record.

Never put secrets (passwords, tokens, links with tokens) in ``payload``.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, Optional

from src.audit_chain import context as audit_context
from src.audit_chain.store import AuditWriteError, append, note_write_failure

logger = logging.getLogger("aion.data.audit")

__all__ = ["AuditWriteError", "record_admin_action"]


async def record_admin_action(
    *,
    tenant_id: str,
    actor: Optional[str],
    operation: str,
    resource_type: Optional[str] = None,
    resource_id: Optional[str] = None,
    payload: Optional[Dict[str, Any]] = None,
    critical: bool = False,
) -> Optional[int]:
    """Record one event in the chain; returns its ``seq`` (None if not written).

    Inside an HTTP request the caller's IP, user agent, user id and roles are
    added from the request audit context, and the generic event of the
    middleware is skipped (this explicit one is more detailed).
    """
    try:
        seq = await append(
            tenant_id=tenant_id,
            actor=actor,
            operation=operation,
            resource_type=resource_type,
            resource_id=resource_id,
            payload=payload,
        )
    except Exception as e:
        if critical:
            logger.error("critical audit event %s NOT recorded: %s", operation, e)
            raise AuditWriteError(
                f"audit event {operation} could not be recorded: {e}"
            ) from e
        note_write_failure(operation, e)
        logger.warning("audit %s non registrato: %s", operation, e)
        return None
    audit_context.mark_explicit()
    return seq
