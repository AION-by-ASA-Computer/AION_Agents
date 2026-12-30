"""Failed Alembic migrations must stop the upgrade, not the backend startup.

Uses the failure seen in practice: ``alembic_version`` names a revision that is
no longer in ``migrations/versions`` (a migration renamed before its merge).
"""

from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
from alembic.util.exc import CommandError

from src.data import migrations

ROOT = Path(__file__).resolve().parents[2]
UNKNOWN_REVISION = "gone00000000"


def _db_at_unknown_revision(path: Path) -> str:
    """Create a SQLite DB stamped with an unknown revision; return its async URL."""
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL)")
        conn.execute("INSERT INTO alembic_version VALUES (?)", (UNKNOWN_REVISION,))
    return f"sqlite+aiosqlite:///{path}"


def _run_init_script(db_url: str) -> subprocess.CompletedProcess[str]:
    """Run the script exactly as ``upgrade_core.py`` does, on the given DB."""
    return subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "init_unified_db.py")],
        cwd=ROOT,
        env={**os.environ, "AION_DB_URL": db_url},
        capture_output=True,
        text=True,
        timeout=120,
    )


def test_default_mode_logs_and_continues(tmp_path, monkeypatch):
    """Backend startup keeps its behaviour: the error never reaches the caller."""
    monkeypatch.setenv("AION_DB_URL", _db_at_unknown_revision(tmp_path / "aion.db"))
    migrations.run_migrations()


def test_strict_mode_raises(tmp_path, monkeypatch):
    """Strict mode hands the original Alembic error to the caller."""
    monkeypatch.setenv("AION_DB_URL", _db_at_unknown_revision(tmp_path / "aion.db"))
    with pytest.raises(CommandError, match=UNKNOWN_REVISION):
        migrations.run_migrations(strict=True)


def test_init_script_fails_when_migrations_fail(tmp_path):
    """The upgrade step exits non-zero, shows the cause and never says SUCCESS."""
    result = _run_init_script(_db_at_unknown_revision(tmp_path / "aion.db"))
    assert result.returncode == 1
    assert UNKNOWN_REVISION in result.stdout
    assert "SUCCESS" not in result.stdout


def test_init_script_succeeds_on_a_new_db(tmp_path):
    """A healthy DB is still initialised, also when the script runs twice."""
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'aion.db'}"
    for _ in range(2):
        result = _run_init_script(db_url)
        assert result.returncode == 0, result.stdout + result.stderr
        assert "SUCCESS" in result.stdout
