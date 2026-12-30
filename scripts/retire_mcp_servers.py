#!/usr/bin/env python3
"""Take the MCP servers AION no longer ships away from existing installations.

New installations never get them: they are gone from ``config_std``. An existing
one still has them in ``config/`` (never overwritten by the sync), so this script
runs at every boot (``docker/backend-entrypoint.sh``) and upgrade
(``scripts/upgrade_core.py``), after agents and registry were synchronised:

- a retired server **nobody uses** leaves the registry;
- a retired skill nobody uses, with a text AION once shipped, leaves
  ``config/skills`` (a changed one is the customer's and stays);
- a leftover copy of a text that is not a skill any more (``OBSOLETE_SKILLS``)
  leaves ``config/skills`` in any case, because it is never loaded;
- a retired server **in use** stays as it is and keeps working: its code is in the
  local ``mcp_servers/`` folder, which the sync never prunes.

"In use" means: the admin changed its registry entry, a user saved credentials for
it, or an agent has it. The only agents that do not count are the shipped ones that
were retired together with these servers, when nobody ever touched or used them:
those are taken away too.

A second mode, ``--protect``, runs **before** the agents are synchronised. The sync
replaces a shipped agent nobody edited with its new version; when the new version
lacks a server this installation really uses, the agent (and so the server) would
be lost without notice. Such an agent is marked as edited: the sync leaves it alone.

Whatever is taken away is moved to ``data/retired/``, never deleted. When the
database cannot be read nothing changes, because usage is unknown.
"""

from __future__ import annotations

import argparse
import asyncio
import fnmatch
import hashlib
import json
import os
import shutil
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

import yaml

ROOT = Path(__file__).resolve().parents[1]
# The sibling script is imported by its own name: a package called ``scripts``
# installed in the environment would hide this folder.
for _p in (str(ROOT / "scripts"), str(ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from src.mcp_registry_io import load_registry_file  # noqa: E402
from src.runtime.profile_schema import OBSOLETE_SKILLS  # noqa: E402
from src.runtime.profile_sync_state import (  # noqa: E402
    file_sha256,
    load_profile_sync_state,
    save_profile_sync_state,
    should_preserve_profile_on_force,
)

# Last shipped entry of each server: a different one was changed by the admin.
RETIRED_SERVERS: Dict[str, Dict[str, Any]] = {
    "prometheus": {"command": "python", "args": ["-u", "prometheus/server.py"]},
    "grafana": {"command": "python", "args": ["-u", "grafana/server.py"]},
    "code": {"command": "python", "args": ["-u", "code_executor/server.py"]},
    "mssql": {
        "command": "npx",
        "args": ["--quiet", "-y", "@piyapat/mssql-mcp-server"],
        "env": {
            "MSSQL_SERVER": "${AION_USER_MSSQL__MSSQL_SERVER}",
            "MSSQL_PORT": "${AION_USER_MSSQL__MSSQL_PORT}",
            "MSSQL_DATABASE": "${AION_USER_MSSQL__MSSQL_DATABASE}",
            "MSSQL_USER": "${AION_USER_MSSQL__MSSQL_USER}",
            "MSSQL_PASSWORD": "${AION_USER_MSSQL__MSSQL_PASSWORD}",
            "MSSQL_ENCRYPT": "false",
            "MSSQL_TRUST_SERVER_CERTIFICATE": "true",
            "NODE_TLS_REJECT_UNAUTHORIZED": "0",
        },
    },
    "plane": {
        "command": "uvx",
        "args": ["--from", "plane-mcp-server==0.2.9", "plane-mcp-server", "stdio"],
        "env": {
            "PLANE_API_KEY": "${PLANE_API_KEY}",
            "PLANE_WORKSPACE_SLUG": "${PLANE_WORKSPACE_SLUG}",
            "PLANE_BASE_URL": "${PLANE_BASE_URL}",
            "PLANE_USE_LEGACY_ISSUES_ENDPOINT": "${PLANE_USE_LEGACY_ISSUES_ENDPOINT}",
        },
    },
}

# Where the servers of AION read their address: ``config/default.yaml``, written by
# hand because AION never shipped it. Without it they cannot work. ``code`` needs no
# address and is not here on purpose: the shipped agents that had it run Python with
# ``session_sandbox``, so nothing is lost with their new version.
ADDRESS_KEYS = {"prometheus": ("prometheus", "api_url"), "grafana": ("grafana", "url")}

# Agents that exist only for one server: while it is set up here (key in the .env,
# credentials of a user, entry changed by the admin) the agent stays, even if nobody
# has chatted with it yet. AION never wrote that key by itself.
AGENT_FOR = {"plane_assistant": "plane"}
KEY_OF = {"plane": "PLANE_API_KEY"}

# Shipped agents built around those servers, and one nobody used.
RETIRED_AGENTS = (
    "mcp_integration_advisor",
    "infra_sre",
    "graphic_designer",
    "mysql_metadata_assistant",
    "postgres_metadata_assistant",
    "plane_assistant",
)

# Every text AION ever shipped of the skills it no longer ships: ``{name: [sha256]}``.
RETIRED_SKILLS_FILE = ROOT / "config_std" / "retired_skills.json"


def text_sha256(raw: bytes) -> str:
    """Hash of a skill file, whatever its line endings."""
    return hashlib.sha256(raw.replace(b"\r\n", b"\n").strip()).hexdigest()


def matches(name: str, wanted: Set[str]) -> bool:
    """True when ``wanted`` (names of an agent, also ``sql_*``) covers ``name``."""
    return any(fnmatch.fnmatchcase(name, w) for w in wanted)


@dataclass
class DbUsage:
    """What the database says about servers, skills and agents."""

    servers: Set[str] = field(default_factory=set)
    skills: Set[str] = field(default_factory=set)
    agents: Set[str] = field(default_factory=set)
    # Who a skill is allowed or denied to, who created it, which private agents
    # have it: skills with different marks never share a plugin
    # (scripts/skills_to_plugins.py).
    skill_marks: Dict[str, Set[str]] = field(default_factory=dict)
    # The same for servers.
    server_marks: Dict[str, Set[str]] = field(default_factory=dict)
    # Plugin ids some rule names.
    plugin_rules: Set[str] = field(default_factory=set)

    def mark(self, skill: str, value: str) -> None:
        self.skill_marks.setdefault(skill, set()).add(value)

    def mark_server(self, slug: str, value: str) -> None:
        self.server_marks.setdefault(slug, set()).add(value)


async def read_db_usage() -> Optional[DbUsage]:
    """Usage found in the database; ``None`` when it cannot be read."""
    from sqlalchemy import inspect, text

    from src.data.engine import _default_db_url, init_engine

    url = _default_db_url()
    # Opening a missing SQLite file would create an empty one.
    if url.startswith("sqlite") and not Path(url.split("///")[-1]).is_file():
        return None
    # The agent of new chats is in use even before anybody chats with it.
    out = DbUsage(agents={(os.getenv("AION_DEFAULT_PROFILE") or "").strip()})
    try:
        async with init_engine().connect() as conn:
            columns: Dict[str, Set[str]] = await conn.run_sync(
                lambda c: {
                    t: {col["name"] for col in inspect(c).get_columns(t)}
                    for t in inspect(c).get_table_names()
                }
            )
            if "conversations" not in columns:
                return None

            async def values(sql: str) -> List[str]:
                return [str(r[0]) for r in await conn.execute(text(sql)) if r[0]]

            # Table and column names come from the schema itself.
            for table, cols in columns.items():
                for col in cols & {"profile_slug", "default_profile_slug"}:
                    out.agents.update(
                        await values(f'SELECT DISTINCT {col} FROM "{table}"')
                    )
            if "access_grants" in columns:
                out.agents.update(
                    await values(
                        "SELECT DISTINCT resource_id FROM access_grants "
                        "WHERE resource_type = 'profile'"
                    )
                )
                rules = await conn.execute(
                    text(
                        "SELECT resource_type, resource_id, subject_type, subject_id, "
                        "action FROM access_grants "
                        "WHERE resource_type IN ('skill', 'mcp_server', 'plugin')"
                    )
                )
                for kind, rid, who, sid, action in rules:
                    if kind == "plugin":
                        out.plugin_rules.add(str(rid))
                    elif kind == "mcp_server":
                        out.mark_server(str(rid), f"{action}:{who}:{sid}")
                    else:
                        out.skills.add(str(rid))
                        out.mark(str(rid), f"{action}:{who}:{sid}")
            # Creators may manage what they made. Super-admins manage everything, so
            # who of them created a skill makes no difference.
            admins: Set[str] = set()
            if "roles" in columns.get("users", set()):
                admins = {
                    str(uid)
                    for uid, roles in await conn.execute(
                        text("SELECT id, roles FROM users")
                    )
                    if '"admin"'
                    in (roles if isinstance(roles, str) else json.dumps(roles))
                }
            if "managed_resources" in columns:
                owners = await conn.execute(
                    text(
                        "SELECT resource_id, created_by FROM managed_resources "
                        "WHERE resource_type = 'skill'"
                    )
                )
                for rid, who in owners:
                    if str(who) not in admins:
                        out.mark(str(rid), f"by:{who}")
            if "user_mcp_credentials" in columns:
                out.servers.update(
                    await values(
                        "SELECT DISTINCT server_slug FROM user_mcp_credentials"
                    )
                )
            if "user_profiles" in columns:  # private agents
                private = await conn.execute(
                    text(
                        "SELECT slug, skills_json, mcp_servers_json FROM user_profiles"
                    )
                )
                for slug, raw, raw_servers in private:
                    for server in json.loads(raw_servers or "[]") or []:
                        out.servers.add(str(server))
                        out.mark_server(str(server), f"private:{slug}")
                    for skill in json.loads(raw or "[]") or []:
                        out.skills.add(str(skill))
                        out.mark(str(skill), f"private:{slug}")
    except Exception as exc:  # any doubt means "do not touch anything"
        print(f"[retire] database not readable, nothing changes: {exc}")
        return None
    return out


def _agent_files(profiles: Path) -> Dict[str, Path]:
    """YAML of every agent by slug, in its folder or in the older flat layout."""
    out = {p.stem: p for p in profiles.glob("*.yaml")}
    out.update(
        {p.stem: p for p in profiles.glob("*/*.yaml") if p.stem == p.parent.name}
    )
    return out


def read_agents(root: Path) -> Optional[Dict[str, Dict[str, Any]]]:
    """Content of every agent by slug; ``None`` when one cannot be read, because
    it may use anything."""
    content: Dict[str, Dict[str, Any]] = {}
    for slug, path in _agent_files(root / "config" / "profiles").items():
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8"))
        except (OSError, yaml.YAMLError) as exc:
            print(f"[retire] {path.name} not readable, nothing changes: {exc}")
            return None
        content[slug] = data if isinstance(data, dict) else {}
    return content


def agent_skills(data: Dict[str, Any]) -> Set[str]:
    """Skills an agent names, patterns included."""
    return {
        str(s) for key in ("skills", "critical_skills") for s in data.get(key) or []
    }


def _customised(slug: str, entry: Any) -> bool:
    """True when the admin changed how the server is started."""
    shipped = RETIRED_SERVERS[slug]
    return not isinstance(entry, dict) or any(
        (entry.get(k) or None) != (shipped.get(k) or None)
        for k in ("command", "args", "env")
    )


def new_archive(root: Path) -> Path:
    """Folder of this run under ``data/retired``."""
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")
    archive = root / "data" / "retired" / stamp
    archive.mkdir(parents=True, exist_ok=True)
    return archive


def _move(src: Path, archive: Path, rel: str) -> None:
    dst = archive / rel
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(src), str(dst))


def registry_files(root: Path) -> Dict[Path, Dict[str, Any]]:
    """Content of the registries of this installation that exist."""
    return {
        p: load_registry_file(str(p))
        for p in (
            root / "config" / "mcp_registry.yaml",
            root / "config" / "mcp_registry.local.yaml",
            root / "data" / "mcp_registry.local.yaml",
        )
        if p.is_file()
    }


def _configured(root: Path) -> Set[str]:
    """Retired servers that have an address, so they work."""
    from src.config import resolve_env_placeholders

    file = root / "config" / "default.yaml"
    if not file.is_file():
        return set()
    try:
        data = resolve_env_placeholders(yaml.safe_load(file.read_text("utf-8")))
    except (OSError, ValueError, yaml.YAMLError):
        return set(ADDRESS_KEYS)  # unknown: better to keep them
    out = set()
    for slug, (section, key) in ADDRESS_KEYS.items():
        part = data.get(section) if isinstance(data, dict) else None
        address = part.get(key) if isinstance(part, dict) else None
        # An unset variable stays as written: ``${GRAFANA_URL}``.
        if address and not str(address).startswith("${"):
            out.add(slug)
    return out


def protect(root: Path, *, dry_run: bool = False) -> Dict[str, List[str]]:
    """Keep from the sync the shipped agents that would lose a server in use.

    Returns ``{agent: servers}``. In use means: added here by somebody (the e-mail
    connector), or retired but with an address or a start command of its own."""
    from merge_mcp_registry_from_std import RETIRED_MCP_SLUGS

    config = root / "config"
    entries = [(s, e) for d in registry_files(root).values() for s, e in d.items()]
    shipped = set(load_registry_file(str(root / "config_std" / "mcp_registry.yaml")))
    configured = _configured(root)
    in_use = {
        s
        for s, entry in entries
        if s not in shipped | RETIRED_MCP_SLUGS
        and (s not in RETIRED_SERVERS or s in configured or _customised(s, entry))
    }
    state = load_profile_sync_state(config)
    kept: Dict[str, List[str]] = {}
    for slug, path in _agent_files(config / "profiles").items():
        template = root / "config_std" / "profiles" / f"{slug}.yaml"
        key = f"profiles/{slug}.yaml"
        # ``dict(state)``: the check may write in it.
        if (
            not template.is_file()
            or (should_preserve_profile_on_force(path, template, dict(state), key)[0])
        ):
            continue
        try:
            now, new = (
                yaml.safe_load(p.read_text(encoding="utf-8")) or {}
                for p in (path, template)
            )
        except (OSError, yaml.YAMLError):
            continue  # an unreadable agent is better replaced
        lost = set(now.get("mcp_servers") or []) - set(new.get("mcp_servers") or [])
        if lost & in_use:
            kept[slug] = sorted(lost & in_use)
            state.pop(key, None)  # no baseline: an edited agent
    if kept and not dry_run:
        save_profile_sync_state(state, config)
    return kept


def retire(
    root: Path, usage: Optional[DbUsage], *, dry_run: bool = False
) -> Dict[str, List[str]]:
    """Take away what is unused. Returns ``{removed, agents, skills, kept}``."""
    done: Dict[str, List[str]] = {"removed": [], "agents": [], "skills": [], "kept": []}
    config = root / "config"
    registries = registry_files(root)
    present = {s for data in registries.values() for s in RETIRED_SERVERS if s in data}
    agents = _agent_files(config / "profiles")
    skill_dir = config / "skills"
    if usage is None:
        done["kept"] = sorted(present)
        return done

    content = read_agents(root)
    if content is None:
        done["kept"] = sorted(present)
        return done

    state = load_profile_sync_state(config)
    set_up = {
        s
        for s in present
        if s in usage.servers
        or (s in KEY_OF and (os.getenv(KEY_OF[s]) or "").strip())
        or any(_customised(s, data[s]) for data in registries.values() if s in data)
    }
    called = {str(s) for d in content.values() for s in d.get("subagents") or []}
    # Exactly as shipped, no document attached, never used, assigned or delegated to.
    gone = [
        slug
        for slug in RETIRED_AGENTS
        if slug in agents
        and not (root / "config_std" / "profiles" / f"{slug}.yaml").exists()
        and state.get(f"profiles/{slug}.yaml") == file_sha256(agents[slug])
        and slug not in usage.agents
        and slug not in called
        and AGENT_FOR.get(slug) not in set_up
    ]
    left = [d for slug, d in content.items() if slug not in gone]
    used_servers = usage.servers | {
        str(s) for d in left for s in d.get("mcp_servers") or []
    }
    used_skills = usage.skills.union(*(agent_skills(d) for d in left))

    for slug in sorted(present):
        busy = slug in used_servers or slug in set_up
        done["kept" if busy else "removed"].append(slug)
    done["agents"] = gone
    done["skills"] = [
        s
        for s, known in json.loads(
            RETIRED_SKILLS_FILE.read_text(encoding="utf-8")
        ).items()
        if s not in OBSOLETE_SKILLS
        and (skill_dir / f"{s}.md").is_file()
        and not matches(s, used_skills)
        and text_sha256((skill_dir / f"{s}.md").read_bytes()) in known
    ]
    done["skills"] += [
        s for s in sorted(OBSOLETE_SKILLS) if (skill_dir / f"{s}.md").is_file()
    ]
    if dry_run or not (done["removed"] or gone or done["skills"]):
        return done

    archive = new_archive(root)
    if done["removed"]:
        from merge_mcp_registry_from_std import _write_registry

        for path, data in registries.items():
            out = {s: data.pop(s) for s in done["removed"] if s in data}
            if out:
                _write_registry(archive / path.parent.name / path.name, out)
                _write_registry(path, data)
    for slug in gone:
        path = agents[slug]
        nested = path.parent.name == slug
        _move(path.parent if nested else path, archive, f"profiles/{slug}")
        state.pop(f"profiles/{slug}.yaml", None)
    if gone:
        save_profile_sync_state(state, config)
    for slug in done["skills"]:
        _move(skill_dir / f"{slug}.md", archive, f"skills/{slug}.md")
    return done


async def main() -> None:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("--dry-run", action="store_true", help="only say what would change")
    ap.add_argument(
        "--protect",
        action="store_true",
        help="before the sync: keep the shipped agents that use a server on its way out",
    )
    args = ap.parse_args()
    # AION_DB_URL may be set only in the .env file; its path is relative to the root.
    import src.aion_env  # noqa: F401

    os.chdir(ROOT)
    if args.protect:
        for slug, servers in protect(ROOT, dry_run=args.dry_run).items():
            print(
                f"[retire] agent {slug} stays as it is, it uses: {', '.join(servers)}"
            )
        return
    done = retire(ROOT, await read_db_usage(), dry_run=args.dry_run)
    verb = "would remove" if args.dry_run else "removed"
    for key, what in (
        ("removed", "MCP servers no longer shipped and not used"),
        ("agents", "agents no longer shipped and never used"),
        ("skills", "skills no longer shipped and not used"),
    ):
        if done[key]:
            print(f"[retire] {verb} {what}: {', '.join(done[key])}")
    if done["kept"]:
        print(
            "[retire] no longer shipped but still in use here, left as they are: "
            f"{', '.join(done['kept'])}"
        )


if __name__ == "__main__":
    asyncio.run(main())
