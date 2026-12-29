"""Marketplaces: catalogs of plugins (``.claude-plugin/marketplace.json``).

Two are always followed, the same as AION Desktop: AION's own repository
(shown as "Verified by AION") and Claude's public marketplace. The admin can
add other public GitHub repositories. A catalog is read at a commit and cached
on disk; the page shows the cache and refreshes on request, and a source that
cannot be reached keeps its previous catalog.
"""

from __future__ import annotations

import json
import logging
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import httpx

from . import github, licences, paths
from .errors import PluginError
from .manifest import author_name, https_url

logger = logging.getLogger("aion.plugins.marketplace")

OFFICIAL_ID = "claude-plugins-official"
AION_ID = "aion-plugins"
# Ids reserved to these repositories: "verified" depends on the id, so no other
# repository may ever use it.
BUILTINS = {
    AION_ID: "AION-by-ASA-Computer/AION_Plugins",
    OFFICIAL_ID: "anthropics/claude-plugins-official",
}

MAX_CATALOG_BYTES = 5 * 1024 * 1024
MAX_ENTRIES = 5000
MAX_DESCRIPTION = 1000
MAX_SHORT = 120

# AION's plugins that drive a program or a folder of the user's own computer:
# they work in AION Desktop, never from a server.
DESKTOP_ONLY = frozenset(
    {
        "autocad",
        "autodesk-fusion",
        "blender",
        "file-server",
        "freecad",
        "google-workspace",
        "power-bi",
        "premiere-pro",
        "solidworks",
    }
)


def _short(value: Any, limit: int = MAX_SHORT) -> Optional[str]:
    s = value.strip()[:limit] if isinstance(value, str) else ""
    return s or None


def sources() -> List[Dict[str, str]]:
    """Followed marketplaces ``[{id, repo}]``, built-in ones first.

    The built-in ones come from the code, never from the file; invalid entries
    of the file are skipped.
    """
    out = [{"id": i, "repo": r} for i, r in BUILTINS.items()]
    try:
        data = json.loads(
            (paths.plugins_root() / "marketplaces.json").read_text(encoding="utf-8")
        )
    except (OSError, ValueError):
        return out
    for m in data if isinstance(data, list) else []:
        try:
            mid, repo = str(m["id"]), github.parse_repo(str(m["repo"]))
        except (KeyError, TypeError, PluginError):
            continue
        taken = {s["id"] for s in out} | {s["repo"].lower() for s in out}
        if paths.is_valid_id(mid) and mid not in taken and repo.lower() not in taken:
            out.append({"id": mid, "repo": repo})
    return out


def _save_sources(items: List[Dict[str, str]]) -> None:
    paths.write_json(
        paths.plugins_root() / "marketplaces.json",
        [s for s in items if s["id"] not in BUILTINS],
    )


def _cache_file(market_id: str) -> Path:
    return paths.child(paths.plugins_root() / "markets", f"{market_id}.json")


def cached(market_id: str) -> Optional[Dict[str, Any]]:
    """Cached catalog of a marketplace, licences filtered (the cache may come
    from a version with a shorter list)."""
    if not paths.is_valid_id(market_id):
        return None
    try:
        data = json.loads(_cache_file(market_id).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return _offered(data) if isinstance(data, dict) else None


def _offered(catalog: Dict[str, Any]) -> Dict[str, Any]:
    """Catalog without the entries whose licence rules out AION, and with the
    entries that need the user's computer marked."""
    if catalog["id"] == OFFICIAL_ID:
        renames = catalog.get("renames") or {}
        catalog["plugins"] = [
            p
            for p in catalog["plugins"]
            if not licences.is_excluded(p["name"], renames)
        ]
    elif catalog["id"] == AION_ID:
        for p in catalog["plugins"]:
            if p["name"] in DESKTOP_ONLY:
                p["source"] = {"kind": "unsupported", "reason": "desktop"}
    return catalog


def _unsupported(reason: str) -> Dict[str, Any]:
    return {"kind": "unsupported", "reason": reason}


def _resolve_source(
    source: Any, repo: str, commit: str, plugin_root: str
) -> Dict[str, Any]:
    """Where the files of an entry are, or why AION cannot fetch them.

    Reasons: ``command`` (runs a program), ``npm``/``pip``, ``host`` (not
    GitHub), ``invalid``.
    """
    if isinstance(source, str):
        if "://" in source:
            return _unsupported("host")
        rel = source
        if not rel.startswith("./") and plugin_root:
            rel = f"{plugin_root.rstrip('/')}/{rel}"
        try:
            path = github.clean_subdir(rel)
        except PluginError:
            return _unsupported("invalid")
        return {"kind": "github", "repo": repo, "commit": commit, "path": path}
    if not isinstance(source, dict):
        return _unsupported("invalid")
    kind = source.get("source")
    if kind in ("npm", "pip", "command"):
        return _unsupported(kind)
    if kind not in ("url", "git-subdir", "github"):
        return _unsupported("invalid")
    raw = str(source.get("repo" if kind == "github" else "url") or "")
    try:
        target = github.parse_repo(raw)
    except PluginError:
        return _unsupported("host" if "://" in raw else "invalid")
    sha, ref = source.get("sha"), source.get("ref")
    sha = sha.lower() if isinstance(sha, str) else None
    if (sha and not github.is_sha(sha)) or (ref and not github.is_ref(str(ref))):
        return _unsupported("invalid")
    try:
        path = github.clean_subdir(
            str(source.get("path") or "") if kind == "git-subdir" else ""
        )
    except PluginError:
        return _unsupported("invalid")
    return {"kind": "github", "repo": target, "commit": sha, "ref": ref, "path": path}


def _parse_entry(
    p: Any, repo: str, commit: str, plugin_root: str
) -> Optional[Dict[str, Any]]:
    """One catalog entry, ``None`` when it has no usable name."""
    if not isinstance(p, dict):
        return None
    name = p.get("name")
    if not isinstance(name, str) or not 0 < len(name.strip()) <= MAX_SHORT:
        return None
    name = name.strip()
    tags = p.get("tags") or p.get("keywords")
    # ``aion``: extra block of our own catalog (translated text, who runs the
    # service, how to sign in, official documentation).
    aion = p.get("aion") if isinstance(p.get("aion"), dict) else {}
    texts = aion.get("description") if isinstance(aion.get("description"), dict) else {}
    return {
        "name": name,
        "display_name": _short(p.get("displayName")),
        "description": _short(p.get("description"), MAX_DESCRIPTION) or "",
        "description_i18n": {
            str(k)[:8]: str(v)[:MAX_DESCRIPTION] for k, v in list(texts.items())[:20]
        },
        "category": _short(p.get("category")),
        "author": author_name(p.get("author")),
        "homepage": https_url(p.get("homepage")),
        "version": _short(p.get("version")),
        "tags": [str(t)[:40] for t in tags[:10]] if isinstance(tags, list) else [],
        "service_by": _short(aion.get("serviceBy")),
        "auth": _short(aion.get("auth")),
        "docs": https_url(aion.get("docs")),
        "source": _resolve_source(p.get("source"), repo, commit, plugin_root)
        if paths.is_valid_id(name)
        else _unsupported("name"),
    }


def parse_catalog(market_id: str, repo: str, commit: str, text: str) -> Dict[str, Any]:
    """Catalog read at ``commit`` of ``repo``, reduced to what AION uses."""
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise PluginError(
            "marketplace_invalid", f"marketplace.json is not valid JSON: {exc}"
        ) from exc
    if not isinstance(data, dict) or not isinstance(data.get("plugins"), list):
        raise PluginError("marketplace_invalid", "marketplace.json has no plugin list")
    meta = data.get("metadata") if isinstance(data.get("metadata"), dict) else {}
    plugin_root = str(meta.get("pluginRoot") or "")
    entries: Dict[str, Dict[str, Any]] = {}
    for raw in data["plugins"][:MAX_ENTRIES]:
        entry = _parse_entry(raw, repo, commit, plugin_root)
        if entry:
            entries.setdefault(entry["name"], entry)
    renames = data.get("renames") if isinstance(data.get("renames"), dict) else {}
    description = data.get("description") or meta.get("description")
    return _offered(
        {
            "id": market_id,
            "repo": repo,
            "commit": commit,
            "fetched_at": int(time.time()),
            "name": _short(data.get("name")) or market_id,
            "description": _short(description, MAX_DESCRIPTION) or "",
            "owner": author_name(data.get("owner")),
            "plugins": list(entries.values()),
            # old name -> new name, None when withdrawn
            "renames": {
                str(k)[:MAX_SHORT]: _short(v)
                for k, v in list(renames.items())[:MAX_ENTRIES]
            },
        }
    )


async def _fetch(http: httpx.AsyncClient, market_id: str, repo: str) -> Dict[str, Any]:
    """Read the current catalog of ``repo`` from GitHub (not saved)."""
    commit = await github.resolve_ref(http, repo)
    raw = await github.fetch_small(
        http,
        f"{github.RAW}/{repo}/{commit}/.claude-plugin/marketplace.json",
        MAX_CATALOG_BYTES,
    )
    if raw is None:
        raise PluginError("marketplace_invalid", f"{repo} is not a plugin marketplace")
    return parse_catalog(market_id, repo, commit, raw.decode("utf-8", "replace"))


def _view(source: Dict[str, str], error: Optional[str] = None) -> Dict[str, Any]:
    return {
        **source,
        "builtin": source["id"] in BUILTINS,
        "catalog": cached(source["id"]),
        "error": error,
    }


def list_markets() -> List[Dict[str, Any]]:
    """Followed marketplaces with their cached catalogs (no network)."""
    return [_view(s) for s in sources()]


async def refresh(only: Optional[str] = None) -> List[Dict[str, Any]]:
    """Read the catalogs again; an unreachable source keeps its old catalog and
    reports ``error``, without failing the others."""
    out: List[Dict[str, Any]] = []
    async with github.client() as http:
        for source in sources():
            error = None
            if only in (None, source["id"]):
                try:
                    catalog = await _fetch(http, source["id"], source["repo"])
                    paths.write_json(_cache_file(source["id"]), catalog)
                except PluginError as exc:
                    logger.warning("marketplace %s: %s", source["id"], exc)
                    error = exc.code
            out.append(_view(source, error))
    return out


async def add(repo_text: str) -> Dict[str, Any]:
    """Follow another marketplace; its catalog is read first, so a repository
    that is not one is refused."""
    repo = github.parse_repo(repo_text)
    current = sources()
    if any(s["repo"].lower() == repo.lower() for s in current):
        raise PluginError("marketplace_exists", f"{repo} is already followed")
    async with github.client() as http:
        catalog = await _fetch(http, "new", repo)
    market_id = paths.slugify(catalog["name"]) or paths.slugify(repo.split("/")[1])
    if not market_id or market_id == "new":
        market_id = paths.slugify(repo.replace("/", "-"))
    if not market_id or any(s["id"] == market_id for s in current):
        raise PluginError(
            "marketplace_exists", f"a marketplace named {market_id} exists"
        )
    catalog["id"] = market_id
    paths.write_json(_cache_file(market_id), catalog)
    source = {"id": market_id, "repo": repo}
    _save_sources([*current, source])
    return _view(source)


def remove(market_id: str) -> None:
    """Stop following a marketplace; installed plugins stay."""
    if market_id in BUILTINS:
        raise PluginError("marketplace_builtin", f"{market_id} is always followed")
    current = sources()
    kept = [s for s in current if s["id"] != market_id]
    if len(kept) == len(current):
        raise PluginError("marketplace_not_found", f"no marketplace {market_id}")
    _save_sources(kept)
    _cache_file(market_id).unlink(missing_ok=True)


def entry(market_id: str, name: str) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """``(catalog, entry)`` of the cache, following ``renames``."""
    catalog = cached(market_id)
    if catalog is None:
        raise PluginError("marketplace_not_found", f"{market_id} has no catalog")
    current = (catalog.get("renames") or {}).get(name) or name
    for p in catalog["plugins"]:
        if p["name"] == current:
            return catalog, p
    raise PluginError("plugin_not_found", f"{name} is not in {market_id}")


async def resolve_entry(
    http: httpx.AsyncClient, market_id: str, name: str
) -> Tuple[Dict[str, Any], github.GithubSource]:
    """Entry of a marketplace with the exact files to download."""
    _, found = entry(market_id, name)
    source = found["source"]
    if source["kind"] != "github":
        raise PluginError(
            "source_unsupported",
            f"{name} cannot be installed here ({source['reason']})",
            reason=source["reason"],
        )
    commit = source.get("commit") or await github.resolve_ref(
        http, source["repo"], source.get("ref")
    )
    return found, github.GithubSource(source["repo"], commit, source["path"])
