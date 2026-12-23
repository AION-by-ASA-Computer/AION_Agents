---
title: Backups
sidebar_position: 7
description: Encrypted incremental backups of the AION database, sessions, configuration and memories — enabled from the admin UI, stored locally or on S3-compatible object storage, and restored with one command.
---

# Backups

AION can back up its data automatically with [restic](https://restic.net/), an
open-source backup engine that stores **encrypted, deduplicated, incremental
snapshots**. Backups are **disabled by default**: each customer enables them
from the admin panel (**Admin → Backup**), chooses a destination (an
S3-compatible bucket for offsite protection or a local folder) and a repository
password, and optionally a daily schedule. The GHCR backend image already
includes the `restic` binary, so existing installations only need the usual
image update to get the feature.

This page is for administrators and operators. It covers what is protected,
how to enable backups from the admin UI, the command-line equivalents, and how
to restore — including the legacy `aion_backup_*.tar.gz` archives still
produced before updates.

## What is backed up

A backup is a restic snapshot plus a manifest (`aion-backup-manifest.json`) that
maps every component back to its live path. SQLite databases are not copied as
raw files: AION takes a **consistent online snapshot** of each database (SQLite
backup API, safe with WAL mode and concurrent traffic) and stores it in the
snapshot.

| Component | Where (GHCR stack) | Notes |
|---|---|---|
| Unified database | `/app/data/aion.db` inside the `aion_data` volume — resolved from `AION_DB_URL` | Users, chats, messages, credentials (encrypted), audit chain, settings, projects, LTM/Mnemos notes. Consistent SQLite snapshot. |
| Secondary databases | `data/chat_memory.db`, `data/agent_dbs/**/*.db`, `data/mem0/history.db`, legacy Chroma SQLite files | Included when present, always via SQLite snapshot. |
| Session and project files | `data/sessions/`, `data/projects/` (host bind mount for `data/sessions`) | User uploads and workspaces. `derived/` extraction folders are excluded (regenerable). Can be turned off per installation (`Aion → Backup → Include session and project files`) for smaller backups. |
| Profile state and memories | `data/profiles/` (`MEMORY.md`, `USER.md`), `data/skills/generated/`, `data/plugins/` | Not rebuildable. |
| Projects and research artefacts | `data/projects/*/context/` (documents, `SOUL.md`), `data/deep_research/`, `data/plan_execution/` | Project documents are owner-uploaded and not rebuildable. |
| Runtime configuration | `config/`, `config_proprietary/` (when present), `mcp_servers/custom/` (custom uploaded MCP servers), `.env`, `data/runtime.env` | Runtime customizations and secrets. `.env` holds `AION_CREDENTIAL_ENCRYPTION_KEY`: without it restored credentials cannot be decrypted. |
| Other small data | Remaining top-level entries of `AION_DATA_DIR` (e.g. `eval_datasets`, `elements`) | Enumerated and included individually. |

**Always excluded** (regenerable or operational noise): `data/_backups/` (the
restic repository/legacy archives themselves), `data/cache/`, `data/models/`,
`data/chroma_embedding_cache/`, `data/diagnostics/` (LLM call audits),
`data/eval_runs/`, `data/logs/`, `data/profiling/`, `data/updater/`,
`data/users/*/mcp_home`, `__pycache__`, `.DS_Store`, and the derived folders
under `session`/`project` trees. **Redis** (queues, approval waits) and
**Caddy** TLS state are not backed up: Redis holds transient state and Caddy
renews certificates automatically.

:::note External database
The standard GHCR stack uses SQLite (`sqlite+aiosqlite:///data/aion.db`). If
`AION_DB_URL` points to an external server (for example PostgreSQL), the file
snapshot does not apply: the backup manifest records
`database_not_sqlite` as a warning and you must protect that database with its
own native tool (`pg_dump`, provider snapshots). All file components are still
backed up.
:::

## Enable backups from the admin UI

Open **Admin → Backup** (requires the *Settings* permission or super-admin).
The page shows the last run, the next scheduled run, the repository, the
snapshot list and the configuration form.

1. **Choose a destination.**
   - **S3 compatible** (recommended — true offsite): fill *Endpoint URL*,
     *Bucket*, *Prefix*, *Region*, *Access key ID* and *Secret access key*.
     For AWS leave the endpoint empty (region selects the host); for
     MinIO/Wasabi/Backblaze/Hetzner/etc. enter the service URL, e.g.
     `https://s3.eu-central-1.wasabisys.com`. The bucket is created on first
     run if the credentials allow it; otherwise create it beforehand.
   - **Local directory**: a path inside the server (default
     `data/_backups/restic`). Convenient for tests or when an external process
     syncs the folder elsewhere, but the repository lives on the same machine
     (or the same volume): it is not a disaster-recovery copy.
2. **Set the repository password** (at least 8 characters, stored in
   `data/runtime.env` masked in the UI after saving). The password encrypts
   every snapshot. **Store it outside the server** (password manager, vault):
   if it is lost, no snapshot can be restored.
3. Optionally enable **automatic backups** and set the cron expression (five
   fields, default daily at 02:00 UTC), timezone (IANA, e.g. `Europe/Rome`) and
   retention (**7 daily, 4 weekly, 12 monthly** by default).
4. **Save**. The schedule is applied immediately — no restart is required
   (the backend runs a single scheduler process, as required by the
   single-worker deployment).
5. Click **Back up now** to run the first snapshot and verify that it appears
   under *Snapshots*.

Everything is also available as `AION_BACKUP_*` variables in `.env` (see the
table below); values edited in the admin UI are stored as overrides in
`data/runtime.env`, so they survive upgrades.

## How it works

- **Consistent snapshots**: each run creates a temporary staging folder under
  `data/_backups/.staging/`, snapshots every database with the SQLite backup
  API and writes the manifest; `restic backup` uploads only new chunks (content
  defined chunking, deduplicated, compressed and encrypted with AES-256).
- **Retention**: after a successful snapshot, restic applies the configured
  retention (`forget --prune --keep-daily/weekly/monthly`) to snapshots tagged
  `aion-backup`. If pruning fails, the snapshot is kept and the run records a
  non-fatal `prune_error`.
- **Safety**: a lock file prevents overlapping runs (manual + scheduled). The
  status of the last runs is stored in `data/_backups/status.json` (history of
  the last 20 runs, no secrets). A run interrupted by a container restart is
  marked as an error on the next start.
- **Encryption**: restic repositories are always encrypted; `.env` and the
  database (with its encrypted credentials and audit chain) are inside the
  encrypted repository. Protect the repository like the database itself, and
  keep `AION_CREDENTIAL_ENCRYPTION_KEY` (in `.env`) safe as well — restoring a
  database without that key leaves stored credentials unreadable. As noted in
  [Tamper-evident activity log](../security/audit-chain.md), a backup contains
  the audit chain key of its moment: store it with the same care.

## Command line

The same engine is available from a shell. Inside the GHCR backend container:

```bash
# Manual snapshot using the configuration saved from the admin UI
docker compose exec -T backend python scripts/aion_backup.py run

# Last run status and snapshot list (JSON)
docker compose exec -T backend python scripts/aion_backup.py --status
docker compose exec -T backend python scripts/aion_backup.py --snapshots
```

Outside Docker (development or native install) run the same commands with
`python scripts/aion_backup.py ...` from the repository root (install `restic`
first, e.g. `apt install restic` or `brew install restic`).

The script loads `.env` and `data/runtime.env`; explicit process environment
variables take precedence for keys not forced by overrides. `--status` prints
`data/_backups/status.json`; `--snapshots` queries restic.

### Scheduling alternatives

The built-in scheduler is enough for the GHCR stack (configured in the admin
UI). If you prefer the host scheduler, keep automatic backups disabled in the
admin UI and add a cron entry or systemd timer that runs:

```cron
30 2 * * * cd /path/to/aion && docker compose exec -T backend python scripts/aion_backup.py run >> /var/log/aion-backup.log 2>&1
```

The file lock makes the CLI safe to combine with the admin button.

### Legacy portable archives (`--output`)

`install.sh` and the upgrade tooling still call:

```bash
docker compose exec backend python scripts/aion_backup.py --output /app/data/_backups
# or (image without mounted scripts)
docker run --rm -v "$PWD/.env:/app/.env:ro" -v "$PWD/config:/app/config:ro" \
  -v "$PWD/mcp_servers:/app/mcp_servers:ro" -v "$PWD/data:/app/data:rw" \
  --entrypoint python3 ghcr.io/aion-by-asa-computer/aion-backend:latest \
  scripts/aion_backup.py --output /app/data/_backups
```

This produces `data/_backups/aion_backup_<UTC timestamp>.tar.gz` plus a
`.manifest.json` sidecar using the same consistent SQLite snapshots and
inventory (no restic or password required). It is a point-in-time portable
copy for upgrades and manual rollback; scheduled/encrypted/offsite backups use
the restic repository described above.

## Restore

Restore always verifies the snapshot manifest, validates SQLite snapshots
(`PRAGMA quick_check`), takes a **safety snapshot** of the current data into
`data/_backups/` first, replaces components atomically, and removes stale
`-wal`/`-shm` files next to restored databases. **Stop the backend before
restoring**; the script refuses when port 8001 is listening unless `--force` is
passed.

1. List snapshots:

   ```bash
   docker compose exec -T backend python scripts/aion_restore.py --snapshot latest --dry-run
   ```

2. Stop the backend (leave the other services if you like, or stop the stack):

   ```bash
   docker compose stop backend
   ```

3. Run the restore. The backend container mounts `.env` read-only and does not
   expose the named volume in a writable one-shot process, so use a temporary
   container with the same mounts writable:

   ```bash
   docker run --rm -it \
     -v aion-agent_aion_data:/app/data \
     -v "$PWD/data/sessions:/app/data/sessions" \
     -v "$PWD/config:/app/config" \
     -v "$PWD/mcp_servers:/app/mcp_servers" \
     -v "$PWD/.env:/app/.env" \
     --entrypoint python3 \
     ghcr.io/aion-by-asa-computer/aion-backend:latest \
     scripts/aion_restore.py --snapshot latest --force
   ```

   Check the volume name with `docker volume ls | grep aion_data` if the
   compose project was renamed. The script reads the backup configuration from
   `data/runtime.env` (inside the volume). If the volume is lost or you restore
   to a new server, pass the repository settings through environment variables
   (`-e AION_BACKUP_...`) or restore into a folder first and copy the files.

4. Start the stack again:

   ```bash
   docker compose up -d backend
   ```

   The backend applies Alembic migrations automatically at startup if the
   snapshot comes from an older version.

A legacy tar.gz archive is restored the same way:

```bash
python scripts/aion_restore.py /path/to/aion_backup_20260101_020000.tar.gz --force
```

`--dry-run` lists members/entries without touching data. Paths that escape the
installation root are rejected. With a custom `AION_DATA_DIR` outside the
repository root, the manifest records absolute logical paths and restore writes
back to those recorded paths.

## Security and the 3-2-1 rule

Backups contain personal data, `.env` secrets (credential encryption key,
provider API keys) and the audit chain state. Treat the repository as a copy of
the database:

- Use a long, unique repository password and keep it outside the server
  (without it the repository is unreadable forever).
- Prefer S3-compatible storage in a different account/region from the server;
  restrict the access key to that bucket, enable versioning and, if available,
  object lock/lifecycle rules (and disable lifecycle rules that delete older
  objects too early — restic needs its pack files for all snapshots).
- Keep a second copy offline when the data is critical: the restic repository
  is portable (local folder or S3), so an additional sync of the repository
  folder/bucket is enough.
- Test a restore periodically (`--dry-run` and, on a staging copy, a real
  restore).
- When you replace `.env`, keep the previous copy: old snapshots still need
  the matching credential encryption key to decrypt stored credentials.

## Environment variables

| Variable | Default | Meaning |
|---|---|---|
| `AION_BACKUP_ENABLED` | `0` | Enables the built-in scheduler. Off by default. |
| `AION_BACKUP_SCHEDULE_CRON` | `0 2 * * *` | Five-field cron expression (minute hour day month weekday). |
| `AION_BACKUP_TIMEZONE` | `UTC` | IANA timezone used for the schedule. |
| `AION_BACKUP_KEEP_DAILY` / `_WEEKLY` / `_MONTHLY` | `7` / `4` / `12` | Retention applied after each successful snapshot. |
| `AION_BACKUP_INCLUDE_SESSIONS` | `1` | Include user uploads/workspaces; `0` keeps only DB, config and memory states. |
| `AION_BACKUP_DESTINATION` | `local` | `local` or `s3`. |
| `AION_BACKUP_LOCAL_PATH` | `data/_backups/restic` | Local repository path (relative to the repo root or absolute). |
| `AION_BACKUP_S3_ENDPOINT_URL` | empty | S3-compatible endpoint (empty = AWS `s3.<region>.amazonaws.com`). |
| `AION_BACKUP_S3_BUCKET` | empty | Required for `s3`. |
| `AION_BACKUP_S3_PREFIX` | `aion-agent` | Path prefix inside the bucket. |
| `AION_BACKUP_S3_REGION` | `us-east-1` | AWS region / signing region. |
| `AION_BACKUP_S3_ACCESS_KEY_ID` / `_SECRET_ACCESS_KEY` | empty | Credentials for the bucket (secret masked in the UI). |
| `AION_BACKUP_REPO_PASSWORD` | empty | restic repository password; required to run backups/restores. |
| `AION_BACKUP_RESTIC_BIN` | `restic` | Path/name of the restic binary. |

Admin API endpoints (all require the *Settings* permission and are audited as
`backup.*` events): `GET /admin/backups` (status + masked config),
`PUT /admin/backups/config`, `POST /admin/backups/run`,
`GET /admin/backups/snapshots`.

## Troubleshooting

| Symptom | Cause / fix |
|---|---|
| *restic not available* | The image was built before the restic package was added, or you run natively without restic. Update the image / install restic. |
| `weak_password` | Repository password shorter than 8 characters. |
| `incomplete_config` | Enabling backups without a password or without an S3 bucket. |
| `backup_already_running` | A backup or restore holds `data/_backups/.lock`. Wait; if the process died, the lock is considered stale automatically (dead PID or >24h) or remove it manually after checking no backup runs. |
| S3 `AccessDenied` / `NoSuchBucket` | Credentials/bucket/endpoint or region are wrong; the key needs list/read/write/delete on the prefix; create the bucket or grant create permission. |
| `invalid_schedule` | Cron expression must have 5 fields and the timezone must be a valid IANA name. |
| Restore refused: *backend running* | Stop the backend container (or pass `--force` only if you know the risk). |
| Scheduler badge shows no next run | Backups are disabled or the configuration is incomplete; save the form again and check the status card. |
| Database not included | `AION_DB_URL` is not SQLite; protect the external database separately. |
| Legacy backup path | Old `aion_backup_*.tar.gz` archives remain restorable and are still used automatically before upgrades. |
