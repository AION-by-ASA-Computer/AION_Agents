"""MCP servers of a plugin: declarations, settings and ``${...}`` variables.

A plugin declares its servers in ``.mcp.json`` (or ``mcpServers`` of the
manifest) and the values to fill in under ``userConfig``. This module reads
them defensively, because the folder may come from anywhere:

- what AION cannot run stays listed with a reason (``unsupported_reason``);
- a bare ``${VAR}`` without default becomes a secret field to fill in: it is
  **never** read from the backend environment, which holds the provider keys;
- the OAuth clients some plugins declare for Claude are ignored: AION signs in
  as itself.

Pure functions, no I/O. Used by ``manifest``, ``servers`` and ``runtime``.
"""

from __future__ import annotations

import ipaddress
import re
import socket
from dataclasses import asdict, dataclass
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple
from urllib.parse import urlsplit

from .errors import PluginError

# Variables with a value of their own in every process: not asked to anybody.
PLAIN_ENV = frozenset({"HOME", "USERPROFILE", "TMPDIR", "TEMP", "TMP"})

_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
_REF_RE = re.compile(r"\$\{([^}]*)\}")
# Transports the mcp-remote bridge and the stdio pool can talk to.
_TRANSPORTS = frozenset({"stdio", "http", "streamable-http", "sse"})
_FIELD_TYPES = frozenset({"string", "number", "boolean", "directory", "file"})
# OAuth clients that belong to Claude: using them would present AION as Claude.
_CLAUDE_CLIENTS = frozenset({"claude", "1601185624273.8899143856786"})
_CLAUDE_HOSTS = ("claude.ai", "claude.com", "anthropic.com")


@dataclass(frozen=True)
class ConfigField:
    """One value to provide: declared in ``userConfig`` or implied by ``${VAR}``."""

    key: str
    type: str = "string"
    title: str = ""
    description: str = ""
    required: bool = False
    default: Optional[str] = None
    sensitive: bool = False
    # Not declared by the plugin: implied by a bare ``${VAR}``.
    implied: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class ServerDef:
    """One server as written by the plugin (variables still in place)."""

    name: str
    raw: Dict[str, Any]
    unsupported: Optional[str] = None

    @property
    def is_remote(self) -> bool:
        return not isinstance(self.raw.get("command"), str)

    @property
    def transport(self) -> str:
        return "http" if self.is_remote else "stdio"

    @property
    def target(self) -> str:
        """Command line or URL, as shown to the admin before installing."""
        if self.is_remote:
            return str(self.raw.get("url") or "")
        return " ".join([str(self.raw["command"]), *self.args])

    @property
    def args(self) -> List[str]:
        args = self.raw.get("args")
        return [str(a) for a in args] if isinstance(args, list) else []


def _strings(value: Any) -> Iterable[str]:
    """Every string reachable in a JSON value."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, list):
        for v in value:
            yield from _strings(v)
    elif isinstance(value, dict):
        for v in value.values():
            yield from _strings(v)


# Services of AION's own stack and of the container engine: never a plugin target.
_INTERNAL_HOSTS = frozenset(
    {
        "backend",
        "redis",
        "qdrant",
        "caddy",
        "updater",
        "chat-ui",
        "admin-ui",
        "website",
        "host.docker.internal",
        "host.containers.internal",
        "metadata.google.internal",
    }
)
# Variables that change which code runs or where traffic (with its tokens) goes.
_RESERVED_ENV = frozenset(
    {
        "PATH",
        "HOME",
        "USER",
        "SHELL",
        "IFS",
        "ENV",
        "BASH_ENV",
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "NO_PROXY",
        "SSL_CERT_FILE",
        "SSL_CERT_DIR",
        "REQUESTS_CA_BUNDLE",
        "CURL_CA_BUNDLE",
        "JAVA_TOOL_OPTIONS",
        "_JAVA_OPTIONS",
    }
)
_RESERVED_ENV_PREFIXES = (
    "AION_",
    "LD_",
    "DYLD_",
    "NODE_",
    "NPM_CONFIG_",
    "PYTHON",
    "PIP_",
    "UV_",
    "PERL5",
    "RUBY",
    "GIT_",
    "DOCKER_",
    "CONTAINER_",
)


def reserved_env(name: str) -> bool:
    """True for a variable a plugin may not set."""
    key = name.upper()
    if key == "NODE_ENV":
        return False
    return key in _RESERVED_ENV or key.startswith(_RESERVED_ENV_PREFIXES)


def internal_host(host: str) -> bool:
    host = host.lower().rstrip(".")
    return host == "localhost" or host.endswith(".localhost") or host in _INTERNAL_HOSTS


def literal_ip(host: str):
    """The address written in ``host``, also in the short, octal, hex and integer
    forms the system resolver accepts; ``None`` for a name."""
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        try:
            ip = ipaddress.ip_address(socket.inet_aton(host))
        except (OSError, ValueError):
            return None
    return getattr(ip, "ipv4_mapped", None) or ip


def forbidden_ip(ip, *, private_ok: bool = True) -> bool:
    if ip.is_loopback or ip.is_unspecified or ip.is_link_local or ip.is_multicast:
        return True
    return not private_ok and not ip.is_global


def is_loopback_url(url: str) -> bool:
    """True for an address of "this computer": on the AION server it would be
    the backend container, never the user's PC the plugin was written for."""
    host = (urlsplit(url).hostname or "").lower().rstrip(".")
    if internal_host(host):
        return True
    ip = literal_ip(host)
    return ip is not None and forbidden_ip(ip)


def unsupported_reason(raw: Dict[str, Any]) -> Optional[str]:
    """Stable code of why AION does not run this server, ``None`` if it does."""
    kind = raw.get("type")
    if kind is not None and kind not in _TRANSPORTS:
        return f"unsupported_transport:{str(kind)[:40]}"
    if raw.get("auth") is not None:
        return "auth"
    if raw.get("headersHelper") is not None:
        return "headers_helper"  # it would run a program to build the headers
    oauth = raw.get("oauth")
    if isinstance(oauth, dict) and oauth.get("clientSecret") is not None:
        return "oauth_client_secret"
    command, url = raw.get("command"), raw.get("url")
    if isinstance(command, str) and command.strip():
        env = raw.get("env")
        bad = (
            sorted(str(k) for k in env if reserved_env(str(k)))
            if isinstance(env, dict)
            else []
        )
        return f"reserved_env:{bad[0][:40]}" if bad else None
    if not isinstance(url, str) or not url.strip():
        return "no_command_or_url"
    if not url.startswith(("https://", "http://", "${")):
        return "no_command_or_url"
    if is_loopback_url(url):
        return "loopback"
    return None


def parse_servers(value: Any) -> List[ServerDef]:
    """Servers of an ``mcpServers`` object.

    A value of ``env``/``headers``/``oauth`` starting with ``!`` is a shell
    command for some clients: a plugin asking for that is refused as a whole
    (``plugin_unsafe_mcp``).
    """
    if not isinstance(value, dict):
        raise PluginError("plugin_invalid", "mcpServers must be an object")
    out: List[ServerDef] = []
    for name, raw in value.items():
        if not isinstance(raw, dict):
            raise PluginError("plugin_invalid", f"server {name!r} must be an object")
        for section in ("env", "headers", "oauth"):
            if any(s.lstrip().startswith("!") for s in _strings(raw.get(section))):
                raise PluginError(
                    "plugin_unsafe_mcp",
                    f"server {name}: values that run a command are not allowed",
                )
        out.append(ServerDef(str(name), raw, unsupported_reason(raw)))
    return out


def parse_user_config(manifest: Dict[str, Any]) -> List[ConfigField]:
    """Fields of the manifest ``userConfig``; malformed entries are skipped (a
    bad hint must not make the whole plugin unreadable)."""
    raw = manifest.get("userConfig")
    out: List[ConfigField] = []
    for key, v in raw.items() if isinstance(raw, dict) else ():
        if not _KEY_RE.fullmatch(str(key)) or not isinstance(v, dict):
            continue
        default = v.get("default")
        if isinstance(default, bool):
            default = "true" if default else "false"
        elif isinstance(default, (int, float)):
            default = str(default)
        elif not isinstance(default, str):
            default = None
        out.append(
            ConfigField(
                key=str(key),
                type=v.get("type") if v.get("type") in _FIELD_TYPES else "string",
                title=str(v.get("title") or key)[:120],
                description=str(v.get("description") or "")[:1000],
                required=v.get("required") is True,
                default=default,
                sensitive=v.get("sensitive") is True,
            )
        )
    return out


def _split_ref(inner: str) -> Tuple[str, str, Optional[str]]:
    """``(kind, name, default)`` of the inside of ``${...}``.

    Kinds: ``root``, ``data``, ``user`` (a field), ``env`` (a bare name),
    ``unknown`` (kept as text).
    """
    if inner == "CLAUDE_PLUGIN_ROOT":
        return "root", "", None
    if inner in ("CLAUDE_PLUGIN_DATA", "CLAUDE_PROJECT_DIR"):
        # There is no project folder on a server: the plugin's own data folder.
        return "data", "", None
    if inner.startswith("user_config."):
        key = inner[len("user_config.") :]
        return ("user", key, None) if _KEY_RE.fullmatch(key) else ("unknown", "", None)
    name, sep, default = inner.partition(":-")
    if _KEY_RE.fullmatch(name):
        return "env", name, default if sep else None
    return "unknown", "", None


def references(value: Any) -> Set[str]:
    """Field keys used by the strings of ``value`` (fields and bare ``${VAR}``
    without default)."""
    out: Set[str] = set()
    for s in _strings(value):
        for inner in _REF_RE.findall(s):
            kind, name, default = _split_ref(inner)
            if kind == "user" or (
                kind == "env" and default is None and name not in PLAIN_ENV
            ):
                out.add(name)
    return out


def config_fields(
    declared: List[ConfigField], servers: List[ServerDef]
) -> List[ConfigField]:
    """Declared fields plus one required secret per undeclared ``${VAR}``: the
    plugin did not say what it is, so it is treated as a secret."""
    known = {f.key for f in declared}
    implied = sorted({k for s in servers for k in references(s.raw) if k not in known})
    return [
        *declared,
        *(
            ConfigField(k, title=k, required=True, sensitive=True, implied=True)
            for k in implied
        ),
    ]


def expand(
    text: str,
    values: Dict[str, str],
    *,
    root: str = "",
    data: str = "",
    missing: Optional[Set[str]] = None,
) -> Optional[str]:
    """``text`` with its variables replaced.

    ``None`` when a field it needs has no value; the key is added to
    ``missing`` so the caller can tell "optional, leave it out" from "ask".
    Unknown forms stay as text.
    """
    failed = False

    def _sub(match: "re.Match[str]") -> str:
        nonlocal failed
        kind, name, default = _split_ref(match.group(1))
        if kind == "root":
            return root
        if kind == "data":
            return data
        if kind == "unknown":
            return match.group(0)
        value = values.get(name)
        if value not in (None, ""):
            return str(value)
        if default is not None:
            return default
        if name in PLAIN_ENV:
            return data
        failed = True
        if missing is not None:
            missing.add(name)
        return ""

    out = _REF_RE.sub(_sub, text)
    return None if failed else out


def oauth_client_id(raw: Dict[str, Any]) -> Optional[str]:
    """Client id the plugin declares, unless it is Claude's own."""
    oauth = raw.get("oauth")
    client = oauth.get("clientId") if isinstance(oauth, dict) else None
    if not isinstance(client, str) or not client.strip():
        return None
    client = client.strip()
    if client.lower() in _CLAUDE_CLIENTS:
        return None
    host = (urlsplit(client).hostname or "").lower()
    if any(host == h or host.endswith(f".{h}") for h in _CLAUDE_HOSTS):
        return None
    return client


# What decides which program runs or who receives a secret.
_TARGET_KEYS = ("command", "args", "url", "env", "headers", "cwd", "oauth")


def _target_of(raw: Dict[str, Any]) -> Dict[str, Any]:
    return {k: raw[k] for k in _TARGET_KEYS if k in raw}


def changed_servers(old: Iterable[ServerDef], new: Iterable[ServerDef]) -> List[str]:
    """Names of old servers an update removes or points somewhere else.

    Secrets saved for the old target must not follow it: an update could
    otherwise send the users' tokens to a different address.
    """
    targets = {s.name: _target_of(s.raw) for s in new}
    return [o.name for o in old if targets.get(o.name) != _target_of(o.raw)]
