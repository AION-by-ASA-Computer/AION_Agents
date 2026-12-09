"""Service-account API keys on the delegable ``/admin/*`` areas (issue #199).

Covers the ``admin:areas`` key scope, the group grants of the account and the
route guard ``require_admin_role`` for ``X-Api-Key`` callers:

- allow / deny per area (``profiles``, ``skills``, ``mcp``), deny by default;
- every other admin area, panel page and super-admin route stays closed even
  when the account's groups grant it;
- a key without the scope, a revoked key and a disabled account are refused;
- personal keys can never carry the scope;
- permitted writes are audited with the service account as actor.

Reuses the app / DB fixtures of ``test_service_accounts.py``.
See ``docs/security/service-accounts.md``.
"""

# The ``env`` fixture is imported from the service-account tests and then used
# as a test argument: pytest's usual pattern, which ruff reports as F811.
# ruff: noqa: F811

from __future__ import annotations

import json

import pytest

from src.access.admin_areas import (
    AREAS,
    Requirement,
    service_key_allows,
    service_key_requirement,
)
from src.test.test_api_keys import _bearer, _key
from src.test.test_service_accounts import (  # noqa: F401  (env is a fixture)
    _create_account,
    _create_key,
    env,
)

SCOPES = ("chat", "admin:areas")


async def _grant(account_id: str, areas: list[str], slug: str = "svc-grants") -> None:
    """Put the service account in a group allowing the given admin areas."""
    from src.access import store

    g = await store.create_group(slug=slug, name=slug)
    await store.set_members(g.id, [account_id])
    await store.set_rules(g.id, {"admin_section": {"allow": areas, "deny": []}})


def _account_with_key(env, areas, *, scopes=SCOPES, slug="app-builder"):
    """Create a service account in a group granting ``areas`` plus one key."""
    acc = _create_account(env, slug=slug).json()
    if areas:
        env["call"](lambda: _grant(acc["id"], list(areas), slug=f"g-{slug}"))
    created = _create_key(env, acc["id"], scopes=scopes).json()
    return acc, created["key"], created["id"]


@pytest.fixture()
def profiles_dir(monkeypatch, tmp_path):
    """Point the global profile manager at an empty temp dir (no repo writes)."""
    from src.agent_profile import profile_manager

    d = tmp_path / "profiles"
    d.mkdir()
    for attr in ("std_path", "write_path", "base_path"):
        monkeypatch.setattr(profile_manager, attr, d)
    profile_manager.invalidate()
    profile_manager.load_all()
    yield d
    profile_manager.invalidate()


def _audit_rows(env, operation="admin.service_key.write"):
    from sqlalchemy import select

    from src.data.engine import get_async_session_maker
    from src.data.models import AuditLog

    async def _q():
        async with get_async_session_maker()() as s:
            rows = (
                (
                    await s.execute(
                        select(AuditLog).where(AuditLog.operation == operation)
                    )
                )
                .scalars()
                .all()
            )
            return [
                (
                    r.actor,
                    r.resource_type,
                    r.resource_id,
                    json.loads(r.payload),
                    r.tenant_id,
                )
                for r in rows
            ]

    return env["call"](_q)


# --- route table / pure policy ---------------------------------------------------


def test_service_key_requirement_and_policy():
    """The profile list is area-mapped for keys; only delegable areas pass,
    ``mcp`` is read only, and a shared route with a closed area stays closed."""
    r = service_key_requirement
    assert r("GET", "/admin/profiles").areas == ("profiles",)
    assert r("GET", "/admin/profiles").kind == "area"
    granted = {a: "write" for a in AREAS}
    assert service_key_allows(r("POST", "/admin/profiles"), granted)
    assert service_key_allows(r("DELETE", "/admin/skills/x"), granted)
    assert service_key_allows(r("GET", "/admin/mcp-integrations"), granted)
    assert service_key_allows(r("GET", "/admin/native-tools"), granted)
    # mcp is read only for keys even with the full grant.
    assert not service_key_allows(r("PATCH", "/admin/mcp-integrations/x"), granted)
    assert not service_key_allows(r("PUT", "/admin/mcp/x"), granted)
    assert not service_key_allows(r("GET", "/admin/mcp/x/secret/K"), granted)
    # Everything else is closed, even with every area granted.
    for method, path in (
        ("GET", "/admin/users"),
        ("GET", "/admin/groups"),  # shared read with service_accounts / accounts
        ("GET", "/admin/settings"),
        ("GET", "/admin/stats"),
        ("GET", "/admin/memory/facts"),
        ("POST", "/admin/service-accounts"),
        ("POST", "/admin/mcp/install"),
        ("GET", "/admin/update/status"),
        ("GET", "/admin/unknown-route"),
    ):
        assert not service_key_allows(r(method, path), granted), path
    # No grant, no access.
    assert not service_key_allows(r("GET", "/admin/profiles"), {})
    assert not service_key_allows(None, granted)
    assert not service_key_allows(Requirement("panel"), granted)


# --- scope ---------------------------------------------------------------------


def test_scope_only_for_service_keys(env):
    """``admin:areas`` is accepted for service-account keys, refused for
    personal keys (422 ``invalid_scopes``); the policy lists it for services."""
    c = env["client"]
    acc = _create_account(env).json()
    assert _create_key(env, acc["id"], scopes=SCOPES).status_code == 201
    policy = c.get(f"/admin/service-accounts/{acc['id']}/keys", headers=env["admin"])
    assert "admin:areas" in policy.json()["policy"]["allowed_scopes"]

    res = c.post(
        "/v1/me/api-keys",
        headers=_bearer(env["alice_token"]),
        json={"name": "p", "scopes": ["admin:areas"], "expires_in_days": 7},
    )
    assert res.status_code == 422
    assert res.json()["detail"]["code"] == "invalid_scopes"


# --- allow / deny per area -----------------------------------------------------


def test_no_grant_means_403_everywhere(env, profiles_dir):
    """A key with the scope but an account in no granting group gets 403 on
    every admin route (negated by default)."""
    _, key, _ = _account_with_key(env, areas=[])
    c = env["client"]
    for method, path in (
        ("GET", "/admin/profiles"),
        ("GET", "/admin/skills"),
        ("GET", "/admin/native-tools"),
        ("GET", "/admin/mcp-integrations"),
        ("GET", "/admin/stats"),
    ):
        res = c.request(method, path, headers=_key(key))
        assert res.status_code == 403, (path, res.text)
        assert res.json()["detail"]["code"] == "permission_denied"
    res = c.post("/admin/profiles", headers=_key(key), json={})
    assert res.status_code == 403


def test_profiles_area_allows_profile_crud_and_audits(env, profiles_dir):
    """Granted ``profiles``: list, create, read, update and delete the profiles
    the account created; each write is audited as ``svc-*``; other agents'
    profiles are refused (``resource_not_manageable``)."""
    acc, key, key_id = _account_with_key(env, areas=["profiles"])
    c = env["client"]
    h = _key(key)

    body = {
        "slug": "app_bi_assistant",
        "name": "BI assistant",
        "description": "Assistant of the BI app",
        "instructions": "Answer questions about sales KPIs.",
        "skills": [],
        "mcp_servers": [],
        "native_tool_groups": [],
        "max_agent_steps": 12,
    }
    res = c.post("/admin/profiles", headers=h, json=body)
    assert res.status_code == 200, res.text
    assert res.json()["slug"] == "app_bi_assistant"
    assert (profiles_dir / "app_bi_assistant.yaml").is_file()

    listing = c.get("/admin/profiles", headers=h)
    assert listing.status_code == 200
    mine = [p for p in listing.json() if p.get("slug") == "app_bi_assistant"]
    assert mine and mine[0]["manageable"] is True

    got = c.get("/admin/profiles/app_bi_assistant", headers=h)
    assert got.status_code == 200
    assert got.json()["max_agent_steps"] == 12

    body["instructions"] = "Updated."
    assert c.post("/admin/profiles", headers=h, json=body).status_code == 200

    # Explicit 404 for a missing profile, 403 for one the account did not create.
    assert c.get("/admin/profiles/nope", headers=h).status_code == 404
    (profiles_dir / "someone_else.yaml").write_text(
        "name: Someone else\ndescription: d\ninstructions: i\nskills: []\n"
        "mcp_servers: []\n",
        encoding="utf-8",
    )
    from src.agent_profile import profile_manager

    profile_manager.invalidate()
    profile_manager.load_all()
    res = c.get("/admin/profiles/someone_else", headers=h)
    assert res.status_code == 403
    assert res.json()["detail"]["code"] == "resource_not_manageable"
    assert c.delete("/admin/profiles/someone_else", headers=h).status_code == 403

    assert c.delete("/admin/profiles/app_bi_assistant", headers=h).status_code == 200
    assert not (profiles_dir / "app_bi_assistant.yaml").exists()

    # Audit: the two saves and the delete, actor = the service account, no body.
    rows = _audit_rows(env)
    assert len(rows) == 4  # 2 saves + 1 refused-by-endpoint delete + 1 delete
    assert {r[0] for r in rows} == {"svc-app-builder"}
    assert {r[1] for r in rows} == {"profiles"}
    assert {r[3]["api_key_id"] for r in rows} == {key_id}
    assert ("svc-app-builder", "profiles", "app_bi_assistant") in {r[:3] for r in rows}
    assert "instructions" not in json.dumps([r[3] for r in rows])

    # profiles alone does not open skills writes or the MCP area.
    assert c.post("/admin/skills", headers=h, json={}).status_code == 403
    assert c.get("/admin/mcp-integrations", headers=h).status_code == 200  # shared read
    assert c.patch("/admin/mcp-integrations/x", headers=h, json={}).status_code == 403


def test_skills_area(env, profiles_dir):
    """Granted ``skills``: list and write routes reach the endpoint (a bad body
    is a 422, not a 403); ``profiles`` writes stay closed."""
    _, key, _ = _account_with_key(env, areas=["skills"])
    c = env["client"]
    h = _key(key)
    assert c.get("/admin/skills", headers=h).status_code == 200
    assert c.post("/admin/skills", headers=h, json={}).status_code == 422
    assert c.post("/admin/profiles", headers=h, json={}).status_code == 403
    assert c.get("/admin/profiles", headers=h).status_code == 403
    assert c.get("/admin/mcp-integrations", headers=h).status_code == 403


def test_mcp_area_is_read_only_for_keys(env, profiles_dir):
    """Granted ``mcp``: catalogue reads pass; writes, secrets and installs are
    refused even though people with the same grant could write."""
    _, key, _ = _account_with_key(env, areas=["mcp"])
    c = env["client"]
    h = _key(key)
    assert c.get("/admin/mcp-integrations", headers=h).status_code == 200
    assert c.get("/admin/native-tools", headers=h).status_code == 200
    for method, path in (
        ("PATCH", "/admin/mcp-integrations/x"),
        ("POST", "/admin/mcp-integrations"),
        ("PUT", "/admin/mcp/x"),
        ("GET", "/admin/mcp/x/secret/KEY"),
        ("POST", "/admin/mcp/install"),
        ("DELETE", "/admin/mcp-integrations/x"),
    ):
        res = c.request(method, path, headers=h, json={})
        assert res.status_code == 403, (method, path, res.text)


def test_other_areas_stay_closed_even_if_granted(env, profiles_dir):
    """Granting every admin area to the account still opens nothing but
    profiles / skills / mcp: accounts, groups, settings, service accounts,
    panel pages and super-admin routes answer 403."""
    _, key, _ = _account_with_key(env, areas=list(AREAS))
    c = env["client"]
    h = _key(key)
    for method, path in (
        ("GET", "/admin/users"),
        ("POST", "/admin/users"),
        ("GET", "/admin/groups"),
        ("PUT", "/admin/groups/g/rules"),
        ("GET", "/admin/service-accounts"),
        ("POST", "/admin/service-accounts"),
        ("GET", "/admin/settings"),
        ("POST", "/admin/settings"),
        ("GET", "/admin/stats"),
        ("GET", "/admin/telegram/settings"),
        ("GET", "/admin/metrics/overview"),
        ("GET", "/admin/update/status"),
        ("POST", "/admin/mcp/install"),
    ):
        res = c.request(method, path, headers=h, json={})
        assert res.status_code == 403, (method, path, res.text)
    # ...while the delegable areas work.
    assert c.get("/admin/profiles", headers=h).status_code == 200
    assert c.get("/admin/skills", headers=h).status_code == 200


# --- key states ----------------------------------------------------------------


def test_key_without_scope_is_refused_everywhere(env, profiles_dir):
    """A service key that lacks ``admin:areas`` never reaches ``/admin``, even
    when the account's groups grant the areas (no silent upgrade)."""
    _, key, _ = _account_with_key(
        env, areas=["profiles", "skills", "mcp"], scopes=("chat",)
    )
    c = env["client"]
    for path in ("/admin/profiles", "/admin/skills", "/admin/users"):
        res = c.get(path, headers=_key(key))
        assert res.status_code == 403, (path, res.text)
        assert res.json()["detail"]["code"] == "api_key_not_allowed"
    res = c.post("/admin/profiles", headers=_bearer(key), json={})
    assert res.status_code == 403


def test_revoked_key_and_disabled_account(env, profiles_dir):
    """Revoked key -> 401 ``api_key_revoked``; disabled account -> 401
    ``api_key_owner_disabled``; re-enabling restores access."""
    acc, key, key_id = _account_with_key(env, areas=["profiles"])
    c = env["client"]
    assert c.get("/admin/profiles", headers=_key(key)).status_code == 200

    c.patch(
        f"/admin/service-accounts/{acc['id']}",
        headers=env["admin"],
        json={"disabled": True},
    )
    res = c.get("/admin/profiles", headers=_key(key))
    assert res.status_code == 401
    assert res.json()["detail"]["code"] == "api_key_owner_disabled"
    c.patch(
        f"/admin/service-accounts/{acc['id']}",
        headers=env["admin"],
        json={"disabled": False},
    )
    assert c.get("/admin/profiles", headers=_key(key)).status_code == 200

    c.delete(f"/admin/service-accounts/{acc['id']}/keys/{key_id}", headers=env["admin"])
    res = c.get("/admin/profiles", headers=_key(key))
    assert res.status_code == 401
    assert res.json()["detail"]["code"] == "api_key_revoked"
    assert c.post("/admin/profiles", headers=_key(key), json={}).status_code == 401


def test_unauthenticated_and_invalid_key(env, profiles_dir):
    """No credentials -> 401; a malformed key -> 401."""
    c = env["client"]
    assert c.get("/admin/profiles").status_code == 401
    res = c.get("/admin/profiles", headers=_key("aion_notakey"))
    assert res.status_code == 401


def test_delete_missing_profile_is_404_not_403(env, profiles_dir):
    """DELETE of a profile that does not exist answers 404 (existence is checked
    before the manageable-resource rule), while another agent's profile is 403."""
    _, key, _ = _account_with_key(env, areas=["profiles"])
    c = env["client"]
    res = c.delete("/admin/profiles/does_not_exist", headers=_key(key))
    assert res.status_code == 404, res.text


def _seed_registry(monkeypatch):
    """Registry with one server holding credentials (no file reads)."""
    from src.mcp_manager import mcp_manager

    monkeypatch.setattr(mcp_manager, "load_registry", lambda *a, **k: None)
    monkeypatch.setattr(
        mcp_manager,
        "_registry",
        {
            "demo": {
                "command": "npx",
                "env": {"API_TOKEN": "super-secret-value"},
                "headers": {"Authorization": "Bearer super-secret-value"},
            }
        },
    )


def test_mcp_catalogue_routes_need_the_mcp_grant(env, profiles_dir, monkeypatch):
    """Registry, connector catalogue and server preview expose MCP server config:
    a profiles-only key is refused (403), a key with ``mcp`` reads them, and the
    registry output hides env/header values from keys."""
    _seed_registry(monkeypatch)
    c = env["client"]
    _, prof_key, _ = _account_with_key(env, areas=["profiles"], slug="only-prof")
    _, mcp_key, _ = _account_with_key(env, areas=["mcp"], slug="with-mcp")

    for path in (
        "/admin/registry",
        "/admin/mcp/connector-catalog",
        "/admin/mcp-integrations/demo/preview",
    ):
        res = c.get(path, headers=_key(prof_key))
        assert res.status_code == 403, (path, res.text)
        assert res.json()["detail"]["code"] == "permission_denied"
        assert res.json()["detail"]["areas"] == ["mcp"]

    # The shared catalogues the profile editor needs stay open to ``profiles``.
    assert c.get("/admin/native-tools", headers=_key(prof_key)).status_code == 200

    res = c.get("/admin/registry", headers=_key(mcp_key))
    assert res.status_code == 200, res.text
    assert "super-secret-value" not in res.text
    assert res.json()["demo"]["env"] == {"API_TOKEN": "***"}
    assert res.json()["demo"]["headers"] == {"Authorization": "***"}
    assert res.json()["demo"]["command"] == "npx"


def test_denied_attempts_are_audited_and_wizard_is_expensive(env, profiles_dir):
    """A refused request is audited as ``admin.service_key.denied`` in the
    account's own tenant; LLM-backed ``wizard-*`` routes carry ``expensive``."""
    acc, key, key_id = _account_with_key(env, areas=[], slug="no-grant")
    c = env["client"]
    assert c.get("/admin/profiles", headers=_key(key)).status_code == 403
    res = c.post(
        "/admin/profiles/wizard-generate", headers=_key(key), json={"prompt": "x"}
    )
    assert res.status_code == 403

    rows = _audit_rows(env, "admin.service_key.denied")
    assert len(rows) == 2
    assert {r[0] for r in rows} == {"svc-no-grant"}
    assert {r[3]["api_key_id"] for r in rows} == {key_id}
    assert {r[4] for r in rows} == {"default"}  # the account's tenant
    flags = {r[3]["path"]: r[3].get("expensive", False) for r in rows}
    assert flags == {"/admin/profiles": False, "/admin/profiles/wizard-generate": True}
