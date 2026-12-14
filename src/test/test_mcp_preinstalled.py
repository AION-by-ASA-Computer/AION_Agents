"""Preinstalled catalog connectors and admin-added OAuth scopes.

Covers src/mcp_preinstalled.py (which catalog rows are preinstalled, when they
stay hidden from users, idempotent startup install) and the ``extra_scopes``
handling in ``merge_oauth_config`` / ``_merge_admin_oauth_config``.
"""

from __future__ import annotations

import json

import pytest

from src import mcp_preinstalled as pre
from src.api.admin import _merge_admin_oauth_config
from src.mcp_connector_catalog import merge_oauth_config

GMAIL_ROW = {
    "id": "gmail",
    "preinstalled": True,
    "oauth": {"client_credentials_required": True, "scopes": ["a"]},
}


def test_gmail_is_preinstalled_in_catalog():
    """The shipped catalog flags Gmail (and only flagged rows are returned)."""
    assert "gmail" in pre.preinstalled_connector_ids()
    catalog = {
        "connectors": [GMAIL_ROW, {"id": "notion"}, {"id": "x", "preinstalled": "yes"}]
    }
    assert pre.preinstalled_connector_ids(catalog) == ["gmail"]


def test_hidden_until_admin_saves_client():
    """No Client ID + secret: never auto-enabled; with both: normal behaviour."""
    assert pre.preinstalled_hidden_until_configured(GMAIL_ROW, "{}")
    assert pre.preinstalled_hidden_until_configured(
        GMAIL_ROW, json.dumps({"client_id": "id"})
    )
    assert not pre.preinstalled_hidden_until_configured(
        GMAIL_ROW, json.dumps({"client_id": "id", "client_secret": "s"})
    )
    # Not preinstalled: the guard never applies.
    assert not pre.preinstalled_hidden_until_configured({"id": "notion"}, "{}")


def test_installed_slug_matches_any_registry_name():
    """An admin who installed Gmail under another name is not reinstalled."""
    registry = {"my_mail": {"aion_connector_id": "gmail"}, "other": {}}
    assert pre._installed_slug_for_connector("gmail", registry) == "my_mail"
    assert pre._installed_slug_for_connector("gmail", {"other": {}}) is None


@pytest.mark.anyio
async def test_ensure_skips_already_installed(monkeypatch):
    """Idempotent: nothing is installed when the connector is already in the registry."""
    from src import mcp_catalog_install
    from src.mcp_manager import mcp_manager

    calls = []

    async def fake_install(cid):  # pragma: no cover - must not run
        calls.append(cid)
        return {"ok": True, "server_slug": cid}

    monkeypatch.setattr(mcp_catalog_install, "install_mcp_from_catalog", fake_install)
    monkeypatch.setattr(
        pre, "preinstalled_connector_ids", lambda catalog=None: ["gmail"]
    )
    monkeypatch.setattr(mcp_manager, "load_registry", lambda **kw: None)
    monkeypatch.setattr(
        mcp_manager, "_registry", {"gmail": {"aion_connector_id": "gmail"}}
    )

    assert await pre.ensure_preinstalled_connectors() == []
    assert calls == []


def test_extra_scopes_are_appended_to_catalog_scopes():
    """Catalog scopes win over the DB, admin extras are kept and deduplicated."""
    merged = merge_oauth_config(
        {"scopes": ["stale"], "extra_scopes": ["x", "a", "x"]},
        {"scopes": ["a", "b"]},
        catalog_overrides=True,
    )
    assert merged["scopes"] == ["a", "b", "x"]


def test_admin_can_clear_extra_scopes():
    """An empty list removes the extras (other empty values never overwrite)."""
    stored = json.dumps({"client_id": "id", "extra_scopes": ["x"], "token_url": "t"})
    out = _merge_admin_oauth_config(
        stored, {"client_id": "id", "extra_scopes": [], "token_url": ""}
    )
    assert out["extra_scopes"] == []
    assert out["token_url"] == "t"
    out = _merge_admin_oauth_config(
        stored, {"client_id": "id", "extra_scopes": ["y  z", "y"]}
    )
    assert out["extra_scopes"] == ["y", "z"]


MS_CATALOG = {
    "authorization_server": "https://login.microsoftonline.com/common/v2.0",
    "authorization_endpoint": "https://login.microsoftonline.com/common/oauth2/v2.0/authorize",
    "token_url": "https://login.microsoftonline.com/common/oauth2/v2.0/token",
}


def test_microsoft_tenant_replaces_common_after_catalog_override():
    """Personal accounts need the consumers authority even though the catalog says common."""
    merged = merge_oauth_config(
        {"tenant": "consumers"}, MS_CATALOG, catalog_overrides=True
    )
    assert merged["authorization_endpoint"].startswith(
        "https://login.microsoftonline.com/consumers/oauth2/"
    )
    assert merged["token_url"].startswith(
        "https://login.microsoftonline.com/consumers/"
    )
    assert "/consumers/v2.0" in merged["authorization_server"]


def test_microsoft_tenant_default_and_invalid_values_keep_common():
    """No tenant, ``common`` or a malformed value leave the catalog endpoints untouched."""
    for cfg in ({}, {"tenant": "common"}, {"tenant": "../evil"}, {"tenant": "a b"}):
        merged = merge_oauth_config(dict(cfg), MS_CATALOG, catalog_overrides=True)
        assert "/common/" in merged["token_url"]
    # Non-Microsoft endpoints are never rewritten.
    google = merge_oauth_config(
        {"tenant": "consumers"},
        {"token_url": "https://oauth2.googleapis.com/token"},
        catalog_overrides=True,
    )
    assert google["token_url"] == "https://oauth2.googleapis.com/token"


def test_ms365_is_preinstalled_with_microsoft_guide_and_hidden_until_configured():
    """Microsoft 365 ships preinstalled, with the Entra guide, hidden until the client is saved."""
    assert "ms365" in pre.preinstalled_connector_ids()
    row = pre.preinstalled_connector_for_server("ms365", {"aion_connector_id": "ms365"})
    assert row and row["setup_guide"]["provider"] == "microsoft"
    assert pre.preinstalled_hidden_until_configured(row, "{}")
    assert not pre.preinstalled_hidden_until_configured(
        row, json.dumps({"client_id": "id", "client_secret": "s"})
    )


def test_admin_tenant_is_validated_and_clearable():
    """The admin's Microsoft authority is stored when valid, dropped when empty or malformed."""
    stored = json.dumps({"client_id": "id", "tenant": "consumers"})
    assert (
        _merge_admin_oauth_config(stored, {"client_id": "id", "tenant": "contoso.com"})[
            "tenant"
        ]
        == "contoso.com"
    )
    assert "tenant" not in _merge_admin_oauth_config(
        stored, {"client_id": "id", "tenant": ""}
    )
    assert "tenant" not in _merge_admin_oauth_config(
        stored, {"client_id": "id", "tenant": "../x"}
    )
    # Not sent at all: the stored value is kept.
    assert (
        _merge_admin_oauth_config(stored, {"client_id": "id"})["tenant"] == "consumers"
    )
