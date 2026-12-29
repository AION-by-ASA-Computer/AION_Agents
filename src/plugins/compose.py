"""Plugins assembled in the admin panel.

An admin can create a plugin out of parts that are already installed, change what
is in it, and add new skills and servers from inside a plugin. Called by
``src/api/admin_plugins.py``, by the skill editor (``src/api/admin.py``) and at the
end of the upload of a custom server (``src/mcp_custom/install.py``).

Rules:

- every skill and server has a home in exactly one plugin. A plugin made here
  **links** the parts of the others, which stay where they are: one server can be in
  "Sales" and in "Purchasing";
- what is created or imported from inside a plugin has its home there. Taken out,
  it gets a plugin of its own, named after it: nothing is ever left without one;
- installed plugins and older servers are extended without touching their files, by
  a folder of ``config/plugins`` that names them (``id`` in ``own``);
- agents that had the whole plugin follow its changes (``install._update_agents``);
- ``.mcp.json`` of the folder follows the servers of the plugin.
"""

from __future__ import annotations

import logging
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from . import catalog, install, own, store
from .security import secret_free
from .catalog import Plugin
from .errors import PluginError
from .servers import is_plugin_config, server_slugs

logger = logging.getLogger("aion.plugins.compose")

MAX_NAME = 120
MAX_TEXT = 1000


def _root() -> Path:
    from src.skill_registry import skill_registry

    return skill_registry.own_dir


def _registry() -> Dict[str, Dict[str, Any]]:
    from src.mcp_manager import mcp_manager

    mcp_manager.load_registry()
    return mcp_manager._registry


def find(plugin_id: str) -> Plugin:
    """A plugin of the catalog; ``plugin_not_found`` otherwise."""
    for p in catalog.plugin_catalog():
        if p.id == plugin_id:
            return p
    raise PluginError("plugin_not_found", f"no plugin {plugin_id!r}")


def target(plugin_id: str) -> Plugin:
    """The plugin to add something to. Those shipped with AION are refused: their
    content is decided by AION, but it can be linked in another plugin."""
    p = find(plugin_id)
    if p.kind == "builtin":
        raise PluginError("plugin_builtin", "plugins included in AION cannot change")
    return p


def _parts(p: Plugin) -> install.Parts:
    return set(p.skills), set(p.mcp_servers)


def linked_by(
    skills: Iterable[str], slugs: Iterable[str], besides: str = ""
) -> List[str]:
    """Names of the plugins that link one of these parts."""
    s, m = set(skills), set(slugs)
    return [
        p.name
        for p in catalog.plugin_catalog()
        if p.id != besides
        and (s & set(p.linked_skills) or m & set(p.linked_mcp_servers))
    ]


def ensure_not_linked(
    skills: Iterable[str] = (), slugs: Iterable[str] = (), besides: str = ""
) -> None:
    """``plugin_linked`` when another plugin would lose one of these parts."""
    names = linked_by(skills, slugs, besides)
    if names:
        raise PluginError(
            "plugin_linked", f"also in: {', '.join(names)}", plugins=names
        )


def _folder(p: Plugin) -> str:
    """Folder that holds what the organisation puts in ``p``; made when missing."""
    if p.folder:
        return p.folder
    return own.create(_root(), p.name, p.description, {}, more={"id": p.id})


def _definition(slug: str) -> Dict[str, Any]:
    """A server in the Claude format. No value of its environment is written, only
    the names: the registry may hold secrets, this file is made to be shared."""
    cfg = _registry().get(slug) or {}
    if is_plugin_config(cfg):
        pid = str(cfg["aion_plugin"].get("plugin") or "")
        content = store.loaded_or_none(pid) if pid in store.records() else None
        found = server_slugs(pid, content).get(slug) if content else None
        if found:
            # As its author wrote it, minus literal ``env`` and header values.
            return secret_free(found.raw)
    url = cfg.get("remote_url") or cfg.get("url")
    if url:
        return {"type": "http", "url": str(url)}
    out: Dict[str, Any] = {
        "command": str(cfg.get("command") or ""),
        "args": [str(a) for a in cfg.get("args") or []],
    }
    if cfg.get("env"):
        out["env"] = {k: f"${{{k}}}" for k in cfg["env"]}
    return out


async def follow(before: Plugin, *, agents: bool = True) -> Plugin:
    """Bring everything in line after the content of a plugin changed: its
    ``.mcp.json``, the agents that had all of it, permissions and caches."""
    after = find(before.id)
    if after.folder:
        # The servers of an installed plugin are in its own ``.mcp.json``.
        slugs = [s for s in after.mcp_servers if s not in after.fixed_mcp_servers]
        own.declare_servers(
            _root(),
            after.folder,
            {s: _definition(s) for s in slugs},
            before.mcp_servers,
        )
    others = [
        _parts(p)
        for p in catalog.plugin_catalog()
        if p.id != before.id and not p.parts <= before.parts
    ]
    if agents:
        await install._update_agents(_parts(before), _parts(after), others)
    await install._refresh_runtime(())
    return after


def _check_text(name: str, description: str) -> tuple[str, str]:
    name = " ".join(name.split())[:MAX_NAME]
    if not name:
        raise PluginError("plugin_invalid", "choose a name")
    return name, " ".join(description.split())[:MAX_TEXT]


def _check_parts(skills: Iterable[str], slugs: Iterable[str]) -> None:
    """Only parts of a plugin of this installation can be linked."""
    items = catalog.plugin_catalog()
    known = {part for p in items for part in p.parts}
    wanted = {("skills", s) for s in skills} | {("mcp_servers", s) for s in slugs}
    unknown = sorted(i for _, i in wanted - known)
    if unknown:
        raise PluginError("plugin_invalid", f"not installed: {', '.join(unknown)}")


async def create(
    name: str,
    description: str,
    skills: List[str],
    mcp_servers: List[str],
    *,
    actor: str,
) -> str:
    """New plugin made of installed parts; it may start empty. Returns its id."""
    async with install._change_lock:
        name, description = _check_text(name, description)
        _check_parts(skills, mcp_servers)
        links = {
            "skills": list(dict.fromkeys(skills)),
            "mcp_servers": list(dict.fromkeys(mcp_servers)),
        }
        folder = own.create(_root(), name, description, {}, more={"linked": links})
        made = next(p for p in catalog.plugin_catalog() if p.folder == folder)
        await follow(made)
        await install._audit(actor, "plugin.create", made.id, {"name": name, **links})
        return made.id


def _detach_skill(folder: str, skill: str) -> None:
    """Give a skill of plugin ``folder`` a plugin of its own."""
    from src.skill_registry import skill_registry

    path = skill_registry.get_skill_path(skill)
    if path is None or own.plugin_of(_root(), path) != folder:
        raise PluginError("skill_not_found", f"no skill {skill!r}")
    own.create(_root(), own.display_name(skill), "", {skill: path.parent})
    own.remove_skill(_root(), path)


def _code_folder(slug: str) -> Optional[str]:
    """Folder of ``mcp_servers/`` a server is started from."""
    for arg in (_registry().get(slug) or {}).get("args") or []:
        head, sep, _ = str(arg).replace("\\", "/").partition("/")
        if sep and head not in ("", ".", "..", "custom"):
            return head
    return None


def _detach_server(folder: str, slug: str) -> None:
    """A server leaves plugin ``folder``: it shows by itself again, and the copy of
    its code (``sync_own_servers``) goes with it."""
    root = _root()
    rest = [s for s in own.mcp_servers(root, folder) if s != slug]
    name = _code_folder(slug)
    code = root / folder / "servers" / name if name else None
    if code and code.is_dir():
        own.create(root, own.display_name(slug), "", {}, [slug], [code])
        if all(_code_folder(s) != name for s in rest):
            shutil.rmtree(code)
    own.save_extra(root, folder, mcp_servers=rest)


async def update(
    plugin_id: str,
    *,
    name: Optional[str],
    description: Optional[str],
    skills: List[str],
    mcp_servers: List[str],
    actor: str,
) -> None:
    """Set the content of a plugin to these parts, and its name if it is one of the
    organisation's. The parts it was installed with always stay."""
    async with install._change_lock:
        before = target(plugin_id)
        _check_parts(skills, mcp_servers)
        want_s = list(dict.fromkeys([*before.fixed_skills, *skills]))
        want_m = list(dict.fromkeys([*before.fixed_mcp_servers, *mcp_servers]))
        text = None
        if before.kind == "skill" and before.folder and name is not None:
            text = _check_text(name, description or "")
        same = want_s == list(before.skills) and want_m == list(before.mcp_servers)
        if same and text is None:
            return
        root, folder = _root(), _folder(before)
        if text:
            own.save_manifest(root, folder, *text)

        home_s, home_m = set(before.fixed_skills), set(before.fixed_mcp_servers)
        for pid in before.children:
            # Its settings and credentials are one thing: it leaves as a whole,
            # and the parts still wanted here are linked.
            child = catalog.installed_plugin(pid)
            parts = _parts(child) if child else (set(), set())
            if parts[0] <= set(want_s) and parts[1] <= set(want_m):
                home_s |= parts[0]
                home_m |= parts[1]
            else:
                record = dict(store.record(pid))
                record.pop("parent", None)
                store.save(pid, record)
        inside = own.mcp_servers(root, folder)
        # Links first: detaching the last skill must not delete the folder.
        links = own.linked(root, folder) or {"skills": [], "mcp_servers": []}
        own.save_extra(root, folder, linked=links)
        for slug in before.home_mcp_servers:
            if slug in inside:
                if slug in want_m:
                    home_m.add(slug)
                else:
                    _detach_server(folder, slug)
        from src.skill_registry import skill_registry

        for skill in before.home_skills:
            path = skill_registry.get_skill_path(skill)
            if skill in home_s or not path or own.plugin_of(root, path) != folder:
                continue
            if skill in want_s:
                home_s.add(skill)
            else:
                _detach_skill(folder, skill)
        own.save_extra(
            root,
            folder,
            linked={
                "skills": [s for s in want_s if s not in home_s],
                "mcp_servers": [s for s in want_m if s not in home_m],
            },
        )
        skill_registry.reload()
        after = await follow(before)
        await install._audit(
            actor,
            "plugin.compose",
            plugin_id,
            {
                "name": after.name,
                "skills": list(after.skills),
                "mcp_servers": list(after.mcp_servers),
            },
        )


async def add_skill(
    plugin_id: str, name: str, text: str, *, actor: str, agents: bool = True
) -> None:
    """Write a new skill inside a plugin.

    ``agents`` False leaves the agents as they are: putting instructions into
    them needs the permission to manage agents."""
    from src.skill_registry import skill_registry

    async with install._change_lock:
        before = target(plugin_id)
        # Two skills with one name would hide each other.
        if skill_registry.skill_exists(name):
            raise PluginError("skill_exists", f"a skill named {name!r} already exists")
        file = (
            _root()
            / _folder(before)
            / "skills"
            / own.skill_folder_name(name)
            / "SKILL.md"
        )
        if file.exists():
            raise PluginError("skill_exists", f"a skill named {name!r} already exists")
        file.parent.mkdir(parents=True)
        file.write_text(text, encoding="utf-8")
        skill_registry.reload()
        await follow(before, agents=agents)
        await install._audit(actor, "plugin.add_skill", plugin_id, {"skill": name})


async def add_server(
    plugin_id: str, slug: str, *, actor: str, new: bool = True
) -> None:
    """Put a server just added to the registry inside a plugin. One that was
    already there (``new=False``: a new version) keeps its home and is linked."""
    async with install._change_lock:
        before = target(plugin_id)
        if slug in before.mcp_servers:
            return
        root, folder = _root(), _folder(before)
        if new:
            own.save_extra(
                root, folder, mcp_servers=[*own.mcp_servers(root, folder), slug]
            )
        else:
            links = own.linked(root, folder) or {"skills": [], "mcp_servers": []}
            links["mcp_servers"].append(slug)
            own.save_extra(root, folder, linked=links)
        await follow(before)
        await install._audit(actor, "plugin.add_server", plugin_id, {"server": slug})


def _discard_folder(folder: str) -> None:
    """Delete the folder of a removed plugin. Code of servers is archived: it may
    be the only copy the backups have."""
    root = _root()
    if (root / folder / "servers").is_dir():
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")
        archive = root.parent.parent / "data" / "retired" / stamp / "plugins"
        archive.mkdir(parents=True, exist_ok=True)
        shutil.move(str(root / folder), str(archive / folder))
    else:
        shutil.rmtree(root / folder, ignore_errors=True)


async def remove(plugin_id: str, auth: Any, *, actor: str) -> None:
    """Remove a plugin with everything that has its home in it. Linked parts are
    only unlinked.

    Refused, before anything changes, while an agent uses a part that would
    disappear (``plugin_in_use``) or another plugin links it (``plugin_linked``).
    """
    from src.api.admin import delete_mcp, delete_skill
    from src.mcp_manager import mcp_manager
    from src.mcp_preinstalled import preinstalled_connector_for_server

    async with install._change_lock:
        p = target(plugin_id)
        home: install.Parts = (set(p.home_skills), set(p.home_mcp_servers))
        ensure_not_linked(*home, besides=p.id)
        agents = install.agents_using(home)
        if agents:
            raise PluginError(
                "plugin_in_use", f"used by: {', '.join(agents)}", agents=agents
            )
        registry = _registry()
        if p.kind == "server" and any(
            s in mcp_manager._registry_base or preinstalled_connector_for_server(s)
            for s in p.fixed_mcp_servers
        ):
            raise PluginError("plugin_builtin", "a server of the system stays")
        # Parts to delete one by one. Decided now: those of installed plugins go away
        # with their files, and afterwards nothing tells that they were theirs.
        slugs = [
            s
            for s in p.home_mcp_servers
            # A server of the base registry goes back to being a plugin of its own.
            if s in registry
            and s not in mcp_manager._registry_base
            and not is_plugin_config(registry[s])
        ]
        skills = [
            s
            for s in p.home_skills
            # The older skill named like a server is not part of its removal.
            if not (p.kind == "server" and s in p.fixed_skills)
            and store.find_skill(s) is None
        ]
        for pid in p.children:
            await install.uninstall_locked(pid, actor=actor)
        if p.kind == "installed":
            await install.uninstall_locked(p.id, actor=actor)
        else:
            await install._update_private_agents(home, (set(), set()))
        for slug in slugs:
            await delete_mcp(slug, auth)
        for skill in skills:
            await delete_skill(skill, auth)
        if p.folder:
            _discard_folder(p.folder)
        await install._purge_rules(p.id, (set(skills), set(slugs)))
        await install._refresh_runtime(())
        await install._audit(
            actor,
            "plugin.remove",
            plugin_id,
            {"name": p.name, "skills": sorted(home[0]), "mcp_servers": sorted(home[1])},
        )
