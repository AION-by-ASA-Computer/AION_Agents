"""Per-request audit context: who is calling, from where, what was already recorded.

``AuditChainMiddleware`` opens one context per HTTP request (a mutable dict in a
``ContextVar``, so changes made inside the endpoint, even from a copied context,
are visible to the middleware afterwards). It is filled by:

- the middleware itself: client IP and user agent;
- ``require_admin_role`` / the chat auth resolver (``bind_identity``): the
  authenticated user, so generic events know who made the change;
- ``record_event`` (``mark_explicit``): an explicit, detailed event was written
  for this request, so the middleware skips its generic one.

Outside a request (background tasks, Telegram gateway, scripts) there is no
context and every helper is a no-op.
"""

from __future__ import annotations

from contextvars import ContextVar
from typing import Any, Dict, Optional

_REQUEST: ContextVar[Optional[Dict[str, Any]]] = ContextVar(
    "aion_audit_request", default=None
)


def open_request(*, client_ip: Optional[str], user_agent: Optional[str]):
    """Start the context of one request; returns the token for ``close_request``."""
    return _REQUEST.set(
        {
            "client_ip": client_ip,
            "user_agent": (user_agent or "")[:256] or None,
            "actor": None,
            "actor_user_id": None,
            "actor_roles": None,
            "explicit": False,
        }
    )


def close_request(token) -> None:
    """End the context opened by ``open_request``."""
    _REQUEST.reset(token)


def current() -> Optional[Dict[str, Any]]:
    """The context of the running request, or None."""
    return _REQUEST.get()


def bind_identity(identity: Any) -> None:
    """Record the authenticated caller (a ``ChatAuthIdentity``) in the request context.

    Anonymous and internal (BFF secret) callers are not bound: they are not a person.
    """
    ctx = _REQUEST.get()
    if ctx is None or identity is None:
        return
    via = getattr(identity, "via", None)
    if via in (None, "anonymous", "internal"):
        return
    ctx["actor"] = getattr(identity, "identifier", None) or getattr(
        identity, "user_row_id", None
    )
    ctx["actor_user_id"] = getattr(identity, "user_row_id", None)
    ctx["actor_roles"] = sorted(getattr(identity, "roles", None) or [])


def mark_explicit() -> None:
    """An explicit event was recorded for this request (the generic one is skipped)."""
    ctx = _REQUEST.get()
    if ctx is not None:
        ctx["explicit"] = True
