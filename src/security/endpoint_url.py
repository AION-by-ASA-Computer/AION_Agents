"""Outbound model-endpoint URL validation (SSRF guard).

Resolves hostnames and validates all returned addresses. Link-local/cloud
metadata, multicast, reserved and unspecified addresses are always refused;
private/loopback/LAN addresses are allowed only when ``allow_private=True``
(trusted admin/on-prem configuration, e.g. ``http://vllm:8000``).
"""

from __future__ import annotations

import ipaddress
import socket
from typing import Any, List, Optional
from urllib.parse import urlsplit

_METADATA_HOSTS = frozenset(
    {
        "metadata",
        "metadata.google.internal",
        "metadata.goog",
        "instance-data",
        "169.254.169.254",
        "fd00:ec2::254",
    }
)
_PRIVATE_SUFFIXES = (".local", ".internal", ".lan", ".home.arpa", ".docker")


def _unwrap_ip(addr):
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        return addr.ipv4_mapped
    return addr


def parse_ip_literal(host: str):
    """Parse normal IPv4/IPv6 plus legacy IPv4 forms (127.1, 2130706433)."""
    raw = (host or "").strip().strip("[]").rstrip(".")
    if not raw:
        return None
    try:
        return _unwrap_ip(ipaddress.ip_address(raw))
    except ValueError:
        pass
    if ":" not in raw:
        try:
            return ipaddress.IPv4Address(socket.inet_aton(raw))
        except OSError:
            pass
    return None


def _is_forbidden_always(addr) -> bool:
    addr = _unwrap_ip(addr)
    if addr.is_loopback:
        return False  # allowed only with allow_private (checked separately)
    return bool(
        addr.is_link_local
        or addr.is_multicast
        or addr.is_reserved
        or addr.is_unspecified
    )


def resolve_host_ips(host: str, port: int | None = None) -> list:
    literal = parse_ip_literal(host)
    if literal is not None:
        return [literal]
    hostname = (host or "").strip().rstrip(".")
    if not hostname:
        return []
    try:
        infos = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    except OSError:
        return []
    out = []
    seen = set()
    for info in infos:
        raw = info[4][0]
        try:
            ip = _unwrap_ip(ipaddress.ip_address(str(raw).split("%", 1)[0]))
        except ValueError:
            continue
        if str(ip) not in seen:
            seen.add(str(ip))
            out.append(ip)
    return out


def validate_ips(ips: List[Any], *, allow_private: bool) -> None:
    """Raise ValueError when any resolved IP violates the endpoint policy."""
    for ip in ips:
        if _is_forbidden_always(ip):
            raise ValueError("url_not_allowed")
        if not allow_private and not ip.is_global:
            raise ValueError("private_url_not_allowed")


def validate_connection_host(
    host: str, port: Optional[int], *, allow_private: bool
) -> list:
    """Resolve at connection time (no DNS-rebinding TOCTOU) and validate IPs."""
    if (host or "").strip().lower().rstrip(".") in _METADATA_HOSTS:
        raise ValueError("url_not_allowed")
    ips = resolve_host_ips(host, port)
    if not ips:
        raise ValueError("host_resolution_failed")
    validate_ips(ips, allow_private=allow_private)
    return ips


class ValidatingNetworkBackend:
    """httpcore network backend that validates every TCP connect and pins the IP.

    URL validation at configuration time is not enough: a hostname can resolve
    to a public IP when saved and to a private IP when the request is sent.
    Resolving once here and connecting to the validated IP closes that gap.
    """

    def __init__(self, *, allow_private: bool) -> None:
        from httpcore._backends.anyio import AnyIOBackend

        self._backend: Any = AnyIOBackend()
        self.allow_private = bool(allow_private)

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: Optional[float] = None,
        local_address: Optional[str] = None,
        socket_options: Any = None,
    ) -> Any:
        from httpcore import ConnectError

        try:
            ips = validate_connection_host(host, port, allow_private=self.allow_private)
        except ValueError as exc:
            raise ConnectError(f"endpoint blocked: {exc}") from exc
        last: Optional[BaseException] = None
        for ip in ips:
            try:
                return await self._backend.connect_tcp(
                    str(ip),
                    port,
                    timeout=timeout,
                    local_address=local_address,
                    socket_options=socket_options,
                )
            except Exception as exc:  # noqa: BLE001 - try the next validated IP
                last = exc
        raise ConnectError(f"connection failed: {type(last).__name__ if last else ''}")

    async def connect_unix_socket(self, *args: Any, **kwargs: Any) -> Any:
        from httpcore import ConnectError

        raise ConnectError("unix sockets are not allowed for endpoints")

    async def sleep(self, seconds: float) -> None:
        await self._backend.sleep(seconds)


def safe_async_client(*, allow_private: bool = False, **kwargs: Any) -> Any:
    """Return an ``httpx.AsyncClient`` that blocks DNS-rebinding SSRF.

    The real client's transport network backend resolves the hostname at
    connection time, validates every IP against the policy and connects to the
    validated IP directly (never re-resolving inside httpcore/anyio). Test
    doubles that replace ``httpx.AsyncClient`` with a simpler signature remain
    supported.
    """
    import httpx

    client_kwargs = dict(kwargs)
    try:
        client = httpx.AsyncClient(trust_env=False, **client_kwargs)
    except TypeError:
        client = httpx.AsyncClient(**client_kwargs)
    transport = getattr(client, "_transport", None)
    pool = getattr(transport, "_pool", None)
    if pool is not None and hasattr(pool, "_network_backend"):
        pool._network_backend = ValidatingNetworkBackend(allow_private=allow_private)
    if hasattr(client, "_mounts"):
        client._mounts = {}
    return client


def validate_endpoint_url(
    value: str, *, allow_private: bool = True, section: str = "endpoint"
) -> str:
    """Return the stripped URL or raise ValueError with a stable reason."""
    raw = (value or "").strip()
    try:
        parsed = urlsplit(raw)
        port = parsed.port
    except ValueError as exc:
        raise ValueError("invalid_url") from exc
    scheme = (parsed.scheme or "").lower()
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if (
        scheme not in ("http", "https")
        or not host
        or parsed.username
        or parsed.password
    ):
        raise ValueError("invalid_url")
    if host in _METADATA_HOSTS:
        raise ValueError("url_not_allowed")
    # Normalize legacy numeric IPv4 forms (127.1, 2130706433, 0x7f000001...).
    literal = parse_ip_literal(host)
    if literal is not None:
        if _is_forbidden_always(literal):
            raise ValueError("url_not_allowed")
        if not allow_private and not literal.is_global:
            raise ValueError("private_url_not_allowed")
        return raw

    ips = resolve_host_ips(host, port)
    if ips:
        for ip in ips:
            if _is_forbidden_always(ip):
                raise ValueError("url_not_allowed")
            if not allow_private and not ip.is_global:
                raise ValueError("private_url_not_allowed")
        return raw

    # Unresolved hostname: block internal-looking names and single-label
    # service names (qdrant, redis, ...) for non-private callers. Multi-label
    # public-looking test/development names stay allowed if syntax is valid.
    if not allow_private and (host == "localhost" or host.endswith(_PRIVATE_SUFFIXES)):
        raise ValueError("private_url_not_allowed")
    if not allow_private and "." not in host:
        raise ValueError("private_url_not_allowed")
    return raw
