"""
Workspace isolato per sessione chat: uploads, derived, workspace (script/dati generati).
Tutti i path sono validati per evitare directory traversal.

Where a session lives (``PLAN_projects.md`` §5, phase 1)
--------------------------------------------------------
This module is the **only** place that knows where a session folder is:

- classic chats:  ``data/sessions/<session_id>/``
- project chats:  ``data/projects/<slug>/sessions/<session_id>/``

``session_fs`` / ``session_root`` resolve, in order:

1. ``AION_SESSION_ROOT`` (absolute) when ``AION_CHAT_SESSION_ID`` names the
   same session: set by the backend for MCP workers and sandbox processes,
   which have no DB access;
2. the in-memory binding ``session_id -> project slug`` filled by the backend
   (``bind_session_project``; ``src.projects.sessions.prime_session_root``
   reads ``conversations.project_id``) before anything is written;
3. a disk probe: ``data/sessions/<id>`` if it exists, else the first
   ``data/projects/*/sessions/<id>`` (restart with a cold cache);
4. ``data/sessions/<id>``.

The DB is never read from here (sync code on hot paths): the async backend
primes the binding. Inside a sandbox container the session is mounted flat
at ``/session`` (``AION_SANDBOX_FLAT_SESSION_ROOT``), unchanged.

Project context, read only
--------------------------
A project chat also sees the project's context under the virtual prefix
``project/``: the folder ``data/projects/<slug>/context/`` (``SOUL.md``,
``docs/``, ``derived/``). The other chats live in ``sessions/``, a sibling
of ``context/``, so they are never inside what a chat or a sandbox can see.
It is readable through ``resolve_for_read`` only: ``safe_resolve`` refuses
``project/...`` in project chats, so no tool can write there. Processes
find it through ``AION_PROJECT_ROOT`` (which points to ``context/``).
"""

from __future__ import annotations

import os
import re
import shutil
import uuid
import mimetypes
import logging
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger("aion.session_workspace")

_SAFE_REL = re.compile(r"^[a-zA-Z0-9._/\-]+$")
# Project slugs (``src.projects.service.slugify``: ``[a-z0-9-]``; legacy
# SQL QueryMemory slugs may also contain ``_``).
_PROJECT_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_\-]{0,127}$")
_SAFE_SEGMENT = re.compile(r"^[a-zA-Z0-9._\-]+$")
_SESSION_ID_RE = re.compile(r"^[a-zA-Z0-9\-_]{4,128}$")

# Virtual read-only root of a project chat (see module docstring).
PROJECT_PREFIX = "project"
# Folder of ``data/projects/<slug>/`` holding the shared context; the only
# one ever exposed to a chat (``project/``) or mounted in a sandbox.
PROJECT_CONTEXT_DIR = "context"
# What ``project/`` exposes of ``context/``. ``context/`` holds nothing else
# by design; the list stays as defence in depth for the read tools.
PROJECT_READABLE = frozenset({"SOUL.md", "docs", "derived"})

# Virtual read-only root of the chat's agent knowledge documents: ``agent/``
# maps to the agent folder ``config/profiles/<slug>/`` of the global agent
# (profile) the chat uses (``src/agent_documents.py``). Only ``docs/``
# (originals) and ``derived/`` (extracted text) are exposed; the profile YAML
# and SOUL.md in the same folder never are.
AGENT_PREFIX = "agent"
AGENT_READABLE = frozenset({"docs", "derived"})

# Top-level dirs exposed to sandbox list/grep/glob (and typical agent workflows).
SESSION_CONTENT_ROOTS = frozenset(
    {"uploads", "derived", "workspace", "unpacked", PROJECT_PREFIX, AGENT_PREFIX, ""}
)
# Virtual listing keys for GET /sessions/{id}/files?subdir=...
LISTABLE_SUBDIRS = SESSION_CONTENT_ROOTS | frozenset({"tool_results"})

_REPO_ROOT = Path(__file__).resolve().parents[1]


def _running_in_docker() -> bool:
    return Path("/.dockerenv").exists()


def _repo_data_dir() -> Path:
    return (_REPO_ROOT / "data").resolve()


def data_root() -> Path:
    """
    Resolve writable data directory.

    ``AION_DATA_DIR=/app/data`` from Docker templates is rewritten to ``data/``
    when the API runs on the host (path not writable / ``/.dockerenv`` absent).

    Inside sandbox containers, ``AION_DATA_DIR=/session`` with flat mount returns
    ``/session`` directly (session root is the mount point).
    """
    raw = (os.getenv("AION_DATA_DIR") or "data").strip() or "data"
    if _flat_session_mount() and raw == "/session":
        return Path("/session").resolve()

    p = Path(raw)
    if not p.is_absolute():
        return (_REPO_ROOT / p).resolve()

    p = p.resolve()
    fallback = _repo_data_dir()

    docker_template = str(p).startswith("/app/")
    if docker_template and not _running_in_docker():
        logger.warning(
            "AION_DATA_DIR=%s is a Docker path on the host; using %s",
            raw,
            fallback,
        )
        return fallback

    if p.exists():
        if os.access(p, os.W_OK):
            return p
    else:
        try:
            p.mkdir(parents=True, exist_ok=True)
            return p
        except (OSError, PermissionError):
            pass

    if p != fallback:
        logger.warning(
            "AION_DATA_DIR=%s is not writable; using %s",
            raw,
            fallback,
        )
        try:
            fallback.mkdir(parents=True, exist_ok=True)
        except (OSError, PermissionError):
            pass
        return fallback
    return p


def _flat_session_mount() -> bool:
    if os.environ.get("AION_SANDBOX_FLAT_SESSION_ROOT", "").lower() in (
        "1",
        "true",
        "yes",
        "on",
    ):
        return True
    return (os.getenv("AION_DATA_DIR") or "").strip() == "/session"


def contained_path_str(base: Path, relative: str = "") -> str:
    """Join ``relative`` under ``base`` and return a real path still inside ``base``.

    ``os.path.commonpath`` is the CodeQL-recognized sanitizer for
    ``py/path-injection``. ``Path.resolve()`` / ``is_relative_to()`` are not,
    and calling them on a user-influenced Path is itself a sink.
    """
    base_real = os.path.realpath(os.fspath(base))
    rel = (relative or "").replace("\\", "/").strip("/")
    if rel:
        parts: List[str] = []
        for part in rel.split("/"):
            if part in ("", ".", "..") or not _SAFE_SEGMENT.match(part):
                raise ValueError("path non consentito")
            parts.append(part)
        joined = os.path.join(base_real, *parts)
    else:
        joined = base_real
    cand_real = os.path.realpath(joined)
    try:
        common = os.path.commonpath([base_real, cand_real])
    except ValueError as exc:
        raise ValueError("path fuori dalla sessione") from exc
    if common != base_real:
        raise ValueError("path fuori dalla sessione")
    return cand_real


# --- session -> project binding (in-memory, backend process) -------------------

# session_id -> project slug (``None`` = classic chat). Filled by the backend
# (``bind_session_project``) and by the disk probe. The backend runs with
# ``--workers 1``, so a process-local dict is coherent.
_SESSION_PROJECT: Dict[str, Optional[str]] = {}

# session_id -> absolute agent folder of the chat's current global agent
# (``None`` = personal agent / no agent documents). Set by ``get_agent`` on
# every turn (``bind_session_agent``): the profile of a chat can change, and
# MCP workers of the session are respawned on a switch, so the
# ``AION_AGENT_ROOT`` they receive always matches the current agent.
_SESSION_AGENT: Dict[str, Optional[str]] = {}


def normalize_project_slug(slug: str) -> str:
    """Validated project slug (folder name under ``data/projects/``)."""
    s = (slug or "").strip()
    if not _PROJECT_SLUG_RE.match(s):
        raise ValueError("project slug non valido")
    return s


def projects_root() -> Path:
    """``data/projects/``: one folder per project."""
    return Path(contained_path_str(data_root(), "projects"))


def project_root(slug: str) -> Path:
    """``data/projects/<slug>/`` (not created)."""
    return Path(contained_path_str(projects_root(), normalize_project_slug(slug)))


def project_context_root(slug: str) -> Path:
    """``data/projects/<slug>/context/`` (not created): the shared, read-only
    context of the project (``SOUL.md``, ``docs/``, ``derived/``).

    It is the **only** project folder a sandbox ever sees (mounted on
    ``/project:ro`` in the container, the only Landlock read root): keeping
    it apart from ``sessions/`` means a script run by the agent cannot reach
    the other members' chats, whatever it does (``PLAN_projects.md`` §5, D3).
    """
    return Path(contained_path_str(project_root(slug), PROJECT_CONTEXT_DIR))


def migrate_legacy_project_layout(slug: str) -> None:
    """Move ``SOUL.md`` / ``docs/`` / ``derived/`` from the project root into
    ``context/`` (layout before the ``context/`` split). Idempotent and cheap:
    only entries still at the root and missing from ``context/`` are moved,
    and nothing is created when there is nothing to move."""
    root = project_root(slug)
    legacy = [
        name
        for name in sorted(PROJECT_READABLE)
        if os.path.lexists(contained_path_str(root, name))
    ]
    if not legacy:
        return
    context = project_context_root(slug)
    os.makedirs(context, exist_ok=True)
    for name in legacy:
        target = os.path.join(context, name)
        if os.path.lexists(target):
            # Both exist (should not happen): keep context/, leave the old
            # entry for a human to inspect rather than deleting data.
            logger.warning(
                "project %s: legacy %s kept, context/%s exists", slug, name, name
            )
            continue
        os.replace(os.path.join(root, name), target)


def ensure_project_dirs(slug: str) -> Path:
    """Create ``data/projects/<slug>/{context/{docs,derived},sessions}``
    (moving a legacy layout into ``context/`` first); return the root.

    ``context/`` must exist before a sandbox container of the project starts:
    it is bind-mounted, and a folder created later would never appear there.
    """
    root = project_root(slug)
    migrate_legacy_project_layout(slug)
    for sub in (
        f"{PROJECT_CONTEXT_DIR}/docs",
        f"{PROJECT_CONTEXT_DIR}/derived",
        "sessions",
    ):
        os.makedirs(contained_path_str(root, sub), exist_ok=True)
    return root


def bind_session_project(session_id: str, project_slug: Optional[str]) -> None:
    """Record that ``session_id`` belongs to ``project_slug`` (``None`` =
    classic chat). Call before the first write of a project chat: from then
    on every helper of this module resolves to the project folder."""
    sid = normalize_session_id(session_id)
    _SESSION_PROJECT[sid] = (
        normalize_project_slug(project_slug) if project_slug else None
    )


def session_binding(session_id: str) -> tuple[bool, Optional[str]]:
    """``(known, slug)`` from the binding cache only (no disk probe)."""
    sid = (session_id or "").strip()
    return (sid in _SESSION_PROJECT, _SESSION_PROJECT.get(sid))


def forget_session_binding(session_id: str) -> None:
    """Drop the cached project and agent bindings (conversation purged)."""
    _SESSION_PROJECT.pop((session_id or "").strip(), None)
    _SESSION_AGENT.pop((session_id or "").strip(), None)


def clear_session_bindings() -> None:
    """Drop every cached binding (tests)."""
    _SESSION_PROJECT.clear()
    _SESSION_AGENT.clear()


def bind_session_agent(session_id: str, agent_root: Optional[Path]) -> None:
    """Record the agent folder whose documents ``session_id`` reads under
    ``agent/`` (``None``: the chat's agent has no documents folder, e.g. a
    personal agent). Called by ``get_agent`` before the MCP workers spawn."""
    sid = normalize_session_id(session_id)
    _SESSION_AGENT[sid] = os.path.realpath(agent_root) if agent_root else None


def _started_for(sid: str) -> bool:
    """True in processes started for this very session (MCP worker, sandbox)."""
    return (os.environ.get("AION_CHAT_SESSION_ID") or "").strip() == sid


def _env_session_root(sid: str) -> Optional[str]:
    """``AION_SESSION_ROOT`` when this process was started for ``sid``."""
    raw = (os.environ.get("AION_SESSION_ROOT") or "").strip()
    if raw and os.path.isabs(raw) and _started_for(sid):
        return raw
    return None


def _probe_project_slug(sid: str) -> Optional[str]:
    """Project of an existing session folder found on disk (cold cache).

    Every probed path goes through ``contained_path_str`` (``os.path.commonpath``
    check, the CodeQL ``py/path-injection`` sanitizer): ``sid`` comes from the
    request, so a plain ``os.path.join`` would be flagged even though the id is
    already validated by ``normalize_session_id``.
    """
    root = data_root()
    try:
        if os.path.isdir(contained_path_str(root, f"sessions/{sid}")):
            return None
        base = Path(contained_path_str(root, "projects"))
    except ValueError:
        return None
    try:
        names = sorted(os.listdir(base))
    except OSError:
        return None
    for name in names:
        if not _PROJECT_SLUG_RE.match(name):
            continue
        try:
            candidate = contained_path_str(base, f"{name}/sessions/{sid}")
        except ValueError:
            continue
        if os.path.isdir(candidate):
            return name
    return None


def session_project_slug(session_id: str) -> Optional[str]:
    """Project slug of a session (``None`` for classic chats).

    Order: binding cache, ``AION_PROJECT_SLUG`` of a process started for this
    session, then the disk probe (a positive result is cached; a negative one
    is not, so a later ``bind_session_project`` still wins).
    """
    sid = normalize_session_id(session_id)
    if sid in _SESSION_PROJECT:
        return _SESSION_PROJECT[sid]
    env_slug = (os.environ.get("AION_PROJECT_SLUG") or "").strip()
    if env_slug and _started_for(sid):
        return normalize_project_slug(env_slug)
    slug = _probe_project_slug(sid)
    if slug:
        _SESSION_PROJECT[sid] = slug
    return slug


def _session_base(sid: str) -> str:
    """Absolute session folder (not created), see the module docstring."""
    env_root = _env_session_root(sid)
    if env_root:
        return os.path.realpath(env_root)
    slug = session_project_slug(sid)
    root = data_root()
    if slug:
        return contained_path_str(root, f"projects/{slug}/sessions/{sid}")
    return contained_path_str(root, f"sessions/{sid}")


def session_fs(session_id: str, relative: str = "") -> str:
    """Absolute path under this session (classic or project chat), confined
    to the session folder. See the module docstring for the resolution."""
    sid = normalize_session_id(session_id)
    if _flat_session_mount():
        return contained_path_str(data_root(), relative)
    return contained_path_str(Path(_session_base(sid)), relative)


def session_project_root(session_id: str) -> Optional[Path]:
    """Read-only context folder of a project chat
    (``data/projects/<slug>/context/``), ``None`` for classic chats.

    Never the whole project folder: ``sessions/`` (other members' chats)
    stays outside. ``AION_PROJECT_ROOT`` wins in processes started for this session (MCP
    workers on the host, ``/project`` inside the sandbox container).
    """
    sid = normalize_session_id(session_id)
    raw = (os.environ.get("AION_PROJECT_ROOT") or "").strip()
    if raw and os.path.isabs(raw) and _started_for(sid):
        return Path(os.path.realpath(raw))
    if _flat_session_mount():
        return None
    slug = session_project_slug(sid)
    return project_context_root(slug) if slug else None


def session_agent_root(session_id: str) -> Optional[Path]:
    """Agent folder read under ``agent/`` (only its ``docs/`` and ``derived/``
    are ever exposed), ``None`` when the chat's agent has none.

    ``AION_AGENT_ROOT`` wins in processes started for this session (MCP
    workers on the host, ``/agent`` inside the sandbox container); in the
    backend the binding of ``bind_session_agent`` decides.
    """
    sid = normalize_session_id(session_id)
    raw = (os.environ.get("AION_AGENT_ROOT") or "").strip()
    if raw and os.path.isabs(raw) and _started_for(sid):
        return Path(os.path.realpath(raw))
    if _flat_session_mount():
        return None
    bound = _SESSION_AGENT.get(sid)
    return Path(bound) if bound else None


def _is_project_path(rel: str) -> bool:
    return rel == PROJECT_PREFIX or rel.startswith(PROJECT_PREFIX + "/")


def _is_agent_path(rel: str) -> bool:
    return rel == AGENT_PREFIX or rel.startswith(AGENT_PREFIX + "/")


def _virtual_root(sid: str, rel: str) -> Optional[tuple[str, Path, frozenset]]:
    """``(prefix, folder, readable top-level names)`` when ``rel`` is under a
    read-only virtual root of this chat (``project/`` of a project chat,
    ``agent/`` of a chat whose agent has documents), else ``None``: then the
    name is an ordinary session folder."""
    if _is_project_path(rel):
        root = session_project_root(sid)
        if root is not None:
            return PROJECT_PREFIX, root, PROJECT_READABLE
    elif _is_agent_path(rel):
        root = session_agent_root(sid)
        if root is not None:
            return AGENT_PREFIX, root, AGENT_READABLE
    return None


def resolve_for_read(
    session_id: str, relative_path: str, *, must_exist: bool = False
) -> Path:
    """Like ``safe_resolve``, plus the read-only ``project/`` and ``agent/``
    prefixes.

    In a project chat ``project/<x>`` maps to ``data/projects/<slug>/context/<x>``
    where ``<x>`` starts with ``SOUL.md``, ``docs`` or ``derived`` (``project``
    alone is the listing root). Likewise ``agent/<x>`` maps to the agent
    folder ``config/profiles/<slug>/<x>`` with ``<x>`` under ``docs`` or
    ``derived``. Anything else under a prefix (e.g. ``project/sessions/...``,
    ``agent/<slug>.yaml``) is refused, and the realpath must stay inside the
    folder (symlinks cannot escape). Use it only for reads: the caller must
    not write to the returned path.
    """
    sid = normalize_session_id(session_id)
    rel = (relative_path or "").strip().replace("\\", "/").lstrip("/")
    vroot = _virtual_root(sid, rel)
    if vroot is None:
        # Not a prefix, or a chat without that root: an ordinary session path.
        return safe_resolve(sid, rel, must_exist=must_exist)
    prefix, root, readable = vroot
    if ".." in rel or not _SAFE_REL.match(rel):
        raise ValueError("path non consentito")
    inner = rel[len(prefix) :].strip("/")
    if inner and inner.split("/", 1)[0] not in readable:
        raise ValueError(f"{prefix}/ espone solo: " + ", ".join(sorted(readable)))
    full = contained_path_str(root, inner)
    if must_exist and not os.path.exists(full):
        raise FileNotFoundError(relative_path)
    return Path(full)


def expand_read_root(session_id: str, root_rel: str) -> List[tuple[Path, Path, str]]:
    """Folders a recursive read tool (grep, glob, recursive listing) walks.

    Returns ``(base, folder, prefix)`` triples: results are shown as
    ``prefix + path relative to base``. For ``project`` itself only the
    readable folders (``docs/``, ``derived/``) are returned (``context/``
    never contains the other members' chats anyway).
    """
    sid = normalize_session_id(session_id)
    rel = (root_rel or "").strip().replace("\\", "/").strip("/")
    vroot = _virtual_root(sid, rel)
    if vroot is None:
        return [(Path(session_fs(sid)), safe_resolve(sid, rel), "")]
    name_prefix, root, readable = vroot
    prefix = name_prefix + "/"
    if rel == name_prefix:
        # The bare prefix walks only the readable folders (``agent`` never
        # reaches the profile YAML next to ``docs/``).
        out = []
        for name in sorted(readable):
            folder = resolve_for_read(sid, f"{name_prefix}/{name}")
            if folder.is_dir():
                out.append((root, folder, prefix))
        return out
    return [(root, resolve_for_read(sid, rel), prefix)]


def display_relative_path(session_id: str, path: Path) -> str:
    """Path shown to the agent: ``project/...`` / ``agent/...`` for files of
    the project context / agent documents, the session-relative path
    otherwise."""
    p = Path(os.path.realpath(path))
    for prefix, root in (
        (PROJECT_PREFIX, session_project_root(session_id)),
        (AGENT_PREFIX, session_agent_root(session_id)),
    ):
        if root is None:
            continue
        try:
            return f"{prefix}/" + p.relative_to(root).as_posix()
        except ValueError:
            pass
    return p.relative_to(Path(session_fs(session_id))).as_posix()


def normalize_session_id(session_id: str) -> str:
    sid = (session_id or "").strip()
    if not _SESSION_ID_RE.match(sid):
        raise ValueError("session_id non valido")
    return sid


def session_root(session_id: str) -> Path:
    return Path(session_fs(session_id))


def ensure_session_dirs(session_id: str) -> Path:
    sid = normalize_session_id(session_id)
    root_s = session_fs(sid)
    for sub in ("uploads", "derived", "workspace"):
        os.makedirs(session_fs(sid, sub), exist_ok=True)
    return Path(root_s)


def safe_resolve(
    session_id: str, relative_path: str, *, must_exist: bool = False
) -> Path:
    """
    Risolve un path relativo sotto la root sessione (qualsiasi sottopath valido, es. uploads/, workspace/, unpacked/).
    `relative_path` non deve iniziare con / o contenere ..
    """
    sid = normalize_session_id(session_id)
    rel = (relative_path or "").strip().replace("\\", "/").lstrip("/")
    if ".." in rel:
        raise ValueError("path non consentito")
    if rel and not _SAFE_REL.match(rel):
        raise ValueError("caratteri path non consentiti")
    # In a project chat ``project/`` is the read-only project context, and
    # ``agent/`` the agent's documents: no writer may obtain a path there
    # (readers use ``resolve_for_read``).
    vroot = _virtual_root(sid, rel)
    if vroot is not None:
        raise ValueError(f"{vroot[0]}/ è in sola lettura")
    ensure_session_dirs(sid)
    full_s = session_fs(sid, rel)
    if must_exist and not os.path.exists(full_s):
        raise FileNotFoundError(relative_path)
    return Path(full_s)


def _resolve_listed_subdir(session_id: str, sub: str) -> Path:
    """Resolve a validated subpath under the session root."""
    rel = sub.strip().replace("\\", "/").strip("/")
    if not rel or not _SAFE_REL.match(rel):
        raise ValueError(f"subdir non valido: {sub}")
    parts = rel.split("/")
    top = parts[0]
    if top not in SESSION_CONTENT_ROOTS - {""}:
        raise ValueError(
            f"subdir deve essere uno tra: {', '.join(sorted(LISTABLE_SUBDIRS))}"
        )
    for part in parts:
        if part in (".", "..") or not _SAFE_SEGMENT.match(part):
            raise ValueError("path non consentito")
    return Path(session_fs(session_id, rel))


def _list_project_dir(session_id: str, sub: str) -> List[Dict[str, Any]]:
    """Files of a ``project/...`` or ``agent/...`` folder (read-only roots)."""
    d = resolve_for_read(session_id, sub)
    if not d.is_dir():
        return []
    vroot = _virtual_root(normalize_session_id(session_id), sub)
    out: List[Dict[str, Any]] = []
    for p in sorted(d.iterdir()):
        if p.name.startswith(".") or not p.is_file():
            continue
        if vroot is not None and sub == vroot[0] and p.name not in vroot[2]:
            continue  # only the readable entries (the agent YAML stays hidden)
        mime, _ = mimetypes.guess_type(p.name)
        out.append(
            {
                "name": p.name,
                "relative_path": display_relative_path(session_id, p),
                "size_bytes": p.stat().st_size,
                "mime": mime or "application/octet-stream",
            }
        )
    return out


def list_dir(session_id: str, subdir: str = "uploads") -> List[Dict[str, Any]]:
    root = ensure_session_dirs(session_id)
    sub = subdir.strip().replace("\\", "/").strip("/")
    if sub == ".":
        sub = ""
    if _virtual_root(normalize_session_id(session_id), sub) is not None:
        return _list_project_dir(session_id, sub)
    if sub in LISTABLE_SUBDIRS:
        if sub == "tool_results":
            return _list_tool_results_files(session_id)
        d = _resolve_listed_subdir(session_id, sub)
        if not d.is_dir():
            return []
        all_names = set(p.name for p in d.iterdir() if p.is_file())
        out: List[Dict[str, Any]] = []
        for p in sorted(d.iterdir()):
            if p.is_file():
                if p.name.startswith("."):
                    continue
                if sub == "uploads":
                    is_alias = False
                    for name in all_names:
                        if (
                            name != p.name
                            and name.endswith("_" + p.name)
                            and len(name) == len(p.name) + 11
                        ):
                            is_alias = True
                            break
                    if is_alias:
                        continue

                rel = f"{subdir}/{p.name}".replace("\\", "/").lstrip("/")
                mime, _ = mimetypes.guess_type(p.name)
                out.append(
                    {
                        "name": p.name,
                        "relative_path": rel,
                        "size_bytes": p.stat().st_size,
                        "mime": mime or "application/octet-stream",
                    }
                )
        return out

    # Nested paths under a known session root (e.g. workspace/screenshots).
    d = _resolve_listed_subdir(session_id, sub)
    if not d.is_dir():
        return []
    out = []
    for p in sorted(d.iterdir()):
        if not p.is_file() or p.name.startswith("."):
            continue
        rel = str(p.relative_to(root)).replace("\\", "/")
        mime, _ = mimetypes.guess_type(p.name)
        out.append(
            {
                "name": p.name,
                "relative_path": rel,
                "size_bytes": p.stat().st_size,
                "mime": mime or "application/octet-stream",
            }
        )
    return out


def _list_tool_results_files(session_id: str) -> List[Dict[str, Any]]:
    """List offloaded tool result files under derived/tool_results/ (excludes _ledger.jsonl)."""
    try:
        d = safe_resolve(session_id, "derived/tool_results")
    except (ValueError, FileNotFoundError):
        return []
    if not d.is_dir():
        return []
    out: List[Dict[str, Any]] = []
    for p in sorted(d.iterdir()):
        if not p.is_file() or p.name.startswith("_"):
            continue
        rel = f"derived/tool_results/{p.name}".replace("\\", "/")
        mime, _ = mimetypes.guess_type(p.name)
        out.append(
            {
                "name": p.name,
                "relative_path": rel,
                "size_bytes": p.stat().st_size,
                "mime": mime or "text/plain",
            }
        )
    return out


# Extensions of internal/runtime files never shown to the user as deliverables.
# Mirrors ``EXCLUDED_EXTENSIONS`` in ``chat-ui/lib/session-file-paths.ts``:
# keep the two lists in sync.
_NON_USER_FACING_EXTENSIONS = frozenset(
    {
        "json",
        "jsonl",
        "py",
        "pyc",
        "pyo",
        "pyd",
        "js",
        "mjs",
        "cjs",
        "ts",
        "tsx",
        "jsx",
        "sh",
        "bash",
        "bat",
        "cmd",
        "ps1",
        "tmp",
        "temp",
        "log",
        "lock",
        "pid",
        "swp",
    }
)
_PII_REVIEW_RE = re.compile(r"^pii_review\b", re.IGNORECASE)


def is_user_facing_generated_file(relative_path: Optional[str]) -> bool:
    """True when a session file is a deliverable worth showing to the user.

    Python port of ``isUserFacingGeneratedFile`` (chat-ui): excludes offloaded
    tool results, dotfiles, PII review payloads, files without extension and
    scripts/runtime files. Used by channels (e.g. WhatsApp) that push the
    files generated during a turn back to the user.
    """
    rel = (relative_path or "").replace("\\", "/").strip()
    if not rel or rel.startswith("derived/tool_results/"):
        return False
    name = rel.rsplit("/", 1)[-1]
    if not name or name.startswith(".") or _PII_REVIEW_RE.match(name):
        return False
    if "." not in name:
        return False
    return name.rsplit(".", 1)[-1].lower() not in _NON_USER_FACING_EXTENSIONS


def save_upload(
    session_id: str,
    filename: str,
    data: bytes,
    *,
    max_bytes: Optional[int] = None,
) -> Dict[str, Any]:
    """Salva un file in uploads/ con nome univoco."""
    limit = (
        max_bytes
        if max_bytes is not None
        else int(os.getenv("AION_UPLOAD_MAX_BYTES", str(50 * 1024 * 1024)))
    )
    if len(data) > limit:
        raise ValueError(f"file troppo grande (max {limit} bytes)")
    ensure_session_dirs(session_id)
    base_name = os.path.basename(filename) or "upload"
    safe_name = "".join(c for c in base_name if c.isalnum() or c in "._-")
    if not safe_name or safe_name.startswith("."):
        safe_name = "file_" + uuid.uuid4().hex[:8]
    unique = f"{uuid.uuid4().hex[:10]}_{safe_name}"
    rel = f"uploads/{unique}"
    path = safe_resolve(session_id, rel, must_exist=False)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    # Also keep a stable alias with original file name so agents can use it directly.
    # If uploaded multiple times with same original name, alias points to latest content.
    alias_rel = f"uploads/{safe_name}"
    alias_path = safe_resolve(session_id, alias_rel, must_exist=False)
    if alias_path != path:
        alias_path.write_bytes(data)

    logger.info(
        "File caricato con successo: %s (path: %s, session_id: %s, size: %d bytes)",
        base_name,
        str(path.absolute()),
        session_id,
        len(data),
    )

    mime, _ = mimetypes.guess_type(safe_name)
    return {
        "relative_path": rel,
        "original_relative_path": alias_rel,
        "name": unique,
        "original_name": base_name,
        "size_bytes": len(data),
        "mime": mime or "application/octet-stream",
    }


def sync_parent_uploads_to_child(
    parent_session_id: str,
    child_session_id: str,
) -> Dict[str, Any]:
    """
    Copia i file da ``uploads/`` del parent alla sessione child (MVP isolamento STM + file visibili).
    Limiti: ``AION_SUBAGENT_UPLOAD_SYNC_MAX_TOTAL_MB`` (default 50), ``AION_SUBAGENT_UPLOAD_SYNC_MAX_FILE_MB`` (default 25).
    """
    copied: List[str] = []
    skipped: List[str] = []
    errors: List[str] = []
    parent_sid = (parent_session_id or "").strip()
    child_sid = (child_session_id or "").strip()
    if not _SESSION_ID_RE.match(parent_sid) or not _SESSION_ID_RE.match(child_sid):
        return {
            "ok": False,
            "copied": copied,
            "skipped": skipped,
            "errors": ["invalid session_id"],
            "bytes": 0,
        }
    if parent_sid == child_sid:
        return {
            "ok": True,
            "copied": [],
            "skipped": ["same_session"],
            "bytes": 0,
            "errors": [],
        }

    max_total = (
        int(os.getenv("AION_SUBAGENT_UPLOAD_SYNC_MAX_TOTAL_MB", "50")) * 1024 * 1024
    )
    max_file = (
        int(os.getenv("AION_SUBAGENT_UPLOAD_SYNC_MAX_FILE_MB", "25")) * 1024 * 1024
    )

    try:
        parent_root = ensure_session_dirs(parent_sid)
        child_root = ensure_session_dirs(child_sid)
    except ValueError as e:
        return {
            "ok": False,
            "copied": [],
            "skipped": [],
            "errors": [str(e)],
            "bytes": 0,
        }

    src_dir = parent_root / "uploads"
    dst_dir = child_root / "uploads"
    dst_dir.mkdir(parents=True, exist_ok=True)
    if not src_dir.is_dir():
        return {"ok": True, "copied": [], "skipped": [], "bytes": 0, "errors": []}

    total = 0
    for p in sorted(src_dir.iterdir()):
        if not p.is_file():
            skipped.append(p.name + " (not a file)")
            continue
        try:
            sz = p.stat().st_size
            if sz > max_file:
                skipped.append(f"{p.name} (file > max_file)")
                continue
            if total + sz > max_total:
                skipped.append(f"{p.name} (budget totale)")
                break
            target = dst_dir / p.name
            shutil.copy2(p, target)
            copied.append(f"uploads/{p.name}")
            total += sz
        except OSError as e:
            errors.append(f"{p.name}: {e}")
            logger.warning("upload sync copy failed %s → child: %s", p, e)

    if errors and not copied:
        ok = False
    else:
        ok = not errors or bool(copied)

    return {
        "ok": ok,
        "copied": copied,
        "skipped": skipped,
        "errors": errors,
        "bytes": total,
    }


def sync_child_outputs_to_parent(
    child_session_id: str,
    parent_session_id: str,
) -> Dict[str, Any]:
    """Copy the deliverables a sub-agent wrote back into the parent session.

    A sub-agent runs in its own session folder, so files it generates under
    ``workspace/`` (reports, CSVs, charts, …) would be invisible to the parent
    agent. This copies every user-facing file (see
    ``is_user_facing_generated_file``: scripts, dotfiles and offloaded tool
    results are skipped) to ``workspace/subagents/<child_session_id>/`` of the
    parent, keeping the relative layout, so the parent can read, transform or
    hand them to the user.

    Called by ``src.runtime.subagent_orchestrator`` once the child turn ends.
    Reuses the upload-sync size limits (``AION_SUBAGENT_UPLOAD_SYNC_MAX_*``).
    Returns ``{"copied": [parent-relative paths], "skipped": [...], "errors": [...]}``.
    """
    copied: List[str] = []
    skipped: List[str] = []
    errors: List[str] = []
    child_sid = (child_session_id or "").strip()
    parent_sid = (parent_session_id or "").strip()
    if (
        not _SESSION_ID_RE.match(child_sid)
        or not _SESSION_ID_RE.match(parent_sid)
        or child_sid == parent_sid
    ):
        return {"copied": copied, "skipped": skipped, "errors": ["invalid session_id"]}

    max_total = (
        int(os.getenv("AION_SUBAGENT_UPLOAD_SYNC_MAX_TOTAL_MB", "50")) * 1024 * 1024
    )
    max_file = (
        int(os.getenv("AION_SUBAGENT_UPLOAD_SYNC_MAX_FILE_MB", "25")) * 1024 * 1024
    )
    src_dir = Path(session_fs(child_sid, "workspace"))
    if not src_dir.is_dir():
        return {"copied": copied, "skipped": skipped, "errors": errors}
    dst_root = Path(session_fs(parent_sid, f"workspace/subagents/{child_sid}"))

    total = 0
    for p in sorted(src_dir.rglob("*")):
        if not p.is_file() or p.is_symlink():
            continue
        rel = p.relative_to(src_dir).as_posix()
        if not is_user_facing_generated_file(f"workspace/{rel}"):
            continue
        try:
            sz = p.stat().st_size
            if sz > max_file:
                skipped.append(f"{rel} (file > max_file)")
                continue
            if total + sz > max_total:
                skipped.append(f"{rel} (total budget)")
                break
            target = dst_root / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(p, target)
            copied.append(f"workspace/subagents/{child_sid}/{rel}")
            total += sz
        except OSError as e:
            errors.append(f"{rel}: {e}")
            logger.warning("subagent output sync failed %s → parent: %s", p, e)
    return {"copied": copied, "skipped": skipped, "errors": errors}
