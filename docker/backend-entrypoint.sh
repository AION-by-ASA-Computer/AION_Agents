#!/bin/sh
# Sync versioned templates (*_std) into writable runtime dirs before uvicorn.
# Controlled by AION_SYNC_ON_BOOT (default 1). Set to 0 to skip (debug only).
set -e

# Project files written into the data volume by older releases are copied to the
# host folder now mounted over it. Runs before anything can write there, and a
# failure stops the boot (set -e) rather than start with half of the files.
python scripts/move_projects_to_host.py

if [ "${AION_SYNC_ON_BOOT:-1}" = "1" ]; then
  # The sync replaces the shipped agents nobody edited: keep those that work with a
  # server the new version no longer has. If the check fails, replace none.
  if python scripts/retire_mcp_servers.py --protect; then SYNC_MODE=--force; else SYNC_MODE=; fi
  echo "[aion-entrypoint] Syncing config_std -> config ..."
  python scripts/sync_config.py $SYNC_MODE
  echo "[aion-entrypoint] Syncing AION servers -> mcp_servers ..."
  python scripts/sync_mcp_servers.py --force
  if [ -f scripts/merge_mcp_registry_from_std.py ]; then
    echo "[aion-entrypoint] Merging new MCP slugs from config_std -> config/mcp_registry.yaml ..."
    python scripts/merge_mcp_registry_from_std.py
  fi
  echo "[aion-entrypoint] Reconciling .env <-> data/runtime.env ..."
  python scripts/sync_runtime_env.py
  # Servers AION no longer ships: removed when unused, kept when in use.
  # Never blocks the start of the backend.
  python scripts/retire_mcp_servers.py || echo "[aion-entrypoint] retire_mcp_servers failed: nothing removed"
  python scripts/skills_to_plugins.py || echo "[aion-entrypoint] skills_to_plugins failed: skills and servers stay where they are"
  if [ -f scripts/seed_mcp_integration_configs.py ]; then
    echo "[aion-entrypoint] Syncing MCP connector integration catalog & registry ..."
    python scripts/seed_mcp_integration_configs.py
    python scripts/sync_mcp_integration_from_catalog.py
  fi
else
  echo "[aion-entrypoint] AION_SYNC_ON_BOOT=0 — skipping config/MCP sync"
fi

exec "$@"
