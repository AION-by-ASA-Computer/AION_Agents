"""SSRF-safe HTTP page fetcher used by ``POST /v1/tools/web-fetch``.

Role: lets an integration (AION Apps) read a public web page through AION Agents
without turning the backend into a proxy for the internal network. Every hop
(the first request and each redirect) is validated *before* any connection:

* scheme must be ``http``/``https``, no ``user:pass@`` in the URL, only
  standard ports (80/443 unless ``AION_TOOLS_WEB_FETCH_PORTS`` says otherwise);
* the hostname is resolved here and **every** returned address must be globally
  routable (no loopback, private, link-local/cloud-metadata, CGNAT, multicast,
  reserved, or IPv4-mapped IPv6 variants of those);
* the connection is then pinned to the validated IP (the original hostname is
  kept for ``Host``/SNI/certificate checks), so a DNS rebinding answer between
  check and connect cannot redirect the request to a private address;
* redirects are followed manually (bounded) and re-validated at each hop;
* total time and body size are capped; env proxies are ignored on purpose.

Host allow-lists configured by the admin are enforced by the caller through the
``url_allowed`` hook, which also runs on every redirect target.
"""

from __future__ import annotations

import asyncio
import ipaddress
import os
import socket
import time
import zlib
from dataclasses import dataclass
from typing import Callable, List, Optional
from urllib.parse import urljoin, urlsplit, urlunsplit

import httpx

_REDIRECT_CODES = {301, 302, 303, 307, 308}
_USER_AGENT = "AION-Agent/1.0 (+https://github.com/aion-agent; tools-web-fetch)"


class FetchBlocked(Exception):
    """The URL (or a redirect target) is not allowed; ``code`` is machine readable."""

    def __init__(self, code: str, message: str = ""):
        super().__init__(message or code)
        self.code = code


class FetchFailed(Exception):
    """Transport-level failure (timeout, TLS, HTTP error); ``code`` is machine readable."""

    def __init__(self, code: str, message: str = ""):
        super().__init__(message or code)
        self.code = code


@dataclass
class FetchedPage:
    """Result of a successful fetch: final URL, content type and (truncated) body."""

    url: str
    content_type: str
    body: bytes
    truncated: bool


_EMBEDDING_V6_NETS = (
    ipaddress.ip_network("64:ff9b::/96"),
    ipaddress.ip_network("64:ff9b:1::/48"),
    ipaddress.ip_network("::/96"),
)


def _allowed_ports() -> set[int]:
    """Ports a fetch may target (default 80/443); override via env for special setups."""
    raw = (os.getenv("AION_TOOLS_WEB_FETCH_PORTS") or "80,443").split(",")
    ports = {int(p) for p in (x.strip() for x in raw) if p.isdigit()}
    return ports or {80, 443}


def ip_is_public(ip: str) -> bool:
    """True only for globally routable unicast addresses (IPv4-mapped IPv6 unwrapped)."""
    try:
        addr = ipaddress.ip_address(ip.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(addr, ipaddress.IPv6Address):
        # NAT64 (64:ff9b::/96, 64:ff9b:1::/48) and IPv4-compatible (::/96) forms
        # embed an IPv4 address that a translator could route to a private host:
        # refuse them outright instead of trying to unwrap them.
        if any(addr in net for net in _EMBEDDING_V6_NETS):
            return False
        if addr.ipv4_mapped is not None:
            addr = addr.ipv4_mapped
    # ``is_global`` already excludes private, loopback, link-local (169.254.x,
    # which carries cloud metadata), CGNAT 100.64/10, reserved and unspecified.
    return addr.is_global and not addr.is_multicast


def _resolve(host: str, port: int) -> List[str]:
    """Blocking DNS resolution (kept module-level so tests can replace it offline)."""
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return list(dict.fromkeys(i[4][0] for i in infos))


async def resolve_public_addresses(host: str, port: int) -> List[str]:
    """Resolve ``host`` and return its addresses, raising if any is non-public."""
    # A literal IP needs no DNS, but must pass the same public-address test.
    try:
        ipaddress.ip_address(host)
        addrs = [host]
    except ValueError:
        try:
            addrs = await asyncio.to_thread(_resolve, host, port)
        except OSError as exc:
            raise FetchFailed("dns_failure", f"cannot resolve host: {exc}") from exc
    if not addrs:
        raise FetchFailed("dns_failure", "host has no address")
    # All answers must be public: a mixed answer could be picked by the OS later.
    if not all(ip_is_public(a) for a in addrs):
        raise FetchBlocked("blocked_address", "target resolves to a non-public address")
    return addrs


def validate_url(url: str) -> tuple[str, str, int]:
    """Syntactic URL checks; returns ``(scheme, host, port)`` or raises ``FetchBlocked``."""
    try:
        parts = urlsplit(url.strip())
        port = parts.port
    except ValueError as exc:
        raise FetchBlocked("invalid_url", "malformed URL") from exc
    if parts.scheme not in ("http", "https"):
        raise FetchBlocked("invalid_scheme", "only http and https are allowed")
    if not parts.hostname:
        raise FetchBlocked("invalid_url", "missing host")
    if parts.username or parts.password:
        raise FetchBlocked("invalid_url", "credentials in URL are not allowed")
    port = port or (443 if parts.scheme == "https" else 80)
    if port not in _allowed_ports():
        raise FetchBlocked("blocked_port", f"port {port} is not allowed")
    return parts.scheme, parts.hostname, port


def _pinned_request_url(url: str, ip: str, port: int) -> str:
    """Rewrite ``url`` so the TCP connection targets the validated ``ip``."""
    parts = urlsplit(url)
    ip_host = f"[{ip}]" if ":" in ip else ip
    default = 443 if parts.scheme == "https" else 80
    netloc = ip_host if port == default else f"{ip_host}:{port}"
    return urlunsplit((parts.scheme, netloc, parts.path or "/", parts.query, ""))


async def safe_fetch(
    url: str,
    *,
    timeout: float,
    max_bytes: int,
    max_redirects: int = 5,
    url_allowed: Optional[Callable[[str], Optional[str]]] = None,
    transport: Optional[httpx.AsyncBaseTransport] = None,
) -> FetchedPage:
    """Fetch ``url`` safely (see module docstring).

    ``url_allowed`` returns an error code (e.g. ``url_not_in_allowlist``) to
    refuse a URL, or ``None``; it is evaluated on the first URL and on every
    redirect target. ``transport`` exists only so tests can run without network.
    Raises ``FetchBlocked`` for policy refusals and ``FetchFailed`` otherwise.
    """
    deadline = time.monotonic() + timeout
    current = url.strip()
    # trust_env=False: HTTP(S)_PROXY from the environment must not bypass pinning.
    async with httpx.AsyncClient(
        transport=transport, trust_env=False, follow_redirects=False
    ) as client:
        for _ in range(max_redirects + 1):
            scheme, host, port = validate_url(current)
            if url_allowed is not None:
                denied = url_allowed(current)
                if denied:
                    raise FetchBlocked(denied, "URL not allowed by admin policy")
            addrs = await resolve_public_addresses(host, port)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise FetchFailed("timeout", "fetch time limit exceeded")
            req_url = _pinned_request_url(current, addrs[0], port)
            headers = {
                "User-Agent": _USER_AGENT,
                "Accept-Encoding": "gzip, deflate",
                "Host": urlsplit(current).netloc,
            }
            # sni_hostname keeps TLS SNI and certificate validation on the real host.
            ext = {"sni_hostname": host} if scheme == "https" else {}
            try:
                async with asyncio.timeout(remaining):
                    async with client.stream(
                        "GET", req_url, headers=headers, extensions=ext
                    ) as resp:
                        if resp.status_code in _REDIRECT_CODES:
                            loc = resp.headers.get("location")
                            if not loc:
                                raise FetchFailed(
                                    "bad_redirect", "redirect without Location"
                                )
                            current = urljoin(current, loc)
                            continue
                        if resp.status_code >= 400:
                            raise FetchFailed(
                                "upstream_http_error", f"HTTP {resp.status_code}"
                            )
                        enc = (
                            (resp.headers.get("content-encoding") or "").strip().lower()
                        )
                        if enc not in ("", "identity", "gzip", "x-gzip", "deflate"):
                            raise FetchFailed(
                                "unsupported_encoding", f"content-encoding {enc}"
                            )
                        # Read the raw (still compressed) stream and inflate it
                        # ourselves with a hard output cap, so a decompression
                        # bomb can never expand beyond ``max_bytes`` in memory.
                        inflater = zlib.decompressobj(47) if enc else None
                        out = bytearray()
                        raw_size = 0
                        truncated = False
                        async for chunk in resp.aiter_raw():
                            raw_size += len(chunk)
                            if inflater is None:
                                out += chunk
                            else:
                                try:
                                    data = chunk
                                    while data and len(out) <= max_bytes:
                                        out += inflater.decompress(
                                            data, max_bytes + 1 - len(out)
                                        )
                                        data = inflater.unconsumed_tail
                                except zlib.error as exc:
                                    raise FetchFailed(
                                        "bad_encoding", "invalid compressed body"
                                    ) from exc
                            if len(out) > max_bytes or raw_size > max_bytes * 4:
                                truncated = True
                                break
                        body = bytes(out[:max_bytes])
                        return FetchedPage(
                            url=current,
                            content_type=(
                                resp.headers.get("content-type") or ""
                            ).lower(),
                            body=body,
                            truncated=truncated,
                        )
            except TimeoutError as exc:
                raise FetchFailed("timeout", "fetch time limit exceeded") from exc
            except httpx.HTTPError as exc:
                raise FetchFailed("upstream_error", type(exc).__name__) from exc
        raise FetchFailed("too_many_redirects", f"more than {max_redirects} redirects")
