"""Admin panel permissions and the route table that protects ``/admin/*``.

The admin panel is split into fine-grained **permissions** (called "areas"
in the code, a name kept from Phase 5). A permission granted to a user gives
full access (read and write) to what it covers (``PLAN_access_control.md``
Phase 6):

- ``profiles``          page Profili: create profiles and edit the ones the
                        user may use (tab Profili of the group rules) or
                        created (``src/access/manage.py``);
- ``plugins``           page Plugin: configure the plugins the user may use
                        (MCP servers and skills) and write skills;
                        installing / removing plugins is super-admin only;
- ``skills``, ``mcp``   older halves of ``plugins`` (skills only, MCP servers
                        only). Existing rules stay valid; the admin-ui shows
                        them only where they are in use;
- ``projects``          page Progetti: every project of the tenant, its
                        members and (phase 6) the project limits
                        (``PLAN_projects.md``);
- ``schedules``         page Job pianificati (all jobs, scheduler switch);
- ``whatsapp``          page WhatsApp;
- ``telegram``          page Telegram;
- ``accounts``          tab Account of the Users page;
- ``groups``            tab Gruppi of the Users page and every assignment of
                        users to groups;
- ``signin``            tab Accesso of the Users page (login mode, SSO, 2FA
                        policy, new accounts, SSO migration);
- ``service_accounts``  page Account di servizio;
- ``settings``          page Impostazioni;
- ``observability``     menu Osservabilità (metrics, feedback, diagnostics,
                        system).

"Panoramica" (dashboard) and "Sicurezza" are open to everyone who may enter
the panel, i.e. who holds at least one permission. The former "Memoria" page
only managed projects and became the page Progetti (permission ``projects``);
the remaining memory debug endpoints (``/admin/memory|ltm|stm``, cached SQL
queries) have no page and are super-admin only.
Super-admins (``admin`` role) hold every permission. Like every other
resource, a permission is usable when one of the user's groups allows it and
none denies it (``src/access/store.py``).

Storage: ``access_grants`` rows of a group with
``resource_type="admin_section"``, ``action`` ``allow`` / ``deny`` and
``resource_id`` = the permission id (e.g. ``profiles``). The route table
below still distinguishes ``read`` / ``write`` requests, but a granted
permission always covers both (``LEVEL_WRITE``).

``route_requirement`` maps every ``/admin/*`` request (method + path) to what
it needs; ``src.api.auth_login.require_admin_role`` applies it to every admin
router. A route missing from the table is super-admin only, and a test
(``test_admin_rbac.py``) fails when a route is not mapped explicitly.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Dict, Iterable, Optional, Tuple

AREA_PROFILES = "profiles"
AREA_PLUGINS = "plugins"
AREA_SKILLS = "skills"
AREA_MCP = "mcp"
AREA_PROJECTS = "projects"
AREA_DATASETS = "datasets"
AREA_SCHEDULES = "schedules"
AREA_WHATSAPP = "whatsapp"
AREA_TELEGRAM = "telegram"
AREA_ACCOUNTS = "accounts"
AREA_GROUPS = "groups"
AREA_SIGNIN = "signin"
AREA_SERVICE_ACCOUNTS = "service_accounts"
AREA_SETTINGS = "settings"
AREA_OBSERVABILITY = "observability"
# Order = order of the rows in the admin-ui "Autorizzazioni" tab.
AREAS: Tuple[str, ...] = (
    AREA_PROFILES,
    AREA_DATASETS,
    AREA_PLUGINS,
    AREA_SKILLS,
    AREA_MCP,
    AREA_PROJECTS,
    AREA_SCHEDULES,
    AREA_WHATSAPP,
    AREA_TELEGRAM,
    AREA_ACCOUNTS,
    AREA_GROUPS,
    AREA_SIGNIN,
    AREA_SERVICE_ACCOUNTS,
    AREA_SETTINGS,
    AREA_OBSERVABILITY,
)

LEVEL_READ = "read"
LEVEL_WRITE = "write"
_RANK = {LEVEL_READ: 1, LEVEL_WRITE: 2}


def grant_ids() -> Tuple[str, ...]:
    """Every valid ``resource_id`` of an ``admin_section`` rule."""
    return AREAS


def combine(grants: Optional[Iterable[str]]) -> Dict[str, str]:
    """Effective ``{permission: "write"}`` from the usable permission ids.

    A granted permission is full access, so the level is always ``write``;
    unknown ids (e.g. Phase-5 area names left in a dev database) are ignored.
    """
    return {a: LEVEL_WRITE for a in (grants or ()) if a in AREAS}


def level_allows(level: Optional[str], action: str) -> bool:
    """True if ``level`` (``read``/``write``/``None``) covers ``action``."""
    return _RANK.get(level or "", 0) >= _RANK.get(action, 99)


# --- runtime settings (/admin/settings) ------------------------------------------

# ``/admin/settings`` stores every runtime setting (``data/runtime.env``), but
# not all of them belong to the Settings page: the observability dialog of the
# Metrics page writes Prometheus / OpenTelemetry / Opik keys and the Scheduled
# jobs page the scheduler switch through the same endpoint. Each key is
# therefore checked against the permission that owns it.
OBSERVABILITY_SETTING_PREFIXES: Tuple[str, ...] = (
    "AION_PROMETHEUS_",
    "AION_METRICS_",
    "AION_OTEL_",
    "AION_OPIK_",
    "OPIK_",
)

# Non-secret keys any panel user may read: the dashboard (OCR / embeddings
# nodes, sandbox) and the MCP Hub (sandbox backend) show them.
PANEL_SETTING_KEYS = frozenset(
    {
        "AION_SANDBOX_BACKEND",
        "AION_OCR_BASE_URL",
        "AION_OCR_MODEL",
        "AION_EMBEDDING_URL",
        "AION_EMBEDDING_MODEL",
        "AION_RERANK_BASE_URL",
        "AION_RERANK_MODEL",
        "AION_RERANK_API_KEY",
    }
)


# Keys owned by the Scheduled jobs page (scheduler switch).
SCHEDULES_SETTING_KEYS = frozenset({"AION_CRON_ENABLED"})


def setting_area(key: str) -> str:
    """Permission that owns a runtime setting: ``observability``,
    ``schedules`` or ``settings`` (everything else, the Settings page)."""
    if key.upper().startswith(OBSERVABILITY_SETTING_PREFIXES):
        return AREA_OBSERVABILITY
    if key in SCHEDULES_SETTING_KEYS:
        return AREA_SCHEDULES
    return AREA_SETTINGS


def readable_setting(key: str, areas: Dict[str, str]) -> bool:
    """True if a caller with ``areas`` may read ``key`` from ``/admin/settings``."""
    if key in PANEL_SETTING_KEYS:
        return True
    return level_allows(areas.get(setting_area(key)), LEVEL_READ)


# --- route table ---------------------------------------------------------------

# Requirement kinds.
KIND_AREA = "area"  # one of ``areas`` at ``action``
KIND_PANEL = "panel"  # anybody who may enter the admin panel
KIND_SUPERADMIN = "superadmin"  # never delegable


@dataclass(frozen=True)
class Requirement:
    """What a request needs: ``kind`` plus, for ``area``, the accepted
    permissions (any of them is enough) and the action (``read`` / ``write``)."""

    kind: str
    areas: Tuple[str, ...] = ()
    action: str = LEVEL_READ


def _method_action(method: str) -> str:
    return LEVEL_READ if method.upper() in ("GET", "HEAD", "OPTIONS") else LEVEL_WRITE


# Ordered rules: (methods or None for all, path regex, kind, permissions,
# action or None = from the method). First match wins; paths are relative to
# the API root (``/admin/...``), path parameters matched by ``[^/]+``. When a
# rule lists several permissions, any of them is enough (shared reads).
_PR, _SC = AREA_PROFILES, AREA_SCHEDULES
# ``plugins`` covers both older permissions, each of which keeps its own half.
_SK, _MC = (AREA_PLUGINS, AREA_SKILLS), (AREA_PLUGINS, AREA_MCP)
_PL = (AREA_PLUGINS, AREA_SKILLS, AREA_MCP)
_WA, _TG, _OB = AREA_WHATSAPP, AREA_TELEGRAM, AREA_OBSERVABILITY
_PJ = AREA_PROJECTS
_DS = AREA_DATASETS
_AC, _GR, _SI, _SA, _ST = (
    AREA_ACCOUNTS,
    AREA_GROUPS,
    AREA_SIGNIN,
    AREA_SERVICE_ACCOUNTS,
    AREA_SETTINGS,
)
_SUPER = KIND_SUPERADMIN
_RULES: Tuple[
    Tuple[Optional[Tuple[str, ...]], str, str, Tuple[str, ...], Optional[str]], ...
] = (
    # Tokens of external apps: never delegable.
    (None, r"/admin/apps(/.*)?", _SUPER, (), None),
    # Never delegable: one-click update of the whole stack.
    (None, r"/admin/update(/.*)?", _SUPER, (), None),
    # Backup configuration can export the database/.env to an arbitrary
    # bucket: super-admin only (like self-update).
    (None, r"/admin/backups(/.*)?", _SUPER, (), None),
    # Extension registry (pairing codes, service-account keys): never delegable.
    (None, r"/admin/extensions(/.*)?", _SUPER, (), None),
    # Tamper-evident activity log: reading, verifying and exporting the full
    # history of every admin is reserved to super-admins.
    (None, r"/admin/audit-chain(/.*)?", _SUPER, (), None),
    # Installing / removing MCP servers (Hub, market, integrity repair,
    # integrations catalogue) is reserved to super-admins: a delegated user
    # only configures the servers already installed and allowed to them.
    (
        ("POST",),
        r"/admin/mcp/(install|install-from-catalog|probe-remote)",
        _SUPER,
        (),
        None,
    ),
    (("POST",), r"/admin/mcp/integrity/repair(-all)?", _SUPER, (), None),
    (("DELETE",), r"/admin/mcp/[^/]+", _SUPER, (), None),
    (None, r"/admin/market(/.*)?", _SUPER, (), None),
    # Plugins (src/api/admin_plugins.py): marketplaces, previews and installs
    # bring third-party code in, removing one deletes the users' credentials.
    (None, r"/admin/plugin-market(/.*)?", _SUPER, (), None),
    (("DELETE",), r"/admin/plugins/[^/]+", _SUPER, (), None),
    # Assembling a plugin decides which servers its agents and users get.
    (("POST",), r"/admin/plugins", _SUPER, (), None),
    (("PUT",), r"/admin/plugins/[^/]+/content", _SUPER, (), None),
    # Plugin list and icons: the Plugin page and the agent editor.
    (("GET",), r"/admin/plugins", KIND_AREA, (*_PL, _PR), LEVEL_READ),
    (("POST",), r"/admin/plugins/icons", KIND_AREA, (*_PL, _PR), LEVEL_READ),
    (("GET",), r"/admin/plugins/[^/]+(/.*)?", KIND_AREA, _PL, None),
    # Changing which agents use a plugin edits the agents.
    (("PUT",), r"/admin/plugins/[^/]+/agents/[^/]+", KIND_AREA, (_PR,), None),
    (None, r"/admin/plugins/[^/]+(/.*)?", KIND_AREA, _MC, None),
    # Uploading / activating custom MCP servers is super-admin only (like market install).
    (None, r"/admin/mcp-custom/uploads(/.*)?", _SUPER, (), None),
    # Removing an integration deletes the users' data of that server.
    (("POST",), r"/admin/mcp-integrations/sync-from-registry", _SUPER, (), None),
    (("DELETE",), r"/admin/mcp-integrations/[^/]+", _SUPER, (), None),
    # Projects (page Progetti, src/api/admin_projects.py): workspaces,
    # members, memory moderation and the per-tenant limits.
    (None, r"/admin/(projects|project-settings)(/.*)?", KIND_AREA, (_PJ,), None),
    # Datasets (page Dataset, src/api/admin_datasets.py) have their own area;
    # dataset limits/parameters are under Settings.
    (None, r"/admin/datasets(/.*)?", KIND_AREA, (_DS,), None),
    (None, r"/admin/dataset-migration(/.*)?", KIND_AREA, (_DS,), None),
    (None, r"/admin/dataset-settings(/.*)?", KIND_AREA, (_ST,), None),
    # Memory debug endpoints without a page (LTM notes of every user and
    # project, STM consolidation, every cached SQL query): super-admin only
    # since the "Memoria" page became the page Progetti.
    (None, r"/admin/(memory|ltm|stm|query-memory)(/.*)?", _SUPER, (), None),
    # Pages open to every panel user: dashboard ("Panoramica") and security
    # ("Sicurezza", MCP scans included). ``profile-memory`` (USER.md of a
    # profile) checks its own caller in the endpoint.
    (
        None,
        r"/admin/(dashboard|stats|version-check|release-notes)(/.*)?",
        KIND_PANEL,
        (),
        None,
    ),
    (
        None,
        r"/admin/(profile-memory|security)(/.*)?",
        KIND_PANEL,
        (),
        None,
    ),
    (("POST",), r"/admin/mcp/scan", KIND_PANEL, (), None),
    # --- explicit overrides (before the prefix rules) ---
    # Reading an MCP secret value is a write-level operation of the Hub.
    (("GET",), r"/admin/mcp/[^/]+/secret/[^/]+", KIND_AREA, _MC, LEVEL_WRITE),
    # Starting a diagnostics run is an action even if exposed as GET (SSE).
    (("GET",), r"/admin/diagnostics/run-tests", KIND_AREA, (_OB,), LEVEL_WRITE),
    # Catalogues read by the profile editor (profiles) and by the Plugin page.
    (
        ("GET",),
        r"/admin/(registry|native-tools|mcp-integrations|mcp/connector-catalog)(/.*)?",
        KIND_AREA,
        (_PR, *_MC),
        LEVEL_READ,
    ),
    # Runtime settings: read by the dashboard, Hub, Metrics, Scheduled jobs and
    # Settings pages (keys filtered per permission in src/api/settings_api.py);
    # written by the Settings page (settings), the observability dialog
    # (observability) and the scheduler switch (schedules), each changed key
    # checked against its own permission by the endpoint.
    (("GET",), r"/admin/settings", KIND_PANEL, (), LEVEL_READ),
    (None, r"/admin/settings", KIND_AREA, (_ST, _SC, _OB), None),
    # Profile list (names, descriptions, each flagged ``manageable``): read by
    # almost every page (Profiles, Memory, Security, Scheduled jobs, Telegram /
    # WhatsApp bindings, Metrics / Diagnostics filters), so open to every
    # panel user. Single profiles are scoped in the endpoints.
    (("GET",), r"/admin/profiles", KIND_PANEL, (), LEVEL_READ),
    # Skill list: the Plugin page (manageable skills) and the skill picker of
    # the profile editor (the UI keeps only the skills the user may use).
    (("GET",), r"/admin/skills", KIND_AREA, (*_SK, _PR), LEVEL_READ),
    # User list (not single users): Accounts tab, group members picker,
    # Metrics user filter.
    (("GET",), r"/admin/users", KIND_AREA, (_AC, _GR, _OB), LEVEL_READ),
    # Group list and a user's groups: shown (read-only) next to accounts and
    # service accounts; changing a user's groups needs ``groups``.
    (("GET",), r"/admin/groups", KIND_AREA, (_GR, _AC, _SA), LEVEL_READ),
    (("GET",), r"/admin/users/[^/]+/groups", KIND_AREA, (_GR, _AC), LEVEL_READ),
    (None, r"/admin/users/[^/]+/groups", KIND_AREA, (_GR,), None),
    # A user's personal rules: readable next to the account (Accessi dialog),
    # changed only with ``groups`` (they win over every group rule).
    (("GET",), r"/admin/users/[^/]+/rules", KIND_AREA, (_GR, _AC), LEVEL_READ),
    (None, r"/admin/users/[^/]+/rules", KIND_AREA, (_GR,), None),
    # Effective access of a user and the rule catalogue: the "Accessi" dialog
    # of the Accounts tab and the rule editor of the Groups tab.
    (
        ("GET",),
        r"/admin/users/[^/]+/effective-access",
        KIND_AREA,
        (_AC, _GR),
        LEVEL_READ,
    ),
    (("GET",), r"/admin/access/catalog", KIND_AREA, (_GR, _AC), LEVEL_READ),
    # SMTP status: the Accounts and Accesso tabs show whether invites and
    # setup links go out by email.
    (("GET",), r"/admin/smtp", KIND_AREA, (_ST, _AC, _SI), LEVEL_READ),
    # Per-user 2FA reset and SSO identity unlink belong to the account.
    (None, r"/admin/auth/users(/.*)?", KIND_AREA, (_AC,), None),
    # App identity (OAuth/OBO apps) is managed by super-admins only.
    (None, r"/admin/apps(/.*)?", _SUPER, (), None),
    # --- Users page tabs and service accounts ---
    (None, r"/admin/users(/.*)?", KIND_AREA, (_AC,), None),
    (None, r"/admin/(groups|access)(/.*)?", KIND_AREA, (_GR,), None),
    (None, r"/admin/(auth|sso|admin/sso)(/.*)?", KIND_AREA, (_SI,), None),
    (None, r"/admin/service-accounts(/.*)?", KIND_AREA, (_SA,), None),
    # --- agents (per-item scoping in the endpoints, src/access/manage.py) ---
    (None, r"/admin/(profiles|subagents)(/.*)?", KIND_AREA, (_PR,), None),
    (None, r"/admin/skills(/.*)?", KIND_AREA, _SK, None),
    (
        None,
        r"/admin/(mcp|mcp-custom|mcp-integrations|registry)(/.*)?",
        KIND_AREA,
        _MC,
        None,
    ),
    (None, r"/admin/cron-jobs(/.*)?", KIND_AREA, (_SC,), None),
    # --- channels ---
    (None, r"/admin/whatsapp(/.*)?", KIND_AREA, (_WA,), None),
    (None, r"/admin/telegram(/.*)?", KIND_AREA, (_TG,), None),
    # --- settings (Settings page tabs; "branding" = logo and colours, the
    # public read used by every page is ``GET /branding``, outside /admin) ---
    (
        None,
        r"/admin/(settings|llm-providers|stt|smtp|smb|branding|network|backups)(/.*)?",
        KIND_AREA,
        (_ST,),
        None,
    ),
    # --- observability ---
    (
        None,
        r"/admin/(metrics|feedback|diagnostics|system|profiling)(/.*)?",
        KIND_AREA,
        (_OB,),
        None,
    ),
)
_COMPILED = tuple(
    (methods, re.compile(f"^{pattern}$"), kind, areas, action)
    for methods, pattern, kind, areas, action in _RULES
)


def route_requirement(method: str, path: str) -> Optional[Requirement]:
    """Requirement of an admin request, ``None`` when the route is unmapped
    (callers treat that as super-admin only)."""
    clean = "/" + path.strip("/")
    for methods, rx, kind, areas, action in _COMPILED:
        if methods is not None and method.upper() not in methods:
            continue
        if rx.match(clean):
            return Requirement(kind, areas, action or _method_action(method))
    return None
