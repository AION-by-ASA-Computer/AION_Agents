"""SQL QueryMemory scope helpers and database keys (projects phase 4).

Saved SQL queries are personal and tagged with the database they ran on.
Covers:
- ``env_default_scope`` (kept helper);
- ``database_key_from_env``: the key of a SQL MCP server from its resolved
  env (DB URLs, ``*_HOST`` + ``*_DATABASE`` pairs), ``None`` for non-SQL
  servers (Odoo's ``ODOO_URL`` + ``ODOO_DB`` included) and for unresolved
  ``${VAR}`` placeholders.
"""

from __future__ import annotations

import os
from unittest.mock import patch

from src.memory.sql_query_memory.database_key import (
    database_key_from_env,
    format_database_key,
)
from src.memory.sql_query_memory.scope import env_default_scope


def test_env_default_scope():
    """Invalid values fall back to ``per_user``."""
    with patch.dict(os.environ, {"AION_SQL_QM_DEFAULT_SCOPE": "shared"}, clear=False):
        assert env_default_scope() == "shared"
    with patch.dict(os.environ, {"AION_SQL_QM_DEFAULT_SCOPE": "invalid"}, clear=False):
        assert env_default_scope() == "per_user"


def test_database_key_from_url_drops_credentials():
    """A DB URL in env (or in the args) gives ``server:host:port/db``,
    lower-case and without user/password."""
    env = {"POSTGRES_URL": "postgresql://Luca:secret@DB.Example:5432/Sales"}
    key = database_key_from_env("toolbox-postgres", env)
    assert key == "toolbox-postgres:db.example:5432/sales"
    assert "secret" not in key and "luca" not in key
    args = ["--url", "mysql://u:p@mysql.local/erp"]
    assert (
        database_key_from_env("toolbox-mysql", {}, args)
        == "toolbox-mysql:mysql.local/erp"
    )


def test_database_key_from_host_and_database_vars():
    """``*_HOST`` / ``*_SERVER`` + ``*_DATABASE`` (+ ``*_PORT``) of the same prefix."""
    env = {"MSSQL_HOST": "sql01", "MSSQL_PORT": "1433", "MSSQL_DATABASE": "Gestionale"}
    assert database_key_from_env("mssql", env) == "mssql:sql01:1433/gestionale"
    env = {"MSSQL_SERVER": "sql02", "MSSQL_DATABASE": "hr"}
    assert database_key_from_env("mssql", env) == "mssql:sql02/hr"


def test_database_key_none_for_non_sql_servers():
    """Non-SQL servers and unresolved placeholders give no key (no filter)."""
    assert (
        database_key_from_env("odoo", {"ODOO_URL": "https://erp", "ODOO_DB": "prod"})
        is None
    )
    assert database_key_from_env("grafana", {"GRAFANA_URL": "https://g"}) is None
    assert database_key_from_env("pg", {"POSTGRES_URL": "${AION_USER_PG_URL}"}) is None
    assert format_database_key("srv", "", "") == "srv"
