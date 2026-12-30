"""Error type of the plugins package.

Every failure carries a stable ``code`` (translated by the admin-ui) and an
English message for logs; ``src/api/admin_plugins.py`` maps it to HTTP.
"""

from __future__ import annotations

from typing import Any, Dict

# HTTP status per code; anything else is 422 (the input cannot be used).
_STATUS = {
    "plugin_not_found": 404,
    "skill_not_found": 404,
    "server_not_found": 404,
    "marketplace_not_found": 404,
    "marketplace_exists": 409,
    "marketplace_builtin": 409,
    "plugin_in_use": 409,
    "plugin_builtin": 409,
    "plugin_linked": 409,
    "skill_exists": 409,
    "download_failed": 502,
    "plugin_target_superadmin": 403,
    "plugin_server_conflict": 409,
    "plugin_import_stale": 409,
    "plugin_local_code_acceptance_required": 409,
}


class PluginError(Exception):
    """A plugin operation that failed for a reason the admin can act on."""

    def __init__(self, code: str, message: str = "", **extra: Any):
        super().__init__(message or code)
        self.code = code
        self.extra: Dict[str, Any] = extra

    @property
    def status(self) -> int:
        """HTTP status the API answers with."""
        return _STATUS.get(self.code, 422)
