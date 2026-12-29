"""Plugin files from public GitHub repositories.

Everything is downloaded at an exact commit, so what the admin reads in the
preview is what gets installed. Only ``github.com`` is contacted (API for the
commit of a branch, raw file for a catalog, ``codeload`` for an archive); no
token is ever sent. Used by ``marketplace`` and ``staging``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional, Tuple

import httpx

from .errors import PluginError

API = "https://api.github.com"
RAW = "https://raw.githubusercontent.com"
CODELOAD = "https://codeload.github.com"

MAX_ARCHIVE_BYTES = 200 * 1024 * 1024
_OWNER_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?$")
_REPO_RE = re.compile(r"^[A-Za-z0-9._-]{1,100}$")
_REF_RE = re.compile(r"^[A-Za-z0-9._/-]{1,200}$")
_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
# A branch name may contain "/": how many segments of a pasted link to try.
_MAX_REF_SEGMENTS = 4


@dataclass(frozen=True)
class GithubSource:
    """A folder of a repository at one commit."""

    repo: str
    commit: str
    path: str = ""


def client() -> httpx.AsyncClient:
    """HTTP client: honours the proxy/CA environment of the installation."""
    return httpx.AsyncClient(
        headers={"User-Agent": "AION-Agents"},
        timeout=httpx.Timeout(60.0, connect=20.0),
        follow_redirects=True,
    )


def _invalid(message: str) -> PluginError:
    return PluginError("source_invalid", message)


def is_sha(value: str) -> bool:
    return bool(_SHA_RE.fullmatch(value or ""))


def is_ref(value: str) -> bool:
    """Branch or tag name safe to put in a URL."""
    return (
        bool(_REF_RE.fullmatch(value or ""))
        and ".." not in value
        and not value.startswith("/")
        and not value.endswith("/")
    )


def parse_repo(text: str) -> str:
    """``owner/name`` from ``owner/name`` or a github.com URL."""
    t = (text or "").strip().split("?")[0].split("#")[0].rstrip("/")
    t = re.sub(r"^https?://(www\.)?github\.com/", "", t)
    if "://" in t:
        raise _invalid(f"{text!r} is not a GitHub repository")
    parts = t.split("/")
    if len(parts) != 2:
        raise _invalid(f"{text!r} is not owner/repository")
    owner, name = parts[0], parts[1].removesuffix(".git")
    if (
        not _OWNER_RE.fullmatch(owner)
        or not _REPO_RE.fullmatch(name)
        or name in (".", "..")
    ):
        raise _invalid(f"{text!r} is not a GitHub repository")
    return f"{owner}/{name}"


def clean_subdir(raw: str) -> str:
    """``./plugins/x/`` -> ``plugins/x``; refuses anything leaving the repository."""
    s = (raw or "").strip().removeprefix("./").rstrip("/")
    if s in ("", "."):
        return ""
    bad = len(s) > 512 or any(
        seg in ("", ".", "..") or re.search(r"[\\:\x00-\x1f]", seg)
        for seg in s.split("/")
    )
    if bad:
        raise _invalid(f"unsafe plugin folder {raw!r}")
    return s


async def resolve_ref(
    http: httpx.AsyncClient, repo: str, ref: Optional[str] = None
) -> str:
    """Commit of a branch or tag (``None`` = default branch)."""
    ref = ref or "HEAD"
    if not is_ref(ref):
        raise _invalid(f"invalid branch or tag {ref!r}")
    try:
        res = await http.get(
            f"{API}/repos/{repo}/commits/{ref}",
            headers={"Accept": "application/vnd.github.sha"},
        )
    except httpx.HTTPError as exc:
        raise PluginError("download_failed", f"GitHub not reachable: {exc}") from exc
    if res.status_code in (404, 422):
        raise _invalid(f"{repo} has no branch or tag {ref!r}")
    if res.status_code in (403, 429):
        raise PluginError("download_rate_limited", "GitHub's hourly limit was reached")
    sha = res.text.strip().lower()
    if res.status_code != 200 or not is_sha(sha):
        raise PluginError("download_failed", f"GitHub answered HTTP {res.status_code}")
    return sha


async def fetch_small(
    http: httpx.AsyncClient, url: str, max_bytes: int
) -> Optional[bytes]:
    """A small file in memory; ``None`` when it does not exist (404)."""
    try:
        async with http.stream("GET", url) as res:
            if res.status_code == 404:
                return None
            if res.status_code != 200:
                raise PluginError(
                    "download_failed", f"HTTP {res.status_code} for {url}"
                )
            out = bytearray()
            # The received bytes count, not the announced length.
            async for chunk in res.aiter_bytes():
                out += chunk
                if len(out) > max_bytes:
                    raise PluginError("download_too_large", f"{url} is too big")
            return bytes(out)
    except httpx.HTTPError as exc:
        raise PluginError("download_failed", f"{url}: {exc}") from exc


async def download_archive(
    http: httpx.AsyncClient, source: GithubSource, dest: Path
) -> None:
    """Stream the zip of ``source.commit`` into ``dest``."""
    url = f"{CODELOAD}/{source.repo}/zip/{source.commit}"
    received = 0
    try:
        async with http.stream("GET", url) as res:
            if res.status_code != 200:
                raise PluginError(
                    "download_failed", f"GitHub answered HTTP {res.status_code}"
                )
            with open(dest, "wb") as f:
                async for chunk in res.aiter_bytes():
                    received += len(chunk)
                    if received > MAX_ARCHIVE_BYTES:
                        raise PluginError(
                            "download_too_large", "the repository is too big"
                        )
                    f.write(chunk)
    except httpx.HTTPError as exc:
        raise PluginError("download_failed", f"download interrupted: {exc}") from exc


def _parse_link(text: str) -> Tuple[str, List[str]]:
    """``(owner/repo, segments after /tree/)`` of a pasted link."""
    t = (text or "").strip().split("?")[0].split("#")[0].rstrip("/")
    t = re.sub(r"^https?://(www\.)?github\.com/", "", t)
    parts = t.split("/")
    repo = parse_repo("/".join(parts[:2]))
    if len(parts) > 2 and parts[2] != "tree":
        raise _invalid(f"{text!r} is not a repository or folder link")
    return repo, parts[3:]


async def resolve_link(http: httpx.AsyncClient, text: str) -> GithubSource:
    """Exact source of a pasted repository or ``/tree/<ref>/<folder>`` link."""
    repo, tree = _parse_link(text)
    if not tree:
        return GithubSource(repo, await resolve_ref(http, repo))
    for n in range(1, min(len(tree), _MAX_REF_SEGMENTS) + 1):
        try:
            commit = await resolve_ref(http, repo, "/".join(tree[:n]))
        except PluginError as exc:
            if exc.code == "source_invalid":
                continue
            raise
        return GithubSource(repo, commit, clean_subdir("/".join(tree[n:])))
    raise _invalid(f"no branch or tag found in {text!r}")
