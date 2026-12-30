"""Registry of the Markdown skills, whatever plugin they come from.

Loaded in this order, each layer able to replace the previous one:

1. **shipped**: ``config_std/plugins/*/skills`` (read-only);
2. **older**: ``config/skills``, from before plugins; moved into plugins of the
   organisation at boot (``scripts/skills_to_plugins.py``), still read if present;
3. **own**: ``config/plugins/*/skills``, the organisation's plugins;
4. **generated**: ``data/skills/generated``, drafts waiting for approval.

A copy replaces a shipped skill only with a **higher** version: installations
keep stale copies of the skills AION used to sync into ``config/skills``. A draft
never replaces an approved skill.

Skills of installed plugins (``src/plugins``) come last, as ``<plugin>__<skill>``;
they are read-only here.
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple

import frontmatter

from .runtime.profile_schema import OBSOLETE_SKILLS, is_system_skill

logger = logging.getLogger("aion.skills")

# Companion markdown files merged into skill_view body for package skills.
_SKILL_PACKAGE_COMPANIONS: Dict[str, tuple[str, ...]] = {}


class SkillRegistry:
    """Skills by name; see the module for the folders and which copy wins."""

    def __init__(
        self,
        curated_dir: str = "config/skills",
        curated_fallback_dir: str = "config_std/plugins",
        generated_dir: Optional[str] = None,
    ):
        self._root = Path(__file__).resolve().parent.parent
        self.curated_dir = self._root / curated_dir
        self.curated_fallback_dir = self._root / curated_fallback_dir
        gen = generated_dir or os.getenv(
            "AION_SKILL_GENERATED_DIR", "data/skills/generated"
        )
        self.generated_dir = self._root / gen
        self._skills: Dict[str, Dict[str, Any]] = {}
        self._dir_mtime: float = 0.0
        # Names hidden after a rename/delete: shipped copies (config_std) can't be removed.
        self.hidden_path = self.generated_dir.parent / "hidden_skills.json"
        self._hidden: set[str] = set()
        self.load_all()

    @property
    def own_dir(self) -> Path:
        """Plugins of the organisation: ``config/plugins``, next to the older
        ``config/skills``."""
        return self.curated_dir.parent / "plugins"

    def _compute_dirs_mtime(self) -> float:
        mtimes: List[float] = []
        for d in (
            self.curated_fallback_dir,
            self.curated_dir,
            self.own_dir,
            self.generated_dir,
        ):
            if not d.exists():
                continue
            try:
                mtimes.append(d.stat().st_mtime)
            except OSError:
                pass
            for f in d.rglob("*.md"):
                try:
                    mtimes.append(f.stat().st_mtime)
                except OSError:
                    pass
        # A skill removed from one of the organisation's plugins changes only this.
        mtimes += [p.stat().st_mtime for p in self.own_dir.glob("*/skills")]
        # Plugin files never change in place: the registry file is enough.
        from .plugins.store import registry_mtime

        mtimes.append(registry_mtime())
        return max(mtimes)

    def reload_if_stale(self, *, force: bool = False) -> None:
        current = self._compute_dirs_mtime()
        if force or current != self._dir_mtime:
            self.load_all()
            self._dir_mtime = current

    def _read_hidden(self) -> set[str]:
        try:
            data = json.loads(self.hidden_path.read_text(encoding="utf-8"))
            return {str(x) for x in data} if isinstance(data, list) else set()
        except (OSError, ValueError):
            return set()

    def _write_hidden(self, names: set[str]) -> None:
        self.hidden_path.parent.mkdir(parents=True, exist_ok=True)
        self.hidden_path.write_text(json.dumps(sorted(names)), encoding="utf-8")

    def hide(self, name: str) -> None:
        """Keep ``name`` out of the registry even if a copy is still on disk."""
        names = self._read_hidden()
        if name not in names:
            self._write_hidden(names | {name})
        self.load_all()

    def unhide(self, name: str) -> None:
        names = self._read_hidden()
        if name in names:
            self._write_hidden(names - {name})
            self.load_all()

    def load_all(self) -> None:
        self._hidden = self._read_hidden()
        self._skills.clear()
        self._load_dir(self.curated_fallback_dir, source="curated")
        self._load_dir(self.curated_dir, source="curated")
        self._load_dir(self.own_dir, source="curated")
        if self.generated_dir.exists():
            self._load_dir(self.generated_dir, source="generated")
        self._load_plugins()

    def _load_plugins(self) -> None:
        """Add the skills of installed plugins.

        Loaded last and always under ``<plugin>__<skill>``, whatever name the
        frontmatter claims: a plugin can never replace one of AION's protocols.
        """
        from .plugins import store
        from .plugins.manifest import parse_skill_text

        for slug, skill, file in store.skill_files():
            try:
                _, body = parse_skill_text(
                    file.read_text(encoding="utf-8-sig", errors="replace")
                )
            except OSError as e:
                logger.error("Plugin skill load failed %s: %s", file, e)
                continue
            meta = self._default_meta(slug)
            meta.update(
                title=skill.title,
                description=skill.description or skill.title,
                source="plugin",
            )
            self._skills[slug] = {"meta": meta, "body": body, "path": str(file)}
        self._dir_mtime = self._compute_dirs_mtime()

    def is_shipped(self, name: str) -> bool:
        """True when the copy in use is the one shipped with AION (read-only)."""
        path = (self._skills.get(name) or {}).get("path")
        return bool(path) and self._is_shipped_path(Path(path))

    def _is_shipped_path(self, path: Path) -> bool:
        return self.curated_fallback_dir.resolve() in path.resolve().parents

    def is_plugin_skill(self, name: str) -> bool:
        """True for a skill owned by an installed plugin (not editable)."""
        return ((self._skills.get(name) or {}).get("meta") or {}).get(
            "source"
        ) == "plugin"

    def _default_meta(self, stem: str) -> Dict[str, Any]:
        return {
            "name": stem,
            "description": stem.replace("_", " ").title(),
            "tags": [],
            "status": "verified",
            "source": "curated",
            "version": 1,
            "parent": None,
        }

    def _load_dir(self, d: Path, source: str) -> None:
        """Add the skills of ``d``; the module says which copy wins."""
        for slug, skill in self.read_dir(d, source):
            existing = self._skills.get(slug)
            if existing:
                old, new = existing["meta"], skill["meta"]
                current = int(old.get("version", 1))
                if current > new["version"]:
                    continue
                if current == new["version"] and self.is_shipped(slug):
                    continue
                if new["status"] == "draft" and old.get("status") != "draft":
                    continue
            self._skills[slug] = skill

    def read_dir(self, d: Path, source: str) -> Iterator[Tuple[str, Dict[str, Any]]]:
        """``(name, skill)`` of every skill file under ``d``, also when another
        one has the same name."""
        if not d.exists():
            return
        from .plugins.shipped import shipped_ids

        # Copies of shipped plugins made by the scripts of another version.
        copies = shipped_ids() if d == self.own_dir else frozenset()
        # Supporto per Skill Packages: cartelle con SKILL.md o file .md singoli
        for f in sorted(d.rglob("*.md")):
            # Se è in una sottocartella, deve chiamarsi SKILL.md o skill.md per essere la radice
            if f.parent != d and f.name.lower() not in ["skill.md", "index.md"]:
                continue
            top, *inner = f.relative_to(d).parts
            if d == self.own_dir and (
                top in copies
                or top.startswith(".")
                or inner[:1] == ["servers"]  # the code of a server, never a skill
            ):
                continue

            # Se è un file flat (es. docx.md) e sotto d esiste una cartella pacchetto
            # con lo stesso nome (es. docx/) contenente SKILL.md/skill.md, saltiamo il file flat
            if f.parent == d:
                pkg_dir = d / f.stem
                if pkg_dir.is_dir() and (
                    (pkg_dir / "SKILL.md").is_file() or (pkg_dir / "skill.md").is_file()
                ):
                    continue

            try:
                post = frontmatter.loads(f.read_text(encoding="utf-8"))
                meta_raw = dict(post.metadata) if post.metadata else {}
                body = post.content or ""
                # A package without a name is called like its folder.
                slug = meta_raw.get("name") or (
                    f.stem if f.parent == d else f.parent.name
                )
                # Runtime-managed skills (``SYSTEM_SKILLS``, e.g. ``delegation``)
                # come only from the shipped dir: a local or generated copy (old
                # admin edits, stale v1 files) is ignored and they cannot be
                # hidden, so delegation always runs on the shipped protocol.
                if is_system_skill(slug):
                    if d.resolve() != self.curated_fallback_dir.resolve():
                        continue
                elif slug in self._hidden or slug in OBSOLETE_SKILLS:
                    continue
                version = int(meta_raw.get("version", 1))
                base = self._default_meta(slug)
                base.update(
                    {
                        "name": slug,
                        "description": meta_raw.get("description", base["description"]),
                        "tags": meta_raw.get("tags") or [],
                        "status": meta_raw.get("status", "verified"),
                        "source": source,
                        "version": version,
                        "parent": meta_raw.get("parent"),
                    }
                )
                skill = {"meta": base, "body": body, "path": str(f)}
            except Exception as e:
                logger.error("Skill load failed %s: %s", f, e)
                continue
            yield slug, skill

    def skill_exists(self, name: str) -> bool:
        return name in self._skills

    def reload(self) -> None:
        self.load_all()

    def list_summaries(
        self,
        allowed_names: Optional[List[str]] = None,
        *,
        include_draft: bool = False,
    ) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for name, s in self._skills.items():
            meta = s["meta"]
            if not include_draft and meta.get("status") == "draft":
                continue
            if allowed_names is not None and name not in allowed_names:
                continue
            out.append(dict(meta))
        return out

    def get_skill_full(self, name: str) -> Optional[str]:
        s = self._skills.get(name)
        if not s:
            return None
        body = s["body"]
        companions = _SKILL_PACKAGE_COMPANIONS.get(name)
        if not companions:
            return body
        root = self.get_skill_package_root(name)
        if not root:
            return body
        parts: List[str] = [body]
        for filename in companions:
            path = root / filename
            if not path.is_file():
                fb = self.curated_fallback_dir / name / filename
                path = fb if fb.is_file() else path
            if not path.is_file():
                continue
            parts.append(f"\n\n---\n\n## Package reference: `{filename}`\n\n")
            parts.append(path.read_text(encoding="utf-8"))
        return "".join(parts)

    def get_skill(self, name: str) -> Optional[str]:
        """Alias retro-compatibile → body completo."""
        return self.get_skill_full(name)

    def get_meta(self, name: str) -> Optional[Dict[str, Any]]:
        s = self._skills.get(name)
        return dict(s["meta"]) if s else None

    def get_skill_path(self, name: str) -> Optional[Path]:
        """Filesystem path of the loaded skill markdown file."""
        s = self._skills.get(name)
        if not s:
            return None
        p = Path(s["path"])
        return p if p.is_file() else None

    def get_skill_package_root(self, name: str) -> Optional[Path]:
        """Directory root for a skill package (folder containing SKILL.md)."""
        p = self.get_skill_path(name)
        if not p:
            return None
        if p.name.lower() in ("skill.md", "index.md"):
            return p.parent
        return p.parent

    def get_skill_scripts_dir(self, name: str) -> Optional[Path]:
        """``<package>/scripts`` when present on disk.

        If the loaded skill path is a thin override under ``config/skills/`` (e.g. only
        an older ``SKILL.md``), fall back to the shipped package.
        A package replaced by a newer single-file skill (the document skills of
        older installations) keeps its scripts to itself.
        """
        path = self.get_skill_path(name)
        if self.is_shipped(name) and path and path.name == "SKILL.md":
            # Never the scripts of an older package with the same name.
            shipped = path.parent / "scripts"
            return shipped if shipped.is_dir() else None
        if path and path.name.lower() not in ("skill.md", "index.md"):
            old = self.curated_dir / name
            if (old / "SKILL.md").is_file() or (old / "skill.md").is_file():
                return None
        root = self.get_skill_package_root(name)
        if root:
            scripts = root / "scripts"
            if scripts.is_dir():
                return scripts
            # Flat package at config/skills/<name>/scripts when SKILL.md path was nested wrongly.
            canonical = self.curated_dir / name / "scripts"
            if canonical.is_dir():
                return canonical
        fallback_pkg = self.curated_fallback_dir / name
        fb_scripts = fallback_pkg / "scripts"
        if fb_scripts.is_dir():
            return fb_scripts
        return None

    def get_all_names(self) -> List[str]:
        return list(self._skills.keys())

    def delete_skill(self, name: str) -> bool:
        s = self._skills.get(name)
        if not s:
            return False
        path = Path(s["path"]).resolve()
        fallback = self.curated_fallback_dir.resolve()
        if fallback in path.parents:
            # Shipped skills stay on disk (config_std is synced from the repo); just hide them.
            self.hide(name)
            return True
        if self.own_dir.resolve() in path.parents:
            from .plugins import own

            own.remove_skill(self.own_dir, path)
        elif path.exists():
            path.unlink()
        self.load_all()
        if name in self._skills:  # a shipped copy is still on disk
            self.hide(name)
        return True

    def write_skill(self, name: str, text: str) -> Path:
        """Save a skill of the organisation and return its file.

        An existing one changes where it is; a new one gets a plugin of its own,
        and so does the approval or the edit of a learned skill, which leaves the
        folder of the drafts. The caller refuses shipped and installed skills.
        """
        from .plugins import own

        path = self.get_skill_path(name)
        if path and any(
            d.resolve() in path.resolve().parents
            for d in (self.curated_dir, self.own_dir)
        ):
            path.write_text(text, encoding="utf-8")
            self.load_all()
            return path
        learned = path if path and self._is_generated(path) else None
        pid = own.create(self.own_dir, own.display_name(name), "", {name: text})
        if learned:
            learned.unlink()
        self.load_all()
        return self.own_dir / pid / "skills" / own.skill_folder_name(name) / "SKILL.md"

    def _is_generated(self, path: Path) -> bool:
        return self.generated_dir.resolve() in path.resolve().parents

    def search(
        self,
        query: str,
        top_k: int = 5,
        *,
        allowed_names: Optional[List[str]] = None,
    ) -> List[Dict[str, Any]]:
        q = (query or "").lower()
        scored: List[tuple] = []
        for name, s in self._skills.items():
            if allowed_names is not None and name not in allowed_names:
                continue
            meta = s["meta"]
            if meta.get("status") == "draft":
                continue
            score = 0
            if q in name.lower():
                score += 3
            desc = (meta.get("description") or "").lower()
            if q in desc:
                score += 2
            for t in meta.get("tags") or []:
                if q in str(t).lower():
                    score += 1
            if score > 0:
                scored.append((score, dict(meta)))
        scored.sort(key=lambda x: -x[0])
        return [m for _, m in scored[:top_k]]


skill_registry = SkillRegistry()
