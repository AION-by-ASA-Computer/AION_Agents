"""How rules on plugins and the older rules on single items work together.

Rules are written on whole plugins (``resource_type="plugin"``). Installations
that predate plugins hold rules on skills, MCP servers and native tool groups:
those rows stay valid
and are never rewritten, so an upgrade (or a rollback) changes nobody's access.

Within one subject (a group, or a user's personal rules) a rule on a plugin
decides for all its parts; where the subject says nothing about a plugin, its
older rules on the parts apply. Everything downstream (groups against groups,
personal against groups, agents, Integrations) keeps working on single items.

Pure functions, used by ``principal.py`` (effective access), ``store.py``
(conflict warnings of the Groups tab) and ``src/api/admin_groups.py`` (what the
groups of a user decide about each plugin).
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Mapping, Sequence, Tuple

Key = Tuple[str, str]  # (resource_type, resource_id)

PLUGIN = "plugin"
ITEM_TYPES = ("skill", "mcp_server", "native_tool_group")


def parts_of(plugin: Any) -> Tuple[Key, ...]:
    """Skills, servers and native tool groups of a plugin as rule keys."""
    return (
        *(("skill", s) for s in plugin.skills),
        *(("mcp_server", s) for s in plugin.mcp_servers),
        *(("native_tool_group", s) for s in plugin.native_tool_groups),
    )


def apply_plugin_rules(
    rules: Mapping[Key, str], catalog: Iterable[Any]
) -> Dict[Key, str]:
    """Rules of one subject with every plugin rule turned into rules on its
    parts (replacing the older ones). Order is kept; plugin keys are dropped.

    A part can be in several plugins: when the subject allows one and denies
    another, the part is denied, as between groups."""
    out = {k: a for k, a in rules.items() if k[0] != PLUGIN}
    decided: Dict[Key, str] = {}
    for p in catalog:
        action = rules.get((PLUGIN, p.id))
        for part in parts_of(p) if action else ():
            if decided.get(part) != "deny":
                decided[part] = action
    return {**out, **decided}


def usable_plugins(
    allowed: Mapping[str, Sequence[str]], catalog: Iterable[Any]
) -> Tuple[str, ...]:
    """Plugins usable in full: every part is among the usable ids per type."""
    usable = {(rt, i) for rt in ITEM_TYPES for i in allowed.get(rt) or ()}
    return tuple(p.id for p in catalog if (ps := parts_of(p)) and usable.issuperset(ps))


def implied_plugin_rules(
    rules: Mapping[Key, str], catalog: Iterable[Any]
) -> Dict[Key, str]:
    """What a subject's older rules say about whole plugins, for warnings only:
    ``deny`` when a part is denied, else ``allow`` when a part is allowed.
    Plugins with their own rule are left out."""
    out: Dict[Key, str] = {}
    for p in catalog:
        if (PLUGIN, p.id) in rules:
            continue
        said = {rules.get(part) for part in parts_of(p)}
        if "deny" in said or "allow" in said:
            out[PLUGIN, p.id] = "deny" if "deny" in said else "allow"
    return out


def group_outcomes(
    groups: Mapping[str, Mapping[Key, str]], catalog: Iterable[Any]
) -> Dict[str, Dict[str, Any]]:
    """What the groups of one user, by name, decide about each plugin.

    ``state`` is ``allowed`` when every part is allowed, ``denied`` when a part
    is denied, ``partial`` when only some parts are allowed (older rules on
    single items). ``allowed_by`` / ``denied_by`` name the groups that say so
    about at least one part. Plugins no group mentions are left out.
    """
    plugins = list(catalog)
    expanded = {n: apply_plugin_rules(r, plugins) for n, r in groups.items()}
    out: Dict[str, Dict[str, Any]] = {}
    for p in plugins:
        parts = parts_of(p)

        def said(action: str) -> List[str]:
            return [
                n for n, r in expanded.items() if any(r.get(x) == action for x in parts)
            ]

        allowed_by, denied_by = said("allow"), said("deny")
        if not allowed_by and not denied_by:
            continue
        full = all(any(r.get(x) == "allow" for r in expanded.values()) for x in parts)
        out[p.id] = {
            "state": "denied" if denied_by else "allowed" if full else "partial",
            "allowed_by": allowed_by,
            "denied_by": denied_by,
        }
    return out
