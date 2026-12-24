"""Release notes for the in-app modals.

Two read-only endpoints over the files of ``releases/`` (the same source as the
public changelog, see ``releases/README.md``):

- ``GET /release-notes/current``: notes of the installed version, read from the
  image. chat-ui and admin-ui show them once after an update.
- ``GET /admin/release-notes/available``: notes of the versions an update would
  install, fetched from the release tag on GitHub (they are not in the image
  yet). admin-ui shows them to super-admins with the "Update now" button.

Missing notes are never an error: the modal is skipped or shown without text.
"""

from __future__ import annotations

import logging
import os
import re
import time
from pathlib import Path
from typing import List, Optional

import httpx
from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel

from src.api.auth_login import ChatAuthIdentity, require_admin_role, require_chat_auth
from src.api.version_check import _read_current_version

logger = logging.getLogger("aion.api.release_notes")
router = APIRouter(tags=["release_notes"])

_RELEASES_DIR = Path(__file__).resolve().parents[2] / "releases"
# Versions end up in a file path and a URL: only plain X.Y.Z is accepted.
_SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+$")
_RAW_URL = "https://raw.githubusercontent.com/AION-by-ASA-Computer/AION_Agents/{ref}/releases/{name}"
_CHANGELOG_URL = "https://docs.aion-asa.com/changelog/{lang_path}agents/#v{version}"
# An install many releases behind gets the newest ones; the rest is on the changelog.
_MAX_AVAILABLE = 5
_CACHE_TTL_SEC = 300
_remote_cache: dict[str, tuple[float, Optional[str]]] = {}

_HIGHLIGHTS = ("novità", "highlights")
_UPGRADING = ("aggiornamento", "upgrading")


class ReleaseNotes(BaseModel):
    version: str
    title: str = ""
    intro: str = ""
    highlights: str = ""
    upgrade: str = ""
    url: str


class CurrentNotesResponse(BaseModel):
    version: str
    # None when this build ships no notes for its version (e.g. a dev checkout).
    notes: Optional[ReleaseNotes] = None
    # False when an admin turned the chat's "What's new" modal off.
    show_in_chat: bool = True


class AvailableNotesResponse(BaseModel):
    releases: List[ReleaseNotes]


def parse_notes(text: str, version: str, lang: str) -> ReleaseNotes:
    """Split a ``releases/X.Y.Z[.en].md`` file into the parts the modals show."""
    body = re.sub(r"\A---\r?\n.*?\r?\n---\r?\n", "", text, flags=re.DOTALL)
    title = ""
    heading = re.search(r"^# (.+)$", body, flags=re.MULTILINE)
    if heading:
        # "AION Agents 2.0.0 · Title" -> "Title"; a heading without "·" has no title.
        title = heading.group(1).partition("·")[2].strip()
        body = body[heading.end() :]
    parts = re.split(r"^## (.+)$", body, flags=re.MULTILINE)
    sections = {
        name.strip().lower(): value.strip()
        for name, value in zip(parts[1::2], parts[2::2])
    }

    def pick(names: tuple[str, ...]) -> str:
        return next((sections[n] for n in names if n in sections), "")

    return ReleaseNotes(
        version=version,
        title=title,
        intro=parts[0].strip(),
        highlights=pick(_HIGHLIGHTS),
        upgrade=pick(_UPGRADING),
        url=_CHANGELOG_URL.format(
            lang_path="en/" if lang == "en" else "", version=version
        ),
    )


def _file_names(version: str, lang: str) -> list[str]:
    """Preferred file first; Italian is the fallback when a translation is missing."""
    italian = f"{version}.md"
    return [f"{version}.en.md", italian] if lang == "en" else [italian]


def local_notes(version: str, lang: str) -> Optional[ReleaseNotes]:
    if not _SEMVER_RE.match(version):
        return None
    for name in _file_names(version, lang):
        path = _RELEASES_DIR / name
        if path.is_file():
            return parse_notes(path.read_text(encoding="utf-8"), version, lang)
    return None


async def _fetch_remote(ref: str, name: str) -> Optional[str]:
    """Raw release file at a git ref; None when offline or absent."""
    url = _RAW_URL.format(ref=ref, name=name)
    cached = _remote_cache.get(url)
    if cached and time.monotonic() - cached[0] < _CACHE_TTL_SEC:
        return cached[1]
    text: Optional[str] = None
    try:
        async with httpx.AsyncClient(timeout=5.0, follow_redirects=True) as client:
            resp = await client.get(url)
            if resp.status_code == 200:
                text = resp.text
    except httpx.HTTPError as exc:
        logger.debug("release_notes: cannot fetch %s: %s", url, type(exc).__name__)
    _remote_cache[url] = (time.monotonic(), text)
    return text


async def remote_notes(version: str, lang: str) -> ReleaseNotes:
    """Notes of a not-yet-installed version; only the link when they can't be read."""
    # Releases up to 2.0.0 were tagged before the notes existed: they are on main only.
    for ref in (f"v{version}", "main"):
        for name in _file_names(version, lang):
            text = await _fetch_remote(ref, name)
            if text:
                return parse_notes(text, version, lang)
    return parse_notes("", version, lang)


@router.get("/release-notes/current", response_model=CurrentNotesResponse)
async def current_release_notes(
    lang: str = Query("it", pattern="^(it|en)$"),
    _auth: ChatAuthIdentity = Depends(require_chat_auth),
) -> CurrentNotesResponse:
    version = _read_current_version()
    # Admin -> Settings -> Chat; read per request so a save applies without restart.
    show_in_chat = (os.environ.get("AION_CHAT_WHATS_NEW") or "1").strip() != "0"
    return CurrentNotesResponse(
        version=version, notes=local_notes(version, lang), show_in_chat=show_in_chat
    )


@router.get("/admin/release-notes/available", response_model=AvailableNotesResponse)
async def available_release_notes(
    lang: str = Query("it", pattern="^(it|en)$"),
    _auth: ChatAuthIdentity = Depends(require_admin_role),
) -> AvailableNotesResponse:
    """Newest first. Same source of truth as the update banner."""
    # Local import: admin_update reaches the sidecar and is only needed here.
    from src.api.admin_update import fetch_update_plan
    from src.api.version_check import version_check

    check = await version_check()
    if not check.update_available:
        return AvailableNotesResponse(releases=[])
    plan = await fetch_update_plan()
    hops = [str(h.get("version", "")) for h in (plan or {}).get("hops", [])]
    versions = [v for v in (hops or [check.latest]) if _SEMVER_RE.match(v)]
    newest = list(reversed(versions))[:_MAX_AVAILABLE]
    return AvailableNotesResponse(
        releases=[await remote_notes(v, lang) for v in newest]
    )
