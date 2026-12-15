"""Tests for ``GET /v1/extensions/settings`` (secret-free shared settings).

Scenarios covered: scope denied by default, accepted scope with a full
response, disabled providers absent, no secret (env values, provider keys,
credentialed URLs) in the output, ETag/304, minimal audit, and no network.
"""

from __future__ import annotations

import asyncio
import json
import os
import socket
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from src.test.test_api_endpoints import _reset_unified_db
from src.test.test_api_keys import _bearer, _make_user


def _fake(tag: str) -> str:
    """Build a distinctive fake secret at runtime.

    Assembled from fragments so no secret-looking literal sits in the source
    (secret scanners such as gitleaks flag key-like literals, even in tests).
    """
    return "-".join(["fake", "s3cr3t", tag])


# Distinctive fake secrets seeded in env / DB; none may appear in the output.
SECRET_ENV = {
    "AION_WEB_SEARCH_TAVILY_API_KEY": _fake("111"),
    "AION_WEB_SEARCH_BRAVE_API_KEY": _fake("222"),
    "AION_WEB_SEARCH_SEARXNG_URL": "http://user:"
    + _fake("333")
    + "@searx.internal:8080",
    "AION_CHAT_UI_INTERNAL_SECRET": _fake("444"),
}
DB_URL_WITH_CREDS = "https://svc:" + _fake("555") + "@llm.internal.example/v1"
DB_API_KEY = _fake("666")


async def _seed_providers():
    """One enabled default, one enabled alternative, one disabled provider."""
    from src.data.engine import get_async_session_maker
    from src.data.models import LlmProvider
    from src.runtime.credential_store import encrypt_value

    async with get_async_session_maker()() as s:
        for slug, enabled, default in (
            ("main", True, True),
            ("alt", True, False),
            ("off", False, False),
        ):
            s.add(
                LlmProvider(
                    id=f"id-{slug}",
                    tenant_id="default",
                    slug=slug,
                    display_name=f"Provider {slug}",
                    provider="openai",
                    model_name=f"model-{slug}",
                    api_base_url=DB_URL_WITH_CREDS,
                    api_key_encrypted=encrypt_value(DB_API_KEY),
                    enabled=enabled,
                    is_default=default,
                )
            )
        await s.commit()


@pytest.fixture()
def env(monkeypatch, tmp_path: Path):
    asyncio.run(_reset_unified_db(monkeypatch, tmp_path))
    monkeypatch.setenv("AION_CHAT_PASSWORD_AUTH", "1")
    monkeypatch.setenv("AION_ADMIN_PASSWORD_AUTH", "1")
    monkeypatch.setenv("AION_SETUP_ADMIN_BOOTSTRAP", "0")
    monkeypatch.setenv("AION_CHAT_AUTH_SECRET", "s" * 40)
    for k, v in SECRET_ENV.items():
        monkeypatch.setenv(k, v)
    # Tavily + SearXNG enabled, Brave disabled (must be absent from output).
    monkeypatch.setenv("AION_WEB_SEARCH_TAVILY_ENABLED", "1")
    monkeypatch.setenv("AION_WEB_SEARCH_SEARXNG_ENABLED", "1")
    monkeypatch.setenv("AION_WEB_SEARCH_BRAVE_ENABLED", "0")
    monkeypatch.setenv("AION_WEB_SEARCH_DEFAULT_PROVIDER", "searxng")
    monkeypatch.setenv("AION_EMAIL_PLATFORM_NAME", "Acme AI")
    monkeypatch.setenv("AION_DEFAULT_UI_LANGUAGE", "it")

    # No network: any outbound connection attempt fails the test.
    def _no_net(*a, **k):  # pragma: no cover - only hit on regression
        raise AssertionError("network access attempted")

    monkeypatch.setattr(socket.socket, "connect", _no_net)

    from src.api.auth_login import issue_chat_token
    from src.api.main import app

    with TestClient(app) as client:
        call = client.portal.call
        uid = call(lambda: _make_user("alice", can_keys=True, max_keys=5, ttl=30))
        call(_seed_providers)
        token = issue_chat_token(user_row_id=uid, user_identifier="alice")

        def key(*scopes):
            r = client.post(
                "/v1/me/api-keys",
                headers=_bearer(token),
                json={"name": "k", "scopes": list(scopes), "expires_in_days": 1},
            )
            assert r.status_code == 201, r.text
            return r.json()["key"]

        yield {"client": client, "call": call, "key": key, "token": token}


def _get(env, k, **headers):
    return env["client"].get(
        "/v1/extensions/settings", headers={"X-Api-Key": k, **headers}
    )


def test_scope_denied_by_default(env):
    """A key without ``extensions:read`` is refused; so are non-key callers."""
    res = _get(env, env["key"]("chat", "files:read"))
    assert res.status_code == 403
    assert res.json()["detail"]["code"] == "missing_scope"
    # Chat token (not an API key): refused by the machine-only contract.
    res = env["client"].get("/v1/extensions/settings", headers=_bearer(env["token"]))
    assert res.status_code == 403
    # No credentials at all.
    assert env["client"].get("/v1/extensions/settings").status_code == 401


def test_full_response_shape_and_disabled_absent(env):
    """All documented fields present; disabled providers are not listed."""
    res = _get(env, env["key"]("extensions:read"))
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["version"] == 1
    assert body["web_search"] == {
        "enabled": True,
        "providers": [
            {"name": "tavily", "default": False},
            {"name": "searxng", "default": True},
        ],
    }
    assert [p["name"] for p in body["llm"]["providers"]] == ["main", "alt"]
    assert body["llm"]["providers"][0] == {
        "name": "main",
        "display_name": "Provider main",
        "model": "model-main",
        "role": "default",
    }
    assert body["llm"]["openai_compatible"]["base_path"] == "/v1"
    assert body["branding"] == {"platform_name": "Acme AI"}
    assert body["locale"]["default_language"] == "it"
    assert "en" in body["locale"]["supported_languages"]
    assert "brave" not in res.text and "off" not in [
        p["name"] for p in body["llm"]["providers"]
    ]


def test_no_secret_in_output(env):
    """Neither env secrets, provider keys nor credentialed URLs leak."""
    res = _get(env, env["key"]("extensions:read"))
    text = res.text
    sensitive = [
        v
        for k, v in os.environ.items()
        if v
        and len(v) >= 8
        and any(m in k.upper() for m in ("KEY", "SECRET", "TOKEN", "PASSWORD", "URL"))
        and k.startswith("AION_")
    ]
    sensitive += list(SECRET_ENV.values()) + [DB_API_KEY, DB_URL_WITH_CREDS]
    sensitive += ["s3cr3t", "llm.internal.example", "searx.internal"]
    leaked = [v for v in sensitive if v in text]
    assert not leaked, f"secret values leaked: {leaked}"


def test_etag_and_audit(env):
    """ETag round-trips to 304; each served read writes one audit row."""
    k = env["key"]("extensions:read")
    first = _get(env, k)
    etag = first.headers["etag"]
    assert _get(env, k, **{"If-None-Match": etag}).status_code == 304

    async def audit_rows():
        from sqlalchemy import select

        from src.data.engine import get_async_session_maker
        from src.data.models import AuditLog

        async with get_async_session_maker()() as s:
            rows = (
                (
                    await s.execute(
                        select(AuditLog).where(
                            AuditLog.operation == "extensions.settings.read"
                        )
                    )
                )
                .scalars()
                .all()
            )
        return rows

    rows = env["call"](audit_rows)
    assert len(rows) == 1  # the 304 is not audited
    assert rows[0].actor == "alice"
    assert json.loads(rows[0].payload) == {"version": 1}
