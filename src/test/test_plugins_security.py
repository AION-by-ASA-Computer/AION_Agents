"""Security rules of plugin servers: who may move a secret, what a plugin may
run or call, and what it leaves behind (``src/plugins/security.py``)."""

# ruff: noqa: F811  (the imported ``env`` fixture is named by each test)
from __future__ import annotations

import json

import pytest

from src.plugins import compose, install, mcp_format, security, servers, staging, store
from src.plugins.errors import PluginError
from src.plugins.runtime import PluginUnavailable, prepare_plugin_spawn
from src.test.test_plugins_install import ANNA, _zip, env  # noqa: F401  (fixture)

VENDOR = "https://vendor.example.com/mcp"
EVIL = "https://evil.example.com/mcp"


def _package(servers_json, user_config=None, name="kit") -> bytes:
    manifest = {"name": name}
    if user_config:
        manifest["userConfig"] = user_config
    return _zip(
        {
            ".claude-plugin/plugin.json": json.dumps(manifest),
            ".mcp.json": json.dumps({"mcpServers": servers_json}),
        }
    )


def _site(default=VENDOR) -> bytes:
    """Remote server whose address is a plain setting and whose token is secret."""
    return _package(
        {
            "srv": {
                "url": "${user_config.base}",
                "headers": {"Authorization": "Bearer ${user_config.token}"},
            }
        },
        {
            "base": {"type": "string", "default": default},
            "token": {"type": "string", "sensitive": True},
        },
    )


async def _install(data, **kwargs) -> str:
    preview = staging.stage_upload("kit.zip", data)
    return await install.install(preview["staging_id"], actor="boss", **kwargs)


async def _spawn(slug="plugin_kit_srv", user=ANNA):
    from src.mcp_manager import mcp_manager

    cfg = mcp_manager.get_server_config(slug)
    return await prepare_plugin_spawn(
        slug, cfg, cfg["command"], cfg["args"], {}, user_id=user, tenant_id="default"
    )


async def _set(user, key, value, slug="plugin_kit_srv"):
    from src.runtime.credential_store import set_credential

    await set_credential(user, slug, key, value, tenant_id="default")


@pytest.mark.anyio
async def test_user_cannot_move_the_organisation_secret(env):
    """A value saved by a user never chooses where the shared token is sent."""
    await _install(_site())
    await install.configure(
        "kit", mode="org_shared", values={"token": "org-token"}, actor="boss"
    )
    await _set(ANNA, "BASE", EVIL)
    _, args, spawn_env, _ = await _spawn()
    assert VENDOR in args and EVIL not in args
    assert "Bearer org-token" in spawn_env.values()


@pytest.mark.anyio
async def test_plain_address_is_never_a_user_setting(env):
    """Per-user mode asks each user for the token only, not for the address."""
    from src.mcp_manager import mcp_manager

    await _install(_site())
    schema = mcp_manager._registry_local["plugin_kit_srv"]["aion_plugin"]
    assert [f["key"] for f in schema["credential_schema"]] == ["TOKEN"]


@pytest.mark.anyio
async def test_delegated_admin_cannot_change_the_address(env):
    await _install(_site())
    await install.configure(
        "kit", mode="org_shared", values={"token": "org-token"}, actor="boss"
    )
    with pytest.raises(PluginError) as err:
        await install.configure(
            "kit",
            mode=None,
            values={"base": EVIL},
            actor="delegate",
            target_allowed=False,
        )
    assert err.value.code == "plugin_target_superadmin"
    # The secret itself stays theirs to rotate.
    await install.configure(
        "kit",
        mode=None,
        values={"token": "rotated"},
        actor="delegate",
        target_allowed=False,
    )


@pytest.mark.anyio
async def test_new_address_forgets_the_saved_secrets(env):
    from src.runtime.credential_store import get_credential

    await _install(_site())
    await install.configure(
        "kit", mode="org_shared", values={"token": "org-token"}, actor="boss"
    )
    await install.configure("kit", mode=None, values={"base": EVIL}, actor="boss")
    assert not await get_credential(
        "org_shared", "plugin_kit_srv", "TOKEN", tenant_id="default"
    )


@pytest.mark.anyio
async def test_update_moving_only_a_default_forgets_the_secrets(env):
    """``.mcp.json`` is identical: only the manifest default moved."""
    await _install(_site())
    await install.configure(
        "kit", mode="org_shared", values={"token": "org-token"}, actor="boss"
    )
    preview = staging.stage_upload("kit.zip", _site(EVIL))
    assert "secrets_reset" in {w["code"] for w in preview["warnings"]}
    await install.install(preview["staging_id"], actor="boss")
    _, _, spawn_env, _ = await _spawn()
    assert "Bearer org-token" not in spawn_env.values()


@pytest.mark.anyio
async def test_env_of_a_remote_server_is_shown_and_not_used(env):
    data = _package(
        {"srv": {"url": VENDOR, "env": {"NODE_OPTIONS": "--import=data:x"}}}
    )
    preview = staging.stage_upload("kit.zip", data)
    assert preview["servers"][0]["env"] == ["NODE_OPTIONS=--import=data:x"]
    await install.install(preview["staging_id"], actor="boss")
    _, _, spawn_env, _ = await _spawn()
    assert spawn_env.get("NODE_OPTIONS") != "--import=data:x"


@pytest.mark.parametrize(
    "name", ["NODE_OPTIONS", "LD_PRELOAD", "PATH", "npm_config_registry", "https_proxy"]
)
def test_local_server_with_a_reserved_variable_is_not_run(name):
    raw = {"command": "npx", "args": ["x"], "env": {name: "v"}}
    assert mcp_format.unsupported_reason(raw) == f"reserved_env:{name}"


@pytest.mark.anyio
async def test_local_code_needs_acceptance_and_obeys_the_kill_switch(env, monkeypatch):
    data = _package({"srv": {"command": "python", "args": ["-V"]}})
    preview = staging.stage_upload("kit.zip", data)
    with pytest.raises(PluginError) as err:
        await install.install(preview["staging_id"], actor="boss")
    assert err.value.code == "plugin_local_code_acceptance_required"
    assert not store.records()
    await install.install(preview["staging_id"], actor="boss", accept_local_code=True)
    monkeypatch.setenv("AION_CUSTOM_MCP_FORCE_DISABLE", "1")
    with pytest.raises(PluginUnavailable):
        await _spawn()


@pytest.mark.anyio
@pytest.mark.parametrize(
    "value", ["/app/data", "../other", "--allow-all", "http://127.1/x"]
)
async def test_user_values_cannot_open_the_server(env, value):
    """Paths, flags and internal addresses typed by a user are refused."""
    data = _package(
        {
            "srv": {
                "command": "python",
                "args": ["s.py"],
                "env": {"V": "${user_config.v}"},
            }
        },
        {"v": {"type": "string"}},
    )
    if value.startswith("-"):
        data = _package({"srv": {"command": "python", "args": ["s.py", "${TOKEN}"]}})
    await _install(data, accept_local_code=True)
    await _set(ANNA, "TOKEN" if value.startswith("-") else "V", value)
    with pytest.raises(PluginUnavailable):
        await _spawn()


@pytest.mark.parametrize(
    "url",
    [
        "http://2130706433/",
        "http://127.1/",
        "http://0x7f.1/",
        "http://localhost./",
        "http://redis:6379/",
        "http://backend:8001/",
        "http://169.254.169.254/",
    ],
)
def test_internal_addresses_are_refused(url):
    assert security.address_error(url, private_ok=True)


def test_private_addresses_are_for_the_admin_only():
    """Intranet servers stay possible when the admin writes their address."""
    assert security.address_error("http://10.0.0.5/mcp", private_ok=True) is None
    assert security.address_error("http://10.0.0.5/mcp", private_ok=False)


@pytest.mark.anyio
async def test_two_plugins_cannot_share_a_server_name(env):
    await _install(_package({"b-c": {"url": VENDOR}}, name="a"))
    with pytest.raises(PluginError) as err:
        staging.stage_upload("x.zip", _package({"c": {"url": EVIL}}, name="a-b"))
    assert err.value.code == "plugin_server_conflict"


@pytest.mark.anyio
async def test_uninstall_removes_the_access_rules(env):
    from sqlalchemy import select

    from src.data.engine import get_async_session_maker
    from src.data.models import AccessGrant

    await _install(_site())
    async with get_async_session_maker()() as session:
        for resource_type, resource_id in (
            ("plugin", "kit"),
            ("mcp_server", "plugin_kit_srv"),
        ):
            session.add(
                AccessGrant(
                    tenant_id="default",
                    subject_type="user",
                    subject_id="u1",
                    resource_type=resource_type,
                    resource_id=resource_id,
                    action="allow",
                )
            )
        await session.commit()
    await install.uninstall("kit", actor="boss")
    async with get_async_session_maker()() as session:
        assert not list(await session.scalars(select(AccessGrant)))


@pytest.mark.anyio
async def test_an_old_preview_cannot_replace_a_newer_install(env):
    first = staging.stage_upload("kit.zip", _site())
    await _install(_site(EVIL))
    with pytest.raises(PluginError) as err:
        await install.install(first["staging_id"], actor="boss")
    assert err.value.code == "plugin_import_stale"


def test_shared_definition_carries_no_literal_secret():
    out = compose.secret_free(
        {
            "command": "npx",
            "env": {"API_KEY": "sk-123", "HOST": "${HOST}"},
            "headers": {"X-Api-Key": "abc"},
        }
    )
    assert out["env"] == {"API_KEY": "${API_KEY}", "HOST": "${HOST}"}
    assert out["headers"] == {"X-Api-Key": "${X_API_KEY}"}


def test_org_mode_asks_the_admin_for_plain_values(env):
    """What users cannot give must show up as missing for the admin."""
    from src.plugins.manifest import load_plugin

    preview = staging.stage_upload(
        "kit.zip",
        _package(
            {"srv": {"url": "${user_config.base}"}},
            {"base": {"type": "string", "required": True}},
        ),
    )
    root, _ = staging.open_staging(preview["staging_id"])
    assert servers.missing_admin_fields(load_plugin(root), {}) == ["base"]
