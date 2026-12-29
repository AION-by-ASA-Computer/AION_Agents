#!/usr/bin/env python3
"""Move the skills and the MCP servers of an installation into plugins.

Admins see only plugins, so every skill lives in one. Shipped skills are now in
``config_std/plugins``; this script takes care of what is left on an existing
installation, at every boot (``docker/backend-entrypoint.sh``) and upgrade
(``scripts/upgrade_core.py``), after ``retire_mcp_servers.py``:

- stale copies of skills AION ships are archived: the shipped text is in use;
- the organisation's own skills, approved learned ones included, become plugins in
  ``config/plugins`` (``src/plugins/own.py``). **Names do not change**, so agents
  and access rules keep working;
- the servers the organisation wrote itself (code in ``mcp_servers/<folder>``, entry in
  the registry) get their code in a plugin too, together with the skills of the same
  agent, or with the skill of the same name. **Nothing moves**: the registry entry
  and the code that runs stay where they are, the plugin holds a copy that
  ``sync_mcp_servers.py`` keeps equal. So it is in the backups, which leave
  ``mcp_servers/`` out, and going back to an older version needs nothing.

Skills and servers share a plugin only when exactly one and the same agent uses them and they
have the same rules, creator and private agents: assigning or allowing a plugin
gives all of it, so a wider group would give somebody more than before.

Left where they are: skills that already belong to a plugin (shipped with it once,
or named like an MCP server that is not converted with them), those a plugin rule
names, and packages that ``sync_proprietary_config.py`` writes again; servers without
code here (remote, ``npx``, ``uvx``), connectors of the catalog, uploads of the
Custom page (``mcp_servers/custom``, already in the backups) and servers AION once
shipped. They still work and show as plugins.

Each new plugin is read back and compared before the original goes to
``data/retired/``; an interrupted run is completed by the next one. When the
database or an agent cannot be read nothing changes.

``--undo`` puts the skills back in ``config/skills``: run it before going back to
AION 2.3.0 or older, which does not know ``config/plugins``.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

import frontmatter

ROOT = Path(__file__).resolve().parents[1]
# See retire_mcp_servers.py: siblings are imported by their own name.
for _p in (str(ROOT / "scripts"), str(ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from merge_mcp_registry_from_std import RETIRED_MCP_SLUGS  # noqa: E402
from retire_mcp_servers import (  # noqa: E402
    RETIRED_SERVERS,
    RETIRED_SKILLS_FILE,
    DbUsage,
    agent_skills,
    matches,
    new_archive,
    read_agents,
    read_db_usage,
    registry_files,
)
from src.mcp_connector_catalog import (  # noqa: E402
    load_mcp_connector_catalog,
    resolve_connector_row_for_mcp_server,
)
from src.mcp_custom.paths import CUSTOM_DIR_NAME, is_custom_config  # noqa: E402
from src.plugins import own  # noqa: E402
from src.plugins.servers import is_plugin_config  # noqa: E402
from src.plugins.shipped import SHIPPED_DIR, shipped_plugins  # noqa: E402
from src.skill_registry import SkillRegistry  # noqa: E402
from sync_mcp_servers import sync_own_servers  # noqa: E402

# Bigger folders hold data, not only code: they stay out of config/ and the backups.
MAX_CODE_BYTES = 50 * 1024 * 1024

Report = Dict[str, Any]


def _registry(root: Path) -> SkillRegistry:
    return SkillRegistry(
        curated_dir=str(root / "config" / "skills"),
        curated_fallback_dir=str(SHIPPED_DIR),
        generated_dir=str(root / "data" / "skills" / "generated"),
    )


def _units(reg: SkillRegistry, folder: Path) -> Dict[Path, Dict[str, Dict[str, Any]]]:
    """Skills of ``folder`` by what is moved as a whole: a ``.md`` file or a
    package folder, which may hold several."""
    out: Dict[Path, Dict[str, Dict[str, Any]]] = {}
    for name, skill in reg.read_dir(folder, "curated"):
        top = Path(skill["path"]).relative_to(folder).parts[0]
        out.setdefault(folder / top, {})[name] = skill
    return out


def _same(a: Dict[str, Any], b: Optional[Dict[str, Any]]) -> bool:
    """Same text and same data for the model (``source`` is only the folder)."""
    strip = lambda m: {k: v for k, v in m.items() if k != "source"}  # noqa: E731
    return bool(b) and a["body"] == b["body"] and strip(a["meta"]) == strip(b["meta"])


def _named(text: str, name: str) -> str:
    """``text`` with ``name`` in the frontmatter: the file name will be SKILL.md."""
    post = frontmatter.loads(text)
    if post.metadata.get("name"):
        return text
    if not post.metadata:
        return frontmatter.dumps(frontmatter.Post(post.content, name=name))
    post.metadata = {"name": name, **post.metadata}
    return frontmatter.dumps(post)


def _keep_out(root: Path, usage: DbUsage) -> Set[str]:
    """Skills that stay where they are (see the module)."""
    out: Set[str] = set()
    for p in shipped_plugins().values():
        out |= {*p["skills"], *p["internal_skills"]}
    for entries in registry_files(root).values():
        out |= set(entries)
    for rule in usage.plugin_rules:
        out |= {rule, rule.removesuffix("-skill")}
    packages = root / "config_proprietary" / "skills"
    if packages.is_dir():
        out |= {p.name for p in packages.iterdir()}
    return out


def _code_of(root: Path, entry: Dict[str, Any]) -> Optional[Path]:
    """Folder (or single file) of ``mcp_servers/`` a server is started from."""
    words = [str(w) for w in (entry.get("command"), *(entry.get("args") or [])) if w]
    for i, word in enumerate(words):
        word = word.replace("\\", "/")
        if i and words[i - 1] == "-m":
            first = word.split(".")[0]
        elif "/" in word or word.endswith(".py"):
            word = word.removeprefix("/app/").removeprefix("./")
            first = word.removeprefix("mcp_servers/").split("/")[0]
        else:
            continue
        code = root / "mcp_servers" / first
        if first not in ("", ".", "..", CUSTOM_DIR_NAME) and code.exists():
            return code
    return None


def _copyable(code: Path) -> bool:
    """False for folders with links (they may lead anywhere) or too big."""
    size = 0
    for folder, dirs, files in os.walk(code):
        dirs[:] = [d for d in dirs if d not in own.NOT_CODE]
        for path in (Path(folder) / n for n in (*dirs, *files)):
            if path.is_symlink():
                return False
            size += path.stat().st_size if path.is_file() else 0
        if size > MAX_CODE_BYTES:
            return False
    return not code.is_symlink()


def _own_servers(root: Path, usage: DbUsage, own_dir: Path) -> Dict[str, Path]:
    """``{slug: code}`` of the servers to put into a plugin (see the module)."""
    entries: Dict[str, Any] = {}
    for data in registry_files(root).values():
        entries.update(data)
    ours = set(RETIRED_SERVERS) | RETIRED_MCP_SLUGS
    for p in shipped_plugins().values():
        ours |= {*p["mcp_servers"], *p["always_on"]}
    ours |= {s for pid in own.plugins(own_dir) for s in own.mcp_servers(own_dir, pid)}
    # One that was extended in the panel is known by its id: moving it would change it.
    ours |= {
        str(own.extra(own_dir, pid).get("id") or "") for pid in own.plugins(own_dir)
    }
    ours |= usage.plugin_rules | {r.removesuffix("-mcp") for r in usage.plugin_rules}
    folders = {p.name for p in SHIPPED_DIR.glob("*/servers/*")}
    catalog = load_mcp_connector_catalog()
    out: Dict[str, Path] = {}
    for slug, entry in entries.items():
        if slug in ours or not isinstance(entry, dict):
            continue
        if is_custom_config(entry) or is_plugin_config(entry):
            continue
        if resolve_connector_row_for_mcp_server(slug, entry, catalog):
            continue
        code = _code_of(root, entry)
        if code and code.name not in folders:
            out[slug] = code
    return out


def convert(root: Path, usage: Optional[DbUsage], *, dry_run: bool = False) -> Report:
    """Move everything that can be moved.

    Returns ``plugins`` ({name: skills}), ``servers`` ({name: servers} of the plugins
    that have some), ``archived`` (stale copies) and ``left`` (skills and servers that
    could not be moved safely and stay as they are).
    """
    done: Report = {"plugins": {}, "servers": {}, "archived": [], "left": []}
    agents = read_agents(root) if usage is not None else None
    if usage is None or agents is None:
        return done
    reg = _registry(root)
    keep = _keep_out(root, usage)
    in_use = {n: Path(s["path"]).resolve() for n, s in reg._skills.items()}
    servers = _own_servers(root, usage, reg.own_dir)
    for slug in [s for s, code in servers.items() if not _copyable(code)]:
        print(f"[skills] server {slug}: folder with links or too big, not copied")
        done["left"].append(slug)
        del servers[slug]

    def key_of(users: List[str], marks: Optional[Set[str]], alone: str) -> tuple:
        """What must be equal to share a plugin; ``alone``: a key of its own."""
        return (users[0], tuple(sorted(marks or ()))) if len(users) == 1 else (alone,)

    server_keys: Dict[str, tuple] = {}
    for slug, code in servers.items():
        users = sorted(a for a, d in agents.items() if slug in _servers_of(d))
        key = key_of(users, usage.server_marks.get(slug), f"server:{slug}")
        # Servers started from the same folder go together, and with nothing else.
        same = [s for s, c in servers.items() if c == code]
        server_keys[slug] = key if len(same) == 1 else (f"code:{code.name}",)
        # The skill of the same name already shows as one plugin with the server: they
        # move together or, with different rules, only the code is copied.
        if slug in in_use and len(same) == 1:
            server_keys[slug] = (f"server:{slug}",)
            if usage.skill_marks.get(slug, set()) == usage.server_marks.get(
                slug, set()
            ):
                server_keys[slug] = (f"twin:{slug}",)
                keep.discard(slug)
    stale: List[Path] = []
    # Units to move, by what must be equal to share a plugin.
    groups: Dict[tuple, List[Tuple[Path, Dict[str, Dict[str, Any]]]]] = {}
    for folder in (reg.curated_dir, reg.generated_dir):
        for unit, declared in _units(reg, folder).items():
            if folder == reg.generated_dir and any(
                s["meta"]["status"] == "draft" for s in declared.values()
            ):
                continue  # not approved yet
            names = [
                n
                for n in declared
                if in_use.get(n) and unit.resolve() in (in_use[n], *in_use[n].parents)
            ]
            if not names:
                # Replaced by the shipped text or by a plugin of the organisation.
                replaced = all(
                    n in in_use
                    and (
                        reg._is_shipped_path(in_use[n])
                        or own.plugin_of(reg.own_dir, in_use[n])
                    )
                    for n in declared
                )
                if replaced and not keep & _packages(root, declared):
                    stale.append(unit)
                continue
            if keep & set(declared):
                continue
            users = sorted(
                slug
                for slug, data in agents.items()
                if any(matches(n, agent_skills(data)) for n in names)
            )
            key = (str(unit),)
            if len(names) == 1:
                key = key_of(users, usage.skill_marks.get(names[0]), str(unit))
                if server_keys.get(names[0]) == (f"twin:{names[0]}",):
                    key = server_keys[names[0]]
            groups.setdefault(key, []).append((unit, declared))

    server_groups: Dict[tuple, List[str]] = {}
    for slug, key in server_keys.items():
        server_groups.setdefault(key, []).append(slug)

    archive: Optional[Path] = None
    for key in [*groups, *(k for k in server_groups if k not in groups)]:
        units, slugs = groups.get(key, []), sorted(server_groups.get(key, []))
        skills = sorted(n for _, declared in units for n in declared)
        if not units:
            name, text = own.display_name(slugs[0]), ""
        elif len(units) > 1 or (slugs and slugs != skills):
            name = str(agents[key[0]].get("name") or own.display_name(key[0]))
            text = ", ".join(own.display_name(s) for s in skills)
        else:
            unit = units[0][0]
            name = own.display_name(skills[0] if len(skills) == 1 else unit.name)
            text = ""
        if dry_run:
            done["plugins"][name] = skills
            if slugs:
                done["servers"][name] = slugs
            continue
        try:
            pid = own.create(
                reg.own_dir,
                name,
                text,
                {
                    (u.name if u.is_dir() else next(iter(d))): u
                    if u.is_dir()
                    else _named(u.read_text(encoding="utf-8"), next(iter(d)))
                    for u, d in units
                },
                slugs,
                sorted({servers[s] for s in slugs}),
            )
        except (OSError, ValueError) as exc:
            print(f"[skills] {name} not moved: {exc}")
            done["left"] += skills + slugs
            continue
        written = _units(reg, reg.own_dir).get(reg.own_dir / pid, {})
        wanted = {n: s for _, declared in units for n, s in declared.items()}
        if set(written) != set(wanted) or not all(
            _same(s, written[n]) for n, s in wanted.items()
        ):
            shutil.rmtree(reg.own_dir / pid)
            done["left"] += skills + slugs
            continue
        done["plugins"][name] = skills
        if slugs:
            done["servers"][name] = slugs
        if units:
            archive = archive or new_archive(root)
        for unit, _ in units:
            _archive(root, unit, archive)
    if done["servers"] and not dry_run:
        sync_own_servers(root)  # remembers that the two copies are equal now
    done["archived"] = [u.stem for u in stale]
    if stale and not dry_run:
        archive = archive or new_archive(root)
        for unit in stale:
            _archive(root, unit, archive)
    return done


def _servers_of(agent: Dict[str, Any]) -> Set[str]:
    return {str(s) for s in agent.get("mcp_servers") or []}


def _packages(root: Path, names: Dict[str, Any]) -> Set[str]:
    """Those of ``names`` that the proprietary sync would write again."""
    folder = root / "config_proprietary" / "skills"
    return {n for n in names if (folder / n).is_dir()}


def _archive(root: Path, unit: Path, archive: Path) -> None:
    learned = "generated" in unit.parent.name
    dst = archive / ("learned" if learned else "skills") / unit.name
    dst.parent.mkdir(parents=True, exist_ok=True)
    # A file next to a package of the same name was never read: without the
    # package it would come back to life.
    twin = unit.with_name(f"{unit.name}.md")
    twin = twin if unit.is_dir() and twin.is_file() else None
    shutil.move(str(unit), str(dst))
    if twin:
        shutil.move(str(twin), str(dst.with_name(twin.name)))


def undo(root: Path, *, dry_run: bool = False) -> List[str]:
    """Put the skills of ``config/plugins`` back in ``config/skills`` with their
    current text, and the archived copies of AION's; the plugin folders go to
    ``data/retired``. Servers need nothing: they always ran from ``mcp_servers/``."""
    reg = _registry(root)
    out: List[str] = []
    archive: Optional[Path] = None
    for pid in own.plugins(reg.own_dir):
        blocked = False
        skills_dir = reg.own_dir / pid / "skills"
        for folder in sorted(skills_dir.iterdir()) if skills_dir.is_dir() else ():
            single = [f.name for f in folder.rglob("*")] == ["SKILL.md"]
            target = reg.curated_dir / (f"{folder.name}.md" if single else folder.name)
            if target.exists():
                print(f"[skills] {target.name} already exists: {pid} stays as it is")
                blocked = True
                continue
            out.append(folder.name)
            if dry_run:
                continue
            reg.curated_dir.mkdir(parents=True, exist_ok=True)
            if single:
                shutil.copy2(folder / "SKILL.md", target)
            else:
                shutil.copytree(folder, target)
        if not dry_run and not blocked:
            archive = archive or new_archive(root)
            (archive / "plugins").mkdir(exist_ok=True)
            shutil.move(str(reg.own_dir / pid), str(archive / "plugins" / pid))
    # An older version reads the skills of AION from config/skills: give back what
    # was archived there. Never the organisation's: they may have been deleted since.
    ours = {p.parent.name for p in SHIPPED_DIR.glob("*/skills/*/SKILL.md")}
    ours |= set(json.loads(RETIRED_SKILLS_FILE.read_text(encoding="utf-8")))
    seen: Set[str] = set()
    for old in sorted((root / "data/retired").glob("*/skills/*"), reverse=True):
        target = reg.curated_dir / old.name
        if old.stem not in ours or old.name in seen or target.exists():
            continue
        seen.add(old.name)
        out.append(old.stem)
        if not dry_run:
            reg.curated_dir.mkdir(parents=True, exist_ok=True)
            (shutil.copytree if old.is_dir() else shutil.copy2)(old, target)
    return out


async def main() -> None:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("--dry-run", action="store_true", help="only say what would change")
    ap.add_argument("--undo", action="store_true", help="back to config/skills")
    args = ap.parse_args()
    # AION_DB_URL may be set only in the .env file; its path is relative to the root.
    import src.aion_env  # noqa: F401

    os.chdir(ROOT)
    if args.undo:
        print(
            f"[skills] back in config/skills: {', '.join(undo(ROOT, dry_run=args.dry_run)) or 'none'}"
        )
        return
    done = convert(ROOT, await read_db_usage(), dry_run=args.dry_run)
    for name, skills in done["plugins"].items():
        parts = [*skills, *(f"{s} (server)" for s in done["servers"].get(name, ()))]
        print(f"[skills] plugin '{name}': {', '.join(parts)}")
    if done["archived"]:
        print(f"[skills] old copies archived: {', '.join(done['archived'])}")
    if done["left"]:
        print(f"[skills] left where they are: {', '.join(done['left'])}")


if __name__ == "__main__":
    asyncio.run(main())
