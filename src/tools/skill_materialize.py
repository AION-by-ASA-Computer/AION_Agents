"""
Copy skill package ``scripts/`` trees into a chat session workspace.

Used after ``skill_view`` so the sandbox can run the files a skill refers to, with
paths relative to the session root. AION's own skills are single texts and have none.
"""

from __future__ import annotations

import hashlib
import json
import logging
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Optional

from ..session_workspace import ensure_session_dirs, session_root
from ..skill_registry import skill_registry

logger = logging.getLogger("aion.skill_materialize")


@dataclass
class MaterializeResult:
    status: str  # copied | skipped | no_scripts | not_found
    message: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "status": self.status,
            "message": self.message,
        }


def _fingerprint_dir(src: Path) -> str:
    h = hashlib.sha256()
    for p in sorted(src.rglob("*")):
        if p.is_file():
            rel = p.relative_to(src).as_posix()
            st = p.stat()
            h.update(rel.encode())
            h.update(str(st.st_size).encode())
            h.update(str(int(st.st_mtime)).encode())
    return h.hexdigest()[:32]


def _marker_path(session_id: str, slug: str) -> Path:
    return session_root(session_id) / ".aion_skill_assets" / f"{slug}.json"


def _load_marker(session_id: str, slug: str) -> Optional[Dict[str, Any]]:
    mp = _marker_path(session_id, slug)
    if not mp.is_file():
        return None
    try:
        return json.loads(mp.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def _save_marker(session_id: str, slug: str, payload: Dict[str, Any]) -> None:
    mp = _marker_path(session_id, slug)
    mp.parent.mkdir(parents=True, exist_ok=True)
    mp.write_text(json.dumps(payload, indent=0), encoding="utf-8")


def _merge_tree_missing_only(src: Path, dst: Path) -> int:
    """Copy files from src into dst only when the target path does not exist."""
    added = 0
    for item in src.rglob("*"):
        if not item.is_file():
            continue
        rel = item.relative_to(src)
        target = dst / rel
        if target.is_file():
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(item, target)
        added += 1
    return added


def _merge_fallback_scripts(slug: str, primary_src: Path, dst: Path) -> int:
    """Supplement session scripts from config_std / config_proprietary when needed."""
    added = 0
    fb_std = skill_registry.curated_fallback_dir / slug / "scripts"
    if fb_std.is_dir() and fb_std.resolve() != primary_src.resolve():
        added += _merge_tree_missing_only(fb_std, dst)
    repo = skill_registry.curated_fallback_dir.parent.parent
    prop = repo / "config_proprietary" / "skills" / slug / "scripts"
    if prop.is_dir() and prop.resolve() != primary_src.resolve():
        added += _merge_tree_missing_only(prop, dst)
    return added


def materialize_skill_scripts(
    session_id: str, slug: str, *, force: bool = False
) -> MaterializeResult:
    """
    Copy ``<skill>/scripts/`` into ``{session}/scripts/`` (merge, idempotent).
    """
    slug = (slug or "").strip()
    if not slug:
        return MaterializeResult("not_found", "Skill slug vuoto.")

    if not skill_registry.get_skill_full(slug):
        return MaterializeResult("not_found", f"Skill '{slug}' not found nel registry.")

    src = skill_registry.get_skill_scripts_dir(slug)
    if not src:
        return MaterializeResult(
            "no_scripts",
            f"Skill '{slug}' has no scripts/ to materialize.",
        )

    ensure_session_dirs(session_id)
    dst = session_root(session_id) / "scripts"
    dst.mkdir(parents=True, exist_ok=True)
    prev = _load_marker(session_id, slug)
    if not force and prev:
        _merge_fallback_scripts(slug, src, dst)
        if prev.get("fingerprint") == _fingerprint_dir(dst):
            return MaterializeResult(
                "skipped",
                f"Scripts already materialized per '{slug}' (unchanged).",
            )

    for item in src.iterdir():
        target = dst / item.name
        if item.is_dir():
            shutil.copytree(item, target, dirs_exist_ok=True)
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(item, target)

    _merge_fallback_scripts(slug, src, dst)
    fp = _fingerprint_dir(dst)

    _save_marker(
        session_id,
        slug,
        {
            "slug": slug,
            "fingerprint": fp,
            "source": str(src.resolve()),
        },
    )
    logger.info(
        "materialized skill scripts session=%s slug=%s files~%d",
        session_id[:8],
        slug,
        sum(1 for _ in dst.rglob("*") if _.is_file()),
    )
    return MaterializeResult(
        "copied",
        f"Scripts materialized for '{slug}' in scripts/ (session).",
    )


# Whole plugin folders above this size are not copied into a chat.
_MAX_PLUGIN_COPY = 30 * 1024 * 1024


def materialize_plugin_skill(session_id: str, slug: str, body: str) -> Optional[str]:
    """Copy a plugin skill into the chat and point its text at the copy.

    Plugin skills refer to files next to them (``references/``, ``scripts/``)
    and use ``${CLAUDE_SKILL_DIR}`` / ``${CLAUDE_PLUGIN_ROOT}``. The files go to
    ``scripts/plugins/<plugin>/`` (the sandbox runs code only from ``scripts/``
    and ``workspace/``), keeping the plugin's layout; the whole plugin is copied
    only when the text needs its root. Returns the text to give the agent, or
    ``None`` when ``slug`` is not a plugin skill.
    """
    from src.plugins import store

    found = store.find_skill(slug)
    if found is None:
        return None
    plugin_id, skill = found
    root = store.root(plugin_id)
    folder = Path(skill.file).parent
    whole = "${CLAUDE_PLUGIN_ROOT}" in body or folder == Path(".")
    if whole:
        size = sum(f.stat().st_size for f in root.rglob("*") if f.is_file())
        whole = size <= _MAX_PLUGIN_COPY
    part = Path(".") if whole else folder
    rel_root = f"scripts/plugins/{plugin_id}"
    ensure_session_dirs(session_id)
    dst = session_root(session_id) / "scripts" / "plugins" / plugin_id / part
    # The revision marks the copy: an updated plugin is copied again.
    marker = f"plugin-{slug}-{'all' if whole else 'skill'}"
    revision = store.record(plugin_id)["rev"]
    if (_load_marker(session_id, marker) or {}).get("fingerprint") != revision:
        shutil.copytree(root / part, dst, dirs_exist_ok=True)
        _save_marker(session_id, marker, {"slug": slug, "fingerprint": revision})
    skill_dir = rel_root if folder == Path(".") else f"{rel_root}/{folder.as_posix()}"
    text = (
        body.replace("${CLAUDE_SKILL_DIR}", skill_dir)
        .replace("${CLAUDE_PLUGIN_ROOT}", rel_root)
        .replace("${CLAUDE_PLUGIN_DATA}", "workspace")
    )
    return (
        f"{text}\n\n---\n**AION skill assets**\nThe files of this skill are in "
        f"`{skill_dir}/` of the session: relative paths in the text above start there."
    )


def record_skill_viewed(session_id: str, slug: str) -> None:
    """Record that a skill was viewed in this session (even if no scripts materialized)."""
    try:
        mp = _marker_path(session_id, slug)
        if not mp.is_file():
            _save_marker(session_id, slug, {"slug": slug, "viewed_only": True})
    except Exception as e:
        logger.warning("record_skill_viewed failed for %s: %s", slug, e)


def format_materialize_footer(result: MaterializeResult) -> str:
    """Note appended to the text of ``skill_view`` when files were copied."""
    if result.status not in ("copied", "skipped"):
        return ""
    return f"\n---\n**AION skill assets**\n{result.message}"
