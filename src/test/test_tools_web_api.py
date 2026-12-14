"""Web search/fetch integration API (``/v1/tools/*``): scope gating, provider reuse,
rate limit, audit, and SSRF protection of the fetcher. No network: providers are
faked and fetches go through ``httpx.MockTransport`` with a stubbed resolver."""

from __future__ import annotations

import asyncio
import functools

import httpx
import pytest

from src.security import ssrf_fetch
from src.security.ssrf_fetch import FetchBlocked, FetchFailed, ip_is_public, safe_fetch
from src.test import test_api_keys as _ak
from src.test.test_api_keys import _create, _key

# Reuse the API-key test app/db fixture (users, tokens, TestClient).
env = _ak.env


# --- SSRF primitives (pure, no app) -------------------------------------------


@pytest.mark.parametrize(
    "ip",
    [
        "127.0.0.1",
        "10.1.2.3",
        "192.168.0.5",
        "172.16.0.1",
        "169.254.169.254",  # cloud metadata
        "100.64.0.1",  # CGNAT
        "0.0.0.0",
        "::1",
        "fe80::1",
        "fd00::1",
        "::ffff:127.0.0.1",  # IPv4-mapped loopback
        "::ffff:169.254.169.254",
        "64:ff9b::7f00:1",  # NAT64 wrapping 127.0.0.1
        "64:ff9b::a9fe:a9fe",  # NAT64 wrapping the metadata address
        "64:ff9b:1::1",  # local-use NAT64
        "::127.0.0.1",  # IPv4-compatible
        "::10.0.0.1",
        "224.0.0.1",
        "not-an-ip",
    ],
)
def test_non_public_addresses_rejected(ip):
    """Scenario: every private/loopback/link-local/metadata form is classified non-public."""
    assert ip_is_public(ip) is False


def test_public_addresses_accepted():
    assert ip_is_public("93.184.216.34") is True
    assert ip_is_public("2606:2800:220:1:248:1893:25c8:1946") is True


def _R(status=200, headers=None, content=b""):
    """Streaming response like a real network one (``aiter_raw`` works on it)."""
    return httpx.Response(status, headers=headers, stream=httpx.ByteStream(content))


def _run(coro):
    return asyncio.run(coro)


def _handler(routes):
    def handle(request: httpx.Request) -> httpx.Response:
        return routes[request.headers["host"] + request.url.path](request)

    return httpx.MockTransport(handle)


@pytest.fixture()
def public_dns(monkeypatch):
    """Resolver stub: names map to a table, default is a public IP."""
    table = {"evil.test": ["10.0.0.7"], "meta.test": ["169.254.169.254"]}
    monkeypatch.setattr(
        ssrf_fetch, "_resolve", lambda host, port: table.get(host, ["93.184.216.34"])
    )
    return table


@pytest.mark.parametrize(
    "url,code",
    [
        ("http://127.0.0.1/", "blocked_address"),
        ("http://[::1]/", "blocked_address"),
        ("http://169.254.169.254/latest/meta-data/", "blocked_address"),
        ("http://evil.test/", "blocked_address"),  # DNS -> private
        ("http://meta.test/", "blocked_address"),
        ("ftp://example.com/", "invalid_scheme"),
        ("file:///etc/passwd", "invalid_scheme"),
        ("http://user:pw@example.com/", "invalid_url"),
        ("http://example.com:22/", "blocked_port"),
    ],
)
def test_fetch_blocks_unsafe_targets(public_dns, url, code):
    """Scenario: private IPs, DNS-to-private, bad schemes/creds/ports never connect."""

    def never(_):
        raise AssertionError("must not connect")

    with pytest.raises(FetchBlocked) as ei:
        _run(
            safe_fetch(
                url,
                timeout=5,
                max_bytes=1000,
                transport=httpx.MockTransport(never),
            )
        )
    assert ei.value.code == code


def test_fetch_blocks_redirect_to_private(public_dns):
    """Scenario: a public page redirecting to an internal address is refused at the hop."""
    seen = []

    def handle(request):
        seen.append(request.url.host)
        return _R(302, headers={"location": "http://evil.test/admin"})

    with pytest.raises(FetchBlocked) as ei:
        _run(
            safe_fetch(
                "http://example.com/",
                timeout=5,
                max_bytes=1000,
                transport=httpx.MockTransport(handle),
            )
        )
    assert ei.value.code == "blocked_address"
    assert seen == ["93.184.216.34"]  # only the first hop connected, pinned to the IP


def test_fetch_follows_public_redirect_and_pins_ip(public_dns):
    """Scenario: a redirect between public hosts works; Host header keeps the name."""
    hosts = []

    def handle(request):
        hosts.append((request.url.host, request.headers["host"]))
        if request.url.path == "/":
            return _R(301, headers={"location": "/final"})
        return _R(200, headers={"content-type": "text/plain"}, content=b"ok")

    page = _run(
        safe_fetch(
            "http://example.com/",
            timeout=5,
            max_bytes=1000,
            transport=httpx.MockTransport(handle),
        )
    )
    assert page.body == b"ok" and page.url == "http://example.com/final"
    assert hosts == [("93.184.216.34", "example.com")] * 2


def test_fetch_redirect_loop_and_size_cap(public_dns):
    """Scenario: redirect loops are bounded and oversized bodies are truncated."""
    loop = httpx.MockTransport(
        lambda r: _R(302, headers={"location": "http://example.com/"})
    )
    with pytest.raises(FetchFailed) as ei:
        _run(safe_fetch("http://example.com/", timeout=5, max_bytes=10, transport=loop))
    assert ei.value.code == "too_many_redirects"

    big = httpx.MockTransport(lambda r: _R(200, content=b"x" * 5000))
    page = _run(
        safe_fetch("http://example.com/", timeout=5, max_bytes=100, transport=big)
    )
    assert page.truncated and len(page.body) == 100


def test_fetch_mixed_dns_answer_blocked(monkeypatch):
    """Scenario: one private address among public ones still blocks the host."""
    monkeypatch.setattr(
        ssrf_fetch, "_resolve", lambda h, p: ["93.184.216.34", "10.0.0.9"]
    )
    with pytest.raises(FetchBlocked) as ei:
        _run(
            safe_fetch(
                "http://mixed.test/",
                timeout=5,
                max_bytes=10,
                transport=httpx.MockTransport(lambda r: _R(200)),
            )
        )
    assert ei.value.code == "blocked_address"


@pytest.mark.parametrize(
    "url",
    [
        "http://[::ffff:127.0.0.1]/",
        "http://[::ffff:7f00:1]/",
        "http://2130706433/",  # decimal 127.0.0.1
        "http://0x7f000001/",
        "http://[64:ff9b::7f00:1]/",
    ],
)
def test_fetch_blocks_obfuscated_loopback(public_dns, url):
    """Scenario: IPv4-mapped / decimal / hex loopback spellings never connect."""

    def never(_):
        raise AssertionError("must not connect")

    # Decimal/hex hosts are resolved by getaddrinfo in reality; emulate that.
    public_dns.update({"2130706433": ["127.0.0.1"], "0x7f000001": ["127.0.0.1"]})
    with pytest.raises((FetchBlocked, FetchFailed)) as ei:
        _run(
            safe_fetch(
                url, timeout=5, max_bytes=10, transport=httpx.MockTransport(never)
            )
        )
    assert ei.value.code in ("blocked_address", "dns_failure")


def test_url_allowed_hook_applies_to_redirect_target(public_dns):
    """Scenario: admin allow-list is re-checked on a redirect, not only the first URL."""
    hops = []

    def handle(request):
        hops.append(request.headers["host"])
        return _R(302, headers={"location": "http://other.example/x"})

    def policy(url):
        return None if "allowed.example" in url else "url_not_in_allowlist"

    with pytest.raises(FetchBlocked) as ei:
        _run(
            safe_fetch(
                "http://allowed.example/",
                timeout=5,
                max_bytes=10,
                url_allowed=policy,
                transport=httpx.MockTransport(handle),
            )
        )
    assert ei.value.code == "url_not_in_allowlist"
    assert hops == ["allowed.example"]


def test_fetch_gzip_bomb_is_capped(public_dns):
    """Scenario: a tiny gzip body inflating to 50 MB never exceeds max_bytes in memory."""
    import gzip

    bomb = gzip.compress(b"\0" * 50_000_000)
    assert len(bomb) < 100_000
    t = httpx.MockTransport(
        lambda r: _R(200, headers={"content-encoding": "gzip"}, content=bomb)
    )
    page = _run(
        safe_fetch("http://example.com/", timeout=10, max_bytes=1000, transport=t)
    )
    assert page.truncated and len(page.body) == 1000


def test_fetch_gzip_roundtrip_and_bad_encodings(public_dns):
    """Scenario: normal gzip is inflated; brotli is refused; corrupt gzip fails cleanly."""
    import gzip

    ok = httpx.MockTransport(
        lambda r: _R(
            200, headers={"content-encoding": "gzip"}, content=gzip.compress(b"hello")
        )
    )
    assert (
        _run(
            safe_fetch("http://example.com/", timeout=5, max_bytes=100, transport=ok)
        ).body
        == b"hello"
    )
    for enc, content, code in (
        ("br", b"x", "unsupported_encoding"),
        ("gzip", b"notgzip", "bad_encoding"),
    ):
        t = httpx.MockTransport(
            lambda r, e=enc, c=content: _R(
                200, headers={"content-encoding": e}, content=c
            )
        )
        with pytest.raises(FetchFailed) as ei:
            _run(
                safe_fetch("http://example.com/", timeout=5, max_bytes=100, transport=t)
            )
        assert ei.value.code == code


def test_https_connection_sets_sni_hostname(public_dns):
    """Scenario: the pinned HTTPS request keeps SNI/cert checks on the real hostname."""
    seen = {}

    def handle(request):
        seen["sni"] = request.extensions.get("sni_hostname")
        seen["host"] = request.url.host
        return _R(200, content=b"ok")

    _run(
        safe_fetch(
            "https://example.com/p",
            timeout=5,
            max_bytes=10,
            transport=httpx.MockTransport(handle),
        )
    )
    assert seen == {"sni": "example.com", "host": "93.184.216.34"}


# --- HTTP API -----------------------------------------------------------------


@pytest.fixture()
def fake_provider(monkeypatch):
    """Enable Brave only and replace its adapter with a canned, offline one."""
    for n in ("TAVILY", "BRAVE", "SEARXNG"):
        monkeypatch.setenv(f"AION_WEB_SEARCH_{n}_ENABLED", "1" if n == "BRAVE" else "0")
    monkeypatch.setenv("AION_WEB_SEARCH_DEFAULT_PROVIDER", "brave")
    calls = []

    def fake(client, query, max_results, timeout):
        calls.append(query)
        return [
            {
                "title": "T",
                "url": "https://a.example/x",
                "snippet": "S",
                "provider": "brave",
            }
        ]

    monkeypatch.setattr("src.runtime.native_tools.web_providers._search_brave", fake)
    return calls


def test_search_requires_scope(env, fake_provider):
    """Scenario: no key / key without tools:web is refused; with the scope it works."""
    c = env["client"]
    assert c.post("/v1/tools/web-search", json={"query": "q"}).status_code == 401
    chat_key = _create(env, scopes=["chat"]).json()["key"]
    r = c.post("/v1/tools/web-search", headers=_key(chat_key), json={"query": "q"})
    assert r.status_code == 403 and r.json()["detail"]["code"] == "missing_scope"

    key = _create(env, scopes=["tools:web"]).json()["key"]
    r = c.post(
        "/v1/tools/web-search", headers=_key(key), json={"query": "secret topic"}
    )
    assert r.status_code == 200
    assert r.json()["results"] == [
        {
            "title": "T",
            "url": "https://a.example/x",
            "snippet": "S",
            "provider": "brave",
        }
    ]
    assert fake_provider == ["secret topic"]


def test_availability_and_not_configured(env, fake_provider, monkeypatch):
    """Scenario: availability is 200 with a provider, 404 without (and leaks no secrets)."""
    c = env["client"]
    key = _create(env, scopes=["tools:web"]).json()["key"]
    r = c.get("/v1/tools/web-search/availability", headers=_key(key))
    assert r.status_code == 200 and r.json()["enabled"] == ["brave"]

    monkeypatch.setenv("AION_WEB_SEARCH_BRAVE_ENABLED", "0")
    r = c.get("/v1/tools/web-search/availability", headers=_key(key))
    assert r.status_code == 404  # client contract: 404 = feature absent
    r = c.post("/v1/tools/web-search", headers=_key(key), json={"query": "q"})
    assert r.status_code == 503


def test_provider_change_is_picked_up(env, fake_provider, monkeypatch):
    """Scenario: switching the admin provider changes what the endpoint uses."""
    key = _create(env, scopes=["tools:web"]).json()["key"]
    monkeypatch.setenv("AION_WEB_SEARCH_BRAVE_ENABLED", "0")
    monkeypatch.setenv("AION_WEB_SEARCH_SEARXNG_ENABLED", "1")
    monkeypatch.setenv("AION_WEB_SEARCH_DEFAULT_PROVIDER", "searxng")
    monkeypatch.setattr(
        "src.runtime.native_tools.web_providers._search_searxng",
        lambda *a, **k: [
            {
                "title": "S",
                "url": "https://s.example",
                "snippet": "",
                "provider": "searxng",
            }
        ],
    )
    r = env["client"].post(
        "/v1/tools/web-search", headers=_key(key), json={"query": "q"}
    )
    assert r.json()["provider"] == "searxng"


def test_rate_limit_and_audit_without_query(env, fake_provider, monkeypatch):
    """Scenario: per-key budget yields 429; audit rows hold lengths, never the query."""
    from sqlalchemy import select

    from src.api.v1 import tools_web
    from src.data.engine import get_async_session_maker
    from src.data.models import AuditLog

    tools_web._rate_hits.clear()
    monkeypatch.setenv("AION_TOOLS_WEB_RATE_LIMIT_PER_MIN", "2")
    c = env["client"]
    key = _create(env, scopes=["tools:web"]).json()["key"]
    body = {"query": "very-private-search-terms"}
    assert (
        c.post("/v1/tools/web-search", headers=_key(key), json=body).status_code == 200
    )
    assert (
        c.post("/v1/tools/web-search", headers=_key(key), json=body).status_code == 200
    )
    r = c.post("/v1/tools/web-search", headers=_key(key), json=body)
    assert r.status_code == 429 and "Retry-After" in r.headers

    async def rows():
        async with get_async_session_maker()() as s:
            return (
                await s.execute(
                    select(AuditLog.operation, AuditLog.payload).where(
                        AuditLog.operation == "tools.web_search"
                    )
                )
            ).all()

    audit = env["call"](rows)
    assert len(audit) == 2
    for _, payload in audit:
        assert "very-private" not in (payload or "") and "query_len" in payload


def test_fetch_endpoint(env, public_dns, monkeypatch):
    """Scenario: fetch returns cleaned text; internal targets get 400, and need the scope."""
    from src.api.v1 import tools_web

    html = b"<html><body><article><p>Hello world page</p></article></body></html>"
    transport = httpx.MockTransport(
        lambda r: _R(200, headers={"content-type": "text/html"}, content=html)
    )
    monkeypatch.setattr(
        tools_web, "safe_fetch", functools.partial(safe_fetch, transport=transport)
    )
    c = env["client"]
    chat_key = _create(env, scopes=["chat"]).json()["key"]
    r = c.post(
        "/v1/tools/web-fetch",
        headers=_key(chat_key),
        json={"url": "http://example.com/"},
    )
    assert r.status_code == 403

    key = _create(env, scopes=["tools:web"]).json()["key"]
    r = c.post(
        "/v1/tools/web-fetch", headers=_key(key), json={"url": "http://example.com/"}
    )
    assert r.status_code == 200 and "Hello world" in r.json()["text"]

    for bad in ("http://127.0.0.1:80/", "http://169.254.169.254/", "http://evil.test/"):
        r = c.post("/v1/tools/web-fetch", headers=_key(key), json={"url": bad})
        assert r.status_code == 400
        assert r.json()["detail"]["code"] == "blocked_address"


def test_provider_failure_does_not_log_query(fake_provider, monkeypatch, caplog):
    """Scenario: a provider error whose text embeds the query never reaches the logs."""
    import logging

    def boom(client, query, max_results, timeout):
        raise RuntimeError(f"GET https://brave.example/search?q={query} failed")

    monkeypatch.setattr("src.runtime.native_tools.web_providers._search_brave", boom)
    from src.runtime.native_tools import web_providers as wp

    with caplog.at_level(logging.DEBUG):
        out = wp.web_search_data("top-secret-terms")
    assert out["results"] == []
    assert "top-secret-terms" not in caplog.text
    assert "RuntimeError" in caplog.text


def test_fetch_invalid_url_does_not_consume_budget(env, monkeypatch):
    """Scenario: malformed URLs answer 400 without burning the per-key rate limit."""
    from src.api.v1 import tools_web

    tools_web._rate_hits.clear()
    monkeypatch.setenv("AION_TOOLS_WEB_RATE_LIMIT_PER_MIN", "1")
    key = _create(env, scopes=["tools:web"]).json()["key"]
    c = env["client"]
    for _ in range(3):
        r = c.post("/v1/tools/web-fetch", headers=_key(key), json={"url": "ftp://x/"})
        assert r.status_code == 400
    assert tools_web._rate_hits == {}


def test_rate_limit_evicts_idle_keys(monkeypatch):
    """Scenario: idle keys are dropped from the table once it grows past the threshold."""
    import time
    from collections import deque

    from src.api.auth import AuthContext
    from src.api.v1 import tools_web

    tools_web._rate_hits.clear()
    old = time.monotonic() - 3600
    for i in range(300):
        tools_web._rate_hits[f"k{i}"] = deque([old])
    tools_web._enforce_rate_limit(AuthContext(api_key_id="fresh"))
    assert list(tools_web._rate_hits) == ["fresh"]
