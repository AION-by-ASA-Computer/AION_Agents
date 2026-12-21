"""Domain error of the device gateway.

``code`` is a stable machine string returned by the HTTP APIs and by the agent
tools; ``status`` is the HTTP status the API layer uses.
"""

from __future__ import annotations


class DeviceError(Exception):
    """A refused or failed device operation."""

    def __init__(self, code: str, status: int = 400, message: str = "") -> None:
        super().__init__(message or code)
        self.code = code
        self.status = status
        self.message = message or code
