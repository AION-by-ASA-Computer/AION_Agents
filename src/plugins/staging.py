"""Imports waiting for the admin's confirmation.

Every way of adding a plugin (marketplace entry, GitHub link, uploaded archive,
pasted MCP configuration) unpacks into ``staging/<id>/`` and returns a preview:
the exact skills, commands, addresses and settings, plus warnings. ``install``
then moves the reviewed files in place, so what runs is what was shown.

Archives are untrusted: no absolute paths or ``..``, bounded number and size of
files (real bytes, not declared), links never followed outside the archive.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import stat
import time
import uuid
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any, Dict, List, Optional, Tuple

from . import github, marketplace, paths, security, servers, store
from .errors import PluginError
from .manifest import LoadedPlugin, load_plugin

MAX_FILES = 3000
MAX_BYTES = 150 * 1024 * 1024
# A whole repository: only the plugin's folder is unpacked and counted.
MAX_ARCHIVE_ENTRIES = 100_000
MAX_UPLOAD_BYTES = 50 * 1024 * 1024
# An import nobody confirmed is removed after this long.
STAGING_TTL = 24 * 3600

_NOISE = frozenset({".DS_Store", "__MACOSX", ".git"})
# Top folders of other tools or of the plugin's own development: never used.
_FOREIGN = frozenset(
    {".github", ".cursor-plugin", ".codex-plugin", ".cursor", ".vscode", "tests"}
)
_SCRIPT_SUFFIXES = frozenset(
    ".sh .bash .zsh .py .js .mjs .cjs .ts .rb .pl .ps1 .bat .cmd".split()
)


def _member_path(name: str) -> PurePosixPath:
    """Checked relative path of an archive member."""
    raw = name.replace("\\", "/")
    parts = [p for p in raw.split("/") if p not in ("", ".")]
    if raw.startswith("/") or any(
        p == ".." or re.search(r"[:\x00-\x1f]", p) for p in parts
    ):
        raise PluginError("plugin_unsafe_path", f"unsafe path {name!r} in the archive")
    return PurePosixPath(*parts)


def _extract(archive_path: Path, dest: Path, subdir: Optional[str]) -> None:
    """Unpack an archive into ``dest``.

    ``subdir`` is ``None`` for an uploaded zip (everything is kept); for a
    GitHub archive it is the plugin's folder (``""`` = the root) under the
    wrapper folder GitHub adds, and nothing else is written.
    """
    try:
        archive = zipfile.ZipFile(archive_path)
    except zipfile.BadZipFile as exc:
        raise PluginError("plugin_invalid", "not a valid zip archive") from exc
    with archive:
        infos = archive.infolist()
        if len(infos) > MAX_ARCHIVE_ENTRIES:
            raise PluginError("plugin_too_large", "the archive has too many files")
        prefix: Tuple[str, ...] = ()
        if subdir is not None and infos:
            top = infos[0].filename.split("/")[0]
            prefix = (top, *PurePosixPath(subdir).parts)
        dest.mkdir(parents=True, exist_ok=True)
        files = total = 0
        links: List[Tuple[PurePosixPath, str]] = []
        for info in infos:
            parts = _member_path(info.filename).parts
            if parts[: len(prefix)] != prefix:
                continue
            rel = parts[len(prefix) :]
            if not rel or info.is_dir() or _NOISE & set(rel):
                continue
            if rel[0] in _FOREIGN:
                continue
            files += 1
            if files > MAX_FILES:
                raise PluginError("plugin_too_large", "the plugin has too many files")
            target = dest.joinpath(*rel)
            if stat.S_ISLNK(info.external_attr >> 16):
                if info.file_size < 1024:
                    link = archive.read(info).decode("utf-8", "replace")
                    links.append((PurePosixPath(*rel), link))
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(info) as src, open(target, "wb") as out:
                while chunk := src.read(1 << 16):
                    total += len(chunk)
                    if total > MAX_BYTES:
                        raise PluginError("plugin_too_large", "the plugin is too big")
                    out.write(chunk)
        _copy_links(dest, links, total)
    if not any(dest.iterdir()):
        raise PluginError("plugin_invalid", "the plugin folder is empty or missing")


def _copy_links(dest: Path, links: List[Tuple[PurePosixPath, str]], total: int) -> None:
    """Replace links that point inside the plugin with a copy (repositories link
    ``CLAUDE.md`` or whole skill folders); the others are left out."""
    for rel, target in links:
        source = dest / rel.parent / target
        out = dest / rel
        if target.startswith("/") or not paths.is_within(dest, source):
            continue
        if source.is_file():
            total += source.stat().st_size
        elif source.is_dir() and not paths.is_within(source, out):
            total += sum(f.stat().st_size for f in source.rglob("*") if f.is_file())
        else:
            continue
        if total > MAX_BYTES:
            raise PluginError("plugin_too_large", "the plugin is too big")
        out.parent.mkdir(parents=True, exist_ok=True)
        if source.is_dir():
            shutil.copytree(source, out, dirs_exist_ok=True)
        else:
            shutil.copy2(source, out)


def _effective_root(base: Path) -> Path:
    """Plugin folder of an unpacked archive: enters lone wrapper folders."""
    markers = (".claude-plugin", "skills", "SKILL.md", ".mcp.json")
    current = base
    for _ in range(3):
        children = list(current.iterdir())
        if any((current / m).exists() for m in markers):
            break
        if len(children) != 1 or not children[0].is_dir():
            break
        current = children[0]
    return current


def _tree(root: Path) -> Tuple[str, bool]:
    """``(sha256 of paths and contents, contains scripts)``."""
    digest = hashlib.sha256()
    scripts = False
    for f in sorted(p for p in root.rglob("*") if p.is_file()):
        rel = f.relative_to(root)
        data = f.read_bytes()
        digest.update(rel.as_posix().encode() + b"\0")
        digest.update(len(data).to_bytes(8, "little") + data)
        scripts = scripts or f.suffix.lower() in _SCRIPT_SUFFIXES
    return digest.hexdigest(), scripts


def _same_origin(a: Dict[str, Any], b: Dict[str, Any]) -> bool:
    """True when two origins are the same marketplace entry."""
    keys = ("marketplace", "name")
    return bool(a.get("marketplace")) and all(a.get(k) == b.get(k) for k in keys)


def installed_from(origin: Dict[str, Any]) -> Optional[str]:
    """Id of the plugin installed from the same marketplace entry."""
    for pid, rec in store.records().items():
        if _same_origin(rec.get("origin") or {}, origin):
            return pid
    return None


def _choose_id(wanted: str, origin: Dict[str, Any], parent: Optional[str]) -> str:
    """Id of the plugin to install, inside ``parent`` if given.

    An update keeps its id. A new plugin never takes an id that means something
    else (another marketplace's plugin, a shipped item): access rules point at
    ids, so it would inherit permissions nobody gave it.
    """
    existing = installed_from(origin)
    if existing:
        return existing
    from .catalog import plugin_catalog

    # Plugins inside another one are only in the records.
    taken = {p.id for p in plugin_catalog()} | set(store.records())
    current = store.records().get(wanted)
    # Uploads and links have no catalog identity: the same id is a new version,
    # unless it would replace a plugin that belongs to a marketplace, or the
    # content of another plugin.
    is_update = (
        current is not None
        and not origin.get("marketplace")
        and not (current.get("origin") or {}).get("marketplace")
        and current.get("parent") == parent
    )
    if wanted not in taken or is_update:
        return wanted
    base = wanted[: paths.MAX_ID - 10]
    n = 1
    while (candidate := f"{base}-plugin{'' if n == 1 else f'-{n}'}") in taken:
        n += 1
    return candidate


def ensure_unchanged(root: Path, meta: Dict[str, Any]) -> None:
    """``plugin_import_stale`` unless the files and the installation are still
    those the preview described."""
    current = store.records().get(str(meta["id"]))
    if _tree(root)[0] != meta["sha256"] or (current or {}).get("rev") != meta.get(
        "replaces"
    ):
        raise PluginError("plugin_import_stale", "preview it again before installing")


def _shown(server: Any, section: str) -> List[str]:
    """``NAME=value`` lines of ``env`` or ``headers``: they can change what runs,
    so the admin reads them before installing."""
    block = server.raw.get(section)
    if not isinstance(block, dict):
        return []
    return [f"{k}={v}"[:500] for k, v in block.items()]


def describe(content: LoadedPlugin) -> Dict[str, Any]:
    """Content of a plugin for the UI (preview and installed detail)."""
    return {
        "name": content.name,
        "display_name": content.display_name,
        "version": content.version,
        "description": content.description,
        "author": content.author,
        "homepage": content.homepage,
        "skills": [
            {"name": s.name, "title": s.title, "description": s.description}
            for s in content.skills
        ],
        "servers": [
            {
                "name": s.name,
                "transport": s.transport,
                "target": s.target,
                "env": _shown(s, "env"),
                "headers": _shown(s, "headers"),
                "unsupported": s.unsupported,
            }
            for s in content.servers
        ],
        "fields": [f.to_dict() for f in content.fields],
        "unsupported_components": content.unsupported,
    }


def _finish(
    staging_id: str,
    base: Path,
    wanted: Optional[str],
    origin: Dict[str, Any],
    meta: Dict[str, Any],
    parent: Optional[str] = None,
) -> Dict[str, Any]:
    """Read the unpacked files, write ``meta.json`` and build the preview."""
    folder = _effective_root(base)
    content = load_plugin(folder)
    if not content.skills and not any(not s.unsupported for s in content.servers):
        raise PluginError("plugin_empty", "no skills or MCP servers AION can use")
    skill_name = content.skills[0].name if content.single_skill else None
    name = wanted or skill_name or paths.slugify(content.name or "")
    name = name or paths.slugify(base.name) or "plugin"
    plugin_id = _choose_id(name, origin, parent)
    taken = servers.conflicting_slugs(plugin_id, content)
    if taken:
        raise PluginError(
            "plugin_server_conflict", f"server names in use: {', '.join(taken)}"
        )
    sha256, scripts = _tree(folder)

    warnings: List[Dict[str, Any]] = []
    if scripts:
        warnings.append({"code": "scripts"})
    if any(not s.is_remote and not s.unsupported for s in content.servers):
        warnings.append({"code": "mcp_local"})
    if content.unsupported:
        warnings.append({"code": "ignored", "items": content.unsupported})
    previous = store.records().get(plugin_id)
    if previous:
        warnings.append({"code": "replaces", "items": [plugin_id]})
        old = store.loaded_or_none(plugin_id)
        reset = []
        if old:
            plain = {f.key for f in content.fields if not f.sensitive}
            kept = dict((previous.get("settings") or {}).get("values") or {})
            settings = {"values": {k: v for k, v in kept.items() if k in plain}}
            reset = security.moved_servers(
                old,
                servers.admin_values(old, previous),
                content,
                servers.admin_values(content, {"settings": settings}),
            )
        if reset:
            warnings.append({"code": "secrets_reset", "items": reset})
    paths.write_json(
        paths.staging_dir(staging_id) / "meta.json",
        {
            "id": plugin_id,
            "root": folder.relative_to(paths.staging_dir(staging_id)).as_posix(),
            "sha256": sha256,
            "origin": origin,
            "meta": meta,
            "parent": parent,
            # Revision this preview replaces, checked again at install.
            "replaces": (previous or {}).get("rev"),
        },
    )
    return {
        "staging_id": staging_id,
        "id": plugin_id,
        "update": previous is not None,
        "parent": parent,
        "origin": origin,
        "warnings": warnings,
        **describe(content),
        **{k: v for k, v in meta.items() if v},
    }


def _new_staging() -> Tuple[str, Path]:
    cleanup()
    staging_id = uuid.uuid4().hex
    folder = paths.staging_dir(staging_id)
    folder.mkdir(parents=True)
    return staging_id, folder


async def _stage_github(
    source: github.GithubSource,
    http: Any,
    wanted: Optional[str],
    origin: Dict[str, Any],
    meta: Dict[str, Any],
    parent: Optional[str] = None,
) -> Dict[str, Any]:
    import asyncio

    staging_id, folder = _new_staging()
    try:
        archive = folder / "source.zip"
        await github.download_archive(http, source, archive)
        stem = paths.slugify(source.path.split("/")[-1] or source.repo.split("/")[1])
        base = folder / "content" / (stem or "plugin")
        await asyncio.to_thread(_extract, archive, base, source.path)
        archive.unlink()
        return await asyncio.to_thread(
            _finish, staging_id, base, wanted, origin, meta, parent
        )
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        raise


async def stage_market(market_id: str, name: str) -> Dict[str, Any]:
    """Download a marketplace entry and preview it."""
    async with github.client() as http:
        entry, source = await marketplace.resolve_entry(http, market_id, name)
        origin = {
            "kind": "market",
            "marketplace": market_id,
            "name": entry["name"],
            "repo": source.repo,
            "commit": source.commit,
            "path": source.path,
        }
        keep = (
            "display_name description description_i18n category author homepage "
            "version tags service_by docs auth"
        ).split()
        meta = {k: entry[k] for k in keep if entry.get(k)}
        return await _stage_github(source, http, entry["name"], origin, meta)


async def stage_link(url: str, parent: Optional[str] = None) -> Dict[str, Any]:
    """Download a plugin or skill from a GitHub link and preview it.

    ``parent``, here and below: the plugin it will be added to."""
    async with github.client() as http:
        source = await github.resolve_link(http, url)
        origin = {
            "kind": "github",
            "repo": source.repo,
            "commit": source.commit,
            "path": source.path,
        }
        return await _stage_github(source, http, None, origin, {}, parent)


def stage_upload(
    filename: str, data: bytes, parent: Optional[str] = None
) -> Dict[str, Any]:
    """Preview an uploaded ``.zip`` / ``.skill`` archive or ``.md`` skill."""
    if len(data) > MAX_UPLOAD_BYTES:
        raise PluginError("plugin_too_large", "the file is too big")
    name = Path((filename or "").replace("\\", "/")).name
    suffix = Path(name).suffix.lower()
    if suffix not in (".zip", ".skill", ".md"):
        raise PluginError("plugin_invalid", "choose a .zip, .skill or .md file")
    staging_id, folder = _new_staging()
    try:
        base = folder / "content" / (paths.slugify(Path(name).stem) or "plugin")
        if suffix == ".md":
            base.mkdir(parents=True)
            (base / "SKILL.md").write_bytes(data)
        else:
            archive = folder / "source.zip"
            archive.write_bytes(data)
            _extract(archive, base, None)
            archive.unlink()
        return _finish(staging_id, base, None, {"kind": "upload"}, {}, parent)
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        raise


def stage_mcp(name: str, config: str, parent: Optional[str] = None) -> Dict[str, Any]:
    """Preview MCP servers typed or pasted by the admin as a plugin.

    ``config`` is JSON in any shape found in server docs: ``{"mcpServers"}``, a
    map of servers, or one server (``command`` or ``url``), named after the plugin.
    """
    plugin_id = paths.slugify(name)
    if not plugin_id:
        raise PluginError("plugin_invalid", "choose a name")
    try:
        value = json.loads(config)
    except ValueError as exc:
        raise PluginError("plugin_invalid", f"not valid JSON: {exc}") from exc
    if not isinstance(value, dict):
        raise PluginError("plugin_invalid", "the configuration must be an object")
    if "mcpServers" not in value:
        single = "command" in value or "url" in value
        value = {"mcpServers": {plugin_id: value} if single else value}
    staging_id, folder = _new_staging()
    try:
        base = folder / "content" / plugin_id
        paths.write_json(base / ".mcp.json", value)
        meta = {"display_name": name.strip()[:120]}
        return _finish(staging_id, base, plugin_id, {"kind": "mcp"}, meta, parent)
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        raise


def open_staging(staging_id: str) -> Tuple[Path, Dict[str, Any]]:
    """``(plugin folder, meta)`` of a pending import."""
    folder = paths.staging_dir(staging_id)
    try:
        meta = json.loads((folder / "meta.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise PluginError(
            "plugin_not_found", "this import is no longer available"
        ) from exc
    root = folder / meta["root"]
    if not paths.is_within(folder, root) or not root.is_dir():
        raise PluginError("plugin_not_found", "this import is no longer available")
    return root, meta


def skill_text(root: Path, name: str) -> str:
    """Text of a skill found by name (never by a path from the browser)."""
    for s in load_plugin(root).skills:
        if s.name == name:
            return (root / s.file).read_text(encoding="utf-8-sig", errors="replace")
    raise PluginError("skill_not_found", f"no skill {name!r}")


def discard(staging_id: str) -> None:
    """Drop a pending import (unknown ids are not an error)."""
    shutil.rmtree(paths.staging_dir(staging_id), ignore_errors=True)


def cleanup() -> None:
    """Remove imports nobody confirmed in time."""
    root = paths.staging_root()
    for folder in root.iterdir() if root.is_dir() else ():
        try:
            if time.time() - folder.stat().st_mtime > STAGING_TTL:
                shutil.rmtree(folder, ignore_errors=True)
        except OSError:
            continue
