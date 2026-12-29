"""Reads a plugin folder in Claude format.

Understood: ``.claude-plugin/plugin.json`` (optional), ``skills/<name>/SKILL.md``,
the extra skill paths of the manifest, a ``SKILL.md`` at the root, ``.mcp.json``
/ ``mcpServers`` and ``userConfig``. The other components of the format
(commands, agents, hooks...) are only listed as not supported.

More tolerant than AION Desktop where a strict rule only lost plugins (its
``docs/analisi-compatibilita-plugin.md``): a skill with an unusable name takes
the folder's one and, of two skills with one name, the first is kept.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any, Dict, List, Optional

import frontmatter

from .errors import PluginError
from .mcp_format import (
    ConfigField,
    ServerDef,
    config_fields,
    parse_servers,
    parse_user_config,
)
from .paths import is_valid_id, is_within, slugify

logger = logging.getLogger("aion.plugins.manifest")

MANIFEST_PATH = ".claude-plugin/plugin.json"
# Components of the format AION does not run, listed in the preview.
UNSUPPORTED = (
    "commands",
    "agents",
    "hooks",
    "output-styles",
    "workflows",
    "themes",
    "monitors",
    "bin",
    ".lsp.json",
)
MAX_SKILL_BYTES = 400_000
MAX_JSON_BYTES = 2_000_000
# The description goes in the system prompt of every agent using the skill.
MAX_DESCRIPTION = 1024
_HEADING_RE = re.compile(r"^#\s+(.+?)\s*#*\s*$")


@dataclass(frozen=True)
class FoundSkill:
    """One skill: ``file`` is relative to the plugin folder (POSIX)."""

    name: str
    title: str
    description: str
    file: str
    # ``disable-model-invocation``: the agent must not pick it by itself.
    hidden: bool = False


@dataclass
class LoadedPlugin:
    """Content of a plugin folder."""

    name: Optional[str] = None
    display_name: Optional[str] = None
    version: str = ""
    description: str = ""
    author: Optional[str] = None
    homepage: Optional[str] = None
    skills: List[FoundSkill] = field(default_factory=list)
    servers: List[ServerDef] = field(default_factory=list)
    fields: List[ConfigField] = field(default_factory=list)
    unsupported: List[str] = field(default_factory=list)
    # The folder is only a SKILL.md: a lone skill, not a plugin of its own.
    single_skill: bool = False


def https_url(value: Any) -> Optional[str]:
    """A plain ``https`` link, or ``None``: the UI only opens safe links."""
    s = value.strip() if isinstance(value, str) else ""
    ok = s.startswith("https://") and len(s) <= 500 and not re.search(r"\s", s)
    return s if ok else None


def author_name(value: Any) -> Optional[str]:
    """Author written as a string or as ``{"name": ...}``."""
    if isinstance(value, dict):
        value = value.get("name")
    s = value.strip()[:120] if isinstance(value, str) else ""
    return s or None


def _real_file(root: Path, path: Path) -> bool:
    return path.is_file() and is_within(root, path)


def _read_json(root: Path, path: Path, label: str) -> Any:
    if path.stat().st_size > MAX_JSON_BYTES:
        raise PluginError("plugin_too_large", f"{label} is too big")
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise PluginError(
            "plugin_invalid", f"{label} is not valid JSON: {exc}"
        ) from exc


def _manifest_path(root: Path, raw: str) -> Path:
    """A path written in the manifest: relative, inside the plugin."""
    rel = PurePosixPath(raw)
    if rel.is_absolute() or ".." in rel.parts or "\\" in raw or ":" in raw:
        raise PluginError("plugin_unsafe_path", f"path {raw!r} leaves the plugin")
    return root / rel


def _title_of(body: str, fallback: str) -> str:
    """First ``# `` heading outside code fences, else the skill name."""
    fenced = False
    for line in body.splitlines():
        if line.lstrip().startswith(("```", "~~~")):
            fenced = not fenced
        elif not fenced and (m := _HEADING_RE.match(line)):
            return m.group(1)[:200]
    return fallback


def parse_skill_text(text: str) -> tuple[Dict[str, Any], str]:
    """``(frontmatter, body)``; an unreadable frontmatter counts as absent
    (many public skills have an unquoted ``:`` in the description)."""
    try:
        post = frontmatter.loads(text)
        return dict(post.metadata or {}), post.content or ""
    except Exception:
        match = re.match(r"^---\r?\n(.*?)\r?\n---\r?\n?(.*)$", text, re.S)
        if not match:
            return {}, text
        # Line-by-line rescue of the simple ``key: value`` fields.
        meta: Dict[str, Any] = {}
        for line in match.group(1).splitlines():
            m = re.match(r"^([A-Za-z-]+):\s*(.+)$", line)
            if m:
                meta[m.group(1)] = m.group(2).strip().strip("\"'")
        return meta, match.group(2)


def _read_skill(root: Path, folder: Path) -> Optional[FoundSkill]:
    file = folder / "SKILL.md"
    if not _real_file(root, file):
        return None
    if file.stat().st_size > MAX_SKILL_BYTES:
        logger.warning("skill %s skipped: too long", file)
        return None
    meta, body = parse_skill_text(
        file.read_text(encoding="utf-8-sig", errors="replace")
    )
    declared = str(meta.get("name") or "").strip()
    name = declared if is_valid_id(declared) else None
    name = name or slugify(folder.name if folder != root else declared) or "skill"
    description = " ".join(str(meta.get("description") or "").split())
    return FoundSkill(
        name=name,
        title=_title_of(body, name),
        description=description[:MAX_DESCRIPTION],
        file=file.relative_to(root).as_posix(),
        hidden=meta.get("disable-model-invocation") in (True, "true"),
    )


def _scan_skills(root: Path, folder: Path) -> List[FoundSkill]:
    """The skill in ``folder``, or those of its child folders."""
    if not folder.is_dir() or not is_within(root, folder):
        return []
    own = _read_skill(root, folder)
    if own:
        return [own]
    children = sorted(p for p in folder.iterdir() if p.is_dir())
    return [s for c in children if (s := _read_skill(root, c))]


def load_plugin(root: Path) -> LoadedPlugin:
    """Read the plugin in ``root``.

    Raises ``PluginError``: ``plugin_invalid`` (broken JSON), ``plugin_unsafe_path``
    (a manifest path leaving the folder), ``plugin_unsafe_mcp``.
    """
    manifest_file = root / MANIFEST_PATH
    has_manifest = _real_file(root, manifest_file)
    manifest = _read_json(root, manifest_file, "plugin.json") if has_manifest else {}
    if not isinstance(manifest, dict):
        raise PluginError("plugin_invalid", "plugin.json must be an object")

    found = _scan_skills(root, root / "skills")
    extra = manifest.get("skills")
    for raw in [extra] if isinstance(extra, str) else extra or []:
        if isinstance(raw, str):
            found += _scan_skills(root, _manifest_path(root, raw))
    root_skill = _read_skill(root, root)
    mcp_file = root / ".mcp.json"
    has_mcp = _real_file(root, mcp_file)
    single = bool(root_skill) and not (found or has_manifest or has_mcp)
    if root_skill:
        found.append(root_skill)
    skills: Dict[str, FoundSkill] = {}
    for s in found:
        skills.setdefault(s.name, s)

    # ``.mcp.json`` first, then the manifest, which wins on a name clash.
    declared: List[Any] = []
    if has_mcp:
        declared.append(_read_json(root, mcp_file, ".mcp.json"))
    inline = manifest.get("mcpServers")
    if isinstance(inline, dict):
        declared.append(inline)
    for raw in (
        [inline]
        if isinstance(inline, str)
        else inline
        if isinstance(inline, list)
        else []
    ):
        path = _manifest_path(root, raw) if isinstance(raw, str) else None
        if path and _real_file(root, path):
            declared.append(_read_json(root, path, raw))
    servers: Dict[str, ServerDef] = {}
    for block in declared:
        # With or without the ``mcpServers`` wrapper: both exist in the wild.
        inner = block.get("mcpServers", block) if isinstance(block, dict) else block
        servers.update({s.name: s for s in parse_servers(inner)})

    ordered = list(servers.values())
    text = lambda key: str(manifest.get(key) or "")  # noqa: E731
    return LoadedPlugin(
        name=text("name") or None,
        display_name=text("displayName")[:120] or None,
        version=text("version")[:40],
        description=" ".join(text("description").split())[:1000],
        author=author_name(manifest.get("author")),
        homepage=https_url(manifest.get("homepage")),
        skills=list(skills.values()),
        servers=ordered,
        fields=config_fields(parse_user_config(manifest), ordered),
        unsupported=[c for c in UNSUPPORTED if (root / c).exists()],
        single_skill=single,
    )
