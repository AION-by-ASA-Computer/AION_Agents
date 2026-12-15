"""Extension registry and one-time pairing (AION Apps and other extensions).

Covers ``/admin/extensions`` (``src/api/admin_extensions.py``), the public
``POST /v1/extensions/pair`` and the ``GET /v1/me/extensions`` navigation feed
(``src/api/v1/extensions.py``), plus the data rules in ``src/data/extensions.py``.
Scenarios: happy path, wrong/expired/reused/revoked codes, attempt limit, IP rate
limit, key rotation, revoke, disable, non-admin denial, audit without secrets.
See ``docs/security/extensions.md``.
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from src.test.test_api_endpoints import _reset_unified_db
from src.test.test_api_keys import _bearer, _key, _make_user


@pytest.fixture()
def env(monkeypatch, tmp_path: Path):
    asyncio.run(_reset_unified_db(monkeypatch, tmp_path))
    monkeypatch.setenv("AION_CHAT_PASSWORD_AUTH", "1")
    monkeypatch.setenv("AION_ADMIN_PASSWORD_AUTH", "1")
    monkeypatch.setenv("AION_SETUP_ADMIN_BOOTSTRAP", "0")
    monkeypatch.setenv("AION_CHAT_AUTH_SECRET", "s" * 40)

    from src.api.auth_login import issue_chat_token
    from src.api.main import app
    from src.api.v1 import extensions as ext_api

    # The local rate limiter is process wide: keep other tests out of its way.
    monkeypatch.setattr(ext_api, "_PAIR_LIMIT_PER_IP", 1000)
    with TestClient(app) as client:
        call = client.portal.call
        admin = call(lambda: _make_user("boss", roles=["admin"]))
        alice = call(lambda: _make_user("alice"))
        yield {
            "client": client,
            "call": call,
            "alice": _bearer(
                issue_chat_token(user_row_id=alice, user_identifier="alice")
            ),
            "admin": _bearer(
                issue_chat_token(
                    user_row_id=admin, user_identifier="boss", roles=["admin"]
                )
            ),
        }


def _register(env, slug="apps", **extra):
    body = {
        "slug": slug,
        "name": "AION Apps",
        "url": "https://apps.example.com",
        **extra,
    }
    return env["client"].post("/admin/extensions", headers=env["admin"], json=body)


def _code(env, ext_id):
    res = env["client"].post(
        f"/admin/extensions/{ext_id}/pairing-codes", headers=env["admin"]
    )
    assert res.status_code == 201, res.text
    return res.json()["code"]


def _pair(env, code):
    return env["client"].post("/v1/extensions/pair", json={"code": code})


def _audit_rows(env):
    async def run():
        from sqlalchemy import select

        from src.data.engine import get_async_session_maker
        from src.data.models import AuditLog

        async with get_async_session_maker()() as s:
            return list((await s.execute(select(AuditLog))).scalars().all())

    return env["call"](run)


def _patch_code(env, ext_id, **fields):
    async def run():
        from sqlalchemy import select

        from src.data.engine import get_async_session_maker
        from src.data.models import ExtensionPairingCode

        async with get_async_session_maker()() as s:
            row = (
                await s.execute(
                    select(ExtensionPairingCode).where(
                        ExtensionPairingCode.extension_id == ext_id,
                        ExtensionPairingCode.used_at.is_(None),
                    )
                )
            ).scalar_one()
            for k, v in fields.items():
                setattr(row, k, v)
            await s.commit()

    env["call"](run)


def test_register_pair_and_use_key(env):
    """Register → code → exchange: key minted once, minimal scopes, works as svc account."""
    c = env["client"]
    res = _register(env, icon="blocks", scopes=["conversations:read"])
    assert res.status_code == 201, res.text
    ext = res.json()
    assert ext["status"] == "pending" and ext["service_account"] is None

    paired = _pair(env, _code(env, ext["id"]))
    assert paired.status_code == 200, paired.text
    body = paired.json()
    assert body["service_account"]["identifier"] == "svc-ext-apps"
    assert body["scopes"] == ["conversations:read"]
    assert body["key"].startswith("aion_")

    # The key authenticates as the service account, within its scopes only.
    assert c.get("/v1/conversations", headers=_key(body["key"])).status_code == 200
    assert c.post(
        "/v1/me/api-keys", headers=_key(body["key"]), json={}
    ).status_code in (401, 403, 422)
    assert c.get("/admin/extensions", headers=_key(body["key"])).status_code in (
        401,
        403,
    )

    # Admin sees the account and the permissions; never the secret.
    view = c.get(f"/admin/extensions/{ext['id']}", headers=env["admin"]).json()
    assert view["status"] == "active"
    assert view["service_account"]["identifier"] == "svc-ext-apps"
    assert view["key_scopes"] == ["conversations:read"]
    assert body["key"] not in json.dumps(view)


def test_default_pairing_grants_no_scopes(env):
    """Without explicit scopes the key is identity-only (nothing beyond what exists)."""
    ext = _register(env).json()
    body = _pair(env, _code(env, ext["id"])).json()
    assert body["scopes"] == []
    assert env["client"].get(
        "/v1/conversations", headers=_key(body["key"])
    ).status_code in (401, 403)


def test_code_is_single_use(env):
    ext = _register(env).json()
    code = _code(env, ext["id"])
    assert _pair(env, code).status_code == 200
    again = _pair(env, code)
    assert (
        again.status_code == 400
        and again.json()["detail"]["code"] == "invalid_pairing_code"
    )


def test_wrong_secret_is_counted_and_burns_the_code(env, monkeypatch):
    monkeypatch.setenv("AION_EXTENSION_PAIRING_MAX_ATTEMPTS", "3")
    ext = _register(env).json()
    code = _code(env, ext["id"])
    bad = code[:-4] + ("aaaa" if not code.endswith("aaaa") else "bbbb")
    for _ in range(3):
        r = _pair(env, bad)
        assert (
            r.status_code == 400
            and r.json()["detail"]["code"] == "invalid_pairing_code"
        )
    # Burned: even the right code no longer works.
    assert _pair(env, code).status_code == 400
    reasons = [
        json.loads(a.payload)["reason"]
        for a in _audit_rows(env)
        if a.operation == "extension.pair.failed"
    ]
    assert reasons.count("wrong_secret") == 3 and "revoked" in reasons


def test_expired_code_rejected(env):
    ext = _register(env).json()
    code = _code(env, ext["id"])
    _patch_code(
        env, ext["id"], expires_at=datetime.now(timezone.utc) - timedelta(seconds=1)
    )
    r = _pair(env, code)
    assert r.status_code == 400 and r.json()["detail"]["code"] == "invalid_pairing_code"


def test_malformed_and_unknown_codes_are_indistinguishable(env):
    ext = _register(env).json()
    code = _code(env, ext["id"])
    unknown = "aionpair_" + "z" * 8 + "_" + "z" * 28
    for bad in ("nonsense", unknown):
        r = _pair(env, bad)
        assert r.status_code == 400 and r.json()["detail"] == {
            "code": "invalid_pairing_code"
        }
    assert _pair(env, code).status_code == 200


def test_new_code_replaces_the_previous_one(env):
    ext = _register(env).json()
    old = _code(env, ext["id"])
    new = _code(env, ext["id"])
    assert _pair(env, old).status_code == 400
    assert _pair(env, new).status_code == 200


def test_pair_rate_limited_per_ip(env, monkeypatch):
    from src.api.v1 import extensions as ext_api

    monkeypatch.setattr(ext_api, "_PAIR_LIMIT_PER_IP", 3)
    # Distinct bucket so earlier tests in the same window don't count.
    headers = {"x-forwarded-for": "203.0.113.77"}
    codes = [
        env["client"]
        .post("/v1/extensions/pair", json={"code": "x"}, headers=headers)
        .status_code
        for _ in range(5)
    ]
    assert codes[:3] == [400, 400, 400] and codes[3:] == [429, 429]


def test_rotate_key_revokes_the_old_one(env):
    c = env["client"]
    ext = _register(env, scopes=["conversations:read"]).json()
    first = _pair(env, _code(env, ext["id"])).json()["key"]
    rot = c.post(f"/admin/extensions/{ext['id']}/rotate-key", headers=env["admin"])
    assert rot.status_code == 200, rot.text
    new = rot.json()["key"]
    assert new != first
    assert c.get("/v1/conversations", headers=_key(first)).status_code == 401
    assert c.get("/v1/conversations", headers=_key(new)).status_code == 200
    view = c.get(f"/admin/extensions/{ext['id']}", headers=env["admin"]).json()
    assert [k["status"] for k in view["keys"]].count("active") == 1
    assert new not in json.dumps(view)


def test_rotate_requires_pairing(env):
    ext = _register(env).json()
    r = env["client"].post(
        f"/admin/extensions/{ext['id']}/rotate-key", headers=env["admin"]
    )
    assert r.status_code == 409 and r.json()["detail"]["code"] == "extension_not_paired"


def test_revoke_unpairs_and_allows_repairing(env):
    c = env["client"]
    ext = _register(env, scopes=["conversations:read"]).json()
    key = _pair(env, _code(env, ext["id"])).json()["key"]
    rev = c.post(f"/admin/extensions/{ext['id']}/revoke", headers=env["admin"])
    assert rev.status_code == 200 and rev.json()["status"] == "pending"
    assert c.get("/v1/conversations", headers=_key(key)).status_code == 401
    # Re-pairing reuses the same service account and re-enables it.
    again = _pair(env, _code(env, ext["id"]))
    assert again.status_code == 200
    assert again.json()["service_account"]["identifier"] == "svc-ext-apps"
    assert (
        c.get("/v1/conversations", headers=_key(again.json()["key"])).status_code == 200
    )


def test_disable_blocks_key_and_pairing(env):
    c = env["client"]
    ext = _register(env, scopes=["conversations:read"]).json()
    key = _pair(env, _code(env, ext["id"])).json()["key"]
    r = c.patch(
        f"/admin/extensions/{ext['id']}", headers=env["admin"], json={"disabled": True}
    )
    assert r.json()["status"] == "disabled"
    assert c.get("/v1/conversations", headers=_key(key)).status_code in (401, 403)
    assert (
        c.post(
            f"/admin/extensions/{ext['id']}/pairing-codes", headers=env["admin"]
        ).status_code
        == 409
    )
    r = c.patch(
        f"/admin/extensions/{ext['id']}", headers=env["admin"], json={"disabled": False}
    )
    assert r.json()["status"] == "active"
    assert c.get("/v1/conversations", headers=_key(key)).status_code == 200


def test_non_admin_cannot_manage_extensions(env):
    c = env["client"]
    ext = _register(env).json()
    for method, path, kw in [
        ("get", "/admin/extensions", {}),
        (
            "post",
            "/admin/extensions",
            {"json": {"slug": "x1", "name": "X", "url": "https://x.io"}},
        ),
        ("patch", f"/admin/extensions/{ext['id']}", {"json": {"name": "Y"}}),
        ("post", f"/admin/extensions/{ext['id']}/pairing-codes", {}),
        ("post", f"/admin/extensions/{ext['id']}/rotate-key", {}),
        ("post", f"/admin/extensions/{ext['id']}/revoke", {}),
        ("delete", f"/admin/extensions/{ext['id']}", {}),
    ]:
        r = getattr(c, method)(path, headers=env["alice"], **kw)
        assert r.status_code == 403, (method, path, r.status_code)
        assert getattr(c, method)(path, **kw).status_code == 401


def test_validation(env):
    bad_urls = [
        "javascript:alert(1)",
        "ftp://x.io",
        "https://u:p@x.io",
        "https://x.io/#f",
        "x.io",
    ]
    for i, url in enumerate(bad_urls):
        r = _register(env, slug=f"bad{i}", url=url)
        assert r.status_code == 422 and r.json()["detail"]["code"] == "invalid_url", url
    assert _register(env, slug="Bad Slug").status_code == 422
    assert _register(env, scopes=["admin:everything"]).status_code == 422
    assert _register(env, visible_to="nobody").status_code == 422
    assert _register(env).status_code == 201
    assert _register(env).status_code == 409


def test_navigation_feed_respects_visibility(env):
    c = env["client"]
    hidden = _register(env, slug="admin-only", name="Admin only").json()
    shown = _register(
        env, slug="everyone", name="Everyone", visible_to="all", icon="blocks"
    ).json()
    pending = _register(env, slug="pending-one", visible_to="all").json()
    for e in (hidden, shown):
        assert _pair(env, _code(env, e["id"])).status_code == 200

    admin_items = c.get("/v1/me/extensions", headers=env["admin"]).json()["items"]
    assert {i["slug"] for i in admin_items} == {"admin-only", "everyone"}
    user_items = c.get("/v1/me/extensions", headers=env["alice"]).json()["items"]
    assert [i["slug"] for i in user_items] == ["everyone"]
    assert user_items[0]["icon"] == "blocks" and "service_account" not in user_items[0]
    assert pending["slug"] not in {i["slug"] for i in admin_items}
    assert c.get("/v1/me/extensions").status_code == 401


def test_delete_removes_extension_and_account(env):
    c = env["client"]
    ext = _register(env, scopes=["conversations:read"]).json()
    key = _pair(env, _code(env, ext["id"])).json()["key"]
    assert c.delete(f"/admin/extensions/{ext['id']}", headers=env["admin"]).json() == {
        "deleted": True
    }
    assert (
        c.get(f"/admin/extensions/{ext['id']}", headers=env["admin"]).status_code == 404
    )
    assert c.get("/v1/conversations", headers=_key(key)).status_code == 401
    # The slug is free again.
    assert _register(env).status_code == 201


def test_existing_service_account_is_never_adopted(env):
    """A pre-existing ``svc-ext-<slug>`` (maybe broader) must not be taken over."""
    c = env["client"]
    assert (
        c.post(
            "/admin/service-accounts", headers=env["admin"], json={"slug": "ext-apps"}
        ).status_code
        == 201
    )
    ext = _register(env).json()
    r = _pair(env, _code(env, ext["id"]))
    assert (
        r.status_code == 409 and r.json()["detail"]["code"] == "service_account_exists"
    )


def test_audit_trail_has_no_secrets(env):
    c = env["client"]
    ext = _register(env, scopes=["conversations:read"]).json()
    code = _code(env, ext["id"])
    key = _pair(env, code).json()["key"]
    new = c.post(
        f"/admin/extensions/{ext['id']}/rotate-key", headers=env["admin"]
    ).json()["key"]
    c.post(f"/admin/extensions/{ext['id']}/revoke", headers=env["admin"])
    rows = _audit_rows(env)
    ops = {a.operation for a in rows}
    assert {
        "extension.create",
        "extension.pairing_code.create",
        "extension.pair",
        "extension.key.rotate",
        "extension.revoke",
    } <= ops
    blob = json.dumps([(a.operation, a.payload) for a in rows])
    secret = code.rsplit("_", 1)[1]
    assert secret not in blob and key not in blob and new not in blob
