"""
Optional runtime setup: filesystem exec policy templates.
Used by setup_core.py and upgrade_core.py.
"""

from __future__ import annotations

import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONFIG_STD = ROOT / "config_std"
CONFIG = ROOT / "config"


def _parse_env_simple(path: Path) -> list[tuple[str, str, str]]:
    out: list[tuple[str, str, str]] = []
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return out
    for raw in text.splitlines():
        s = raw.lstrip()
        if not s or s.startswith("#") or "=" not in raw:
            out.append(("", "", raw))
            continue
        key, _, val = raw.partition("=")
        out.append((key.strip(), val.strip(), raw))
    return out


def ensure_fs_policy_files(*, dry_run: bool, report) -> int:
    """Copy fs_policy templates from config_std into config/ if missing."""
    CONFIG.mkdir(parents=True, exist_ok=True)
    copied = 0
    for name in ("fs_policy.example.yaml", "fs_policy.dev.yaml"):
        src = CONFIG_STD / name
        dst = CONFIG / name
        if not src.is_file():
            report.log_warn(f"FS policy template missing: {src}")
            continue
        if dst.is_file():
            continue
        if dry_run:
            report.log_ok(f"FS policy: would copy {name} -> config/ (dry-run)")
            copied += 1
            continue
        shutil.copy2(src, dst)
        copied += 1
    if copied:
        report.log_ok(f"FS policy templates: copied {copied} file(s) to config/")
    else:
        report.log_ok("FS policy templates: already present in config/")
    return 0


def ensure_fs_policy_dev_active(env_path: Path, *, dry_run: bool, report) -> int:
    """Enable dev exec policy: config/fs_policy.yaml from dev template + .env path."""
    src = CONFIG / "fs_policy.dev.yaml"
    if not src.is_file():
        src = CONFIG_STD / "fs_policy.dev.yaml"
    dst = CONFIG / "fs_policy.yaml"
    rel_policy = "config/fs_policy.yaml"
    if not src.is_file():
        report.log_warn("fs_policy.dev.yaml not found — run sync_config first")
        return 0
    if not dry_run:
        shutil.copy2(src, dst)
    report.log_ok(
        f"FS policy dev: {'would activate' if dry_run else 'activated'} {rel_policy}"
    )

    if not env_path.is_file():
        report.log_warn("FS policy dev: .env missing, skip AION_FS_POLICY_PATH")
        return 0

    entries = _parse_env_simple(env_path)
    keys = {k for k, _, _ in entries if k}
    if "AION_FS_POLICY_PATH" in keys:
        report.log_ok("FS policy dev: AION_FS_POLICY_PATH already in .env")
        return 0
    if dry_run:
        report.log_ok(
            "FS policy dev: would append AION_FS_POLICY_PATH to .env (dry-run)"
        )
        return 0
    block = (
        "\n# --- Filesystem exec policy (dev — append da setup/upgrade) ---\n"
        f"AION_FS_POLICY_PATH={rel_policy}\n"
    )
    try:
        env_path.write_text(
            env_path.read_text(encoding="utf-8").rstrip() + block,
            encoding="utf-8",
        )
    except OSError as e:
        report.log_fail(f"FS policy dev: .env write failed: {e}")
        return 3
    report.log_ok("FS policy dev: appended AION_FS_POLICY_PATH to .env")
    return 0



def run_runtime_extras(
    env_path: Path,
    *,
    dry_run: bool,
    report,
    enable_fs_policy_dev: bool = False,
) -> int:
    """Full optional runtime extras chain."""
    rc = ensure_fs_policy_files(dry_run=dry_run, report=report)
    if rc != 0:
        return rc
    if enable_fs_policy_dev:
        rc = ensure_fs_policy_dev_active(env_path, dry_run=dry_run, report=report)
        if rc != 0:
            return rc
    return 0


def main() -> int:
    import argparse
    import sys

    class _Report:
        def log_ok(self, msg: str) -> None:
            print(f"[OK] {msg}")

        def log_warn(self, msg: str) -> None:
            print(f"[WARN] {msg}")

        def log_fail(self, msg: str) -> None:
            print(f"[FAIL] {msg}", file=sys.stderr)

    ap = argparse.ArgumentParser(
        description="FS policy templates setup for AION runtime",
    )
    ap.add_argument("--env-file", default=str(ROOT / ".env"))
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument(
        "--enable-fs-policy-dev",
        action="store_true",
        help="Activate config/fs_policy.dev.yaml as config/fs_policy.yaml + AION_FS_POLICY_PATH",
    )
    args = ap.parse_args()
    return run_runtime_extras(
        Path(args.env_file),
        dry_run=args.dry_run,
        report=_Report(),
        enable_fs_policy_dev=args.enable_fs_policy_dev,
    )


if __name__ == "__main__":
    raise SystemExit(main())
