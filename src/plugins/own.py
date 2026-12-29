"""Plugins made of the organisation's own skills (``config/plugins/<id>/``).

Every skill lives in a plugin. The ones written here (in the admin panel, in a
chat, or older than plugins and moved by ``scripts/skills_to_plugins.py``) are in
the same format as the others::

    config/plugins/<id>/.claude-plugin/plugin.json
    config/plugins/<id>/skills/<name>/SKILL.md

    config/plugins/<id>/aion.json             optional: {"mcp_servers": [slug, ...]}
    config/plugins/<id>/servers/<folder>/     optional: code of those servers, kept equal
                                              to mcp_servers/ (sync_mcp_servers.py)

``aion.json`` says what else is in the plugin::

    {
      "mcp_servers": [slug, ...],   servers of the registry that live here
      "linked": {"skills": [...], "mcp_servers": [...]},   parts of other plugins
      "id": "odoo"                  the parts are added to this other plugin
    }

``mcp_servers`` are still started and configured from the registry. ``linked`` parts
stay in their own plugin and are used here too; its presence, even empty, marks a
plugin assembled in the panel (``compose``). Without it, a folder with only servers
is shown as before, one plugin per server (kind ``server``). ``id`` lets an installed
plugin, or a server older than plugins, receive parts without touching its files, so
they survive its updates. ``.mcp.json`` lists the servers in the Claude format, for
whoever reads or copies the folder: AION itself starts them from the registry.

Unlike the skills of an installed plugin they keep their plain name, because
agents and access rules store it, and they can be edited. ``root`` is
``skill_registry.own_dir``.

Folders are created under a temporary name and then renamed, so the registry
never sees half a plugin.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import uuid
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from .paths import slugify
from .shipped import shipped_ids

MANIFEST = ".claude-plugin/plugin.json"
EXTRA = "aion.json"
MCP_FILE = ".mcp.json"
# Folders made by tools next to the code of a server: never part of a plugin.
NOT_CODE = frozenset(
    {".git", "__pycache__", ".pytest_cache", "node_modules", ".venv", "venv"}
)


def skill_folder_name(skill: str) -> str:
    """Folder of a skill: its name without characters unsafe in a path."""
    return re.sub(r"[^A-Za-z0-9_-]+", "-", skill).strip("-") or "skill"


def display_name(skill: str) -> str:
    """``price_list_notes`` -> ``Price list notes``."""
    text = " ".join(re.split(r"[_\-\s]+", skill)).strip()
    return text[:1].upper() + text[1:]


def plugins(root: Path) -> Dict[str, Dict[str, Any]]:
    """``{id: manifest}``. A folder with the id of a shipped plugin is ignored:
    it is a copy left by the scripts of another version."""
    if not root.is_dir():
        return {}
    shipped = shipped_ids()
    out: Dict[str, Dict[str, Any]] = {}
    for folder in sorted(root.iterdir()):
        if folder.name in shipped or folder.name.startswith("."):
            continue
        if not any((folder / part).exists() for part in ("skills", "servers", EXTRA)):
            continue
        try:
            data = json.loads((folder / MANIFEST).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = None  # still a plugin: its skills must not disappear
        out[folder.name] = data if isinstance(data, dict) else {}
    return out


def _write_json(path: Path, data: Dict[str, Any]) -> None:
    """Replace a JSON file in one step: a reader never sees half of it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    os.replace(tmp, path)


def extra(root: Path, pid: str) -> Dict[str, Any]:
    """``aion.json`` of a plugin (see the module), ``{}`` without a usable one."""
    try:
        data = json.loads((root / pid / EXTRA).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _names(value: Any) -> List[str]:
    return [str(v) for v in value] if isinstance(value, list) else []


def mcp_servers(root: Path, pid: str) -> List[str]:
    """Servers of the registry that plugin ``pid`` declares as its own."""
    return _names(extra(root, pid).get("mcp_servers"))


def linked(root: Path, pid: str) -> Optional[Dict[str, List[str]]]:
    """Parts of other plugins used by ``pid``; ``None`` when it was not assembled
    in the panel."""
    value = extra(root, pid).get("linked")
    if not isinstance(value, dict):
        return None
    return {k: _names(value.get(k)) for k in ("skills", "mcp_servers")}


def save_extra(root: Path, pid: str, **changes: Any) -> None:
    """Change some keys of ``aion.json``; the others stay."""
    _write_json(root / pid / EXTRA, {**extra(root, pid), **changes})


def save_manifest(root: Path, pid: str, name: str, description: str) -> None:
    """Change the name and the description shown for a plugin."""
    file = root / pid / MANIFEST
    try:
        data = json.loads(file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = None
    base = data if isinstance(data, dict) else {"name": pid, "version": "1.0.0"}
    _write_json(file, {**base, "displayName": name, "description": description})


def declare_servers(
    root: Path, pid: str, entries: Dict[str, Dict[str, Any]], before: Iterable[str]
) -> None:
    """Make ``.mcp.json`` list exactly ``entries`` (slug -> definition).

    A definition already in the file stays as written, and so does a server AION
    never listed there; those of ``before`` no longer in the plugin go away.
    """
    file = root / pid / MCP_FILE
    try:
        data = json.loads(file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = None
    data = data if isinstance(data, dict) else {}
    old = data.get("mcpServers")
    old = old if isinstance(old, dict) else {}
    gone = set(before) - set(entries)
    servers = {**entries, **{k: v for k, v in old.items() if k not in gone}}
    if servers == old:
        return
    if servers:
        _write_json(file, {**data, "mcpServers": servers})
    else:
        file.unlink(missing_ok=True)


def rename_linked_skill(root: Path, old: str, new: str) -> None:
    """A renamed skill stays in the plugins that link it."""
    for pid in plugins(root):
        links = linked(root, pid)
        if links and old in links["skills"]:
            links["skills"] = [new if s == old else s for s in links["skills"]]
            save_extra(root, pid, linked=links)


def forget_server(root: Path, slug: str) -> None:
    """A server left the registry: no plugin declares it any more, so a new one
    with the same slug does not end up in an old plugin."""
    for pid in plugins(root):
        rest = [s for s in mcp_servers(root, pid) if s != slug]
        if len(rest) != len(mcp_servers(root, pid)):
            save_extra(root, pid, mcp_servers=rest)
            declare_servers(root, pid, {}, [slug])


def plugin_of(root: Path, path: Path) -> Optional[str]:
    """Id of the plugin a skill file belongs to, ``None`` if outside ``root``."""
    try:
        return path.resolve().relative_to(root.resolve()).parts[0]
    except (ValueError, IndexError):
        return None


def free_id(root: Path, name: str, taken: Iterable[str] = ()) -> str:
    """Folder name for a new plugin called ``name``."""
    base = slugify(name) or "skill"
    used = {*shipped_ids(), *taken}
    pid, n = base, 2
    while pid in used or (root / pid).exists():
        pid, n = f"{base[:58]}-{n}", n + 1
    return pid


def create(
    root: Path,
    name: str,
    description: str,
    skills: Dict[str, Path | str],
    servers: Iterable[str] = (),
    code: Iterable[Path] = (),
    more: Optional[Dict[str, Any]] = None,
) -> str:
    """Write a plugin with ``skills`` (name -> text, or folder to copy) and
    ``servers`` of the registry with their ``code`` (folders or files of
    ``mcp_servers/``), and return its id. ``more``: other keys of ``aion.json``.
    Nothing is left behind when a copy fails."""
    root.mkdir(parents=True, exist_ok=True)
    pid = free_id(root, name)
    tmp = root / f".tmp-{uuid.uuid4().hex}"
    try:
        for skill, content in skills.items():
            folder = tmp / "skills" / skill_folder_name(skill)
            if isinstance(content, Path):
                shutil.copytree(content, folder)
            else:
                folder.mkdir(parents=True)
                (folder / "SKILL.md").write_text(content, encoding="utf-8")
        for item in code:
            target = tmp / "servers" / item.name
            target.parent.mkdir(parents=True, exist_ok=True)
            if item.is_dir():
                shutil.copytree(item, target, ignore=shutil.ignore_patterns(*NOT_CODE))
            else:
                shutil.copy2(item, target)
        manifest = {
            "name": pid,
            "displayName": name,
            "version": "1.0.0",
            "description": description,
        }
        (tmp / MANIFEST).parent.mkdir(parents=True)
        (tmp / MANIFEST).write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        slugs = list(servers)
        if slugs or more:
            _write_json(
                tmp / EXTRA,
                {**({"mcp_servers": slugs} if slugs else {}), **(more or {})},
            )
        tmp.rename(root / pid)
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    return pid


def remove_skill(root: Path, path: Path) -> None:
    """Delete the skill of ``path`` (its folder) and its plugin when empty.

    The code of a server stays: deleting a skill must not delete a program. So does
    a plugin assembled in the panel, which may be empty for a while."""
    pid = plugin_of(root, path)
    if pid is None:
        raise ValueError(f"{path} is not in {root}")
    skills = root / pid / "skills"
    folder = path.parent
    # Only ever a folder inside the plugin's own ``skills``.
    if skills.resolve() not in folder.resolve().parents:
        raise ValueError(f"{path} is not a skill of plugin {pid}")
    shutil.rmtree(folder)
    kept = (root / pid / "servers").exists() or linked(root, pid) is not None
    if not kept and not mcp_servers(root, pid) and not any(skills.rglob("*.md")):
        shutil.rmtree(root / pid)
