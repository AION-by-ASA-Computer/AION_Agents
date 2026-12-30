#!/usr/bin/env python3
"""Restore an AION backup (restic snapshot or legacy tar.gz archive).

Examples:
  python scripts/aion_restore.py --snapshot latest --dry-run
  python scripts/aion_restore.py --snapshot latest
  python scripts/aion_restore.py data/_backups/aion_backup_20260101_020000.tar.gz.enc --dry-run

Stop the backend before a real restore (the script refuses when port 8001 is
listening unless ``--force`` is passed). A safety snapshot is created first;
use ``--no-safety-snapshot`` to skip it.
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


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="AION restore")
    ap.add_argument("archive", nargs="?", type=Path, help="Legacy aion_backup_*.tar.gz archive")
    ap.add_argument("--snapshot", default=None, help="restic snapshot id or 'latest'")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--force", action="store_true")
    ap.add_argument(
        "--no-safety-snapshot",
        action="store_true",
        help="Skip the pre-restore safety snapshot",
    )
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    _load_env()

    if args.archive is not None and args.snapshot is not None:
        print("use either an archive path or --snapshot", file=sys.stderr)
        return 2
    if args.archive is None and args.snapshot is None:
        args.snapshot = "latest"

    from src.backup.restore import (
        RestoreError,
        restore_legacy_archive,
        restore_restic_snapshot,
    )

    try:
        if args.archive is not None:
            result = restore_legacy_archive(
                args.archive,
                dry_run=args.dry_run,
                force=args.force,
                safety_snapshot=not args.no_safety_snapshot,
            )
        else:
            result = restore_restic_snapshot(
                args.snapshot,
                dry_run=args.dry_run,
                force=args.force,
                safety_snapshot=not args.no_safety_snapshot,
            )
    except RestoreError as exc:
        if args.json:
            print(json.dumps({"ok": False, "error": exc.code, "detail": exc.detail}))
        else:
            print(f"restore failed: {exc.code} {exc.detail}".strip(), file=sys.stderr)
        return 2
    except Exception as exc:  # noqa: BLE001
        if args.json:
            print(json.dumps({"ok": False, "error": "restore_failed", "detail": str(exc)}))
        else:
            print(f"restore failed: {exc}", file=sys.stderr)
        return 2

    if args.dry_run and not args.json and "members" in result:
        for name in result.get("members") or []:
            print(name)
        return 0
    if args.dry_run and not args.json and "entries" in result:
        for entry in result.get("entries") or []:
            print(entry.get("logical"))
        return 0
    if args.json:
        print(json.dumps({"ok": True, **result}, indent=2, sort_keys=True))
    else:
        if args.dry_run:
            print("dry-run: no changes written")
        else:
            src = result.get("snapshot") or result.get("archive")
            print(f"restore completed from {src}")
            if result.get("safety_snapshot"):
                print(f"safety snapshot: {result['safety_snapshot']}")
            if result.get("set_aside"):
                print(
                    "moved to data/retired, because the backup has them in another "
                    f"plugin: {', '.join(result['set_aside'])}"
                )
            print("Restart the AION backend now (migrations run automatically).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
