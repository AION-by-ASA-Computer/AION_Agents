"""Third-party app identity (issue #197): forward-auth, app registry, OBO tokens.

Covers ``GET /auth/verify`` (``src/api/auth_app_identity.py``), the admin
registry ``/admin/apps`` (``src/api/admin_apps.py``), the on-behalf-of exchange
``POST /v1/apps/token`` and the per-request validation of OBO tokens in
``src/auth/app_identity.py`` / ``src/api/auth_login.py``.
See ``docs/security/app-identity.md``.
"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from src.test.test_api_endpoints import _reset_unified_db
from src.test.test_api_keys import _bearer, _key, _make_user


async def _grant_profiles(uid: str, slugs: list[str], group: str = "g") -> None:
    """Give a user access to ``slugs`` through a group (access is group-based)."""
    from src.data.engine import get_async_session_maker
    from src.data.models import AccessGrant, UserGroup, UserGroupMember

    async with get_async_session_maker()() as s:
        s.add(UserGroup(id=f"grp-{group}", tenant_id="default", slug=group, name=group))
        await s.flush()
        s.add(
            UserGroupMember(group_id=f"grp-{group}", user_id=uid, tenant_id="default")
        )
        for slug in slugs:
            s.add(
                AccessGrant(
                    tenant_id="default",
                    subject_type="group",
                    subject_id=f"grp-{group}",
                    resource_type="profile",
                    resource_id=slug,
                    action="allow",
                )
            )
        await s.commit()


def _user_with_profiles(env, ident: str, slugs: list[str]) -> dict:
    """A second regular user limited to ``slugs``; returns its chat headers."""
    from src.api.auth_login import issue_chat_token

    uid = env["call"](lambda: _make_user(ident))
    env["call"](lambda: _grant_profiles(uid, slugs, group=f"g-{ident}"))
    return _bearer(issue_chat_token(user_row_id=uid, user_identifier=ident))


@pytest.fixture()
def env(monkeypatch, tmp_path: Path):
    """Fresh DB, feature flag on, an admin and a regular user with chat tokens."""
    asyncio.run(_reset_unified_db(monkeypatch, tmp_path))
    monkeypatch.setenv("AION_CHAT_PASSWORD_AUTH", "1")
    monkeypatch.setenv("AION_ADMIN_PASSWORD_AUTH", "1")
    monkeypatch.setenv("AION_SETUP_ADMIN_BOOTSTRAP", "0")
    monkeypatch.setenv("AION_CHAT_AUTH_SECRET", "s" * 40)
    monkeypatch.setenv("AION_APP_IDENTITY_ENABLED", "1")

    from src.api.auth_login import issue_chat_token
    from src.api.main import app

    with TestClient(app) as client:
        call = client.portal.call
        admin = call(lambda: _make_user("boss", roles=["admin"]))
        alice = call(lambda: _make_user("alice"))
        call(lambda: _grant_profiles(alice, ["aion_std", "generic_assistant"]))
        yield {
            "client": client,
            "call": call,
            "alice": alice,
            "alice_hdr": _bearer(
                issue_chat_token(user_row_id=alice, user_identifier="alice")
            ),
            "admin": _bearer(
                issue_chat_token(
                    user_row_id=admin, user_identifier="boss", roles=["admin"]
                )
            ),
        }


def _register(env, slug="crm", **extra):
    body = {
        "slug": slug,
        "name": "CRM",
        "allowed_scopes": ["chat", "data:bridge"],
        "allowed_profiles": ["*"],
    }
    body.update(extra)
    res = env["client"].post("/admin/apps", headers=env["admin"], json=body)
    assert res.status_code == 201, res.text
    return res.json()


def _assertion(env, slug="crm", hdr=None):
    res = env["client"].get(
        "/auth/verify", headers=hdr or env["alice_hdr"], params={"app": slug}
    )
    assert res.status_code == 200, res.text
    return res.headers["X-AION-App-Assertion"]


def _exchange(env, cred, assertion, **extra):
    return env["client"].post(
        "/v1/apps/token",
        headers=_bearer(cred),
        json={"assertion": assertion, **extra},
    )


def _obo(env, slug="crm", **extra):
    """Register an app and return (app_json, credential, obo_token)."""
    reg = _register(env, slug)
    res = _exchange(env, reg["token"], _assertion(env, slug), **extra)
    assert res.status_code == 200, res.text
    return reg, reg["token"], res.json()["access_token"]


# --------------------------------------------------------------------------- verify


def test_verify_allows_session_and_returns_identity_headers(env):
    """A valid session yields the identity headers; responses are never cached."""
    res = env["client"].get("/auth/verify", headers=env["alice_hdr"])
    assert res.status_code == 200
    assert res.headers["X-AION-User-Id"] == env["alice"]
    assert res.headers["X-AION-User-Identifier"] == "alice"
    assert res.headers["Cache-Control"] == "no-store"
    assert "X-AION-App-Assertion" not in res.headers


def test_verify_denies_anonymous_garbage_and_api_keys(env):
    """No/invalid session -> 401; API keys are not sessions."""
    c = env["client"]
    assert c.get("/auth/verify").status_code == 401
    assert c.get("/auth/verify", headers=_bearer("nope")).status_code == 401
    assert c.get("/auth/verify", headers=_key("aion_x" * 8)).status_code == 401


def test_verify_denies_disabled_user(env):
    """A disabled user's still-unexpired session no longer passes forward-auth."""
    from datetime import datetime, timezone

    from src.data.engine import get_async_session_maker
    from src.data.models import User

    async def _disable():
        async with get_async_session_maker()() as s:
            (await s.get(User, env["alice"])).disabled_at = datetime.now(timezone.utc)
            await s.commit()

    env["call"](_disable)
    assert (
        env["client"].get("/auth/verify", headers=env["alice_hdr"]).status_code == 403
    )


def test_verify_feature_flag_off_is_404(env, monkeypatch):
    """With the master switch off the endpoints do not exist."""
    monkeypatch.setenv("AION_APP_IDENTITY_ENABLED", "0")
    assert (
        env["client"].get("/auth/verify", headers=env["alice_hdr"]).status_code == 404
    )


def test_verify_group_restriction(env):
    """An app restricted to a group refuses users outside of it."""
    _register(env, "hr", allowed_groups=["hr"])
    res = env["client"].get(
        "/auth/verify", headers=env["alice_hdr"], params={"app": "hr"}
    )
    assert res.status_code == 403
    assert res.json()["detail"]["code"] == "app_access_denied"


def test_verify_unknown_app_denied(env):
    res = env["client"].get(
        "/auth/verify", headers=env["alice_hdr"], params={"app": "ghost"}
    )
    assert res.status_code == 403


# --------------------------------------------------------------------------- admin


def test_admin_registry_never_exposes_credential_after_creation(env):
    """The credential is shown once; reads, lists and PATCH never echo it."""
    c = env["client"]
    reg = _register(env)
    assert reg["token"].startswith("aionapp_")
    for res in (
        c.get("/admin/apps", headers=env["admin"]),
        c.get(f"/admin/apps/{reg['id']}", headers=env["admin"]),
        c.patch(f"/admin/apps/{reg['id']}", headers=env["admin"], json={"name": "X"}),
    ):
        assert res.status_code == 200
        assert reg["token"] not in res.text
        assert "token_hash" not in res.text


def test_admin_registry_requires_admin_and_validates(env):
    c = env["client"]
    assert c.get("/admin/apps", headers=env["alice_hdr"]).status_code in (401, 403)
    bad = c.post(
        "/admin/apps",
        headers=env["admin"],
        json={"slug": "Bad Slug!", "name": "x"},
    )
    assert bad.status_code == 400
    bad = c.post(
        "/admin/apps",
        headers=env["admin"],
        json={"slug": "ok", "name": "x", "allowed_scopes": ["admin:everything"]},
    )
    assert bad.status_code == 400
    _register(env, "dup")
    again = c.post(
        "/admin/apps", headers=env["admin"], json={"slug": "dup", "name": "x"}
    )
    assert again.status_code == 409


# --------------------------------------------------------------------------- exchange


def test_exchange_success_returns_scoped_short_lived_token(env):
    reg = _register(env)
    res = _exchange(env, reg["token"], _assertion(env))
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["token_type"] == "Bearer"
    assert body["access_token"].startswith("aionobo.")
    assert set(body["scope"].split()) == {"chat", "data:bridge"}
    assert 0 < body["expires_in"] <= 900
    assert body["user"]["id"] == env["alice"]


def test_exchange_scope_subset_and_not_granted(env):
    reg = _register(env)
    ok = _exchange(env, reg["token"], _assertion(env), scopes=["data:bridge"])
    assert ok.status_code == 200
    assert ok.json()["scope"] == "data:bridge"
    denied = _exchange(env, reg["token"], _assertion(env), scopes=["files:write"])
    assert denied.status_code == 403
    assert denied.json()["detail"]["code"] == "scope_not_allowed"


def test_exchange_rejects_bad_app_credential_and_foreign_assertion(env):
    """Wrong credential -> 401; an assertion minted for another app -> refused."""
    a = _register(env, "app-a")
    b = _register(env, "app-b")
    assert _exchange(env, "aionapp_wrong", _assertion(env, "app-a")).status_code == 401
    res = _exchange(env, b["token"], _assertion(env, "app-a"))
    assert res.status_code in (400, 403)
    assert a["token"] != b["token"]


def test_exchange_rejects_garbage_and_expired_assertion(env, monkeypatch):
    reg = _register(env)
    assert _exchange(env, reg["token"], "aionasr.garbage.garbage").status_code == 401
    assertion = _assertion(env)
    real = time.time
    monkeypatch.setattr(time, "time", lambda: real() + 3600)
    res = _exchange(env, reg["token"], assertion)
    assert res.status_code == 401


def test_exchange_nonexistent_and_disabled_user(env):
    """The user is re-checked at exchange time (deleted/disabled after assertion)."""
    from datetime import datetime, timezone

    from src.data.engine import get_async_session_maker
    from src.data.models import User

    reg = _register(env)
    # Two assertions: each is single-use, one per scenario below.
    assertion = _assertion(env)
    assertion2 = _assertion(env)

    async def _disable():
        async with get_async_session_maker()() as s:
            (await s.get(User, env["alice"])).disabled_at = datetime.now(timezone.utc)
            await s.commit()

    env["call"](_disable)
    assert _exchange(env, reg["token"], assertion).status_code == 403

    async def _delete():
        async with get_async_session_maker()() as s:
            await s.delete(await s.get(User, env["alice"]))
            await s.commit()

    env["call"](_delete)
    assert _exchange(env, reg["token"], assertion2).status_code in (403, 404)


def test_exchange_profiles_are_intersection_with_user_access(env):
    """The OBO token never grants a profile the real user cannot use."""
    bob = _user_with_profiles(env, "bob", ["aion_std"])
    reg = _register(env, allowed_profiles=["aion_std", "other_profile"])
    res = _exchange(env, reg["token"], _assertion(env, hdr=bob))
    assert res.status_code == 200, res.text
    assert res.json()["profiles"] == ["aion_std"]


def test_exchange_no_overlapping_profile_denied(env):
    bob = _user_with_profiles(env, "bob", ["aion_std"])
    reg = _register(env, allowed_profiles=["other_profile"])
    res = _exchange(env, reg["token"], _assertion(env, hdr=bob))
    assert res.status_code == 403
    assert res.json()["detail"]["code"] == "no_profiles_available"


# --------------------------------------------------------------------------- OBO use


def test_obo_accepted_on_scoped_endpoint_and_denied_elsewhere(env):
    """OBO works where its scope is accepted; never on admin/session-only routes."""
    c = env["client"]
    _, _, obo = _obo(env)
    assert c.get("/v1/models", headers=_bearer(obo)).status_code == 200
    assert c.get("/admin/apps", headers=_bearer(obo)).status_code in (401, 403)
    assert c.get("/auth/verify", headers=_bearer(obo)).status_code == 401


def test_obo_missing_scope_is_403(env):
    """A token limited to data:bridge cannot call chat-scoped endpoints."""
    reg = _register(env)
    obo = _exchange(env, reg["token"], _assertion(env), scopes=["data:bridge"]).json()[
        "access_token"
    ]
    assert env["client"].get("/v1/models", headers=_bearer(obo)).status_code == 403


def test_obo_expires(env, monkeypatch):
    _, _, obo = _obo(env)
    real = time.time
    monkeypatch.setattr(time, "time", lambda: real() + 24 * 3600)
    assert env["client"].get("/v1/models", headers=_bearer(obo)).status_code == 401


def test_obo_tampered_signature_rejected(env):
    _, _, obo = _obo(env)
    forged = obo[:-4] + ("AAAA" if not obo.endswith("AAAA") else "BBBB")
    assert env["client"].get("/v1/models", headers=_bearer(forged)).status_code == 401


def test_obo_revoked_when_app_revoked_rotated_or_disabled(env):
    """Revoke/rotate/disable invalidate already issued OBO tokens immediately."""
    c = env["client"]
    for action in ("revoke", "rotate", "disable"):
        reg, cred, obo = _obo(env, slug=f"app-{action}")
        assert c.get("/v1/models", headers=_bearer(obo)).status_code == 200
        # Assertion minted while the app is still active (verify refuses afterwards).
        assertion = _assertion(env, f"app-{action}")
        if action == "disable":
            res = c.patch(
                f"/admin/apps/{reg['id']}",
                headers=env["admin"],
                json={"disabled": True},
            )
        else:
            res = c.post(f"/admin/apps/{reg['id']}/{action}", headers=env["admin"])
        assert res.status_code == 200, res.text
        assert c.get("/v1/models", headers=_bearer(obo)).status_code == 401
        # The old (or revoked/disabled) credential cannot mint new tokens either.
        assert _exchange(env, cred, assertion).status_code in (401, 403)


def test_rotated_credential_works(env):
    c = env["client"]
    reg = _register(env)
    new = c.post(f"/admin/apps/{reg['id']}/rotate", headers=env["admin"]).json()
    assert new["token"] != reg["token"]
    assert _exchange(env, new["token"], _assertion(env)).status_code == 200


def test_obo_stops_when_user_disabled(env):
    """The live user is re-validated on every OBO request."""
    from datetime import datetime, timezone

    from src.data.engine import get_async_session_maker
    from src.data.models import User

    _, _, obo = _obo(env)

    async def _disable():
        async with get_async_session_maker()() as s:
            (await s.get(User, env["alice"])).disabled_at = datetime.now(timezone.utc)
            await s.commit()

    env["call"](_disable)
    assert env["client"].get("/v1/models", headers=_bearer(obo)).status_code in (
        401,
        403,
    )


def test_obo_models_limited_to_app_profiles(env):
    """/v1/models lists only profiles in both the user's and the app's lists."""
    reg = _register(env, "narrow", allowed_profiles=["aion_std"])
    obo = _exchange(env, reg["token"], _assertion(env, "narrow")).json()["access_token"]
    res = env["client"].get("/v1/models", headers=_bearer(obo))
    assert res.status_code == 200
    assert {m["id"] for m in res.json()["data"]} <= {"aion_std"}


# ----------------------------------------------------- narrowing / replay / limits


def test_assertion_is_single_use(env):
    """The same assertion cannot be exchanged twice (replay -> 401)."""
    reg = _register(env)
    assertion = _assertion(env)
    assert _exchange(env, reg["token"], assertion).status_code == 200
    res = _exchange(env, reg["token"], assertion)
    assert res.status_code == 401
    assert res.json()["detail"]["code"] == "assertion_replayed"


def test_obo_scope_narrowing_applies_to_live_tokens(env):
    """Removing a scope from the app disables it on already issued tokens."""
    c = env["client"]
    reg = _register(env)
    obo = _exchange(env, reg["token"], _assertion(env)).json()["access_token"]
    assert c.get("/v1/models", headers=_bearer(obo)).status_code == 200
    res = c.patch(
        f"/admin/apps/{reg['id']}",
        headers=env["admin"],
        json={"allowed_scopes": ["data:bridge"]},
    )
    assert res.status_code == 200, res.text
    assert c.get("/v1/models", headers=_bearer(obo)).status_code == 403


def test_obo_group_narrowing_applies_to_live_tokens(env):
    """Adding a group restriction the user does not meet kills live tokens."""
    c = env["client"]
    reg = _register(env)
    obo = _exchange(env, reg["token"], _assertion(env)).json()["access_token"]
    assert c.get("/v1/models", headers=_bearer(obo)).status_code == 200
    res = c.patch(
        f"/admin/apps/{reg['id']}",
        headers=env["admin"],
        json={"allowed_groups": ["hr"]},
    )
    assert res.status_code == 200, res.text
    assert c.get("/v1/models", headers=_bearer(obo)).status_code == 403


def test_exchange_rate_limited(env, monkeypatch):
    """/v1/apps/token is throttled (429) once the per-minute budget is spent."""
    monkeypatch.setenv("AION_APP_TOKEN_RATE_LIMIT_PER_MIN", "2")
    reg = _register(env)
    codes = [_exchange(env, reg["token"], "aionasr.x.y").status_code for _ in range(4)]
    assert 429 in codes
