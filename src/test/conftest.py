"""Shared pytest plugins for src/test."""

pytest_plugins = [
    "src.test.mcp_oauth_test_helpers",
    "src.test.whatsapp_test_helpers",
]


import pytest


@pytest.fixture(autouse=True)
def _clear_access_principal_cache():
    """Each test starts with an empty ``src.access`` principal cache: tests
    reuse user ids across isolated DBs and write access rows directly."""
    from src.access.principal import clear_principal_cache

    clear_principal_cache()
    yield
    clear_principal_cache()


@pytest.fixture
def sql_agent(monkeypatch):
    """Agent ``sql_assistant`` with the SQL query memory. AION ships no agent for
    databases any more: customers build theirs, and this one stands for it."""
    from src.agent_profile import AgentProfile, profile_manager

    agent = AgentProfile(
        name="SQL",
        description="",
        instructions="Hi",
        slug="sql_assistant",
        skills=["core_protocol", "datasource_memory_protocol"],
        mcp_servers=["query_memory"],
        native_tool_groups=["sql_query_memory"],
    )
    for name in ("get_profile", "resolve_profile"):

        def find(slug, *a, _real=getattr(profile_manager, name), **k):
            return agent if slug == agent.slug else _real(slug, *a, **k)

        monkeypatch.setattr(profile_manager, name, find)
    return agent


def pytest_configure(config):
    config.addinivalue_line(
        "markers", "integration: test con processi o servizi reali (node, rete)"
    )
