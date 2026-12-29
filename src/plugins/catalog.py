"""Every plugin of this installation, whatever its origin.

Agents and permissions deal only with plugins, so each skill, MCP server and
native tool group belongs to exactly one (a native group left out of the shipped
plugins is still offered by itself, as before):

- **installed**: added from the Plugins page (``store``);
- **builtin**: shipped with AION, in ``config_std/plugins`` (``shipped``);
- **server**: any other MCP server (connector, custom upload, manual entry),
  with the skill of the same name when there is one;
- **skill**: the organisation's own plugins (``config/plugins``, ``own``), with
  skills and servers of the registry, or one older skill not moved into a plugin yet.

Each part has one home, but a plugin of the organisation can also **link** parts of
the others (``compose``): they are listed in both. A plugin installed from inside
another one (``parent`` in its record) is shown only there, as one of its ``children``.

The runtime still works on skill names, server slugs and native group ids:
``expand`` translates plugin ids into them. Skills and servers that predate
plugins need no change: they simply appear here. Used by ``src/access``, the agent editors and the
admin API.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field, replace
from typing import (
    Any,
    Collection,
    Dict,
    FrozenSet,
    Iterable,
    List,
    Optional,
    Set,
    Tuple,
)

from . import own, store
from .servers import is_plugin_config, server_slugs
from .shipped import shipped_plugins

logger = logging.getLogger("aion.plugins.catalog")


@dataclass(frozen=True)
class Plugin:
    """One plugin; its parts are runtime ids, as agents store them."""

    id: str
    kind: str  # installed | builtin | server | skill
    name: str
    description: str = ""
    # Translations of shipped plugins: {"name": {it, en}, "description": {...}}.
    i18n: Dict[str, Dict[str, str]] = field(default_factory=dict)
    skills: Tuple[str, ...] = ()
    mcp_servers: Tuple[str, ...] = ()
    native_tool_groups: Tuple[str, ...] = ()
    # Servers whose tools every agent has: shown, never assigned nor ruled on.
    always_on: Tuple[str, ...] = ()
    # Parts, among those above, whose home is another plugin.
    linked_skills: Tuple[str, ...] = ()
    linked_mcp_servers: Tuple[str, ...] = ()
    # Parts that cannot be taken out: the content of an installed plugin, or the
    # server a plugin stands for.
    fixed_skills: Tuple[str, ...] = ()
    fixed_mcp_servers: Tuple[str, ...] = ()
    # Installed plugins contained in this one.
    children: Tuple[str, ...] = ()
    # Its folder in ``config/plugins``, if any.
    folder: Optional[str] = None

    @property
    def parts(self) -> FrozenSet[Tuple[str, str]]:
        """``(list of the agent, id)`` of every assignable part."""
        return frozenset(
            (key, i)
            for key in ("skills", "mcp_servers", "native_tool_groups")
            for i in getattr(self, key)
        )

    @property
    def home_skills(self) -> Tuple[str, ...]:
        return tuple(s for s in self.skills if s not in self.linked_skills)

    @property
    def home_mcp_servers(self) -> Tuple[str, ...]:
        return tuple(s for s in self.mcp_servers if s not in self.linked_mcp_servers)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind,
            "name": self.name,
            "description": self.description,
            "i18n": self.i18n,
            "skills": list(self.skills),
            "mcp_servers": list(self.mcp_servers),
            "native_tool_groups": list(self.native_tool_groups),
            "always_on": list(self.always_on),
            "linked": {
                "skills": list(self.linked_skills),
                "mcp_servers": list(self.linked_mcp_servers),
            },
            "fixed": {
                "skills": list(self.fixed_skills),
                "mcp_servers": list(self.fixed_mcp_servers),
            },
            "children": list(self.children),
        }


def parts_to_remove(
    held: Collection[Tuple[str, str]], plugin: Plugin, items: Iterable[Plugin]
) -> FrozenSet[Tuple[str, str]]:
    """Parts an agent loses when ``plugin`` is turned off for it.

    Agents store parts, not plugins, and a part may be in several plugins: it stays
    when another plugin, wholly on and with something more than this one, needs it.
    When that would keep everything the admin asked to turn off, all goes.
    Same rule in the UIs: ``partsToRemove`` of ``admin-ui/components/plugins/logic.ts``
    and of ``chat-ui/lib/api/my-profiles.ts``.
    """
    held = frozenset(held)
    needed = {
        part
        for p in items
        if p.id != plugin.id and p.parts <= held and not p.parts <= plugin.parts
        for part in p.parts
    }
    return (plugin.parts - needed) or plugin.parts


def _live_skills() -> Dict[str, Dict[str, Any]]:
    """Skills an admin can assign: no drafts, no runtime-managed skills."""
    from src.runtime.profile_schema import is_system_skill
    from src.skill_registry import skill_registry

    skill_registry.reload_if_stale()
    out: Dict[str, Dict[str, Any]] = {}
    for name in skill_registry.get_all_names():
        meta = skill_registry.get_meta(name) or {}
        if meta.get("status") != "draft" and not is_system_skill(name):
            out[name] = meta
    return out


def _own_plugins(skills: Dict[str, Dict[str, Any]]) -> List[Plugin]:
    """The organisation's plugins, with their live skills. ``linked_*`` are as
    written in the file: ``_compose`` keeps those that exist."""
    from src.skill_registry import skill_registry

    root = skill_registry.own_dir
    parts: Dict[str, List[str]] = {}
    for name in skills:
        path = skill_registry.get_skill_path(name)
        pid = own.plugin_of(root, path) if path else None
        if pid:
            parts.setdefault(pid, []).append(name)
    out = []
    for pid, manifest in own.plugins(root).items():
        names = parts.get(pid) or []
        links = own.linked(root, pid)
        # Only servers, and not assembled in the panel: one plugin per server.
        if not names and links is None and not own.extra(root, pid).get("id"):
            continue
        links = links or {"skills": [], "mcp_servers": []}
        text = str(manifest.get("description") or "")
        if not text and len(names) == 1:
            text = str(skills[names[0]].get("description") or "")
        out.append(
            Plugin(
                # Never the id a plugin of a marketplace may get later: rules
                # must not pass from one to the other.
                id=f"own-{pid}",
                kind="skill",
                name=str(manifest.get("displayName") or own.display_name(pid)),
                description=text,
                skills=tuple(sorted(names)),
                mcp_servers=tuple(own.mcp_servers(root, pid)),
                linked_skills=tuple(links["skills"]),
                linked_mcp_servers=tuple(links["mcp_servers"]),
                folder=pid,
            )
        )
    return out


def _live_servers() -> Dict[str, Dict[str, Any]]:
    from src.mcp_manager import mcp_manager

    mcp_manager.load_registry()
    return {k: v or {} for k, v in mcp_manager._registry.items()}


def _live_native_groups() -> Set[str]:
    """Groups of tools that run inside the backend (Mnemos, web research...)."""
    from src.runtime.native_tools.registry_io import load_merged_native_tool_registry

    return set((load_merged_native_tool_registry() or {}).get("bundles") or {})


def _installed(skills: Set[str], servers: Set[str]) -> List[Plugin]:
    out: List[Plugin] = []
    for pid, rec in store.records().items():
        content = store.loaded_or_none(pid)
        if content is None:
            continue
        meta = rec.get("meta") or {}
        texts = meta.get("description_i18n") or {}
        own = [store.skill_slug(pid, s.name) for s in content.skills]
        own_skills = tuple(s for s in own if s in skills)
        own_servers = tuple(s for s in server_slugs(pid, content) if s in servers)
        out.append(
            Plugin(
                id=pid,
                kind="installed",
                name=meta.get("display_name") or content.display_name or pid,
                description=meta.get("description") or content.description,
                i18n={"description": texts} if texts else {},
                skills=own_skills,
                mcp_servers=own_servers,
            )
        )
    return out


def installed_plugin(plugin_id: str) -> Optional[Plugin]:
    """An installed plugin by id, also when it is shown inside another one."""
    found = _installed(set(_live_skills()), set(_live_servers()))
    return next((p for p in found if p.id == plugin_id), None)


def _join(a: Tuple[str, ...], b: Iterable[str]) -> Tuple[str, ...]:
    return tuple(dict.fromkeys((*a, *b)))


def _compose(
    out: List[Plugin],
    added: Dict[str, List[Plugin]],
    skills: Collection[str],
    servers: Collection[str],
) -> List[Plugin]:
    """Put together the plugins made of others.

    ``added``: folders of parts to add to another plugin, by its id. Then the
    plugins installed inside another one, and last the links, which may point to
    any part that exists. What names a plugin that is gone stays by itself: no
    skill or server is ever left out of the catalog.
    """
    by_id = {
        # Without a folder of the organisation it is exactly what it is.
        p.id: p
        if p.folder
        else replace(p, fixed_skills=p.skills, fixed_mcp_servers=p.mcp_servers)
        for p in out
    }
    for target, extras in added.items():
        for x in extras:
            base = by_id.get(target)
            if base is None or base.kind == "builtin":
                by_id[x.id] = x
                continue
            by_id[target] = replace(
                base,
                skills=_join(base.skills, x.skills),
                mcp_servers=_join(base.mcp_servers, x.mcp_servers),
                linked_skills=x.linked_skills,
                linked_mcp_servers=x.linked_mcp_servers,
                folder=x.folder,
            )
    parents = {pid: str(r.get("parent") or "") for pid, r in store.records().items()}
    for pid, parent in parents.items():
        child, base = by_id.get(pid), by_id.get(parent)
        # One level only: a contained plugin contains nothing.
        if not child or not base or base.kind == "builtin" or parents.get(parent):
            continue
        by_id[parent] = replace(
            base,
            skills=_join(base.skills, child.skills),
            mcp_servers=_join(base.mcp_servers, child.mcp_servers),
            children=(*base.children, pid),
        )
        del by_id[pid]
    always_on = {s for p in by_id.values() for s in p.always_on}
    for p in list(by_id.values()):
        if not p.linked_skills and not p.linked_mcp_servers:
            continue
        links = [s for s in p.linked_skills if s in skills and s not in p.skills]
        slugs = [
            s
            for s in p.linked_mcp_servers
            if s in servers and s not in p.mcp_servers and s not in always_on
        ]
        by_id[p.id] = replace(
            p,
            skills=_join(p.skills, links),
            mcp_servers=_join(p.mcp_servers, slugs),
            linked_skills=tuple(links),
            linked_mcp_servers=tuple(slugs),
        )
    return list(by_id.values())


def plugin_catalog() -> List[Plugin]:
    """Every plugin, sorted by name. Each live skill and server has its home in
    exactly one."""
    from src.skill_registry import skill_registry

    skills, servers, native = _live_skills(), _live_servers(), _live_native_groups()
    # Parts of installed plugins never become plugins of their own, also when
    # the plugin's folder is damaged.
    owned = {s for s in servers if is_plugin_config(servers[s])}
    out = _installed(set(skills), set(servers))
    taken = set(store.records())
    used_skills = {s for p in out for s in p.skills} | {
        s for s in skills if store.find_skill(s)
    }
    used_servers = {s for p in out for s in p.mcp_servers} | owned

    def _free(wanted: str, suffix: str) -> str:
        """An installed plugin may already use the name: rules must not mix."""
        pid = wanted
        while pid in taken:
            pid += suffix
        taken.add(pid)
        return pid

    for gid, group in shipped_plugins().items():
        connectors = set(group.get("connectors") or [])
        own_servers = [
            s
            for s, cfg in servers.items()
            if s not in used_servers
            and (
                s in (group.get("mcp_servers") or [])
                or cfg.get("aion_connector_id") in connectors
            )
        ]
        own_skills = [
            s for s in group.get("skills") or [] if s in skills and s not in used_skills
        ]
        own_native = [n for n in group.get("native_tool_groups") or [] if n in native]
        always_on = [s for s in group.get("always_on") or [] if s in servers]
        # Not plugins of their own either, whether or not the group is shown.
        used_servers.update(always_on)
        used_skills.update(group.get("internal_skills") or [])
        if not own_servers and not own_skills and not own_native:
            continue
        used_servers.update(own_servers)
        used_skills.update(own_skills)
        name, text = group.get("name") or {}, group.get("description") or {}
        out.append(
            Plugin(
                id=_free(gid, "-aion"),
                kind="builtin",
                name=name.get("en") or gid,
                description=text.get("en") or "",
                i18n={"name": name, "description": text},
                skills=tuple(own_skills),
                mcp_servers=tuple(own_servers),
                native_tool_groups=tuple(own_native),
                always_on=tuple(always_on),
            )
        )
    added: Dict[str, List[Plugin]] = {}
    for plugin in _own_plugins(skills):
        extra = own.extra(skill_registry.own_dir, plugin.folder or "")
        target = str(extra.get("id") or "")
        rest = tuple(s for s in plugin.skills if s not in used_skills)
        # Assembled in the panel: it exists also without skills of its own.
        if rest or target or "linked" in extra:
            joined = tuple(
                s for s in plugin.mcp_servers if s in servers and s not in used_servers
            )
            used_skills.update(rest)
            used_servers.update(joined)
            pid = _free(plugin.id, "-2")
            plugin = replace(plugin, id=pid, skills=rest, mcp_servers=joined)
            if target:
                added.setdefault(target, []).append(plugin)
            else:
                out.append(plugin)
    for slug, cfg in servers.items():
        if slug in used_servers:
            continue
        twin = [slug] if slug in skills and slug not in used_skills else []
        used_skills.update(twin)
        custom = cfg.get("aion_custom")
        name = cfg.get("display_name") or (
            custom.get("name") if isinstance(custom, dict) else None
        )
        out.append(
            Plugin(
                id=_free(slug, "-mcp"),
                kind="server",
                name=str(name or slug),
                description=str(cfg.get("description") or ""),
                skills=tuple(twin),
                mcp_servers=(slug,),
            )
        )
    for slug, meta in skills.items():
        if slug not in used_skills:
            out.append(
                Plugin(
                    id=_free(slug, "-skill"),
                    kind="skill",
                    name=slug,
                    description=str(meta.get("description") or ""),
                    skills=(slug,),
                )
            )
    out = _compose(out, added, skills, servers)
    return sorted(out, key=lambda p: (p.name.lower(), p.id))
