"""Plugins in the AI agent wizard: the model picks plugins, agents store parts.

Agents still store skill names, MCP server slugs and native tool group ids, not
plugins. If the model chose those one by one it would attach only pieces of a
plugin (a skill without its server, or never the native tools). So it sees and
answers with plugin ids only, and this module turns them into **every** part of
the plugin. What an agent already holds is left alone: a plugin it has only in
part stays so unless the request needs it.

Used by ``src/runtime/wizard_generator.py`` (admin-ui and chat-ui wizards).
"""

from __future__ import annotations

import fnmatch
from dataclasses import replace
from typing import Any, Collection, Dict, FrozenSet, List, Mapping, Optional, Tuple

from src.plugins.catalog import Plugin, parts_to_remove, plugin_catalog

# Lists of an agent that hold the parts of its plugins.
PARTS = ("skills", "mcp_servers", "native_tool_groups")

# Every agent needs these to work in the chat: the plugin that holds them (AION)
# is always in a new agent. Memory (Mnemos) is a plugin of its own and is optional.
MANDATORY = frozenset(
    {
        ("skills", "core_protocol"),
        ("skills", "artifact_protocol"),
        ("mcp_servers", "session_sandbox"),
        ("mcp_servers", "skills_hub"),
    }
)

Part = Tuple[str, str]  # (list of the agent, id)


def wizard_plugins(
    allowed: Optional[Mapping[str, Collection[str]]] = None,
) -> List[Plugin]:
    """Plugins the wizard may use. ``allowed`` (ids per list, ``None`` = no limit)
    are the parts the user may add: as in the agent editor, who may use only some
    parts of a plugin (older rules) gets the plugin with those."""
    items = plugin_catalog()
    if allowed is not None:
        items = [
            replace(
                p,
                **{
                    key: tuple(i for i in getattr(p, key) if i in allowed.get(key, ()))
                    for key in PARTS
                },
            )
            for p in items
        ]
    return [p for p in items if p.parts]


def describe(items: List[Plugin]) -> List[Dict[str, Any]]:
    """The catalogue shown to the model: what each plugin is for and contains."""
    from src.skill_registry import skill_registry

    return [
        {
            "id": p.id,
            "name": p.name,
            "description": p.description,
            "skills": {
                s: str((skill_registry.get_meta(s) or {}).get("description") or "")
                for s in p.skills
            },
            "tools": [*p.mcp_servers, *p.native_tool_groups],
        }
        for p in items
    ]


def _listed(raw: Mapping[str, Any], key: str) -> List[str]:
    value = raw.get(key)
    return [v for v in value if isinstance(v, str)] if isinstance(value, list) else []


def _chosen(raw: Mapping[str, Any], key: str, items: List[Plugin]) -> List[Plugin]:
    """Plugins named under ``key``; ids that do not exist are ignored."""
    ids = set(_listed(raw, key))
    return [p for p in items if p.id in ids]


def _owners(
    raw: Mapping[str, Any], items: List[Plugin], held: Collection[Part] = ()
) -> List[Plugin]:
    """Plugins of the single parts the model named, besides those already held.

    An installation may have its own instructions for the wizard agent, written
    when it answered with skills and servers: such an answer still counts, but it
    brings whole plugins. A part linked by several plugins means its home."""
    named = {(key, i) for key in PARTS for i in _listed(raw, key)} - set(held)
    return [
        p
        for p in items
        if named
        & (
            p.parts
            - {("skills", s) for s in p.linked_skills}
            - {("mcp_servers", s) for s in p.linked_mcp_servers}
        )
    ]


def _lists(plugins: List[Plugin]) -> Dict[str, List[str]]:
    return {
        key: list(dict.fromkeys(i for p in plugins for i in getattr(p, key)))
        for key in PARTS
    }


def parts_for_new(raw: Mapping[str, Any], items: List[Plugin]) -> Dict[str, List[str]]:
    """Lists of a new agent: every part of the plugins the model chose, plus the
    plugin with the mandatory parts."""
    wanted = {p.id for p in _chosen(raw, "plugins", items) + _owners(raw, items)}
    return _lists([p for p in items if p.id in wanted or p.parts & MANDATORY])


def _matches(item: str, names: Collection[str]) -> FrozenSet[str]:
    """Skills covered by a pattern of a global agent (``sql_*``); none for a name."""
    if "*" not in item and "?" not in item:
        return frozenset()
    return frozenset(fnmatch.filter(names, item)) - {item}


def held_parts(current: Mapping[str, Any], items: List[Plugin]) -> FrozenSet[Part]:
    """Parts an agent has, with the skills its patterns stand for."""
    known = {s for p in items for s in p.skills}
    held = {(key, i) for key in PARTS for i in current.get(key) or []}
    for pattern in current.get("skills") or []:
        held |= {("skills", s) for s in _matches(pattern, known)}
    return frozenset(held)


def held_plugins(
    current: Mapping[str, Any], items: List[Plugin]
) -> Dict[str, List[str]]:
    """Ids of the plugins an agent has, whole or in part, as told to the model."""
    held = held_parts(current, items)
    return {
        "complete": [p.id for p in items if p.parts <= held],
        "partial": [p.id for p in items if p.parts & held and not p.parts <= held],
    }


def parts_for_refined(
    raw: Mapping[str, Any], current: Mapping[str, Any], items: List[Plugin]
) -> Dict[str, List[str]]:
    """Lists of an agent after the model's ``add_plugins`` / ``remove_plugins``.

    Only those plugins change, and an added one is always whole; anything else
    the agent holds stays exactly as it is. The mandatory parts come back when
    missing: with their whole plugin only if the agent has nothing of it."""
    held = held_parts(current, items)
    add = {p.id for p in _chosen(raw, "add_plugins", items) + _owners(raw, items, held)}
    gone: set[Part] = set()
    for p in _chosen(raw, "remove_plugins", items):
        if p.id not in add and not p.parts & MANDATORY:
            gone |= parts_to_remove(held, p, items)

    new: set[Part] = set()
    for p in items:
        if p.id in add or (p.parts & MANDATORY and not p.parts & held):
            new |= p.parts
        else:
            new |= p.parts & MANDATORY
    # A part needed by an added plugin is not removed with another one.
    gone -= new

    out: Dict[str, List[str]] = {}
    for key in PARTS:
        removed = {i for k, i in gone if k == key}
        kept: List[str] = []
        for i in current.get(key) or []:
            covered = _matches(i, {h for k, h in held if k == key})
            if covered & removed:
                # A removed skill comes from a pattern: write the others by name.
                kept += sorted(covered - removed)
            elif i not in removed:
                kept.append(i)
        added = [i for p in items for i in getattr(p, key) if (key, i) in new - held]
        out[key] = list(dict.fromkeys([*kept, *added]))
    return out
