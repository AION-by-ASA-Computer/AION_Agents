"""Service accounts never reach the admin panel (``admin:areas`` retired).

Service accounts reach every chat-ui feature and never ``/admin/*``: they
have no groups and no personal rules (``src/access/principal.py``), the
``admin:areas`` key scope is no longer offered (``src/api/auth/scopes.py``)
and migration ``z4w5c6u054`` stripped it from existing keys. Covered here:

- creating a key with ``admin:areas`` is refused (422 ``invalid_scopes``) for
  service accounts and for personal keys;
- a key row that still carries the scope (hand-edited / not migrated) is
  treated as a plain user-scope key: every ``/admin/*`` route answers 403;
- the account cannot be put in a group or get personal rules (409
  ``service_account_no_rules``), and its principal has no admin area;
- unauthenticated / malformed keys are 401.

Reuses the app / DB fixtures of ``test_service_accounts.py``.
See ``docs/security/service-accounts.md``.
"""

# The ``env`` fixture is imported from the service-account tests and then used
# as a test argument: pytest's usual pattern, which ruff reports as F811.
# ruff: noqa: F811

from __future__ import annotations

import pytest

from src.test.test_api_keys import _bearer, _key, _set_key_field
from src.test.test_service_accounts import (  # noqa: F401  (env is a fixture)
    _create_account,
    _create_key,
    env,
)

# Admin routes a key must never open, one per former delegable area plus a
# few that were always closed.
ADMIN_ROUTES = (
    ("GET", "/admin/profiles"),
    ("GET", "/admin/skills"),
    ("GET", "/admin/native-tools"),
    ("GET", "/admin/mcp-integrations"),
    ("GET", "/admin/users"),
    ("GET", "/admin/groups"),
    ("GET", "/admin/service-accounts"),
    ("GET", "/admin/stats"),
)


def test_admin_scope_is_no_longer_offered(env):
    """``admin:areas`` is refused for service-account and personal keys and
    is not in the service-account key policy."""
    c = env["client"]
    acc = _create_account(env).json()
    res = _create_key(env, acc["id"], scopes=("chat", "admin:areas"))
    assert res.status_code == 422
    assert res.json()["detail"]["code"] == "invalid_scopes"
    policy = c.get(f"/admin/service-accounts/{acc['id']}/keys", headers=env["admin"])
    assert "admin:areas" not in policy.json()["policy"]["allowed_scopes"]

    res = c.post(
        "/v1/me/api-keys",
        headers=_bearer(env["alice_token"]),
        json={"name": "p", "scopes": ["admin:areas"], "expires_in_days": 7},
    )
    assert res.status_code == 422
    assert res.json()["detail"]["code"] == "invalid_scopes"


def test_legacy_scope_on_a_key_row_opens_nothing(env):
    """A key whose row still lists ``admin:areas`` gets 403 on every admin
    route, read or write, while it keeps working for the chat API."""
    acc = _create_account(env).json()
    created = _create_key(env, acc["id"]).json()
    env["call"](
        lambda: _set_key_field(created["id"], scopes_json='["chat", "admin:areas"]')
    )
    c = env["client"]
    for method, path in ADMIN_ROUTES:
        res = c.request(method, path, headers=_key(created["key"]))
        assert res.status_code == 403, (path, res.text)
        assert res.json()["detail"]["code"] == "api_key_not_allowed"
    assert (
        c.post("/admin/profiles", headers=_key(created["key"]), json={}).status_code
        == 403
    )
    assert c.get("/profiles", headers=_key(created["key"])).status_code == 200


def test_service_account_has_no_groups_rules_or_admin_areas(env):
    """Groups and personal rules are refused (409); the principal reaches every
    chat item and no admin area."""
    c = env["client"]
    acc = _create_account(env).json()
    g = c.post("/admin/groups", headers=env["admin"], json={"name": "Bots"}).json()

    res = c.put(
        f"/admin/groups/{g['id']}/members",
        headers=env["admin"],
        json={"user_ids": [acc["id"]]},
    )
    assert res.status_code == 409
    assert res.json()["detail"]["code"] == "service_account_no_rules"
    res = c.put(
        f"/admin/users/{acc['id']}/rules",
        headers=env["admin"],
        json={"rules": {"profile": {"deny": []}}},
    )
    assert res.status_code == 409
    assert res.json()["detail"]["code"] == "service_account_no_rules"

    async def _principal():
        from src.access.policy import admin_areas, can_use_feature
        from src.access.principal import load_principal

        p = await load_principal(acc["id"])
        return (
            p.allowed_ids("profile"),
            p.allowed_ids("skill"),
            p.allowed_ids("admin_section"),
            admin_areas(p),
            can_use_feature(p, "api_keys"),
        )

    profiles, skills, sections, areas, keys = env["call"](_principal)
    assert profiles is None and skills is None
    assert sections == () and areas == {}
    assert keys is True

    eff = c.get(f"/admin/users/{acc['id']}/effective-access", headers=env["admin"])
    assert eff.json()["service_account"] is True


@pytest.mark.parametrize("key", ["", "aion_notakey"])
def test_unauthenticated_and_invalid_key(env, key):
    """No credentials or a malformed key -> 401."""
    headers = _key(key) if key else {}
    assert env["client"].get("/admin/profiles", headers=headers).status_code == 401
