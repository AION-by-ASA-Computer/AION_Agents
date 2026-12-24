#!/usr/bin/env python3
"""AION backup CLI.

Examples:
  python scripts/aion_backup.py --output data/_backups   # portable tar.gz (upgrade/install)
  python scripts/aion_backup.py run                      # restic snapshot (configured repo)
  python scripts/aion_backup.py --status                 # last run status (JSON)
  python scripts/aion_backup.py --snapshots              # repository snapshots (JSON)

Backups are disabled by default; an administrator enables them from the admin
UI or via ``AION_BACKUP_ENABLED=1`` plus destination/password env vars.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _load_env() -> None:
    """Load .env + runtime.env into the process for standalone CLI runs."""
    try:
        from src.runtime.env_sync import apply_merged_env_to_os

        apply_merged_env_to_os(respect_process_env=True)
    except Exception:
        try:
            from dotenv import load_dotenv

            load_dotenv(ROOT / ".env")
            load_dotenv(ROOT / ".env.local", override=False)
        except Exception:
            pass


def _build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="AION backup")
    ap.add_argument(
        "command",
        nargs="?",
        choices=("run", "status", "snapshots", "check"),
        default=None,
        help="run (default), status, snapshots or check",
    )
    ap.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Legacy portable tar.gz output directory (pre-upgrade compatibility)",
    )
    ap.add_argument("--status", action="store_true", help="Print backup status JSON")
    ap.add_argument("--snapshots", action="store_true", help="List repository snapshots (JSON)")
    ap.add_argument("--json", action="store_true", help="Machine-readable output")
    return ap


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    _load_env()

    if args.output is not None:
        from src.backup import engine

        try:
            arc = engine.create_legacy_archive(args.output)
        except Exception as exc:  # noqa: BLE001
            print(f"backup failed: {exc}", file=sys.stderr)
            return 2
        print(arc)
        return 0

    from src.backup import engine, restic
    from src.backup.config import BackupConfig

    command = args.command or "run"
    if args.status or command == "status":
        print(json.dumps(engine.load_status(), indent=2, sort_keys=True))
        return 0

    cfg = BackupConfig.from_env()
    if args.snapshots or command == "snapshots":
        if not cfg.configured:
            print(
                "backup not configured: " + ", ".join(cfg.missing_fields),
                file=sys.stderr,
            )
            return 2
        try:
            rows = restic.list_snapshots(cfg, allow_missing=True)
        except Exception as exc:  # noqa: BLE001
            print(f"snapshots failed: {exc}", file=sys.stderr)
            return 2
        print(json.dumps(rows, indent=2, sort_keys=True))
        return 0

    if command == "check":
        if not cfg.configured:
            print(
                "backup not configured: " + ", ".join(cfg.missing_fields),
                file=sys.stderr,
            )
            return 2
        try:
            result = restic.check(cfg)
        except Exception as exc:  # noqa: BLE001
            print(f"check failed: {exc}", file=sys.stderr)
            return 2
        print(json.dumps(result, indent=2, sort_keys=True))
        return 0

    # run
    if not cfg.configured:
        print(
            "backup not configured: " + ", ".join(cfg.missing_fields),
            file=sys.stderr,
        )
        return 2
    try:
        run = engine.run_backup(cfg, triggered_by="cli")
    except engine.BackupError as exc:
        if args.json:
            print(json.dumps({"ok": False, "error": exc.code, "detail": exc.detail}))
        else:
            print(f"backup failed: {exc.code} {exc.detail}".strip(), file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps({"ok": True, "run": run}, sort_keys=True))
    else:
        print(f"snapshot: {run.get('snapshot_id')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
