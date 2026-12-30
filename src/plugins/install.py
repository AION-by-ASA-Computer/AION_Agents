"""Installs, configures, updates and removes plugins.

The write side of the package, called by ``src/api/admin_plugins.py``. Every
operation leaves the files, the MCP registry, the policy rows, the agents and
the running workers consistent, and records an event in the activity log.
"""

from __future__ import annotations

import asyncio
import logging
import os
import shutil
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

from . import paths, security, servers, staging, store
from .errors import PluginError
from .manifest import LoadedPlugin

logger = logging.getLogger("aion.plugins.install")

# One change at a time: installs rewrite the shared registry files.
_change_lock = asyncio.Lock()
Parts = Tuple[Set[str], Set[str]]  # (skill slugs, server slugs)
Others = List[Parts]


def _tenant() -> str:
    return (os.getenv("AION_DEFAULT_TENANT_ID") or "default").strip() or "default"


async def _audit(
    actor: str,
    operation: str,
    plugin_id: str,
    payload: Dict[str, Any],
    *,
    critical: bool = False,
) -> None:
    from src.data.audit import record_admin_action

    await record_admin_action(
        tenant_id=_tenant(),
        actor=actor,
        operation=operation,
        resource_type="plugin",
        resource_id=plugin_id,
        payload=payload,
        critical=critical,
    )


def _parts(plugin_id: str, content: LoadedPlugin) -> Parts:
    return (
        {store.skill_slug(plugin_id, s.name) for s in content.skills},
        set(servers.server_slugs(plugin_id, content)),
    )


async def _refresh_runtime(slugs: Iterable[str]) -> None:
    """Make the next chat turn see the change: skills, agents, permissions
    (rules on plugins are expanded into skills and servers) and workers."""
    from src.access.principal import clear_principal_cache
    from src.main import clear_agent_cache
    from src.mcp_manager import mcp_manager
    from src.skill_registry import skill_registry

    skill_registry.reload()
    clear_principal_cache()
    clear_agent_cache()
    for slug in slugs:
        try:
            await mcp_manager.restart_workers_for_server(slug)
        except Exception:
            # The new files are in place; idle cleanup will reap the worker.
            logger.exception("Failed to stop pooled workers of '%s'", slug)


def _swap(items: List[str], old: Set[str], new: Set[str]) -> List[str]:
    """``items`` after an update: gone parts out; new ones in, when the agent
    had the whole plugin (an agent with only some parts keeps its choice)."""
    out = [x for x in items if x not in old - new]
    return out + [x for x in sorted(new - old) if x not in out]


def agents_using(parts: Parts) -> List[str]:
    """Names of the global agents that use at least one of ``parts``."""
    from src.agent_profile import profile_manager

    profile_manager.load_all()
    skills, slugs = parts
    return sorted(
        p.name
        for p in profile_manager._profiles.values()
        if skills & {*(p.skills or []), *(p.critical_skills or [])}
        or slugs & set(p.mcp_servers or [])
    )


def _after(
    skills: List[str],
    slugs: List[str],
    old: Parts,
    new: Parts,
    others: Optional[Others],
) -> Tuple[List[str], List[str]]:
    """Skills and servers of an agent after a plugin went from ``old`` to ``new``.

    ``others`` is None when the lost parts no longer exist (update, removal).
    Otherwise they were only taken out of the plugin: they leave the agents that had
    all of it, unless another plugin such an agent has in full (one of ``others``)
    needs them.
    """
    held = (set(skills), set(slugs))
    whole = old[0] <= held[0] and old[1] <= held[1]
    keep: Parts = (set(), set())
    if others is not None:
        if not whole or not (old[0] or old[1]):
            return skills, slugs
        for o in others:
            if o[0] <= held[0] and o[1] <= held[1]:
                keep = (keep[0] | o[0], keep[1] | o[1])
    return (
        _swap(skills, old[0] - keep[0], new[0] if whole else new[0] & old[0]),
        _swap(slugs, old[1] - keep[1], new[1] if whole else new[1] & old[1]),
    )


def _update_global_agents(
    old: Parts, new: Parts, others: Optional[Others] = None
) -> None:
    """Rewrite the agent files after a plugin gained or lost parts."""
    import yaml

    from src.agent_profile import profile_manager
    from src.runtime.profile_sync_state import record_profile_after_admin_save

    profile_manager.load_all()
    for p in list(profile_manager._profiles.values()):
        source = profile_manager.profile_yaml_path(p.slug)
        if not source or not source.is_file():
            continue  # private agents are rows, handled below
        data = yaml.safe_load(source.read_text(encoding="utf-8")) or {}
        skills = list(data.get("skills") or [])
        slugs = list(data.get("mcp_servers") or [])
        changed = _after(skills, slugs, old, new, others)
        after = {"skills": changed[0], "mcp_servers": changed[1]}
        if after == {"skills": skills, "mcp_servers": slugs}:
            continue
        data.update(after)
        if isinstance(data.get("critical_skills"), list):
            gone = old[0] - new[0] - set(after["skills"])
            data["critical_skills"] = [
                s for s in data["critical_skills"] if s not in gone
            ]
        out = profile_manager.profile_yaml_path(p.slug, for_write=True)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(
            yaml.dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8"
        )
        record_profile_after_admin_save(out)
    profile_manager.invalidate()
    profile_manager.load_all_if_stale(force=True)


async def _update_private_agents(
    old: Parts, new: Parts, others: Optional[Others] = None
) -> None:
    """Same as ``_update_global_agents`` for the users' private agents."""
    import json

    from sqlalchemy import select

    from src.data.engine import get_async_session_maker
    from src.data.models import UserProfile

    async with get_async_session_maker()() as session:
        for row in await session.scalars(select(UserProfile)):
            skills = json.loads(row.skills_json or "[]")
            slugs = json.loads(row.mcp_servers_json or "[]")
            skills, slugs = _after(skills, slugs, old, new, others)
            row.skills_json = json.dumps(skills)
            row.mcp_servers_json = json.dumps(slugs)
        await session.commit()


async def _update_agents(
    old: Parts, new: Parts, others: Optional[Others] = None
) -> None:
    if old == new or not (old[0] or old[1]):
        return
    await asyncio.to_thread(_update_global_agents, old, new, others)
    await _update_private_agents(old, new, others)
    from src.access.private_profiles import load_private_profiles

    await load_private_profiles()


def _move_in_place(plugin_id: str, source, rev: str) -> None:
    """Move reviewed files to their revision folder."""
    dest = paths.installed_dir(plugin_id) / rev
    if dest.exists():
        # Same content installed again: whatever is there was modified by hand.
        shutil.rmtree(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(source), str(dest))


def _drop_old_revisions(plugin_id: str, keep: str) -> None:
    for folder in paths.installed_dir(plugin_id).iterdir():
        if folder.name != keep:
            # On Windows a file still open keeps its folder until next time.
            shutil.rmtree(folder, ignore_errors=True)


async def _purge_rules(plugin_id: str, parts: Parts) -> None:
    """Forget the access rules of a plugin, its skills and servers: a later
    plugin with the same ids must not inherit them."""
    from src.access.store import purge_resource_rules

    await purge_resource_rules(
        [
            ("plugin", plugin_id),
            *(("skill", s) for s in parts[0]),
            *(("mcp_server", s) for s in parts[1]),
        ]
    )


async def _forget_secrets(slugs: List[str]) -> List[str]:
    """Delete credentials and policy of servers whose destination moved; returns
    those users could see, to be shown again once rebuilt."""
    from sqlalchemy import select

    from src.data.engine import get_async_session_maker
    from src.data.models import McpServerConfig

    async with get_async_session_maker()() as session:
        visible = list(
            await session.scalars(
                select(McpServerConfig.server_slug).where(
                    McpServerConfig.server_slug.in_(slugs),
                    McpServerConfig.is_enabled_for_users.is_(True),
                )
            )
        )
    for slug in slugs:
        await servers.delete_server_data(slug)
    return visible


async def install(
    staging_id: str, *, actor: str, accept_local_code: bool = False
) -> str:
    """Install the reviewed import ``staging_id``; returns the plugin id.

    On an update, credentials of servers that now run or call something else are
    deleted first: they were given to the old target. The event is written
    before anything changes, and nothing is installed without it. An import made
    from inside a plugin (``parent``) becomes part of it, for its agents too.

    Local servers are programs run on the AION server without a container, so
    they need ``accept_local_code``, recorded in the activity log.
    """
    from . import compose

    async with _change_lock:
        root, meta = staging.open_staging(staging_id)
        plugin_id, rev = str(meta["id"]), str(meta["sha256"])[:16]
        from .manifest import load_plugin

        content = await asyncio.to_thread(load_plugin, root)
        parent = meta.get("parent")
        inside = await asyncio.to_thread(compose.target, parent) if parent else None
        previous = store.records().get(plugin_id)
        before = store.loaded_or_none(plugin_id) if previous else None
        await asyncio.to_thread(staging.ensure_unchanged, root, meta)
        taken = servers.conflicting_slugs(plugin_id, content)
        if taken:
            raise PluginError(
                "plugin_server_conflict", f"server names in use: {', '.join(taken)}"
            )
        local = [
            f"{s.name}: {s.target}"
            for s in content.servers
            if not s.is_remote and not s.unsupported
        ]
        if local:
            if not accept_local_code:
                raise PluginError(
                    "plugin_local_code_acceptance_required",
                    "this plugin runs programs on the server",
                    servers=local,
                )
            await _audit(
                actor,
                "plugin.local_code_accepted",
                plugin_id,
                {"sha256": meta["sha256"], "servers": local},
                critical=True,
            )
        await _audit(
            actor,
            "plugin.update" if previous else "plugin.install",
            plugin_id,
            {
                "version": content.version,
                "sha256": meta["sha256"],
                "origin": meta["origin"],
                **({"parent": parent} if parent else {}),
                "servers": [f"{s.name}: {s.target}" for s in content.servers],
            },
            critical=True,
        )
        old_parts: Parts = _parts(plugin_id, before) if before else (set(), set())
        now = datetime.now(timezone.utc).isoformat()
        plain = {f.key for f in content.fields if not f.sensitive}
        settings = dict((previous or {}).get("settings") or {})
        settings["values"] = {
            k: v for k, v in (settings.get("values") or {}).items() if k in plain
        }
        value = {
            "rev": rev,
            "sha256": meta["sha256"],
            "version": (meta.get("meta") or {}).get("version") or content.version,
            "installed_at": (previous or {}).get("installed_at") or now,
            "updated_at": now,
            "installed_by": actor,
            "origin": meta["origin"],
            "meta": meta.get("meta") or {},
            "settings": settings,
            "auth": (previous or {}).get("auth") or {},
        }
        if parent:
            value["parent"] = parent
        if before:
            for name in security.moved_servers(
                before,
                servers.admin_values(before, previous),
                content,
                servers.admin_values(content, value),
            ):
                await servers.delete_server_data(servers.server_slug(plugin_id, name))
        else:
            await _purge_rules(plugin_id, _parts(plugin_id, content))
        value["auth"] = await servers.detect_all_auth(content, value)
        await asyncio.to_thread(_move_in_place, plugin_id, root, rev)
        store.save(plugin_id, value)
        staging.discard(staging_id)

        await servers.apply(plugin_id)
        await _enable_for_users(servers.slugs_in_registry(plugin_id))
        await _update_agents(old_parts, _parts(plugin_id, content))
        await _refresh_runtime(old_parts[1] | _parts(plugin_id, content)[1])
        if inside:
            await compose.follow(inside)
        await asyncio.to_thread(_drop_old_revisions, plugin_id, rev)
        return plugin_id


async def _enable_for_users(slugs: List[str]) -> None:
    """Show new servers in chat-ui Integrations (who sees them is decided by
    the permissions)."""
    from sqlalchemy import update

    from src.data.engine import get_async_session_maker
    from src.data.models import McpServerConfig

    async with get_async_session_maker()() as session:
        await session.execute(
            update(McpServerConfig)
            .where(McpServerConfig.server_slug.in_(slugs))
            .values(is_enabled_for_users=True)
        )
        await session.commit()


async def _save_shared_secrets(
    plugin_id: str, content: LoadedPlugin, values: Dict[str, Optional[str]]
) -> None:
    """Store organisation secrets for every server that uses them.

    Both owners looked up by ``get_credential`` are written; an empty value
    deletes the secret.
    """
    from src.runtime.credential_store import delete_credential, set_credential

    for slug, server in servers.server_slugs(plugin_id, content).items():
        for f in servers.fields_of(content, server):
            if not f.sensitive or f.key not in values:
                continue
            key, value = servers.credential_key(f.key), values[f.key]
            for owner in ("default", "org_shared"):
                if value:
                    await set_credential(owner, slug, key, value, tenant_id=_tenant())
                else:
                    await delete_credential(owner, slug, key, tenant_id=_tenant())


async def _moved_by_settings(
    plugin_id: str,
    content: LoadedPlugin,
    old: Dict[str, str],
    new: Dict[str, str],
    secrets: Dict[str, Optional[str]],
) -> List[str]:
    """Servers that had a destination and now get another one. Secret parts of an
    address are compared with the stored organisation value."""
    from src.runtime.credential_store import get_credential

    out = []
    for slug, server in servers.server_slugs(plugin_id, content).items():
        keys = security.destination_keys(content, server)
        moved = any(old.get(k) and old.get(k) != new.get(k) for k in keys)
        for k in keys & set(secrets):
            stored = await get_credential(
                "org_shared", slug, servers.credential_key(k), tenant_id=_tenant()
            )
            moved = moved or bool(stored and stored != secrets[k])
        if moved:
            out.append(slug)
    return out


async def configure(
    plugin_id: str,
    *,
    mode: Optional[str],
    values: Dict[str, Optional[str]],
    actor: str,
    target_allowed: bool = True,
) -> None:
    """Save the admin's settings of a plugin.

    ``values``: only the fields to change (``None``/``""`` clears one). Secrets
    are accepted only when the organisation gives them (``org_shared``) and are
    never read back; plain values apply to everybody and are no longer asked.

    ``target_allowed`` False (delegated admin) refuses settings that decide what
    runs or who receives the secrets. When such a value changes, the secrets
    saved for the old destination are deleted.
    """
    async with _change_lock:
        record, content = dict(store.record(plugin_id)), store.loaded(plugin_id)
        fields = {f.key: f for f in content.fields}
        settings = dict(record.get("settings") or {})
        if mode is not None:
            if mode not in servers.MODES:
                raise PluginError("plugin_invalid", f"unknown mode {mode!r}")
            settings["mode"] = mode
        unknown = sorted(set(values) - set(fields))
        if unknown:
            raise PluginError("plugin_invalid", f"unknown settings: {unknown}")
        secrets = {k: v for k, v in values.items() if fields[k].sensitive}
        if any(secrets.values()) and settings.get("mode") != "org_shared":
            raise PluginError(
                "plugin_invalid", "secrets are entered by each user in this mode"
            )
        current = servers.admin_values(content, record)
        if not target_allowed:
            guarded = sorted(
                k
                for k in security.guarded_keys(content) & set(values)
                if fields[k].sensitive or (values[k] or "") != current.get(k, "")
            )
            if guarded:
                raise PluginError(
                    "plugin_target_superadmin",
                    f"only a super-admin can change: {', '.join(guarded)}",
                    fields=guarded,
                )
        plain = dict(settings.get("values") or {})
        for key, value in values.items():
            if fields[key].sensitive:
                continue
            if value in (None, ""):
                plain.pop(key, None)
            else:
                plain[key] = str(value).strip()
        settings["values"] = plain
        record["settings"] = settings
        moved = await _moved_by_settings(
            plugin_id, content, current, servers.admin_values(content, record), secrets
        )
        visible = await _forget_secrets(moved)
        record["auth"] = await servers.detect_all_auth(content, record)
        store.save(plugin_id, record)
        await _save_shared_secrets(plugin_id, content, secrets)
        await servers.apply(plugin_id)
        await _enable_for_users(visible)
        await _refresh_runtime(servers.slugs_in_registry(plugin_id))
        # Names only: values never reach the activity log.
        await _audit(
            actor,
            "plugin.configure",
            plugin_id,
            {
                "mode": settings.get("mode"),
                "changed": sorted(values),
                "secrets_reset": moved,
            },
        )


async def uninstall(plugin_id: str, *, actor: str) -> None:
    """Remove a plugin with its credentials. Refused while an agent uses it."""
    async with _change_lock:
        await uninstall_locked(plugin_id, actor=actor)


async def uninstall_locked(plugin_id: str, *, actor: str) -> None:
    """``uninstall`` for a caller that already holds ``_change_lock``."""
    store.record(plugin_id)
    content = store.loaded_or_none(plugin_id)
    parts = _parts(plugin_id, content) if content else (set(), set())
    agents = await asyncio.to_thread(agents_using, parts)
    if agents:
        raise PluginError(
            "plugin_in_use", f"used by: {', '.join(agents)}", agents=agents
        )
    slugs = await servers.remove(plugin_id)
    store.save(plugin_id, None)
    await _purge_rules(plugin_id, (parts[0], parts[1] | set(slugs)))
    await _update_private_agents(parts, (set(), set()))
    await _refresh_runtime(slugs)
    for folder in (
        paths.installed_dir(plugin_id),
        paths.plugin_data_dir(plugin_id),
    ):
        shutil.rmtree(folder, ignore_errors=True)
    await _audit(actor, "plugin.uninstall", plugin_id, {"servers": slugs})


async def sync_at_startup() -> None:
    """Re-apply the installed plugins to the registry (restored backup, new
    slug rules after an upgrade) and drop abandoned imports."""
    staging.cleanup()
    for plugin_id in list(store.records()):
        try:
            await servers.apply(plugin_id)
        except Exception as exc:
            logger.error("plugin %s not ready: %s", plugin_id, exc)
