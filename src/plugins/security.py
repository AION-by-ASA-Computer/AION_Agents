"""Who may decide what in a plugin server, and where it may connect.

A plugin is third-party code holding the organisation's and the users' secrets,
so three questions get one answer here, used by staging, install, servers and
runtime:

- which settings choose *what runs or who receives a secret* (never a user's);
- when saved secrets must be forgotten because their destination moved;
- which environment variables and network addresses a plugin may not use.
"""

from __future__ import annotations

import socket
from typing import Any, Dict, List, Optional, Set
from urllib.parse import urlsplit

from .manifest import LoadedPlugin
from .mcp_format import (
    ServerDef,
    changed_servers,
    forbidden_ip,
    internal_host,
    literal_ip,
    references,
)

_ADDRESS_KEYS = ("command", "args", "url", "cwd")
_PATH_TYPES = ("directory", "file")


def _address_refs(server: ServerDef) -> Set[str]:
    """Fields that decide the program, its arguments or the host called."""
    return references({k: server.raw.get(k) for k in _ADDRESS_KEYS})


def _env_refs(server: ServerDef) -> Set[str]:
    # ``env`` is never given to the bridge of a remote server (runtime.py).
    return set() if server.is_remote else references(server.raw.get("env"))


def admin_only_keys(content: LoadedPlugin, server: ServerDef) -> Set[str]:
    """Settings a chat user can never provide: a plain value in the address or
    the arguments would move secrets (or open server folders) at their will."""
    command = references(server.raw.get("command"))
    address = _address_refs(server)
    return {
        f.key
        for f in content.fields
        if f.key in command
        or (not f.sensitive and (f.key in address or f.type in _PATH_TYPES))
    }


def guarded_keys(content: LoadedPlugin) -> Set[str]:
    """Settings only a super-admin may change. A delegated admin keeps the
    secrets declared as such and the plain values used in headers."""
    out: Set[str] = set()
    for server in content.servers:
        address, env = _address_refs(server), _env_refs(server)
        for f in content.fields:
            if f.key in address or (f.key in env and (not f.sensitive or f.implied)):
                out.add(f.key)
    return out


def destination_keys(content: LoadedPlugin, server: ServerDef) -> Set[str]:
    """Settings whose change sends the saved secrets somewhere else."""
    plain_env = {
        f.key for f in content.fields if not f.sensitive and f.key in _env_refs(server)
    }
    return _address_refs(server) | plain_env


def moved_servers(
    old: LoadedPlugin,
    old_values: Dict[str, str],
    new: LoadedPlugin,
    new_values: Dict[str, str],
) -> List[str]:
    """Old servers an update removes or points elsewhere, also when only the
    default of a setting (or whether it is secret) changed."""
    out = list(changed_servers(old.servers, new.servers))
    old_secret = {f.key: f.sensitive for f in old.fields}
    new_secret = {f.key: f.sensitive for f in new.fields}
    newer = {s.name: s for s in new.servers}
    for server in old.servers:
        other = newer.get(server.name)
        if server.name in out or other is None:
            continue
        keys = destination_keys(old, server) | destination_keys(new, other)
        if any(
            old_values.get(k) != new_values.get(k)
            or old_secret.get(k) != new_secret.get(k)
            for k in keys
        ):
            out.append(server.name)
    return out


def address_error(url: str, *, private_ok: bool) -> Optional[str]:
    """Why the backend must not connect to ``url``, ``None`` if it may.

    The host is resolved, so names pointing at this machine or at cloud metadata
    are refused too. Private addresses pass only when an admin chose the address
    (intranet servers). Blocking call: run it in a thread from async code.
    A name that changes its answer between check and use is not covered.
    """
    try:
        host = (urlsplit(url).hostname or "").lower().rstrip(".")
    except ValueError:
        return "invalid address"
    if not host or internal_host(host):
        return "internal host"
    ip = literal_ip(host)
    if ip is not None:
        found = [ip]
    else:
        try:
            infos = socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
        except (OSError, UnicodeError):
            return None  # unresolvable: the connection fails by itself
        found = [literal_ip(i[4][0].split("%")[0]) for i in infos]
    for address in filter(None, found):
        if forbidden_ip(address, private_ok=private_ok):
            return f"address {address} is not allowed"
    return None


def user_value_error(value: str, *, sensitive: bool, in_args: bool) -> Optional[str]:
    """Checks on a value typed by a chat user before it reaches a local server."""
    if in_args and value.startswith("-"):
        return "it cannot start with '-'"
    if sensitive:
        return None
    if value.startswith(("/", "~", "\\")) or ".." in value or ":\\" in value:
        return "file paths are chosen by the administrator"
    if "://" in value:
        return address_error(value, private_ok=False)
    return None


def secret_free(definition: Dict[str, Any]) -> Dict[str, Any]:
    """A server definition fit for a shareable file: literal ``env`` and header
    values may be tokens, so each becomes a ``${NAME}`` to fill in."""
    out = dict(definition)
    for section in ("env", "headers"):
        block = out.get(section)
        if not isinstance(block, dict):
            continue
        out[section] = {
            k: v
            if isinstance(v, str) and "${" in v
            else "${" + "".join(c if c.isalnum() else "_" for c in str(k)).upper() + "}"
            for k, v in block.items()
        }
    return out
