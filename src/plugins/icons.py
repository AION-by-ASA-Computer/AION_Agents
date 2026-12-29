"""Icons of plugins, found on the network and cached as ``data:`` URLs.

Catalogs have no icon field, so the icon is guessed from what an entry says:
the GitHub avatar of the owner of its source (when that is the author), then
the icon of its homepage; an installed plugin without either uses the site of
its remote server. The browser never contacts those sites. Misses are cached
too (a week), so browsing costs the network once.

Only ``https`` on public domain names, few redirects, small PNG/JPEG/GIF/WebP/
ICO files (no SVG: it can carry scripts).
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import ipaddress
import re
import time
from typing import Any, Dict, List, Optional
from urllib.parse import urljoin, urlsplit

import httpx

from . import paths

MAX_ICON_BYTES = 256 * 1024
MAX_PER_CALL = 400
_PARALLEL = 8
_MISS_TTL = 7 * 24 * 3600
_MAX_REDIRECTS = 3


def _host(url: Optional[str]) -> Optional[str]:
    """Public domain name of an https URL, ``None`` for anything else."""
    parts = urlsplit(url or "")
    host = (parts.hostname or "").lower()
    if parts.scheme != "https" or "." not in host:
        return None
    if host.endswith((".localhost", ".local", ".internal")):
        return None
    try:
        ipaddress.ip_address(host)
        return None
    except ValueError:
        return host


def _avatar(owner: str) -> str:
    # Redirects to the right picture; avatars.githubusercontent.com/<name> does not.
    return f"https://github.com/{owner}.png?size=96"


def _site(host: str) -> List[str]:
    return [f"https://{host}/apple-touch-icon.png", f"https://{host}/favicon.ico"]


def _homepage(url: Optional[str]) -> List[str]:
    host = _host(url)
    if not host or re.search(r"(^|\.)github\.(com|io)$", host):
        return []
    return _site(host)


def entry_candidates(catalog: Dict[str, Any], entry: Dict[str, Any]) -> List[str]:
    """Addresses to try for a catalog entry, best first."""
    out: List[str] = []
    source = entry["source"]
    if source["kind"] == "github":
        owner = source["repo"].split("/")[0]
        # A plugin kept in the marketplace's repository is not by its owner
        # unless the entry says so.
        own = bool(entry.get("author")) and entry["author"] == catalog.get("owner")
        if own or owner.lower() != catalog["repo"].split("/")[0].lower():
            out.append(_avatar(owner))
    return out + _homepage(entry.get("homepage"))


def installed_candidates(
    repo: Optional[str], homepage: Optional[str], server_urls: List[str]
) -> List[str]:
    """Addresses to try for a plugin that did not come from a catalog."""
    if repo:
        return [_avatar(repo.split("/")[0])]
    out = _homepage(homepage)
    host = next((h for u in server_urls if (h := _host(u))), None)
    if host:
        out += _site(host)
        parent = host.split(".", 1)[1]
        if "." in parent:  # mcp.example.com -> example.com
            out += _site(parent)
    return out


def _mime(data: bytes) -> Optional[str]:
    """Type from the first bytes: an HTML error page with status 200 is common."""
    if data.startswith(b"\x89PNG"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"GIF8"):
        return "image/gif"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "image/webp"
    if data.startswith(b"\x00\x00\x01\x00"):
        return "image/x-icon"
    return None


async def _download(http: httpx.AsyncClient, url: str) -> Optional[bytes]:
    """Small file at ``url``; every redirect hop is checked like the first."""
    for _ in range(_MAX_REDIRECTS + 1):
        if not _host(url):
            return None
        async with http.stream("GET", url) as res:
            if res.is_redirect:
                url = urljoin(url, res.headers.get("location", ""))
                continue
            if res.status_code != 200:
                return None
            out = bytearray()
            async for chunk in res.aiter_bytes():
                out += chunk
                if len(out) > MAX_ICON_BYTES:
                    return None
            return bytes(out)
    return None


async def _find(http: httpx.AsyncClient, urls: List[str]) -> Optional[str]:
    """First candidate that is a real image, from the cache or the network."""
    key = hashlib.sha256("\n".join(urls).encode()).hexdigest()[:32]
    folder = paths.plugins_root() / "icons"
    hit, miss = folder / f"{key}.txt", folder / f"{key}.none"
    try:
        return hit.read_text(encoding="ascii")
    except OSError:
        pass
    if miss.is_file() and time.time() - miss.stat().st_mtime < _MISS_TTL:
        return None
    found = None
    for url in urls:
        try:
            data = await _download(http, url)
        except (httpx.HTTPError, httpx.InvalidURL):
            continue
        mime = _mime(data or b"")
        if data and mime:
            found = f"data:{mime};base64,{base64.b64encode(data).decode()}"
            break
    folder.mkdir(parents=True, exist_ok=True)
    if found:
        hit.write_text(found, encoding="ascii")
    else:
        miss.write_bytes(b"")
    return found


async def resolve(jobs: Dict[str, List[str]]) -> Dict[str, str]:
    """``{name: data URL}`` of the names whose icon was found."""
    limit = asyncio.Semaphore(_PARALLEL)
    timeout = httpx.Timeout(10.0, connect=5.0)
    async with httpx.AsyncClient(
        timeout=timeout, headers={"User-Agent": "AION-Agents"}
    ) as http:

        async def _one(name: str, urls: List[str]):
            async with limit:
                return name, await _find(http, urls)

        todo = [(n, u) for n, u in jobs.items() if u][:MAX_PER_CALL]
        found = await asyncio.gather(*(_one(n, u) for n, u in todo))
    return {name: icon for name, icon in found if icon}
