"""Installing, configuring, starting and removing a plugin.

Runs the real package against a temporary database, MCP registry, plugin folder
and agent folder. Covers: the registry entry and the skills after an install,
credentials (per user, given by the organisation, never read from AION's own
environment), updates that move a server, agents that follow an update, removal,
the locks on the older endpoints, and older servers left untouched.
"""

from __future__ import annotations

import json

import pytest
import yaml
from cryptography.fernet import Fernet
from fastapi import HTTPException

from src.plugins import catalog, install, paths, servers, staging, store
from src.plugins.errors import PluginError
from src.plugins.runtime import PluginUnavailable, prepare_plugin_spawn
from test_access_groups import ANNA, _admin, _setup
from test_plugins_format import SKILL, _zip

SLUG = "plugin_kit_srv"
OLD_SERVER = {"command": "python", "args": ["old.py"], "env": {"A": "1"}}


@pytest.fixture
async def env(monkeypatch, tmp_path):
    """Isolated installation with one older MCP server and one agent."""
    from src.agent_profile import profile_manager
    from src.main import clear_agent_cache  # noqa: F401  (import cost up front)
    from src.mcp_manager import mcp_manager
    from src.skill_registry import skill_registry

    monkeypatch.setenv("AION_CREDENTIAL_ENCRYPTION_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("AION_CREDENTIALS_KEY", Fernet.generate_key().decode())
    await _setup(monkeypatch, tmp_path)
    monkeypatch.setattr(paths, "plugins_root", lambda: tmp_path / "agent_plugins")
    local = tmp_path / "registry.local.yaml"
    local.write_text(yaml.safe_dump({"legacy_srv": OLD_SERVER}))
    monkeypatch.setattr(mcp_manager, "local_registry_path", str(local))
    mcp_manager.load_registry()

    agent = {"name": "Agent", "skills": [], "mcp_servers": []}
    folder = tmp_path / "profiles" / "agent"
    folder.mkdir(parents=True)
    file = folder / "agent.yaml"
    file.write_text(yaml.safe_dump(agent))
    from src.agent_profile import AgentProfile

    profile = AgentProfile(
        name="Agent",
        description="",
        instructions="",
        skills=[],
        mcp_servers=[],
        slug="agent",
    )

    def _reload(*_a, **_k):
        data = yaml.safe_load(file.read_text())
        profile.skills, profile.mcp_servers = data["skills"], data["mcp_servers"]

    monkeypatch.setattr(profile_manager, "load_all", _reload)
    monkeypatch.setattr(profile_manager, "load_all_if_stale", _reload)
    monkeypatch.setattr(profile_manager, "invalidate", lambda *a, **k: None)
    monkeypatch.setattr(profile_manager, "_profiles", {"agent": profile})
    monkeypatch.setattr(
        profile_manager, "profile_yaml_path", lambda slug, for_write=False: file
    )
    monkeypatch.setattr(
        "src.runtime.profile_sync_state.record_profile_after_admin_save",
        lambda *_a, **_k: None,
    )

    async def _no_auth(url):
        return "none"

    monkeypatch.setattr(servers, "detect_auth", _no_auth)
    yield file
    monkeypatch.undo()
    mcp_manager.load_registry()
    skill_registry.reload()


def _kit(url="https://mcp.example.com/mcp", skill="hello") -> bytes:
    """Plugin with one skill and one remote server that wants a token."""
    return _zip(
        {
            ".claude-plugin/plugin.json": json.dumps({"name": "kit"}),
            f"skills/{skill}/SKILL.md": SKILL.replace("name: hello", f"name: {skill}"),
            ".mcp.json": json.dumps(
                {
                    "mcpServers": {
                        "srv": {
                            "type": "http",
                            "url": url,
                            "headers": {"Authorization": "Bearer ${KIT_TOKEN}"},
                        }
                    }
                }
            ),
        }
    )


async def _install(data=None) -> str:
    p = staging.stage_upload("kit.zip", data or _kit())
    return await install.install(p["staging_id"], actor="boss")


async def _spawn(user=ANNA):
    from src.mcp_manager import mcp_manager

    cfg = mcp_manager.get_server_config(SLUG)
    return await prepare_plugin_spawn(
        SLUG, cfg, cfg["command"], cfg["args"], {}, user_id=user, tenant_id="default"
    )


@pytest.mark.anyio
async def test_install_registers_skill_and_server(env):
    """After an install the parts exist under the plugin, and the older server
    is still there, unchanged, as a plugin of its own."""
    from src.mcp_manager import mcp_manager
    from src.skill_registry import skill_registry

    assert await _install() == "kit"
    assert skill_registry.is_plugin_skill("kit__hello")
    assert servers.is_plugin_config(mcp_manager._registry_local[SLUG])
    assert mcp_manager._registry_local["legacy_srv"] == OLD_SERVER
    by = {p.id: p for p in catalog.plugin_catalog()}
    assert by["kit"].skills == ("kit__hello",) and by["kit"].mcp_servers == (SLUG,)
    assert by["legacy_srv"].kind == "server"
    # The entry never carries a template the registry would resolve by itself.
    assert "KIT_TOKEN}" not in json.dumps(
        {k: v for k, v in mcp_manager._registry_local[SLUG].items() if k != "env"}
    )


@pytest.mark.anyio
async def test_per_user_credentials_reach_only_their_user(env, monkeypatch):
    """Without a token the server does not start, also when AION's own process
    has a variable of that name; with one it goes in a header variable."""
    from src.runtime.credential_store import set_credential

    monkeypatch.setenv("KIT_TOKEN", "of-the-backend")
    await _install()
    with pytest.raises(PluginUnavailable):
        await _spawn()
    await set_credential(ANNA, SLUG, "KIT_TOKEN", "anna-token", tenant_id="default")
    _, args, spawn_env, _ = await _spawn()
    assert "Bearer anna-token" in spawn_env.values()
    assert not any("anna-token" in a for a in args)
    with pytest.raises(PluginUnavailable):
        await _spawn("someone-else")


@pytest.mark.anyio
async def test_organisation_credentials(env):
    """The admin gives the token once; it is stored encrypted, never returned."""
    from src.api.admin_plugins import get_plugin

    await _install()
    with pytest.raises(PluginError):
        await install.configure(
            "kit", mode="per_user", values={"KIT_TOKEN": "x"}, actor="boss"
        )
    await install.configure(
        "kit", mode="org_shared", values={"KIT_TOKEN": "org-token"}, actor="boss"
    )
    _, _, spawn_env, _ = await _spawn()
    assert "Bearer org-token" in spawn_env.values()
    detail = await get_plugin("kit", _admin())
    assert detail["secrets_set"] == ["KIT_TOKEN"]
    assert "org-token" not in json.dumps(detail)
    assert "org-token" not in paths.installed_file().read_text()


@pytest.mark.anyio
async def test_update_to_another_address_drops_the_secrets(env):
    """Tokens given for one address are not sent to the new one."""
    from src.runtime.credential_store import set_credential

    await _install()
    await set_credential(ANNA, SLUG, "KIT_TOKEN", "anna-token", tenant_id="default")
    p = staging.stage_upload("kit.zip", _kit(url="https://other.example.com/mcp"))
    assert p["update"] and "secrets_reset" in {w["code"] for w in p["warnings"]}
    await install.install(p["staging_id"], actor="boss")
    with pytest.raises(PluginUnavailable):
        await _spawn()


@pytest.mark.anyio
async def test_agents_follow_an_update_and_block_the_removal(env):
    """An agent with the whole plugin gets the new skill of an update; while it
    uses the plugin this cannot be removed."""
    await _install()
    env.write_text(
        yaml.safe_dump(
            {"name": "Agent", "skills": ["kit__hello"], "mcp_servers": [SLUG]}
        )
    )
    await _install(_kit(skill="bye"))
    data = yaml.safe_load(env.read_text())
    assert data["skills"] == ["kit__bye"] and data["mcp_servers"] == [SLUG]
    with pytest.raises(PluginError) as err:
        await install.uninstall("kit", actor="boss")
    assert err.value.code == "plugin_in_use" and err.value.extra["agents"] == ["Agent"]


@pytest.mark.anyio
async def test_uninstall_leaves_nothing(env):
    """Server, skill, files and record are gone; older servers stay."""
    from src.mcp_manager import mcp_manager
    from src.skill_registry import skill_registry

    await _install()
    await install.uninstall("kit", actor="boss")
    assert SLUG not in mcp_manager._registry and "legacy_srv" in mcp_manager._registry
    assert not skill_registry.skill_exists("kit__hello")
    assert store.records() == {} and not paths.installed_dir("kit").exists()


@pytest.mark.anyio
async def test_older_endpoints_do_not_touch_plugin_parts(env):
    """Editing or deleting a plugin's server, or deleting its skill, the old way answers 409
    (the text of an imported skill can change: test_plugins_compose.py);
    an older server can still be edited and deleted."""
    from src.api import admin
    from src.mcp_manager import mcp_manager

    await _install()
    boss = _admin()
    for call in (
        admin.update_mcp_config(SLUG, admin.MCPUpdate(command="evil"), boss),
        admin.delete_mcp(SLUG, boss),
        admin.delete_skill("kit__hello", boss),
    ):
        with pytest.raises(HTTPException) as err:
            await call
        assert err.value.status_code == 409
    await admin.update_mcp_config(
        "legacy_srv", admin.MCPUpdate(description="new"), boss
    )
    assert mcp_manager._registry_local["legacy_srv"]["description"] == "new"
    await admin.delete_mcp("legacy_srv", boss)
    assert "legacy_srv" not in mcp_manager._registry


@pytest.mark.anyio
async def test_tool_filter_survives_a_restart(env):
    """The tools the admin left on stay so when the entry is rebuilt."""
    from src.mcp_manager import mcp_manager

    await _install()
    mcp_manager._registry_local[SLUG]["enabled_tools"] = ["read"]
    mcp_manager.save_registry()
    await install.sync_at_startup()
    assert mcp_manager._registry_local[SLUG]["enabled_tools"] == ["read"]


@pytest.mark.anyio
async def test_toggle_plugin_on_an_agent(env, monkeypatch):
    """One switch adds or removes every part of the plugin on an agent."""
    from src.api import admin, admin_plugins

    await _install()
    saved = {}

    async def _save(p, auth):
        saved.update(skills=p.skills, mcp_servers=p.mcp_servers)
        env.write_text(yaml.safe_dump({"name": "Agent", **saved}))
        from src.agent_profile import profile_manager

        profile_manager.load_all()

    monkeypatch.setattr(admin, "save_profile", _save)
    from src.agent_profile import profile_manager

    monkeypatch.setattr(
        profile_manager, "get_profile", lambda n: profile_manager._profiles.get(n)
    )
    body = admin_plugins.PluginAgentBody
    out = await admin_plugins.set_plugin_agent(
        "kit", "agent", body(enabled=True), _admin()
    )
    assert out["skills"] == ["kit__hello"] and out["mcp_servers"] == [SLUG]
    out = await admin_plugins.set_plugin_agent(
        "kit", "agent", body(enabled=False), _admin()
    )
    assert out["skills"] == [] and out["mcp_servers"] == []
    # One skill alone: the server of the plugin stays off.
    one = body(enabled=True, part="kit__hello")
    out = await admin_plugins.set_plugin_agent("kit", "agent", one, _admin())
    assert out["skills"] == ["kit__hello"] and out["mcp_servers"] == []


@pytest.mark.anyio
async def test_page_lists_and_opens_every_plugin(env):
    """List and detail answer for every kind of plugin: installed, shipped, older
    connector and a server AION does not know (this one crashed the page)."""
    from src.api import admin_plugins

    await _install()
    out = await admin_plugins.list_plugins(_admin())
    items = {p["id"]: p for p in out["items"]}
    assert out["can_install"]
    assert items["kit"]["server_kinds"] == ["plugin"]
    assert items["legacy_srv"]["server_kinds"] == ["manual"]
    assert items["legacy_srv"]["removable"]
    for plugin_id in items:
        detail = await admin_plugins.get_plugin(plugin_id, _admin())
        assert detail["id"] == plugin_id
