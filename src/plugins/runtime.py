"""Spawn policy of the MCP servers that come from plugins.

Called by both stdio spawn sites of ``src/mcp_manager.py``, next to the one of
custom servers; for any other server the inputs come back unchanged.

A plugin is third-party code, so its process starts from the third-party base
environment (no AION secrets), its variables are expanded only from the values
given for this plugin (defaults, the admin's settings, the encrypted credential
store), and the command comes from the installed manifest, not from the
registry entry, which could have been edited.

Secrets of remote servers travel in environment variables: ``mcp-remote``
expands ``${VAR}`` in ``--header``, so they never show in a process list.
"""

from __future__ import annotations

import asyncio
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from . import paths, security, servers, store
from .errors import PluginError
from .mcp_format import ServerDef, expand, is_loopback_url, references, reserved_env

_HEADER_RE = re.compile(r"^[A-Za-z0-9-]{1,100}$")
# Prepared by the spawn code of mcp_manager: per-user home of the process.
_HOME_KEYS = (
    "HOME",
    "USERPROFILE",
    "APPDATA",
    "XDG_CONFIG_HOME",
    "XDG_DATA_HOME",
    "XDG_CACHE_HOME",
)

Spawn = Tuple[str, List[str], Dict[str, str], Optional[str]]


class PluginUnavailable(RuntimeError):
    """A plugin server cannot start (missing settings, plugin removed)."""


async def _values(
    slug: str,
    config: Dict[str, Any],
    defaults: Dict[str, str],
    keys: Dict[str, str],
    user_id: str,
    tenant_id: str,
) -> Dict[str, str]:
    """Settings of this start: defaults and admin values, then credentials.

    With organisation credentials the user's own are never read: a user value
    would otherwise choose where the shared secret goes."""
    from src.runtime.credential_store import get_credential

    out = dict(defaults)
    meta = config["aion_plugin"]
    if meta.get("credential_mode") in (None, "none"):
        return out
    owner = user_id or "default"
    if meta.get("credential_mode") == "org_shared":
        owner = "org_shared"
    for field in meta.get("credential_schema") or []:
        stored_key = str(field.get("key") or "")
        if stored_key not in keys:
            continue
        value = await get_credential(
            owner, slug, stored_key, tenant_id=tenant_id or "default"
        )
        if value not in (None, ""):
            out[keys[stored_key]] = str(value)
    return out


async def _check_user_values(
    slug: str,
    content: Any,
    server: ServerDef,
    record: Dict[str, Any],
    config: Dict[str, Any],
    values: Dict[str, str],
) -> Set[str]:
    """Keys whose value came from a chat user, after refusing the unsafe ones."""
    if config["aion_plugin"].get("credential_mode") != "per_user":
        return set()
    admin = servers.admin_values(content, record)
    locked = security.admin_only_keys(content, server)
    in_args = references(server.args)
    out: Set[str] = set()
    for field in servers.fields_of(content, server):
        value = values.get(field.key)
        if value in (None, "") or value == admin.get(field.key):
            continue
        if field.key in locked:
            values.pop(field.key)  # a schema written before this rule
            continue
        out.add(field.key)
        if not server.is_remote:
            refused = await asyncio.to_thread(
                security.user_value_error,
                value,
                sensitive=field.sensitive,
                in_args=field.key in in_args,
            )
            if refused:
                raise PluginUnavailable(f"MCP '{slug}': {field.key}: {refused}")
    return out


class _Expander:
    """Expands the strings of one server, telling optional from required."""

    def __init__(
        self,
        slug: str,
        values: Dict[str, str],
        required: Set[str],
        root: str,
        data: str,
    ):
        self._slug, self._values, self._required = slug, values, required
        self._root, self._data = root, data

    def __call__(self, text: str) -> Optional[str]:
        """Expanded text, ``None`` when it needs an optional value nobody gave."""
        missing: Set[str] = set()
        out = expand(
            text, self._values, root=self._root, data=self._data, missing=missing
        )
        blocking = sorted(missing & self._required)
        if blocking:
            raise PluginUnavailable(
                f"MCP '{self._slug}' non avviato: valori mancanti "
                f"({', '.join(blocking)}); completa l'integrazione (credenziali mancanti)"
            )
        return out

    def must(self, text: str) -> str:
        """Like ``__call__`` where leaving the text out is impossible."""
        out = self(text)
        if out is None:
            raise PluginUnavailable(
                f"MCP '{self._slug}' non avviato: configurazione incompleta "
                "(credenziali mancanti)"
            )
        return out

    def args(self, raw: List[str]) -> List[str]:
        """Arguments; one without its optional value goes together with the
        ``--flag`` before it."""
        out: List[str] = []
        for text in raw:
            value = self(text)
            if value is not None:
                out.append(value)
            elif out and out[-1].startswith("-") and "=" not in out[-1]:
                out.pop()
        return out


def _base_env(env: Dict[str, Any]) -> Dict[str, str]:
    from src.security.session_env import build_mcp_stdio_base_env

    out = dict(build_mcp_stdio_base_env(first_party=False, always_scrub=True))
    for key in ("DOCKER_HOST", "CONTAINER_HOST"):
        out.pop(key, None)  # third-party code has no business with the engine
    out.update({k: str(env[k]) for k in _HOME_KEYS if env.get(k)})
    out.update(NO_COLOR="1", PYTHONUNBUFFERED="1", FASTMCP_SHOW_SERVER_BANNER="false")
    return out


def _remote_spawn(
    server: ServerDef, text: _Expander, env: Dict[str, str], token: Optional[str]
) -> Tuple[str, List[str]]:
    """Bridge command for a remote server; header values go into ``env``."""
    from src.mcp_remote_install import resolve_remote_bridge_spawn

    url = text.must(str(server.raw["url"])).strip()
    if not url.startswith(("https://", "http://")) or is_loopback_url(url):
        raise PluginUnavailable(f"plugin server address not allowed: {url!r}")
    args = ["node_modules/mcp-remote/dist/proxy.js", url]
    headers = server.raw.get("headers")
    values: Dict[str, str] = {}
    for name, raw in headers.items() if isinstance(headers, dict) else ():
        value = text(str(raw))
        if value and _HEADER_RE.fullmatch(str(name)):
            values[str(name)] = value
    if token:
        values["Authorization"] = f"Bearer {token}"
    for i, (name, value) in enumerate(values.items()):
        env[f"AION_PLUGIN_HEADER_{i}"] = value.replace("\r", "").replace("\n", "")
        args += ["--header", f"{name}:${{AION_PLUGIN_HEADER_{i}}}"]
    if server.raw.get("type") == "sse":
        args += ["--transport", "sse-only"]
    return resolve_remote_bridge_spawn(
        {"args": args, "allow_http": url.startswith("http://")}
    )


def _local_spawn(
    slug: str, server: ServerDef, text: _Expander, root: Path
) -> Tuple[str, List[str]]:
    """Command line of a local server, resolved like the marketplace ones."""
    from src.mcp_manager import MCPManager

    def _in_plugin(arg: str) -> str:
        # Relative files of the plugin: the process does not start in its folder.
        if arg.startswith("-") or not re.search(r"[./]", arg):
            return arg
        path = root / arg
        found = path.is_file() and paths.is_within(root, path)
        return str(path.resolve()) if found else arg

    command = _in_plugin(text.must(str(server.raw["command"])))
    args = [_in_plugin(a) for a in text.args(server.args)]
    return MCPManager.resolve_stdio_spawn_command(
        slug, {"type": "stdio", "command": command, "args": args}
    )


async def prepare_plugin_spawn(
    slug: str,
    config: Dict[str, Any],
    command: str,
    args: List[str],
    env: Dict[str, Any],
    *,
    user_id: str,
    tenant_id: str,
) -> Spawn:
    """``(command, args, env, cwd)`` of a plugin server; see the module docstring.

    Raises ``PluginUnavailable`` when something it needs is missing.
    """
    if not servers.is_plugin_config(config):
        return command, args, env, None
    meta = config["aion_plugin"]
    plugin_id = str(meta.get("plugin") or "")
    try:
        record, content = store.record(plugin_id), store.loaded(plugin_id)
        root = store.root(plugin_id).resolve()
    except (PluginError, OSError) as exc:
        raise PluginUnavailable(f"MCP '{slug}': {exc}") from exc
    server = servers.server_slugs(plugin_id, content).get(slug)
    if server is None:
        raise PluginUnavailable(f"MCP '{slug}' is no longer part of {plugin_id}")

    data = (paths.plugin_data_dir(plugin_id) / (user_id or "default")).resolve()
    data.mkdir(parents=True, exist_ok=True)
    fields = servers.fields_of(content, server)
    values = await _values(
        slug,
        config,
        servers.admin_values(content, record),
        {servers.credential_key(f.key): f.key for f in fields},
        user_id,
        tenant_id,
    )
    from_user = await _check_user_values(slug, content, server, record, config, values)
    text = _Expander(
        slug, values, {f.key for f in fields if f.required}, str(root), str(data)
    )
    new_env = _base_env(env)
    # A remote server runs nothing of the plugin: its ``env`` would only steer
    # the bridge, which is AION's.
    declared = None if server.is_remote else server.raw.get("env")
    for key, raw in declared.items() if isinstance(declared, dict) else ():
        if reserved_env(str(key)):
            continue
        value = text(str(raw))
        if value not in (None, ""):
            new_env[str(key)] = value
    if server.is_remote:
        token = None
        if meta.get("auth") == "oauth2":
            token = str(env.get(str(config.get("auth_env_var"))) or "")
        cmd, cmd_args = _remote_spawn(server, text, new_env, token)
        url = text.must(str(server.raw["url"])).strip()
        refused = await asyncio.to_thread(
            security.address_error,
            url,
            private_ok=not (from_user & references(server.raw.get("url"))),
        )
        if refused:
            raise PluginUnavailable(f"MCP '{slug}': {refused}")
    else:
        from src.mcp_custom import settings as custom_settings

        if custom_settings.force_disabled():
            raise PluginUnavailable(
                f"MCP '{slug}' not started: AION_CUSTOM_MCP_FORCE_DISABLE=1"
            )
        cmd, cmd_args = _local_spawn(slug, server, text, root)
    from src.mcp_manager import _adjust_stdio_spawn_env

    _adjust_stdio_spawn_env(new_env, cmd)
    return cmd, cmd_args, new_env, str(data)
