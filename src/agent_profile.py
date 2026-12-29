import logging
import os
import re
import shutil
import yaml
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Any, Optional, Iterator

from .runtime import profile_layout

logger = logging.getLogger("aion.agent_profile")

# A profile slug is the YAML file stem (and the name of the agent folder,
# ``config/profiles/<slug>/<slug>.yaml``, see src/runtime/profile_layout.py).
# The loader skips any file whose stem does
# not match this pattern (see _iter_profile_yaml_files), so it is also the only
# shape a slug may take when the admin API writes a profile to disk.
_PROFILE_STEM_RE = re.compile(r"^[a-z0-9_]+$")
# Runs of characters that cannot appear in a slug; collapsed to one "_".
_PROFILE_SLUG_INVALID_RUN_RE = re.compile(r"[^a-z0-9]+")


class InvalidProfileSlugError(ValueError):
    """Raised when a profile slug is not a bare, safe file stem (path traversal guard)."""


def normalize_profile_slug(raw: str) -> str:
    """Turn a user-supplied profile name/slug into a canonical, filesystem-safe slug.

    Used by the admin API when a profile is created or saved, so display names
    such as ``"Qualità & Rischi"`` become ``"qualita_rischi"`` instead of a file
    the loader would silently skip (or a path outside the profiles directory).
    Accents are transliterated, every run of characters outside ``[a-z0-9]``
    becomes a single ``_`` and leading/trailing ``_`` are stripped.

    Idempotent on valid slugs (``normalize_profile_slug("aion_std") == "aion_std"``),
    so re-saving an existing profile keeps its file name.

    Returns an empty string when nothing usable is left (e.g. ``"../"`` or ``"???"``);
    callers must reject that.
    """
    import unicodedata

    # NFKD splits "à" into "a" + combining accent; dropping non-ASCII keeps the base letter.
    ascii_text = (
        unicodedata.normalize("NFKD", raw or "")
        .encode("ascii", "ignore")
        .decode("ascii")
    )
    return _PROFILE_SLUG_INVALID_RUN_RE.sub("_", ascii_text.lower()).strip("_")


from .runtime.profile_schema import (
    ProfileSchema,
    ProfileValidationIssue,
    ProfileValidationReport,
    validate_profile_references,
)
from .runtime.skill_alias import resolve_skill_alias  # noqa: F401 — P2.4
from .skill_registry import skill_registry


class ProfileNotFoundError(ValueError):
    """Raised when profile slug cannot be resolved (no silent fallback)."""

    def __init__(self, profile_name: str, available_slugs: List[str]):
        self.profile_name = profile_name
        self.available_slugs = list(available_slugs)
        msg = (
            f"Profile '{profile_name}' not found. "
            f"Available slugs: {', '.join(available_slugs) or '(none)'}"
        )
        super().__init__(msg)


def _legacy_name_lookup_enabled() -> bool:
    return os.getenv("AION_PROFILE_LEGACY_NAME_LOOKUP", "0").lower() in (
        "1",
        "true",
        "yes",
    )


def _profile_hot_reload_enabled() -> bool:
    return os.getenv("AION_PROFILE_HOT_RELOAD", "0").lower() in ("1", "true", "yes")


def _repo_root() -> Path:
    return Path(__file__).parent.parent


def _resolve_profiles_path(raw: str) -> Path:
    base = Path(raw)
    return base if base.is_absolute() else _repo_root() / base


def profiles_std_path() -> Path:
    """Synced standard profiles (``config/profiles`` by default)."""
    return _resolve_profiles_path(os.getenv("AION_PROFILES_STD_DIR", "config/profiles"))


def profiles_write_path() -> Path:
    """Writable overlay; defaults to std path when ``AION_PROFILES_WRITE_DIR`` is unset."""
    override = (os.getenv("AION_PROFILES_WRITE_DIR") or "").strip()
    if override:
        return _resolve_profiles_path(override)
    return profiles_std_path()


def profiles_template_path() -> Path:
    """Git-tracked templates used to detect local customizations."""
    return _resolve_profiles_path(
        os.getenv("AION_PROFILES_TEMPLATE_DIR", "config_std/profiles")
    )


def _iter_profile_yaml_files(directory: Path) -> Iterator[Path]:
    """Profile YAML files of ``directory``: ``<slug>/<slug>.yaml`` (agent folder)
    or legacy flat ``<slug>.yaml``; the folder copy wins for the same slug."""
    for _slug, file in profile_layout.iter_profile_files(directory):
        stem_low = file.stem.lower()
        if stem_low.endswith("_old") or " copy" in stem_low:
            logger.warning("Skipping non-canonical profile file: %s", file.name)
            continue
        if not _PROFILE_STEM_RE.match(stem_low):
            logger.warning(
                "Skipping profile with invalid slug characters: %s (use [a-z0-9_])",
                file.name,
            )
            continue
        yield file


def _yaml_files_differ(a: Path, b: Path) -> bool:
    if not a.is_file() or not b.is_file():
        return True
    try:
        return a.read_bytes() != b.read_bytes()
    except OSError:
        return True


def migrate_profiles_to_write_dir(*, dry_run: bool = False) -> int:
    """Copy customized ``config/profiles`` YAML into the writable overlay (one-time safe).

    Copies when the runtime file differs from ``config_std/profiles`` and the overlay
    does not already contain that slug. Returns the number of files copied.
    """
    std_dir = profiles_std_path()
    write_dir = profiles_write_path()
    template_dir = profiles_template_path()
    if write_dir.resolve() == std_dir.resolve():
        return 0
    copied = 0
    if not dry_run:
        write_dir.mkdir(parents=True, exist_ok=True)
    for src in _iter_profile_yaml_files(std_dir):
        slug = src.stem.lower()
        if profile_layout.existing_yaml_path(write_dir, slug):
            continue
        dest = profile_layout.nested_yaml_path(write_dir, slug)
        template = template_dir / src.name
        if template.is_file() and not _yaml_files_differ(src, template):
            continue
        if dry_run:
            copied += 1
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dest)
        logger.info("Migrated profile overlay: %s -> %s", src, dest)
        copied += 1
    return copied


# Full inlined bodies when AION_SKILL_SYSTEM_PROMPT_MODE=index unless overridden per profile.
DEFAULT_CRITICAL_SKILL_NAMES = frozenset({"core_protocol", "artifact_protocol"})

# Always inlined for every profile (global golden rules, thinking contract, anti-loop).
ALWAYS_CRITICAL_SKILL_NAMES = frozenset({"core_protocol"})

_WARNED_FULL_SKILL_MODE = False


def _substitute_datetime_placeholders(text: str, now: datetime | None = None) -> str:
    """Replace AION date/time placeholders so Haystack Jinja2 does not treat them as template vars."""
    if now is None:
        now = datetime.now()
    text = text.replace("{{current_date}}", now.strftime("%Y-%m-%d"))
    text = text.replace("{{current_time}}", now.strftime("%H:%M:%S"))
    return text


class AgentProfile:
    def __init__(
        self,
        name: str,
        description: str,
        instructions: str,
        skills: List[str],
        mcp_servers: List[str] = None,
        slug: Optional[str] = None,
        critical_skills: Optional[List[str]] = None,
        native_tool_groups: Optional[List[str]] = None,
        max_agent_steps: Optional[int] = None,
        subagents: Optional[List[str]] = None,
        llm_provider: Optional[str] = None,
        reasoning_level: Optional[str] = None,
        cite_original_sources: bool = True,
    ):
        self.name = name
        self.description = description
        self.instructions = instructions
        self.skills = skills
        self.mcp_servers = mcp_servers or []
        self.native_tool_groups = list(native_tool_groups or [])
        self.slug = slug or name.replace(" ", "_").lower()
        self.critical_skills = critical_skills
        self.max_agent_steps = max_agent_steps
        # Profile slugs this profile may delegate to (``delegate_to_agent``).
        self.subagents = list(subagents or [])
        # LLM defaults of the profile (provider slug, off|min|medium|max):
        # applied by chat-ui on selection and as fallback by the backend when a
        # turn specifies nothing (src/runtime/profile_llm.py). None = system default.
        self.llm_provider = llm_provider
        self.reasoning_level = reasoning_level
        self.cite_original_sources = bool(cite_original_sources)

    def _system_skill_names(self) -> List[str]:
        """Runtime-managed skills this profile gets, derived from its other keys.

        Today only ``delegation``: added when the profile has sub-agents (it
        drives the ``delegate_to_agent`` tool) and the skill file is installed.
        Admins never list it themselves; see ``SYSTEM_SKILLS`` in
        ``src/runtime/profile_schema.py``.
        """
        from .runtime.profile_schema import DELEGATION_SKILL

        if self.subagents and skill_registry.skill_exists(DELEGATION_SKILL):
            return [DELEGATION_SKILL]
        return []

    def resolved_skills(self) -> List[str]:
        """Skills active for this profile: glob patterns (e.g. 'sql_*') expanded
        against the registry, plus the runtime-managed system skills.

        System skills listed (or matched by a glob) in the profile are skipped
        and only re-added by ``_system_skill_names``, so e.g. ``delegation`` is
        active exactly when the profile has sub-agents. Used by the system
        prompt and by the ``skill_view`` profile gate.
        """
        import fnmatch

        from .runtime.profile_schema import is_system_skill

        all_names = skill_registry.get_all_names()
        out: List[str] = []
        seen = set()
        for item in self.skills or []:
            if "*" in item or "?" in item:
                for match in sorted(fnmatch.filter(all_names, item)):
                    if match not in seen and not is_system_skill(match):
                        seen.add(match)
                        out.append(match)
            else:
                if item not in seen and not is_system_skill(item):
                    seen.add(item)
                    out.append(item)
        for name in self._system_skill_names():
            if name not in seen:
                seen.add(name)
                out.append(name)
        return out

    def _resolved_critical_skill_names(self) -> frozenset:
        import fnmatch

        all_names = skill_registry.get_all_names()
        if self.critical_skills is None:
            base = DEFAULT_CRITICAL_SKILL_NAMES
        else:
            base_set = set()
            for item in self.critical_skills or []:
                if "*" in item or "?" in item:
                    base_set.update(fnmatch.filter(all_names, item))
                else:
                    base_set.add(item)
            base = frozenset(base_set)
        # System skills (e.g. ``delegation``) are always inlined in full: they
        # are short and the model must see them to use the feature at all.
        return (
            ALWAYS_CRITICAL_SKILL_NAMES | base | frozenset(self._system_skill_names())
        )

    def generate_system_prompt(
        self,
        user_id: str = "default",
        *,
        provider: str = "",
        model_id: str = "",
    ) -> str:
        """System prompt: istruzioni + skill (index o full legacy) + opz. MEMORY/USER."""
        skill_registry.reload_if_stale()

        mode = os.getenv("AION_SKILL_SYSTEM_PROMPT_MODE", "index").lower()
        global _WARNED_FULL_SKILL_MODE
        if mode == "full" and not _WARNED_FULL_SKILL_MODE:
            import logging

            _WARNED_FULL_SKILL_MODE = True
            logging.getLogger("aion.agent_profile").warning(
                "AION_SKILL_SYSTEM_PROMPT_MODE=full inlines every profile skill in the system "
                "prompt; use 'index' + critical_skills for smaller prompts."
            )

        parts = [f"# Role: {self.name}", self.instructions]

        try:
            from .runtime.system_prompt import assemble_model_prompt_section

            model_extra = assemble_model_prompt_section(
                provider=provider, model_id=model_id
            )
            if model_extra:
                parts.append(model_extra)
        except Exception:
            pass

        try:
            from .mcp_manager import mcp_manager
            from .runtime.mcp_tooling_prompt import build_mcp_tooling_prompt_section

            from .runtime.tool_exposure import resident_mcp_servers

            mcp_extra = build_mcp_tooling_prompt_section(
                resident_mcp_servers(self.mcp_servers),
                mcp_manager.get_server_config,
            )
            if mcp_extra:
                parts.append(mcp_extra)
        except Exception:
            pass

        active_skills = self.resolved_skills()

        if mode == "full":
            parts.append("\n## Skills and rules")
            for skill_name in active_skills:
                actual_name = resolve_skill_alias(skill_name)

                body = skill_registry.get_skill_full(actual_name)
                if body:
                    parts.append(body)
        else:
            critical_skills = self._resolved_critical_skill_names()

            # 1. Critical full content (core_protocol always; see ALWAYS_CRITICAL_SKILL_NAMES)
            inlined_critical: set[str] = set()
            for skill_name in active_skills:
                if skill_name in critical_skills:
                    actual_name = resolve_skill_alias(skill_name)

                    body = skill_registry.get_skill_full(actual_name)
                    if body:
                        # Display it as 'artifact_protocol' to the agent for consistency
                        display_name = (
                            "artifact_protocol"
                            if skill_name == "artifact_protocol"
                            else skill_name
                        )
                        parts.append(f"\n### Protocol rules ({display_name})\n{body}")
                        inlined_critical.add(skill_name)

            for skill_name in sorted(critical_skills - inlined_critical):
                if skill_name not in active_skills:
                    body = skill_registry.get_skill_full(skill_name)
                    if body:
                        parts.append(f"\n### Protocol rules ({skill_name})\n{body}")
                        inlined_critical.add(skill_name)

            # 2. Others as summaries
            other_skills = [s for s in active_skills if s not in critical_skills]
            summaries = skill_registry.list_summaries(allowed_names=other_skills)
            if summaries:
                parts.append("\n## Other available skills")
                parts.append(
                    "Skills below are index-only. **Required** before code, office documents "
                    "(.docx/.pdf/.xlsx/.pptx), or specialized tasks: "
                    "1) `skill_search` on skills_hub with a relevant query; "
                    "2) `skill_view` with the exact skill slug. "
                    "Do not improvise workflows when a listed skill applies."
                )
                for s in summaries:
                    tags = ", ".join(s.get("tags") or []) or "—"
                    parts.append(
                        f"- **`{s['name']}`** ({tags}): {s.get('description', '')}"
                    )

        try:
            from .runtime.tool_exposure import deferred_prompt_section

            deferred = deferred_prompt_section(self)
            if deferred:
                parts.append(deferred)
        except Exception:
            pass

        if os.getenv("AION_SOUL_MEMORY_USER_SPLIT", "0").lower() in (
            "1",
            "true",
            "yes",
        ):
            from .memory.memory_files import ProfileMemoryBundle

            snap = ProfileMemoryBundle(self.slug, user_id).snapshot()
            if snap.get("soul"):
                parts.insert(0, snap["soul"])
            if snap.get("memory"):
                parts.append(f"## OPERATIONAL MEMORY (agent)\n{snap['memory']}")
            if snap.get("user"):
                parts.append(f"## USER PREFERENCES\n{snap['user']}")

        # 3. Final enforcement instructions (at the bottom to avoid being forgotten)
        # if "doc_extractor" in self.slug:
        #     parts.append(
        #         "\n## REGOLA MANDATORIA DI OUTPUT\n"
        #         "1. Puoi includere brevi messaggi di testo per informare l'utente sull'avanzamento (es. 'Sto leggendo il file...', 'Cerco il contratto nel database...').\n"
        #         "2. Il risultato finale DEVE essere un blocco di codice JSON racchiuso in ```json ... ```.\n"
        #         "3. Non aggiungere commenti discorsivi DOPO il blocco JSON."
        #     )

        return _substitute_datetime_placeholders("\n\n".join(parts))


class ProfileManager:
    """Load profiles from std dir + optional writable overlay (overlay wins per slug)."""

    def __init__(self, profiles_dir: str | None = None):
        if profiles_dir is not None:
            self.std_path = (
                Path(profiles_dir)
                if Path(profiles_dir).is_absolute()
                else _repo_root() / profiles_dir
            )
            self.write_path = self.std_path
        else:
            self.std_path = profiles_std_path()
            self.write_path = profiles_write_path()
        # Admin API writes here (backward-compatible alias).
        self.base_path = self.write_path
        self._profiles: Dict[str, AgentProfile] = {}
        self._by_slug: Dict[str, AgentProfile] = {}
        # Private profiles of end users (DB table ``user_profiles``), kept in
        # memory so every ``get_profile(slug)`` call site works for them too.
        # Filled by ``src.access.private_profiles``; never touched by
        # ``load_all`` (file reloads) and never listed by ``list_profiles``
        # (global catalogue). Ownership is enforced by ``src.access.policy``.
        self._private: Dict[str, AgentProfile] = {}
        self._private_owner: Dict[str, str] = {}
        self._dir_mtime: float = 0.0
        if profiles_dir is None:
            # Runtime dirs only (tests pass their own dir and keep flat files):
            # move legacy flat ``<slug>.yaml`` into the per-agent folder layout.
            for directory in self._profile_dirs():
                profile_layout.migrate_flat_profiles(directory)
        migrate_profiles_to_write_dir()
        self.load_all()

    # --- private profiles overlay (access control, Phase 3) -------------------

    def replace_private_profiles(self, entries: List[tuple]) -> None:
        """Replace the whole overlay with ``[(AgentProfile, owner_user_id)]``."""
        self._private = {p.slug: p for p, _ in entries}
        self._private_owner = {p.slug: owner for p, owner in entries}

    def put_private_profile(self, profile: AgentProfile, owner_user_id: str) -> None:
        """Add or replace one private profile (after a create / update)."""
        self._private[profile.slug] = profile
        self._private_owner[profile.slug] = owner_user_id

    def drop_private_profile(self, slug: str) -> None:
        """Forget a deleted private profile."""
        self._private.pop(slug, None)
        self._private_owner.pop(slug, None)

    def drop_private_profiles_of(self, owner_user_id: str) -> None:
        """Forget every private profile of a deleted user."""
        for slug in [s for s, o in self._private_owner.items() if o == owner_user_id]:
            self.drop_private_profile(slug)

    def private_profile_owner(self, slug: str) -> Optional[str]:
        """``users.id`` of the owner, ``None`` when ``slug`` is not private."""
        return self._private_owner.get((slug or "").strip().lower())

    def _profile_dirs(self) -> List[Path]:
        if self.write_path.resolve() == self.std_path.resolve():
            return [self.std_path]
        return [self.std_path, self.write_path]

    @staticmethod
    def _contained_yaml_path(directory: Path, slug: str, *, flat: bool = False) -> Path:
        """Return ``<directory>/<slug>/<slug>.yaml`` (agent folder layout) or, with
        ``flat``, the legacy ``<directory>/<slug>.yaml``, after checking it cannot
        escape ``directory``.

        Two independent checks (defence in depth against path traversal, CodeQL
        ``py/path-injection``): the slug must be a canonical stem, and the
        resolved path must still live directly inside the resolved directory.
        The returned path is the resolved (real) one.

        Raises:
            InvalidProfileSlugError: slug is not ``[a-z0-9_]+`` or resolves outside.
        """
        if not isinstance(slug, str) or not _PROFILE_STEM_RE.match(slug):
            raise InvalidProfileSlugError(f"Invalid profile slug: {slug!r}")
        base = os.path.realpath(directory)
        parts = [f"{slug}.yaml"] if flat else [slug, f"{slug}.yaml"]
        candidate = os.path.realpath(os.path.join(base, *parts))
        if not candidate.startswith(base + os.sep):
            raise InvalidProfileSlugError(f"Invalid profile slug: {slug!r}")
        return Path(candidate)

    def profile_yaml_path(self, slug: str, *, for_write: bool = False) -> Path:
        """Path of the YAML file backing profile ``slug``.

        ``for_write`` returns the location in the writable overlay, always in
        the agent folder layout (a legacy flat file of that slug is moved into
        the folder first, so there is never a stale second copy). Otherwise the
        overlay copy wins when present, falling back to the std directory; in
        each directory the folder copy wins over a flat file.

        Raises:
            InvalidProfileSlugError: ``slug`` is not a safe file stem (see
                :meth:`_contained_yaml_path`). Admin endpoints map it to HTTP 400.
        """
        overlay = self._contained_yaml_path(self.write_path, slug)
        if for_write:
            if not overlay.is_file():
                profile_layout.migrate_one(self.write_path, slug)
            return overlay
        for directory in (self.write_path, self.std_path):
            for flat in (False, True):
                path = self._contained_yaml_path(directory, slug, flat=flat)
                if path.is_file():
                    return path
        return self._contained_yaml_path(self.std_path, slug)

    def agent_folder(self, slug: str) -> Path:
        """Folder of agent ``slug`` in the writable dir (YAML, documents, SOUL).

        Raises:
            InvalidProfileSlugError: ``slug`` is not a safe file stem.
        """
        if not isinstance(slug, str) or not _PROFILE_STEM_RE.match(slug):
            raise InvalidProfileSlugError(f"Invalid profile slug: {slug!r}")
        return profile_layout.agent_folder(self.write_path, slug)

    def _compute_dir_mtime(self) -> float:
        mtimes: List[float] = []
        for directory in self._profile_dirs():
            if not directory.exists():
                continue
            try:
                mtimes.append(directory.stat().st_mtime)
            except OSError:
                continue
            # Folder layout: a save rewrites <slug>/<slug>.yaml, which changes
            # neither the parent dir mtime nor the set of top-level entries.
            for _slug, file in profile_layout.iter_profile_files(directory):
                try:
                    mtimes.append(file.stat().st_mtime)
                except OSError:
                    continue
        return max(mtimes) if mtimes else 0.0

    def invalidate(self) -> None:
        self._dir_mtime = 0.0

    def load_all_if_stale(self, *, force: bool = False) -> None:
        if force:
            self.load_all()
            return
        current = self._compute_dir_mtime()
        if current != self._dir_mtime:
            self.load_all()

    def _load_profile_file(self, file: Path) -> Optional[AgentProfile]:
        stem_low = file.stem.lower()
        with open(file, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
        try:
            schema = ProfileSchema.from_yaml_dict(data, stem_low)
        except Exception as exc:
            logger.error("Invalid profile %s: %s", file.name, exc)
            return None
        return AgentProfile(
            name=schema.name,
            description=schema.description,
            instructions=schema.instructions,
            skills=schema.skills,
            mcp_servers=schema.mcp_servers,
            slug=stem_low,
            critical_skills=schema.critical_skills,
            native_tool_groups=schema.native_tool_groups,
            max_agent_steps=schema.max_agent_steps,
            subagents=schema.subagents,
            llm_provider=schema.llm_provider,
            reasoning_level=schema.reasoning_level,
            cite_original_sources=schema.cite_original_sources,
        )

    def load_all(self):
        self._profiles.clear()
        self._by_slug.clear()
        for directory in self._profile_dirs():
            for file in _iter_profile_yaml_files(directory):
                profile = self._load_profile_file(file)
                if not profile:
                    continue
                self._profiles[profile.name] = profile
                self._by_slug[profile.slug] = profile
        self._dir_mtime = self._compute_dir_mtime()

    def validate_all(self) -> ProfileValidationReport:
        from .mcp_manager import mcp_manager

        report = ProfileValidationReport()
        files_by_slug: Dict[str, Path] = {}
        for directory in self._profile_dirs():
            for file in _iter_profile_yaml_files(directory):
                files_by_slug[file.stem.lower()] = file
        for stem_low, file in files_by_slug.items():
            try:
                with open(file, "r", encoding="utf-8") as f:
                    data = yaml.safe_load(f) or {}
                schema = ProfileSchema.from_yaml_dict(data, stem_low)
            except Exception as exc:
                report.issues.append(
                    ProfileValidationIssue(stem_low, "error", str(exc))
                )
                continue
            ref_report = validate_profile_references(
                schema,
                stem_low,
                skill_exists=skill_registry.skill_exists,
                server_exists=mcp_manager.server_exists,
                profile_exists=lambda s: s in files_by_slug,
            )
            report.merge(ref_report)
        return report

    def get_profile(self, name: str) -> Optional[AgentProfile]:
        if not name:
            return None
        key = name.strip().lower()
        if key in self._by_slug:
            return self._by_slug[key]
        if key in self._private:
            return self._private[key]
        if _legacy_name_lookup_enabled():
            if name in self._profiles:
                return self._profiles[name]
            norm = name.replace(" ", "_").lower()
            if norm in self._by_slug:
                return self._by_slug[norm]
            for p in self._profiles.values():
                if p.name.replace(" ", "_").lower() == norm:
                    return p
        return None

    def resolve_profile(self, profile_name: str) -> AgentProfile:
        """Canonical slug resolution with optional AION_DEFAULT_PROFILE fallback."""
        self.load_all_if_stale(force=_profile_hot_reload_enabled())
        profile = self.get_profile(profile_name)
        if not profile:
            default_slug = (os.getenv("AION_DEFAULT_PROFILE") or "aion_std").strip()
            if default_slug and default_slug != profile_name:
                profile = self.get_profile(default_slug)
        if not profile:
            raise ProfileNotFoundError(
                profile_name,
                sorted(self._by_slug.keys()),
            )
        return profile

    def delete_profile(self, name: str) -> bool:
        p = self.get_profile(name)
        if not p:
            return False
        removed = False
        # Every copy of the YAML (folder + legacy flat, overlay + std dir). The
        # agent folder itself is removed only when empty: dataset links are
        # removed by the admin endpoint (datasets themselves stay, plan §6.9).
        seen: set = set()
        for directory in self._profile_dirs():
            for flat in (False, True):
                path = self._contained_yaml_path(directory, p.slug, flat=flat)
                key = os.path.normcase(str(path))
                if key in seen or not path.is_file():
                    continue
                seen.add(key)
                try:
                    path.unlink()
                    removed = True
                except OSError as exc:
                    logger.warning("Could not delete profile file %s: %s", path, exc)
            profile_layout.remove_empty_folder(
                profile_layout.agent_folder(directory, p.slug)
            )
        self.load_all()
        return removed

    def list_profiles(self) -> List[Dict[str, Any]]:
        return [
            {
                "name": p.name,
                "description": p.description,
                "slug": p.slug,
                "skills": p.skills,
                "mcp_servers": p.mcp_servers,
                "native_tool_groups": list(
                    getattr(p, "native_tool_groups", None) or []
                ),
                "critical_skills": list(getattr(p, "critical_skills", None) or []),
                "subagents": list(getattr(p, "subagents", None) or []),
                # LLM defaults chat-ui applies when the profile is selected.
                "llm_provider": getattr(p, "llm_provider", None),
                "reasoning_level": getattr(p, "reasoning_level", None),
                "cite_original_sources": bool(
                    getattr(p, "cite_original_sources", True)
                ),
            }
            for p in self._profiles.values()
        ]


profile_manager = ProfileManager()
