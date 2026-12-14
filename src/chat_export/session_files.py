"""Files found on disk in a chat's session folder, for the export file list.

The chat history only records the files the agent *announced* (timeline
artifacts) and the user's uploads. Scripts and files written by sandbox tools
(``sandbox_write_workspace_file``, a Python script saving a chart, …) live in
the session folder without any history entry, yet chat-ui shows them in the
files panel (``uploads/``, ``workspace/`` and the session root). This module
lists the same folders so the closing "files" section of the export is
complete. Used by ``GET /chat-ui/conversations/{id}/export.pdf``.
"""

from __future__ import annotations

import mimetypes
import os
from dataclasses import dataclass
from pathlib import Path
from typing import List

# Folders the chat-ui files panel shows; ``derived/`` (document extraction,
# offloaded tool results) and other internal folders stay out of the export.
_LISTED_ROOTS = ("uploads", "workspace")

# Never descend into tooling / cache folders created by scripts in the sandbox.
_SKIPPED_DIRS = frozenset(
    {".versions", "__pycache__", "node_modules", ".venv", "venv", ".cache", ".git"}
)

# A runaway script can create thousands of files: the export lists a sane head.
MAX_SESSION_FILES = 500


@dataclass(frozen=True)
class SessionFile:
    """A file on disk: ``path`` session-relative (``workspace/plot.py``)."""

    path: str
    local_path: str
    size_bytes: int
    mime: str


def _is_upload_alias(name: str, siblings: set[str]) -> bool:
    """True for the short name of an upload stored twice.

    Mirrors ``session_workspace.list_dir``: an upload may exist both as
    ``<name>`` and as ``<10-char id>_<name>``; the files panel shows one entry.
    """
    return any(
        other != name and other.endswith("_" + name) and len(other) == len(name) + 11
        for other in siblings
    )


def _row(root: Path, p: Path) -> SessionFile:
    mime, _ = mimetypes.guess_type(p.name)
    return SessionFile(
        path=p.relative_to(root).as_posix(),
        local_path=str(p),
        size_bytes=p.stat().st_size,
        mime=mime or "application/octet-stream",
    )


def list_session_files(session_root: Path) -> List[SessionFile]:
    """Files of ``uploads/`` and ``workspace/`` (recursive) plus the files at
    the session root, sorted by path; hidden files and tooling folders are
    skipped, at most ``MAX_SESSION_FILES`` entries. Missing folder → ``[]``.
    """
    root = Path(session_root)
    if not root.is_dir():
        return []
    out: List[SessionFile] = []

    # Files directly at the session root (the panel's "" listing).
    for p in sorted(root.iterdir()):
        if p.is_file() and not p.name.startswith("."):
            out.append(_row(root, p))

    for top in _LISTED_ROOTS:
        base = root / top
        if not base.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(base):
            # Prune in place: os.walk then never enters the skipped folders.
            dirnames[:] = sorted(
                d for d in dirnames if d not in _SKIPPED_DIRS and not d.startswith(".")
            )
            names = set(filenames)
            for name in sorted(filenames):
                if name.startswith("."):
                    continue
                if top == "uploads" and _is_upload_alias(name, names):
                    continue
                out.append(_row(root, Path(dirpath) / name))
                if len(out) >= MAX_SESSION_FILES:
                    return sorted(out, key=lambda r: r.path)
    return sorted(out, key=lambda r: r.path)
