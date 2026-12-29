"""Admin API of the Plugins page (``/admin/plugins*``, ``/admin/plugin-market*``).

- ``/admin/plugins``: every plugin of the installation (installed ones, shipped
  ones and the skills / MCP servers that predate plugins), its content, its
  settings, the agents that use it and its removal; also creating one out of
  installed parts and changing its content (``src/plugins/compose.py``).
- ``/admin/plugin-market``: followed marketplaces, previews and installs. These
  bring third-party code in, so they are super-admin only (``admin_areas.py``).

Skills and servers that predate plugins keep their own endpoints
(``/admin/skills``, ``/admin/mcp*``) for editing, credentials and removal; the
page calls those for the parts not installed as a plugin.

Thin layer over ``src/plugins``; included by ``src/api/admin.py``, so every
route inherits ``require_admin_role``.
"""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
from typing import Any, Dict, Iterator, List, Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from pydantic import BaseModel, Field

from src.access import manage
from src.access.catalog import resource_catalog
from src.api.auth_login import (
    ChatAuthIdentity,
    admin_caller_areas,
    require_admin_role,
)
from src.mcp_connector_catalog import load_mcp_connector_catalog
from src.plugins import (
    catalog,
    compose,
    icons,
    install,
    marketplace,
    servers,
    staging,
    store,
)
from src.plugins.errors import PluginError

router = APIRouter(tags=["admin-plugins"])


@contextmanager
def _errors() -> Iterator[None]:
    """Turn a ``PluginError`` into ``{code, message, ...}`` with its status."""
    try:
        yield
    except PluginError as exc:
        raise HTTPException(
            exc.status, detail={"code": exc.code, "message": str(exc), **exc.extra}
        ) from exc


def _actor(auth: ChatAuthIdentity) -> str:
    return getattr(auth, "identifier", None) or "admin"


# --- installed plugins ----------------------------------------------------------


def _server_kind(slug: str, connectors: Dict[str, Any]) -> str:
    """Which existing flow configures a server: ``plugin`` (this API),
    ``preinstalled``, ``connector``, ``custom``, ``system`` or ``manual``.

    ``connectors`` is the connector catalog, a file: the caller reads it once.
    """
    from src.mcp_connector_catalog import resolve_connector_row_for_mcp_server
    from src.mcp_custom.paths import is_custom_config
    from src.mcp_manager import mcp_manager

    config = mcp_manager._registry.get(slug) or {}
    if servers.is_plugin_config(config):
        return "plugin"
    if is_custom_config(config):
        return "custom"
    row = resolve_connector_row_for_mcp_server(slug, dict(config), connectors)
    if row and row.get("preinstalled") is True:
        return "preinstalled"
    if slug in mcp_manager._registry_base:
        return "system"
    return "connector" if row else "manual"


def _summary(p: catalog.Plugin, connectors: Dict[str, Any]) -> Dict[str, Any]:
    """A plugin for the gallery (``connectors``: see ``_server_kind``)."""
    record = store.records().get(p.id) if p.kind == "installed" else None
    meta = (record or {}).get("meta") or {}
    kinds = [_server_kind(s, connectors) for s in p.mcp_servers]
    content = store.loaded_or_none(p.id) if record else None
    return {
        **p.to_dict(),
        "server_kinds": kinds,
        "origin": (record or {}).get("origin"),
        "version": (record or {}).get("version"),
        "author": meta.get("author") or (content.author if content else None),
        "homepage": meta.get("homepage") or (content.homepage if content else None),
        "service_by": meta.get("service_by"),
        "docs": meta.get("docs"),
        # Its files are gone or unreadable: nothing of it is used.
        "damaged": record is not None and content is None,
        "installed_at": (record or {}).get("installed_at"),
        "updated_at": (record or {}).get("updated_at"),
        # Values without which its servers cannot start.
        "missing_settings": [
            *(servers.missing_admin_fields(content, record) if content else []),
            *(
                field
                for pid in p.children
                if (inner := store.loaded_or_none(pid))
                for field in servers.missing_admin_fields(inner, store.record(pid))
            ),
        ],
        # Skills and servers can be added to it (super-admins, for servers).
        "extensible": p.kind != "builtin",
        # Its name and description are the organisation's.
        "own": p.kind == "skill" and p.folder is not None,
        # Shipped and preinstalled items always exist. Removing a plugin of the
        # organisation takes its skills away; a system server in it stays.
        "removable": p.kind == "skill"
        or (p.kind != "builtin" and not {"system", "preinstalled"} & set(kinds)),
    }


def _find(plugin_id: str) -> catalog.Plugin:
    """A plugin by id; one installed inside another is not in the catalog, but its
    settings are still its own."""
    try:
        return compose.find(plugin_id)
    except PluginError:
        child = catalog.installed_plugin(plugin_id)
        if child is None:
            raise
        return child


async def _visible(auth: ChatAuthIdentity, items: List[catalog.Plugin]):
    """``(plugin, manageable)`` of the plugins the caller may see: those with at
    least one part they manage. ``manageable`` needs all the parts."""
    scopes = {
        "skills": await manage.manageable_ids(auth, manage.RT_SKILL),
        "mcp_servers": await manage.manageable_ids(auth, manage.RT_MCP),
    }
    out = []
    for p in items:
        mine = [
            scope is None or part in scope
            for name, scope in scopes.items()
            for part in getattr(p, name)
        ]
        if any(mine) or (not mine and scopes["skills"] is None):
            out.append((p, all(mine)))
    return out


async def _managed(auth: ChatAuthIdentity, plugin_id: str) -> catalog.Plugin:
    """The plugin, when the caller may manage all of it (403 otherwise)."""
    p = await asyncio.to_thread(_find, plugin_id)
    for s in p.skills:
        await manage.ensure_can_manage(auth, manage.RT_SKILL, s)
    for s in p.mcp_servers:
        await manage.ensure_can_manage(auth, manage.RT_MCP, s)
    return p


async def _seen(auth: ChatAuthIdentity, plugin_id: str):
    """``(plugin, manageable)``; a plugin the caller cannot see is a 404."""
    p = await asyncio.to_thread(_find, plugin_id)
    found = await _visible(auth, [p])
    if not found:
        raise PluginError("plugin_not_found", f"no plugin {plugin_id!r}")
    return found[0]


@router.get("/plugins")
async def list_plugins(
    auth: ChatAuthIdentity = Depends(require_admin_role),
) -> Dict[str, Any]:
    """Plugins the caller may see. ``can_install``: the caller may also add and
    remove them (super-admin)."""
    items = await asyncio.to_thread(catalog.plugin_catalog)
    connectors = load_mcp_connector_catalog()
    visible = await _visible(auth, items)
    return {
        "items": [
            {**_summary(p, connectors), "manageable": full} for p, full in visible
        ],
        "can_install": await manage.manageable_ids(auth, manage.RT_PLUGIN) is None,
    }


async def _secrets_set(plugin_id: str) -> List[str]:
    """Secret settings with an organisation value (values are never returned)."""
    from src.runtime.credential_store import get_credential

    content, found = store.loaded(plugin_id), set()
    for slug, server in servers.server_slugs(plugin_id, content).items():
        for f in servers.fields_of(content, server):
            if f.sensitive and await get_credential(
                "org_shared",
                slug,
                servers.credential_key(f.key),
                tenant_id=install._tenant(),
            ):
                found.add(f.key)
    return sorted(found)


@router.get("/plugins/{plugin_id}")
async def get_plugin(
    plugin_id: str, auth: ChatAuthIdentity = Depends(require_admin_role)
) -> Dict[str, Any]:
    """A plugin with its skills, servers and, when installed, its settings."""
    from src.mcp_manager import mcp_manager
    from src.skill_registry import skill_registry

    with _errors():
        p, full = await _seen(auth, plugin_id)
        out = {**_summary(p, load_mcp_connector_catalog()), "manageable": full}
        content = store.loaded_or_none(p.id) if p.kind == "installed" else None
        native = {g["id"]: g for g in resource_catalog("native_tool_group")}
        out["native_items"] = [
            {"id": g, "description": native.get(g, {}).get("description") or ""}
            for g in p.native_tool_groups
        ]
        out["skill_items"] = []
        for slug in p.skills:
            meta = skill_registry.get_meta(slug) or {}
            out["skill_items"].append(
                {
                    "slug": slug,
                    "title": meta.get("title") or slug,
                    "description": meta.get("description") or "",
                    # Those of AION and of the marketplaces change only with an
                    # update; what the organisation wrote or imported is its own.
                    "editable": store.editable_skill(slug)
                    if skill_registry.is_plugin_skill(slug)
                    else not skill_registry.is_shipped(slug),
                    "linked": slug in p.linked_skills,
                }
            )
        own = servers.server_slugs(p.id, content) if content else {}
        out["servers"] = [
            {
                "slug": slug,
                "name": s.name,
                "kind": "plugin",
                "transport": s.transport,
                "target": s.target,
                "unsupported": None,
            }
            for slug, s in own.items()
        ]
        # The others: older ones, added to the plugin, or linked.
        # Command lines of older servers may hold secrets: not shown here.
        kinds = [*out["server_kinds"], *("system" for _ in p.always_on)]
        for slug, kind in zip((*p.mcp_servers, *p.always_on), kinds):
            if slug in own:
                continue
            cfg = mcp_manager._registry.get(slug) or {}
            out["servers"].append(
                {
                    "slug": slug,
                    "name": cfg.get("display_name") or slug,
                    "kind": kind,
                    "transport": "http"
                    if cfg.get("remote_url") or cfg.get("url")
                    else "stdio",
                    "target": None,
                    "unsupported": None,
                    "always_on": slug in p.always_on,
                    "linked": slug in p.linked_mcp_servers,
                }
            )
        # Settings and credentials of what was installed inside it.
        out["contents"] = [await get_plugin(pid, auth) for pid in p.children]
        if content is None:
            return out
        out["servers"] += [
            {
                "slug": None,
                "name": s.name,
                "kind": "plugin",
                "transport": s.transport,
                "target": s.target,
                "unsupported": s.unsupported,
            }
            for s in content.servers
            if s.unsupported
        ]
        record = store.record(p.id)
        settings = record.get("settings") or {}
        out.update(
            fields=[f.to_dict() for f in content.fields],
            values=settings.get("values") or {},
            mode=settings.get("mode") or "per_user",
            auth=record.get("auth") or {},
            secrets_set=await _secrets_set(p.id) if full else [],
            unsupported_components=content.unsupported,
        )
        return out


@router.get("/plugins/{plugin_id}/skills/{skill}")
async def get_plugin_skill(
    plugin_id: str, skill: str, auth: ChatAuthIdentity = Depends(require_admin_role)
) -> Dict[str, str]:
    """Text of one skill of a plugin, by its slug."""
    from src.skill_registry import skill_registry

    with _errors():
        p, _ = await _seen(auth, plugin_id)
        text = skill_registry.get_skill(skill) if skill in p.skills else None
        if text is None:
            raise PluginError("skill_not_found", f"no skill {skill!r}")
        await manage.ensure_can_manage(auth, manage.RT_SKILL, skill)
        return {"text": text}


class PluginConfigBody(BaseModel):
    """Settings to change; fields left out keep their value."""

    mode: Optional[str] = None
    values: Dict[str, Optional[str]] = Field(default_factory=dict)


@router.put("/plugins/{plugin_id}/config")
async def configure_plugin(
    plugin_id: str,
    body: PluginConfigBody,
    auth: ChatAuthIdentity = Depends(require_admin_role),
) -> Dict[str, Any]:
    """Save who gives the credentials and the values given by the admin."""
    with _errors():
        await _managed(auth, plugin_id)
        await install.configure(
            plugin_id,
            mode=body.mode,
            values=body.values,
            actor=_actor(auth),
            # None = super-admin (or admin auth off).
            target_allowed=await admin_caller_areas(auth) is None,
        )
    return await get_plugin(plugin_id, auth)


class PluginAgentBody(BaseModel):
    """``part``: one skill, server or native tool group of the plugin; the whole
    plugin without."""

    enabled: bool
    part: Optional[str] = None


@router.put("/plugins/{plugin_id}/agents/{agent}")
async def set_plugin_agent(
    plugin_id: str,
    agent: str,
    body: PluginAgentBody,
    auth: ChatAuthIdentity = Depends(require_admin_role),
) -> Dict[str, Any]:
    """Add or remove a plugin, or one ``part`` of it, from a global agent.

    Goes through ``save_profile``, so its checks (agent manageable, parts usable
    by the caller) apply here too.
    """
    from src.agent_profile import profile_manager
    from src.api.admin import ProfileUpdate, _profile_to_dict, save_profile

    with _errors():
        p, _ = await _seen(auth, plugin_id)
        parts = (p.skills, p.mcp_servers, p.native_tool_groups)
        if body.part and not any(body.part in ids for ids in parts):
            raise PluginError("skill_not_found", f"no part {body.part!r}")
    skills, slugs, native = (
        tuple(i for i in ids if body.part in (None, i)) for ids in parts
    )
    items = await asyncio.to_thread(catalog.plugin_catalog)
    profile = profile_manager.get_profile(agent)
    if profile is None:
        raise HTTPException(404, detail={"code": "agent_not_found"})
    data = _profile_to_dict(profile)
    if any("*" in s for s in data["skills"]):
        data["skills"] = profile.resolved_skills()  # patterns cannot be edited

    if not body.enabled and not body.part:
        # What another plugin of the agent needs stays.
        held = {
            (key, i)
            for key in ("skills", "mcp_servers", "native_tool_groups")
            for i in data[key]
        }
        gone = catalog.parts_to_remove(held, p, items)
        skills, slugs, native = (
            tuple(i for i in ids if (key, i) in gone)
            for key, ids in zip(("skills", "mcp_servers", "native_tool_groups"), parts)
        )

    def _change(items: List[str], parts: Any) -> List[str]:
        rest = [i for i in items if body.enabled or i not in parts]
        return rest + [i for i in parts if body.enabled and i not in rest]

    critical = data.get("critical_skills")
    await save_profile(
        ProfileUpdate(
            slug=profile.slug,
            name=data["name"],
            description=data["description"] or "",
            instructions=data["instructions"] or "",
            skills=_change(data["skills"], skills),
            mcp_servers=_change(data["mcp_servers"], slugs),
            native_tool_groups=_change(data["native_tool_groups"], native),
            critical_skills=[s for s in critical if s not in skills]
            if critical and not body.enabled
            else None,
        ),
        auth,
    )
    saved = profile_manager.get_profile(profile.slug)
    return {
        "slug": profile.slug,
        "skills": list(saved.skills or []),
        "mcp_servers": list(saved.mcp_servers or []),
        "native_tool_groups": list(saved.native_tool_groups or []),
    }


@router.delete("/plugins/{plugin_id}")
async def delete_plugin(
    plugin_id: str, auth: ChatAuthIdentity = Depends(require_admin_role)
) -> Dict[str, str]:
    """Remove a plugin with the parts that live in it and their credentials (409
    while an agent uses one, or another plugin links it)."""
    with _errors():
        await compose.remove(plugin_id, auth, actor=_actor(auth))
    return {"status": "success"}


# --- plugins assembled here (super-admin) ---------------------------------------


class ContentBody(BaseModel):
    """Parts by runtime id, from any plugin. ``name`` and ``description`` count only
    for a plugin of the organisation."""

    name: Optional[str] = Field(None, max_length=compose.MAX_NAME)
    description: Optional[str] = Field(None, max_length=compose.MAX_TEXT)
    skills: List[str] = Field(default_factory=list, max_length=500)
    mcp_servers: List[str] = Field(default_factory=list, max_length=500)


@router.post("/plugins", status_code=201)
async def create_plugin(
    body: ContentBody, auth: ChatAuthIdentity = Depends(require_admin_role)
) -> Dict[str, Any]:
    """New plugin made of parts already installed, which stay where they are."""
    with _errors():
        plugin_id = await compose.create(
            body.name or "",
            body.description or "",
            body.skills,
            body.mcp_servers,
            actor=_actor(auth),
        )
    return await get_plugin(plugin_id, auth)


@router.put("/plugins/{plugin_id}/content")
async def set_plugin_content(
    plugin_id: str,
    body: ContentBody,
    auth: ChatAuthIdentity = Depends(require_admin_role),
) -> Dict[str, Any]:
    """Choose what is in a plugin. A part that lived in it gets its own plugin."""
    with _errors():
        await compose.update(
            plugin_id,
            name=body.name,
            description=body.description,
            skills=body.skills,
            mcp_servers=body.mcp_servers,
            actor=_actor(auth),
        )
    return await get_plugin(plugin_id, auth)


class IconsBody(BaseModel):
    """Names to look up: entries of ``market``, or installed plugins."""

    market: Optional[str] = None
    names: List[str] = Field(..., max_length=icons.MAX_PER_CALL)


@router.post("/plugins/icons")
async def plugin_icons(body: IconsBody) -> Dict[str, str]:
    """``{name: data URL}`` of the logos found. Fetched by the server: browsers
    of the admins never contact third parties."""
    jobs: Dict[str, List[str]] = {}
    for name in body.names:
        try:
            if body.market:
                jobs[name] = icons.entry_candidates(
                    *marketplace.entry(body.market, name)
                )
                continue
            record, content = store.record(name), store.loaded(name)
            origin = record.get("origin") or {}
            if origin.get("marketplace"):
                jobs[name] = icons.entry_candidates(
                    *marketplace.entry(origin["marketplace"], origin["name"])
                )
            else:
                jobs[name] = icons.installed_candidates(
                    origin.get("repo"),
                    content.homepage,
                    [s.target for s in content.servers if s.is_remote],
                )
        except PluginError:
            continue  # icons are decoration: the lettered tile stays
    return await icons.resolve(jobs)


# --- marketplaces and installs (super-admin) ------------------------------------


@router.get("/plugin-market")
async def list_marketplaces() -> List[Dict[str, Any]]:
    """Followed marketplaces with their cached catalogs."""
    return await asyncio.to_thread(marketplace.list_markets)


@router.post("/plugin-market/refresh")
async def refresh_marketplaces() -> List[Dict[str, Any]]:
    """Read every catalog again; failures are reported per marketplace."""
    return await marketplace.refresh()


class MarketBody(BaseModel):
    repo: str = Field(..., max_length=300)


@router.post("/plugin-market", status_code=201)
async def add_marketplace(body: MarketBody) -> Dict[str, Any]:
    """Follow another marketplace (``owner/repo`` or its GitHub address)."""
    with _errors():
        return await marketplace.add(body.repo)


@router.delete("/plugin-market/{market_id}")
async def remove_marketplace(market_id: str) -> Dict[str, str]:
    """Stop following a marketplace; plugins installed from it stay."""
    with _errors():
        marketplace.remove(market_id)
    return {"status": "success"}


class StageBody(BaseModel):
    """What to preview: a catalog entry (``market`` + ``name``), a GitHub
    ``link``, or an MCP server (``name`` + ``mcp`` as JSON text). ``plugin``: the
    plugin a link or a server will be added to."""

    market: Optional[str] = None
    name: Optional[str] = Field(None, max_length=120)
    link: Optional[str] = Field(None, max_length=1000)
    mcp: Optional[str] = Field(None, max_length=100_000)
    plugin: Optional[str] = Field(None, max_length=200)


@router.post("/plugin-market/stage")
async def stage_plugin(body: StageBody) -> Dict[str, Any]:
    """Download or build a plugin and describe it; nothing is installed yet."""
    with _errors():
        if body.market and body.name:
            return await staging.stage_market(body.market, body.name)
        if body.plugin:
            await asyncio.to_thread(compose.target, body.plugin)
        if body.link:
            return await staging.stage_link(body.link, body.plugin)
        if body.mcp and body.name:
            return await asyncio.to_thread(
                staging.stage_mcp, body.name, body.mcp, body.plugin
            )
    raise HTTPException(422, detail={"code": "source_invalid"})


@router.post("/plugin-market/stage/upload")
async def stage_uploaded_plugin(
    file: UploadFile = File(...), plugin: Optional[str] = Form(None)
) -> Dict[str, Any]:
    """Same as ``stage_plugin`` for an uploaded ``.zip``, ``.skill`` or ``.md``."""
    data = await file.read(staging.MAX_UPLOAD_BYTES + 1)
    with _errors():
        if plugin:
            await asyncio.to_thread(compose.target, plugin)
        return await asyncio.to_thread(
            staging.stage_upload, file.filename or "", data, plugin
        )


@router.get("/plugin-market/stage/{staging_id}/skills/{skill}")
async def get_staged_skill(staging_id: str, skill: str) -> Dict[str, str]:
    """Text of a skill of a preview, to read before installing."""
    with _errors():
        root, _ = staging.open_staging(staging_id)
        return {"text": staging.skill_text(root, skill)}


@router.delete("/plugin-market/stage/{staging_id}")
async def discard_staged(staging_id: str) -> Dict[str, str]:
    """Drop a preview nobody confirmed."""
    with _errors():
        await asyncio.to_thread(staging.discard, staging_id)
    return {"status": "success"}


class InstallBody(BaseModel):
    """``accept_local_code``: the admin ticked that the plugin's local servers
    run on the AION server without a container."""

    accept_local_code: bool = False


@router.post("/plugin-market/stage/{staging_id}/install")
async def install_staged(
    staging_id: str,
    body: Optional[InstallBody] = None,
    auth: ChatAuthIdentity = Depends(require_admin_role),
) -> Dict[str, Any]:
    """Install exactly the files that were previewed; returns the plugin they are
    in, which is the one they were added to if any."""
    with _errors():
        plugin_id = await install.install(
            staging_id,
            actor=_actor(auth),
            accept_local_code=bool(body and body.accept_local_code),
        )
        parent = store.record(plugin_id).get("parent")
    return await get_plugin(parent or plugin_id, auth)
