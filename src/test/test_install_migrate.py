"""``install.sh migrate``: moving a git-clone stack to the managed installation.

The script runs against stub ``docker`` and ``curl`` commands that log every
call, so the order of the steps and the resulting ``.env`` can be asserted
without a Docker daemon.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="bash script")

# Behaviour is driven by STUB_* variables; every invocation is logged with the
# AION_VERSION compose would see.
DOCKER_STUB = r"""#!/usr/bin/env bash
echo "AION_VERSION=${AION_VERSION:-unset} docker $*" >> "$STUB_LOG"
case "$*" in
  "compose version"|info*) ;;
  *"config --format json"*) echo '{"name":"aion-agent"}' ;;
  *"ps -q backend"*) echo c1 ;;
  *".Config.Image"*) echo "$STUB_IMAGE" ;;
  *".State.Health.Status"*) echo healthy ;;
  cp\ *) echo '{"version":"2.0.0"}' > "${@: -1}" ;;
  *"select version_num"*) echo abc123 ;;
  *"show abc123"*) exit "${STUB_SCHEMA_RC:-0}" ;;
  *"ls scripts/upgrades"*) echo "README.md __init__.py" ;;
  *" pull"*) exit "${STUB_PULL_RC:-0}" ;;
  *volume.tar.gz*) exit "${STUB_BACKUP_RC:-0}" ;;
esac
exit 0
"""


def _install(tmp_path: Path) -> Path:
    """A clone with a hand-started source build and project files on the host."""
    app = tmp_path / "app"
    (app / "scripts").mkdir(parents=True)
    (app / "data" / "projects" / "alfa").mkdir(parents=True)
    (app / "data" / "projects" / "alfa" / "note.txt").write_text("x")
    (app / "config").mkdir()
    (app / "config" / "mcp_registry.local.yaml").write_text("mcpServers: {}\n")
    shutil.copy(ROOT / "scripts" / "install.sh", app / "scripts")
    shutil.copy(ROOT / "docker-compose.ghcr.yml", app)
    (app / ".env").write_text(
        "DOMAIN=cliente.example.com\nCADDY_HTTP_PORT=8066\nCOMPOSE_PROFILES=extra\n"
    )
    return app


def _run(tmp_path: Path, app: Path, *args: str, **stub: str):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    for name, body in (("docker", DOCKER_STUB), ("curl", "#!/bin/sh\nexit 1\n")):
        (bin_dir / name).write_text(body)
        (bin_dir / name).chmod(0o755)
    env = {k: v for k, v in os.environ.items() if not k.startswith("AION_")}
    env.update(
        PATH=f"{bin_dir}{os.pathsep}{env['PATH']}",
        STUB_LOG=str(tmp_path / "docker.log"),
        STUB_IMAGE="aion/backend:latest",
        AION_HEALTH_INTERVAL_SEC="0",
        **stub,
    )
    proc = subprocess.run(
        ["bash", "scripts/install.sh", "migrate", "--version", "2.1.0", *args],
        cwd=app,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    log = tmp_path / "docker.log"
    return proc, log.read_text().splitlines() if log.exists() else []


def _env_file(app: Path) -> dict[str, str]:
    lines = (app / ".env").read_text().splitlines()
    return dict(line.split("=", 1) for line in lines if "=" in line)


def _position(log: list[str], fragment: str) -> int:
    return next(i for i, line in enumerate(log) if fragment in line)


def test_source_build_is_migrated(tmp_path):
    """Pull first, then stop, backup, migrate and start; settings are kept."""
    app = _install(tmp_path)
    proc, log = _run(tmp_path, app, "--yes")
    assert proc.returncode == 0, proc.stdout + proc.stderr

    order = [
        " pull",
        "show abc123",
        " stop",
        "volume.tar.gz",
        "upgrade_runner",
        " up -d",
    ]
    positions = [_position(log, step) for step in order]
    assert positions == sorted(positions), log
    assert "--from 2.0.0 --to 2.1.0" in log[_position(log, "upgrade_runner")]
    # The target version, not the script default "latest", reaches compose.
    assert log[_position(log, " up -d")].startswith("AION_VERSION=2.1.0 ")

    env = _env_file(app)
    assert env["AION_VERSION"] == "2.1.0"
    assert env["COMPOSE_PROFILES"] == "extra,updater"
    assert env["AION_UPDATER_TOKEN"]
    assert env["AION_PROJECTS_HOST_DIR"] == "./data/projects"
    assert env["AION_PROJECTS_MOUNT_TARGET"] == "/app/data/projects"
    assert env["AION_PROJECTS_MOUNT_MODE"] == "rw"
    assert env["AION_MCP_REGISTRY_LOCAL_PATH"] == "/app/config/mcp_registry.local.yaml"
    assert env["CADDY_HTTP_PORT"] == "8066"
    backup = next((app / "data" / "_backups").glob("migrate_*"))
    assert "AION_VERSION" not in (backup / "env").read_text()


@pytest.mark.parametrize(
    "stub", [{"STUB_PULL_RC": "1"}, {"STUB_SCHEMA_RC": "1"}], ids=["pull", "schema"]
)
def test_failed_preflight_changes_nothing(tmp_path, stub):
    """Missing images or a newer database leave the running stack untouched."""
    app = _install(tmp_path)
    before = (app / ".env").read_text()
    proc, log = _run(tmp_path, app, "--yes", **stub)
    assert proc.returncode != 0
    assert (app / ".env").read_text() == before
    assert not any(" stop" in line or " up -d" in line for line in log)


def test_failed_backup_restarts_the_stack(tmp_path):
    """Without a backup nothing is edited and the old containers start again."""
    app = _install(tmp_path)
    before = (app / ".env").read_text()
    proc, log = _run(tmp_path, app, "--yes", STUB_BACKUP_RC="1")
    assert proc.returncode != 0
    assert (app / ".env").read_text() == before
    assert any(line.endswith("docker-compose.ghcr.yml start") for line in log)


def test_dry_run_changes_nothing(tmp_path):
    """``--dry-run`` neither downloads nor stops anything."""
    app = _install(tmp_path)
    before = (app / ".env").read_text()
    proc, log = _run(tmp_path, app, "--dry-run")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert (app / ".env").read_text() == before
    assert not any(" pull" in line or " stop" in line for line in log)


def test_override_file_blocks_a_source_build(tmp_path):
    """The managed stack ignores overrides, so migrating would drop them."""
    app = _install(tmp_path)
    (app / "docker-compose.override.yml").write_text("services: {}\n")
    proc, _ = _run(tmp_path, app, "--yes")
    assert proc.returncode != 0
    assert "override" in proc.stderr


def test_upgrade_does_not_override_env_with_defaults():
    """Compose lets the shell win over ``.env``: defaults must be dropped."""
    script = (ROOT / "scripts" / "install.sh").read_text(encoding="utf-8")
    start = script.index('if [[ "$SUBCOMMAND" == "upgrade" || ')
    block = script[start : script.index("\nfi\n", start)]
    assert 'unset "$_key"' in block
    assert "export -n AION_VERSION" in block


def test_default_projects_mount_is_on_the_host():
    """The sandbox needs project files on the host; scripts/ is never mounted."""
    compose = (ROOT / "docker-compose.ghcr.yml").read_text(encoding="utf-8")
    assert "${AION_PROJECTS_HOST_DIR:-./data/projects}:" in compose
    assert "aion_data:/mnt/aion_volume:ro" in compose
    assert "no-projects" not in compose
