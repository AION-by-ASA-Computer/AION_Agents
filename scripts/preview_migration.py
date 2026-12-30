#!/usr/bin/env python3
"""Say what this version will do to an installation at its first start.

Nothing is changed: the configuration and the database are copied to a temporary
folder, and the steps of ``docker/backend-entrypoint.sh`` that touch agents, skills
and servers run there, with the same code. What they did is then printed.

Run by ``install.sh upgrade --preview`` in a container of the new image, with the
folders of the installation mounted read-only; also ``python
scripts/preview_migration.py`` in a clone.
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import os
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Set

ROOT = Path(__file__).resolve().parents[1]
# See retire_mcp_servers.py: siblings are imported by their own name.
for _p in (str(ROOT / "scripts"), str(ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from merge_mcp_registry_from_std import merge_mcp_registry_from_std  # noqa: E402
from retire_mcp_servers import (  # noqa: E402
    agent_skills,
    protect,
    read_agents,
    read_db_usage,
    registry_files,
    retire,
)
from skills_to_plugins import convert  # noqa: E402
from src.plugins.own import NOT_CODE  # noqa: E402
from src.runtime.profile_layout import migrate_flat_profiles  # noqa: E402
from sync_config import sync_config  # noqa: E402
from sync_mcp_servers import sync_mcp_servers  # noqa: E402


def copy_installation(root: Path, to: Path) -> None:
    """Copy what the steps read; documents of agents and uploads are not needed."""
    # Folders of agent documents: big and never touched.
    skip = shutil.ignore_patterns(*NOT_CODE, "docs", "derived")
    for name in ("config", "config_std", "config_proprietary"):
        if (root / name).is_dir():
            shutil.copytree(
                root / name, to / name, ignore=skip, ignore_dangling_symlinks=True
            )
    if (root / "mcp_servers").is_dir():
        # Links stay links: the conversion must see them.
        shutil.copytree(
            root / "mcp_servers",
            to / "mcp_servers",
            symlinks=True,
            ignore=shutil.ignore_patterns(*NOT_CODE, "custom"),
        )
    data = root / "data"
    (to / "data").mkdir()
    if (data / "skills").is_dir():
        shutil.copytree(data / "skills", to / "data" / "skills")
    for file in ("mcp_registry.local.yaml", "aion.db", "aion.db-wal"):
        if (data / file).is_file():
            shutil.copy2(data / file, to / "data" / file)


def _state(root: Path) -> Dict[str, Any]:
    """Skills and servers of every agent, and the servers of the registry."""
    agents = read_agents(root) or {}
    return {
        "agents": {
            slug: (
                agent_skills(d),
                {str(s) for s in d.get("mcp_servers") or []},
            )
            for slug, d in agents.items()
        },
        "servers": {s for data in registry_files(root).values() for s in data},
    }


async def rehearse(work: Path) -> Dict[str, Any]:
    """Run the steps on the copy ``work``. Returns what each one did."""
    before = _state(work)
    usage = await read_db_usage()
    with contextlib.redirect_stdout(io.StringIO()):
        migrate_flat_profiles(work / "config" / "profiles")
        kept = protect(work)
        sync_config(force=True, root=work)
        sync_mcp_servers(force=True, root=work)
        merge_mcp_registry_from_std(root=work)
        retired = retire(work, usage)
        moved = convert(work, usage)
    return {
        "before": before,
        "after": _state(work),
        "protected": kept,
        "retired": retired,
        "moved": moved,
        "database": usage is not None,
    }


def report(result: Dict[str, Any]) -> List[str]:
    """The result in words, for an administrator."""
    before, after = result["before"], result["after"]
    moved, retired = result["moved"], result["retired"]
    out: List[str] = []

    def section(title: str, lines: List[str]) -> None:
        out.extend(["", title, *(f"  - {x}" for x in lines or ["nothing"])])

    def names(items: Set[str]) -> str:
        return ", ".join(sorted(items))

    if not result["database"]:
        out.append(
            "WARNING: the database cannot be read, so use is unknown: nothing would be "
            "removed or turned into a plugin."
        )
    section(
        "Becomes a plugin (names, agents and permissions do not change)",
        [
            f"{name}: "
            + ", ".join(
                [*skills, *(f"{s} (server)" for s in moved["servers"].get(name, ()))]
            )
            for name, skills in moved["plugins"].items()
        ],
    )
    section(
        "Agents kept as they are, because they use a server this version drops",
        [f"{a}: {', '.join(s)}" for a, s in result["protected"].items()],
    )
    changed = []
    for slug, (skills, servers) in sorted(before["agents"].items()):
        if slug not in after["agents"]:
            continue
        new_skills, new_servers = after["agents"][slug]
        lost = [
            f"{what} {names(old - new)}"
            for what, old, new in (
                ("skills", skills, new_skills),
                ("servers", servers, new_servers),
            )
            if old - new
        ]
        if lost:
            changed.append(f"{slug}: no longer has {'; '.join(lost)}")
    section("AION's agents replaced by their new version, with fewer parts", changed)
    section(
        "Removed, because nobody uses it (a copy goes to data/retired)",
        [
            f"{what}: {names(items)}"
            for what, items in (
                ("servers", before["servers"] - after["servers"]),
                ("agents", set(before["agents"]) - set(after["agents"])),
                ("skills", set(retired["skills"])),
            )
            if items
        ],
    )
    section(
        "Stays as it is",
        [
            f"{what}: {names(set(items))}"
            for what, items in (
                ("servers no longer shipped but in use", retired["kept"]),
                ("could not be moved, still works", moved["left"]),
            )
            if items
        ],
    )
    return out


async def main() -> int:
    from dotenv import load_dotenv

    load_dotenv(ROOT / ".env")
    # Keys saved from the admin panel win, as at the real start.
    load_dotenv(ROOT / "data" / "runtime.env", override=True)
    with tempfile.TemporaryDirectory(prefix="aion-preview-") as tmp:
        work = Path(tmp)
        copy_installation(ROOT, work)
        # The copy is opened, never the database in use.
        url = os.getenv("AION_DB_URL") or "sqlite"
        if url.startswith("sqlite"):
            file = (work / "data" / "aion.db").as_posix()
            os.environ["AION_DB_URL"] = f"sqlite+aiosqlite:///{file}"
        result = await rehearse(work)
        from src.data.engine import init_engine

        await init_engine().dispose()  # or Windows cannot delete the copy
    print("What this version will do at its first start. Nothing has been changed.")
    print("\n".join(report(result)))
    return 0 if result["database"] else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
