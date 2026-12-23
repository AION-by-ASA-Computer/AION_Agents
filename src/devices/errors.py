"""Domain error of the device gateway.

``code`` is a stable machine string returned by the HTTP APIs and by the agent
tools; ``status`` is the HTTP status the API layer uses.
"""

from __future__ import annotations


class DeviceError(Exception):
    """A refused or failed device operation."""

    def __init__(
        self,
        code: str,
        status: int = 400,
        message: str = "",
        retry_after: int | None = None,
        detail: dict | None = None,
    ) -> None:
        super().__init__(message or code)
        # Seconds for ``Retry-After`` on 429 / 503 answers.
        self.retry_after = retry_after
        # Extra fields of the HTTP error detail.
        self.detail = detail or {}
        self.code = code
        self.status = status
        self.message = message or code
