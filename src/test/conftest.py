"""Shared pytest plugins for src/test."""

pytest_plugins = [
    "src.test.mcp_oauth_test_helpers",
    "src.test.whatsapp_test_helpers",
]


import sys

import pytest


@pytest.fixture(autouse=True)
def _restore_session_maker_bindings():
    """A module first imported while a test patches the session factory keeps
    the patched one (``from src.data.engine import get_async_session_maker``)
    and would use that test's database from then on: put the real one back.
    Torn down after ``monkeypatch``, being autouse."""
    from src.data import engine

    real = engine.get_async_session_maker
    yield
    for name, module in list(sys.modules.items()):
        if name.startswith("src.") and module is not None:
            if vars(module).get("get_async_session_maker", real) is not real:
                module.get_async_session_maker = real


@pytest.fixture(autouse=True)
def _clear_access_principal_cache():
    """Each test starts with an empty ``src.access`` principal cache: tests
    reuse user ids across isolated DBs and write access rows directly."""
    from src.access.principal import clear_principal_cache

    clear_principal_cache()
    yield
    clear_principal_cache()


def pytest_configure(config):
    config.addinivalue_line(
        "markers", "integration: test con processi o servizi reali (node, rete)"
    )
